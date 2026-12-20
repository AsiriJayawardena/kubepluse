"""Foundation-model forecaster detectors, `chronos` and `toto` (baseline mode; offline first).

ADR-0006 lists Toto and Chronos as "optional, offline first": their libraries are the `foundation`
extra (`uv sync --extra foundation`; Toto is installed by hand, docs/research/foundation-forecasters.md)
and their weights a local directory (`modelPath`, fetched with `kubepulse models fetch`). Nothing
heavy is imported until the first window is scored.

**Zero-shot, no fit.** The models are pretrained; `fit` only records the seed. What each forecast
sees is its context: the series' last `context_windows` windows BEFORE the two scored windows, so a
window is never part of the context that judges it (the rule "never fitted on the window it
scores"). The engine's lookback covers the context (`context_seconds`).

**Score** (every window, per (entity, feature) for the `baseline: true` features, nodes and the
cluster; drain-masked by the engine like every detector):
- A series is scored when it has values at both of the last two windows and at least
  `min_history_minutes` of observed points in its context. Contexts are on the window grid with NaN
  for missing points, never imputed here (each backend says how it treats NaN).
- One batched forecast of 2 steps gives the 0.1, 0.5 and 0.9 quantiles for the two scored windows.
- The predictive interval becomes a scale: `sigma = (q0.9 - q0.1) / (2 x 1.2816)` (the width of a
  normal's 80% interval), floored by the feature's `noise_floor`. `z = (observed - q0.5) / scale`.
- The sustained score is `min(|z_t-1|, |z_t|)` when both deviate the same way and that way is the
  feature's `bad_direction` (data-formats §5, "Bad direction"), else 0: a series that beats its
  forecast in the good direction is never risk. Risk is `risk.sigma_risk` (2 -> 0, 4 -> 0.6,
  6 -> 0.8, 10 -> 1), the same mapping as `holt-winters`, so `investigate` means a 4-scale miss of
  the forecast in the bad direction for two windows. A one-window spike scores 0.
- `delta` = observed - forecast median; the explanation gives the direction, that it is bad for the
  feature, the forecast and its 80% interval.
- Nothing is fitted, so there is no model to invalidate when a feature's definition changes: the
  context is the scored frame itself (data-formats §5, "Definition fingerprints").

**Unavailable.** When the libraries or the weight files are missing, or loading fails, the detector
logs once (by reason class, never a path) and scores nothing; core never fails because of it.

**Cost.** Per window, as every detector. Inference uses `threads` torch threads (default 1, so the
calling thread's CPU time is the whole cost and core's CPU limit is respected); with more threads
the process CPU time is charged.

Backends (`Forecaster`): `ChronosBackend` (amazon-science `chronos-forecasting`, Chronos-Bolt
weights) and `TotoBackend` (Datadog `toto-ts`). Tests use a fake behind the same protocol.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol

import numpy as np

from kubepulse.runtime.cost import CostMeter
from kubepulse.runtime.detectors import params as checks
from kubepulse.runtime.detectors.params import ParamError
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, SeriesKey, ensure_normalized, iso, latest_ts, series
from kubepulse.runtime.models import missing_files, read_pin
from kubepulse.runtime.risk import Evidence, build_detection, fmt, movement, sigma_risk, sustained_bad
from kubepulse.runtime.types import Detection, DetectorCost, EntityKind, FeatureFrame, Mode, RolloutContext

log = logging.getLogger(__name__)

QUANTILES: Final = (0.1, 0.5, 0.9)
Z_80: Final = 2 * 1.2815515655446004  # the width of a standard normal's central 80% interval
HORIZON: Final = 2
MAX_CONTEXT_WINDOWS: Final = 4096

Family = Literal["chronos", "toto"]


class ForecasterUnavailable(Exception):
    """The forecaster cannot run here. `reason` is safe to log: it names no path or value."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Forecaster(Protocol):
    """A backend: quantile forecasts for a batch of series.

    `contexts` is (series x windows) on the window grid, every row ending the window before the
    first forecast step, NaN where there is no sample (leading NaN when a series is shorter).
    `timestamps` are the grid's POSIX seconds. The result is (series x 3 x horizon): the 0.1, 0.5
    and 0.9 quantiles. `seed` drives any sampling, so the same input gives the same output.
    """

    model_id: str

    def forecast(
        self,
        keys: Sequence[SeriesKey],
        contexts: FloatArray,
        timestamps: FloatArray,
        *,
        horizon: int,
        seed: int,
    ) -> FloatArray: ...


@dataclass(frozen=True)
class ForecasterParams:
    """`intelligence.runtime.detectors[chronos|toto].params` (config.md, "Runtime detectors")."""

    context_windows: int = 512
    min_history_minutes: int = 120
    num_samples: int = 64  # toto: samples drawn for the quantiles; chronos-bolt outputs quantiles
    threads: int = 1

    @classmethod
    def from_mapping(cls, name: str, params: Mapping[str, object]) -> ForecasterParams:
        values: dict[str, Any] = {}
        for key, raw in params.items():
            if key == "context_windows":
                values[key] = checks.integer(name, key, raw, low=16, high=MAX_CONTEXT_WINDOWS)
            elif key == "min_history_minutes":
                values[key] = checks.integer(name, key, raw, low=1)
            elif key == "num_samples" and name == "toto":
                values[key] = checks.integer(name, key, raw, low=8, high=1024)
            elif key == "threads":
                values[key] = checks.integer(name, key, raw, low=1, high=64)
            else:
                raise ParamError(f"{name} has no param {key}")
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return {
            "context_windows": self.context_windows,
            "min_history_minutes": self.min_history_minutes,
            "num_samples": self.num_samples,
            "threads": self.threads,
        }


# ---------------------------------------------------------------- availability and backends

_PACKAGES: Final[Mapping[Family, tuple[str, ...]]] = {
    "chronos": ("torch", "chronos"),
    "toto": ("torch", "toto"),
}


def availability(family: Family, model_path: Path | None) -> str | None:
    """None when `family` can be loaded from `model_path`, else the reason (safe to log)."""
    for package in _PACKAGES[family]:
        try:
            found = importlib.util.find_spec(package) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            extra = "the foundation extra" if family == "chronos" else "toto-ts (installed by hand)"
            return f"the Python package {package} is not installed ({extra})"
    if model_path is None:
        return "no modelPath is configured"
    if not model_path.is_dir():
        return "modelPath is not a directory"
    missing = missing_files(model_path)
    if missing:
        return f"modelPath lacks {', '.join(missing)}"
    return None


def _torch_threads(threads: int) -> Any:
    import torch

    torch.set_num_threads(threads)
    return torch


class ChronosBackend:
    """Chronos-Bolt through `chronos.BaseChronosPipeline` (CPU by default). NaN in a context is
    treated as missing by the pipeline itself (it builds its own mask), so nothing is filled."""

    def __init__(self, model_path: Path, *, device: str = "cpu", threads: int = 1) -> None:
        torch = _torch_threads(threads)
        from chronos import BaseChronosPipeline

        self._torch = torch
        self.pipeline = BaseChronosPipeline.from_pretrained(
            str(model_path), device_map=device, dtype=torch.float32
        )
        pin = read_pin(model_path)
        self.model_id = f"{pin['repo']}@{pin['revision']}" if pin else model_path.name

    def forecast(
        self,
        keys: Sequence[SeriesKey],
        contexts: FloatArray,
        timestamps: FloatArray,
        *,
        horizon: int,
        seed: int,
    ) -> FloatArray:
        torch = self._torch
        torch.manual_seed(seed)
        with torch.inference_mode():
            quantiles, _ = self.pipeline.predict_quantiles(
                torch.tensor(contexts, dtype=torch.float32),
                prediction_length=horizon,
                quantile_levels=list(QUANTILES),
            )
        # (series, horizon, quantiles) -> (series, quantiles, horizon)
        return np.asarray(quantiles.detach().cpu().numpy(), dtype=np.float64).transpose(0, 2, 1)


class TotoBackend:
    """Toto through `toto-ts` (Datadog). Each entity's features are forecast together as the
    variates of one multivariate series (Toto attends across variates). Toto takes no NaN: leading
    missing points are padding (masked), interior ones are carried forward from the last observed
    value for the context only. Quantiles come from `num_samples` seeded samples.

    UNVERIFIED: written against the model card's inference example (Toto-Open-Base-1.0, revision
    0411ceb2); toto-ts 0.2.0 cannot be installed beside core's pins, so it has not been run here.
    """

    def __init__(
        self, model_path: Path, *, device: str = "cpu", threads: int = 1, num_samples: int = 64
    ) -> None:
        torch = _torch_threads(threads)
        from toto.inference.forecaster import TotoForecaster
        from toto.model.toto import Toto

        self._torch = torch
        self.device = device
        self.num_samples = num_samples
        model = Toto.from_pretrained(str(model_path)).to(device)
        model.eval()
        self.forecaster = TotoForecaster(model.model)
        pin = read_pin(model_path)
        self.model_id = f"{pin['repo']}@{pin['revision']}" if pin else model_path.name

    def forecast(
        self,
        keys: Sequence[SeriesKey],
        contexts: FloatArray,
        timestamps: FloatArray,
        *,
        horizon: int,
        seed: int,
    ) -> FloatArray:
        from toto.data.util.dataset import MaskedTimeseries

        torch = self._torch
        out = np.full((len(keys), len(QUANTILES), horizon), np.nan)
        groups: dict[tuple[str, str], list[int]] = {}
        for i, (kind, entity, _) in enumerate(keys):
            groups.setdefault((kind, entity), []).append(i)
        step = float(timestamps[1] - timestamps[0]) if timestamps.size > 1 else 60.0
        for rows in groups.values():
            values = contexts[rows]
            observed = ~np.isnan(values)
            filled = _carry_forward(values)
            padding = np.maximum.accumulate(observed, axis=1)  # True from each row's first sample on
            series_t = torch.tensor(np.nan_to_num(filled), dtype=torch.float32, device=self.device)
            inputs = MaskedTimeseries(
                series=series_t,
                padding_mask=torch.tensor(padding, dtype=torch.bool, device=self.device),
                id_mask=torch.zeros_like(series_t),
                timestamp_seconds=torch.tensor(
                    np.broadcast_to(timestamps, values.shape).copy(), dtype=torch.int64, device=self.device
                ),
                time_interval_seconds=torch.full((len(rows),), int(step), device=self.device),
            )
            torch.manual_seed(seed)
            with torch.inference_mode():
                forecast = self.forecaster.forecast(
                    inputs,
                    prediction_length=horizon,
                    num_samples=self.num_samples,
                    samples_per_batch=self.num_samples,
                )
            for j, level in enumerate(QUANTILES):
                q = forecast.median if level == 0.5 else forecast.quantile(level)
                out[rows, j, :] = np.asarray(q.detach().cpu().numpy(), dtype=np.float64).reshape(
                    len(rows), -1
                )[:, :horizon]
        return out


def _carry_forward(values: FloatArray) -> FloatArray:
    out = values.copy()
    for row in out:
        last = math.nan
        for i, value in enumerate(row):
            if math.isnan(value):
                row[i] = last
            else:
                last = value
    return out


Loader = Callable[[], Forecaster]


def backend_loader(family: Family, model_path: Path, *, device: str, params: ForecasterParams) -> Loader:
    """A loader for the real backend of `family` (imports nothing until called)."""
    if family == "chronos":
        return lambda: ChronosBackend(model_path, device=device, threads=params.threads)
    return lambda: TotoBackend(
        model_path, device=device, threads=params.threads, num_samples=params.num_samples
    )


# ---------------------------------------------------------------- the detector


class ForecasterDetector:
    """`chronos` or `toto` (module docstring). `loader` builds the backend on first use."""

    modes: frozenset[Mode] = frozenset({"baseline"})

    def __init__(
        self,
        name: str,
        *,
        window_seconds: int,
        loader: Loader,
        params: ForecasterParams | None = None,
        catalogue: Catalogue | None = None,
        data_dir: Path | None = None,
        cluster: str = "",
    ) -> None:
        self.name = name
        self.step = window_seconds
        self.params = params or ForecasterParams()
        self.catalogue = catalogue or load_catalogue()
        self.seed = 0
        self._loader = loader
        self._backend: Forecaster | None = None
        self.unavailable: str | None = None
        self.model_dir = (
            data_dir / "models" / name / _safe_component(cluster) if data_dir is not None else None
        )
        self._meter = CostMeter("thread" if self.params.threads == 1 else "process")

    @property
    def context_seconds(self) -> int:
        """How far back `score` reads (the engine's lookback): the context plus the scored windows."""
        return (self.params.context_windows + HORIZON) * self.step

    @property
    def min_points(self) -> int:
        return max(2, math.ceil(self.params.min_history_minutes * 60 / self.step))

    def fit(self, history: FeatureFrame, *, seed: int) -> None:
        """Pretrained, zero-shot: nothing is fitted. The seed drives sampling backends (Toto)."""
        self.seed = seed

    def cost(self) -> DetectorCost:
        return self._meter.snapshot()

    def backend(self) -> Forecaster | None:
        """The loaded backend, loading it on first use; None (logged once) when it cannot load."""
        if self._backend is None and self.unavailable is None:
            try:
                self._backend = self._loader()
            except ForecasterUnavailable as exc:
                self._mark_unavailable(exc.reason)
            except Exception as exc:  # noqa: BLE001 - any loading failure disables only this detector
                self._mark_unavailable(f"loading the model failed ({exc.__class__.__name__})")
            else:
                self._persist()
        return self._backend

    def _mark_unavailable(self, reason: str) -> None:
        self.unavailable = reason
        log.warning("detector %s is unavailable: %s; it scores nothing", self.name, reason)

    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
        if mode not in self.modes:
            raise ValueError(f"{self.name} does not support mode {mode}")
        with self._meter.measure("score"):
            frame = ensure_normalized(window)
            end = latest_ts(frame)
            if end is None:
                return []
            batch = self._contexts(frame, end)
            if not batch:
                return []
            backend = self.backend()
            if backend is None:
                return []
            return self._score(backend, batch, end)

    def _contexts(
        self, frame: FeatureFrame, end: float
    ) -> list[tuple[SeriesKey, FloatArray, tuple[float, float]]]:
        """(key, context on the grid, (observed at t-1, observed at t)) per scorable series."""
        length = self.params.context_windows
        first = end - (length + HORIZON - 1) * self.step  # the context's first grid point
        out = []
        for key, (ts, values) in series(frame, self.catalogue.baseline_features).items():
            index = np.rint((ts - first) / self.step).astype(np.int64)
            on_grid = np.abs(ts - (first + index * self.step)) < 1e-6
            index, values = index[on_grid], values[on_grid]
            grid = np.full(length + HORIZON, np.nan)
            inside = (index >= 0) & (index < grid.size)
            grid[index[inside]] = values[inside]
            previous, last = grid[-2], grid[-1]
            context = grid[:length]
            if math.isnan(previous) or math.isnan(last):
                continue
            if int(np.count_nonzero(~np.isnan(context))) < self.min_points:
                continue  # too little history: no score, never a false alarm
            out.append((key, context, (float(previous), float(last))))
        return out

    def _score(
        self,
        backend: Forecaster,
        batch: Sequence[tuple[SeriesKey, FloatArray, tuple[float, float]]],
        end: float,
    ) -> list[Detection]:
        length = self.params.context_windows
        timestamps = end - (length + HORIZON - 1 - np.arange(length, dtype=np.float64)) * self.step
        keys = [key for key, _, _ in batch]
        contexts = np.vstack([context for _, context, _ in batch])
        quantiles = np.asarray(
            backend.forecast(keys, contexts, timestamps, horizon=HORIZON, seed=self.seed), dtype=np.float64
        )
        if quantiles.shape != (len(keys), len(QUANTILES), HORIZON):
            raise ValueError(f"{self.name}: the backend returned an unexpected forecast shape")
        by_entity: dict[tuple[EntityKind, str], list[Evidence]] = {}
        for i, (key, _, observed) in enumerate(batch):
            low, median, high = quantiles[i]
            if not (np.isfinite(low).all() and np.isfinite(median).all() and np.isfinite(high).all()):
                continue
            feature = key[2]
            scale = np.maximum((high - low) / Z_80, self.catalogue.noise_floor(feature))
            z = (np.asarray(observed) - median) / scale
            z_prev, z_last = float(z[0]), float(z[1])
            risk = sigma_risk(sustained_bad(z_prev, z_last, self.catalogue.bad_direction(feature)))
            if risk <= 0:
                continue
            value, expected = observed[1], float(median[1])
            interval = f"{fmt(float(low[1]))} to {fmt(float(high[1]))}"
            phrase = (  # the Greek sigma is deliberate: explanations are read by people
                f"{feature} {movement(value, expected)} {fmt(value)} (forecast {fmt(expected)}, 80% "
                f"interval {interval}; {self.catalogue.bad_note(feature)}; "
                f"{z_prev:+.1f}σ and {z_last:+.1f}σ in the last two windows)"  # noqa: RUF001
            )
            entity: tuple[EntityKind, str] = (key[0], key[1])  # type: ignore[assignment]
            by_entity.setdefault(entity, []).append(
                Evidence(feature=feature, risk=risk, delta=value - expected, phrase=phrase)
            )
        detections = []
        for (kind, entity_name), evidence in sorted(by_entity.items()):
            found = build_detection(
                detector=self.name,
                mode="baseline",
                entity_kind=kind,
                entity=entity_name,
                ts=iso(end),
                evidence=evidence,
                lead=f"misses its {self.name} forecast",
            )
            if found is not None:
                detections.append(found)
        return detections

    def metadata(self) -> dict[str, Any]:
        backend = self._backend
        return {
            "format": "kubepulse-forecaster-metadata/v1",
            "detector": self.name,
            "model": backend.model_id if backend is not None else None,
            "unavailable": self.unavailable,
            "window_seconds": self.step,
            "params": self.params.to_dict(),
            "quantiles": list(QUANTILES),
            "horizon": HORIZON,
            "seed": self.seed,
        }

    def _persist(self) -> None:
        if self.model_dir is None:
            return
        try:
            self.model_dir.mkdir(parents=True, exist_ok=True)
            target = self.model_dir / "metadata.json"
            temporary = target.with_suffix(".json.tmp")
            temporary.write_text(
                json.dumps(self.metadata(), indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )
            temporary.replace(target)
        except OSError as exc:
            log.warning(
                "%s: cannot write model metadata (%s)", self.name, exc.strerror or exc.__class__.__name__
            )


def _safe_component(name: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "._-" else "_" for c in name).strip("._")
    return cleaned or "default"

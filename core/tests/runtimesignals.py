"""Synthetic signals and FeatureFrames for the runtime detector tests (seeded; no cluster, no store)."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

import numpy as np
import numpy.typing as npt

from kubepulse.runtime.detectors.forecaster import QUANTILES, Z_80
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.frame import FloatArray, SeriesKey, epoch_seconds, from_rows
from kubepulse.runtime.types import Detection, FeatureFrame

STEP = 60
T0 = 1_765_792_800.0  # 2025-12-15T10:00:00Z, a multiple of 60
Key = tuple[str, str, str]
Array = npt.NDArray[np.float64]


def ts(index: int) -> float:
    return T0 + index * STEP


def node(entity: str, feature: str) -> Key:
    return ("node", entity, feature)


def frame_of(series: Mapping[Key, Sequence[float] | Array], *, start: int = 0) -> FeatureFrame:
    """A frame from per-series values on the grid starting at window `start`; NaN = no sample."""
    rows = [
        (ts(start + i), kind, entity, feature, float(v))
        for (kind, entity, feature), values in series.items()
        for i, v in enumerate(values)
        if not math.isnan(float(v))
    ]
    return from_rows(rows)


def between(frame: FeatureFrame, start: float, end: float) -> FeatureFrame:
    """Rows with start < ts <= end (POSIX seconds)."""
    seconds = epoch_seconds(frame)
    return frame[(seconds > start) & (seconds <= end)].reset_index(drop=True)


class FrameExtractor:
    """Serves a synthetic frame in place of the metrics store, with the extractor's options: a
    refit's `step` (only points on its grid) and `features` (only those)."""

    def __init__(self, frame: FeatureFrame) -> None:
        self.frame = frame
        self.error: Exception | None = None
        self.errors: dict[str, str] = {}

    def extract(
        self,
        start: float,
        end: float,
        *,
        step: int | None = None,
        features: Collection[str] | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> FeatureFrame:
        if self.error is not None:
            raise self.error
        out = between(self.frame, start, end)
        if features is not None:
            out = out[out["feature"].isin(set(features))]
        if step is not None:
            out = out[np.mod(epoch_seconds(out), step) == 0]
        return out.reset_index(drop=True)


def noise(n: int, sd: float, seed: int) -> Array:
    return np.random.default_rng(seed).normal(0.0, sd, n)


def probe(n: int, *, seed: int, sd: float = 0.005, level: float = 0.99) -> Array:
    """A healthy probe ratio: just under 1 with a little noise."""
    return np.clip(level + noise(n, sd, seed), 0.0, 1.0)


def seasonal(
    n: int, *, base: float, amplitude: float, period: int, sd: float, seed: int, phase: float = 0.0
) -> Array:
    t = np.arange(n)
    return base + amplitude * np.sin(2 * math.pi * t / period + phase) + noise(n, sd, seed)


def hw(**params: int | bool) -> HoltWintersDetector:
    return HoltWintersDetector(window_seconds=STEP, params=HoltWintersParams(**params))  # type: ignore[arg-type]


def engine(*, seed: int = 0, **params: int | bool) -> RuntimeEngine:
    return RuntimeEngine([RulesDetector(), hw(**params)], window_seconds=STEP, seed=seed)


class FakeForecaster:
    """A `Forecaster` backend for the `chronos`/`toto` tests, without a model: median = the median
    of the last 16 observed context values; 80% interval = +- Z_80/2 robust sigmas of the context
    (at least `min_sigma`). Records every call."""

    model_id = "fake@0"

    def __init__(self, *, min_sigma: float = 0.0) -> None:
        self.min_sigma = min_sigma
        self.calls: list[tuple[list[SeriesKey], FloatArray, FloatArray, int, int]] = []

    def forecast(
        self,
        keys: Sequence[SeriesKey],
        contexts: FloatArray,
        timestamps: FloatArray,
        *,
        horizon: int,
        seed: int,
    ) -> FloatArray:
        self.calls.append((list(keys), contexts.copy(), timestamps.copy(), horizon, seed))
        out = np.empty((len(keys), len(QUANTILES), horizon))
        for i, row in enumerate(contexts):
            seen = row[~np.isnan(row)]
            level = float(np.median(seen[-16:]))
            sigma = max(1.4826 * float(np.median(np.abs(seen - np.median(seen)))), self.min_sigma)
            out[i, 0, :] = level - sigma * Z_80 / 2
            out[i, 1, :] = level
            out[i, 2, :] = level + sigma * Z_80 / 2
        return out


def replay(eng: RuntimeEngine, full: FeatureFrame, indices: Iterable[int]) -> dict[int, list[Detection]]:
    """Drive the engine like the leader loop: refit when due, then evaluate the lookback frame."""
    out: dict[int, list[Detection]] = {}
    for i in indices:
        now = ts(i)
        if eng.refit_due(now):
            eng.fit(between(full, now - eng.history_seconds(), now), now=now)
        out[i] = eng.evaluate(between(full, now - eng.lookback_seconds(), now))
    return out

"""The `holt-winters` detector: baseline mode, one model per (entity, feature).

**Fit** (`fit`, every `refit_minutes`, on the trailing `history_hours`; drain-masked by the engine):
- Only the features marked `baseline` in features.yaml, per node and for the cluster.
- A series needs `min_history_minutes` of observed points. Below that it has no model, so it is
  never scored: too little history means no score, never a false alarm.
- A constant series (all observed values equal) gets a constant model and no statsmodels fit.
- Gaps: the series is put on the window grid. Interior gaps are filled linearly for the fit only;
  the residual spread comes from observed points only, so filled points never shrink it.
- statsmodels `ExponentialSmoothing`: additive trend only when `trend: true`. Additive seasonality
  with `seasonal_periods` only once the series has 2 full seasons of observed points, initialised
  with statsmodels' heuristic (estimating 1,440 initial seasonal states would be far too slow).
  Without seasonality the initial level is estimated.
- sigma = 1.4826 x the median absolute deviation of the one-step residuals at observed points.

**Score** (`score`, every window): from the fitted end state, the model follows the points after the
fit end with its parameters fixed (the same recursion statsmodels uses; a test checks this). Each
point is standardised, `z = (observed - forecast) / max(sigma, noise_floor)`, and the state is
updated with the observation clipped to forecast +- 3 scale, so one deviation cannot drag the
model along at once (robust Holt-Winters). The window's score is the sustained deviation
`s = min(|z_t|, |z_t-1|)` when both are on the feature's bad side (`bad_direction` in
features.yaml: below the forecast for `low`, above it for `high`, the same side for `both`), else 0,
mapped by `risk.sigma_risk`. A move in the good direction is never risk: a probe ratio climbing
back to 1 above a lagging forecast scores 0 (data-formats §5, "Bad direction").

**Definition fingerprints** (data-formats §5): each model keeps the fingerprint of its feature's
definition at fit time. A model whose fingerprint differs from the catalogue's never scores, and
`discard_stale` (called by the engine's `refit_due`) drops it so the engine refits at once.

The engine passes a frame that reaches back to the last fit (`RuntimeEngine.lookback_seconds`);
with less, the model forecasts across the gap without updates.

**Fit step** (data-formats §5, "Fit history"; config.md): a large cluster's history is fitted on a
coarser grid F (a multiple of the window W that divides the season, `fit_steps`). Only the points on
the F grid are used, `min_history_minutes` and seasonality count on it, and the model is converted
for scoring every W: `alpha_W = 1 - (1 - alpha_F)^(W/F)`, the same for beta, the trend per window
scaled by W/F, and the seasonal states interpolated (linearly, periodically) from the F phases to the
W phases with gamma unchanged, because each phase is still updated once per season. sigma is kept.
With F = W nothing is converted, so a small cluster's models are exactly what they were.

A fit checks its stop flag between series and raises `Interrupted`; the previous models stay.

statsmodels' optimiser is deterministic, so the same history gives the same models. The seed is
recorded in the metadata; nothing here draws random numbers. Metadata (fit window, fit step,
points, parameters at the fit step, definition fingerprint per series, seed, library versions) is
written to
`<data_dir>/models/holt-winters/<cluster>/`.
"""

from __future__ import annotations

import json
import logging
import math
import re
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

import numpy as np

from kubepulse.runtime.cost import CostMeter
from kubepulse.runtime.detectors.params import ParamError
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, SeriesKey, ensure_normalized, iso, latest_ts, series
from kubepulse.runtime.risk import Evidence, build_detection, fmt, movement, sigma_risk, sustained_bad
from kubepulse.runtime.types import (
    Detection,
    DetectorCost,
    EntityKind,
    FeatureFrame,
    Interrupted,
    Mode,
    RolloutContext,
    StopFlag,
)

log = logging.getLogger(__name__)

CLAMP_SCALES: Final = 3.0
MAD_TO_SIGMA: Final = 1.4826
METADATA_FORMAT: Final = "kubepulse-holt-winters-metadata/v1"
METADATA_FILE: Final = "metadata.json"
MAX_FIT_STEP_SECONDS: Final = 900  # data-formats §5, "Fit history"


@dataclass(frozen=True)
class HoltWintersParams:
    """`intelligence.runtime.detectors[holt-winters].params` (config.md, "Runtime detectors")."""

    seasonal_periods: int = 1440
    trend: bool = False
    min_history_minutes: int = 120
    history_hours: int = 72
    refit_minutes: int = 60

    @classmethod
    def from_mapping(cls, params: Mapping[str, object]) -> HoltWintersParams:
        values: dict[str, Any] = {}
        minimums = {"seasonal_periods": 2, "min_history_minutes": 1, "history_hours": 1, "refit_minutes": 1}
        for key, raw in params.items():
            if key == "trend":
                if not isinstance(raw, bool):
                    raise ParamError("holt-winters param trend must be a boolean")
                values[key] = raw
            elif key in minimums:
                if isinstance(raw, bool) or not isinstance(raw, int):
                    raise ParamError(f"holt-winters param {key} must be an integer")
                if raw < minimums[key]:
                    raise ParamError(f"holt-winters param {key} must be at least {minimums[key]}")
                values[key] = raw
            else:
                raise ParamError(f"holt-winters has no param {key}")
        built = cls(**values)
        if built.history_hours * 60 < built.min_history_minutes:
            raise ParamError("holt-winters history_hours must cover min_history_minutes")
        return built


@dataclass
class _State:
    level: float
    trend: float
    season: FloatArray  # by phase; empty without seasonality


def run_filter(
    y: FloatArray,
    state: _State,
    *,
    alpha: float,
    beta: float,
    gamma: float,
    first_index: int,
    clamp: float | None = None,
) -> FloatArray:
    """Additive Holt-Winters one-step forecasts for `y`, updating `state` in place.

    `first_index` is the grid index of `y[0]` counted from the model's phase origin. NaN means no
    observation: the state moves on with the forecast. `clamp` (scoring only) clips each update to
    forecast +- clamp. Without `clamp` and without NaN this equals statsmodels' recursion.
    """
    period = state.season.size
    out = np.empty(y.size, dtype=np.float64)
    level, trend, season = state.level, state.trend, state.season
    for i in range(y.size):
        phase = (first_index + i) % period if period else 0
        seasonal = season[phase] if period else 0.0
        forecast = level + trend + seasonal
        out[i] = forecast
        value = y[i]
        if math.isnan(value):
            value = forecast
        elif clamp is not None:
            value = forecast + min(max(value - forecast, -clamp), clamp)
        previous_level, previous_trend = level, trend
        level = alpha * (value - seasonal) + (1.0 - alpha) * (previous_level + previous_trend)
        trend = beta * (level - previous_level) + (1.0 - beta) * previous_trend
        if period:
            season[phase] = gamma * (value - previous_level - previous_trend) + (1.0 - gamma) * seasonal
    state.level, state.trend = level, trend
    return out


@dataclass
class SeriesModel:
    """One fitted series. `t0` is the phase origin (the fit's first grid point).

    `alpha`, `beta`, `gamma` and `state` are for scoring, at the window step. With a coarser fit
    step they were converted from the fitted values, which `fitted` keeps (alpha, beta, gamma,
    seasonal periods at the fit step) for the metadata.
    """

    key: SeriesKey
    status: Literal["fitted", "constant"]
    t0: float
    fit_end: float
    n_points: int
    n_observed: int
    seasonal: bool
    alpha: float
    beta: float
    gamma: float
    sigma: float
    noise_floor: float
    state: _State
    # The fit's last two grid points: (ts, observed or NaN, one-step forecast).
    tail: list[tuple[float, float, float]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fitted: tuple[float, float, float, int] | None = None
    fingerprint: str = ""  # the feature's definition fingerprint at fit time (data-formats §5)

    @property
    def scale(self) -> float:
        return max(self.sigma, self.noise_floor)

    def metadata(self) -> dict[str, Any]:
        kind, entity, feature = self.key
        alpha, beta, gamma, periods = self.fitted or (
            self.alpha,
            self.beta,
            self.gamma,
            int(self.state.season.size),
        )
        return {
            "entity_kind": kind,
            "entity": entity,
            "feature": feature,
            "status": self.status,
            "fit_start": iso(self.t0),
            "fit_end": iso(self.fit_end),
            "n_points": self.n_points,
            "n_observed": self.n_observed,
            "seasonal": self.seasonal,
            "seasonal_periods": periods,
            "alpha": _round(alpha),
            "beta": _round(beta),
            "gamma": _round(gamma),
            "sigma": _round(self.sigma),
            "noise_floor": self.noise_floor,
            "level": _round(self.state.level),
            "optimizer_warnings": sorted(set(self.warnings)),
            "fingerprint": self.fingerprint,
        }


def to_scoring_step(model: SeriesModel, *, fit_step: int, step: int) -> SeriesModel:
    """`model` (fitted every `fit_step` seconds) converted for scoring every `step` (module docstring)."""
    if fit_step == step or model.status == "constant":
        return model
    ratio = step / fit_step
    season_fit = model.state.season
    if season_fit.size:
        periods = round(season_fit.size / ratio)
        positions = np.arange(periods, dtype=np.float64) * ratio
        season = np.interp(
            positions, np.arange(season_fit.size, dtype=np.float64), season_fit, period=season_fit.size
        )
    else:
        season = np.empty(0)
    model.fitted = (model.alpha, model.beta, model.gamma, int(season_fit.size))
    model.alpha = 1.0 - (1.0 - model.alpha) ** ratio
    model.beta = 1.0 - (1.0 - model.beta) ** ratio if model.beta else 0.0
    model.state = _State(model.state.level, model.state.trend * ratio, np.asarray(season, dtype=np.float64))
    return model


def _round(value: float) -> float:
    return float(f"{value:.10g}")


def _param(params: Mapping[str, Any], name: str) -> float:
    value = params.get(name)
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _robust_sigma(residuals: FloatArray) -> float:
    if residuals.size == 0:
        return 0.0
    median = float(np.median(residuals))
    return MAD_TO_SIGMA * float(np.median(np.abs(residuals - median)))


def _safe_component(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip("._")
    return cleaned or "default"


class HoltWintersDetector:
    name = "holt-winters"
    modes: frozenset[Mode] = frozenset({"baseline"})

    def __init__(
        self,
        *,
        window_seconds: int,
        params: HoltWintersParams | None = None,
        catalogue: Catalogue | None = None,
        data_dir: Path | None = None,
        cluster: str = "",
    ) -> None:
        self.step = window_seconds
        self.params = params or HoltWintersParams()
        self.catalogue = catalogue or load_catalogue()
        self.model_dir = (
            data_dir / "models" / self.name / _safe_component(cluster) if data_dir is not None else None
        )
        self.models: dict[SeriesKey, SeriesModel] = {}
        self.skipped: dict[SeriesKey, str] = {}
        self.fit_step = window_seconds  # the step of the latest fit
        self._meter = CostMeter()
        windows_in_history = self.params.history_hours * 3600 // window_seconds
        if windows_in_history < 2 * self.params.seasonal_periods:
            log.warning(
                "holt-winters: history_hours holds fewer than 2 seasons of %d windows; "
                "seasonality never starts",
                self.params.seasonal_periods,
            )

    # ------------------------------------------------------------ schedule (types.Scheduled)

    @property
    def refit_seconds(self) -> int:
        return self.params.refit_minutes * 60

    @property
    def history_seconds(self) -> int:
        return self.params.history_hours * 3600

    @property
    def min_history_points(self) -> int:
        return self._min_points(self.step)

    def _min_points(self, step: int) -> int:
        return max(2, math.ceil(self.params.min_history_minutes * 60 / step))

    @property
    def fit_features(self) -> frozenset[str]:
        return self.catalogue.baseline_features

    def fit_steps(self) -> tuple[int, ...]:
        """Multiples of the window that divide the season and are at most `MAX_FIT_STEP_SECONDS`,
        finest first; always at least the window itself."""
        season = self.params.seasonal_periods
        steps = [
            k * self.step
            for k in range(1, season + 1)
            if season % k == 0 and k * self.step <= MAX_FIT_STEP_SECONDS
        ]
        return tuple(steps) or (self.step,)

    # ------------------------------------------------------------ definition fingerprints

    def stale_features(self) -> frozenset[str]:
        """Features with a model fitted under a definition the catalogue no longer has."""
        current = self.catalogue.fingerprints()
        return frozenset(m.key[2] for m in self.models.values() if m.fingerprint != current.get(m.key[2]))

    def discard_stale(self) -> frozenset[str]:
        """Drop every model whose feature definition changed since its fit (skipped reason
        `definition_changed`) and return those features; the engine then refits at once."""
        stale = self.stale_features()
        if stale:
            models = {k: m for k, m in self.models.items() if k[2] not in stale}
            skipped = dict(self.skipped)
            skipped.update({k: "definition_changed" for k in self.models if k[2] in stale})
            self.models, self.skipped = models, skipped  # one assignment each, as in fit
        return stale

    # ------------------------------------------------------------ fit

    def fit(
        self, history: FeatureFrame, *, seed: int, step: int | None = None, stop: StopFlag | None = None
    ) -> None:
        """Fit every baseline series in `history` (already drain-masked). Replaces all models.

        `step` is the fit step (the window by default; one of `fit_steps`): only points on its grid
        are used. `stop` is checked between series; when it is set, `Interrupted` is raised and the
        previous models stay.
        """
        fit_step = int(step or self.step)
        if fit_step % self.step:
            raise ValueError("the fit step must be a multiple of the window")
        with self._meter.measure("fit"):
            frame = ensure_normalized(history)
            end = latest_ts(frame)
            models: dict[SeriesKey, SeriesModel] = {}
            skipped: dict[SeriesKey, str] = {}
            if end is not None:
                start = end - self.history_seconds
                for key, (ts, values) in series(frame, self.catalogue.baseline_features).items():
                    if stop is not None and stop():
                        raise Interrupted("holt-winters fit stopped")
                    keep = ts > start
                    if fit_step != self.step:
                        keep &= np.mod(ts, fit_step) == 0
                    model, reason = self._fit_one(key, ts[keep], values[keep], fit_step)
                    if model is not None:
                        models[key] = to_scoring_step(model, fit_step=fit_step, step=self.step)
                    else:
                        skipped[key] = reason
            # One assignment: a score running in another thread sees the old or the new set.
            self.models, self.skipped, self.fit_step = models, skipped, fit_step
            self._persist(history, seed, end)  # the caller's frame: its attrs carry the fit run ids

    def _fit_one(
        self, key: SeriesKey, ts: FloatArray, values: FloatArray, fit_step: int | None = None
    ) -> tuple[SeriesModel | None, str]:
        """One series on the `fit_step` grid (the window by default), before any conversion."""
        step = fit_step or self.step
        min_points = self._min_points(step)
        if ts.size < min_points:
            return None, "insufficient_history"
        index = np.rint((ts - ts[0]) / step).astype(np.int64)
        n = int(index[-1]) + 1
        y = np.full(n, np.nan)
        y[index] = values
        observed = ~np.isnan(y)
        n_observed = int(observed.sum())
        if n_observed < min_points:
            return None, "insufficient_history"
        floor = self.catalogue.noise_floor(key[2])
        fingerprint = self.catalogue.fingerprint(key[2]) or ""
        t0, fit_end = float(ts[0]), float(ts[0] + (n - 1) * step)
        points = y[observed]
        if float(points.max() - points.min()) <= 1e-12 * max(1.0, float(abs(points).max())):
            level = float(points[-1])
            state = _State(level, 0.0, np.empty(0))
            tail = [(t0 + i * step, float(y[i]), level) for i in range(max(0, n - 2), n)]
            return SeriesModel(
                key,
                "constant",
                t0,
                fit_end,
                n,
                n_observed,
                False,
                0.0,
                0.0,
                0.0,
                0.0,
                floor,
                state,
                tail,
                fingerprint=fingerprint,
            ), ""

        filled = np.interp(np.arange(n), np.flatnonzero(observed), points)
        period = self.params.seasonal_periods * self.step // step
        divides = (self.params.seasonal_periods * self.step) % step == 0  # fit_steps() always divide
        seasonal = divides and n_observed >= 2 * period and n >= 10 + 2 * (period // 2)
        fitted = self._statsmodels(filled, seasonal, period)
        if fitted is None and seasonal:
            seasonal = False
            fitted = self._statsmodels(filled, seasonal, period)
        if fitted is None:
            return None, "fit_failed"
        params, caught = fitted
        alpha = _param(params, "smoothing_level")
        beta = _param(params, "smoothing_trend") if self.params.trend else 0.0
        gamma = _param(params, "smoothing_seasonal") if seasonal else 0.0
        initial_season = (
            np.asarray(params.get("initial_seasons"), dtype=np.float64).copy() if seasonal else np.empty(0)
        )
        if seasonal and initial_season.size != period:
            return None, "fit_failed"
        state = _State(
            _param(params, "initial_level"),
            _param(params, "initial_trend") if self.params.trend else 0.0,
            initial_season,
        )
        forecasts = run_filter(filled, state, alpha=alpha, beta=beta, gamma=gamma, first_index=0)
        sigma = _robust_sigma(y[observed] - forecasts[observed])
        if not all(math.isfinite(v) for v in (alpha, beta, gamma, sigma, state.level, state.trend)):
            return None, "fit_failed"
        tail = [(t0 + i * step, float(y[i]), float(forecasts[i])) for i in range(max(0, n - 2), n)]
        model = SeriesModel(
            key,
            "fitted",
            t0,
            fit_end,
            n,
            n_observed,
            seasonal,
            alpha,
            beta,
            gamma,
            sigma,
            floor,
            state,
            tail,
            caught,
            fingerprint=fingerprint,
        )
        return model, ""

    def _statsmodels(
        self, y: FloatArray, seasonal: bool, period: int
    ) -> tuple[Mapping[str, Any], list[str]] | None:
        from statsmodels.tsa.holtwinters import ExponentialSmoothing

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                model = ExponentialSmoothing(
                    y,
                    trend="add" if self.params.trend else None,
                    seasonal="add" if seasonal else None,
                    seasonal_periods=period if seasonal else None,
                    initialization_method="heuristic" if seasonal else "estimated",
                )
                result = model.fit()
            except (ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
                log.debug("holt-winters fit failed: %s", exc.__class__.__name__)
                return None
        return dict(result.params), [w.category.__name__ for w in caught]

    # ------------------------------------------------------------ score

    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
        if mode not in self.modes:
            raise ValueError(f"{self.name} does not support mode {mode}")
        with self._meter.measure("score"):
            return self._score(ensure_normalized(window))

    def _score(self, window: FeatureFrame) -> list[Detection]:
        end = latest_ts(window)
        models = self.models
        if end is None or not models:
            return []
        current = self.catalogue.fingerprints(self.catalogue.baseline_features)
        by_entity: dict[tuple[EntityKind, str], list[Evidence]] = {}
        for key, (ts, values) in series(window, self.catalogue.baseline_features).items():
            model = models.get(key)
            if model is None or ts[-1] != end:
                continue
            feature = key[2]
            if model.fingerprint != current.get(feature):
                continue  # fitted under another definition of the feature: never scores
            scored = self._standardise(model, ts, values, end)
            if scored is None:
                continue
            z_prev, z_last, observed, expected = scored
            sustained = sustained_bad(z_prev, z_last, self.catalogue.bad_direction(feature))
            risk = sigma_risk(sustained)
            if risk <= 0:
                continue
            phrase = (  # the Greek sigma is deliberate: explanations are read by people (data-formats §5)
                f"{feature} {movement(observed, expected)} {fmt(observed)} (expected {fmt(expected)}; "
                f"{self.catalogue.bad_note(feature)}; "
                f"{z_prev:+.1f}σ and {z_last:+.1f}σ in the last two windows)"  # noqa: RUF001
            )
            entity_key: tuple[EntityKind, str] = (key[0], key[1])  # type: ignore[assignment]
            by_entity.setdefault(entity_key, []).append(
                Evidence(feature=feature, risk=risk, delta=observed - expected, phrase=phrase)
            )
        stamp = iso(end)
        detections = []
        for (kind, entity), evidence in sorted(by_entity.items()):
            found = build_detection(
                detector=self.name,
                mode="baseline",
                entity_kind=kind,
                entity=entity,
                ts=stamp,
                evidence=evidence,
                lead="is unlike its own history",
            )
            if found is not None:
                detections.append(found)
        return detections

    def _standardise(
        self, model: SeriesModel, ts: FloatArray, values: FloatArray, end: float
    ) -> tuple[float, float, float, float] | None:
        """(z of the previous window, z of the latest, observed, forecast) or None (no score)."""
        if end - model.fit_end > self.history_seconds:
            return None  # the model is stale; the next refit replaces it
        points: dict[float, tuple[float, float]] = {}  # ts -> (observed or NaN, forecast)
        for t, observed, forecast in model.tail:
            points[t] = (observed, forecast)
        later = ts > model.fit_end + 1e-6
        if later.any():
            count = round((end - model.fit_end) / self.step)
            y = np.full(count, np.nan)
            index = np.rint((ts[later] - model.fit_end) / self.step).astype(np.int64) - 1
            inside = (index >= 0) & (index < count)
            y[index[inside]] = values[later][inside]
            state = _State(model.state.level, model.state.trend, model.state.season.copy())
            first = round((model.fit_end - model.t0) / self.step) + 1
            forecasts = run_filter(
                y,
                state,
                alpha=model.alpha,
                beta=model.beta,
                gamma=model.gamma,
                first_index=first,
                clamp=CLAMP_SCALES * model.scale,
            )
            for i in (count - 2, count - 1):
                if i >= 0:
                    points[model.fit_end + (i + 1) * self.step] = (float(y[i]), float(forecasts[i]))
        last, previous = points.get(end), points.get(end - self.step)
        if last is None or previous is None or math.isnan(last[0]) or math.isnan(previous[0]):
            return None
        scale = model.scale
        return (previous[0] - previous[1]) / scale, (last[0] - last[1]) / scale, last[0], last[1]

    # ------------------------------------------------------------ cost and metadata

    def cost(self) -> DetectorCost:
        return self._meter.snapshot()

    def metadata(
        self, history: FeatureFrame | None = None, seed: int = 0, end: float | None = None
    ) -> dict[str, Any]:
        import statsmodels

        run_ids = list(history.attrs.get("run_ids", [])) if history is not None else []
        skipped: dict[str, int] = {}
        for reason in self.skipped.values():
            skipped[reason] = skipped.get(reason, 0) + 1
        return {
            "format": METADATA_FORMAT,
            "detector": self.name,
            "fitted_through": iso(end) if end is not None else None,
            "window_seconds": self.step,
            "fit_step_seconds": self.fit_step,
            "params": {
                "seasonal_periods": self.params.seasonal_periods,
                "trend": self.params.trend,
                "min_history_minutes": self.params.min_history_minutes,
                "history_hours": self.params.history_hours,
                "refit_minutes": self.params.refit_minutes,
            },
            "seed": seed,
            "fit_runs": run_ids,
            "versions": {"statsmodels": statsmodels.__version__, "numpy": np.__version__},
            "skipped": dict(sorted(skipped.items())),
            "series": [self.models[k].metadata() for k in sorted(self.models)],
        }

    def _persist(self, history: FeatureFrame, seed: int, end: float | None) -> None:
        if self.model_dir is None:
            return
        document = self.metadata(history, seed, end)
        try:
            self.model_dir.mkdir(parents=True, exist_ok=True)
            target = self.model_dir / METADATA_FILE
            temporary = target.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            temporary.replace(target)
        except OSError as exc:
            log.warning(
                "holt-winters: cannot write model metadata (%s)", exc.strerror or exc.__class__.__name__
            )

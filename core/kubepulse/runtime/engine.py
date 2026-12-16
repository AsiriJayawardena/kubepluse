"""Runtime evaluation: always-on (rules plus baseline mode) and, during a rollout, step and cohort
modes (core-service skill, "Runtime evaluation"; data-formats §5, "Rollout evaluation").

`evaluate(window, ctx, detectors=...)` is a pure function of the FeatureFrame, the context and the
detectors' fitted models. It drain-masks the frame (and, with a context, rollout-masks it), scores
every enabled mode each detector supports, ties detections to the rollout (`recommend.attribute`)
and returns those with `risk >= 0.3`, most severe first. Scoring the same window again gives the
same detections with the same ids. Without a context it is the always-on evaluation: baseline mode
only, nothing tied.

`RuntimeEngine` holds the detectors, their refit schedule, the modes' reference methods
(`mean-shift` for step, `did` for cohort) and the recommender. The always-on leader loop:

    engine = RuntimeEngine.from_settings(settings.intelligence.runtime, cluster=..., data_dir=...)
    extractor = FeatureExtractor(client, window_seconds=..., providers=...)
    every windowSeconds (blocking calls: run them with asyncio.to_thread):
        now = time.time()
        if engine.refit_due(now):
            engine.fit(extractor.extract(now - engine.history_seconds(), now), now=now)
        detections = engine.evaluate(extractor.extract(now - engine.lookback_seconds(), now))

During a rollout (the RolloutMonitor loop) the same window gets the context:

    ctx = engine.build_context(node_history, spec=..., step_events=..., cluster_api=..., now=now)
    if ctx is not None and ctx.ended_at is None:
        frame = extractor.extract(now - engine.lookback_seconds(ctx, now), now)
        detections = engine.evaluate(frame, ctx)          # always-on detections included, untied
        recommendation = engine.recommend(ctx, detections)
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd

from kubepulse.runtime.detectors.did import DidDetector
from kubepulse.runtime.detectors.mean_shift import MeanShiftDetector
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import SeriesKey, epoch_seconds, latest_ts
from kubepulse.runtime.masking import apply_drain_mask, apply_rollout_mask
from kubepulse.runtime.recommend import Recommender, attribute
from kubepulse.runtime.registry import BuildContext, build_detectors
from kubepulse.runtime.risk import MIN_REPORTED_RISK
from kubepulse.runtime.rollout import (
    NodeListSnapshot,
    RolloutParams,
    RolloutSpec,
    StepEvent,
    build_rollout_context,
    epoch,
    with_window,
)
from kubepulse.runtime.types import (
    MODES,
    Detection,
    Detector,
    DetectorCost,
    FeatureFrame,
    Mode,
    Recommendation,
    RolloutContext,
    Scheduled,
)
from kubepulse.service.settings import RuntimeConfig

log = logging.getLogger(__name__)

ALWAYS_ON_MODE: Final[Mode] = "baseline"
ROLLOUT_MODES: Final[tuple[Mode, ...]] = ("step", "cohort")
MAX_ROLLOUT_LOOKBACK_SECONDS: Final = 24 * 3600


def evaluate(
    window: FeatureFrame,
    ctx: RolloutContext | None = None,
    *,
    detectors: Sequence[Detector],
    catalogue: Catalogue | None = None,
    modes: Iterable[Mode] = MODES,
    min_risk: float = MIN_REPORTED_RISK,
    on_error: Callable[[str, Exception], None] | None = None,
    params: RolloutParams | None = None,
) -> list[Detection]:
    """Detections for the window's latest timestamp, most severe first.

    `window` should reach back to the detectors' last fit and, with a context, to the rollout's
    reference period (`RuntimeEngine.lookback_seconds(ctx, now)`); the rules need only the latest
    window. `modes` is `intelligence.runtime.modes`. Step and cohort modes run only with a context,
    for the detectors that support them (`mean-shift`, `did`). `on_error`, when given, receives a
    detector's exception and the evaluation goes on without it; otherwise the exception propagates.
    """
    enabled = set(modes)
    catalogue = catalogue or load_catalogue()
    masked = apply_drain_mask(window, catalogue)
    if ctx is not None:
        params = params or RolloutParams()
        masked = apply_rollout_mask(masked, ctx, params=params, catalogue=catalogue, end=latest_ts(window))
        wanted = [m for m in (ALWAYS_ON_MODE, *ROLLOUT_MODES) if m in enabled]
    else:
        wanted = [ALWAYS_ON_MODE] if ALWAYS_ON_MODE in enabled else []
    found: list[Detection] = []
    for mode in wanted:
        for detector in detectors:
            if mode not in detector.modes:
                continue
            try:
                scored = detector.score(masked, ctx, mode)
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(detector.name, exc)
                continue
            found.extend(d for d in scored if d.risk >= min_risk)
    if ctx is not None:
        found = attribute(found, ctx, params=params, catalogue=catalogue)
    return sorted(found, key=lambda d: (-d.risk, d.detector, d.mode, d.entity_kind, d.entity))


class RuntimeEngine:
    """Detectors plus their refit schedule. Call it from one thread (the leader loop)."""

    def __init__(
        self,
        detectors: Sequence[Detector],
        *,
        window_seconds: int,
        modes: Iterable[Mode] = MODES,
        investigate: float = 0.6,
        pause: float = 0.8,
        raise_windows: int = 2,
        clear_windows: int = 5,
        min_risk: float = MIN_REPORTED_RISK,
        seed: int = 0,
        catalogue: Catalogue | None = None,
        rollout: RolloutParams | None = None,
    ) -> None:
        self.detectors = list(detectors)
        self.window_seconds = window_seconds
        self.modes = tuple(modes)
        self.investigate = investigate
        self.min_risk = min_risk
        self.seed = seed
        self.catalogue = catalogue or load_catalogue()
        self.rollout = with_window(rollout or RolloutParams(), window_seconds)
        # The modes' reference methods: always present for an enabled mode, never configured as
        # detectors (config.md, "Runtime detectors"). They run only with a RolloutContext.
        self.mode_detectors: list[Detector] = []
        if "step" in self.modes:
            self.mode_detectors.append(MeanShiftDetector(self.rollout, self.catalogue))
        if "cohort" in self.modes:
            self.mode_detectors.append(DidDetector(self.rollout, self.catalogue, seed=seed))
        self.recommender = Recommender(
            investigate=investigate,
            pause=pause,
            raise_windows=raise_windows,
            clear_windows=clear_windows,
            weights=self.rollout.weights,
        )
        self.errors: dict[str, str] = {}  # detector -> exception class, from the latest call
        self._fitted_at: dict[str, float] = {}
        # Points a detection at or above `investigate` named: kept out of the next fits, so a
        # detector does not learn an anomaly it flagged as normal (fit on clean history only).
        self._flagged: dict[SeriesKey, set[float]] = {}

    @classmethod
    def from_settings(
        cls,
        runtime: RuntimeConfig,
        *,
        cluster: str = "",
        data_dir: Path | None = None,
        seed: int = 0,
        catalogue: Catalogue | None = None,
    ) -> RuntimeEngine:
        """Build from `intelligence.runtime`. Raises registry.DetectorConfigError on a bad list."""
        context = BuildContext(
            window_seconds=runtime.window_seconds, cluster=cluster, data_dir=data_dir, catalogue=catalogue
        )
        return cls(
            build_detectors(runtime.detectors, context),
            window_seconds=runtime.window_seconds,
            modes=runtime.modes,
            investigate=runtime.thresholds.investigate,
            pause=runtime.thresholds.pause,
            raise_windows=runtime.hysteresis.raise_windows,
            clear_windows=runtime.hysteresis.clear_windows,
            seed=seed,
            catalogue=catalogue,
            rollout=RolloutParams.from_config(runtime.rollout, window_seconds=runtime.window_seconds),
        )

    # ------------------------------------------------------------ schedule

    def _scheduled(self) -> list[Detector]:
        return [d for d in self.detectors if isinstance(d, Scheduled)]

    def refit_due(self, now: float) -> bool:
        """True when a detector with a model was never fitted or its refit interval has passed."""
        for detector in self._scheduled():
            assert isinstance(detector, Scheduled)  # noqa: S101 - narrowed by _scheduled
            last = self._fitted_at.get(detector.name)
            if last is None or now - last >= detector.refit_seconds:
                return True
        return False

    def history_seconds(self) -> int:
        """How much trailing history `fit` wants (the longest detector history)."""
        spans = [d.history_seconds for d in self._scheduled() if isinstance(d, Scheduled)]
        return max(spans, default=0)

    def lookback_seconds(self, ctx: RolloutContext | None = None, now: float | None = None) -> int:
        """How much recent data `evaluate` wants: back to the last fit, plus two windows.

        With a context and `now`, also back to `preWindows` before the rollout started (step and
        cohort modes' reference), at most `MAX_ROLLOUT_LOOKBACK_SECONDS`.
        """
        spans = [d.refit_seconds for d in self._scheduled() if isinstance(d, Scheduled)]
        base = max(spans, default=0) + 2 * self.window_seconds
        if ctx is None or now is None:
            return base
        reference = (self.rollout.pre_windows + 1) * self.window_seconds
        rollout = int(now - epoch(ctx.started_at)) + reference
        return max(base, min(rollout, MAX_ROLLOUT_LOOKBACK_SECONDS))

    # ------------------------------------------------------------ fit and evaluate

    def fit(
        self, history: FeatureFrame, *, now: float, force: bool = False, ctx: RolloutContext | None = None
    ) -> list[str]:
        """Fit the detectors that are due (all with `force`) on drain-masked, clean history.

        Clean history leaves out three things: drain windows (masking, and with `ctx` the rollout
        mask), every point a detection at or above `investigate` named together with the window
        before it (the sustained score used both), and the history's newest window, which is scored
        before it is learned. So a detector never learns an anomaly it flagged, or one it has not
        judged yet. `history.attrs["run_ids"]` (E2: the fitting run ids) is passed on to the model
        metadata. Returns the names of the detectors fitted.
        """
        masked = apply_drain_mask(history, self.catalogue)
        if ctx is not None:
            masked = apply_rollout_mask(masked, ctx, params=self.rollout, catalogue=self.catalogue, end=now)
        clean = self._clean(masked, now)
        newest = latest_ts(clean)
        if newest is not None:
            clean = clean[epoch_seconds(clean) < newest].reset_index(drop=True)
        clean.attrs = {**clean.attrs, **history.attrs}
        fitted = []
        for detector in self._scheduled():
            assert isinstance(detector, Scheduled)  # noqa: S101 - narrowed by _scheduled
            last = self._fitted_at.get(detector.name)
            if not force and last is not None and now - last < detector.refit_seconds:
                continue
            try:
                detector.fit(clean, seed=self.seed)
            except Exception as exc:  # one detector must not stop the others (logged with traceback)
                self.errors[detector.name] = exc.__class__.__name__
                log.exception("detector %s: fit failed", detector.name)
                continue
            self._fitted_at[detector.name] = now
            fitted.append(detector.name)
        return fitted

    def evaluate(self, window: FeatureFrame, ctx: RolloutContext | None = None) -> list[Detection]:
        """`evaluate()` over this engine's detectors (plus the modes' reference methods with a
        context); remembers what it flagged for the next fit."""
        self.errors = {}

        def failed(name: str, exc: Exception) -> None:
            self.errors[name] = exc.__class__.__name__
            log.error("detector %s: score failed (%s)", name, exc.__class__.__name__)

        detections = evaluate(
            window,
            ctx,
            detectors=[*self.detectors, *self.mode_detectors] if ctx is not None else self.detectors,
            catalogue=self.catalogue,
            modes=self.modes,
            min_risk=self.min_risk,
            on_error=failed,
            params=self.rollout,
        )
        for detection in detections:
            if detection.risk < self.investigate:
                continue
            at = datetime.fromisoformat(detection.ts.replace("Z", "+00:00")).timestamp()
            for signal in detection.contributing_signals:
                key = (detection.entity_kind, signal.entity, signal.feature)
                self._flagged.setdefault(key, set()).update((at, at - self.window_seconds))
        return detections

    def recommend(
        self, ctx: RolloutContext, detections: Iterable[Detection], ts: str | None = None
    ) -> Recommendation:
        """This window's recommendation for `ctx` (recommend.Recommender: weights, thresholds,
        hysteresis). Call it once per window with what `evaluate(window, ctx)` returned."""
        return self.recommender.update(ctx, detections, ts)

    def build_context(
        self,
        history: Iterable[NodeListSnapshot],
        *,
        spec: RolloutSpec | None = None,
        step_events: Iterable[StepEvent] = (),
        cluster_api: bool = False,
        now: float | None = None,
    ) -> RolloutContext | None:
        """`rollout.build_rollout_context` with this engine's rollout parameters."""
        return build_rollout_context(
            history, spec=spec, step_events=step_events, cluster_api=cluster_api, now=now, params=self.rollout
        )

    def costs(self) -> dict[str, DetectorCost]:
        """Cost per detector; the modes' reference methods appear once they have scored a window,
        so the always-on report is unchanged outside rollouts."""
        costs = {d.name: d.cost() for d in self.detectors}
        for detector in self.mode_detectors:
            cost = detector.cost()
            if cost.windows:
                costs[detector.name] = cost
        return costs

    def _clean(self, frame: FeatureFrame, now: float) -> FeatureFrame:
        """`frame` without the flagged points; forgets flags older than the longest history."""
        horizon = now - self.history_seconds() - self.window_seconds
        for key in list(self._flagged):
            kept = {t for t in self._flagged[key] if t >= horizon}
            if kept:
                self._flagged[key] = kept
            else:
                del self._flagged[key]
        if not self._flagged or frame.empty:
            return frame
        flagged = pd.DataFrame(
            [(kind, entity, feature, t) for (kind, entity, feature), ts in self._flagged.items() for t in ts],
            columns=["entity_kind", "entity", "feature", "_t"],
        )
        flagged["_flag"] = True
        keyed = frame.assign(_t=np.round(epoch_seconds(frame), 3))
        flagged["_t"] = np.round(flagged["_t"].to_numpy(dtype=np.float64), 3)
        merged = keyed.merge(flagged, on=["entity_kind", "entity", "feature", "_t"], how="left")
        keep = merged["_flag"].isna().to_numpy()
        return frame[keep].reset_index(drop=True)

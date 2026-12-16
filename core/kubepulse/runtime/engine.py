"""Always-on runtime evaluation: rules plus baseline mode (core-service skill, "Runtime evaluation").

`evaluate(window, ctx, detectors=...)` is a pure function of the FeatureFrame and the detectors'
fitted models: it drain-masks the frame, scores it in baseline mode, and returns the detections
with `risk >= 0.3`, most severe first. Scoring the same window again gives the same detections
with the same ids.

`RuntimeEngine` holds the detectors and their refit schedule for the leader loop:

    engine = RuntimeEngine.from_settings(settings.intelligence.runtime, cluster=..., data_dir=...)
    extractor = FeatureExtractor(client, window_seconds=..., providers=...)
    every windowSeconds (blocking calls: run them with asyncio.to_thread):
        now = time.time()
        if engine.refit_due(now):
            engine.fit(extractor.extract(now - engine.history_seconds(), now), now=now)
        detections = engine.evaluate(extractor.extract(now - engine.lookback_seconds(), now))

Step and cohort modes (a RolloutContext) are the next slice. Until then a context is accepted, the
always-on detections are still returned (with `rollout_id` and `step_id` None), and a one-time
log line says the rollout modes are not built.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd

from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import SeriesKey, epoch_seconds, latest_ts
from kubepulse.runtime.masking import apply_drain_mask
from kubepulse.runtime.registry import BuildContext, build_detectors
from kubepulse.runtime.risk import MIN_REPORTED_RISK
from kubepulse.runtime.types import (
    MODES,
    Detection,
    Detector,
    DetectorCost,
    FeatureFrame,
    Mode,
    RolloutContext,
    Scheduled,
)
from kubepulse.service.settings import RuntimeConfig

log = logging.getLogger(__name__)

ALWAYS_ON_MODE: Final[Mode] = "baseline"
_logged: set[str] = set()


def _once(key: str, message: str) -> None:
    if key not in _logged:
        _logged.add(key)
        log.warning(message)


def evaluate(
    window: FeatureFrame,
    ctx: RolloutContext | None = None,
    *,
    detectors: Sequence[Detector],
    catalogue: Catalogue | None = None,
    modes: Iterable[Mode] = MODES,
    min_risk: float = MIN_REPORTED_RISK,
    on_error: Callable[[str, Exception], None] | None = None,
) -> list[Detection]:
    """Detections for the window's latest timestamp, most severe first.

    `window` should reach back to the detectors' last fit (`RuntimeEngine.lookback_seconds`);
    the rules need only the latest window. `modes` is `intelligence.runtime.modes`: without
    `baseline` the always-on evaluation returns nothing. `on_error`, when given, receives a
    detector's exception and the evaluation goes on without it; otherwise the exception propagates.
    """
    if ctx is not None:
        _once(
            "rollout-modes", "step and cohort modes are not implemented yet; scoring rules and baseline only"
        )
    if ALWAYS_ON_MODE not in set(modes):
        return []
    catalogue = catalogue or load_catalogue()
    masked = apply_drain_mask(window, catalogue)
    found: list[Detection] = []
    for detector in detectors:
        if ALWAYS_ON_MODE not in detector.modes:
            continue
        try:
            scored = detector.score(masked, None, ALWAYS_ON_MODE)
        except Exception as exc:
            if on_error is None:
                raise
            on_error(detector.name, exc)
            continue
        found.extend(d for d in scored if d.risk >= min_risk)
    return sorted(found, key=lambda d: (-d.risk, d.detector, d.entity_kind, d.entity))


class RuntimeEngine:
    """Detectors plus their refit schedule. Call it from one thread (the leader loop)."""

    def __init__(
        self,
        detectors: Sequence[Detector],
        *,
        window_seconds: int,
        modes: Iterable[Mode] = MODES,
        investigate: float = 0.6,
        min_risk: float = MIN_REPORTED_RISK,
        seed: int = 0,
        catalogue: Catalogue | None = None,
    ) -> None:
        self.detectors = list(detectors)
        self.window_seconds = window_seconds
        self.modes = tuple(modes)
        self.investigate = investigate
        self.min_risk = min_risk
        self.seed = seed
        self.catalogue = catalogue or load_catalogue()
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
            seed=seed,
            catalogue=catalogue,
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

    def lookback_seconds(self) -> int:
        """How much recent data `evaluate` wants: back to the last fit, plus two windows."""
        spans = [d.refit_seconds for d in self._scheduled() if isinstance(d, Scheduled)]
        return max(spans, default=0) + 2 * self.window_seconds

    # ------------------------------------------------------------ fit and evaluate

    def fit(self, history: FeatureFrame, *, now: float, force: bool = False) -> list[str]:
        """Fit the detectors that are due (all with `force`) on drain-masked, clean history.

        Clean history leaves out three things: drain windows (masking), every point a detection at
        or above `investigate` named together with the window before it (the sustained score used
        both), and the history's newest window, which is scored before it is learned. So a
        detector never learns an anomaly it flagged, or one it has not judged yet.
        `history.attrs["run_ids"]` (E2: the fitting run ids) is passed on to the model metadata.
        Returns the names of the detectors fitted.
        """
        clean = self._clean(apply_drain_mask(history, self.catalogue), now)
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
        """`evaluate()` over this engine's detectors; remembers what it flagged for the next fit."""
        self.errors = {}

        def failed(name: str, exc: Exception) -> None:
            self.errors[name] = exc.__class__.__name__
            log.error("detector %s: score failed (%s)", name, exc.__class__.__name__)

        detections = evaluate(
            window,
            ctx,
            detectors=self.detectors,
            catalogue=self.catalogue,
            modes=self.modes,
            min_risk=self.min_risk,
            on_error=failed,
        )
        for detection in detections:
            if detection.risk < self.investigate:
                continue
            at = datetime.fromisoformat(detection.ts.replace("Z", "+00:00")).timestamp()
            for signal in detection.contributing_signals:
                key = (detection.entity_kind, signal.entity, signal.feature)
                self._flagged.setdefault(key, set()).update((at, at - self.window_seconds))
        return detections

    def costs(self) -> dict[str, DetectorCost]:
        return {d.name: d.cost() for d in self.detectors}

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

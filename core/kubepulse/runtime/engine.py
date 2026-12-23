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

**Refits at scale** (data-formats §5, "Fit history"): the leader asks `fit_plan(nodes)` for the fit
step and the features a fit uses, extracts only those at that step, and passes the step to `fit`:

    plan = engine.fit_plan(len(nodes))
    history = extractor.extract(now - engine.history_seconds(), now, step=plan.step,
                                features=plan.features, stop=stop)
    engine.fit(history, now=now, step=plan.step, stop=stop)

**Definition fingerprints** (data-formats §5): `refit_due` asks every detector with a model to
`discard_stale` the models fitted under a feature definition the catalogue no longer has; a
detector that discarded any is due at once. Flagged points keep the fingerprint they were flagged
under and are forgotten when it changes. `use_catalogue` swaps the catalogue everywhere.

**Filled rows** (data-formats §5, "NodeReport fallback"): rows the extractor took from the
NodeReports because the metrics store had none (`frame.filled_rows`) are scored like any other,
and `evaluate` marks the signals whose point they are (`risk.with_sources`). Every fit leaves them
out, as it does drain windows and flagged points.

**Large-cluster mode** (data-formats §5, "Large-cluster mode"): with a context, core may pass a
`SampleFrame` (the sampled nodes' rollout features over the rollout's span, from
`FeatureExtractor.extract_sample`, and the `sampling.RolloutSample` it was read for). The modes'
methods then score it, `mean-shift` over the median sample's rows and `did` over the cohort
sample's, and the configured detectors score the window as always:

    sample = sampling.rollout_sample(ctx, end=..., size=..., params=engine.rollout)
    frame = extractor.extract_sample(now - engine.lookback_seconds(ctx, now), now,
                                     nodes=sample.nodes, features=engine.sample_features())
    detections = engine.evaluate(window, ctx, sample=SampleFrame(frame, sample))
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Protocol, runtime_checkable

import numpy as np
import numpy.typing as npt
import pandas as pd

from kubepulse.runtime.detectors.did import DidDetector
from kubepulse.runtime.detectors.mean_shift import MeanShiftDetector
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import (
    SeriesKey,
    ensure_normalized,
    epoch_seconds,
    filled_rows,
    latest_ts,
    rows_at,
)
from kubepulse.runtime.masking import (
    apply_drain_mask,
    apply_rollout_mask,
    drain_drop,
    drain_grace_seconds,
    rollout_drop,
)
from kubepulse.runtime.recommend import Recommender, attribute
from kubepulse.runtime.registry import BuildContext, build_detectors
from kubepulse.runtime.risk import MIN_REPORTED_RISK, with_sources
from kubepulse.runtime.rollout import (
    NodeListSnapshot,
    NodeTimeline,
    RolloutParams,
    RolloutSpec,
    StepEvent,
    build_rollout_context,
    epoch,
    with_window,
)
from kubepulse.runtime.sampling import RolloutSample, only_nodes
from kubepulse.runtime.types import (
    MODES,
    Detection,
    Detector,
    DetectorCost,
    FeatureFrame,
    Interrupted,
    Mode,
    Recommendation,
    RolloutContext,
    Scheduled,
    StopFlag,
)
from kubepulse.service.settings import RuntimeConfig

log = logging.getLogger(__name__)

ALWAYS_ON_MODE: Final[Mode] = "baseline"
ROLLOUT_MODES: Final[tuple[Mode, ...]] = ("step", "cohort")
MAX_ROLLOUT_LOOKBACK_SECONDS: Final = 24 * 3600
# Points a refit's history may hold (data-formats §5, "Fit history"): about 40 bytes each in the
# frame, plus transient copies while it is masked and split into series.
FIT_POINT_BUDGET: Final = 1_000_000
_TS_BITS: Final = 41  # milliseconds since the frame's first timestamp: about 70 years


@runtime_checkable
class _UsesCatalogue(Protocol):
    """A detector that reads the feature catalogue (`use_catalogue` replaces it)."""

    catalogue: Catalogue


@dataclass(frozen=True)
class SampleFrame:
    """A large-cluster sample frame and the samples it was read for (module docstring)."""

    frame: FeatureFrame
    sample: RolloutSample

    def frames(self) -> dict[str, FeatureFrame]:
        """The frame each mode's method scores, by detector name."""
        return {
            MeanShiftDetector.name: only_nodes(self.frame, self.sample.median),
            DidDetector.name: only_nodes(self.frame, self.sample.cohort),
        }


@dataclass(frozen=True)
class FitPlan:
    """What one refit reads: the fit step (seconds), the features, and the points it expects."""

    step: int
    features: tuple[str, ...]
    points: int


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
    grace_seconds: float | None = None,
    frames: Mapping[str, FeatureFrame] | None = None,
) -> list[Detection]:
    """Detections for the window's latest timestamp, most severe first.

    `window` should reach back to the detectors' last fit and, with a context, to the rollout's
    reference period (`RuntimeEngine.lookback_seconds(ctx, now)`); the rules need only the latest
    window. `modes` is `intelligence.runtime.modes`. Step and cohort modes run only with a context,
    for the detectors that support them (`mean-shift`, `did`). `on_error`, when given, receives a
    detector's exception and the evaluation goes on without it; otherwise the exception propagates.
    `grace_seconds` is the churn grace (`masking.drain_grace_seconds` of the window by default).
    Signals whose point the window filled from another source (`frame.filled_rows`) are marked.
    `frames` (large-cluster mode, with a context) gives a detector, by name, another frame to score
    instead of `window`; it is masked the same way.
    """
    enabled = set(modes)
    catalogue = catalogue or load_catalogue()
    params = params or RolloutParams()
    grace = grace_seconds if grace_seconds is not None else drain_grace_seconds(params.window_seconds)
    masked = apply_drain_mask(window, catalogue, grace_seconds=grace)
    own: dict[str, FeatureFrame] = {}
    if ctx is not None:
        masked = apply_rollout_mask(masked, ctx, params=params, catalogue=catalogue, end=latest_ts(window))
        wanted = [m for m in (ALWAYS_ON_MODE, *ROLLOUT_MODES) if m in enabled]
        for name, other in (frames or {}).items():
            other = apply_drain_mask(other, catalogue, grace_seconds=grace)
            own[name] = apply_rollout_mask(
                other, ctx, params=params, catalogue=catalogue, end=latest_ts(window)
            )
    else:
        wanted = [ALWAYS_ON_MODE] if ALWAYS_ON_MODE in enabled else []
    found: list[Detection] = []
    for mode in wanted:
        for detector in detectors:
            if mode not in detector.modes:
                continue
            try:
                scored = detector.score(own.get(detector.name, masked), ctx, mode)
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(detector.name, exc)
                continue
            found.extend(d for d in scored if d.risk >= min_risk)
    if ctx is not None:
        found = attribute(found, ctx, params=params, catalogue=catalogue)
    filled = filled_rows(window)
    if filled is not None:
        found = [with_sources(d, filled) for d in found]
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
        for detector in self.detectors:  # configured detectors with a cohort mode (isolation-forest)
            configure = getattr(detector, "configure_rollout", None)
            if callable(configure):
                configure(self.rollout)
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
        self.last_fit_step: int | None = None  # the step of the latest completed refit
        self._fitted_at: dict[str, float] = {}
        self._budget_warned = False
        # Points a detection at or above `investigate` named: kept out of the next fits, so a
        # detector does not learn an anomaly it flagged as normal (fit on clean history only).
        # `restore_flags` rebuilds them from stored detections when a leader term starts.
        self._flagged: dict[SeriesKey, set[float]] = {}
        # The definition fingerprint each series' flags were set under (data-formats §5); flags of
        # a series whose feature definition changed since are forgotten.
        self._flag_defs: dict[SeriesKey, str | None] = {}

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
        """True when a detector with a model was never fitted, its refit interval has passed, or
        it just discarded models fitted under a feature definition that changed (it is then due at
        once, not at its next interval)."""
        due = False
        for detector in self._scheduled():
            assert isinstance(detector, Scheduled)  # noqa: S101 - narrowed by _scheduled
            discard = getattr(detector, "discard_stale", None)
            stale = discard() if callable(discard) else frozenset()
            if stale:
                log.warning(
                    "detector %s: the definition of %s changed since its fit; models discarded, refitting",
                    detector.name,
                    ", ".join(sorted(stale)),
                )
                self._fitted_at.pop(detector.name, None)
            last = self._fitted_at.get(detector.name)
            if last is None or now - last >= detector.refit_seconds:
                due = True
        return due

    def use_catalogue(self, catalogue: Catalogue) -> None:
        """Use `catalogue` from now on: the engine, the modes' methods and every configured detector
        that holds one. Models and flags fitted under a feature definition that changed are dropped
        at the next `refit_due` and fit, and never score meanwhile (data-formats §5, "Definition
        fingerprints")."""
        self.catalogue = catalogue
        for detector in [*self.detectors, *self.mode_detectors]:
            if isinstance(detector, _UsesCatalogue):
                detector.catalogue = catalogue

    def history_seconds(self) -> int:
        """How much trailing history `fit` wants (the longest detector history)."""
        spans = [d.history_seconds for d in self._scheduled() if isinstance(d, Scheduled)]
        return max(spans, default=0)

    def lookback_seconds(self, ctx: RolloutContext | None = None, now: float | None = None) -> int:
        """How much recent data `evaluate` wants: back to the last fit, and the forecasters' context
        (`context_seconds`), plus two windows.

        With a context and `now`, also back to `preWindows` before the rollout started (step and
        cohort modes' reference), at most `MAX_ROLLOUT_LOOKBACK_SECONDS`.
        """
        spans = [d.refit_seconds for d in self._scheduled() if isinstance(d, Scheduled)]
        spans += [int(getattr(d, "context_seconds", 0)) for d in self.detectors]
        base = max(spans, default=0) + 2 * self.window_seconds
        if ctx is None or now is None:
            return base
        reference = (self.rollout.pre_windows + 1) * self.window_seconds
        rollout = int(now - epoch(ctx.started_at)) + reference
        return max(base, min(rollout, MAX_ROLLOUT_LOOKBACK_SECONDS))

    def fit_features(self) -> tuple[str, ...]:
        """The features a refit reads: what the scheduled detectors model plus the mask inputs."""
        names = set(self.catalogue.mask_features)
        for detector in self._scheduled():
            assert isinstance(detector, Scheduled)  # noqa: S101 - narrowed by _scheduled
            names |= detector.fit_features
        return tuple(sorted(names))

    def fit_steps(self) -> tuple[int, ...]:
        """The fit steps every scheduled detector accepts, finest first (at least the window)."""
        accepted: set[int] | None = None
        for detector in self._scheduled():
            assert isinstance(detector, Scheduled)  # noqa: S101 - narrowed by _scheduled
            steps = set(detector.fit_steps())
            accepted = steps if accepted is None else accepted & steps
        return tuple(sorted(accepted or {self.window_seconds}))

    def fit_plan(self, nodes: int) -> FitPlan:
        """The fit step and features for a cluster of `nodes` nodes (data-formats §5, "Fit history").

        The step is the finest accepted one whose history holds at most `FIT_POINT_BUDGET` points
        (queried series only: provider samples are bounded by their 2-hour retention), else the
        coarsest, with a warning once.
        """
        features = self.fit_features()
        node_series = cluster_series = 0
        for name in features:
            feature = self.catalogue.get(name)
            node_series += "node" in feature.queries
            cluster_series += "cluster" in feature.queries
        series = max(0, nodes) * node_series + cluster_series
        history = self.history_seconds()
        steps = self.fit_steps()
        for step in steps:
            points = series * (history // step + 1)
            if points <= FIT_POINT_BUDGET:
                return FitPlan(step, features, points)
        step = steps[-1]
        points = series * (history // step + 1)
        if not self._budget_warned:
            self._budget_warned = True
            log.warning(
                "runtime: a refit of %d nodes reads %d points at the coarsest fit step (%d s), over the "
                "budget of %d",
                nodes,
                points,
                step,
                FIT_POINT_BUDGET,
            )
        return FitPlan(step, features, points)

    # ------------------------------------------------------------ fit and evaluate

    def fit(
        self,
        history: FeatureFrame,
        *,
        now: float,
        force: bool = False,
        ctx: RolloutContext | None = None,
        step: int | None = None,
        stop: StopFlag | None = None,
    ) -> list[str]:
        """Fit the detectors that are due (all with `force`) on drain-masked, clean history.

        Clean history leaves out four things: drain windows (masking, and with `ctx` the rollout
        mask), every point a detection at or above `investigate` named together with the window
        before it (the sustained score used both), the rows filled from another source than the
        metrics store (`frame.filled_rows`: scored, never fitted), and the history's newest window,
        which is scored before it is learned. So a detector never learns an anomaly it flagged, one
        it has not judged yet, or a value the store never held. `history.attrs["run_ids"]` (E2: the
        fitting run ids) is passed on to the model metadata. Returns the names of the detectors
        fitted.

        `step` is the fit step (`fit_plan`; from the frame's node count when None). With a step F
        coarser than the window W, the drain grace grows by F - W (the mask inputs were sampled
        every F) and a flagged point also leaves out the first F-grid point at or after it. `stop`
        is checked between detectors and passed on; it raises `Interrupted`, and a detector it
        interrupted keeps its models and stays due.
        """
        frame = ensure_normalized(history)
        if step is None:
            step = self.fit_plan(_node_count(frame)).step
        drop = drain_drop(
            frame,
            self.catalogue,
            grace_seconds=drain_grace_seconds(self.window_seconds) + (step - self.window_seconds),
        )
        if ctx is not None:
            drop |= rollout_drop(frame, ctx, params=self.rollout, catalogue=self.catalogue, end=now)
        drop |= self._flag_drop(frame, now, step)
        filled = filled_rows(history)
        if filled is not None:
            drop |= rows_at(frame, filled.points)
        keep = ~drop
        if keep.any():
            seconds = epoch_seconds(frame)
            keep &= seconds < seconds[keep].max()
        clean = frame[keep].reset_index(drop=True)
        del keep, drop
        clean.attrs = {**clean.attrs, **history.attrs}
        fitted = []
        for detector in self._scheduled():
            assert isinstance(detector, Scheduled)  # noqa: S101 - narrowed by _scheduled
            last = self._fitted_at.get(detector.name)
            if not force and last is not None and now - last < detector.refit_seconds:
                continue
            if stop is not None and stop():
                raise Interrupted("refit stopped")
            try:
                detector.fit(clean, seed=self.seed, step=step, stop=stop)
            except Interrupted:
                raise
            except Exception as exc:  # one detector must not stop the others (logged with traceback)
                self.errors[detector.name] = exc.__class__.__name__
                log.exception("detector %s: fit failed", detector.name)
                continue
            self._fitted_at[detector.name] = now
            fitted.append(detector.name)
        self.last_fit_step = step
        return fitted

    def sample_features(self) -> tuple[str, ...]:
        """What a large-cluster sample frame holds: the rollout features and the mask inputs."""
        return tuple(sorted(self.catalogue.rollout_features | self.catalogue.mask_features))

    def evaluate(
        self, window: FeatureFrame, ctx: RolloutContext | None = None, *, sample: SampleFrame | None = None
    ) -> list[Detection]:
        """`evaluate()` over this engine's detectors (plus the modes' reference methods with a
        context); remembers what it flagged for the next fit. `sample` (large-cluster mode, with a
        context) is what the modes' methods score instead of `window` (module docstring)."""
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
            grace_seconds=drain_grace_seconds(self.window_seconds),
            frames=sample.frames() if sample is not None and ctx is not None else None,
        )
        for detection in detections:
            if detection.risk >= self.investigate:
                self._flag(
                    detection.entity_kind,
                    detection.ts,
                    [(signal.entity, signal.feature) for signal in detection.contributing_signals],
                )
        return detections

    def restore_flags(self, detections: Iterable[Mapping[str, Any]], now: float) -> int:
        """Flag the points that stored §5 detections named (risk at or above `investigate`).

        Called when a leader term starts, with the stored detections of the last history, so a
        restart or a new leader never fits on anomalies flagged before. Returns how many detections
        were used; malformed ones are skipped. A stored detection carries no definition fingerprint,
        so its flags are taken to be under the current definition (a stale flag only leaves a point
        out of a fit; data-formats §5, "Definition fingerprints").
        """
        used = 0
        for doc in detections:
            try:
                risk = float(doc["risk"])
                pairs = [(str(s["entity"]), str(s["feature"])) for s in doc.get("contributing_signals") or []]
                if risk < self.investigate or not pairs:
                    continue
                self._flag(str(doc["entity_kind"]), str(doc["ts"]), pairs)
            except (KeyError, TypeError, ValueError):
                continue
            used += 1
        self._prune_flags(now)
        return used

    def flagged_points(self) -> dict[SeriesKey, tuple[float, ...]]:
        """The flagged points by series (POSIX seconds, sorted): what the next fit leaves out.
        Flags set under a feature definition that has changed since are not listed."""
        return {
            key: tuple(sorted(times))
            for key, times in sorted(self._flagged.items())
            if self._flag_defs.get(key) == self.catalogue.fingerprint(key[2])
        }

    def _flag(self, entity_kind: str, ts: str, pairs: Iterable[tuple[str, str]]) -> None:
        at = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        for entity, feature in pairs:
            key = (entity_kind, entity, feature)
            definition = self.catalogue.fingerprint(feature)
            if key in self._flag_defs and self._flag_defs[key] != definition:
                self._flagged.pop(key, None)  # flagged under the old definition: forgotten
            self._flag_defs[key] = definition
            self._flagged.setdefault(key, set()).update((at, at - self.window_seconds))

    def recommend(
        self, ctx: RolloutContext, detections: Iterable[Detection], ts: str | None = None
    ) -> Recommendation:
        """This window's recommendation for `ctx` (recommend.Recommender: weights, thresholds,
        hysteresis). Call it once per window with what `evaluate(window, ctx)` returned."""
        return self.recommender.update(ctx, detections, ts)

    def build_context(
        self,
        history: Iterable[NodeListSnapshot] | NodeTimeline | None,
        *,
        spec: RolloutSpec | None = None,
        step_events: Iterable[StepEvent] = (),
        cluster_api: bool = False,
        now: float | None = None,
    ) -> RolloutContext | None:
        """`rollout.build_rollout_context` with this engine's rollout parameters (a snapshot list or
        the node history's `NodeTimeline`)."""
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

    def _prune_flags(self, now: float) -> None:
        """Forget flags older than the longest history (a fault outlasting it becomes the norm),
        and every flag of a series whose feature definition changed since it was flagged."""
        horizon = now - self.history_seconds() - self.window_seconds
        current = self.catalogue.fingerprints()
        for key in list(self._flagged):
            kept = {t for t in self._flagged[key] if t >= horizon}
            if kept and self._flag_defs.get(key) == current.get(key[2]):
                self._flagged[key] = kept
            else:
                del self._flagged[key]
                self._flag_defs.pop(key, None)

    def _flag_drop(self, frame: FeatureFrame, now: float, step: int) -> npt.NDArray[np.bool_]:
        """Rows of `frame` (normalised) at flagged points. A flagged time t marks the first point at
        or after it on the `step` grid (t itself at the window step). One `isin` over integer
        (series, millisecond) keys, so its cost does not grow with the number of flags."""
        self._prune_flags(now)
        drop = np.zeros(len(frame), dtype=bool)
        if not self._flagged or frame.empty:
            return drop
        codes: list[npt.NDArray[np.int64]] = []
        lookup: list[dict[str, int]] = []
        for column in ("entity_kind", "entity", "feature"):
            column_codes, uniques = pd.factorize(frame[column].to_numpy(dtype=object))
            codes.append(np.asarray(column_codes, dtype=np.int64))
            lookup.append({str(u): i for i, u in enumerate(uniques)})
        sizes = [len(table) for table in lookup]
        combined = (codes[0] * sizes[1] + codes[1]) * sizes[2] + codes[2]
        seconds = epoch_seconds(frame)
        base = float(seconds.min())
        row_keys = (combined << _TS_BITS) | np.rint((seconds - base) * 1000.0).astype(np.int64)
        wanted: list[int] = []
        for (kind, entity, feature), times in self._flagged.items():
            try:
                code = (lookup[0][kind] * sizes[1] + lookup[1][entity]) * sizes[2] + lookup[2][feature]
            except KeyError:
                continue
            marks = np.ceil(np.asarray(sorted(times), dtype=np.float64) / step) * step
            offsets = np.rint((marks - base) * 1000.0).astype(np.int64)
            offsets = offsets[(offsets >= 0) & (offsets < (1 << _TS_BITS))]
            wanted.extend(((code << _TS_BITS) | offsets).tolist())
        if wanted:
            drop = np.isin(row_keys, np.asarray(wanted, dtype=np.int64))
        return drop


def _node_count(frame: FeatureFrame) -> int:
    if frame.empty:
        return 0
    return int(frame.loc[frame["entity_kind"] == "node", "entity"].nunique())

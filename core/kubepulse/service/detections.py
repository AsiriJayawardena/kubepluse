"""Always-on runtime evaluation: the leader's detection loop (core-service skill, "Controllers").

Every `intelligence.runtime.windowSeconds` the leader reads the features from the metrics store
(`runtime.features.FeatureExtractor`), refits the detectors when they are due and scores the
newest window (`runtime.engine.RuntimeEngine`). New detections are stored and published as SSE
`detection.created`; a detection already stored (same id: detector, mode, entity, window) is
skipped, so a restart or a new leader never duplicates one.

The library's calls block (a refit on kind takes about 10 s) and the engine and the extractor
are not thread-safe, so all of it runs on ONE dedicated worker thread, never on the event loop and
never on two threads. When the metrics store is unreachable the window is skipped and counted;
the loop itself never stops. After `PERSISTENT_FAILURES` windows in a row that were skipped or
failed it is reported in `/readyz` `checks.loops.failing` (never as stopped).

`SERIES_FEATURE` is the one table that maps a runtime feature to the series-catalogue feature that
charts it (api.md, "Runtime detections").

Rollouts (`service/rollouts.py`, `RolloutTracker`): each window first plans what to watch (event
loop), then builds the rollout context on the same worker thread. While a rollout is watched, the
window is scored WITH the context (step and cohort modes, attribution, a recommendation) instead of
the always-on call, so every window is scored once; otherwise the always-on path runs unchanged.
The tracker then stores the window and writes the RolloutMonitor status. Tracking needs no metrics
store: without one a rollout is tracked but not scored.

Refits (data-formats §5, "Fit history"): the engine's `fit_plan` for the cache's node count says
which features to read and at which step, and the extractor queries the nodes in batches when one
answer would be too large. Each leader term has its own stop event, set when the term ends (and by
`close`); the extraction and the fit check it, so a refit never outlives its term. When a term
starts, the points that stored detections flagged are restored into the engine before its first
fit (config.md, "The evaluation loop").

Late windows (config.md, "The evaluation loop"; data-formats §5 "Late windows"): a window skipped
because the metrics store did not answer is kept, with its rollout context, for at most
`backfill.maxMinutes` (at most `backfill.maxWindows`, the newest). Each window first scores the kept
ones, oldest first, each as of its own end and through the same `_work`, so models, flags and
hysteresis see the windows in order; then the current one. A kept window that still finds the store
unreachable ends the replay and the current window is skipped (and kept) without querying again.
Late detections keep their window's `ts` and are stored with `late: true` and `evaluated_at`. A late
rollout window stores its recommendation row (`RolloutTracker.record_late`); the current window's
`apply` announces the net change once, with the last late recommendation when it is not scored
itself. A term starts with nothing kept.

Large-cluster mode (config.md "Large-cluster mode (core)"; data-formats §5 "Large-cluster mode"):
while it is on, node queries that join through `kube_pod_info` go out once per time chunk over every
node, and a watched rollout's window reads two frames: the base frame (every node, the always-on
lookback) for the configured detectors, and a sample frame (`runtime.sampling`; the sampled nodes'
rollout features over the rollout's span) for step and cohort modes' methods. An injected extractor
without `extract_sample` gets the full frame, as with the mode off.

NodeReport fallback (config.md "The evaluation loop"; data-formats §5): with
`intelligence.runtime.nodeReportFallback`, the extractor fills the probe features of nodes the store
has no sample of from their NodeReports (`service/probereports.py`). The engine scores those rows,
never fits them, and marks the detections they produce. Each scored window counts its fills at its
own end in `kubepulse_core_feature_fallback_total` and `/readyz` `checks.detectors.fallback`.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from kubepulse.runtime.engine import RuntimeEngine, SampleFrame
from kubepulse.runtime.features import (
    FallbackSource,
    FeatureExtractor,
    FrameSource,
    SampleSource,
    drain_state_provider,
    heartbeat_provider,
)
from kubepulse.runtime.frame import align_down, filled_rows, iso, latest_ts
from kubepulse.runtime.recommend import HysteresisState
from kubepulse.runtime.registry import DetectorConfigError
from kubepulse.runtime.sampling import rollout_sample
from kubepulse.runtime.types import Detection, Interrupted, RolloutContext
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.metrics import (
    DETECTIONS,
    DETECTOR_EVAL_SECONDS,
    DETECTOR_FIT_SECONDS,
    DETECTOR_WINDOWS,
    FEATURE_FALLBACK,
    LATE_WINDOWS_DROPPED,
)
from kubepulse.service.promql import PromqlClient, PromqlError
from kubepulse.service.rollouts import RolloutPlan, RolloutTracker, hysteresis_doc
from kubepulse.service.settings import RuntimeConfig
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

__all__ = [
    "PERSISTENT_FAILURES",
    "SERIES_FEATURE",
    "DetectionLoop",
    "DetectorConfigError",
    "api_detection",
    "api_detections",
]

PERSISTENT_FAILURES: Final = 5


class LargeClusterSwitch(Protocol):
    """`service.largecluster.LargeClusterMode`, structurally."""

    @property
    def active(self) -> bool: ...

    sample_nodes: int


# Runtime feature (runtime/features.yaml) -> series-catalogue feature (service/series.py) that
# charts it; None where the catalogue has no matching series.
SERIES_FEATURE: Final[Mapping[str, str | None]] = {
    "probe_cross_node_success": "probe_success:cross_node_pod",
    "probe_dns_success": "probe_success:dns",
    "probe_large_payload_success": "probe_success:large_payload",
    "cpu_saturation": "node_cpu",
    "memory_pressure": "node_memory",
    "pod_restart_rate": "pod_restarts",
    "container_restarts_max": "pod_restarts",  # the node's restarts include the worst container's
    "node_ready": None,
    "agent_silent": None,
    "pending_pods": None,
    "oom_kills_rate": None,
}


def _failed(what: str, exc: BaseException) -> None:
    """Log a failure the loop survives: the warning names the exception class only (a message may
    carry a URL or label values); the traceback goes to debug, so a broken window can be traced."""
    log.warning("%s (%s)", what, exc.__class__.__name__)
    log.debug("%s", what, exc_info=exc)


def api_detection(doc: Mapping[str, Any]) -> dict[str, Any]:
    """The API form of a stored §5 detection: each signal gains `series_feature`."""
    out = dict(doc)
    out["contributing_signals"] = [
        {**dict(s), "series_feature": SERIES_FEATURE.get(str(s.get("feature")))}
        for s in doc.get("contributing_signals") or []
    ]
    return out


def api_detections(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [api_detection(d) for d in docs]


def event_data(doc: Mapping[str, Any]) -> dict[str, Any]:
    """SSE `detection.created` data (api.md): `rollout_id` is null outside a rollout; `late` is true
    for a window scored after the metrics store came back."""
    data = {k: doc[k] for k in ("id", "ts", "detector", "entity_kind", "entity", "risk")}
    data["rollout_id"] = doc.get("rollout_id")
    data["late"] = bool(doc.get("late"))
    return data


@dataclass
class WindowOutcome:
    detections: list[dict[str, Any]]
    fit_seconds: float | None
    eval_seconds: float
    recommendation: dict[str, Any] | None = None  # §5 Recommendation, with a rollout context only
    hysteresis: dict[str, Any] | None = None  # the recommender's state after this window


@dataclass(frozen=True)
class KeptWindow:
    """A window skipped while the metrics store did not answer, kept for a late score."""

    now: float  # the loop's clock when the window was due: its end, before alignment to the step
    ctx: RolloutContext | None  # the rollout context it was to be scored with
    restore: HysteresisState | None  # the stored hysteresis a new term takes over first


Replay = Literal["done", "store", "stopped"]


@dataclass
class ReplayResult:
    """What the replay of kept windows left for the current window."""

    status: Replay = "done"
    # rollout id -> (recommendation, hysteresis) of its last late window
    late: dict[str, tuple[dict[str, Any], dict[str, Any] | None]] = field(default_factory=dict)
    restored: set[str] = field(default_factory=set)  # rollouts whose recommender state a late window set


class DetectionLoop:
    """The evaluation loop and its state. Built by `CoreService`; `run` is a leader task."""

    def __init__(
        self,
        runtime: RuntimeConfig,
        *,
        store: Store,
        promql: PromqlClient | None,
        heartbeats: HeartbeatTracker,
        node_names: Callable[[], list[str]],
        drain_states: Callable[[], Mapping[str, tuple[bool, bool]]],
        publish: Callable[[str, Any], None],
        cluster: str = "",
        data_dir: Path | None = None,
        clock: Callable[[], float] = time.time,
        engine: RuntimeEngine | None = None,
        extractor: FrameSource | None = None,
        rollouts: RolloutTracker | None = None,
        fallback: FallbackSource | None = None,
        large_cluster: LargeClusterSwitch | None = None,
    ) -> None:
        """`fallback` is the NodeReport source (`service/probereports.py`); it is used only with
        `intelligence.runtime.nodeReportFallback` (an injected `extractor` brings its own).
        `large_cluster` is core's large-cluster mode (module docstring); without it the mode is off."""
        self.runtime = runtime
        self.store = store
        self.publish = publish
        self.clock = clock
        self.rollouts = rollouts
        self.window_seconds = runtime.window_seconds
        self.node_names = node_names
        # Raises DetectorConfigError on a bad detectors list: core refuses to start.
        self.engine = engine or RuntimeEngine.from_settings(
            runtime, cluster=cluster, data_dir=data_dir, seed=0
        )
        # The NodeReport fallback (data-formats §5): on by default, and only with a source.
        self.fallback = fallback if runtime.node_report_fallback else None
        self.large_cluster = large_cluster
        self.extractor: FrameSource = extractor or FeatureExtractor(
            promql,
            window_seconds=runtime.window_seconds,
            providers={
                "heartbeat": heartbeat_provider(heartbeats, node_names),
                "drain_state": drain_state_provider(drain_states),
            },
            nodes=node_names,
            fallback=self.fallback,
            large=self._large_active,
        )
        # Without a metrics store there is nothing to score (config.md, "Runtime detectors").
        self.scoring = bool(runtime.enabled and (promql is not None or extractor is not None))
        # The always-on evaluation (baseline mode outside rollouts).
        self.enabled = self.scoring and "baseline" in runtime.modes
        # Rollout tracking (service/rollouts.py) needs the cache and the store, not a metrics store.
        self.tracking = bool(runtime.enabled and rollouts is not None)
        self._executor: ThreadPoolExecutor | None = None
        self.running = False
        self.windows = 0
        self.last_window_at: float | None = None
        self.last_result: str | None = None
        self.consecutive_failures = 0
        self._costs: dict[str, Any] = {}
        self._errors: dict[str, str] = {}
        self._feature_errors: dict[str, str] = {}
        self._filled: dict[str, int] = {}  # feature -> nodes filled at the last scored window's end
        self._fit_step: int | None = None
        # The current term's stop event (a new one per term: a refit of an ended term keeps
        # seeing its own, set, event even after the next term starts).
        self._term_stop = threading.Event()
        self._flags_pending = True  # restore flagged points from the store before the next fit
        # Late windows (module docstring): skipped windows kept for a late score, oldest first.
        self.backfill_seconds = runtime.backfill.max_minutes * 60
        self.backfill_windows = runtime.backfill.max_windows
        self._kept: deque[KeptWindow] = deque()
        self._late_scored = 0  # late windows scored this term

    def _large_active(self) -> bool:
        return self.large_cluster is not None and self.large_cluster.active

    # ------------------------------------------------------------ state for /readyz

    @property
    def failing(self) -> bool:
        return self.consecutive_failures >= PERSISTENT_FAILURES

    @property
    def active(self) -> bool:
        """Whether the leader runs this loop at all (always-on evaluation or rollout tracking)."""
        return self.enabled or self.tracking

    def report(self) -> dict[str, Any]:
        """`checks.detectors` (api.md): what the last window left behind; read-only."""
        return {
            "enabled": self.enabled,
            "running": self.running,
            "windows": self.windows,
            "last_window_at": (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.last_window_at))
                if self.last_window_at is not None
                else None
            ),
            "last_result": self.last_result,
            "consecutive_failures": self.consecutive_failures,
            "errors": dict(self._errors),
            "feature_errors": dict(self._feature_errors),
            "fit_step_seconds": self._fit_step,
            "costs": dict(self._costs),
            "rollout": {
                "tracking": self.tracking,
                "watching": self.rollouts.watching if self.rollouts is not None else None,
            },
            "backfill": {
                "pending": len(self._kept),
                "oldest": iso(align_down(self._kept[0].now, self.window_seconds)) if self._kept else None,
                "scored": self._late_scored,
            },
            "fallback": {"enabled": self.fallback is not None, "filled": dict(self._filled)},
        }

    # ------------------------------------------------------------ one window

    def _work(
        self,
        now: float,
        ctx: RolloutContext | None = None,
        restore: HysteresisState | None = None,
        stop: threading.Event | None = None,
        flags: list[dict[str, Any]] | None = None,
        refit: bool = True,
    ) -> WindowOutcome:
        """Extract, refit when due, score (blocking; always on the one worker thread). With a rollout
        context the window is scored with it and gets a recommendation (data-formats §5).

        `stop` is the term's stop event (checked between queries and series: `Interrupted`);
        `flags` are stored detections whose flagged points are restored before any fit; `refit`
        False holds a due refit back (the flagged points could not be read yet).
        """
        engine, extractor = self.engine, self.extractor
        stopped = stop.is_set if stop is not None else None
        if flags is not None:
            engine.restore_flags(flags, now)
        if ctx is not None and restore is not None:  # a new leader term takes the stored hysteresis over
            engine.recommender.restore(ctx.rollout_id, restore)
        feature_errors: dict[str, str] = {}
        fit_seconds: float | None = None
        if refit and engine.refit_due(now):
            started = time.perf_counter()
            plan = engine.fit_plan(len(set(self.node_names())))
            history = extractor.extract(
                now - engine.history_seconds(), now, step=plan.step, features=plan.features, stop=stopped
            )
            feature_errors.update(extractor.errors)
            engine.fit(history, now=now, ctx=ctx, step=plan.step, stop=stopped)
            del history  # the window's frame below must not share the peak with the history
            fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        if ctx is None:  # the always-on path
            window = extractor.extract(now - engine.lookback_seconds(), now)
            feature_errors.update(extractor.errors)
            filled = self._count_fills(window, now)
            found: list[Detection] = engine.evaluate(window)
            eval_seconds = time.perf_counter() - started
            self._copy_state(feature_errors, filled)
            return WindowOutcome([d.to_dict() for d in found], fit_seconds, eval_seconds)
        sample: SampleFrame | None = None
        if self._large_active() and isinstance(extractor, SampleSource):
            # Large-cluster mode (module docstring): every node over the always-on lookback for the
            # configured detectors, the sampled nodes over the rollout's span for the modes' methods.
            frame = extractor.extract(now - engine.lookback_seconds(), now)
            feature_errors.update(extractor.errors)
            assert self.large_cluster is not None  # noqa: S101 - _large_active checked it
            chosen = rollout_sample(
                ctx,
                end=align_down(now, self.window_seconds),
                size=self.large_cluster.sample_nodes,
                params=engine.rollout,
            )
            sampled = extractor.extract_sample(
                now - engine.lookback_seconds(ctx, now),
                now,
                nodes=chosen.nodes,
                features=engine.sample_features(),
                stop=stopped,
            )
            feature_errors.update(extractor.errors)
            sample = SampleFrame(sampled, chosen)
        else:
            frame = extractor.extract(now - engine.lookback_seconds(ctx, now), now)
            feature_errors.update(extractor.errors)
        filled = self._count_fills(frame, now)
        found = engine.evaluate(frame, ctx) if sample is None else engine.evaluate(frame, ctx, sample=sample)
        newest = latest_ts(frame)
        window_end = iso(newest if newest is not None else align_down(now, self.window_seconds))
        recommendation = engine.recommend(ctx, found, window_end)
        state = hysteresis_doc(engine.recommender.state(ctx.rollout_id))
        eval_seconds = time.perf_counter() - started
        self._copy_state(feature_errors, filled)
        return WindowOutcome(
            [d.to_dict() for d in found], fit_seconds, eval_seconds, recommendation.to_dict(), state
        )

    def _count_fills(self, frame: Any, now: float) -> dict[str, int]:
        """Values the scored frame filled at the window's own end (data-formats §5, "NodeReport
        fallback"), by feature; counted once per scored window in the self-metric."""
        rows = filled_rows(frame)
        if rows is None:
            return {}
        by_feature: dict[str, int] = {}
        for (feature, source), count in rows.counts_at(align_down(now, self.window_seconds)).items():
            FEATURE_FALLBACK.labels(feature=feature, source=source).inc(count)
            by_feature[feature] = by_feature.get(feature, 0) + count
        return by_feature

    def _copy_state(self, feature_errors: Mapping[str, str], filled: Mapping[str, int]) -> None:
        # Plain copies for the event loop: it must never touch the engine's own state.
        self._costs = {name: cost.to_dict() for name, cost in self.engine.costs().items()}
        self._errors = dict(self.engine.errors)
        self._feature_errors = dict(sorted(feature_errors.items()))
        self._filled = dict(sorted(filled.items()))
        self._fit_step = getattr(self.engine, "last_fit_step", None)

    async def _flag_sources(self, now: float) -> list[dict[str, Any]] | None:
        """Stored detections whose points the next fit must leave out (once per term), or None
        when they were restored already or cannot be read now (tried again next window)."""
        if not self._flags_pending:
            return None
        since = iso(now - self.engine.history_seconds() - 2 * self.window_seconds)
        try:
            rows = await asyncio.to_thread(
                self.store.flag_sources, since_ts=since, min_risk=self.engine.investigate
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a store outage delays the restore, not the window
            _failed("flagged points could not be read", exc)
            return None
        self._flags_pending = False
        return rows

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kubepulse-detect")
        return self._executor

    async def _rollout_context(self, now: float) -> tuple[RolloutPlan | None, RolloutContext | None]:
        """Plan on the event loop, then build the context on the worker thread."""
        if self.rollouts is None or not self.tracking:
            return None, None
        try:
            plan = await self.rollouts.plan(now)
            if plan is None:
                return None, None
            loop = asyncio.get_running_loop()
            ctx = await loop.run_in_executor(self._pool(), self.rollouts.context, self.engine, now, plan)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - tracking fails for this window, scoring goes on
            _failed("rollout tracking failed", exc)
            return None, None
        return plan, ctx

    async def run_window(self) -> str:
        """Evaluate one window and store what is new, after any kept windows (module docstring).
        Returns the current window's result label (`idle` when nothing was scored: no rollout to
        watch and no always-on evaluation)."""
        now = self.clock()
        plan, ctx = await self._rollout_context(now)
        active = ctx if ctx is not None and ctx.ended_at is None else None
        outcome: WindowOutcome | None = None
        result = "idle"
        replay = ReplayResult()
        if (self.enabled and active is None) or (self.scoring and active is not None):
            restore = plan.restore if plan and active else None
            replay = await self._replay(now)
            if active is not None and active.rollout_id in replay.restored:
                restore = None  # a late window took the stored hysteresis over already
            if replay.status == "done":
                outcome, result = await self._score(now, active, restore)
            elif replay.status == "store":  # still unreachable: no second round of failing queries
                self.windows += 1
                self.last_window_at = now
                result = self._finish("skipped_metrics_store", failed=True)
            if result == "skipped_metrics_store":
                self._keep(KeptWindow(now, active, restore))
            await self._forget_ended(replay, active)
        if plan is not None and self.rollouts is not None:
            recommendation = outcome.recommendation if outcome else None
            hysteresis = outcome.hysteresis if outcome else None
            if recommendation is None and ctx is not None and ctx.rollout_id in replay.late:
                # Not scored now: the rollout stands where its last late window left it.
                recommendation, hysteresis = replay.late[ctx.rollout_id]
            try:
                await self.rollouts.apply(
                    now,
                    plan,
                    ctx,
                    recommendation=recommendation,
                    hysteresis=hysteresis,
                    result=None if result == "idle" else result,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - repaired from the store next window
                _failed("rollout window could not be recorded", exc)
        return result

    # ------------------------------------------------------------ late windows

    def _trim(self, now: float) -> None:
        """Drop kept windows older than `backfill.maxMinutes`, then the oldest over `maxWindows`."""
        while self._kept and now - self._kept[0].now > self.backfill_seconds:
            self._kept.popleft()
            LATE_WINDOWS_DROPPED.labels(reason="too_old").inc()
        while len(self._kept) > self.backfill_windows:
            self._kept.popleft()
            LATE_WINDOWS_DROPPED.labels(reason="capped").inc()

    def _keep(self, window: KeptWindow) -> None:
        if self.backfill_seconds <= 0:
            return
        self._kept.append(window)
        self._trim(window.now)

    async def _replay(self, now: float) -> ReplayResult:
        """Score the kept windows, oldest first, each as of its own end. Stops at the first one that
        still finds the store unreachable (`store`; it and the later ones stay kept) or when the
        term ends (`stopped`). A late rollout window's recommendation is stored at its window."""
        self._trim(now)
        replay = ReplayResult()
        while self._kept:
            window = self._kept[0]
            rollout_id = window.ctx.rollout_id if window.ctx is not None else None
            restore = window.restore if rollout_id is not None and rollout_id not in replay.restored else None
            outcome, result = await self._score(window.now, window.ctx, restore, late=True)
            if result == "skipped_metrics_store":
                replay.status = "store"
                return replay
            if result == "idle":
                replay.status = "stopped"
                return replay
            self._kept.popleft()
            if rollout_id is not None:
                replay.restored.add(rollout_id)  # the recommender now holds this rollout's state
            if outcome is None:  # failed for another reason: given up, never retried
                LATE_WINDOWS_DROPPED.labels(reason="error").inc()
                continue
            self._late_scored += 1
            if window.ctx is not None and outcome.recommendation is not None and self.rollouts is not None:
                replay.late[window.ctx.rollout_id] = (outcome.recommendation, outcome.hysteresis)
                try:
                    await self.rollouts.record_late(window.ctx, outcome.recommendation, outcome.hysteresis)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the row is lost, the window's detections are not
                    _failed("late rollout window could not be recorded", exc)
        return replay

    async def _forget_ended(self, replay: ReplayResult, active: RolloutContext | None) -> None:
        """Late windows of a rollout that is no longer watched re-created its recommender state:
        drop it again (on the worker thread, the one thread that touches the engine)."""
        ended = [r for r in replay.late if active is None or r != active.rollout_id]
        recommender = getattr(self.engine, "recommender", None)
        if not ended or recommender is None:
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool(), lambda: [recommender.forget(r) for r in ended])

    def _stamped(self, docs: list[dict[str, Any]], *, late: bool) -> list[dict[str, Any]]:
        """§5 documents as stored: when core scored the window, and whether it was late."""
        evaluated_at = iso(self.clock())
        return [{**doc, "evaluated_at": evaluated_at, "late": late} for doc in docs]

    # ------------------------------------------------------------ one scored window

    async def _score(
        self, now: float, ctx: RolloutContext | None, restore: HysteresisState | None, *, late: bool = False
    ) -> tuple[WindowOutcome | None, str]:
        """One scored window: the outcome when its detections were stored, and the result label.

        A late window (`late`) leaves the current window's bookkeeping alone (`windows`,
        `last_window_at`, `last_result`, the failure count): it was counted when it was skipped.
        """
        if not late:
            self.windows += 1
            self.last_window_at = now
        flags = await self._flag_sources(now)
        loop = asyncio.get_running_loop()
        work = functools.partial(
            self._work,
            now,
            ctx,
            restore,
            stop=self._term_stop,
            flags=flags,
            refit=not self._flags_pending,  # never fit before the flagged points are back
        )
        try:
            outcome = await loop.run_in_executor(self._pool(), work)
        except PromqlError:
            return None, "skipped_metrics_store" if late else self._finish(
                "skipped_metrics_store", failed=True
            )
        except Interrupted:
            return None, "idle"  # the term ended mid-refit; the next term refits
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
            _failed("late detection window failed" if late else "detection window failed", exc)
            return None, "error" if late else self._finish("error", failed=True)
        if outcome.fit_seconds is not None:
            DETECTOR_FIT_SECONDS.observe(outcome.fit_seconds)
        DETECTOR_EVAL_SECONDS.observe(outcome.eval_seconds)
        try:
            fresh = await asyncio.to_thread(
                self.store.add_detections, self._stamped(outcome.detections, late=late)
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a store outage costs this window, not the loop
            _failed("storing detections failed", exc)
            return None, "error" if late else self._finish("error", failed=True)
        for doc in fresh:
            DETECTIONS.labels(detector=str(doc["detector"])).inc()
            self.publish("detection.created", event_data(doc))
        if late:
            DETECTOR_WINDOWS.labels(result="late").inc()
            return outcome, "ok"
        return outcome, self._finish("ok", failed=False)

    def _finish(self, result: str, *, failed: bool) -> str:
        DETECTOR_WINDOWS.labels(result=result).inc()
        self.last_result = result
        self.consecutive_failures = self.consecutive_failures + 1 if failed else 0
        return result

    # ------------------------------------------------------------ leader task

    async def run(self) -> None:
        """Every `windowSeconds` until cancelled (leadership lost or shutdown)."""
        if not self.active:
            return
        self.running = True
        stop = self._term_stop = threading.Event()
        self._flags_pending = True
        self._kept.clear()  # windows another term skipped are not scored again
        self._late_scored = 0
        if self.rollouts is not None:
            self.rollouts.start_term()
        try:
            while True:
                started = time.monotonic()
                await self.run_window()
                await asyncio.sleep(max(0.0, self.window_seconds - (time.monotonic() - started)))
        finally:
            stop.set()  # a refit still running on the worker thread stops at its next check
            self.running = False
            if self.rollouts is not None:
                self.rollouts.stop_term()

    def close(self) -> None:
        """Stop a running refit and release the worker thread (after the leader task has ended)."""
        self._term_stop.set()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

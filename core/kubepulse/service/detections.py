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
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import (
    FeatureExtractor,
    FrameSource,
    drain_state_provider,
    heartbeat_provider,
)
from kubepulse.runtime.frame import align_down, iso, latest_ts
from kubepulse.runtime.recommend import HysteresisState
from kubepulse.runtime.registry import DetectorConfigError
from kubepulse.runtime.types import Detection, Interrupted, RolloutContext
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.metrics import (
    DETECTIONS,
    DETECTOR_EVAL_SECONDS,
    DETECTOR_FIT_SECONDS,
    DETECTOR_WINDOWS,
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

# Runtime feature (runtime/features.yaml) -> series-catalogue feature (service/series.py) that
# charts it; None where the catalogue has no matching series.
SERIES_FEATURE: Final[Mapping[str, str | None]] = {
    "probe_cross_node_success": "probe_success:cross_node_pod",
    "probe_dns_success": "probe_success:dns",
    "probe_large_payload_success": "probe_success:large_payload",
    "cpu_saturation": "node_cpu",
    "memory_pressure": "node_memory",
    "pod_restart_rate": "pod_restarts",
    "node_ready": None,
    "agent_silent": None,
    "pending_pods": None,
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
    """SSE `detection.created` data (api.md): `rollout_id` is null outside a rollout."""
    data = {k: doc[k] for k in ("id", "ts", "detector", "entity_kind", "entity", "risk")}
    data["rollout_id"] = doc.get("rollout_id")
    return data


@dataclass
class WindowOutcome:
    detections: list[dict[str, Any]]
    fit_seconds: float | None
    eval_seconds: float
    recommendation: dict[str, Any] | None = None  # §5 Recommendation, with a rollout context only
    hysteresis: dict[str, Any] | None = None  # the recommender's state after this window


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
    ) -> None:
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
        self.extractor: FrameSource = extractor or FeatureExtractor(
            promql,
            window_seconds=runtime.window_seconds,
            providers={
                "heartbeat": heartbeat_provider(heartbeats, node_names),
                "drain_state": drain_state_provider(drain_states),
            },
            nodes=node_names,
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
        self._fit_step: int | None = None
        # The current term's stop event (a new one per term: a refit of an ended term keeps
        # seeing its own, set, event even after the next term starts).
        self._term_stop = threading.Event()
        self._flags_pending = True  # restore flagged points from the store before the next fit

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
            found: list[Detection] = engine.evaluate(window)
            eval_seconds = time.perf_counter() - started
            self._copy_state(feature_errors)
            return WindowOutcome([d.to_dict() for d in found], fit_seconds, eval_seconds)
        frame = extractor.extract(now - engine.lookback_seconds(ctx, now), now)
        feature_errors.update(extractor.errors)
        found = engine.evaluate(frame, ctx)
        newest = latest_ts(frame)
        window_end = iso(newest if newest is not None else align_down(now, self.window_seconds))
        recommendation = engine.recommend(ctx, found, window_end)
        state = hysteresis_doc(engine.recommender.state(ctx.rollout_id))
        eval_seconds = time.perf_counter() - started
        self._copy_state(feature_errors)
        return WindowOutcome(
            [d.to_dict() for d in found], fit_seconds, eval_seconds, recommendation.to_dict(), state
        )

    def _copy_state(self, feature_errors: Mapping[str, str]) -> None:
        # Plain copies for the event loop: it must never touch the engine's own state.
        self._costs = {name: cost.to_dict() for name, cost in self.engine.costs().items()}
        self._errors = dict(self.engine.errors)
        self._feature_errors = dict(sorted(feature_errors.items()))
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
        """Evaluate one window and store what is new. Returns the result label of the metric
        (`idle` when nothing was scored: no rollout to watch and no always-on evaluation)."""
        now = self.clock()
        plan, ctx = await self._rollout_context(now)
        active = ctx if ctx is not None and ctx.ended_at is None else None
        outcome: WindowOutcome | None = None
        result = "idle"
        if (self.enabled and active is None) or (self.scoring and active is not None):
            outcome, result = await self._score(now, active, plan.restore if plan and active else None)
        if plan is not None and self.rollouts is not None:
            try:
                await self.rollouts.apply(
                    now,
                    plan,
                    ctx,
                    recommendation=outcome.recommendation if outcome else None,
                    hysteresis=outcome.hysteresis if outcome else None,
                    result=None if result == "idle" else result,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - repaired from the store next window
                _failed("rollout window could not be recorded", exc)
        return result

    async def _score(
        self, now: float, ctx: RolloutContext | None, restore: HysteresisState | None
    ) -> tuple[WindowOutcome | None, str]:
        """One scored window: the outcome when its detections were stored, and the result label."""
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
            return None, self._finish("skipped_metrics_store", failed=True)
        except Interrupted:
            return None, "idle"  # the term ended mid-refit; the next term refits
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
            _failed("detection window failed", exc)
            return None, self._finish("error", failed=True)
        if outcome.fit_seconds is not None:
            DETECTOR_FIT_SECONDS.observe(outcome.fit_seconds)
        DETECTOR_EVAL_SECONDS.observe(outcome.eval_seconds)
        try:
            fresh = await asyncio.to_thread(self.store.add_detections, outcome.detections)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a store outage costs this window, not the loop
            _failed("storing detections failed", exc)
            return None, self._finish("error", failed=True)
        for doc in fresh:
            DETECTIONS.labels(detector=str(doc["detector"])).inc()
            self.publish("detection.created", event_data(doc))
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

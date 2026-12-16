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
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import FeatureExtractor, drain_state_provider, heartbeat_provider
from kubepulse.runtime.registry import DetectorConfigError
from kubepulse.runtime.types import Detection
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.metrics import (
    DETECTIONS,
    DETECTOR_EVAL_SECONDS,
    DETECTOR_FIT_SECONDS,
    DETECTOR_WINDOWS,
)
from kubepulse.service.promql import PromqlClient, PromqlError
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
    """SSE `detection.created` data."""
    return {k: doc[k] for k in ("id", "ts", "detector", "entity_kind", "entity", "risk")}


@dataclass
class WindowOutcome:
    detections: list[dict[str, Any]]
    fit_seconds: float | None
    eval_seconds: float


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
        extractor: FeatureExtractor | None = None,
    ) -> None:
        self.runtime = runtime
        self.store = store
        self.publish = publish
        self.clock = clock
        self.window_seconds = runtime.window_seconds
        # Raises DetectorConfigError on a bad detectors list: core refuses to start.
        self.engine = engine or RuntimeEngine.from_settings(
            runtime, cluster=cluster, data_dir=data_dir, seed=0
        )
        self.extractor = extractor or FeatureExtractor(
            promql,
            window_seconds=runtime.window_seconds,
            providers={
                "heartbeat": heartbeat_provider(heartbeats, node_names),
                "drain_state": drain_state_provider(drain_states),
            },
        )
        # Without a metrics store there is nothing to score (config.md, "Runtime detectors").
        self.enabled = bool(
            runtime.enabled and "baseline" in runtime.modes and (promql is not None or extractor is not None)
        )
        self._executor: ThreadPoolExecutor | None = None
        self.running = False
        self.windows = 0
        self.last_window_at: float | None = None
        self.last_result: str | None = None
        self.consecutive_failures = 0
        self._costs: dict[str, Any] = {}
        self._errors: dict[str, str] = {}

    # ------------------------------------------------------------ state for /readyz

    @property
    def failing(self) -> bool:
        return self.consecutive_failures >= PERSISTENT_FAILURES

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
            "costs": dict(self._costs),
        }

    # ------------------------------------------------------------ one window

    def _work(self, now: float) -> WindowOutcome:
        """Extract, refit when due, score (blocking; always on the one worker thread)."""
        engine, extractor = self.engine, self.extractor
        fit_seconds: float | None = None
        if engine.refit_due(now):
            started = time.perf_counter()
            history = extractor.extract(now - engine.history_seconds(), now)
            engine.fit(history, now=now)
            fit_seconds = time.perf_counter() - started
        started = time.perf_counter()
        window = extractor.extract(now - engine.lookback_seconds(), now)
        found: list[Detection] = engine.evaluate(window)
        eval_seconds = time.perf_counter() - started
        # Plain copies for the event loop: it must never touch the engine's own state.
        self._costs = {name: cost.to_dict() for name, cost in engine.costs().items()}
        self._errors = dict(engine.errors)
        return WindowOutcome([d.to_dict() for d in found], fit_seconds, eval_seconds)

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kubepulse-detect")
        return self._executor

    async def run_window(self) -> str:
        """Evaluate one window and store what is new. Returns the result label of the metric."""
        now = self.clock()
        self.windows += 1
        self.last_window_at = now
        loop = asyncio.get_running_loop()
        try:
            outcome = await loop.run_in_executor(self._pool(), self._work, now)
        except PromqlError:
            return self._finish("skipped_metrics_store", failed=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
            log.warning("detection window failed (%s)", exc.__class__.__name__)
            return self._finish("error", failed=True)
        if outcome.fit_seconds is not None:
            DETECTOR_FIT_SECONDS.observe(outcome.fit_seconds)
        DETECTOR_EVAL_SECONDS.observe(outcome.eval_seconds)
        try:
            fresh = await asyncio.to_thread(self.store.add_detections, outcome.detections)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a store outage costs this window, not the loop
            log.warning("storing detections failed (%s)", exc.__class__.__name__)
            return self._finish("error", failed=True)
        for doc in fresh:
            DETECTIONS.labels(detector=str(doc["detector"])).inc()
            self.publish("detection.created", event_data(doc))
        return self._finish("ok", failed=False)

    def _finish(self, result: str, *, failed: bool) -> str:
        DETECTOR_WINDOWS.labels(result=result).inc()
        self.last_result = result
        self.consecutive_failures = self.consecutive_failures + 1 if failed else 0
        return result

    # ------------------------------------------------------------ leader task

    async def run(self) -> None:
        """Every `windowSeconds` until cancelled (leadership lost or shutdown)."""
        if not self.enabled:
            return
        self.running = True
        try:
            while True:
                started = time.monotonic()
                await self.run_window()
                await asyncio.sleep(max(0.0, self.window_seconds - (time.monotonic() - started)))
        finally:
            self.running = False

    def close(self) -> None:
        """Release the worker thread (after the leader task has ended)."""
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

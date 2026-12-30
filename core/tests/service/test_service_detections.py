"""The runtime evaluation loop (`service/detections.py`; api.md "Runtime detections").

- one window stores new detections, publishes `detection.created` for each, and never twice;
- a restart (a new loop over the same store) does not duplicate or republish;
- a metrics-store outage skips the window and marks the loop failing, but never stops it;
- the library's calls all run on ONE worker thread, never on the event loop, so a slow refit leaves
  `/healthz` answering within about 200 ms;
- only the leader runs it, and a bad detector list refuses to start;
- the real engine, extractor and PromQL client against a stub metrics store;
- the drain-state input comes from the cache.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import threading
import time
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
from kubepulse.runtime.engine import FitPlan, RuntimeEngine
from kubepulse.runtime.features import FeatureExtractor, FrameSource
from kubepulse.runtime.frame import empty_frame
from kubepulse.runtime.registry import DetectorConfigError
from kubepulse.runtime.types import Detection, DetectorCost, Interrupted, Signal
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.crds import GROUP, NODE_REPORTS
from kubepulse.service.detections import PERSISTENT_FAILURES, DetectionLoop
from kubepulse.service.discovery import ApiResource
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.promql import PromqlClient, PromqlError
from kubepulse.service.settings import Settings, parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import DetectionFilter, Store
from promqlstub import Response, StubStore
from runtimesignals import FrameExtractor

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient

NS = "kubepulse-system"
NODES = ApiResource("", "v1", "nodes", "Node", False, frozenset({"list", "watch"}))


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def detection(n: int, ts: str = "2026-12-16T10:00:00Z", *, risk: float = 0.9) -> Detection:
    return Detection(
        id=f"d_{n:016x}",
        ts=ts,
        detector="rules",
        mode="baseline",
        entity_kind="node",
        entity=f"worker-{n}",
        risk=risk,
        contributing_signals=(Signal("probe_cross_node_success", f"worker-{n}", -0.9, 0.7),),
        explanation="Node is down.",
    )


class FakeEngine:
    """Stands in for `RuntimeEngine`; records the thread of every call."""

    def __init__(self, found: list[Detection] | None = None) -> None:
        self.found = found or []
        self.threads: set[int] = set()
        self.fit_seconds = 0.0
        self.fit_calls = 0
        self.due = False
        self.errors: dict[str, str] = {}
        self.investigate = 0.6
        self.last_fit_step: int | None = None
        self.restored: list[list[dict[str, Any]]] = []

    def refit_due(self, now: float) -> bool:
        return self.due

    def history_seconds(self) -> int:
        return 3600

    def lookback_seconds(self) -> int:
        return 180

    def fit_plan(self, nodes: int) -> FitPlan:
        return FitPlan(60, ("probe_dns_success",), nodes)

    def restore_flags(self, detections: list[dict[str, Any]], now: float) -> int:
        self.threads.add(threading.get_ident())
        self.restored.append(list(detections))
        return len(detections)

    def fit(
        self, history: Any, *, now: float, ctx: Any = None, step: int = 60, stop: Any = None
    ) -> list[str]:
        self.threads.add(threading.get_ident())
        self.fit_calls += 1
        time.sleep(self.fit_seconds)
        self.due = False
        self.last_fit_step = step
        return ["rules"]

    def evaluate(self, window: Any) -> list[Detection]:
        self.threads.add(threading.get_ident())
        return list(self.found)

    def costs(self) -> dict[str, DetectorCost]:
        return {"rules": DetectorCost(windows=1)}

    def build_context(self, history: Any, **kwargs: Any) -> None:
        return None  # no rollout: the always-on path


class FakeExtractor:
    """A `features.FrameSource` that records its thread and can fail."""

    def __init__(self) -> None:
        self.threads: set[int] = set()
        self.error: Exception | None = None
        self.calls = 0
        self.errors: dict[str, str] = {}

    def extract(
        self,
        start: float,
        end: float,
        *,
        step: int | None = None,
        features: Collection[str] | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> Any:
        self.threads.add(threading.get_ident())
        self.calls += 1
        if self.error is not None:
            raise self.error
        return None


def runtime_settings(**runtime: Any) -> Settings:
    return parse_settings(
        {
            "agent": {"enabled": False},
            "collection": {"prometheusUrl": runtime.pop("url", "http://127.0.0.1:9")},
            "intelligence": {"runtime": {"windowSeconds": 1, "detectors": [{"name": "rules"}], **runtime}},
        }
    )


def make_store(tmp_path: Path) -> Store:
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine)


def make_loop(
    store: Store,
    engine: FakeEngine,
    extractor: FakeExtractor,
    published: list[tuple[str, Any]],
    **kwargs: Any,
) -> DetectionLoop:
    return DetectionLoop(
        runtime_settings().intelligence.runtime,
        store=store,
        promql=None,
        heartbeats=HeartbeatTracker(30),
        node_names=lambda: [],
        drain_states=lambda: {},
        publish=lambda event, data: published.append((event, data)),
        engine=engine,  # type: ignore[arg-type]
        extractor=extractor,  # type: ignore[arg-type]
        **kwargs,
    )


def stored(store: Store) -> list[dict[str, Any]]:
    return store.list_detections(DetectionFilter(), limit=100).items


async def eventually(predicate: Callable[[], bool], timeout: float = 10.0) -> None:
    """Poll `predicate` until it holds; fail (never hang) after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached in time"
        await asyncio.sleep(0.01)


def test_every_fake_extractor_follows_the_frame_source_protocol() -> None:
    """The loop's extractor contract (`features.FrameSource`): the fakes here and in
    test_service_rollouts.py (runtimesignals.FrameExtractor) drifted from it once and hung the loop
    tests (review B1)."""
    fakes = [FakeExtractor(), EmptyFrames(), FrameExtractor(empty_frame())]
    wanted = inspect.signature(FrameSource.extract)
    for fake in fakes:
        assert isinstance(fake, FrameSource), type(fake).__name__
        assert fake.errors == {}
        got = inspect.signature(fake.extract)
        for name in ("start", "end", "step", "features", "stop"):
            assert name in got.parameters or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in got.parameters.values()
            ), f"{type(fake).__name__}.extract has no {name}"
        got.bind(0.0, 60.0, step=60, features=("probe_dns_success",), stop=lambda: False)
    assert set(wanted.parameters) == {"self", "start", "end", "step", "features", "stop"}
    real = FeatureExtractor(None, window_seconds=60)
    assert isinstance(real, FrameSource)
    inspect.signature(real.extract).bind(0.0, 60.0, step=60, features=(), stop=lambda: False)


# ---------------------------------------------------------------- one window


def test_a_window_stores_new_detections_and_publishes_each_once(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    engine, published = FakeEngine([detection(1), detection(2, risk=0.5)]), []
    loop = make_loop(store, engine, FakeExtractor(), published)
    before = sample("kubepulse_core_detections_total", detector="rules")

    assert asyncio.run(loop.run_window()) == "ok"
    assert {d["id"] for d in stored(store)} == {"d_0000000000000001", "d_0000000000000002"}
    assert [e for e, _ in published] == ["detection.created"] * 2
    assert published[0][1] == {
        "id": "d_0000000000000001",
        "ts": "2026-12-16T10:00:00Z",
        "detector": "rules",
        "entity_kind": "node",
        "entity": "worker-1",
        "risk": 0.9,
        "rollout_id": None,  # always-on: outside any rollout (api.md, SSE detection.created)
        "late": False,  # scored on time (data-formats §5 "Late windows")
    }
    assert sample("kubepulse_core_detections_total", detector="rules") - before == 2

    # The same window scored again: stored once, published once.
    assert asyncio.run(loop.run_window()) == "ok"
    assert len(stored(store)) == 2
    assert len(published) == 2
    store.close()


def test_a_restart_neither_duplicates_nor_republishes(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    first: list[tuple[str, Any]] = []
    asyncio.run(make_loop(store, FakeEngine([detection(1)]), FakeExtractor(), first).run_window())
    again: list[tuple[str, Any]] = []
    restarted = make_loop(store, FakeEngine([detection(1), detection(2)]), FakeExtractor(), again)
    asyncio.run(restarted.run_window())
    assert len(stored(store)) == 2
    assert [d["entity"] for _, d in again] == ["worker-2"]
    store.close()


def test_the_report_names_costs_errors_and_the_last_result(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    engine = FakeEngine()
    engine.errors = {"holt-winters": "ValueError"}
    loop = make_loop(store, engine, FakeExtractor(), [], clock=lambda: 1_765_879_200.0)
    assert loop.report()["last_result"] is None
    asyncio.run(loop.run_window())
    report = loop.report()
    assert report["enabled"] is True
    assert report["windows"] == 1
    assert report["last_result"] == "ok"
    assert report["last_window_at"] == "2025-12-16T10:00:00Z"
    assert report["consecutive_failures"] == 0
    assert report["errors"] == {"holt-winters": "ValueError"}
    assert report["costs"]["rules"]["windows"] == 1
    store.close()


# ---------------------------------------------------------------- outages never stop the loop


def test_a_metrics_store_outage_skips_the_window_and_the_loop_keeps_going(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    extractor, published = FakeExtractor(), []
    extractor.error = PromqlError("unavailable", "the metrics store is unreachable")
    loop = make_loop(store, FakeEngine([detection(1)]), extractor, published)
    loop.window_seconds = 0.05  # type: ignore[assignment]
    skipped = sample("kubepulse_core_detector_windows_total", result="skipped_metrics_store")

    async def scenario() -> None:
        task = asyncio.create_task(loop.run())
        try:
            await eventually(lambda: loop.consecutive_failures >= 3)
            assert not task.done()
            assert loop.last_result == "skipped_metrics_store"
            assert stored(store) == []
            extractor.error = None  # the store is back
            await eventually(lambda: loop.last_result == "ok")
            assert loop.consecutive_failures == 0
            assert not task.done()
        finally:
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert loop.running is False

    asyncio.run(asyncio.wait_for(scenario(), timeout=60))  # a regression fails, never hangs
    assert len(stored(store)) == 1
    assert sample("kubepulse_core_detector_windows_total", result="skipped_metrics_store") - skipped >= 3
    store.close()


def test_a_failing_window_is_an_error_not_a_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = make_store(tmp_path)
    extractor = FakeExtractor()
    extractor.error = RuntimeError("boom")
    loop = make_loop(store, FakeEngine(), extractor, [])
    assert asyncio.run(loop.run_window()) == "error"
    extractor.error = None
    monkeypatch.setattr(store, "add_detections", lambda docs: (_ for _ in ()).throw(OSError("disk full")))
    assert asyncio.run(loop.run_window()) == "error"
    assert loop.consecutive_failures == 2
    monkeypatch.undo()
    assert asyncio.run(loop.run_window()) == "ok"
    assert loop.consecutive_failures == 0
    store.close()


def test_a_failed_window_logs_its_class_and_a_debug_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = make_store(tmp_path)
    extractor = FakeExtractor()
    extractor.error = RuntimeError("secret-ish detail")
    loop = make_loop(store, FakeEngine(), extractor, [])
    with caplog.at_level(logging.DEBUG, logger="kubepulse.service.detections"):
        assert asyncio.run(loop.run_window()) == "error"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == ["detection window failed (RuntimeError)"]
    assert "secret-ish" not in warnings[0].getMessage()  # the message stays class-only
    (debug,) = [r for r in caplog.records if r.levelno == logging.DEBUG and r.exc_info]
    assert debug.exc_info is not None
    assert debug.exc_info[0] is RuntimeError  # review n4: the traceback is there, at debug
    store.close()


def test_persistent_failures_show_in_the_loop_health_but_never_as_stopped(tmp_path: Path) -> None:
    core = make_core(tmp_path)
    core.detections.extractor.error = PromqlError("timeout", "the metrics store timed out")  # type: ignore[attr-defined]

    async def scenario() -> None:
        assert core.loop_health()["failing"] == []
        for _ in range(PERSISTENT_FAILURES):
            await core.detections.run_window()
        health = core.loop_health()
        assert health["failing"] == ["detections"]
        assert health["stopped"] == []
        assert health["ok"] is True
        readiness = await core.readiness()
        assert readiness.checks["detectors"]["last_result"] == "skipped_metrics_store"
        assert readiness.checks["detectors"]["consecutive_failures"] == PERSISTENT_FAILURES

    asyncio.run(scenario())
    core.detections.close()
    core.store.close()


# ---------------------------------------------------------------- the worker thread


def test_every_library_call_runs_on_one_worker_thread_off_the_event_loop(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    engine, extractor = FakeEngine([detection(1)]), FakeExtractor()
    engine.due = True
    loop = make_loop(store, engine, extractor, [])

    async def scenario() -> int:
        for _ in range(3):
            engine.due = True  # a refit in every window
            await loop.run_window()
        return threading.get_ident()

    loop_thread = asyncio.run(scenario())
    assert engine.fit_calls == 3
    assert len(engine.threads) == 1
    assert len(extractor.threads) == 1
    assert engine.threads == extractor.threads
    assert loop_thread not in engine.threads
    loop.close()
    store.close()


# ---------------------------------------------------------------- the full service


def make_core(
    tmp_path: Path,
    *,
    url: str = "http://127.0.0.1:9",
    leader_elect: bool = False,
    fake: FakeKubeClient | None = None,
    store: Store | None = None,
    identity: str = "test",
    fakes: bool = True,
    **runtime: Any,
) -> CoreService:
    options = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=NS if leader_elect else None,
        identity=identity,
        leader_elect=leader_elect,
        informer_kwargs={"retry_failed_seconds": 0.05},
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    core = CoreService(
        runtime_settings(url=url, **runtime),
        options,
        fake or FakeKubeClient(extra_resources=KUBEPULSE_CRDS),
        store or make_store(tmp_path),
        kb,
        PromqlClient(url),
    )
    if fakes:
        # Dated now: the retention job of a core that leads deletes what is older than 14 days.
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        core.detections.engine = FakeEngine([detection(1, now)])  # type: ignore[assignment]
        core.detections.extractor = FakeExtractor()  # type: ignore[assignment]
    return core


def test_a_bad_detector_list_refuses_to_start_with_the_reason(tmp_path: Path) -> None:
    with pytest.raises(DetectorConfigError, match="bogus"):
        make_core(tmp_path, fakes=False, detectors=[{"name": "bogus"}])
    with pytest.raises(DetectorConfigError, match="params"):
        make_core(tmp_path / "b", fakes=False, detectors=[{"name": "rules", "params": {"x": 1}}])


def test_serve_turns_a_bad_detector_list_into_a_start_up_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kubepulse.service import serve

    monkeypatch.setattr(serve, "kube_client", lambda args: (FakeKubeClient(), False))

    config = tmp_path / "config.yaml"
    config.write_text(
        json.dumps({"intelligence": {"runtime": {"detectors": [{"name": "bogus"}]}}}), encoding="utf-8"
    )
    args = serve.ServeArgs(
        config=config, data_dir=tmp_path / "data", leader_elect=False, kb_dir=TEST_KB, kb_schema=SCHEMA_PATH
    )
    with pytest.raises(serve.ServeError, match=r"intelligence\.runtime\.detectors: .*bogus"):
        serve.build(args)


def test_a_slow_refit_stays_off_the_event_loop(tmp_path: Path) -> None:
    """`/healthz` keeps answering within about 200 ms while a refit takes 1.5 s on the worker."""
    core = make_core(tmp_path)
    engine = core.detections.engine
    assert isinstance(engine, FakeEngine)
    engine.due = True
    engine.fit_seconds = 1.5
    stalls = sample("kubepulse_core_event_loop_stalls_total")
    with TestClient(create_app(core, Authenticator("none"))) as client:
        deadline = time.monotonic() + 30
        while engine.fit_calls == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert engine.fit_calls == 1, "the refit never started"
        took = []
        for _ in range(8):
            started = time.monotonic()
            assert client.get("/healthz").status_code == 200
            took.append(time.monotonic() - started)
            time.sleep(0.05)
        assert max(took) < 1.0, took
        assert sum(t >= 0.2 for t in took) <= 1, took
        deadline = time.monotonic() + 30
        while core.detections.last_result is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert core.detections.last_result == "ok"
        body = client.get("/readyz").json()
        assert body["checks"]["detectors"]["running"] is True
        assert body["checks"]["detectors"]["enabled"] is True
        # The new detection reached the SSE broadcaster, with ids and numbers only.
        events = [e for e in core.broadcaster.replay("garbage") if e.type == "detection.created"]
        assert [e.data["id"] for e in events] == ["d_0000000000000001"]
        assert set(events[0].data) == {
            "id",
            "ts",
            "detector",
            "entity_kind",
            "entity",
            "risk",
            "rollout_id",
            "late",
        }
    assert sample("kubepulse_core_event_loop_stalls_total") == stalls
    core.store.close()


def test_the_loop_is_off_without_a_metrics_store_or_when_disabled(tmp_path: Path) -> None:
    no_store = parse_settings({"agent": {"enabled": False}})
    options = RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False)
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    store = make_store(tmp_path)
    core = CoreService(no_store, options, FakeKubeClient(), store, kb)
    assert core.detections.enabled is False
    assert core.detections.report()["enabled"] is False
    assert make_core(tmp_path / "x", enabled=False).detections.enabled is False
    assert make_core(tmp_path / "y", modes=["step"]).detections.enabled is False
    assert make_core(tmp_path / "z").detections.enabled is True
    store.close()


def test_only_the_leader_runs_the_loop(tmp_path: Path) -> None:
    fake = FakeKubeClient(extra_resources=KUBEPULSE_CRDS)
    a = make_core(tmp_path / "a", leader_elect=True, fake=fake, identity="core-a")
    b = make_core(tmp_path / "b", leader_elect=True, fake=fake, identity="core-b")

    async def until(predicate: Any, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while not predicate():
            assert time.monotonic() < deadline, "condition not reached in time"
            await asyncio.sleep(0.05)

    async def scenario() -> None:
        await a.start()
        await until(lambda: a.is_leader)
        await b.start()
        await until(lambda: a.detections.windows >= 1)
        await asyncio.sleep(0.5)
        assert b.is_leader is False
        assert b.detections.windows == 0  # a follower scores nothing
        assert not [t for t in b._leader_tasks if t.get_name() == "runtime-detections"]
        await a.stop()  # releases the Lease; b takes over
        await until(lambda: b.is_leader and b.detections.windows >= 1, timeout=40.0)
        await b.stop()

    asyncio.run(scenario())
    assert len(stored(a.store)) == 1
    a.store.close()
    b.store.close()


def test_retention_prunes_old_detections(tmp_path: Path) -> None:
    core = make_core(tmp_path, detectionRetentionDays=3)
    old = detection(1, "2020-01-01T00:00:00Z")
    core.store.add_detections([old.to_dict()])
    asyncio.run(core.run_retention())
    assert stored(core.store) == []
    core.store.close()


# ---------------------------------------------------------------- the real engine and extractor


def matrix(node: str, value: float, params: dict[str, str]) -> bytes:
    start, end, step = float(params["start"]), float(params["end"]), float(params["step"])
    points, t = [], start
    while t <= end:
        points.append([t, str(value)])
        t += step
    body = {
        "status": "success",
        "data": {"resultType": "matrix", "result": [{"metric": {"node": node}, "values": points}]},
    }
    return json.dumps(body).encode()


def test_the_real_engine_scores_a_failing_probe_from_a_stub_metrics_store(tmp_path: Path) -> None:
    def respond(path: str, params: dict[str, str]) -> Response:
        query = params.get("query", "")
        if path.endswith("query_range") and 'probe="cross_node_pod"' in query:
            return 200, matrix("worker-1", 0.0, params), 0.0
        if path.endswith("query_range"):
            return (
                200,
                json.dumps({"status": "success", "data": {"resultType": "matrix", "result": []}}).encode(),
                0.0,
            )
        return (
            200,
            json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}).encode(),
            0.0,
        )

    with StubStore(respond) as stub:
        core = make_core(tmp_path, url=stub.url, fakes=False)
        published: list[tuple[str, Any]] = []
        core.publish = lambda event, data: published.append((event, data))  # type: ignore[method-assign]
        core.detections.publish = core.publish

        async def scenario() -> str:
            return await core.detections.run_window()

        assert asyncio.run(scenario()) == "ok"
    found = stored(core.store)
    assert [(d["entity_kind"], d["entity"], d["detector"]) for d in found] == [("node", "worker-1", "rules")]
    assert found[0]["risk"] >= 0.8
    assert found[0]["contributing_signals"][0]["feature"] == "probe_cross_node_success"
    assert [e for e, _ in published] == ["detection.created"]
    assert any(path.endswith("query_range") for path, _ in stub.requests)
    core.detections.close()
    core.store.close()


# ---------------------------------------------------------------- refits: stop flag, flags, errors


class EmptyFrames(FakeExtractor):
    def extract(
        self,
        start: float,
        end: float,
        *,
        step: int | None = None,
        features: Collection[str] | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> Any:
        super().extract(start, end, step=step, features=features, stop=stop)
        return empty_frame()


class SlowFit(HoltWintersDetector):
    """A fit that runs for up to 30 s unless its stop flag is set."""

    def __init__(self) -> None:
        super().__init__(window_seconds=1)
        self.started = threading.Event()
        self.stopped = threading.Event()

    def fit(self, history: Any, *, seed: int, step: int | None = None, stop: Any = None) -> None:
        self.started.set()
        for _ in range(3000):
            if stop is not None and stop():
                self.stopped.set()
                raise Interrupted("stopped")
            time.sleep(0.01)


def test_a_term_that_ends_mid_refit_stops_the_fit_and_frees_the_worker(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    detector = SlowFit()
    engine = RuntimeEngine([detector], window_seconds=1)
    loop = DetectionLoop(
        runtime_settings().intelligence.runtime,
        store=store,
        promql=None,
        heartbeats=HeartbeatTracker(30),
        node_names=lambda: ["w1"],
        drain_states=lambda: {},
        publish=lambda event, data: None,
        engine=engine,
        extractor=EmptyFrames(),  # type: ignore[arg-type]
    )

    async def scenario() -> float:
        task = asyncio.create_task(loop.run())
        assert await asyncio.to_thread(detector.started.wait, 10.0)
        task.cancel()  # leadership lost
        with pytest.raises(asyncio.CancelledError):
            await task
        started = time.monotonic()
        await asyncio.get_running_loop().run_in_executor(loop._pool(), lambda: None)
        return time.monotonic() - started

    waited = asyncio.run(scenario())
    assert detector.stopped.is_set()
    assert waited < 2.0  # the worker did not finish a 30 s refit first
    assert engine.refit_due(time.time())  # nothing was marked fitted: the next term refits
    loop.close()
    store.close()


def test_a_new_term_restores_flagged_points_from_the_store_before_fitting(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.add_detections(
        [
            detection(1, "2026-12-16T09:58:00Z", risk=0.9).to_dict(),
            detection(2, "2026-12-16T09:59:00Z", risk=0.5).to_dict(),  # below investigate
            detection(3, "2026-12-16T08:00:00Z", risk=0.9).to_dict(),  # older than the history
        ]
    )
    engine = FakeEngine()
    engine.due = True
    loop = make_loop(store, engine, FakeExtractor(), [], clock=lambda: 1_797_415_200.0)  # 10:00 on the 16th
    asyncio.run(loop.run_window())
    assert [[d["ts"] for d in batch] for batch in engine.restored] == [["2026-12-16T09:58:00Z"]]
    assert engine.fit_calls == 1
    asyncio.run(loop.run_window())
    assert len(engine.restored) == 1  # once per term
    loop.close()
    store.close()


def test_a_refit_waits_until_the_flagged_points_can_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(tmp_path)
    engine = FakeEngine([detection(1)])
    engine.due = True
    loop = make_loop(store, engine, FakeExtractor(), [])
    monkeypatch.setattr(store, "flag_sources", lambda **kw: (_ for _ in ()).throw(OSError("locked")))
    assert asyncio.run(loop.run_window()) == "ok"  # scored, but not refitted on unflagged history
    assert engine.fit_calls == 0
    monkeypatch.undo()
    assert asyncio.run(loop.run_window()) == "ok"
    assert engine.fit_calls == 1
    loop.close()
    store.close()


def test_failed_feature_queries_and_the_fit_step_show_in_the_report(tmp_path: Path) -> None:
    empty = json.dumps({"status": "success", "data": {"resultType": "matrix", "result": []}}).encode()

    def respond(path: str, params: dict[str, str]) -> Response:
        if "k8s_node_cpu_usage" in params.get("query", ""):
            return 400, b'{"status":"error"}', 0.0
        return 200, empty, 0.0

    store = make_store(tmp_path)
    engine = FakeEngine()
    with StubStore(respond) as stub:
        extractor = FeatureExtractor(PromqlClient(stub.url), window_seconds=1)
        loop = make_loop(store, engine, extractor, [])  # type: ignore[arg-type]
        assert loop.report()["fit_step_seconds"] is None
        assert asyncio.run(loop.run_window()) == "ok"
        report = loop.report()
        assert report["feature_errors"] == {"cpu_saturation/node": "query"}
        engine.due = True
        asyncio.run(loop.run_window())
    assert loop.report()["fit_step_seconds"] == 60
    loop.close()
    store.close()


# ---------------------------------------------------------------- the drain-state input


def test_drain_states_come_from_the_cache(tmp_path: Path) -> None:
    core = make_core(tmp_path)

    def node(name: str, *, cordoned: bool = False) -> dict[str, Any]:
        spec = {"unschedulable": True} if cordoned else {}
        return {"apiVersion": "v1", "kind": "Node", "metadata": {"name": name, "uid": name}, "spec": spec}

    def report(name: str, active: bool) -> dict[str, Any]:
        return {
            "apiVersion": f"{GROUP}/v1alpha1",
            "kind": "NodeReport",
            "metadata": {"name": name, "uid": f"r-{name}"},
            "status": {"upgradeWindow": {"active": active}},
        }

    core.cache.register(NODES)
    core.cache.register(NODE_REPORTS)
    core.cache.replace("nodes", [node("a"), node("b", cordoned=True), node("c"), node("d")])
    core.cache.replace(NODE_REPORTS.name, [report("c", True), report("d", False)])
    assert core.drain_states() == {
        "a": (False, False),
        "b": (True, False),
        "c": (False, True),
        "d": (False, False),
    }
    core.store.close()

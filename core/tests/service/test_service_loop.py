"""The event loop never waits on slow work: `/healthz` answers in about 200 ms whatever runs.

On kind, `/healthz` itself missed its 3 s liveness timeout, so something stalled the asyncio loop
that serves every request. Each test here makes one candidate slow with a fake that sleeps (a
sleep in a thread is harmless; the same sleep on the loop stalls everything) and checks that
`/healthz` keeps answering within `BUDGET` (200 ms). One sample over the budget is tolerated as a
scheduling outlier on a busy machine, but none may reach `STALL_BOUND`: the fakes sleep `SLOW`
(1.5 s), so a loop they block always fails.

- the metrics store (readiness ping, availability check, series queries)
- informer ingest into the cluster cache, while `/readyz` reads the cache
- the change journal's diffing
- snapshot writing and the snapshot diff endpoint
- the remediation pack build, validation and the provider's first TLS set-up
- the incident evaluation (its store reads) and the incident detail (store reads and rollbacks)
- the incident analysis pack build (store and cache reads, redaction) and its answer checks
- the Events store's batch writes and the `/events` reads
- store calls behind API routes, and the store ping behind `/readyz`

Plus the self-observability that would have named the culprit: the loop-lag histogram, the stall
watchdog's stack report and garbage-collection pause timing.
"""

from __future__ import annotations

import asyncio
import copy
import gc
import ssl
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from analysisfixtures import s14_world
from eventfixtures import k8s_event
from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.api.routes import clustermap as clustermap_route
from kubepulse.kb.loader import load_kb
from kubepulse.remediation import analysis_jobs as analysis_jobs_module
from kubepulse.remediation import engine as engine_module
from kubepulse.remediation import incident as incident_module
from kubepulse.remediation.openai_compatible import OpenAICompatibleProvider
from kubepulse.remediation.provider import (
    Attempt,
    AttemptSink,
    JsonSchema,
    LLMProvider,
    Message,
    ProviderResult,
)
from kubepulse.remediation.replay import ReplayProvider
from kubepulse.service import clustermap as clustermap_module
from kubepulse.service import core as core_module
from kubepulse.service import workloads as workloads_module
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.loopwatch import install_gc_timing
from kubepulse.service.promql import PromqlClient
from kubepulse.service.settings import parse_settings
from kubepulse.snapshot.formats import utc_now
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store
from promqlstub import StubStore

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient
from openaistub import StubProvider, completion
from remediationfixtures import S1_REPLAY, as_content, s1_answer, s1_finding, s1_objects, s1_snapshot

BUDGET = 0.2
SLOW = 1.5
STALL_BOUND = 1.0  # below SLOW: a blocked loop always reaches it
TOKEN = "loop-test-token-0123456789"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}
S1_FINDING_ID = "f_6022f649b35e7ade"


class GcPauses:
    """Seconds this test process spent in garbage collection (`gc.callbacks`).

    A collection stops every thread (one GIL): the test client and the server's event loop alike. It
    says nothing about whether a slow call blocked the loop, which is what these tests check, yet
    a 1.2 s collection once pushed one `/healthz` sample past `STALL_BOUND`. The timings below take
    out only the collection time measured during each sample; every other delay still counts, so a
    blocked loop still fails by its full sleep."""

    def __init__(self) -> None:
        self.total = 0.0
        self._started: float | None = None

    def __call__(self, phase: str, info: dict[str, int]) -> None:
        if phase == "start":
            self._started = time.monotonic()
        elif phase == "stop" and self._started is not None:
            self.total += time.monotonic() - self._started
            self._started = None


GC = GcPauses()


@pytest.fixture(autouse=True, scope="module")
def _gc_pauses() -> Iterator[None]:
    gc.callbacks.append(GC)
    yield
    gc.callbacks.remove(GC)


def elapsed(started: float, paused: float) -> float:
    """Seconds since `started` (monotonic) without the collections since `GC.total` was `paused`."""
    return time.monotonic() - started - (GC.total - paused)


def poll(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


class Slow:
    """Stands in for a function: signals `started`, sleeps `seconds`, then calls the real one."""

    def __init__(
        self, real: Callable[..., Any] | None = None, seconds: float = SLOW, result: Any = None
    ) -> None:
        self.real = real
        self.seconds = seconds
        self.result = result
        self.started = threading.Event()
        self.calls = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.started.set()
        time.sleep(self.seconds)
        return self.real(*args, **kwargs) if self.real is not None else self.result


class Core:
    def __init__(
        self,
        tmp_path: Path,
        *,
        provider: LLMProvider | None = None,
        promql: PromqlClient | None = None,
    ) -> None:
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        token_file = tmp_path / "token"
        token_file.write_text(TOKEN, encoding="utf-8")
        options = RuntimeOptions(
            data_dir=tmp_path / "data",
            namespace=None,
            identity="test",
            leader_elect=False,
            informer_kwargs={"retry_failed_seconds": 0.05},
        )
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        fake = FakeKubeClient(s1_objects(), extra_resources=KUBEPULSE_CRDS)
        settings = parse_settings(
            {"agent": {"enabled": False}, "intelligence": {"runtime": {"enabled": False}}}
        )
        self.core = CoreService(settings, options, fake, self.store, kb, promql)
        if provider is not None:
            self.core.remediations.providers = {provider.name: provider}
            self.core.remediations.default_provider = provider.name
        self.app = create_app(self.core, Authenticator("token", token_file))
        self.store.record_run("ua-s1", [s1_finding()])


@pytest.fixture
def cores() -> Iterator[list[Core]]:
    made: list[Core] = []
    yield made
    for core in made:
        core.store.close()


def make(cores: list[Core], tmp_path: Path, **kwargs: Any) -> Core:
    core = Core(tmp_path, **kwargs)
    cores.append(core)
    return core


def ready(client: TestClient) -> None:
    poll(lambda: client.get("/readyz").status_code == 200)


def in_background(fn: Callable[[], Any]) -> threading.Thread:
    thread = threading.Thread(target=fn, daemon=True)
    thread.start()
    return thread


def assert_healthz_fast(client: TestClient, while_: threading.Event | None = None, samples: int = 5) -> None:
    """`/healthz` answers within BUDGET every time while the slow work runs."""
    if while_ is not None:
        assert while_.wait(timeout=30), "the slow fake never ran"
    took = []
    for _ in range(samples):
        started, paused = time.monotonic(), GC.total
        assert client.get("/healthz").status_code == 200
        took.append(elapsed(started, paused))  # a stop-the-world collection is not a blocked loop
        time.sleep(0.05)
    assert max(took) < STALL_BOUND, took
    assert sum(t >= BUDGET for t in took) <= 1, took


def node_change() -> dict[str, Any]:
    node = copy.deepcopy(next(o for o in s1_objects() if o["kind"] == "Node"))
    node["metadata"]["resourceVersion"] = "999999"
    node["metadata"].setdefault("labels", {})["kubepulse.example.io/loop-test"] = "1"
    return node


# ---------------------------------------------------------------- the metrics store


def test_a_hanging_metrics_store_stalls_nothing(tmp_path: Path, cores: list[Core]) -> None:
    with StubStore(lambda path, params: (200, b"{}", 20.0)) as stub:
        # Queries give up after 3 s; the readiness ping after 1 s whatever the client's timeout.
        promql = PromqlClient(stub.url, timeout=3.0, retry=RetryPolicy(attempts=1, base_seconds=0.01))
        env = make(cores, tmp_path, promql=promql)
        with TestClient(env.app) as client:
            ready(client)
            answers: list[Any] = []
            series = in_background(
                lambda: answers.append(client.get("/api/v1/series?feature=node_cpu", headers=AUTH))
            )
            poll(lambda: any(p.endswith("/query_range") for p, _ in stub.requests))
            assert_healthz_fast(client)
            started = time.monotonic()
            assert client.get("/readyz").status_code == 200
            assert time.monotonic() - started < STALL_BOUND  # it used to wait up to 5 s on a ping
            # A request still in flight when TestClient exits hangs its portal: finish it first.
            series.join(timeout=15)
        assert answers[0].status_code == 503


# ---------------------------------------------------------------- the cluster cache and the journal


def test_slow_informer_ingest_does_not_hold_the_cache_lock(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        from kubepulse.service import cache as cache_module

        slow = Slow(cache_module.ingest_with_digests)
        monkeypatch.setattr(cache_module, "ingest_with_digests", slow)
        ingest = in_background(lambda: env.core.cache.apply("nodes", "MODIFIED", node_change()))
        assert slow.started.wait(timeout=10)
        # `/readyz` reads the cache on the loop; with ingest under the lock it would stall the loop.
        readyz = in_background(lambda: client.get("/readyz"))
        assert_healthz_fast(client)
        ingest.join(timeout=10)
        readyz.join(timeout=10)


def test_slow_change_journal_diffing_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        from kubepulse.service import journal as journal_module

        slow = Slow(journal_module.build_record)
        monkeypatch.setattr(journal_module, "build_record", slow)
        change = in_background(lambda: env.core.cache.apply("nodes", "MODIFIED", node_change()))
        readyz = in_background(lambda: client.get("/readyz"))
        assert_healthz_fast(client, slow.started)
        change.join(timeout=10)
        readyz.join(timeout=10)


# ---------------------------------------------------------------- snapshots


def test_slow_snapshot_writing_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    slow = Slow(env.core.snapshotter.write)
    monkeypatch.setattr(env.core.snapshotter, "write", slow)
    with TestClient(env.app) as client:
        assert_healthz_fast(client, slow.started)  # the scheduled snapshot runs once the cache syncs


def test_the_snapshot_diff_runs_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    snapshot = s1_snapshot()
    monkeypatch.setattr(env.core.snapshotter, "load", lambda snapshot_id: snapshot)
    slow = Slow(result={"from": "a", "to": "b", "added": [], "removed": [], "changed": []})
    monkeypatch.setattr("kubepulse.api.routes.snapshots.hidden_snapshot_diff", slow)
    with TestClient(env.app) as client:
        ready(client)
        diff = in_background(
            lambda: client.get("/api/v1/snapshots/diff?a=0123456789abcdef&b=fedcba9876543210", headers=AUTH)
        )
        assert_healthz_fast(client, slow.started)
        diff.join(timeout=10)


# ---------------------------------------------------------------- remediation


def test_a_slow_pack_build_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = Slow(engine_module.build)
    monkeypatch.setattr(engine_module, "build", slow)
    env = make(cores, tmp_path, provider=ReplayProvider.load(S1_REPLAY))
    with TestClient(env.app) as client:
        ready(client)
        assert (
            client.post(f"/api/v1/findings/{S1_FINDING_ID}/remediations", json={}, headers=AUTH).status_code
            == 202
        )
        assert_healthz_fast(client, slow.started)


def test_slow_validation_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = Slow(engine_module.run_chain)
    monkeypatch.setattr(engine_module, "run_chain", slow)
    env = make(cores, tmp_path, provider=ReplayProvider.load(S1_REPLAY))
    with TestClient(env.app) as client:
        ready(client)
        job = client.post(f"/api/v1/findings/{S1_FINDING_ID}/remediations", json={}, headers=AUTH).json()
        assert_healthz_fast(client, slow.started)
        poll(
            lambda: (
                client.get(f"/api/v1/remediations/{job['id']}", headers=AUTH).json()["state"] == "completed"
            )
        )


def test_the_first_tls_set_up_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = Slow(result=ssl.create_default_context())
    monkeypatch.setattr("kubepulse.remediation.openai_compatible._tls_context", slow)
    with StubProvider([completion(as_content(s1_answer()))]) as stub:
        provider = OpenAICompatibleProvider(base_url=stub.base_url, model="m", timeout_seconds=10)
        env = make(cores, tmp_path, provider=provider)
        with TestClient(env.app) as client:
            ready(client)
            client.post(f"/api/v1/findings/{S1_FINDING_ID}/remediations", json={}, headers=AUTH)
            assert_healthz_fast(client, slow.started)


# ---------------------------------------------------------------- incidents


def test_a_slow_incident_evaluation_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    slow = Slow(env.store.incidents_for_restore)
    monkeypatch.setattr(env.store, "incidents_for_restore", slow)
    with TestClient(env.app) as client:
        # The leader's first evaluation restores from the store once the cache has synced.
        assert_healthz_fast(client, slow.started)
        poll(lambda: env.core.incidents.report()["last_result"] == "ok")


def test_slow_event_store_writes_and_reads_stay_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    event = k8s_event(
        "BackOff", "Back-off restarting failed container", name="web-1", first=utc_now(), uid="loop-ev"
    )
    env.core.kube.add({"apiVersion": "events.k8s.io/v1", "kind": "Event", **event})  # type: ignore[attr-defined]
    slow_merge = Slow(env.store.merge_events)
    monkeypatch.setattr(env.store, "merge_events", slow_merge)
    with TestClient(env.app) as client:
        # The leader's Events store lists the Event and merges it on a worker thread.
        assert_healthz_fast(client, slow_merge.started)
        poll(lambda: env.core.events_store.last_write_at is not None)
        slow_list = Slow(env.store.list_events)
        monkeypatch.setattr(env.store, "list_events", slow_list)
        answers: list[Any] = []
        listing = in_background(lambda: answers.append(client.get("/api/v1/events", headers=AUTH)))
        assert_healthz_fast(client, slow_list.started)
        listing.join(timeout=10)
    assert answers[0].status_code == 200
    assert [i["reason"] for i in answers[0].json()["items"]] == ["BackOff"]


def test_the_incident_detail_runs_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        slow = Slow(env.store.get_incident)
        monkeypatch.setattr(env.store, "get_incident", slow)
        answers: list[Any] = []
        detail = in_background(
            lambda: answers.append(client.get("/api/v1/incidents/i_0000000000000001", headers=AUTH))
        )
        assert_healthz_fast(client, slow.started)
        detail.join(timeout=10)
    assert answers[0].status_code == 404


# ---------------------------------------------------------------- incident analyses


class AnyAnswer:
    """A provider that answers every prompt with the same content (the checks are what is timed)."""

    name = "any"
    model = "any-model"

    def __init__(self, content: str) -> None:
        self.content = content

    async def complete(
        self,
        messages: Sequence[Message],
        schema: JsonSchema,
        *,
        temperature: float,
        max_tokens: int,
        seed: int | None,
        on_attempt: AttemptSink | None = None,
    ) -> ProviderResult:
        attempt = Attempt(
            ts=utc_now(),
            latency_ms=0,
            outcome="ok",
            structured_output=True,
            response=self.content,
            model=self.model,
        )
        if on_attempt is not None:
            await on_attempt(attempt)
        return ProviderResult(self.content, self.model, (attempt,), True)


def analysis_core(cores: list[Core], tmp_path: Path, provider: LLMProvider) -> tuple[Core, str]:
    env = make(cores, tmp_path)
    env.core.analyses.providers = {provider.name: provider}
    env.core.analyses.default_provider = provider.name
    incident = s14_world()["incident"].to_dict()
    env.store.save_incidents([incident])
    return env, str(incident["id"])


def test_a_slow_incident_pack_build_stays_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = Slow(analysis_jobs_module.prepare)
    monkeypatch.setattr(analysis_jobs_module, "prepare", slow)
    env, incident_id = analysis_core(cores, tmp_path, ReplayProvider())
    with TestClient(env.app) as client:
        ready(client)
        answers: list[Any] = []
        post = in_background(
            lambda: answers.append(
                client.post(f"/api/v1/incidents/{incident_id}/analysis", json={}, headers=AUTH)
            )
        )
        assert_healthz_fast(client, slow.started)
        post.join(timeout=10)
    assert answers[0].status_code == 202


def test_slow_incident_analysis_checks_stay_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = Slow(incident_module.check_answer)
    monkeypatch.setattr(incident_module, "check_answer", slow)
    answer = (
        '{"insufficient_context": true, "probable_cause": "no cause", "confidence": 0, '
        '"citations": [], "actions": []}'
    )
    env, incident_id = analysis_core(cores, tmp_path, AnyAnswer(answer))
    with TestClient(env.app) as client:
        ready(client)
        job = client.post(f"/api/v1/incidents/{incident_id}/analysis", json={}, headers=AUTH).json()
        assert_healthz_fast(client, slow.started)
        poll(lambda: client.get(f"/api/v1/analyses/{job['id']}", headers=AUTH).json()["state"] == "completed")


# ---------------------------------------------------------------- the store


def test_slow_store_calls_behind_routes_stay_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        slow = Slow(env.store.list_findings)
        monkeypatch.setattr(env.store, "list_findings", slow)
        answers: list[Any] = []
        findings = in_background(lambda: answers.append(client.get("/api/v1/findings", headers=AUTH)))
        assert_healthz_fast(client, slow.started)
        findings.join(timeout=10)
    assert answers[0].status_code == 200


def test_slow_workload_tallies_stay_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /workloads` walks every pod (service/workloads.py): on a worker thread."""
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        slow = Slow(workloads_module.tally_pods)
        monkeypatch.setattr(workloads_module, "tally_pods", slow)
        answers: list[Any] = []
        listing = in_background(lambda: answers.append(client.get("/api/v1/workloads", headers=AUTH)))
        assert_healthz_fast(client, slow.started)
        listing.join(timeout=10)
    assert answers[0].status_code == 200


@pytest.mark.parametrize(
    ("module", "slow_part", "path"),
    [(clustermap_module, "build_map", "map"), (clustermap_route, "part_pods", "map/pods?node=w1")],
)
def test_a_slow_cluster_map_stays_off_the_loop(
    tmp_path: Path,
    cores: list[Core],
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
    slow_part: str,
    path: str,
) -> None:
    """`GET /map` builds on a thread of its own, and the pods of one part come from a worker thread."""
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        slow = Slow(getattr(module, slow_part))
        monkeypatch.setattr(module, slow_part, slow)
        answers: list[Any] = []
        asking = in_background(lambda: answers.append(client.get(f"/api/v1/{path}", headers=AUTH)))
        assert_healthz_fast(client, slow.started)
        asking.join(timeout=10)
    assert answers[0].status_code == 200


def test_slow_settings_views_and_validation_stay_off_the_loop(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /settings` builds its view and `PUT /settings` validates (a runtime-engine build for
    detector lists) on worker threads (service/overrides.py)."""
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        view = Slow(env.core.overrides.view)
        monkeypatch.setattr(env.core.overrides, "view", view)
        answers: list[Any] = []
        reading = in_background(lambda: answers.append(client.get("/api/v1/settings", headers=AUTH)))
        assert_healthz_fast(client, view.started)
        reading.join(timeout=10)
        check = Slow(core_module.check_change)
        monkeypatch.setattr(core_module, "check_change", check)
        body = {"set": {"intelligence.runtime.thresholds.pause": 0.9}}
        writing = in_background(
            lambda: answers.append(client.put("/api/v1/settings", json=body, headers=AUTH))
        )
        assert_healthz_fast(client, check.started)
        writing.join(timeout=10)
    assert [a.status_code for a in answers] == [200, 200]


def test_a_hanging_store_ping_answers_readyz_before_the_probe_times_out(
    tmp_path: Path, cores: list[Core], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        slow = Slow(env.store.ping, seconds=10.0)
        monkeypatch.setattr(env.store, "ping", slow)
        readyz: list[Any] = []
        started, paused = time.monotonic(), GC.total
        probe = in_background(lambda: readyz.append(client.get("/readyz")))
        assert_healthz_fast(client, slow.started)
        probe.join(timeout=10)
        took = elapsed(started, paused)
    assert took < 3.0  # the kubelet's probe timeout (the ping hangs 10 s: a wait on it fails)
    assert readyz[0].status_code == 503
    assert readyz[0].json()["checks"]["store"]["ok"] is False


# ---------------------------------------------------------------- self-observability


def sample(name: str, labels: dict[str, str] | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


def test_a_stall_is_measured_counted_and_located(tmp_path: Path, cores: list[Core]) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        poll(lambda: sample("kubepulse_core_event_loop_lag_seconds_count") > 0)
        stalls = sample("kubepulse_core_event_loop_stalls_total")

        async def blocking_call_on_the_loop() -> None:
            time.sleep(1.6)  # exactly what must never happen

        client.portal.call(blocking_call_on_the_loop)
        poll(lambda: env.core.loopwatch.last_stall is not None, timeout=5)
        assert sample("kubepulse_core_event_loop_stalls_total") == stalls + 1
        where = env.core.loopwatch.last_stall or []
        assert any("blocking_call_on_the_loop" in frame for frame in where), where
        # The lag is recorded when the tick task runs again, just after the loop is released.
        poll(lambda: env.core.loopwatch.max_lag >= 1.0, timeout=5)
        assert sample("kubepulse_core_event_loop_lag_seconds_bucket", {"le": "+Inf"}) > sample(
            "kubepulse_core_event_loop_lag_seconds_bucket", {"le": "1.0"}
        )


def test_garbage_collection_pauses_are_timed() -> None:
    install_gc_timing()
    before = sample("kubepulse_core_gc_pause_seconds_count", {"generation": "2"})
    gc.collect()
    assert sample("kubepulse_core_gc_pause_seconds_count", {"generation": "2"}) == before + 1


def test_the_loop_watch_stops_with_core(tmp_path: Path, cores: list[Core]) -> None:
    env = make(cores, tmp_path)
    with TestClient(env.app) as client:
        ready(client)
        assert env.core.loopwatch._watchdog is not None
        watchdog = env.core.loopwatch._watchdog
    watchdog.join(timeout=2)
    assert not watchdog.is_alive()
    asyncio.run(asyncio.sleep(0))  # nothing left scheduled on a closed loop

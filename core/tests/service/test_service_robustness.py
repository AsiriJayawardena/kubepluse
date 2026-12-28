"""Background loops survive transport errors and slow Lease calls (review findings 1, 6, 10, 12, 18).

- a failure while reading or decoding a response body is a `KubeApiError(0, ...)`;
- an informer, the discovery loop and the elector recover from an exception that is not a
  `KubeApiError`, and `/readyz` reports a loop that stopped or keeps failing;
- the leader steps down at `last_renew + renew_deadline` even while a Lease request is in flight;
- a discovery run that could not read one group does not stop that group's informers;
- a list is reduced page by page.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from urllib3.exceptions import ProtocolError, ReadTimeoutError

from kubepulse.kb.loader import load_kb
from kubepulse.service import core as core_module
from kubepulse.service.cache import CacheEvent
from kubepulse.service.clustermap import Behind
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.discovery import ApiResource
from kubepulse.service.informer import Informer
from kubepulse.service.kube import MAX_MESSAGE, KubeApiError, RestKubeClient, RetryPolicy
from kubepulse.service.leader import Attempt, LeaderElector, LeaseClient
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import LISTWATCH, FakeKubeClient, Running, wait_for

FAST = RetryPolicy(attempts=1_000_000, base_seconds=0.01, max_seconds=0.02)


def pod(name: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": "shop"},
        "spec": {"containers": [{"name": "c", "image": "c:1"}]},
    }


# ---------------------------------------------------------------- the REST client (finding 1)


class StubResponse:
    def __init__(self, status: int = 200, body: bytes = b"{}", read_error: Exception | None = None) -> None:
        self.status = status
        self.reason = "OK" if status < 300 else "Error"
        self._body = body
        self._read_error = read_error
        self.released = False

    def read(self) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        return self._body

    def release_conn(self) -> None:
        self.released = True


class StubApi:
    """The slice of the official ApiClient that `RestKubeClient` uses."""

    def __init__(self, responses: list[StubResponse]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def param_serialize(self, **kwargs: Any) -> tuple[str, str, dict[str, str], None, None]:
        return kwargs["method"], "http://api.invalid" + kwargs["resource_path"], {}, None, None

    def call_api(self, verb: str, url: str, **_: Any) -> Any:
        self.calls.append(verb)
        response = self.responses.pop(0)

        class Result:
            pass

        result = Result()
        result.response = response  # type: ignore[attr-defined]
        return result


def rest(responses: list[StubResponse], attempts: int = 3) -> tuple[RestKubeClient, StubApi]:
    api = StubApi(responses)
    return RestKubeClient(api, retry=RetryPolicy(attempts=attempts), sleep=lambda _: None), api


@pytest.mark.parametrize(
    "error",
    [
        ProtocolError("Connection broken: IncompleteRead(3 bytes read)"),
        ReadTimeoutError(None, "http://api.invalid", "Read timed out."),  # type: ignore[arg-type]
        ConnectionResetError("reset by peer"),
    ],
)
def test_a_body_read_failure_is_a_kube_api_error_and_is_retried(error: Exception) -> None:
    client, api = rest([StubResponse(read_error=error), StubResponse(body=b'{"ok": true}')])
    assert client.request("GET", "/version") == {"ok": True}
    assert api.calls == ["GET", "GET"]

    client, api = rest([StubResponse(read_error=error) for _ in range(3)])
    with pytest.raises(KubeApiError) as caught:
        client.request("GET", "/version")
    assert caught.value.status == 0
    assert caught.value.reason == f"response read failed ({error.__class__.__name__})"
    assert "Connection broken" not in str(caught.value)  # the class only, never the message


def test_a_body_that_is_not_json_is_a_kube_api_error() -> None:
    client, _ = rest([StubResponse(body=b"<html>proxy error</html>") for _ in range(3)])
    with pytest.raises(KubeApiError) as caught:
        client.request("GET", "/version")
    assert caught.value.status == 0
    assert "proxy error" not in str(caught.value)


def test_the_api_servers_message_is_kept_apart_from_the_error_text() -> None:
    message = 'admission webhook "policy.example.com" denied the request: image "canary-7f3a" is not signed'
    body = json.dumps({"kind": "Status", "reason": "Forbidden", "message": message}).encode()
    client, _ = rest([StubResponse(status=403, body=body)])
    with pytest.raises(KubeApiError) as caught:
        client.request("PATCH", "/apis/apps/v1/namespaces/shop/deployments/web", body=[], retry=False)
    error = caught.value
    assert (error.status, error.reason, error.message) == (403, "Forbidden", message)
    # Core logs errors with str(); the message can quote object content.
    assert "canary-7f3a" not in str(error)
    assert "canary-7f3a" not in repr(error)
    assert str(error) == "PATCH /apis/apps/v1/namespaces/shop/deployments/web: 403 Forbidden"


@pytest.mark.parametrize("body", [b"", b"<html>proxy error</html>", b"[]", b'{"message": 7}'])
def test_an_error_body_that_is_no_status_gives_no_message(body: bytes) -> None:
    client, _ = rest([StubResponse(status=502, body=body)], attempts=1)
    with pytest.raises(KubeApiError) as caught:
        client.request("POST", "/version")
    assert (caught.value.reason, caught.value.message) == ("Error", "")


def test_a_huge_message_is_cut() -> None:
    body = json.dumps({"kind": "Status", "reason": "Invalid", "message": "x" * 100_000}).encode()
    client, _ = rest([StubResponse(status=422, body=body)])
    with pytest.raises(KubeApiError) as caught:
        client.request("PATCH", "/version", body=[])
    assert len(caught.value.message) == MAX_MESSAGE


def test_the_error_body_of_a_non_2xx_watch_response_cannot_escape_either() -> None:
    client, _ = rest([StubResponse(status=500, read_error=ProtocolError("broken"))])
    with pytest.raises(KubeApiError) as caught:
        client.watch("/api/v1/pods", query={"allowWatchBookmarks": "true"}, timeout=5)
    assert caught.value.status == 0


def test_retry_rules_patch_is_retried_post_is_not_and_retry_false_sends_once() -> None:
    client, api = rest([StubResponse(status=500), StubResponse(body=b"{}")])
    client.request("PATCH", "/apis/g/v1/things/x/status", body={})
    assert api.calls == ["PATCH", "PATCH"]

    client, api = rest([StubResponse(status=500), StubResponse(body=b"{}")])
    with pytest.raises(KubeApiError):
        client.request("POST", "/apis/g/v1/things", body={})
    assert api.calls == ["POST"]

    client, api = rest([StubResponse(status=503), StubResponse(body=b"{}")])
    with pytest.raises(KubeApiError):
        client.request("GET", "/version", retry=False)
    assert api.calls == ["GET"]


# ---------------------------------------------------------------- informers (finding 1)


def test_an_informer_recovers_from_an_exception_raised_by_the_list() -> None:
    fake = FakeKubeClient([pod("a")])
    fake.fail_next("GET", "/api/v1/pods", ConnectionResetError("reset"))
    with Running(fake, informer_kwargs={"backoff": FAST}) as running:
        informer = running.factory.informers["pods"]
        assert informer.alive
        assert [o["metadata"]["name"] for o in running.cache.list_objects("pods")] == ["a"]
        fake.add(pod("b"), event=True)
        wait_for(lambda: len(running.cache.list_objects("pods")) == 2)
        assert informer.failures == 0


def test_an_informer_recovers_from_an_exception_raised_by_the_watch() -> None:
    fake = FakeKubeClient([pod("a")])
    fake.fail_next("WATCH", "/api/v1/pods", ValueError("boom"))
    with Running(fake, informer_kwargs={"backoff": FAST}) as running:
        fake.add(pod("b"), event=True)
        wait_for(lambda: len(running.cache.list_objects("pods")) == 2)
        assert running.factory.informers["pods"].alive


class ExplodingStream:
    def __iter__(self) -> Iterator[dict[str, Any]]:
        raise ConnectionResetError("stream torn down")

    def close(self) -> None:
        pass


class TornStreamClient:
    """The fake API, except that the first watch stream dies with a non-API exception."""

    def __init__(self, fake: FakeKubeClient) -> None:
        self.fake = fake
        self.torn = False

    def request(self, *args: Any, **kwargs: Any) -> Any:
        return self.fake.request(*args, **kwargs)

    def watch(self, path: str, *, query: Mapping[str, str], timeout: float) -> Any:
        if not self.torn and path == "/api/v1/pods":
            self.torn = True
            return ExplodingStream()
        return self.fake.watch(path, query=query, timeout=timeout)


def test_an_informer_recovers_from_a_stream_that_dies_mid_body() -> None:
    fake = FakeKubeClient([pod("a")])
    client = TornStreamClient(fake)
    running = Running(fake, informer_kwargs={"backoff": FAST})
    running.factory.client = client  # type: ignore[assignment]
    with running:
        fake.add(pod("b"), event=True)
        wait_for(lambda: len(running.cache.list_objects("pods")) == 2)
        assert client.torn
        assert running.factory.informers["pods"].alive


class Scripted:
    """Answers lists and watches in this order, and notes since when the informer was failing each time."""

    def __init__(self, *steps: tuple[str, Exception | None]) -> None:
        self.steps = list(steps)
        self.seen: list[float | None] = []
        self.informer = Informer(
            self,  # type: ignore[arg-type]
            ApiResource("", "v1", "pods", "Pod", True, LISTWATCH),
            RecordingSink(),
            backoff=FAST,
            retry_failed_seconds=0,
        )

    def _step(self, what: str) -> None:
        expected, error = self.steps.pop(0)
        assert what == expected
        self.seen.append(self.informer.failing_since)
        if not self.steps:
            self.informer.stop()
        if error is not None:
            raise error

    def request(self, *_: Any, **__: Any) -> Any:
        self._step("list")
        return {"metadata": {"resourceVersion": "1"}, "items": []}

    def watch(self, *_: Any, **__: Any) -> Any:
        self._step("watch")
        return EmptyStream()


class EmptyStream:
    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(())

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "error", [KubeApiError(0, "unreachable"), KubeApiError(403, "Forbidden"), ValueError("a bug")]
)
def test_an_informer_knows_since_when_it_cannot_follow(error: Exception) -> None:
    client = Scripted(
        ("list", None),
        ("watch", None),
        ("watch", error),
        ("list", error),
        ("list", None),
        ("watch", None),
    )
    before = time.time()
    client.informer.run()
    first, watching, broken, again, still, after = client.seen
    assert (first, watching, broken, after) == (None, None, None, None)
    assert again is not None
    assert before <= again <= time.time()
    assert still == again  # since the first failure, not the last


def test_an_informer_whose_place_in_the_history_is_gone_follows_again_at_once() -> None:
    client = Scripted(("list", None), ("watch", KubeApiError(410, "Gone")), ("list", None), ("watch", None))
    client.informer.run()
    assert client.seen == [None] * 4


# ---- the list is staged page by page (finding 12)


class RecordingStage:
    def __init__(self, sink: RecordingSink) -> None:
        self.sink = sink
        self.pages: list[int] = []
        self.committed = False

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        self.pages.append(len(list(raw_objects)))

    def commit(self) -> None:
        self.committed = True


class RecordingSink:
    def __init__(self) -> None:
        self.stages: list[RecordingStage] = []
        self.replaced = False

    def begin_replace(self, name: str) -> RecordingStage:
        stage = RecordingStage(self)
        self.stages.append(stage)
        return stage

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        self.replaced = True

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:  # pragma: no cover
        pass

    def mark_failed(self, name: str, reason: str) -> None:  # pragma: no cover
        pass


PODS = ApiResource("", "v1", "pods", "Pod", True, LISTWATCH)


def test_each_page_is_handed_over_as_it_arrives_and_committed_once() -> None:
    fake = FakeKubeClient([pod(f"p{i}") for i in range(5)])
    sink = RecordingSink()
    Informer(fake, PODS, sink, page_size=2)._list()
    assert [(s.pages, s.committed) for s in sink.stages] == [([2, 2, 1], True)]
    assert not sink.replaced


def test_an_expired_continue_token_restarts_with_a_fresh_stage() -> None:
    fake = FakeKubeClient([pod(f"p{i}") for i in range(5)])
    fake.fail_next("GET", "/api/v1/pods", KubeApiError(410, "Expired"), after=1)  # the second page
    sink = RecordingSink()
    Informer(fake, PODS, sink, page_size=2)._list()
    assert [(s.pages, s.committed) for s in sink.stages] == [([2], False), ([2, 2, 1], True)]


# ---------------------------------------------------------------- the discovery loop (finding 1)


def make_core(tmp_path: Path, fake: FakeKubeClient, **options: Any) -> CoreService:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    opts = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=None,
        identity="test",
        leader_elect=False,
        informer_kwargs={"retry_failed_seconds": 0.05, "backoff": FAST},
        discovery_backoff=FAST,
        **options,
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    return CoreService(parse_settings({"agent": {"enabled": False}}), opts, fake, Store(engine), kb)


def test_the_discovery_loop_survives_an_exception_that_is_not_an_api_error(tmp_path: Path) -> None:
    fake = FakeKubeClient([pod("a")])
    fake.fail_next("GET", "/version", ConnectionResetError("reset"))
    fake.fail_next("GET", "/version", ValueError("boom"))
    core = make_core(tmp_path, fake)

    async def scenario() -> None:
        await core.start()
        try:
            await asyncio.wait_for(core.discovered.wait(), timeout=10)
            wait_for(core.cache.synced)
            assert core.discovery_failures == 0
            assert [t for t in core._tasks if t.get_name() == "discovery" and t.done()] == []
        finally:
            await core.stop()

    asyncio.run(scenario())
    core.store.close()


# ---------------------------------------------------------------- a picture of the past (api.md "Map")


def test_core_says_since_when_it_cannot_follow_the_cluster(tmp_path: Path) -> None:
    others = [{"apiVersion": "v1", "kind": kind, "metadata": {"name": "x"}} for kind in ("Node", "Namespace")]
    core = make_core(tmp_path, FakeKubeClient([pod("a"), *others]))

    async def scenario() -> None:
        await core.start()
        try:
            await asyncio.wait_for(core.discovered.wait(), timeout=10)
            wait_for(core.cache.synced)
            assert core.behind() is None

            now, informers = time.time(), core.factory.informers
            informers["namespaces"].failing_since = now - 900  # not a part of the map
            informers["nodes"].failing_since = now - 14  # a short break does not show
            assert core.behind() is None
            informers["nodes"].failing_since = now - 60
            informers["pods"].failing_since = now - 30
            assert core.behind() == Behind(datetime.fromtimestamp(now - 60, UTC), ("nodes", "pods"))

            core.heartbeats._contact_at = now - 40  # no answer at all since then
            assert core.behind() == Behind(datetime.fromtimestamp(now - 40, UTC))
            core.heartbeats.contact()
            informers["nodes"].failing_since = informers["pods"].failing_since = None
            assert core.behind() is None
        finally:
            await core.stop()

    asyncio.run(scenario())
    core.store.close()


# ---------------------------------------------------------------- /readyz reports dead and failing loops


def test_readiness_reports_a_stopped_loop_and_a_persistently_failing_one(tmp_path: Path) -> None:
    fake = FakeKubeClient([pod("a")])
    core = make_core(tmp_path, fake)

    async def scenario() -> None:
        await core.start()
        try:
            await asyncio.wait_for(core.discovered.wait(), timeout=10)
            wait_for(core.cache.synced)
            healthy = await core.readiness()
            assert healthy.ready
            assert healthy.checks["loops"] == {"ok": True, "stopped": [], "failing": []}

            informer = core.factory.informers["pods"]
            informer.failures = 7  # failing, still running
            failing = await core.readiness()
            assert failing.ready
            assert failing.checks["loops"]["failing"] == ["informer:pods"]
            informer.failures = 0

            dead = threading.Thread(target=lambda: None)
            dead.start()
            dead.join()
            informer._thread = dead  # its loop ended although nobody stopped it
            stopped = await core.readiness()
            assert not stopped.ready
            assert stopped.checks["loops"]["stopped"] == ["informer:pods"]
            assert stopped.checks["loops"]["ok"] is False
            informer._thread = None
        finally:
            await core.stop()

    asyncio.run(scenario())
    core.store.close()


def test_readiness_reports_a_finished_background_task(tmp_path: Path) -> None:
    core = make_core(tmp_path, FakeKubeClient())

    async def scenario() -> None:
        async def ends() -> None:
            return None

        task = asyncio.create_task(ends(), name="heartbeats")
        core._tasks.append(task)
        await task
        assert core.loop_health()["stopped"] == ["heartbeats"]
        core._tasks.clear()

    asyncio.run(scenario())
    core.store.close()


# ---------------------------------------------------------------- the elector (findings 1 and 6)

NS = "kubepulse-system"
NAME = "kubepulse-core-leader"
LEASE_PATH = f"/apis/coordination.k8s.io/v1/namespaces/{NS}/leases/{NAME}"


def elector(fake: FakeKubeClient, identity: str, log: list[str], **kwargs: Any) -> LeaderElector:
    async def started() -> None:
        log.append(f"{identity}:start")

    async def stopped() -> None:
        log.append(f"{identity}:stop")

    return LeaderElector(
        LeaseClient(fake, NS, NAME), identity, on_started=started, on_stopped=stopped, **kwargs
    )


def test_a_round_that_raises_something_other_than_an_api_error_is_an_error_round() -> None:
    fake = FakeKubeClient()
    a = elector(fake, "core-a", [])
    fake.fail_next("GET", LEASE_PATH, ConnectionResetError("reset"))
    assert a.try_acquire_or_renew() is Attempt.ERROR
    assert a.try_acquire_or_renew() is Attempt.HELD


def test_the_elector_keeps_running_when_a_step_raises() -> None:
    fake = FakeKubeClient()
    log: list[str] = []
    a = elector(fake, "core-a", log, retry_period=0.01)
    real_step = a.step
    calls = {"n": 0}

    async def flaky_step() -> Attempt:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("bug in a callback")
        return await real_step()

    a.step = flaky_step  # type: ignore[method-assign]

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(a.run(stop))
        for _ in range(300):
            if a.is_leader:
                break
            await asyncio.sleep(0.01)
        assert a.is_leader
        assert not task.done()
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert log == ["core-a:start", "core-a:stop"]


def test_a_slow_lease_request_stops_leading_before_a_standby_could_acquire() -> None:
    """The renew call hangs past the deadline: the leader steps down at the deadline, not when the
    call returns, and well before another replica may take the Lease (lease_duration)."""
    fake = FakeKubeClient()
    log: list[str] = []
    a = elector(
        fake,
        "core-a",
        log,
        lease_duration=3.0,
        renew_deadline=0.6,
        retry_period=0.05,
    )
    stopped_at: list[float] = []

    async def stopped() -> None:
        stopped_at.append(time.monotonic())
        log.append("core-a:stop")

    a.on_stopped = stopped

    async def scenario() -> tuple[float, float]:
        stop = asyncio.Event()
        task = asyncio.create_task(a.run(stop))
        for _ in range(300):
            if a.is_leader:
                break
            await asyncio.sleep(0.01)
        assert a.is_leader
        renewed = a._last_renew
        fake.delays[("GET", LEASE_PATH)] = 2.5  # every following round hangs
        for _ in range(500):
            if not a.is_leader:
                break
            await asyncio.sleep(0.01)
        assert not a.is_leader
        lost = time.monotonic()
        stop.set()
        fake.delays.clear()
        await asyncio.wait_for(task, timeout=10)
        return renewed, lost

    renewed, _ = asyncio.run(scenario())
    assert stopped_at, "on_stopped was never called"
    # Stopped by the renew deadline (plus scheduling slack), long before the request returned (2.5 s)
    # and before a standby could acquire the Lease (3 s after the last renewal).
    assert stopped_at[0] - renewed < 1.5
    assert stopped_at[0] - renewed < 3.0


def test_lease_calls_do_not_retry_and_use_their_own_thread() -> None:
    fake = FakeKubeClient()
    seen: list[tuple[str, bool, float]] = []
    real_request = fake.request

    def spy(method: str, path: str, **kwargs: Any) -> Any:
        seen.append((threading.current_thread().name, kwargs.get("retry", True), kwargs["timeout"]))
        return real_request(method, path, **kwargs)

    fake.request = spy  # type: ignore[method-assign]
    a = elector(fake, "core-a", [])

    async def scenario() -> None:
        await a.step()

    asyncio.run(scenario())
    assert seen
    assert all(
        name.startswith("leader-lease") and retry is False and timeout <= 5.0 for name, retry, timeout in seen
    )


# ---------------------------------------------------------------- partial discovery (finding 10)

CALICO = "bgppeers.crd.projectcalico.org"
CALICO_VERSION_PATH = "/apis/crd.projectcalico.org/v1"


def bgp_peer(name: str) -> dict[str, Any]:
    return {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {"name": name},
        "spec": {"peerIP": "10.0.0.1", "asNumber": 64512},
    }


def test_a_group_whose_discovery_failed_keeps_its_informers_and_objects() -> None:
    fake = FakeKubeClient([pod("a"), bgp_peer("p1")])
    with Running(fake) as running:
        events: list[CacheEvent] = []
        running.cache.add_listener(events.append)
        informer = running.factory.informers[CALICO]

        fake.fail_next("GET", CALICO_VERSION_PATH, KubeApiError(503, "ServiceUnavailable"))
        _, stopped = running.factory.refresh()

        assert stopped == []
        assert running.factory.informers[CALICO] is informer
        assert not informer.stopped
        assert running.cache.has_resource(CALICO)
        assert len(running.cache.list_objects(CALICO)) == 1
        assert [e for e in events if e.type == "DELETED"] == []
        assert running.factory.warnings  # the partial-discovery warning is still raised

        # The next, complete discovery changes nothing either: no re-baseline.
        running.factory.refresh()
        assert running.factory.informers[CALICO] is informer
        assert [e for e in events if e.type == "DELETED"] == []


def test_a_resource_that_discovery_no_longer_lists_is_removed() -> None:
    fake = FakeKubeClient([pod("a"), bgp_peer("p1")])
    with Running(fake) as running:
        del fake.collections[("crd.projectcalico.org", "bgppeers")]
        _, stopped = running.factory.refresh()
        assert stopped == [CALICO]
        assert CALICO not in running.factory.informers
        assert not running.cache.has_resource(CALICO)


# ---- the previous term finishes first (finding 18)


def test_a_new_term_waits_for_the_previous_journal_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core_module, "LEADER_STOP_TIMEOUT", 0.05)
    core = make_core(tmp_path, FakeKubeClient())
    log: list[str] = []
    runs = {"n": 0}

    async def slow_to_stop() -> None:
        runs["n"] += 1
        mine = runs["n"]
        log.append(f"start {mine}")
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.3)  # still writing when the term ends
            log.append(f"end {mine}")

    core.journal.run = slow_to_stop  # type: ignore[method-assign]

    async def scenario() -> None:
        await core._start_leading()
        await asyncio.sleep(0.05)
        await core._stop_leading()  # waits only 0.05 s: the journal task is still finishing
        assert core._lingering
        await core._start_leading()  # must wait for it
        await asyncio.sleep(0.05)
        await core._stop_leading()
        await asyncio.wait(core._lingering, timeout=2)

    asyncio.run(scenario())
    core.store.close()
    assert log == ["start 1", "end 1", "start 2", "end 2"]


def test_the_watchdog_steps_down_at_the_deadline_while_a_round_is_stuck() -> None:
    """Even when the round itself never returns, the watchdog stops leading at the renew deadline."""
    fake = FakeKubeClient()
    log: list[str] = []
    a = elector(fake, "core-a", log, renew_deadline=0.2)

    async def scenario() -> None:
        a._last_renew = time.monotonic()
        await a._set_leader(True)
        assert a.is_leader
        await asyncio.sleep(0.05)
        assert a.is_leader  # inside the deadline
        for _ in range(200):
            if not a.is_leader:
                break
            await asyncio.sleep(0.01)
        assert not a.is_leader

    asyncio.run(scenario())
    assert log == ["core-a:start", "core-a:stop"]

"""The Events store's service side (`service/eventstore.py`; data-formats §10; api.md "Events").

A fake API server (recorded-style `events.k8s.io/v1` objects) and a SQLite store backend. Covered:
- parsing: the kubelet (`deprecated*`) and events.k8s.io (`series`, MicroTime) forms, the core/v1
  form, the reporting controller fallback, missing fields, field cuts;
- scrubbing before storing: canary credentials in messages never reach the store, the logs or the
  stored rows; image digests and the texts the incident rules match on stay as they are;
- the buffer: dedupe and coalescing per Event object, back-pressure and overflow, put-back order,
  closing a term;
- the leader task over the fake API server: first list, a watch update, `410 Gone` relist without
  counting twice, an expired Event, a forbidden list, a failed write retried without loss, readiness
  and loop reports, metrics;
- the incident controller fed by core's Events store: an `Unhealthy` Event alone (every container
  ready) opens a `probe_failure` incident with an `event` trigger, and the analysis pack's inputs
  carry the Event; without Events it opens nothing. S14 with the kubelet's Events gives the same one
  `image_pull` incident linked to the image change, with `event` triggers too. The S15 control (a
  StatefulSet pod re-created under its name, Pending 61 s, then starting) opens nothing: the new pod's
  Events start their own rows (`regarding` uid), and FailedScheduling and readiness end with the
  condition.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
import threading
import time
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from eventfixtures import backend, core_v1_event, k8s_event
from incidentcore import Replica, sample
from incidentfixtures import (
    BACKOFF_PULL,
    NEW_VM,
    NOT_FOUND,
    OLD_VM,
    REFUSED,
    REGISTRY,
    TAINT_MESSAGE,
    VM_NS,
    VM_POD,
    VOLUME_MESSAGE,
    at,
    cordon_state,
    deployment,
    drain_records,
    image_change,
    node,
    pod,
    s15_vm_pod,
    ts,
)
from kubepulse.incidents.rules import event_signal
from kubepulse.service.eventstore import (
    EVENTS_INFORMER_NAME,
    EVENTS_RESOURCE,
    SIGNAL_REASONS,
    EventIngest,
    EventStore,
    observe,
    scrub_note,
)
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.settings import EventsConfig
from kubepulse.store.events import EventFilter, EventObservation, MergeStats
from kubepulse.store.repo import IncidentFilter, Store

from kubefake import FakeKubeClient

CRASH = "Back-off restarting failed container web in pod web-1_s14(uid-pod-web-1)"
LIVENESS = "Liveness probe failed: HTTP probe failed with statuscode: 500"
DIGEST = "sha256:8d4106c88ec0bd28001e34c975d65175d994072d65341f62a8ab0754b0fafe10"
FAST = RetryPolicy(attempts=1_000_000, base_seconds=0.01, max_seconds=0.02)

# Canary credentials in the places controllers quote them. None may be stored, logged or served.
CANARY_MESSAGES = {
    "key=value": ("Error: failed to start container: password=CANARY-pw-6b2e9f", "CANARY-pw-6b2e9f"),
    "compound key": ('exec "run.sh" failed: DB_PASSWORD=CANARY-dbpw-1c7d exited 1', "CANARY-dbpw-1c7d"),
    "yaml key": ("invalid config: aws_secret_access_key: CANARY-aws-5e8a", "CANARY-aws-5e8a"),
    "bearer": ("webhook call rejected: Authorization: Bearer CANARYbearer7f3a9c21", "CANARYbearer7f3a9c21"),
    "url user-info": (
        'Failed to pull image "registry.example/web:v2": https://robot:CANARY-urlpw-4d1f@registry.example/v2/',
        "CANARY-urlpw-4d1f",
    ),
    "query": (
        'Liveness probe failed: Get "http://10.244.1.5:8080/healthz?access_token=CANARYquery93ab": dial tcp',
        "CANARYquery93ab",
    ),
    "flag": ("Error: exec /bin/app --api-key CANARY-flag-0e4c --verbose: exit 2", "CANARY-flag-0e4c"),
    "jwt": (
        "Unauthorized: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJDQU5BUlkifQ.c2lnbmF0dXJlQ0FOQVJZ",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJDQU5BUlkifQ.c2lnbmF0dXJlQ0FOQVJZ",
    ),
    "email": ("approved by canary.owner@example.com", "canary.owner@example.com"),
    "aws access key": ("credentials AKIACANARY1234567890 were denied", "AKIACANARY1234567890"),
    "random string": (
        "init failed with key Kx9fQ2mZ7vB4nW8pL3tR6yH1cJ5dG0sA",
        "Kx9fQ2mZ7vB4nW8pL3tR6yH1cJ5dG0sA",
    ),
    "pem": (
        "bad cert -----BEGIN PRIVATE KEY-----\nMIIEvQCANARYpemBODY\n-----END PRIVATE KEY----- in volume",
        "CANARYpemBODY",
    ),
}

# Typical kubelet, scheduler and controller messages: storing them changes nothing, and the incident
# rules read the same signal from the stored text.
ORDINARY_MESSAGES = [
    ("Failed", f'Failed to pull image "kind-registry:5000/s14-web:v2": {NOT_FOUND}'),
    ("Failed", "Error: ErrImagePull"),
    ("BackOff", BACKOFF_PULL),
    ("Failed", "Error: ImagePullBackOff"),
    ("Failed", "Error: InvalidImageName"),
    (
        "InspectFailed",
        'Failed to apply default image tag "Kind-Registry/web:v2": couldn\'t parse image reference '
        '"Kind-Registry/web:v2": invalid reference format: repository name must be lowercase',
    ),
    ("BackOff", CRASH),
    ("Failed", 'Error: secret "db-password" not found'),
    ("Failed", "Error: couldn't find key password in ConfigMap s14/app-config"),
    ("Failed", 'Error: configmap "app-config" not found'),
    (
        "Unhealthy",
        'Readiness probe failed: Get "http://10.244.1.5:8080/healthz": dial tcp 10.244.1.5:8080: '
        "connect: connection refused",
    ),
    ("Unhealthy", LIVENESS),
    ("FailedScheduling", TAINT_MESSAGE),
    (
        "Failed",
        'Failed to pull image "registry.example/web:v2": rpc error: code = Unknown desc = failed to pull and '
        'unpack image "registry.example/web:v2": pull access denied, repository does not exist or may '
        "require authorization: server message: insufficient_scope: authorization failed",
    ),
    ("Failed", 'Failed to pull image "registry.example/web:v2": unauthorized: authentication required'),
    ("Pulled", f'Container image "registry.k8s.io/pause@{DIGEST}" already present on machine'),
]


def ev(uid: str = "u1", *, count: int = 1, last: float = 0, note: str = CRASH, **kw: Any) -> dict[str, Any]:
    return k8s_event("BackOff", note, name="web-1", first=ts(0), last=ts(last), count=count, uid=uid, **kw)


def api_event(raw: dict[str, Any]) -> dict[str, Any]:
    """The object as stored in the fake API server (list responses drop kind and apiVersion)."""
    return {"apiVersion": "events.k8s.io/v1", "kind": "Event", **raw}


async def until(predicate: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


def stored(repo: Store, **kw: Any) -> list[dict[str, Any]]:
    return repo.list_events(EventFilter(**kw), limit=500).items


def count_of(repo: Store, key: str) -> int:
    return sum(r["count"] for r in stored(repo, object_key=key))


def make(tmp_path: Path, fake: FakeKubeClient, **kw: Any) -> tuple[EventStore, Store]:
    repo = backend(tmp_path)
    events = EventStore(
        EventsConfig(),
        kube=fake,
        store=kw.pop("store", repo),
        informer_kwargs={"retry_failed_seconds": 0.05, "backoff": FAST},
        linger=0.01,
        retry=FAST,
        **kw,
    )
    return events, repo


async def running(events: EventStore, body: Callable[[], Any]) -> None:
    """Run the leader task around `body` (a coroutine function), then cancel it as a lost Lease would."""
    task = asyncio.create_task(events.run(), name="events-store")
    try:
        await body()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


# ---------------------------------------------------------------- parsing


def test_observe_reads_the_kubelet_form() -> None:
    raw = ev("ev-1", count=7, last=90, controller=None)  # no reportingController: deprecatedSource
    assert observe(raw) == EventObservation(
        uid="ev-1",
        regarding="/Pod/s14/web-1",
        reason="BackOff",
        type="Warning",
        reporting_controller="kubelet",
        note=CRASH,
        count=7,
        first_seen=ts(0),
        last_seen=ts(90),
    )


def test_observe_reads_the_series_form_at_whole_seconds() -> None:
    raw = k8s_event(
        "FailedScheduling", TAINT_MESSAGE, name="web-2", first=ts(0), last=ts(75), count=4, series=True
    )
    raw["reportingController"] = "default-scheduler"
    parsed = observe(raw)
    assert parsed is not None
    assert (parsed.first_seen, parsed.last_seen, parsed.count) == (ts(0), ts(75), 4)
    assert parsed.reporting_controller == "default-scheduler"
    single = observe(
        k8s_event(
            "Scheduled", "Successfully assigned s14/web-2 to worker-1", name="web-2", first=ts(5), series=True
        )
    )
    assert single is not None
    assert (single.first_seen, single.last_seen, single.count) == (ts(5), ts(5), 1)


def test_observe_reads_a_core_v1_event() -> None:
    parsed = observe(core_v1_event("Unhealthy", LIVENESS, name="web-1", first=ts(0), last=ts(40), count=5))
    assert parsed is not None
    assert (parsed.regarding, parsed.reporting_controller, parsed.count, parsed.note) == (
        "/Pod/s14/web-1",
        "kubelet",
        5,
        LIVENESS,
    )


def test_observe_refuses_events_without_a_reason_an_object_a_time_or_an_identity() -> None:
    no_reason = ev()
    no_reason.pop("reason")
    no_object = ev()
    no_object.pop("regarding")
    no_time = ev()
    for field in ("deprecatedFirstTimestamp", "deprecatedLastTimestamp"):
        no_time.pop(field)
    no_time["metadata"].pop("creationTimestamp")
    no_identity = ev()
    no_identity["metadata"] = {}
    for raw in (no_reason, no_object, no_time, no_identity):
        assert observe(raw) is None
    unnamed = ev()
    unnamed["metadata"].pop("uid")
    parsed = observe(unnamed)
    assert parsed is not None
    assert parsed.uid == "s14/web-1.backoff"


def test_observe_keeps_the_last_occurrence_at_or_after_the_first_and_cuts_long_fields() -> None:
    raw = ev(count=2, last=-30)  # a skewed clock: the last before the first
    raw["reason"] = "R" * 300
    raw["note"] = "x" * 3000
    parsed = observe(raw)
    assert parsed is not None
    assert parsed.last_seen == parsed.first_seen == ts(0)
    assert len(parsed.reason) == 128
    assert len(parsed.note) == 1024
    assert parsed.note.endswith("…")


# ---------------------------------------------------------------- scrubbing


@pytest.mark.parametrize("name", sorted(CANARY_MESSAGES))
def test_credentials_in_a_message_are_scrubbed_before_storing(name: str) -> None:
    message, canary = CANARY_MESSAGES[name]
    scrubbed = scrub_note(message)
    assert canary not in scrubbed
    assert "<redacted>" in scrubbed


@pytest.mark.parametrize(("reason", "message"), ORDINARY_MESSAGES)
def test_ordinary_messages_are_stored_as_they_are_and_keep_their_signal(reason: str, message: str) -> None:
    scrubbed = scrub_note(message)
    assert scrubbed == message
    assert event_signal(reason, scrubbed) == event_signal(reason, message)


def test_image_digests_survive_and_credentials_next_to_them_do_not() -> None:
    message = f'Pulling image "registry.example/web@{DIGEST}" with token=CANARY-tok-77aa'
    scrubbed = scrub_note(message)
    assert DIGEST in scrubbed
    assert "CANARY-tok-77aa" not in scrubbed


# ---------------------------------------------------------------- the buffer


def test_versions_of_one_object_are_deduplicated_and_coalesced() -> None:
    ingest = EventIngest()
    ingest.open()
    deduped = sample("kubepulse_core_events_deduped_total", stage="buffer")
    assert ingest.offer(ev(count=1), via="list")
    assert ingest.offer(ev(count=1), via="watch")  # the same version: nothing new
    assert ingest.offer(ev(count=3, last=60, note="newer"), via="watch")  # replaces it in place
    assert ingest.pending() == 1
    assert sample("kubepulse_core_events_deduped_total", stage="buffer") == deduped + 1
    (only,) = ingest.take(10)
    assert (only.count, only.last_seen, only.note) == (3, ts(60), "newer")
    ingest.written([only])
    assert not ingest.offer(ev(count=3, last=60, note="newer"), via="list")  # a relist of a written version
    assert ingest.pending() == 0
    assert ingest.offer(ev(count=4, last=90), via="watch")
    ingest.close()


def test_a_full_buffer_waits_then_drops_and_counts() -> None:
    ingest = EventIngest(max_buffer=2, wait_seconds=0.05)
    ingest.open()
    dropped = sample("kubepulse_core_events_dropped_total", reason="overflow")
    assert ingest.offer(ev("a"), via="list")
    assert ingest.offer(ev("b"), via="list")
    started = time.monotonic()
    assert not ingest.offer(ev("c"), via="list")
    assert time.monotonic() - started >= 0.05
    assert sample("kubepulse_core_events_dropped_total", reason="overflow") == dropped + 1
    assert ingest.offer(ev("a", count=2, last=30), via="watch")  # a buffered object needs no new slot
    assert ingest.pending() == 2
    ingest.close()


def test_back_pressure_holds_the_informer_thread_until_the_writer_takes() -> None:
    ingest = EventIngest(max_buffer=1, wait_seconds=5.0)
    ingest.open()
    assert ingest.offer(ev("a"), via="list")
    result: dict[str, bool] = {}
    thread = threading.Thread(target=lambda: result.setdefault("ok", ingest.offer(ev("b"), via="watch")))
    thread.start()
    time.sleep(0.1)
    assert thread.is_alive()  # waiting for room
    assert [o.uid for o in ingest.take(1)] == ["a"]
    thread.join(2.0)
    assert result == {"ok": True}
    assert [o.uid for o in ingest.take(1)] == ["b"]
    ingest.close()


def test_closing_a_term_wakes_a_waiting_informer_thread_and_empties_the_buffer() -> None:
    ingest = EventIngest(max_buffer=1, wait_seconds=30.0)
    ingest.open()
    assert ingest.offer(ev("a"), via="list")
    result: dict[str, bool] = {}
    thread = threading.Thread(target=lambda: result.setdefault("ok", ingest.offer(ev("b"), via="watch")))
    thread.start()
    time.sleep(0.05)
    ingest.close()
    thread.join(2.0)
    assert result == {"ok": False}
    assert ingest.pending() == 0
    assert not ingest.offer(ev("c"), via="watch")  # outside a term


def test_a_failed_batch_goes_back_to_the_front_merged_with_newer_versions() -> None:
    ingest = EventIngest()
    ingest.open()
    for uid in ("a", "b", "c"):
        ingest.offer(ev(uid), via="list")
    batch = ingest.take(2)
    assert ingest.offer(ev("a", count=5, last=50), via="watch")
    ingest.put_back(batch)
    order = ingest.take(10)
    assert [o.uid for o in order] == ["b", "c", "a"]
    assert order[2].count == 5
    ingest.close()


def test_unreadable_and_deleted_events_are_not_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    ingest = EventIngest()
    ingest.open()
    unparsable = sample("kubepulse_core_events_dropped_total", reason="unparsable")
    assert not ingest.offer({"metadata": {"uid": "x"}}, via="watch")
    ingest.apply(EVENTS_INFORMER_NAME, "DELETED", ev())
    assert ingest.pending() == 0

    def broken(raw: Any) -> None:
        raise ValueError("CANARY-parse-error-31f0")

    monkeypatch.setattr("kubepulse.service.eventstore.observe", broken)
    assert not ingest.offer(ev(), via="watch")  # counted; the informer keeps going
    assert sample("kubepulse_core_events_dropped_total", reason="unparsable") == unparsable + 2
    ingest.close()


# ---------------------------------------------------------------- the leader task


def test_the_leader_lists_watches_and_relists_without_counting_twice(tmp_path: Path) -> None:
    fake = FakeKubeClient()
    first = fake.add(api_event(ev("a", count=2, last=30)))
    fake.add(api_event(k8s_event("Unhealthy", LIVENESS, name="web-2", first=ts(0), last=ts(10), uid="b")))
    events, repo = make(tmp_path, fake)
    listed = sample("kubepulse_core_events_ingested_total", via="list")
    inserts = sample("kubepulse_core_events_rows_written_total", op="insert")

    async def body() -> None:
        await until(lambda: repo.count_events() == 2)
        await until(lambda: events.report()["rows"] == 2)
        report = events.report()
        assert report["running"] is True
        assert report["synced"] is True
        assert report["last_write_at"] is not None
        assert sample("kubepulse_core_events_rows_written_total", op="insert") == inserts + 2

        # The kubelet folds two more occurrences into object a.
        updated = copy.deepcopy(first)
        updated["deprecatedCount"] = 4
        updated["deprecatedLastTimestamp"] = ts(90)
        fake.update(updated)
        await until(lambda: count_of(repo, "/Pod/s14/web-1") == 4)

        # 410 Gone: the informer relists; both objects come again and add nothing.
        relists = sample(
            "kubepulse_core_informer_relists_total", resource=EVENTS_INFORMER_NAME, reason="gone"
        )

        def deduped() -> float:  # in the buffer when this term wrote the version, else in the store
            return sample("kubepulse_core_events_deduped_total", stage="buffer") + sample(
                "kubepulse_core_events_deduped_total", stage="store"
            )

        before = deduped()
        fake.emit(
            EVENTS_RESOURCE, {"type": "ERROR", "object": {"kind": "Status", "code": 410, "reason": "Expired"}}
        )
        await until(
            lambda: (
                sample("kubepulse_core_informer_relists_total", resource=EVENTS_INFORMER_NAME, reason="gone")
                == relists + 1
            )
        )
        await until(lambda: deduped() == before + 2)
        await asyncio.sleep(0.1)
        assert count_of(repo, "/Pod/s14/web-1") == 4
        assert count_of(repo, "/Pod/s14/web-2") == 1

        # The Event expires in the API server: its row stays.
        fake.update(updated, event_type="DELETED")
        await asyncio.sleep(0.1)
        assert repo.count_events() == 2

    asyncio.run(running(events, body))
    assert sample("kubepulse_core_events_ingested_total", via="list") >= listed + 4  # two lists of two
    assert events.running is False
    assert events.informer is not None
    assert events.informer.stopped
    assert events.ingest.pending() == 0
    assert events.report()["synced"] is False
    # Only the Events collection was requested, cluster-wide; never Secrets or core/v1 Events.
    assert {path for _, path, _ in fake.requests} == {"/apis/events.k8s.io/v1/events"}
    repo.close()


def test_a_forbidden_list_is_reported_and_retried(tmp_path: Path) -> None:
    fake = FakeKubeClient(forbidden={EVENTS_INFORMER_NAME})
    events, repo = make(tmp_path, fake)

    async def body() -> None:
        await until(lambda: events.report()["failure"] == "forbidden")
        lists = len(fake.requests)
        await until(lambda: len(fake.requests) > lists)  # retried after retry_failed_seconds
        assert events.report()["synced"] is True  # counted as done: never holds anything back

    asyncio.run(running(events, body))
    repo.close()


class FlakyBackend:
    """A store backend whose first `failures` merges fail (a locked or unreachable store)."""

    def __init__(self, repo: Store, failures: int) -> None:
        self.repo = repo
        self.failures = failures

    def merge_events(self, observations: Sequence[EventObservation]) -> MergeStats:
        if self.failures:
            self.failures -= 1
            raise OSError("CANARY-store-error-9d2c")
        return self.repo.merge_events(observations)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.repo, name)


def test_a_failed_write_keeps_its_batch_and_retries(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeKubeClient()
    fake.add(api_event(ev("a", count=3, last=30)))
    repo = backend(tmp_path / "flaky")
    flaky = FlakyBackend(repo, failures=2)
    events, _ = make(tmp_path, fake, store=flaky)
    errors = sample("kubepulse_core_events_errors_total", stage="store")
    caplog.set_level(logging.DEBUG, logger="kubepulse")

    async def body() -> None:
        await until(lambda: events.last_write_at is not None)  # the writer resumed after the commit

    asyncio.run(running(events, body))
    assert count_of(repo, "/Pod/s14/web-1") == 3
    assert sample("kubepulse_core_events_errors_total", stage="store") == errors + 2
    assert events.consecutive_failures == 0
    assert events.report()["errors"] == {}
    assert "OSError" in caplog.text
    assert "CANARY-store-error-9d2c" not in caplog.text  # exception classes only
    repo.close()


def test_persistent_write_failures_are_reported_as_a_failing_loop(tmp_path: Path) -> None:
    events, repo = make(tmp_path, FakeKubeClient())
    assert events.loop_problems() == ([], [])
    events.consecutive_failures = 5
    assert events.failing
    assert events.loop_problems() == ([], ["events"])
    repo.close()


def test_canary_secrets_never_reach_the_store_files_or_the_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="kubepulse")
    fake = FakeKubeClient()
    for i, (message, _) in enumerate(CANARY_MESSAGES.values()):
        fake.add(api_event(k8s_event("Failed", message, name=f"web-{i}", first=ts(0), uid=f"c{i}")))
    events, repo = make(tmp_path, fake)

    async def body() -> None:
        await until(lambda: repo.count_events() == len(CANARY_MESSAGES))

    asyncio.run(running(events, body))
    notes = [r["note"] for r in stored(repo)]
    assert all("<redacted>" in n for n in notes)
    repo.close()
    files = b"".join(p.read_bytes() for p in tmp_path.glob("events.db*"))
    for _, canary in CANARY_MESSAGES.values():
        assert canary.encode() not in files
        assert canary not in caplog.text
        assert all(canary not in n for n in notes)


# ---------------------------------------------------------------- readers


def seed(repo: Store) -> None:
    rows = [
        k8s_event("Unhealthy", LIVENESS, name="web-1", first=ts(0), last=ts(100), count=9, uid="a"),
        k8s_event("FailedScheduling", TAINT_MESSAGE, name="web-2", first=ts(10), last=ts(90), uid="b"),
        k8s_event(
            "Pulled", "Container image already present", name="web-1", first=ts(20), type_="Normal", uid="c"
        ),
        k8s_event(
            "NodeNotReady",
            "Node worker-2 status is now: NodeNotReady",
            kind="Node",
            name="worker-2",
            first=ts(30),
            type_="Normal",
            uid="d",
        ),
        k8s_event(
            "ScalingReplicaSet",
            "Scaled up",
            kind="Deployment",
            api_version="apps/v1",
            name="web",
            first=ts(40),
            type_="Normal",
            uid="e",
        ),
    ]
    parsed = [observe(r) for r in rows]
    repo.merge_events([p for p in parsed if p is not None])


def test_the_incident_controller_reads_only_signal_reasons_about_pods_and_nodes(tmp_path: Path) -> None:
    events, repo = make(tmp_path, FakeKubeClient())
    seed(repo)
    assert set(SIGNAL_REASONS) == {"BackOff", "Failed", "FailedScheduling", "InspectFailed", "Unhealthy"}
    found = events.signal_rows(ts(0))
    assert [(r["regarding"], r["reason"]) for r in found] == [
        ("/Pod/s14/web-1", "Unhealthy"),
        ("/Pod/s14/web-2", "FailedScheduling"),
    ]
    assert [r["reason"] for r in events.signal_rows(ts(95))] == ["Unhealthy"]
    about = events.rows_about(["/Pod/s14/web-1", "/Node//worker-2", ""], ts(0))
    assert [r["reason"] for r in about] == ["Unhealthy", "NodeNotReady", "Pulled"]
    assert events.rows_about([], ts(0)) == []
    repo.close()


def test_retention_prunes_and_recounts(tmp_path: Path) -> None:
    events, repo = make(tmp_path, FakeKubeClient())
    seed(repo)
    pruned = sample("kubepulse_core_events_pruned_total")

    assert events.prune(now=at(101) + timedelta(days=30)) == 5
    assert sample("kubepulse_core_events_pruned_total") == pruned + 5
    assert events.rows == 0
    assert sample("kubepulse_core_events_stored_rows") == 0
    repo.close()


# ---------------------------------------------------------------- the incident controller


DEPLOY = "apps/Deployment/s14/s14-web"
POD_NAME = "s14-web-6c8d9f7b5-aaaaa"


@pytest.mark.parametrize("with_events", [True, False])
def test_an_unhealthy_event_alone_opens_a_probe_failure_incident(tmp_path: Path, with_events: bool) -> None:
    replica = Replica(tmp_path / "core")
    events = replica.core.events_store  # core wires its readers into the controller and the packs
    assert replica.controller.events == events.signal_rows
    if not with_events:
        replica.controller.events = None  # the controller as it was before the Events store
    ingest = events.ingest
    ingest.open()
    try:
        # Every container stays ready: pod status gives no signal at all. A liveness probe fails
        # intermittently and the kubelet folds each failure into one Event object.
        pods = [pod(f"s14-web-6c8d9f7b5-{s}") for s in ("aaaaa", "bbbbb", "ccccc")]
        for t in range(0, 301, 15):
            replica.objects(deployment(), node("worker-1"), *pods)
            if t >= 15:
                raw = k8s_event(
                    "Unhealthy",
                    LIVENESS,
                    name=POD_NAME,
                    first=ts(15),
                    last=ts(t),
                    count=1 + (t - 15) // 10,
                    uid="ev-liveness",
                )
                assert ingest.offer(raw, via="watch")
                replica.store.merge_events(ingest.take(100))  # the leader's writer, synchronously
            assert replica.round(t) == "ok"
        items = replica.store.list_incidents(IncidentFilter(), limit=10).items
        if not with_events:
            assert items == []  # what api.md said was missed before the Events store
            return
        (item,) = items
        assert item["entity"] == {"kind": "workload", "key": DEPLOY}
        assert item["type"] == "probe_failure"
        assert item["cause"]["rule"] == "probe_failure"
        assert item["opened_at"] == ts(135)  # first occurrence at 15, held for openAfterSeconds
        assert item["severity"] == "low"  # every replica available
        assert LIVENESS in item["likely_cause"]
        (row,) = stored(replica.store, object_key=f"/Pod/s14/{POD_NAME}")
        assert row["count"] == 29
        doc = replica.store.get_incident(item["id"])
        assert doc is not None
        event_triggers = [t for t in doc["triggers"] if t["kind"] == "event"]
        assert [t["ref"] for t in event_triggers] == [row["id"]]
        assert event_triggers[0]["ts"] == ts(15)

        # An analysis pack's inputs carry the Event (E items), read through the Events store.
        inputs = replica.core._analysis_inputs(item["id"])
        assert inputs is not None
        assert [(e.reason, e.regarding, e.count, e.ref) for e in inputs.events] == [
            ("Unhealthy", f"/Pod/s14/{POD_NAME}", 29, row["id"])
        ]
    finally:
        ingest.close()
        replica.close()


def test_s15_control_through_the_events_store_opens_nothing(tmp_path: Path) -> None:
    """S15 control on kind, finding b, end to end: the drain re-creates `kubepulse-vm-0` (its volume is
    pinned to the cordoned worker-2), Pending for 61 s, then 59 s starting. The kubelet's Events go
    through `observe` and the store into the incident controller. The new pod's readiness failures
    start their own row (another `regarding` uid) instead of extending the old pod's, so the old pod's
    failures are no signal, FailedScheduling ends at scheduling and readiness at Ready: no incident."""
    replica = Replica(tmp_path / "core")
    replica.changes(list(drain_records(cordon_s=0, uncordon_s=96)))
    ingest = replica.core.events_store.ingest
    ingest.open()
    try:
        for t in range(0, 601, 15):
            worker2 = cordon_state("worker-2", rv="65", unschedulable=t < 96, taint=1 <= t < 97, managed=[])
            vm = s15_vm_pod(t, scheduled_at=96, ready_at=155)
            replica.objects(node("cp-1", control_plane=True), node("worker-1"), worker2, vm)
            offers = []
            if t >= 15:  # the old pod's row has grown for days; it takes its shutdown failures
                last = min(t, 36)
                offers.append(
                    k8s_event(
                        "Unhealthy",
                        REFUSED,
                        name=VM_POD,
                        namespace=VM_NS,
                        first=ts(-2 * 86400),
                        last=ts(last),
                        count=4800 + last // 2,
                        uid="ev-vm-old",
                        object_uid=OLD_VM,
                    )
                )
            if t >= 35:
                offers.append(
                    k8s_event(
                        "FailedScheduling",
                        VOLUME_MESSAGE,
                        name=VM_POD,
                        namespace=VM_NS,
                        first=ts(35),
                        controller="default-scheduler",
                        uid="ev-vm-fs",
                        object_uid=NEW_VM,
                    )
                )
            if t >= 106:
                last = min(t, 150)
                offers.append(
                    k8s_event(
                        "Unhealthy",
                        REFUSED,
                        name=VM_POD,
                        namespace=VM_NS,
                        first=ts(106),
                        last=ts(last),
                        count=1 + (last - 106) // 10,
                        uid="ev-vm-new",
                        object_uid=NEW_VM,
                    )
                )
            for raw in offers:
                ingest.offer(raw, via="watch")
            if offers:
                replica.store.merge_events(ingest.take(100))
            assert replica.round(t) == "ok"
        assert replica.store.list_incidents(IncidentFilter(), limit=10).items == []
        rows = stored(replica.store, object_key=f"/Pod/{VM_NS}/{VM_POD}")
        assert sorted((r["reason"], r["regarding_uid"], r["first_seen"]) for r in rows) == [
            ("FailedScheduling", NEW_VM, ts(35)),
            ("Unhealthy", NEW_VM, ts(106)),
            ("Unhealthy", OLD_VM, ts(-2 * 86400)),
        ]
    finally:
        ingest.close()
        replica.close()


def test_observe_keeps_the_regarding_uid() -> None:
    parsed = observe(k8s_event("Unhealthy", LIVENESS, name="web-1", first=ts(0), object_uid="uid-pod-web-1"))
    assert parsed is not None
    assert parsed.regarding_uid == "uid-pod-web-1"
    unnamed = observe(k8s_event("Unhealthy", LIVENESS, name="web-1", first=ts(0)))
    assert unnamed is not None
    assert unnamed.regarding_uid == ""


def test_s14_with_events_links_the_image_change_and_records_event_triggers(tmp_path: Path) -> None:
    """S14 (`kubectl set image` to a tag that does not exist) with the kubelet's Events in the store:
    the same one `image_pull` incident as from pod status alone, now with `event` triggers too."""
    replica = Replica(tmp_path / "core")
    change, new_deployment = image_change("v2", at_s=0)
    replica.changes([change])
    buffer = replica.core.events_store.ingest
    buffer.open()
    bad = "s14-web-7f4b8c9d6-xxxxx"
    try:
        for t in range(0, 301, 15):
            waiting = (
                ("ErrImagePull", NOT_FOUND) if (t // 15) % 2 == 0 else ("ImagePullBackOff", BACKOFF_PULL)
            )
            failing = pod(
                bad,
                template_hash="7f4b8c9d6",
                image=f"{REGISTRY}/s14-web:v2",
                phase="Pending",
                ready=False,
                waiting=waiting,
            )
            old = [pod(f"s14-web-6c8d9f7b5-{s}") for s in ("aaaaa", "bbbbb", "ccccc")]
            replica.objects(new_deployment, node("worker-1"), *old, *([failing] if t >= 15 else []))
            if t >= 15:
                pulls = 1 + (t - 15) // 30
                buffer.offer(
                    k8s_event(
                        "Failed",
                        f'Failed to pull image "{REGISTRY}/s14-web:v2": {NOT_FOUND}',
                        name=bad,
                        first=ts(15),
                        last=ts(t),
                        count=pulls,
                        uid="ev-failed",
                    ),
                    via="watch",
                )
                buffer.offer(
                    k8s_event(
                        "BackOff",
                        BACKOFF_PULL,
                        name=bad,
                        first=ts(30),
                        last=ts(max(30, t)),
                        count=pulls,
                        uid="ev-backoff",
                    ),
                    via="watch",
                )
                replica.store.merge_events(buffer.take(100))
            assert replica.round(t) == "ok"
        (item,) = replica.store.list_incidents(IncidentFilter(), limit=10).items
        assert item["type"] == "image_pull"
        assert item["cause"] == {"rule": "image_pull.not_found", "change_id": change.id, "confidence": 0.9}
        assert item["linked_changes"][0] == change.id
        doc = replica.store.get_incident(item["id"])
        assert doc is not None
        stored_ids = {r["id"] for r in stored(replica.store, object_key=f"/Pod/s14/{bad}")}
        assert {t["kind"] for t in doc["triggers"]} == {"reason", "event"}
        assert {t["ref"] for t in doc["triggers"] if t["kind"] == "event"} == stored_ids
        assert len(stored_ids) == 2
    finally:
        buffer.close()
        replica.close()

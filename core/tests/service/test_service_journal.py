"""The change journal's recorder against the fake API server (informers -> cache -> records -> store).

- the first list of every resource is the baseline: nothing is recorded at start-up;
- only the leader writes; a follower keeps a short window and writes it when it becomes leader,
  without duplicating what the old leader stored;
- a 500-object burst (a Helm upgrade) loses nothing, also when a store write fails once;
- `change.recorded` goes out for user and unknown records, never for controller records;
- Secrets are never requested, so never recorded.
"""

from __future__ import annotations

import asyncio
import copy
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from kubepulse.service.cache import CacheEvent
from kubepulse.service.journal import ChangeRecorder
from kubepulse.service.settings import ChangesConfig
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import ChangeFilter, Store

from changefixtures import T0, T1, configmap, deployment, mf, node, reduced
from kubefake import FakeKubeClient, Running

Events = list[tuple[str, dict[str, Any]]]


def make_store(tmp_path: Path, name: str = "kubepulse.db") -> Store:
    engine = sqlite_engine(tmp_path / name)
    upgrade(engine)
    return Store(engine)


def recorder(store: Store, events: Events, **kwargs: Any) -> ChangeRecorder:
    return ChangeRecorder(
        store=store,
        publish=lambda t, d: events.append((t, dict(d))),
        config=ChangesConfig(),
        linger=0.01,
        **kwargs,
    )


async def until(predicate: Callable[[], bool], timeout: float = 20.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached in time")


def stored(store: Store, **flt: Any) -> list[dict[str, Any]]:
    return store.list_changes(ChangeFilter(**flt), limit=500).items


def secret() -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "db", "namespace": "shop"},
        "data": {"password": "c2VjcmV0"},
    }


def cluster() -> list[dict[str, Any]]:
    return [deployment(), configmap("app-settings", {"mode": "fast"}), node(), secret()]


def edited(fake: FakeKubeClient, group: str, plural: str, name: str, namespace: str = "") -> dict[str, Any]:
    obj = fake.get_object(group, plural, name, namespace)
    assert obj is not None
    return copy.deepcopy(obj)


async def run_until_cancelled(rec: ChangeRecorder) -> asyncio.Task[None]:
    task = asyncio.create_task(rec.run())
    await until(lambda: rec.leading)
    return task


async def stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def test_baseline_watch_changes_and_sse(tmp_path: Path) -> None:
    fake = FakeKubeClient(cluster())
    running = Running(fake)
    store = make_store(tmp_path)
    events: Events = []
    rec = recorder(store, events)
    running.cache.add_listener(rec.on_cache_event)  # before the first list, as CoreService does

    async def scenario() -> None:
        assert rec.pending() == 0  # the initial lists are the baseline
        task = await run_until_cancelled(rec)
        try:
            dep = edited(fake, "apps", "deployments", "web", "shop")
            dep["spec"]["template"]["spec"]["containers"][0]["image"] = "registry.example/web:v2"
            dep["metadata"]["generation"] = 42
            dep["metadata"]["managedFields"] = [
                mf("kubectl-client-side-apply", T1),
                mf("kube-controller-manager", T0),
            ]
            fake.update(dep)
            scaled = copy.deepcopy(dep)
            scaled["spec"]["replicas"] = 5
            scaled["metadata"]["generation"] = 43
            scaled["metadata"]["managedFields"] = [
                mf("kubectl-client-side-apply", T1),
                mf("kube-controller-manager", "2026-12-13T10:50:00Z"),
            ]
            fake.update(scaled)
            status_only = copy.deepcopy(scaled)
            status_only["status"] = {"replicas": 5, "readyReplicas": 2}
            fake.update(status_only)
            fake.update(edited(fake, "", "configmaps", "app-settings", "shop"), event_type="DELETED")
            await until(lambda: len(stored(store)) == 3)
            await asyncio.sleep(0.2)  # the status-only update must not add a fourth record
        finally:
            await stop(task)

        by_op = {(c["op"], c["actor"]): c for c in stored(store)}
        assert set(by_op) == {("update", "user"), ("update", "controller"), ("delete", "unknown")}
        assert by_op[("update", "user")]["summary"] == [
            "image web: registry.example/web:v1 → registry.example/web:v2"
        ]
        assert by_op[("update", "controller")]["summary"] == ["replicas 3 → 5"]
        assert by_op[("delete", "unknown")]["object"] == "/ConfigMap/shop/app-settings"
        announced = [d for t, d in events if t == "change.recorded"]
        assert {d["id"] for d in announced} == {
            by_op[("update", "user")]["id"],
            by_op[("delete", "unknown")]["id"],
        }
        for data in announced:
            assert set(data) == {"id", "ts", "object", "op", "actor", "manager", "category"}
        assert not [c for c in stored(store, actors=()) if "Secret" in c["object"]]

    with running:
        asyncio.run(scenario())
    assert not [p for p in fake.paths() if "/secrets" in p]


def test_only_the_leader_writes_and_a_new_leader_fills_the_gap(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    leader_events: Events = []
    follower_events: Events = []
    leader = recorder(store, leader_events)
    follower = recorder(store, follower_events)
    fake = FakeKubeClient(cluster())
    running = Running(fake)
    running.cache.add_listener(leader.on_cache_event)
    running.cache.add_listener(follower.on_cache_event)

    def label(value: str, rv_time: str) -> None:
        n = edited(fake, "", "nodes", "worker-1")
        n["metadata"]["labels"]["pool"] = value
        n["metadata"]["managedFields"] = [
            mf("kubelet", T0, api_version="v1"),
            mf("kubectl-label", rv_time, api_version="v1"),
        ]
        fake.update(n)

    async def scenario() -> None:
        task = await run_until_cancelled(leader)
        label("a", "2026-12-13T11:00:00Z")
        await until(lambda: len(stored(store)) == 1)
        assert follower.pending() == 1  # built, kept for a hand-over, not written
        await stop(task)  # the leader loses the Lease
        label("b", "2026-12-13T11:01:00Z")  # nobody leads: only buffers see it
        await asyncio.sleep(0.2)
        assert len(stored(store)) == 1
        task = await run_until_cancelled(follower)  # the follower takes over
        try:
            await until(lambda: len(stored(store)) == 2)
            await asyncio.sleep(0.2)
        finally:
            await stop(task)
        assert len(stored(store)) == 2  # the first record was not stored twice
        assert [d["id"] for t, d in follower_events if t == "change.recorded"] == [stored(store)[0]["id"]]
        assert len([t for t, _ in leader_events if t == "change.recorded"]) == 1

    with running:
        asyncio.run(scenario())


def test_follower_window_is_bounded(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    now = [1000.0]
    rec = recorder(store, [], follower_window=120.0, monotonic=lambda: now[0])
    (o, od), (n, nd) = (
        reduced(deployment()),
        reduced(deployment(image="registry.example/web:v2", generation=42, rv="1001")),
    )
    event = CacheEvent("MODIFIED", "deployments.apps", "k", n, o, digests=nd, old_digests=od)
    rec.on_cache_event(event)
    now[0] += 60
    rec.on_cache_event(event)
    assert rec.pending() == 2
    now[0] += 61  # the first record is now 121 s old: past a follower's window
    rec.on_cache_event(event)
    assert rec.pending() == 2


class SlowStore:
    """Blocks inside the write until released: leadership is lost while the thread is writing."""

    def __init__(self, store: Store, fail: bool = False) -> None:
        self.store = store
        self.fail = fail
        self.entered = threading.Event()
        self.release = threading.Event()

    def add_changes(self, records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        self.entered.set()
        self.release.wait(10)
        if self.fail:
            raise OSError("disk I/O error")
        return self.store.add_changes(records)


@pytest.mark.parametrize("fail", [False, True])
def test_losing_leadership_mid_write_announces_or_keeps_the_batch(tmp_path: Path, fail: bool) -> None:
    store = make_store(tmp_path)
    slow = SlowStore(store, fail=fail)
    target: Any = slow
    events: Events = []
    rec = ChangeRecorder(
        store=target,
        publish=lambda t, d: events.append((t, dict(d))),
        config=ChangesConfig(),
        linger=0.01,
    )
    applied = [mf("kubectl-client-side-apply", T1), mf("kube-controller-manager", T0)]
    new = deployment(image="registry.example/web:v2", generation=42, rv="1001", managed=applied)
    (o, od), (n, nd) = reduced(deployment()), reduced(new)
    rec.on_cache_event(CacheEvent("MODIFIED", "deployments.apps", "k", n, o, digests=nd, old_digests=od))

    async def scenario() -> None:
        task = await run_until_cancelled(rec)
        await asyncio.to_thread(slow.entered.wait, 10)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()  # waits for the thread instead of abandoning its result
        slow.release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()

    asyncio.run(scenario())
    if fail:
        assert stored(store) == []
        assert rec.pending() == 1  # kept for the next term
        assert events == []
    else:
        assert len(stored(store)) == 1
        assert rec.pending() == 0
        assert [d["id"] for t, d in events if t == "change.recorded"] == [stored(store)[0]["id"]]


class FlakyStore:
    """Fails the first write, then delegates: a batch must be retried, not lost."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.failures = 1
        self.calls = 0

    def add_changes(self, records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        self.calls += 1
        if self.failures:
            self.failures -= 1
            raise OSError("disk I/O error")
        return self.store.add_changes(records)

    def prune_changes(self, retention_days: int) -> int:
        return self.store.prune_changes(retention_days)


@pytest.mark.parametrize("flaky", [False, True])
def test_a_500_object_burst_loses_nothing(tmp_path: Path, flaky: bool) -> None:
    count = 500
    maps = [configmap(f"cfg-{i:03d}", {"v": "1"}, namespace="burst") for i in range(count)]
    fake = FakeKubeClient(maps)
    running = Running(fake)
    store = make_store(tmp_path)
    target: Any = FlakyStore(store) if flaky else store
    events: Events = []
    rec = ChangeRecorder(
        store=target,
        publish=lambda t, d: events.append((t, dict(d))),
        config=ChangesConfig(),
        linger=0.01,
        batch_size=128,
        retry=None,
    )
    rec.retry = type(rec.retry)(attempts=10, base_seconds=0.01, max_seconds=0.05)
    running.cache.add_listener(rec.on_cache_event)

    async def scenario() -> None:
        task = await run_until_cancelled(rec)
        try:
            for i in range(count):  # a Helm upgrade touching every object within a second
                cm = edited(fake, "", "configmaps", f"cfg-{i:03d}", "burst")
                cm["data"] = {"v": "2"}
                cm["metadata"]["managedFields"] = [mf("helm", T1, api_version="v1")]
                fake.update(cm)
            await until(lambda: len(stored(store)) == count, timeout=60)
            await asyncio.sleep(0.2)
        finally:
            await stop(task)

    with running:
        asyncio.run(scenario())
    items = stored(store)
    assert len(items) == count
    assert len({c["id"] for c in items}) == count
    assert {c["object"] for c in items} == {f"/ConfigMap/burst/cfg-{i:03d}" for i in range(count)}
    assert all(c["summary"] == ["configmap keys: ~v"] for c in items)
    assert len([t for t, _ in events if t == "change.recorded"]) == count
    if flaky:
        assert target.calls > 1


def test_disabled_journal_records_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    rec = ChangeRecorder(store=store, publish=lambda t, d: None, config=ChangesConfig(enabled=False))
    (o, od), (n, nd) = reduced(deployment()), reduced(deployment(image="x:2", generation=42, rv="1001"))
    rec.on_cache_event(CacheEvent("MODIFIED", "deployments.apps", "k", n, o, digests=nd, old_digests=od))
    assert rec.pending() == 0


def test_a_bad_object_does_not_stop_the_listener(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    rec = recorder(store, [])
    weird: dict[str, Any] = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "w", "namespace": "s"},
    }
    broken = {
        **weird,
        "metadata": {"name": "w", "namespace": "s", "managedFields": "not-a-list"},
        "spec": object(),
    }
    rec.on_cache_event(CacheEvent("MODIFIED", "deployments.apps", "k", broken, weird))  # no exception escapes
    assert rec.pending() in (0, 1)


def test_retention_uses_the_configured_days(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.add_changes(
        [
            {
                "id": "c_0000000000000000",
                "ts": "2000-01-01T00:00:00Z",
                "object": "/ConfigMap/shop/x",
                "op": "create",
                "generation": {"before": None, "after": None},
                "manager": "helm",
                "manager_operation": "Update",
                "actor": "user",
                "category": "config",
                "summary": ["created"],
                "fields": [],
                "diff": {"format": "json-patch", "ops": [], "redacted": False},
            }
        ]
    )
    rec = ChangeRecorder(store=store, publish=lambda t, d: None, config=ChangesConfig(retention_days=30))
    assert rec.prune() == 1

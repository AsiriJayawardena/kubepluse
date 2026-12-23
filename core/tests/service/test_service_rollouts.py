"""Rollout tracking (`service/rollouts.py`; crds.md "RolloutMonitor"; api.md "Rollouts").

A fake API server holds the RolloutMonitors. Each core replica's cache is fed Nodes and NodeFacts
directly at chosen times, so the node history is stamped on the synthetic 60 s grid of
`runtimesignals`; a frame extractor serves synthetic features in place of the metrics store. The
real engine runs (rules, plus the step and cohort reference methods). Covered:

- the node history: baseline, de-duplication, pruning with a baseline kept, the pin, the cap, touch;
- autoDetect creates a monitor when a kubelet version changes (and nothing without autoDetect);
- a monitor someone created is honoured as the spec;
- a kubeadm-style sequence gives the right steps, kind and cohorts, in the store and the status;
- a cluster-wide drop at a step gives `pause` after the hysteresis windows, with exactly one
  `recommendation.changed`; a cohort-only regression is a tied `did` detection that raises the action;
- the end: Completed, the series removed, and the always-on path resumes;
- a leader change restores the hysteresis state from the store;
- status repair after failed patches (while watching and at completion);
- superseding, a deleted monitor (core's or a user's: never replaced by an auto-detected one, M1),
  two rollouts in a row under one monitor name (separate ids and records, M2), old-style ids, a
  taken monitor name on create (adopted only when it is core's own, else another name, m2),
  tracking without a metrics store;
- cohorts from node labels (`spec.cohorts.upgradedSelector`): label steps and cohorts without a
  version change, a tied `did` detection on a labelled node, the end once every node matches, a
  node losing the label, a later version change becoming the target (the union), an edited
  selector keeping the rollout, a selector that does not parse, and a restart mid-rollout;
- the event loop is never blocked by a slow window.

Every scenario runs under `run(...)`, which puts a deadline on `asyncio.run` (review m6).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.runtime.frame import iso
from kubepulse.runtime.rollout import NodeState
from kubepulse.runtime.types import FeatureFrame
from kubepulse.service.cache import CacheEvent
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.crds import GROUP, NODE_FACTS, NODE_REPORTS, ROLLOUT_MONITORS
from kubepulse.service.discovery import ApiResource
from kubepulse.service.kube import KubeApiError
from kubepulse.service.promql import PromqlError
from kubepulse.service.rollouts import NodeHistory, hysteresis_state, monitor_name, status_matches
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import DetectionFilter, Store
from rolloutsignals import NODES, healthy_cluster
from runtimesignals import FrameExtractor, frame_of, node, noise, ts

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient

NODE_RESOURCE = ApiResource("", "v1", "nodes", "Node", False, frozenset({"list", "watch"}))
OLD, NEW = "v1.23.17", "v1.24.0"
COMPONENTS = ("kube-apiserver", "kube-controller-manager", "kube-scheduler")
MONITOR_PATH = "/apis/kubepulse.example.io/v1alpha1/rolloutmonitors"


def run[T](coro: Coroutine[Any, Any, T], timeout: float = 120.0) -> T:
    """`asyncio.run` with a deadline: a regression fails the test instead of hanging it (review m6)."""
    return asyncio.run(asyncio.wait_for(coro, timeout=timeout))


def sample(name: str, **labels: str) -> float | None:
    return REGISTRY.get_sample_value(name, labels)


def count(name: str, **labels: str) -> float:
    return sample(name, **labels) or 0.0


class Clock:
    def __init__(self) -> None:
        self.now = ts(0)

    def __call__(self) -> float:
        return self.now


def node_obj(
    name: str,
    version: str = OLD,
    *,
    cordoned: bool = False,
    ready: bool = True,
    labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    labels = {"kubernetes.io/hostname": name, **(labels or {})}
    if name.startswith("cp-"):
        labels["node-role.kubernetes.io/control-plane"] = ""
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "uid": f"uid-{name}", "labels": labels},
        "spec": {"unschedulable": True} if cordoned else {},
        "status": {
            "nodeInfo": {"kubeletVersion": version},
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
        },
    }


def facts_obj(name: str, version: str) -> dict[str, Any]:
    return {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "NodeFacts",
        "metadata": {"name": name, "uid": f"facts-{name}"},
        "status": {
            "static_pods": [{"component": c, "image": f"registry.k8s.io/{c}:{version}"} for c in COMPONENTS]
        },
    }


def user_monitor(name: str, created: int, **spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "RolloutMonitor",
        "metadata": {"name": name, "creationTimestamp": iso(ts(created))},
        "spec": spec,
    }


def make_store(path: Path) -> Store:
    path.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(path / "kubepulse.db")
    upgrade(engine)
    return Store(engine)


class Cluster:
    """One core replica over a (shared) fake API server and store."""

    def __init__(
        self,
        tmp_path: Path,
        frame: FeatureFrame,
        *,
        fake: FakeKubeClient | None = None,
        store: Store | None = None,
        clock: Clock | None = None,
        metrics: bool = True,
        initial: dict[str, dict[str, Any]] | None = None,
        facts: str = OLD,
        **runtime: Any,
    ) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        settings = parse_settings(
            {
                "agent": {"enabled": False},
                "collection": {"prometheusUrl": "http://127.0.0.1:9" if metrics else ""},
                "intelligence": {
                    "runtime": {
                        "windowSeconds": 60,
                        "detectors": [{"name": "rules"}],
                        "rollout": {"endGraceMinutes": 2},
                        **runtime,
                    }
                },
            }
        )
        options = RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False)
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        self.fake = fake or FakeKubeClient(extra_resources=KUBEPULSE_CRDS)
        self.store = store or make_store(tmp_path)
        self.clock = clock or Clock()
        self.core = CoreService(settings, options, self.fake, self.store, kb)
        self.core.rollout_history.clock = self.clock
        self.core.detections.clock = self.clock
        if metrics:
            self.core.detections.extractor = FrameExtractor(frame)  # type: ignore[assignment]
        self.events: list[tuple[str, dict[str, Any]]] = []

        def record(event: str, data: Any) -> None:
            self.events.append((event, dict(data)))

        self.core.detections.publish = record
        assert self.core.rollouts is not None
        self.core.rollouts.publish = record
        cache = self.core.cache
        for resource in (NODE_RESOURCE, ROLLOUT_MONITORS, NODE_FACTS, NODE_REPORTS):
            cache.register(resource)
        cache.discovered = True
        self.state: dict[str, dict[str, Any]] = {name: dict((initial or {}).get(name, {})) for name in NODES}
        cache.replace("nodes", [node_obj(name, **self.state[name]) for name in NODES])
        cache.replace(NODE_FACTS.name, [facts_obj("cp-1", facts)])
        cache.replace(NODE_REPORTS.name, [])
        self.sync_monitors()

    # ------------------------------------------------------------ the cluster changing

    def set(self, name: str, **fields: Any) -> None:
        self.state[name].update(fields)
        self.core.cache.apply("nodes", "MODIFIED", node_obj(name, **self.state[name]))

    def control_plane_images(self, version: str) -> None:
        self.core.cache.apply(NODE_FACTS.name, "MODIFIED", facts_obj("cp-1", version))

    def sync_monitors(self) -> None:
        """What the informer would do: list the monitors (and their status) back into the cache."""
        coll = self.fake.collections.get((GROUP, "rolloutmonitors"))
        objects = [copy.deepcopy(o) for o in coll.objects.values()] if coll else []
        self.core.cache.replace(ROLLOUT_MONITORS.name, objects)

    def add_monitor(self, obj: dict[str, Any]) -> dict[str, Any]:
        stored = self.fake.add(obj, event=True)
        self.sync_monitors()
        return stored

    async def window(self, i: int) -> str:
        self.clock.now = ts(i)
        result = await self.core.detections.run_window()
        self.sync_monitors()
        return result

    # ------------------------------------------------------------ reading back

    def monitors(self) -> dict[str, dict[str, Any]]:
        coll = self.fake.collections.get((GROUP, "rolloutmonitors"))
        return {name: copy.deepcopy(o) for (_, name), o in coll.objects.items()} if coll else {}

    def rows(self) -> list[dict[str, Any]]:
        return self.store.rollout_rows()

    def row(self) -> dict[str, Any]:
        (only,) = self.rows()
        return only

    def of(self, event: str) -> list[dict[str, Any]]:
        return [data for name, data in self.events if name == event]

    def close(self) -> None:
        self.core.detections.close()


Schedule = dict[int, list[Callable[[], None]]]


def upgrade_node(c: Cluster, name: str, start: int) -> Schedule:
    """kubectl drain at `start`, NotReady while upgrading, Ready on the new version, uncordon."""
    return {
        start: [lambda: c.set(name, cordoned=True)],
        start + 1: [lambda: c.set(name, ready=False)],
        start + 2: [lambda: c.set(name, version=NEW, ready=True)],
        start + 3: [lambda: c.set(name, cordoned=False)],
    }


def merge(*schedules: Schedule) -> Schedule:
    out: Schedule = {}
    for schedule in schedules:
        for i, actions in schedule.items():
            out.setdefault(i, []).extend(actions)
    return out


def kubeadm(c: Cluster, *, workers: tuple[str, ...] = ("w1", "w2", "w3")) -> Schedule:
    """The control plane's static pods at 100, then cp-1 at 101, w1 at 110, w2 at 120, w3 at 130."""
    starts = {"w1": 110, "w2": 120, "w3": 130}
    return merge(
        {100: [lambda: c.control_plane_images(NEW)]},
        upgrade_node(c, "cp-1", 101),
        *(upgrade_node(c, w, starts[w]) for w in workers),
    )


async def drive(c: Cluster, first: int, last: int, schedule: Schedule) -> dict[int, str]:
    """Apply the cluster changes of each window, then run the window (events at ts(i) come first)."""
    results = {}
    for i in range(first, last + 1):
        c.clock.now = ts(i)
        for action in schedule.get(i, []):
            action()
        results[i] = await c.window(i)
    return results


def healthy(n: int = 220) -> FeatureFrame:
    return frame_of(healthy_cluster(n, seed=11))


# ---------------------------------------------------------------- the node history


def event(resource: str, obj: dict[str, Any], kind: str = "MODIFIED", *, initial: bool = False) -> CacheEvent:
    name = obj["metadata"]["name"]
    return CacheEvent(kind, resource, name, obj, initial=initial)  # type: ignore[arg-type]


def test_the_history_builds_one_baseline_and_adds_a_snapshot_only_on_a_tracked_change() -> None:
    clock = Clock()
    history = NodeHistory(clock=clock)
    for name in NODES:
        history.on_cache_event(event("nodes", node_obj(name), "ADDED", initial=True))
    history.on_cache_event(event(NODE_FACTS.name, facts_obj("cp-1", OLD), "ADDED", initial=True))
    assert len(history) == 1  # first lists build one baseline
    (baseline,) = history.snapshots()
    states = {s.name: s for s in baseline.nodes}
    assert states["cp-1"] == NodeState(
        name="cp-1",
        kubelet_version=OLD,
        ready=True,
        control_plane=True,
        static_pod_images=tuple(sorted((c, f"registry.k8s.io/{c}:{OLD}") for c in COMPONENTS)),
    )
    assert states["w1"].control_plane is False

    clock.now = ts(5)
    noisy = node_obj("w1")
    noisy["status"]["images"] = [{"names": ["x"]}]  # not tracked: no snapshot
    history.on_cache_event(event("nodes", noisy))
    assert len(history) == 1
    history.on_cache_event(event("nodes", node_obj("w1", cordoned=True)))
    report = {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "NodeReport",
        "metadata": {"name": "w1"},
        "status": {"upgradeWindow": {"active": True, "reasons": ["cordoned"]}},
    }
    history.on_cache_event(event(NODE_REPORTS.name, report))
    history.on_cache_event(event("nodes", node_obj("w3"), "DELETED"))
    snapshots = history.snapshots()
    assert [s.ts for s in snapshots] == [ts(0), ts(5), ts(5), ts(5)]
    last = {s.name: s for s in snapshots[-1].nodes}
    assert last["w1"].unschedulable is True
    assert (last["w1"].upgrade_window, last["w1"].upgrade_reasons) == (True, ("cordoned",))
    assert "w3" not in last


def test_the_history_prunes_but_keeps_a_baseline_honours_the_pin_and_the_cap() -> None:
    clock = Clock()
    history = NodeHistory(clock=clock, retention_seconds=600, max_snapshots=1000)
    for i in range(0, 60, 2):
        clock.now = ts(i)
        history.on_cache_event(event("nodes", node_obj("w1", cordoned=(i // 2) % 2 == 1)))
    stamps = [s.ts for s in history.snapshots()]
    assert stamps[0] < ts(58) - 600 <= stamps[1]  # the newest older snapshot stays as the baseline
    assert stamps[-1] == ts(58)

    history.pin(ts(10))
    for i in range(60, 70, 2):
        clock.now = ts(i)
        history.on_cache_event(event("nodes", node_obj("w1", cordoned=(i // 2) % 2 == 1)))
    assert history.snapshots()[0].ts < ts(58) - 600  # the pin keeps what it already had
    history.pin(None)

    small = NodeHistory(clock=clock, retention_seconds=10**9, max_snapshots=3)
    for i in range(10):
        clock.now = ts(100 + i)
        small.on_cache_event(event("nodes", node_obj("w1", cordoned=i % 2 == 1)))
    assert len(small) == 3
    assert small.dropped == 7

    clock.now = ts(200)
    small.touch(ts(200))  # nothing for over 5 minutes: a copy of the current state
    assert small.snapshots()[-1].ts == ts(200)
    assert small.snapshots()[-1].nodes == small.snapshots()[-2].nodes
    small.touch(ts(201))
    assert small.snapshots()[-1].ts == ts(200)  # not again within 5 minutes


# ---------------------------------------------------------------- autoDetect and monitors


def test_auto_detect_creates_a_monitor_when_a_kubelet_version_changes(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    active_before = count("kubepulse_core_rollout_windows_total", result="ok")

    async def scenario() -> None:
        await drive(c, 98, 99, {})
        assert c.rows() == []
        assert c.monitors() == {}
        await drive(c, 100, 104, upgrade_node(c, "w1", 100))

    run(scenario())
    row = c.row()
    assert row["origin"] == "auto"
    assert row["phase"] == "Watching"
    assert (row["from_version"], row["to_version"], row["kind"]) == ("1.23", "1.24", "manual")
    assert row["started_at"] == iso(ts(100))
    expected_id = "r_" + hashlib.sha256(f"auto\x00{iso(ts(100))}".encode()).hexdigest()[:12]
    assert row["id"] == expected_id
    ((name, monitor),) = c.monitors().items()
    assert name == row["cr_name"] == f"r-2025-12-15-1-23-to-1-24-{expected_id[2:6]}"
    assert monitor["metadata"]["labels"] == {"app.kubernetes.io/managed-by": "kubepulse-core"}
    assert monitor["spec"] == {"fromVersion": "1.23", "toVersion": "1.24"}
    status = monitor["status"]
    assert status["phase"] == "Watching"
    assert status["rolloutId"] == row["id"]
    assert status["rolloutKind"] == "manual"
    assert status["cohorts"] == {"upgraded": 1, "pending": 3}
    assert status["currentStep"] == {"node": "w1", "kind": "node_uncordon", "start": iso(ts(103))}
    assert status["recommendation"]["action"] == "continue"
    assert status["conditions"][0]["type"] == "Healthy"
    assert status["conditions"][0]["status"] == "True"
    assert [p for p, _ in c.fake.patches].count(f"{MONITOR_PATH}/{name}/status") >= 1
    posts = [p for m, p, _ in c.fake.requests if m == "POST"]
    assert posts == [MONITOR_PATH]  # exactly one monitor, created once
    started = c.of("rollout.updated")
    assert started[0]["id"] == row["id"]
    assert started[0]["phase"] == "Watching"
    assert c.of("recommendation.changed") == []  # the first continue is not a change
    # Detected at 102 (w1's new version), starting at its cordon (100): windows 102 to 104.
    assert count("kubepulse_core_rollout_windows_total", result="ok") - active_before == 3
    assert sample("kubepulse_core_rollouts_active") == 1
    assert sample("kubepulse_core_recommendation", rollout_id=row["id"], action="continue") == 1
    assert sample("kubepulse_core_recommendation", rollout_id=row["id"], action="pause") == 0
    assert c.core.detections.report()["rollout"] == {"tracking": True, "watching": row["id"]}
    assert len(c.store.rollout_history(row["id"])) == 3  # one recommendation per window
    c.close()


def test_without_auto_detect_nothing_is_created(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy(), autoDetect=False)
    run(drive(c, 99, 104, upgrade_node(c, "w1", 100)))
    assert c.rows() == []
    assert c.monitors() == {}
    assert c.core.detections.report()["rollout"]["watching"] is None
    c.close()


def test_a_monitor_someone_created_is_honoured_as_the_spec(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    uid = c.add_monitor(user_monitor("to-1-24", 95, toVersion="1.24"))["metadata"]["uid"]
    run(drive(c, 96, 104, upgrade_node(c, "w1", 100)))
    row = c.row()
    # data-formats §5: over the name and the object's uid (review M2).
    expected_id = "r_" + hashlib.sha256(f"spec\x00to-1-24\x00{uid}".encode()).hexdigest()[:12]
    assert row["id"] == expected_id
    assert row["cr_uid"] == uid
    assert row["origin"] == "user"
    assert row["cr_name"] == "to-1-24"
    assert row["started_at"] == iso(ts(95))  # the monitor's creation
    assert row["to_version"] == "1.24"
    assert row["cohorts"] == {"upgraded": ["w1"], "pending": ["cp-1", "w2", "w3"]}
    assert [m for m, _, _ in c.fake.requests if m == "POST"] == []  # no monitor of its own
    status = c.monitors()["to-1-24"]["status"]
    assert status["rolloutId"] == expected_id
    assert status["phase"] == "Watching"
    c.close()


def test_a_kubeadm_sequence_gives_the_right_steps_kind_and_cohorts(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    run(drive(c, 99, 114, kubeadm(c, workers=("w1",))))
    row = c.row()
    assert row["kind"] == "kubeadm"
    assert row["cohorts"] == {"upgraded": ["cp-1", "w1"], "pending": ["w2", "w3"]}
    steps = [(s["kind"], s["node"], s["ts_start"], s["ts_end"]) for s in c.store.rollout_steps(row["id"])]
    t = lambda i: iso(ts(i))  # noqa: E731
    assert steps == [
        ("cp_upgrade", "cp-1", t(100), t(100)),
        ("node_cordon", "cp-1", t(101), t(104)),
        ("node_drain", "cp-1", t(101), t(102)),
        ("node_upgrade", "cp-1", t(102), t(103)),
        ("node_uncordon", "cp-1", t(104), t(104)),
        ("node_cordon", "w1", t(110), t(113)),
        ("node_drain", "w1", t(110), t(111)),
        ("node_upgrade", "w1", t(111), t(112)),
        ("node_uncordon", "w1", t(113), t(113)),
    ]
    status = c.monitors()[row["cr_name"]]["status"]
    assert status["rolloutKind"] == "kubeadm"
    assert status["cohorts"] == {"upgraded": 2, "pending": 2}
    assert status["currentStep"] == {"node": "w1", "kind": "node_uncordon", "start": t(113)}
    assert row["current_step"]["kind"] == "node_uncordon"
    c.close()


# ---------------------------------------------------------------- recommendations


def drop_all(frame_series: dict[Any, Any], feature: str, start: int, level: float) -> None:
    for k, name in enumerate(NODES):
        values = frame_series[node(name, feature)]
        values[start:] = np.clip(level + noise(len(values) - start, 0.005, 70 + k), 0, 1)


def test_a_cluster_wide_drop_at_a_step_pauses_after_the_hysteresis_windows_once(tmp_path: Path) -> None:
    series = healthy_cluster(220, seed=12)
    drop_all(series, "probe_cross_node_success", 111, 0.6)  # every node, right after w1's drain at 110
    c = Cluster(tmp_path, frame_of(series))
    actions: dict[int, str | None] = {}

    async def scenario() -> None:
        schedule = kubeadm(c, workers=("w1",))
        for i in range(99, 118):
            await drive(c, i, i, schedule)
            rows = c.rows()
            actions[i] = rows[0]["action"] if rows else None

    run(scenario())
    assert all(actions[i] == "continue" for i in range(100, 113)), actions
    assert actions[113] == "pause"  # pause level at 112 and 113: raised after raiseWindows (2)
    assert all(actions[i] == "pause" for i in range(113, 118))
    changed = c.of("recommendation.changed")
    assert len(changed) == 1
    row = c.row()
    assert changed[0]["rollout_id"] == row["id"]
    assert (changed[0]["previous"], changed[0]["action"]) == ("continue", "pause")
    assert changed[0]["ts"] == iso(ts(113))
    assert changed[0]["reasons"]
    step = next(
        d
        for d in c.store.list_detections(DetectionFilter(rollout_id=row["id"]), limit=100).items
        if d["mode"] == "step" and d["ts"] == iso(ts(113))
    )
    assert step["detector"] == "mean-shift"
    drain = next(
        s for s in c.store.rollout_steps(row["id"]) if (s["kind"], s["node"]) == ("node_drain", "w1")
    )
    assert step["step_id"] == drain["id"]
    assert step["id"] in changed[0]["reasons"]
    status = c.monitors()[row["cr_name"]]["status"]
    assert status["recommendation"]["action"] == "pause"
    assert status["recommendation"]["since"] == iso(ts(113))
    assert (status["conditions"][0]["status"], status["conditions"][0]["reason"]) == ("False", "Pause")
    history = c.store.rollout_history(row["id"])
    assert history[-1]["hysteresis"]["state"] == "pause"
    assert sample("kubepulse_core_recommendation", rollout_id=row["id"], action="pause") == 1
    assert sample("kubepulse_core_recommendation", rollout_id=row["id"], action="continue") == 0
    c.close()


def test_windows_scored_late_after_a_store_outage_give_the_same_recommendations(tmp_path: Path) -> None:
    """data-formats §5 "Late windows": the store is down from window 110 to 115, through the drop at
    111 and the pause at 112-113. Once it is back, the kept windows are scored in order with the
    contexts they had, so every window's recommendation (action, risk, reasons, hysteresis) is what
    on-time scoring gave, the action never flaps, and `recommendation.changed` is sent once, for the
    net change, with the real `since`."""
    series = healthy_cluster(220, seed=12)
    drop_all(series, "probe_cross_node_success", 111, 0.6)
    on_time = Cluster(tmp_path / "on-time", frame_of(series))
    late = Cluster(tmp_path / "late", frame_of(series))
    actions: dict[int, str | None] = {}

    async def scenario() -> None:
        await drive(on_time, 99, 117, kubeadm(on_time, workers=("w1",)))
        schedule = kubeadm(late, workers=("w1",))
        extractor = late.core.detections.extractor
        assert isinstance(extractor, FrameExtractor)
        for i in range(99, 118):
            extractor.error = (
                PromqlError("unavailable", "the metrics store is unreachable") if 110 <= i <= 115 else None
            )
            await drive(late, i, i, schedule)
            rows = late.rows()
            actions[i] = rows[0]["action"] if rows else None

    run(scenario())
    # While the store is down, the rollout keeps its last recommendation; then it is caught up at once.
    assert all(actions[i] == "continue" for i in range(100, 116)), actions
    assert actions[116] == actions[117] == "pause"
    expected = on_time.store.rollout_history(on_time.row()["id"])
    got = late.store.rollout_history(late.row()["id"])
    assert [r["ts"] for r in got] == [r["ts"] for r in expected]  # a row for every window, at its ts
    assert got == expected
    changed = late.of("recommendation.changed")
    assert [(e["previous"], e["action"], e["since"]) for e in changed] == [
        ("continue", "pause", iso(ts(113)))
    ]
    assert changed[0]["ts"] == iso(ts(116))  # announced by the window that caught up
    status = late.monitors()[late.row()["cr_name"]]["status"]
    assert (status["recommendation"]["action"], status["recommendation"]["since"]) == ("pause", iso(ts(113)))
    tied = late.store.list_detections(DetectionFilter(rollout_id=late.row()["id"]), limit=200).items
    step = next(d for d in tied if d["mode"] == "step" and d["ts"] == iso(ts(113)))
    assert (step["late"], step["evaluated_at"]) == (True, iso(ts(116)))
    assert step["id"] in next(r for r in got if r["ts"] == iso(ts(113)))["reasons"]  # its own window
    assert changed[0]["reasons"]  # the reasons of the window that announced it (116)
    assert {d["late"] for d in tied if d["ts"] >= iso(ts(116))} == {False}
    assert late.core.detections.report()["backfill"] == {"pending": 0, "oldest": None, "scored": 6}
    on_time.close()
    late.close()


def test_a_cohort_only_regression_is_a_tied_cohort_detection_that_raises_the_action(tmp_path: Path) -> None:
    series = healthy_cluster(220, seed=13)
    values = series[node("w2", "probe_large_payload_success")]
    values[124:] = 0.55  # only w2, after its upgrade (120-123); the rules threshold is 0.5
    c = Cluster(tmp_path, frame_of(series))
    run(drive(c, 99, 140, kubeadm(c, workers=("w1", "w2"))))
    row = c.row()
    assert row["action"] in ("investigate", "pause")
    tied = c.store.list_detections(DetectionFilter(rollout_id=row["id"]), limit=200).items
    assert {d["mode"] for d in tied} == {"cohort"}
    assert {(d["detector"], d["entity"]) for d in tied} == {("did", "w2")}
    upgrade_w2 = next(
        s for s in c.store.rollout_steps(row["id"]) if (s["kind"], s["node"]) == ("node_upgrade", "w2")
    )
    assert {d["step_id"] for d in tied} == {upgrade_w2["id"]}
    assert len(c.of("recommendation.changed")) >= 1
    c.close()


def test_the_rollout_ends_completed_and_the_always_on_path_resumes(tmp_path: Path) -> None:
    series = healthy_cluster(220, seed=14)
    series[node("w2", "probe_dns_success")][138:] = 0.1  # after the rollout: a rules-level fault
    c = Cluster(tmp_path, frame_of(series))
    run(drive(c, 99, 134, kubeadm(c)))
    row = c.row()
    assert row["phase"] == "Watching"
    assert sample("kubepulse_core_rollouts_active") == 1

    async def finish() -> None:
        await drive(c, 135, 140, {})

    run(finish())
    row = c.row()
    assert row["phase"] == "Completed"
    assert row["ended_at"] == iso(ts(135))  # all on 1.24 and settled at 133, plus endGraceMinutes (2)
    assert row["cohorts"] == {"upgraded": ["cp-1", "w1", "w2", "w3"], "pending": []}
    status = c.monitors()[row["cr_name"]]["status"]
    assert status["phase"] == "Completed"
    assert [e["phase"] for e in c.of("rollout.updated")][-1] == "Completed"
    assert sample("kubepulse_core_rollouts_active") == 0
    assert sample("kubepulse_core_recommendation", rollout_id=row["id"], action="continue") is None
    assert c.core.detections.report()["rollout"]["watching"] is None
    after = c.store.list_detections(DetectionFilter(entity="w2"), limit=50).items
    assert after, "the always-on rules should see the fault after the rollout"
    assert {(d["detector"], d["mode"], d["rollout_id"]) for d in after} == {("rules", "baseline", None)}
    assert len(c.rows()) == 1  # the ended rollout is never detected again
    assert [p for m, p, _ in c.fake.requests if m == "POST"] == [MONITOR_PATH]
    c.close()


def test_a_leader_change_restores_the_hysteresis_state(tmp_path: Path) -> None:
    series = healthy_cluster(220, seed=12)
    drop_all(series, "probe_cross_node_success", 111, 0.6)
    frame = frame_of(series)
    fake = FakeKubeClient(extra_resources=KUBEPULSE_CRDS)
    store = make_store(tmp_path / "store")
    clock = Clock()
    a = Cluster(tmp_path / "a", frame, fake=fake, store=store, clock=clock)
    b = Cluster(tmp_path / "b", frame, fake=fake, store=store, clock=clock)
    schedule = kubeadm(a, workers=("w1",))
    mirror = kubeadm(b, workers=("w1",))  # every replica's informers see the same cluster

    async def scenario() -> None:
        for i in range(99, 113):  # a leads: window 112 is the first at pause level
            clock.now = ts(i)
            for action, same in zip(schedule.get(i, []), mirror.get(i, []), strict=True):
                action()
                same()
            await a.window(i)
            b.sync_monitors()
        row = store.rollout_rows()[0]
        assert row["action"] == "continue"
        state = hysteresis_state(row["hysteresis"])
        assert state is not None
        assert state.levels[-1] == "pause"
        # a loses the Lease; b becomes leader for the next window.
        assert b.core.rollouts is not None
        b.core.rollouts.start_term()
        await b.window(113)

    run(scenario())
    row = store.rollout_rows()[0]
    assert row["action"] == "pause"  # raised in b's first window: the restored levels held one pause
    changed = a.of("recommendation.changed") + b.of("recommendation.changed")
    assert [(e["previous"], e["action"]) for e in changed] == [("continue", "pause")]
    assert b.of("rollout.updated") == [] or all(e["id"] == row["id"] for e in b.of("rollout.updated"))
    assert len([m for m, _, _ in fake.requests if m == "POST"]) == 1  # b reuses a's monitor
    a.close()
    b.close()


def test_without_a_restore_a_new_leader_would_start_over(tmp_path: Path) -> None:
    """The control for the test above: the raise needs both windows in one recommender."""
    series = healthy_cluster(220, seed=12)
    drop_all(series, "probe_cross_node_success", 111, 0.6)
    c = Cluster(tmp_path, frame_of(series))
    run(drive(c, 99, 112, kubeadm(c, workers=("w1",))))
    row = c.row()
    c.store.update_rollout(row["id"], hysteresis=None)  # nothing to restore
    assert c.core.rollouts is not None
    c.core.rollouts.start_term()
    c.core.detections.engine.recommender.forget(row["id"])
    run(drive(c, 113, 113, {}))
    assert c.row()["action"] == "continue"
    c.close()


def test_a_restart_mid_rollout_keeps_the_id_and_the_steps_the_new_history_cannot_show(tmp_path: Path) -> None:
    fake = FakeKubeClient(extra_resources=KUBEPULSE_CRDS)
    store = make_store(tmp_path / "store")
    first = Cluster(tmp_path / "a", healthy(), fake=fake, store=store)
    run(drive(first, 99, 114, kubeadm(first, workers=("w1",))))
    before = first.row()
    stored = {s["id"] for s in store.rollout_steps(before["id"])}
    assert len(stored) == 9
    first.close()

    # The process restarts at 115: its history starts again from the current cluster.
    clock = Clock()
    clock.now = ts(115)
    upgraded = {"version": NEW}
    second = Cluster(
        tmp_path / "b",
        healthy(),
        fake=fake,
        store=store,
        clock=clock,
        initial={"cp-1": upgraded, "w1": upgraded},
        facts=NEW,
    )
    assert second.core.rollout_history.first_ts() == ts(115)
    run(drive(second, 115, 124, upgrade_node(second, "w2", 120)))
    after = second.row()
    assert after["id"] == before["id"]
    assert (after["kind"], after["started_at"], after["from_version"], after["to_version"]) == (
        "kubeadm",
        before["started_at"],
        "1.23",
        "1.24",
    )
    assert after["cohorts"] == {"upgraded": ["cp-1", "w1", "w2"], "pending": ["w3"]}
    steps = store.rollout_steps(after["id"])
    assert stored <= {s["id"] for s in steps}  # the earlier steps keep their ids, no duplicates
    assert len(steps) == 13  # plus w2's cordon, drain, upgrade and uncordon
    assert [m for m, _, _ in fake.requests if m == "POST"] == ["POST"]  # the monitor is reused
    second.close()


# ---------------------------------------------------------------- status repair


def test_a_failed_status_patch_is_repeated_from_the_store(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    run(drive(c, 99, 103, upgrade_node(c, "w1", 100)))
    name = c.row()["cr_name"]
    path = f"{MONITOR_PATH}/{name}/status"
    c.fake.fail_next("PATCH", path, KubeApiError(500, "InternalError", method="PATCH", path=path))
    c.clock.now = ts(104)
    c.set("w2", cordoned=True)  # a change, so the next window has a new status to write
    run(drive(c, 104, 104, {}))
    assert c.monitors()[name]["status"]["currentStep"]["node"] == "w1"  # the write failed
    assert c.row()["status"]["currentStep"]["node"] == "w2"  # the store has the new status
    run(drive(c, 105, 105, {}))
    status = c.monitors()[name]["status"]
    assert status["currentStep"] == {"node": "w2", "kind": "node_drain", "start": iso(ts(104))}
    assert status_matches(status, c.row()["status"])
    c.close()


def test_a_completion_whose_patch_failed_is_repaired_in_a_later_window(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    run(drive(c, 99, 134, kubeadm(c)))
    name = c.row()["cr_name"]
    path = f"{MONITOR_PATH}/{name}/status"
    c.fake.fail_next("PATCH", path, KubeApiError(503, "ServiceUnavailable", method="PATCH", path=path))
    run(drive(c, 135, 135, {}))
    assert c.row()["phase"] == "Completed"
    assert c.monitors()[name]["status"]["phase"] == "Watching"  # the write failed
    run(drive(c, 136, 136, {}))  # an always-on window: the repair pattern re-patches
    assert c.monitors()[name]["status"]["phase"] == "Completed"
    patches = len(c.fake.patches)
    run(drive(c, 137, 138, {}))
    assert len(c.fake.patches) == patches  # nothing more to write
    c.close()


# ---------------------------------------------------------------- one rollout at a time


def test_a_newer_monitor_supersedes_the_watched_one(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    run(drive(c, 99, 103, upgrade_node(c, "w1", 100)))
    auto = c.row()
    c.add_monitor(user_monitor("mine", 104, toVersion="1.24"))
    run(drive(c, 104, 106, {}))
    rows = {r["cr_name"]: r for r in c.rows()}
    assert rows[auto["cr_name"]]["phase"] == "Aborted"
    assert rows[auto["cr_name"]]["reason"] == "Superseded"
    assert rows["mine"]["phase"] == "Watching"
    monitors = c.monitors()
    assert monitors[auto["cr_name"]]["status"]["phase"] == "Aborted"
    assert monitors[auto["cr_name"]]["status"]["conditions"][0]["reason"] == "Superseded"
    assert monitors["mine"]["status"]["phase"] == "Watching"
    assert c.core.detections.report()["rollout"]["watching"] == rows["mine"]["id"]
    c.close()


def test_a_deleted_monitor_aborts_its_rollout_and_it_is_not_recreated(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    run(drive(c, 99, 102, upgrade_node(c, "w1", 100)))
    name = c.row()["cr_name"]
    c.fake.update(c.monitors()[name], event_type="DELETED")
    c.sync_monitors()
    run(drive(c, 105, 107, {}))  # past the grace for monitors core just created
    row = c.row()
    assert (row["phase"], row["reason"]) == ("Aborted", "MonitorDeleted")
    assert c.monitors() == {}
    assert len([m for m, _, _ in c.fake.requests if m == "POST"]) == 1
    assert sample("kubepulse_core_rollouts_active") == 0
    c.close()


def test_a_deleted_user_monitor_aborts_its_rollout_and_no_auto_monitor_replaces_it(tmp_path: Path) -> None:
    """Review M1: the rollout someone watched goes on after they delete its monitor; autoDetect
    finds its start in the history, inside the stored rollout's span, and starts nothing."""
    c = Cluster(tmp_path, healthy())
    c.add_monitor(user_monitor("mine", 95, toVersion="1.24"))
    run(drive(c, 96, 103, upgrade_node(c, "w1", 100)))
    (row,) = c.rows()
    assert (row["origin"], row["phase"]) == ("user", "Watching")
    c.fake.update(c.monitors()["mine"], event_type="DELETED")
    c.sync_monitors()
    run(drive(c, 104, 112, upgrade_node(c, "w2", 106)))  # the upgrade goes on
    (row,) = c.rows()
    assert (row["phase"], row["reason"], row["origin"]) == ("Aborted", "MonitorDeleted", "user")
    assert c.monitors() == {}
    assert [m for m, _, _ in c.fake.requests if m == "POST"] == []  # no auto monitor, ever
    assert {e["id"] for e in c.of("rollout.updated")} == {row["id"]}
    assert sample("kubepulse_core_rollouts_active") == 0
    assert c.core.detections.report()["rollout"]["watching"] is None
    c.close()


async def sparse(c: Cluster, first: int, last: int, schedule: Schedule, *, every: int = 10) -> None:
    """Windows `first` to `last`, but only every `every` steps and where something changes: hours of
    history cheaply (the clock only moves forward)."""
    for i in sorted({*range(first, last + 1, every), *schedule}):
        if not first <= i <= last:
            continue
        c.clock.now = ts(i)
        for action in schedule.get(i, []):
            action()
        await c.window(i)


V125 = "v1.25.0"


def test_a_deleted_monitor_s_slow_rollout_is_not_detected_again_after_the_history_moves_on(
    tmp_path: Path,
) -> None:
    """Review M2: the monitor is deleted early; nodes keep upgrading long after the unpinned 2-hour
    history lost the rollout's start, so a later node's move looks like a new 1.23 -> 1.24 start
    outside the stored span. It continues the aborted rollout: no second monitor or record. Once
    every node is on 1.24 the rollout has settled, and the next upgrade is a new rollout."""
    c = Cluster(tmp_path, healthy(), metrics=False)
    c.add_monitor(user_monitor("mine", 95, toVersion="1.24"))
    run(drive(c, 96, 103, upgrade_node(c, "w1", 100)))
    c.fake.update(c.monitors()["mine"], event_type="DELETED")
    c.sync_monitors()
    run(drive(c, 104, 106, {}))
    (row,) = c.rows()
    assert (row["phase"], row["reason"], row["settled_at"]) == ("Aborted", "MonitorDeleted", None)

    # w2 at 250 and w3 at 400: more than HISTORY_SECONDS (120 windows) after the start at 95.
    run(sparse(c, 107, 420, merge(upgrade_node(c, "w2", 250), upgrade_node(c, "w3", 400))), timeout=300)
    assert c.core.rollout_history.first_ts() is not None
    assert c.core.rollout_history.first_ts() > ts(100)  # type: ignore[operator]  # the start is gone
    assert [r["id"] for r in c.rows()] == [row["id"]]  # no second record
    assert [m for m, _, _ in c.fake.requests if m == "POST"] == []  # and no monitor, ever
    assert c.monitors() == {}
    assert c.rows()[0]["settled_at"] is None  # cp-1 is still on 1.23

    # cp-1 last: on 1.24 at 432, uncordoned at 433. Through the end grace (2 minutes here) it is
    # still the aborted rollout going on; then it has settled.
    run(sparse(c, 421, 434, upgrade_node(c, "cp-1", 430), every=1))
    assert [r["id"] for r in c.rows()] == [row["id"]]
    assert c.rows()[0]["settled_at"] is None  # held through the end grace
    run(sparse(c, 435, 440, {}, every=1))
    (settled,) = c.rows()
    assert settled["settled_at"] == iso(ts(435))  # 433 + the 2-minute end grace
    assert c.monitors() == {}
    assert [m for m, _, _ in c.fake.requests if m == "POST"] == []

    # A later 1.24 -> 1.25 upgrade is a new rollout with its own monitor.
    w1_to_125 = {
        450: [lambda: c.set("w1", cordoned=True)],
        451: [lambda: c.set("w1", ready=False)],
        452: [lambda: c.set("w1", version=V125, ready=True)],
        453: [lambda: c.set("w1", cordoned=False)],
    }
    run(sparse(c, 441, 455, w1_to_125, every=1))
    rows = c.rows()
    summary = [(r["origin"], r["phase"], r["from_version"], r["to_version"], r["started_at"]) for r in rows]
    assert len(rows) == 2, summary
    assert (rows[1]["origin"], rows[1]["from_version"], rows[1]["to_version"]) == ("auto", "1.24", "1.25")
    assert len([m for m, _, _ in c.fake.requests if m == "POST"]) == 1
    c.close()


def test_two_rollouts_in_a_row_from_one_monitor_name_keep_separate_records(tmp_path: Path) -> None:
    """Review M2: a new monitor under the name of a deleted one is a new rollout with its own id;
    the first keeps its row, steps, recommendation history and detections."""
    series = healthy_cluster(220, seed=15)
    series[node("w1", "probe_dns_success")][104:106] = 0.1  # just after w1's upgrade (101-102)
    series[node("w2", "probe_dns_success")][115:117] = 0.1  # just after w2's upgrade (111-112)
    c = Cluster(tmp_path, frame_of(series))
    first_uid = c.add_monitor(user_monitor("upgrade", 95, toVersion="1.24"))["metadata"]["uid"]
    run(drive(c, 96, 105, upgrade_node(c, "w1", 100)))
    c.fake.update(c.monitors()["upgrade"], event_type="DELETED")
    c.sync_monitors()
    run(drive(c, 106, 106, {}))
    second_uid = c.add_monitor(user_monitor("upgrade", 107, toVersion="1.24"))["metadata"]["uid"]
    run(drive(c, 107, 118, upgrade_node(c, "w2", 110)))

    first, second = c.rows()  # oldest start first
    assert first_uid != second_uid
    assert first["id"] != second["id"]
    assert (first["cr_name"], first["cr_uid"], first["phase"], first["reason"]) == (
        "upgrade",
        first_uid,
        "Aborted",
        "MonitorDeleted",
    )
    assert (second["cr_name"], second["cr_uid"], second["phase"]) == ("upgrade", second_uid, "Watching")
    assert (first["started_at"], second["started_at"]) == (iso(ts(95)), iso(ts(107)))
    assert c.monitors()["upgrade"]["status"]["rolloutId"] == second["id"]

    first_steps = c.store.rollout_steps(first["id"])
    second_steps = c.store.rollout_steps(second["id"])
    assert [(s["kind"], s["node"]) for s in first_steps] == [
        ("node_cordon", "w1"),
        ("node_drain", "w1"),
        ("node_upgrade", "w1"),
        ("node_uncordon", "w1"),
    ]
    assert [(s["kind"], s["node"]) for s in second_steps] == [
        ("node_cordon", "w2"),
        ("node_drain", "w2"),
        ("node_upgrade", "w2"),
        ("node_uncordon", "w2"),
    ]

    first_history = c.store.rollout_history(first["id"])
    second_history = c.store.rollout_history(second["id"])
    assert [h["ts"] for h in first_history] == [iso(ts(i)) for i in range(96, 106)]
    assert [h["ts"] for h in second_history] == [iso(ts(i)) for i in range(107, 119)]

    first_found = c.store.list_detections(DetectionFilter(rollout_id=first["id"]), limit=100).items
    second_found = c.store.list_detections(DetectionFilter(rollout_id=second["id"]), limit=100).items
    assert first_found
    assert second_found
    assert {d["entity"] for d in first_found} == {"w1"}
    assert all(d["ts"] <= iso(ts(105)) for d in first_found)
    assert {d["entity"] for d in second_found} == {"w2"}
    assert all(d["ts"] >= iso(ts(107)) for d in second_found)
    # SSE detection.created names the rollout a detection is tied to (api.md).
    tied = {e["id"]: e["rollout_id"] for e in c.of("detection.created")}
    assert all(tied[d["id"]] == first["id"] for d in first_found)
    assert all(tied[d["id"]] == second["id"] for d in second_found)
    c.close()


def test_a_rollout_stored_under_the_old_style_id_keeps_it(tmp_path: Path) -> None:
    """Rollouts stored before M2 have ids over the monitor's name only; they still load and keep them,
    from the store row or, when the store lost it, from the monitor's `status.rolloutId`."""
    old_id = "r_" + hashlib.sha256(b"spec\x00to-1-24").hexdigest()[:12]
    fake = FakeKubeClient(extra_resources=KUBEPULSE_CRDS)
    obj = user_monitor("to-1-24", 95, toVersion="1.24")
    obj["status"] = {"phase": "Watching", "rolloutId": old_id}
    uid = fake.add(obj)["metadata"]["uid"]
    store = make_store(tmp_path / "store")
    store.save_rollout(
        {
            "id": old_id,
            "cr_name": "to-1-24",
            "cr_uid": uid,
            "origin": "user",
            "phase": "Watching",
            "reason": None,
            "kind": "manual",
            "from_version": "1.23",
            "to_version": "1.24",
            "started_at": iso(ts(95)),
            "ended_at": None,
            "cohorts": {"upgraded": [], "pending": list(NODES)},
            "current_step": None,
            "action": "continue",
            "risk": 0.0,
            "recommendation": None,
            "hysteresis": None,
            "status": {"phase": "Watching", "rolloutId": old_id},
        }
    )
    c = Cluster(tmp_path / "a", healthy(), fake=fake, store=store)
    run(drive(c, 96, 104, upgrade_node(c, "w1", 100)))
    (row,) = c.rows()
    assert row["id"] == old_id
    assert row["cohorts"]["upgraded"] == ["w1"]
    assert {s["node"] for s in store.rollout_steps(old_id)} == {"w1"}
    assert len(store.rollout_history(old_id)) == 9
    assert c.monitors()["to-1-24"]["status"]["rolloutId"] == old_id
    c.close()

    # The store lost the row: the id recorded in the monitor's status is kept.
    fresh = Cluster(tmp_path / "b", healthy(), fake=fake, initial={"w1": {"version": NEW}})
    run(drive(fresh, 105, 106, {}))
    (row,) = fresh.rows()
    assert row["id"] == old_id
    fresh.close()


def foreign_monitor(name: str, *, managed: bool, rollout_id: str | None, phase: str | None) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "RolloutMonitor",
        "metadata": {"name": name, "creationTimestamp": iso(ts(0))},
        "spec": {},
    }
    if managed:
        obj["metadata"]["labels"] = {"app.kubernetes.io/managed-by": "kubepulse-core"}
    status = {k: v for k, v in (("phase", phase), ("rolloutId", rollout_id)) if v is not None}
    if status:
        obj["status"] = status
    return obj


AUTO_ID = "r_" + hashlib.sha256(f"auto\x00{iso(ts(100))}".encode()).hexdigest()[:12]
AUTO_NAME = f"r-2025-12-15-1-23-to-1-24-{AUTO_ID[2:6]}"
LONG_NAME = f"r-2025-12-15-1-23-to-1-24-{AUTO_ID[2:10]}"


def test_a_taken_monitor_name_is_adopted_when_it_is_core_s_own(tmp_path: Path) -> None:
    """Review m2: a 409 on create (core made the object before a restart) reads the object and
    adopts it: its uid is stored, so the uid checks stay on."""
    c = Cluster(tmp_path, healthy())
    schedule = upgrade_node(c, "w1", 100)
    run(drive(c, 98, 101, schedule))
    # Core's own monitor, created before the store recorded it; the cache has not listed it yet.
    uid = c.fake.add(foreign_monitor(AUTO_NAME, managed=True, rollout_id=None, phase=None))["metadata"]["uid"]
    run(drive(c, 102, 104, schedule))
    row = c.row()
    assert row["id"] == AUTO_ID
    assert (row["cr_name"], row["cr_uid"]) == (AUTO_NAME, uid)
    posts = [p for m, p, _ in c.fake.requests if m == "POST"]
    assert posts == [MONITOR_PATH]  # the one that answered 409
    assert ("GET", f"{MONITOR_PATH}/{AUTO_NAME}") in [(m, p) for m, p, _ in c.fake.requests]
    assert set(c.monitors()) == {AUTO_NAME}
    assert c.monitors()[AUTO_NAME]["status"]["rolloutId"] == AUTO_ID
    c.close()


def test_a_taken_monitor_name_that_is_being_deleted_is_not_adopted(tmp_path: Path) -> None:
    """Review nit: core's own monitor on its way out (a finalizer holds it) must not be adopted; its
    status writes would vanish with it."""
    c = Cluster(tmp_path, healthy())
    schedule = upgrade_node(c, "w1", 100)
    run(drive(c, 98, 101, schedule))
    # Core's label and no other rollout's id, so without the deletion it would be adopted. (Aborted
    # earlier, so it is not a monitor to watch either.)
    deleting = foreign_monitor(AUTO_NAME, managed=True, rollout_id=None, phase="Aborted")
    deleting["metadata"]["deletionTimestamp"] = iso(ts(101))
    deleting["metadata"]["finalizers"] = ["example.io/hold"]
    c.fake.add(deleting)
    run(drive(c, 102, 103, schedule))
    row = c.row()
    assert row["cr_name"] == LONG_NAME
    assert row["cr_uid"] == c.monitors()[LONG_NAME]["metadata"]["uid"]
    assert c.monitors()[AUTO_NAME]["status"] == {"phase": "Aborted"}  # never written to
    assert [p for m, p, _ in c.fake.requests if m == "POST"] == [MONITOR_PATH, MONITOR_PATH]
    c.close()


def test_a_taken_monitor_name_that_is_not_core_s_own_gets_the_longer_name(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    schedule = upgrade_node(c, "w1", 100)
    run(drive(c, 98, 101, schedule))
    c.fake.add(
        foreign_monitor(AUTO_NAME, managed=False, rollout_id=None, phase="Completed")
    )  # someone else's
    run(drive(c, 102, 102, schedule))
    row = c.row()
    assert row["cr_name"] == LONG_NAME
    long = c.monitors()[LONG_NAME]
    assert row["cr_uid"] == long["metadata"]["uid"]
    assert long["metadata"]["labels"] == {"app.kubernetes.io/managed-by": "kubepulse-core"}
    assert long["status"]["rolloutId"] == AUTO_ID
    assert c.monitors()[AUTO_NAME]["status"] == {"phase": "Completed"}  # never written to
    assert [p for m, p, _ in c.fake.requests if m == "POST"] == [MONITOR_PATH, MONITOR_PATH]
    c.close()


def test_a_taken_name_with_another_rollout_s_id_is_not_adopted_and_both_taken_means_store_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    c = Cluster(tmp_path, healthy())
    schedule = upgrade_node(c, "w1", 100)
    run(drive(c, 98, 101, schedule))
    # Core's label, but another rollout's id: not this rollout's monitor. The longer name is taken too.
    c.fake.add(foreign_monitor(AUTO_NAME, managed=True, rollout_id="r_ffffffffffff", phase="Completed"))
    c.fake.add(foreign_monitor(LONG_NAME, managed=False, rollout_id=None, phase="Completed"))
    with caplog.at_level(logging.WARNING, logger="kubepulse.service.rollouts"):
        run(drive(c, 102, 105, schedule))
    row = c.row()
    assert (row["id"], row["phase"]) == (AUTO_ID, "Watching")  # tracked in the store only
    assert (row["cr_name"], row["cr_uid"]) == (None, None)
    assert [p for m, p, _ in c.fake.requests if m == "POST"] == [MONITOR_PATH, MONITOR_PATH]  # once
    assert c.monitors()[AUTO_NAME]["status"] == {"phase": "Completed", "rolloutId": "r_ffffffffffff"}
    warnings = [r for r in caplog.records if "names are taken" in r.getMessage()]
    assert len(warnings) == 1
    c.close()


def test_without_a_metrics_store_a_rollout_is_tracked_but_not_scored(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy(), metrics=False)
    assert c.core.detections.enabled is False
    assert c.core.detections.active is True
    before = count("kubepulse_core_rollout_windows_total", result="not_scored")
    run(drive(c, 99, 104, upgrade_node(c, "w1", 100)))
    row = c.row()
    assert row["phase"] == "Watching"
    assert row["recommendation"] is None
    status = c.monitors()[row["cr_name"]]["status"]
    assert "recommendation" not in status
    assert (status["conditions"][0]["status"], status["conditions"][0]["reason"]) == (
        "Unknown",
        "NotEvaluated",
    )
    assert count("kubepulse_core_rollout_windows_total", result="not_scored") - before == 3  # 102 to 104
    assert c.core.detections.windows == 0  # nothing scored
    c.close()


def test_a_metrics_store_outage_keeps_tracking_and_the_last_recommendation(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    run(drive(c, 99, 103, upgrade_node(c, "w1", 100)))
    extractor = c.core.detections.extractor
    assert isinstance(extractor, FrameExtractor)
    extractor.error = PromqlError("unavailable", "the metrics store is unreachable")
    before = count("kubepulse_core_rollout_windows_total", result="skipped_metrics_store")
    run(drive(c, 104, 105, upgrade_node(c, "w2", 104)))
    row = c.row()
    assert row["cohorts"]["upgraded"] == ["w1"]  # tracked through the outage
    assert (row["current_step"]["node"], row["current_step"]["kind"]) == ("w2", "node_upgrade")
    assert row["recommendation"]["ts"] == iso(ts(103))  # the last scored window's
    assert count("kubepulse_core_rollout_windows_total", result="skipped_metrics_store") - before == 2
    c.close()


# ---------------------------------------------------------------- cohorts from node labels (crds.md)


GREEN = {"example.com/node-pool": "green"}
POOL_SELECTOR = {"matchLabels": {"example.com/node-pool": "green"}}


def selector_monitor(name: str, created: int, selector: Any = POOL_SELECTOR, **spec: Any) -> dict[str, Any]:
    return user_monitor(name, created, cohorts={"upgradedSelector": selector}, **spec)


def label(c: Cluster, name: str, at: int, labels: dict[str, str] | None = None) -> Schedule:
    """Label `name` into the green pool (or with `labels`) at window `at`."""
    return {at: [lambda: c.set(name, labels=GREEN if labels is None else labels)]}


def test_a_selector_gives_cohorts_and_steps_from_node_labels_without_a_version_change(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    uid = c.add_monitor(selector_monitor("pools", 95))["metadata"]["uid"]
    run(drive(c, 96, 125, merge(label(c, "w1", 110), label(c, "w2", 120))))
    row = c.row()
    # The id is over the tag `spec`, the name and the uid: the selector is not part of it.
    assert row["id"] == "r_" + hashlib.sha256(f"spec\x00pools\x00{uid}".encode()).hexdigest()[:12]
    assert (row["origin"], row["phase"], row["started_at"]) == ("user", "Watching", iso(ts(95)))
    assert (row["from_version"], row["to_version"]) == ("1.23.17", "1.23.17")  # as observed: no target
    assert row["cohorts"] == {"upgraded": ["w1", "w2"], "pending": ["cp-1", "w3"]}
    t = lambda i: iso(ts(i))  # noqa: E731
    steps = [(s["kind"], s["node"], s["ts_start"], s["ts_end"]) for s in c.store.rollout_steps(row["id"])]
    assert steps == [("node_upgrade", "w1", t(110), t(110)), ("node_upgrade", "w2", t(120), t(120))]
    status = c.monitors()["pools"]["status"]
    assert status["rolloutId"] == row["id"]
    assert status["cohorts"] == {"upgraded": 2, "pending": 2}
    assert status["currentStep"] == {"node": "w2", "kind": "node_upgrade", "start": t(120)}
    assert [m for m, _, _ in c.fake.requests if m == "POST"] == []  # no monitor of core's own
    # The history keeps the selector's key only (data-formats §5, Labels).
    last = c.core.rollout_history.snapshots()[-1]
    pool = (("example.com/node-pool", "green"),)
    assert {n.name: n.labels for n in last.nodes} == {"cp-1": (), "w1": pool, "w2": pool, "w3": ()}
    c.close()


def test_a_regression_on_a_labelled_node_is_a_tied_cohort_detection_that_raises_the_action(
    tmp_path: Path,
) -> None:
    """S4 on the label path: only w2 degrades after it joined the green pool (no kubelet change)."""
    series = healthy_cluster(220, seed=13)
    series[node("w2", "probe_large_payload_success")][124:] = 0.55  # above the rules threshold (0.5)
    c = Cluster(tmp_path, frame_of(series))
    c.add_monitor(selector_monitor("pools", 95))
    run(drive(c, 96, 140, merge(label(c, "w1", 110), label(c, "w2", 120))))
    row = c.row()
    assert row["action"] in ("investigate", "pause")
    tied = c.store.list_detections(DetectionFilter(rollout_id=row["id"]), limit=200).items
    assert {(d["detector"], d["mode"], d["entity"]) for d in tied} == {("did", "cohort", "w2")}
    upgrade_w2 = next(
        s for s in c.store.rollout_steps(row["id"]) if (s["kind"], s["node"]) == ("node_upgrade", "w2")
    )
    assert upgrade_w2["ts_start"] == iso(ts(120))
    assert {d["step_id"] for d in tied} == {upgrade_w2["id"]}
    assert len(c.of("recommendation.changed")) >= 1
    c.close()


def test_a_selector_rollout_completes_once_every_node_matches_through_the_grace(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    c.add_monitor(selector_monitor("pools", 95))
    labels = merge(*(label(c, name, 100 + k) for k, name in enumerate(NODES)))  # 100 to 103
    run(drive(c, 96, 104, labels))
    assert c.row()["phase"] == "Watching"  # every node matches since 103: inside the grace
    run(drive(c, 105, 106, {}))
    row = c.row()
    assert row["phase"] == "Completed"
    assert row["ended_at"] == iso(ts(105))  # 103 plus endGraceMinutes (2)
    assert row["cohorts"] == {"upgraded": list(NODES), "pending": []}
    assert c.monitors()["pools"]["status"]["phase"] == "Completed"
    assert c.core.detections.report()["rollout"]["watching"] is None
    c.close()


def test_a_node_that_loses_the_label_is_pending_again_in_the_store_and_status(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy())
    c.add_monitor(selector_monitor("pools", 95))
    run(drive(c, 96, 106, merge(label(c, "w1", 100), label(c, "w1", 104, labels={}))))
    row = c.row()
    assert row["cohorts"] == {"upgraded": [], "pending": list(NODES)}
    assert c.monitors()["pools"]["status"]["cohorts"] == {"upgraded": 0, "pending": 4}
    c.close()


def test_a_version_change_during_a_selector_rollout_becomes_its_target(tmp_path: Path) -> None:
    """The observed versions stored in the first windows are not passed back as a target, so a
    kubelet upgrade later in the rollout turns the version rule on: the union of both rules."""
    c = Cluster(tmp_path, healthy())
    c.add_monitor(selector_monitor("pools", 95))
    run(drive(c, 96, 104, label(c, "w1", 100)))
    assert (c.row()["from_version"], c.row()["to_version"]) == ("1.23.17", "1.23.17")
    run(drive(c, 105, 112, upgrade_node(c, "w3", 105)))  # w3's kubelet moves to 1.24 at 107
    row = c.row()
    assert (row["from_version"], row["to_version"]) == ("1.23.17", "1.24")
    assert row["cohorts"] == {"upgraded": ["w1", "w3"], "pending": ["cp-1", "w2"]}
    kinds = {(s["kind"], s["node"]) for s in c.store.rollout_steps(row["id"])}
    assert {("node_upgrade", "w1"), ("node_upgrade", "w3"), ("node_cordon", "w3")} <= kinds
    assert len(c.rows()) == 1
    c.close()


def test_editing_the_selector_keeps_the_rollout_and_applies_from_the_next_window(tmp_path: Path) -> None:
    c = Cluster(tmp_path, healthy(), initial={"w3": {"labels": {"example.com/done": "yes"}}})
    c.add_monitor(selector_monitor("pools", 95))
    run(drive(c, 96, 102, label(c, "w1", 100)))
    first = c.row()
    assert first["cohorts"]["upgraded"] == ["w1"]
    edited = c.monitors()["pools"]
    edited["spec"]["cohorts"]["upgradedSelector"] = {
        "matchExpressions": [{"key": "example.com/done", "operator": "Exists"}]
    }
    c.fake.update(edited)
    c.sync_monitors()
    run(drive(c, 103, 104, {}))
    row = c.row()
    assert row["id"] == first["id"]  # one rollout: the spec's content is not part of the id
    assert row["cohorts"] == {"upgraded": ["w3"], "pending": ["cp-1", "w1", "w2"]}  # w3 labelled before
    steps = {(s["kind"], s["node"]) for s in c.store.rollout_steps(row["id"])}
    assert ("node_upgrade", "w3") not in steps  # core learned the key with w3 already labelled
    c.close()


def test_a_selector_that_does_not_parse_is_ignored_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    c = Cluster(tmp_path, healthy())
    bad = {"matchExpressions": [{"key": "example.com/node-pool", "operator": "Gt", "values": ["1"]}]}
    c.add_monitor(selector_monitor("pools", 95, bad))
    with caplog.at_level(logging.WARNING, logger="kubepulse.service.rollouts"):
        run(drive(c, 96, 104, merge(label(c, "w1", 98), upgrade_node(c, "w2", 100))))
    row = c.row()
    assert row["cohorts"] == {"upgraded": ["w2"], "pending": ["cp-1", "w1", "w3"]}  # versions only
    # As for any monitor without versions: the source observed in the first windows is kept.
    assert (row["from_version"], row["to_version"]) == ("1.23.17", "1.24")
    warnings = [r for r in caplog.records if "upgradedSelector" in r.getMessage()]
    assert len(warnings) == 1
    assert "pools" in warnings[0].getMessage()
    assert "Gt" not in warnings[0].getMessage()  # the monitor's name, never its spec
    assert {n.labels for n in c.core.rollout_history.snapshots()[-1].nodes} == {()}  # no key tracked
    c.close()


def test_a_restart_mid_selector_rollout_keeps_the_label_steps_and_cohorts(tmp_path: Path) -> None:
    """The new process lists the nodes, then the monitor: the labels are backfilled into its fresh
    history (no step for the nodes already green), and the stored label steps are carried."""
    fake = FakeKubeClient(extra_resources=KUBEPULSE_CRDS)
    store = make_store(tmp_path / "store")
    first = Cluster(tmp_path / "a", healthy(), fake=fake, store=store)
    first.add_monitor(selector_monitor("pools", 95))
    run(drive(first, 96, 112, merge(label(first, "w1", 100), label(first, "w2", 105))))
    before = first.row()
    stored = {s["id"] for s in store.rollout_steps(before["id"])}
    assert len(stored) == 2
    first.close()

    clock = Clock()
    clock.now = ts(113)
    green = {"labels": GREEN}
    second = Cluster(
        tmp_path / "b", healthy(), fake=fake, store=store, clock=clock, initial={"w1": green, "w2": green}
    )
    run(drive(second, 113, 122, label(second, "w3", 118)))
    after = second.row()
    assert after["id"] == before["id"]
    assert (after["from_version"], after["to_version"]) == ("1.23.17", "1.23.17")
    assert after["cohorts"] == {"upgraded": ["w1", "w2", "w3"], "pending": ["cp-1"]}
    steps = store.rollout_steps(after["id"])
    assert stored <= {s["id"] for s in steps}
    assert [(s["node"], s["ts_start"]) for s in steps] == [
        ("w1", iso(ts(100))),
        ("w2", iso(ts(105))),
        ("w3", iso(ts(118))),
    ]
    second.close()


# ---------------------------------------------------------------- the event loop


def test_a_slow_rollout_window_never_blocks_the_event_loop(tmp_path: Path) -> None:
    """`/healthz` keeps answering within about 200 ms while the context build takes 1.5 s."""
    objects = [node_obj(name) for name in NODES]
    fake = FakeKubeClient(objects, extra_resources=KUBEPULSE_CRDS)
    store = make_store(tmp_path)
    settings = parse_settings(
        {
            "agent": {"enabled": False},
            # Short windows: the first one runs before the cache has synced and plans nothing.
            "intelligence": {"runtime": {"windowSeconds": 1, "detectors": [{"name": "rules"}]}},
        }
    )
    options = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=None,
        identity="t",
        leader_elect=False,
        informer_kwargs={"retry_failed_seconds": 0.05},
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    core = CoreService(settings, options, fake, store, kb)
    engine = core.detections.engine
    real = engine.build_context
    started, finished = threading.Event(), threading.Event()
    loop_threads: set[str] = set()

    def slow(*args: Any, **kwargs: Any) -> Any:
        loop_threads.add(threading.current_thread().name)
        started.set()
        time.sleep(1.5)
        try:
            return real(*args, **kwargs)
        finally:
            finished.set()

    engine.build_context = slow  # type: ignore[method-assign]
    stalls = count("kubepulse_core_event_loop_stalls_total")
    with TestClient(create_app(core, Authenticator("none"))) as client:
        assert started.wait(30), "the rollout window never started"
        took = []
        for _ in range(8):
            began = time.monotonic()
            assert client.get("/healthz").status_code == 200
            took.append(time.monotonic() - began)
            time.sleep(0.05)
        assert finished.wait(30)
        body = client.get("/readyz").json()
    assert max(took) < 1.0, took
    assert sum(t >= 0.2 for t in took) <= 1, took
    assert len(loop_threads) == 1, loop_threads
    assert next(iter(loop_threads)).startswith("kubepulse-detect")  # the loop's one worker thread
    assert body["checks"]["detectors"]["rollout"]["tracking"] is True
    assert count("kubepulse_core_event_loop_stalls_total") == stalls
    store.close()


def test_monitor_names_follow_the_crd_rules() -> None:
    from kubepulse.runtime.types import RolloutContext

    ctx = RolloutContext(
        rollout_id="r_7d1e0123abcd",
        kind="manual",
        from_version="1.24.16",
        to_version="1.24.17-eks-1",
        started_at="2026-12-11T10:00:00Z",
    )
    name = monitor_name(ctx)
    assert name == "r-2026-12-11-1-24-16-to-1-24-17-eks-1-7d1e"
    assert len(name) <= 63
    long = RolloutContext(
        rollout_id="r_ffff0123abcd",
        kind="manual",
        from_version="1." + "9" * 80,
        to_version="2.0",
        started_at="2026-12-11T10:00:00Z",
    )
    assert len(monitor_name(long)) <= 63
    assert monitor_name(long).endswith("-ffff")

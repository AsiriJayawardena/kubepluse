"""The change-log node history and context builder (review M3) against the snapshot-walking ones
they replaced (`rolloutreference`):

- random snapshot histories (joins, leaves, several nodes changing at once, ties in time, cordons,
  NotReady runs, version and static-pod changes, specs, explicit steps, `now`) give the same
  `RolloutContext` from the snapshot list and from its `NodeTimeline`;
- random cache-event streams (first lists arriving late and interleaved, deletes, touches, pins,
  pruning and the size cap) give the same snapshot list, entry count and drops in the new
  `NodeHistory` as in the old one, and the same context from both;
- the pin's age cap (new): a pin older than `max_pin_seconds` stops holding entries.
"""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Any

import rolloutreference as ref
from kubepulse.runtime.rollout import (
    STEP_ORDER,
    NodeListSnapshot,
    NodeState,
    NodeTimeline,
    RolloutParams,
    RolloutSpec,
    StepEvent,
    build_rollout_context,
)
from kubepulse.service.cache import CacheEvent
from kubepulse.service.crds import GROUP, NODE_FACTS, NODE_REPORTS
from kubepulse.service.rollouts import NodeHistory

T0 = 1_765_800_000.0
VERSIONS = ("v1.23.17", "v1.23.17", "v1.24.0", "v1.24.0", "v1.24.1-eks-1", "", "1.25.0-rc.1", "v1.25.0")
TAGS = ("v1.23.17", "v1.24.0", "latest", "v1.25.0")
COMPONENTS = ("kube-apiserver", "kube-scheduler", "etcd")
GAPS = (0.0, 0.0, 30.0, 60.0, 61.0, 600.0, 1800.0, 3600.0, 4000.0)


# ---------------------------------------------------------------- the builder


def random_state(rng: random.Random, name: str, old: NodeState | None) -> NodeState:
    control_plane = name == "n0"
    images = tuple(
        sorted(
            (c, f"registry.k8s.io/{c}:{rng.choice(TAGS)}") for c in rng.sample(COMPONENTS, rng.randint(0, 3))
        )
    )
    if old is not None and rng.random() < 0.7:  # one field moves, as nodes mostly do
        field = rng.choice(("version", "unschedulable", "ready", "window", "images"))
        if field == "version":
            return replace(old, kubelet_version=rng.choice(VERSIONS))
        if field == "unschedulable":
            return replace(old, unschedulable=not old.unschedulable)
        if field == "ready":
            return replace(old, ready=rng.choice((True, False, None)))
        if field == "window":
            return replace(old, upgrade_window=rng.choice((True, False, None)), upgrade_reasons=("cordoned",))
        return replace(old, static_pod_images=images if control_plane else ())
    return NodeState(
        name=name,
        kubelet_version=rng.choice(VERSIONS),
        unschedulable=rng.random() < 0.3,
        ready=rng.choice((True, True, False, None)),
        control_plane=control_plane,
        upgrade_window=rng.choice((None, None, True, False)),
        static_pod_images=images if control_plane else (),
    )


def random_history(rng: random.Random) -> list[NodeListSnapshot]:
    names = [f"n{i}" for i in range(rng.randint(1, 5))]
    present = {n: random_state(rng, n, None) for n in names if rng.random() < 0.85}
    t = T0
    out = [NodeListSnapshot(t, tuple(present.values()))]
    for _ in range(rng.randint(0, 30)):
        t += rng.choice(GAPS)
        for _ in range(rng.choice((0, 1, 1, 1, 2, 3))):
            name = rng.choice(names)
            if name in present and rng.random() < 0.1:
                del present[name]
            else:
                present[name] = random_state(rng, name, present.get(name))
        nodes = list(present.values())
        rng.shuffle(nodes)
        out.append(NodeListSnapshot(t, tuple(nodes)))
    if rng.random() < 0.3:
        rng.shuffle(out)  # both sort by time, keeping ties in the given order
    return out


def random_inputs(rng: random.Random, history: list[NodeListSnapshot]) -> dict[str, Any]:
    stamps = [s.ts for s in history]
    lo, hi = min(stamps) - 600, max(stamps) + 1200

    def moment() -> float:
        return rng.choice((rng.choice(stamps), float(int(rng.uniform(lo, hi)))))

    spec = None
    if rng.random() < 0.5:
        spec = RolloutSpec(
            name="m",
            created_at=moment(),
            from_version=rng.choice((None, None, "1.23")),
            to_version=rng.choice((None, "1.24", "1.24.1", "1.25", "v1.24.0")),
            rollout_id=rng.choice((None, None, "r_0123456789ab")),
            started_at=rng.choice((None, moment())),
            uid=rng.choice((None, "uid-1")),
        )
    events = []
    for _ in range(rng.choice((0, 0, 1, 2))):
        start = moment()
        events.append(
            StepEvent(
                kind=rng.choice(STEP_ORDER),
                node=rng.choice(("n0", "n1", "n9")),
                ts_start=start,
                ts_end=rng.choice((None, start + rng.choice((0.0, 60.0, 900.0)))),
            )
        )
    return {
        "spec": spec,
        "step_events": events,
        "cluster_api": rng.random() < 0.1,
        "now": rng.choice((None, moment())),
        "params": RolloutParams(end_grace_seconds=rng.choice((0.0, 60.0, 600.0))),
    }


def test_random_histories_give_the_same_context_as_the_snapshot_walk() -> None:
    rng = random.Random(20261218)
    found = 0
    for case in range(3000):
        history = random_history(rng)
        inputs = random_inputs(rng, history)
        expected = ref.build_rollout_context(history, **inputs)
        assert build_rollout_context(history, **inputs) == expected, case
        assert build_rollout_context(NodeTimeline.of(history), **inputs) == expected, case
        found += expected is not None and bool(expected.steps)
    assert found > 500  # the cases do exercise rollouts with steps


def test_a_timeline_stands_for_its_snapshot_list() -> None:
    rng = random.Random(7)
    for _ in range(200):
        history = random_history(rng)
        timeline = NodeTimeline.of(history)
        assert timeline is not None
        ordered = sorted(history, key=lambda s: s.ts)
        rebuilt = timeline.snapshots()
        assert [s.ts for s in rebuilt] == [s.ts for s in ordered]
        for got, want in zip(rebuilt, ordered, strict=True):
            assert got.nodes == tuple(sorted(want.nodes, key=lambda n: n.name))
    assert NodeTimeline.of([]) is None
    assert build_rollout_context([], spec=RolloutSpec(name="m", created_at=T0)) == ref.build_rollout_context(
        [], spec=RolloutSpec(name="m", created_at=T0)
    )
    assert build_rollout_context(None) is None


# ---------------------------------------------------------------- the node history


def node_event(rng: random.Random, name: str, *, initial: bool) -> CacheEvent:
    if rng.random() < 0.08 and not initial:
        obj: dict[str, Any] = {"metadata": {"name": name}}
        return CacheEvent("DELETED", "nodes", name, obj)
    labels = {"node-role.kubernetes.io/control-plane": ""} if name == "n0" else {}
    obj = {
        "metadata": {"name": name, "labels": labels},
        "spec": {"unschedulable": True} if rng.random() < 0.3 else {},
        "status": {
            "nodeInfo": {"kubeletVersion": rng.choice(VERSIONS)},
            "conditions": [{"type": "Ready", "status": rng.choice(("True", "True", "False", "Unknown"))}],
        },
    }
    return CacheEvent("ADDED" if initial else "MODIFIED", "nodes", name, obj, initial=initial)


def report_event(rng: random.Random, name: str, *, initial: bool) -> CacheEvent:
    status: dict[str, Any] = {}
    if rng.random() < 0.7:
        status["upgradeWindow"] = {"active": rng.random() < 0.5, "reasons": rng.choice(([], ["cordoned"]))}
    obj = {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "NodeReport",
        "metadata": {"name": name},
        "status": status,
    }
    kind = "DELETED" if rng.random() < 0.05 and not initial else "MODIFIED"
    return CacheEvent(kind, NODE_REPORTS.name, name, obj, initial=initial)  # type: ignore[arg-type]


def facts_event(rng: random.Random, name: str, *, initial: bool) -> CacheEvent:
    pods = [{"component": c, "image": f"registry.k8s.io/{c}:{rng.choice(TAGS)}"} for c in COMPONENTS[:2]]
    obj = {"apiVersion": f"{GROUP}/v1alpha1", "kind": "NodeFacts", "metadata": {"name": name}}
    obj["status"] = {"static_pods": pods} if rng.random() < 0.8 else {}
    return CacheEvent("MODIFIED", NODE_FACTS.name, name, obj, initial=initial)


def random_stream(rng: random.Random) -> None:
    clock = {"now": T0}
    retention = rng.choice((600.0, 7200.0))
    cap = rng.choice((1, 3, 5, 1000))
    old = ref.OldNodeHistory(clock=lambda: clock["now"], retention_seconds=retention, max_snapshots=cap)
    new = NodeHistory(
        clock=lambda: clock["now"], retention_seconds=retention, max_snapshots=cap, max_pin_seconds=10**9
    )
    names = [f"n{i}" for i in range(rng.randint(1, 4))]
    makers = (node_event, node_event, report_event, facts_event)
    first_lists = rng.randint(0, 8)  # initial events, some of them arriving after later changes
    for step in range(rng.randint(1, 60)):
        clock["now"] += rng.choice((0.0, 0.0, 1.0, 30.0, 60.0, 700.0, 4000.0))
        roll = rng.random()
        if roll < 0.08:
            pin = rng.choice((None, clock["now"] - rng.choice((0.0, 300.0, 3600.0, 10000.0))))
            old.pin(pin)
            new.pin(pin)
        elif roll < 0.15:
            old.touch(clock["now"])
            new.touch(clock["now"])
        else:
            initial = step < first_lists or rng.random() < 0.1
            event = rng.choice(makers)(rng, rng.choice(names), initial=initial)
            old.on_cache_event(event)
            new.on_cache_event(event)
        assert new.snapshots() == old.snapshots(), step
        assert (len(new), new.dropped) == (len(old.snapshots()), old.dropped), step
        assert new.first_ts() == (old.snapshots()[0].ts if old.snapshots() else None)
    now = clock["now"] + 30
    assert build_rollout_context(new.timeline(), now=now) == ref.build_rollout_context(
        old.snapshots(), now=now
    )


def test_random_event_streams_give_the_same_history_as_the_snapshot_list() -> None:
    rng = random.Random(1812)
    for _ in range(600):
        random_stream(rng)


def test_the_pin_holds_entries_back_at_most_max_pin_seconds() -> None:
    clock = {"now": T0}
    history = NodeHistory(clock=lambda: clock["now"], retention_seconds=600, max_pin_seconds=3600)
    history.pin(T0 - 60)  # a rollout that started a minute before the history
    for i in range(1, 200):
        clock["now"] = T0 + 60 * i
        obj = {
            "metadata": {"name": "n0"},
            "spec": {"unschedulable": i % 2 == 1},
            "status": {"nodeInfo": {"kubeletVersion": "v1.23.17"}},
        }
        history.on_cache_event(CacheEvent("MODIFIED", "nodes", "n0", obj))
    first = history.first_ts()
    assert first is not None
    # Without the cap the pin would keep everything since T0; with it, an hour (plus the baseline).
    assert clock["now"] - 3600 - 60 <= first < clock["now"] - 3600
    assert len(history) == 62  # the baseline, then one entry a minute for the last hour, both ends in
    history.pin(None)
    clock["now"] += 60
    history.touch(clock["now"], every=0)
    first = history.first_ts()
    assert first is not None
    assert first >= clock["now"] - 600 - 60

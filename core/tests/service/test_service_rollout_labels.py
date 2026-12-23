"""The node history's label tracking (data-formats §5 "Core's node history", Labels; crds.md "Cohorts
from node labels"): `NodeHistory` keeps per node only the values of the label keys that some
RolloutMonitor's `spec.cohorts.upgradedSelector` names.

- without such a monitor no label is kept and a label change adds no entry;
- a monitor naming a key backfills each node's current value (from `node_labels`) into the baseline
  and every entry, without adding one; later changes of that key are entries, other labels are not;
- a key no monitor names any more is dropped everywhere; a selector that does not parse names none;
- without `node_labels`, a new key's values arrive with each node's next event;
- memory: nodes with 30 labels cost the history what nodes with one cost (tracemalloc bytes);
- the context built from the history uses the labels (an already-labelled node has no step).
"""

from __future__ import annotations

import gc
import tracemalloc
from collections.abc import Mapping
from typing import Any

from kubepulse.runtime.frame import iso
from kubepulse.runtime.rollout import RolloutSpec, build_rollout_context, upgraded_selector
from kubepulse.service.cache import CacheEvent, ClusterCache
from kubepulse.service.crds import GROUP, ROLLOUT_MONITORS
from kubepulse.service.discovery import ApiResource
from kubepulse.service.rollouts import NodeHistory, cache_node_labels, cohort_selector
from runtimesignals import ts

POOL = "example.com/node-pool"
DONE = "example.com/upgraded"
V24 = "v1.24.17"


class Clock:
    def __init__(self) -> None:
        self.now = ts(0)

    def __call__(self) -> float:
        return self.now


def node_obj(name: str, labels: Mapping[str, str] | None = None, *, cordoned: bool = False) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "labels": {"kubernetes.io/hostname": name, **(labels or {})}},
        "spec": {"unschedulable": True} if cordoned else {},
        "status": {
            "nodeInfo": {"kubeletVersion": V24},
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }


def monitor_obj(name: str, selector: Any | None) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if selector is not None:
        spec["cohorts"] = {"upgradedSelector": selector}
    return {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "RolloutMonitor",
        "metadata": {"name": name, "uid": f"uid-{name}"},
        "spec": spec,
    }


def event(resource: str, obj: dict[str, Any], kind: str = "MODIFIED", *, initial: bool = False) -> CacheEvent:
    return CacheEvent(kind, resource, obj["metadata"]["name"], obj, initial=initial)  # type: ignore[arg-type]


class Nodes:
    """Nodes as the cache holds them: `node_labels` reads this, events feed the history."""

    def __init__(self, history: NodeHistory) -> None:
        self.history = history
        self.objects: dict[str, dict[str, Any]] = {}

    def labels(self) -> dict[str, Mapping[str, Any]]:
        return {name: obj["metadata"]["labels"] for name, obj in self.objects.items()}

    def put(self, name: str, labels: Mapping[str, str] | None = None, *, initial: bool = False) -> None:
        obj = node_obj(name, labels)
        self.objects[name] = obj
        self.history.on_cache_event(event("nodes", obj, "ADDED" if initial else "MODIFIED", initial=initial))


def states(history: NodeHistory) -> list[dict[str, tuple[tuple[str, str], ...]]]:
    """Each snapshot's tracked labels by node."""
    return [{n.name: n.labels for n in s.nodes} for s in history.snapshots()]


def watch(history: NodeHistory, name: str, selector: Any | None, kind: str = "MODIFIED") -> None:
    history.on_cache_event(event(ROLLOUT_MONITORS.name, monitor_obj(name, selector), kind))


def test_without_a_selector_no_label_is_kept_and_a_label_change_adds_no_entry() -> None:
    clock = Clock()
    history = NodeHistory(clock=clock)
    nodes = Nodes(history)
    nodes.history.node_labels = nodes.labels
    for name in ("w1", "w2"):
        nodes.put(name, {POOL: "blue"}, initial=True)
    watch(history, "plain", None)  # a monitor without a selector names no key
    clock.now = ts(5)
    nodes.put("w1", {POOL: "green"})
    assert len(history) == 1
    assert states(history) == [{"w1": (), "w2": ()}]


def test_a_selector_backfills_its_key_without_an_entry_and_then_tracks_only_that_key() -> None:
    clock = Clock()
    history = NodeHistory(clock=clock)
    nodes = Nodes(history)
    history.node_labels = nodes.labels
    nodes.put("w1", {POOL: "green", "team": "a"}, initial=True)
    nodes.put("w2", {POOL: "blue", "team": "a"}, initial=True)
    nodes.put("w3", {"team": "b"}, initial=True)
    clock.now = ts(3)
    nodes.history.on_cache_event(event("nodes", node_obj("w3", {"team": "b"}, cordoned=True)))
    assert len(history) == 2

    clock.now = ts(5)
    watch(history, "pools", {"matchLabels": {POOL: "green"}}, "ADDED")
    assert len(history) == 2  # no entry: the current values stand for the whole history
    green, blue = ((POOL, "green"),), ((POOL, "blue"),)
    assert states(history) == [{"w1": green, "w2": blue, "w3": ()}] * 2

    clock.now = ts(7)
    nodes.put("w2", {POOL: "blue", "team": "c"})  # an untracked label: no entry
    assert len(history) == 2
    nodes.put("w2", {POOL: "green", "team": "c"})  # the tracked key: an entry
    assert len(history) == 3
    assert states(history)[-1] == {"w1": green, "w2": green, "w3": ()}

    # The context: w1 matched before core knew the key, so it has no step; w2 has one at ts(7).
    selector = cohort_selector(monitor_obj("pools", {"matchLabels": {POOL: "green"}}))
    spec = RolloutSpec(name="pools", created_at=ts(1), uid="u", upgraded_selector=selector)
    ctx = build_rollout_context(history.timeline(), spec=spec, now=ts(8))
    assert ctx is not None
    assert dict(ctx.cohorts) == {"upgraded": ("w1", "w2"), "pending": ("w3",)}
    assert [(s.kind, s.node, s.ts_start) for s in ctx.steps if s.kind == "node_upgrade"] == [
        ("node_upgrade", "w2", iso(ts(7)))
    ]


def test_keys_follow_every_monitor_and_a_key_no_longer_named_is_dropped_everywhere() -> None:
    clock = Clock()
    history = NodeHistory(clock=clock)
    nodes = Nodes(history)
    history.node_labels = nodes.labels
    nodes.put("w1", {POOL: "green", DONE: "true"}, initial=True)
    watch(history, "pools", {"matchLabels": {POOL: "green"}}, "ADDED")
    watch(history, "done", {"matchExpressions": [{"key": DONE, "operator": "Exists"}]}, "ADDED")
    clock.now = ts(2)
    nodes.put("w1", {POOL: "blue", DONE: "true"})
    assert states(history) == [  # sorted by key
        {"w1": ((POOL, "green"), (DONE, "true"))},
        {"w1": ((POOL, "blue"), (DONE, "true"))},
    ]
    watch(history, "pools", None, "DELETED")
    assert states(history) == [{"w1": ((DONE, "true"),)}] * 2  # the pool key is gone from both
    clock.now = ts(4)
    nodes.put("w1", {POOL: "green", DONE: "true"})
    assert len(history) == 2  # the pool key is no longer tracked
    watch(history, "done", {"matchExpressions": [{"key": DONE, "operator": "Gt", "values": ["1"]}]})
    assert states(history) == [{"w1": ()}] * 2  # a selector that does not parse names no key


def test_without_node_labels_a_new_key_arrives_with_each_node_s_next_event() -> None:
    clock = Clock()
    history = NodeHistory(clock=clock)  # no cache to read the current labels from
    nodes = Nodes(history)
    nodes.put("w1", {POOL: "green"}, initial=True)
    nodes.put("w2", {POOL: "green"}, initial=True)
    watch(history, "pools", {"matchLabels": {POOL: "green"}}, "ADDED")
    assert states(history) == [{"w1": (), "w2": ()}]
    clock.now = ts(3)
    nodes.put("w1", {POOL: "green"})
    assert states(history)[-1] == {"w1": ((POOL, "green"),), "w2": ()}


def test_core_reads_the_current_labels_from_its_cache() -> None:
    cache = ClusterCache()
    cache.register(ApiResource("", "v1", "nodes", "Node", False, frozenset({"list", "watch"})))
    cache.discovered = True
    history = NodeHistory(clock=Clock(), node_labels=lambda: cache_node_labels(cache))
    cache.add_listener(history.on_cache_event)
    cache.register(ROLLOUT_MONITORS)
    cache.replace("nodes", [node_obj("w1", {POOL: "green"}), node_obj("w2")])
    cache.replace(ROLLOUT_MONITORS.name, [monitor_obj("pools", {"matchLabels": {POOL: "green"}})])
    assert states(history) == [{"w1": ((POOL, "green"),), "w2": ()}]
    assert cache_node_labels(cache)["w1"][POOL] == "green"


def held_by_history(extra_labels: int, n: int = 500) -> int:
    """Bytes the history holds after a first list and one tracked change per node, for nodes that
    carry `extra_labels` labels besides the selector's key (the test keeps no node object)."""
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        clock = Clock()
        history = NodeHistory(clock=clock)
        watch(history, "pools", {"matchLabels": {POOL: "green"}}, "ADDED")

        def obj(i: int, value: str) -> dict[str, Any]:
            noise = {f"example.com/label-{j:02d}": f"value-{i:05d}-{j:02d}-pad" for j in range(extra_labels)}
            return node_obj(f"node-{i:05d}", {POOL: value, **noise})

        for i in range(n):
            history.on_cache_event(event("nodes", obj(i, "blue"), "ADDED", initial=True))
        clock.now = ts(1)
        for i in range(n):
            history.on_cache_event(event("nodes", obj(i, "green")))
        gc.collect()
        held = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert len(history) == 1 + n
    assert {pairs for s in history.snapshots() for n_ in s.nodes for pairs in [n_.labels]} == {
        ((POOL, "blue"),),
        ((POOL, "green"),),
    }
    return held


def test_nodes_with_many_labels_cost_the_history_what_nodes_with_one_label_cost() -> None:
    few, many = held_by_history(0), held_by_history(30)
    # Keeping every label would add about 30 x 500 x 150 bytes (2 MB); the history keeps the key only.
    assert many - few < 150_000, (few, many)


def test_upgraded_selector_and_cohort_selector_agree() -> None:
    raw = {"matchExpressions": [{"key": POOL, "operator": "In", "values": ["green"]}]}
    assert cohort_selector(monitor_obj("m", raw)) == upgraded_selector(raw)
    assert cohort_selector(monitor_obj("m", None)) is None
    assert cohort_selector({"spec": {"cohorts": "green"}}) is None  # malformed: treated as absent
    assert cohort_selector(None) is None

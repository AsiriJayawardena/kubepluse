"""Scale of the node history and the rollout context (review M3): 2,000 nodes, 6 tracked transitions
each (cordon, upgrade window on, NotReady, new version and Ready, uncordon, window off).

Measured on the development laptop (Windows, Python 3.12), before and after the change log:

| | before (one full snapshot per change) | after (baseline + one entry per change) |
|---|---|---|
| history entries | 12,001 snapshots | 12,001 entries |
| memory held by the history | 196 MB (50 MB at 1,000 nodes) | 4.3 MB (2.2 MB at 1,000; 10.7 MB at 5,000) |
| first list of 2,000 nodes | 0.45 s (a sort per event) | 0.07 s |
| 12,000 transitions | 7.7 s | 0.4 to 0.5 s |
| one context build | 0.8 s at 100 nodes, 6.4 s at 200, 26.5 s at 300 (cubic) | 0.5 to 0.7 s (1 s at 5,000) |

The bounds below leave several times that room for slower machines. The old code fails both tests
(its transitions took 5 to 8 s and it held 196 MB); its context build at this size would take hours.
"""

from __future__ import annotations

import gc
import time
import tracemalloc
from typing import Any

import pytest

from kubepulse.runtime.rollout import RolloutSpec, build_rollout_context
from kubepulse.service.cache import CacheEvent
from kubepulse.service.crds import NODE_REPORTS
from kubepulse.service.rollouts import NodeHistory

pytestmark = pytest.mark.slow  # scale tests: quick runs (`-m "not slow"`) skip them

NODES = 2000
T0 = 1_765_800_000.0
OLD, NEW = "v1.23.17", "v1.24.0"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


def node(name: str, version: str = OLD, *, cordoned: bool = False, ready: bool = True) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "labels": {"kubernetes.io/hostname": name}},
        "spec": {"unschedulable": True} if cordoned else {},
        "status": {
            "nodeInfo": {"kubeletVersion": version},
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
        },
    }


def report(name: str, active: bool) -> dict[str, Any]:
    return {
        "metadata": {"name": name},
        "status": {"upgradeWindow": {"active": active, "reasons": ["cordoned"] if active else []}},
    }


def event(resource: str, obj: dict[str, Any], *, initial: bool = False) -> CacheEvent:
    kind = "ADDED" if initial else "MODIFIED"
    return CacheEvent(kind, resource, obj["metadata"]["name"], obj, initial=initial)  # type: ignore[arg-type]


def feed(clock: Clock) -> tuple[NodeHistory, float, float]:
    """(history, seconds for the first list, seconds for the transitions)."""
    history = NodeHistory(clock=clock)
    names = [f"node-{i:05d}" for i in range(NODES)]
    started = time.perf_counter()
    for name in names:
        history.on_cache_event(event("nodes", node(name), initial=True))
    first_list = time.perf_counter() - started
    assert len(history) == 1  # one baseline, built once
    history.pin(T0 - 3600)
    started = time.perf_counter()
    for i, name in enumerate(names):
        steps = (
            ("nodes", node(name, cordoned=True)),
            (NODE_REPORTS.name, report(name, True)),
            ("nodes", node(name, cordoned=True, ready=False)),
            ("nodes", node(name, NEW, cordoned=True)),
            ("nodes", node(name, NEW)),
            (NODE_REPORTS.name, report(name, False)),
        )
        for j, (resource, obj) in enumerate(steps):
            clock.now = T0 + 60 + 3 * i + 0.5 * j  # 100 minutes in all: inside the 2-hour history
            history.on_cache_event(event(resource, obj))
    return history, first_list, time.perf_counter() - started


def test_two_thousand_nodes_six_transitions_each_stay_small_and_fast() -> None:
    clock = Clock()
    history, first_list, transitions = feed(clock)
    assert len(history) == 1 + 6 * NODES
    assert history.dropped == 0
    assert first_list < 2.0, first_list
    assert transitions < 4.0, transitions

    now = clock.now + 30
    started = time.perf_counter()
    auto = build_rollout_context(history.timeline(), now=now)
    auto_seconds = time.perf_counter() - started
    started = time.perf_counter()
    spec = RolloutSpec(name="m", created_at=T0 + 30, to_version="1.24")
    watched = build_rollout_context(history.timeline(), spec=spec, now=now)
    spec_seconds = time.perf_counter() - started
    assert auto_seconds < 6.0, auto_seconds
    assert spec_seconds < 6.0, spec_seconds

    assert auto is not None
    assert watched is not None
    for ctx in (auto, watched):
        assert len(ctx.steps) == 4 * NODES  # cordon, drain, upgrade, uncordon per node
        assert len(ctx.cohorts["upgraded"]) == NODES
        assert ctx.cohorts["pending"] == ()
        assert ctx.ended_at is None  # the last upgrade window closed 30 s ago: inside the end grace
    assert (auto.from_version, auto.to_version, auto.kind) == ("1.23", "1.24", "manual")
    assert auto.started_at == "2025-12-15T12:01:00Z"  # the first cordon (T0 + 60), not the version change


def test_two_thousand_nodes_six_transitions_each_hold_little_memory() -> None:
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        history, _, _ = feed(Clock())
        gc.collect()
        held = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert len(history) == 1 + 6 * NODES
    assert held < 25e6, f"{held / 1e6:.1f} MB"  # 4.3 MB measured; the snapshot list held 196 MB

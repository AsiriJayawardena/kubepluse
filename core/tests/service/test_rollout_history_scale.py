"""Scale of the node history and the rollout context (review M3): up to 2,000 nodes, 6 tracked
transitions each (cordon, upgrade window on, NotReady, new version and Ready, uncordon, window off).

Measured on the development laptop (Windows, Python 3.12), before and after the change log:

| | before (one full snapshot per change) | after (baseline + one entry per change) |
|---|---|---|
| history entries | 12,001 snapshots | 12,001 entries |
| memory held by the history | 196 MB (50 MB at 1,000 nodes) | 4.3 MB (2.2 MB at 1,000; 10.7 MB at 5,000) |
| first list of 2,000 nodes | 0.45 s (a sort per event) | 0.07 s |
| 12,000 transitions | 7.7 s | 0.4 to 0.5 s |
| one context build | 0.8 s at 100 nodes, 6.4 s at 200, 26.5 s at 300 (cubic) | 0.5 to 0.7 s (1 s at 5,000) |

The tests do not time anything (review 2026-12-18, m7: wall-clock bounds fail on a busy machine and
pass a slow algorithm on a fast one). They count operations instead: the Python function calls made
while feeding the history and building the context, at 500 and at 2,000 nodes. Linear work grows
about 4x between the two; the old per-event sort and the cubic build grow 16x and more. Memory is
measured with `tracemalloc`, which counts bytes, not time.
"""

from __future__ import annotations

import gc
import sys
import tracemalloc
from collections.abc import Callable
from types import FrameType
from typing import Any

import pytest

from kubepulse.runtime.rollout import RolloutSpec, build_rollout_context
from kubepulse.service.cache import CacheEvent
from kubepulse.service.crds import NODE_REPORTS
from kubepulse.service.rollouts import NodeHistory

pytestmark = pytest.mark.slow  # scale tests: quick runs (`-m "not slow"`) skip them

NODES = 2000
SMALL = 500
GROWTH = NODES / SMALL  # 4: what linear work grows by
MAX_GROWTH = 1.5 * GROWTH  # 6: room for logarithmic terms; quadratic work grows 16x
T0 = 1_765_800_000.0
OLD, NEW = "v1.23.17", "v1.24.0"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


def counted[T](fn: Callable[[], T]) -> tuple[T, int]:
    """`fn()` and the number of Python function calls it made (this thread; deterministic)."""
    calls = 0

    def profile(frame: FrameType, event: str, arg: Any) -> None:
        nonlocal calls
        if event == "call":
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profile)
    try:
        result = fn()
    finally:
        sys.setprofile(previous)
    return result, calls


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


def first_list(history: NodeHistory, names: list[str]) -> None:
    for name in names:
        history.on_cache_event(event("nodes", node(name), initial=True))


def transitions(history: NodeHistory, clock: Clock, names: list[str]) -> None:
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
            clock.now = T0 + 60 + 3 * i + 0.5 * j  # 100 minutes at 2,000 nodes: inside the 2-hour history
            history.on_cache_event(event(resource, obj))


class Run:
    """One history fed with `n` nodes, with the calls each phase made."""

    def __init__(self, n: int, *, count: bool, contexts: bool = True) -> None:
        self.clock = Clock()
        self.history = NodeHistory(clock=self.clock)
        names = [f"node-{i:05d}" for i in range(n)]
        measure = counted if count else (lambda fn: (fn(), 0))
        _, self.first_list = measure(lambda: first_list(self.history, names))
        assert len(self.history) == 1  # one baseline, built once
        self.history.pin(T0 - 3600)
        _, self.transitions = measure(lambda: transitions(self.history, self.clock, names))
        self.now = self.clock.now + 30
        if not contexts:
            return
        spec = RolloutSpec(name="m", created_at=T0 + 30, to_version="1.24")
        self.auto, self.auto_calls = measure(
            lambda: build_rollout_context(self.history.timeline(), now=self.now)
        )
        self.watched, self.spec_calls = measure(
            lambda: build_rollout_context(self.history.timeline(), spec=spec, now=self.now)
        )


@pytest.fixture(scope="module")
def runs() -> tuple[Run, Run]:
    return Run(SMALL, count=True), Run(NODES, count=True)


def test_two_thousand_nodes_six_transitions_each_give_the_right_context(runs: tuple[Run, Run]) -> None:
    big = runs[1]
    assert len(big.history) == 1 + 6 * NODES
    assert big.history.dropped == 0
    assert big.auto is not None
    assert big.watched is not None
    for ctx in (big.auto, big.watched):
        assert len(ctx.steps) == 4 * NODES  # cordon, drain, upgrade, uncordon per node
        assert len(ctx.cohorts["upgraded"]) == NODES
        assert ctx.cohorts["pending"] == ()
        assert ctx.ended_at is None  # the last upgrade window closed 30 s ago: inside the end grace
    assert (big.auto.from_version, big.auto.to_version, big.auto.kind) == ("1.23", "1.24", "manual")
    assert big.auto.started_at == "2025-12-15T12:01:00Z"  # the first cordon (T0 + 60), not the version change


@pytest.mark.parametrize("phase", ["first_list", "transitions", "auto_calls", "spec_calls"])
def test_the_work_grows_linearly_with_the_nodes(runs: tuple[Run, Run], phase: str) -> None:
    small, big = runs
    a, b = getattr(small, phase), getattr(big, phase)
    assert a > 0
    growth = b / a
    assert growth < MAX_GROWTH, f"{phase}: {a} calls at {SMALL} nodes, {b} at {NODES} ({growth:.1f}x)"


def test_the_work_per_change_stays_small(runs: tuple[Run, Run]) -> None:
    """Absolute bounds with about 4x room: 22 calls per first-list event, 22 per transition and 15 per
    change for each context build were measured (at both sizes); the old code's per-event sort and
    cubic build made thousands per event at this size."""
    big = runs[1]
    changes = 6 * NODES
    assert big.first_list < 100 * NODES, big.first_list
    assert big.transitions < 100 * changes, big.transitions
    assert big.auto_calls < 60 * changes, big.auto_calls
    assert big.spec_calls < 60 * changes, big.spec_calls


def test_two_thousand_nodes_six_transitions_each_hold_little_memory() -> None:
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        held_by = Run(NODES, count=False, contexts=False).history
        gc.collect()
        held = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert len(held_by) == 1 + 6 * NODES
    assert held < 25e6, f"{held / 1e6:.1f} MB"  # 4.3 MB measured; the snapshot list held 196 MB

"""The rollout-context builder and the node history as they were before the history became a change
log (2026-12-18, review M3), kept as test oracles: they hold and walk every snapshot x every node, so
they are only fit for small histories. `test_runtime_rollout_equivalence.py` checks that the new
`build_rollout_context` and `NodeHistory` give the same results on random histories and event
streams. The helpers that did not change are imported from their modules.
"""

from __future__ import annotations

import threading
from collections import Counter, deque
from collections.abc import Callable, Iterable, Sequence

from kubepulse.runtime.frame import iso
from kubepulse.runtime.rollout import (
    MAX_RETRO_SECONDS,
    NodeListSnapshot,
    NodeState,
    RolloutParams,
    RolloutSpec,
    StepEvent,
    _display,
    _kind,
    _NodeSteps,
    _rollout_id,
    _static_tags,
    _Step,
    _to_steps,
    _Trigger,
    _version_key,
    epoch,
    parse_version,
    version_identity,
    version_matches,
    version_precedence,
)
from kubepulse.runtime.types import RolloutContext
from kubepulse.service.cache import CacheEvent
from kubepulse.service.crds import NODE_FACTS, NODE_REPORTS
from kubepulse.service.rollouts import NODES, _node_fields, _report_fields, _static_images


class OldNodeHistory:
    """The node history before M3: one full snapshot per tracked change (no pin age cap)."""

    def __init__(self, *, clock: Callable[[], float], retention_seconds: float, max_snapshots: int) -> None:
        self.clock = clock
        self.retention_seconds = retention_seconds
        self.max_snapshots = max_snapshots
        self.dropped = 0
        self._lock = threading.Lock()
        self._nodes: dict[str, tuple[str, bool, bool | None, bool]] = {}
        self._reports: dict[str, tuple[bool | None, tuple[str, ...]]] = {}
        self._facts: dict[str, tuple[tuple[str, str], ...]] = {}
        self._states: dict[str, NodeState] = {}
        self._snapshots: deque[NodeListSnapshot] = deque()
        self._assembling = False
        self._pin: float | None = None

    def on_cache_event(self, event: CacheEvent) -> None:
        resource = event.resource
        if resource not in (NODES, NODE_REPORTS.name, NODE_FACTS.name):
            return
        name = event.obj["metadata"]["name"]
        deleted = event.type == "DELETED"
        with self._lock:
            if resource == NODES:
                if deleted:
                    self._nodes.pop(name, None)
                else:
                    self._nodes[name] = _node_fields(event.obj)
            elif resource == NODE_REPORTS.name:
                if deleted:
                    self._reports.pop(name, None)
                else:
                    self._reports[name] = _report_fields(event.obj)
            elif deleted:
                self._facts.pop(name, None)
            else:
                self._facts[name] = _static_images(event.obj)
            state = self._state_of(name)
            if state == self._states.get(name):
                return
            if state is None:
                del self._states[name]
            else:
                self._states[name] = state
            self._record(self.clock(), assembling=event.initial)

    def _state_of(self, name: str) -> NodeState | None:
        node = self._nodes.get(name)
        if node is None:
            return None
        version, unschedulable, ready, control_plane = node
        window, reasons = self._reports.get(name, (None, ()))
        return NodeState(
            name=name,
            kubelet_version=version,
            unschedulable=unschedulable,
            ready=ready,
            control_plane=control_plane,
            upgrade_window=window,
            upgrade_reasons=reasons,
            static_pod_images=self._facts.get(name, ()),
        )

    def _record(self, ts: float, *, assembling: bool) -> None:
        snapshot = NodeListSnapshot(ts, tuple(self._states[k] for k in sorted(self._states)))
        if assembling and self._assembling and self._snapshots:
            self._snapshots[-1] = snapshot
        else:
            self._snapshots.append(snapshot)
        self._assembling = assembling
        self._prune(ts)

    def _prune(self, now: float) -> None:
        keep_from = now - self.retention_seconds
        if self._pin is not None:
            keep_from = min(keep_from, self._pin)
        snapshots = self._snapshots
        while len(snapshots) >= 2 and snapshots[1].ts < keep_from:
            snapshots.popleft()
        while len(snapshots) > self.max_snapshots:
            snapshots.popleft()
            self.dropped += 1

    def pin(self, since: float | None) -> None:
        with self._lock:
            self._pin = since

    def touch(self, now: float, *, every: float = 300.0) -> None:
        with self._lock:
            if self._snapshots and now - self._snapshots[-1].ts >= every:
                self._record(now, assembling=False)

    def snapshots(self) -> list[NodeListSnapshot]:
        with self._lock:
            return list(self._snapshots)


def _identities(snapshot: NodeListSnapshot) -> dict[str, str]:
    out = {}
    for state in snapshot.nodes:
        identity = version_identity(state.kubelet_version)
        if identity:
            out[state.name] = identity
    return out


def _most_common(identities: Iterable[str]) -> str:
    counts = Counter(identities)
    if not counts:
        return ""
    return min(counts, key=lambda v: (-counts[v], _version_key(v)))


def _by_name(snapshot: NodeListSnapshot) -> dict[str, NodeState]:
    return {state.name: state for state in snapshot.nodes}


def _find_trigger(snapshots: Sequence[NodeListSnapshot], first: int) -> _Trigger | None:
    for k in range(max(first, 1), len(snapshots)):
        prev, cur = snapshots[k - 1], snapshots[k]
        before, after = _identities(prev), _identities(cur)
        present = _by_name(prev)
        highest = max((version_precedence(v) for v in before.values()), default=None)
        candidates: list[str] = []
        movers: list[str] = []
        for name, identity in after.items():
            if name in before and before[name] != identity:
                candidates.append(identity)
                movers.append(name)
            elif name not in present and highest is not None and version_precedence(identity) > highest:
                candidates.append(identity)
        current = _by_name(cur)
        for name, state in current.items():
            old = present.get(name)
            if old is None or not state.control_plane:
                continue
            old_tags, new_tags = _static_tags(old), _static_tags(state)
            for component, tag in new_tags.items():
                if component in old_tags and old_tags[component] != tag and parse_version(tag) is not None:
                    candidates.append(tag)
                    movers.append(name)
        from_identity = _most_common(before.values())
        if not candidates:
            continue
        to_identity = max(candidates, key=_version_key)
        if to_identity == from_identity:
            continue
        started = cur.ts
        for name in sorted(set(movers)):
            started = min(started, _retro_start(snapshots, k, name))
        return _Trigger(k, started, from_identity, to_identity)
    return None


def _retro_start(snapshots: Sequence[NodeListSnapshot], k: int, name: str) -> float:
    started = snapshots[k].ts
    for j in range(k - 1, -1, -1):
        state = _by_name(snapshots[j]).get(name)
        if state is None or not (state.unschedulable or state.ready is False):
            break
        if snapshots[k].ts - snapshots[j].ts > MAX_RETRO_SECONDS:
            break
        started = snapshots[j].ts
    return started


def _settled(snapshot: NodeListSnapshot, to_version: str) -> bool:
    return bool(snapshot.nodes) and all(
        version_matches(n.kubelet_version, to_version)
        and not n.unschedulable
        and n.ready is not False
        and n.upgrade_window is not True
        for n in snapshot.nodes
    )


def _find_end(
    snapshots: Sequence[NodeListSnapshot], start: int, to_version: str, now: float, grace: float
) -> tuple[float | None, int]:
    if not to_version:
        return None, len(snapshots)
    done: float | None = None
    for k in range(start, len(snapshots)):
        ts = snapshots[k].ts
        if done is not None and ts >= done + grace:
            return done + grace, k
        if not _settled(snapshots[k], to_version):
            done = None
        elif done is None:
            done = ts
    if done is not None and now >= done + grace:
        return done + grace, len(snapshots)
    return None, len(snapshots)


def _derive_steps(snapshots: Sequence[NodeListSnapshot], start: float, end: float) -> list[_Step]:
    reference = None
    for snapshot in snapshots:
        if snapshot.ts < start:
            reference = snapshot
    inside = [s for s in snapshots if start <= s.ts <= end]
    names = sorted({n.name for s in ([reference] if reference else []) + inside for n in s.nodes})
    steps: list[_Step] = []
    for name in names:
        machine = _NodeSteps(name)
        prev = _by_name(reference).get(name) if reference is not None else None
        known = reference is not None
        notready_since: float | None = None
        for snapshot in inside:
            ts = snapshot.ts
            cur = _by_name(snapshot).get(name)
            if cur is None:
                if prev is not None:
                    machine.removed(ts)
                prev, known, notready_since = None, True, None
                continue
            if prev is None:
                if known:
                    machine.joined(ts, cur.ready)
                prev, known = cur, True
                notready_since = ts if cur.ready is False else None
                continue
            old_tags, new_tags = dict(prev.static_pod_images), dict(cur.static_pod_images)
            if cur.control_plane and any(
                c in old_tags and old_tags[c] != image for c, image in new_tags.items()
            ):
                machine.static_change(ts)
            if cur.unschedulable and not prev.unschedulable:
                machine.cordon(ts)
            if cur.ready is False and prev.ready is not False:
                notready_since = ts
                if cur.unschedulable:
                    machine.upgrade_start(ts)
            old_version = version_identity(prev.kubelet_version)
            new_version = version_identity(cur.kubelet_version)
            if old_version and new_version and old_version != new_version:
                ongoing = prev.ready is False and notready_since is not None
                machine.upgrade_start(notready_since if ongoing and notready_since is not None else ts)
                if cur.ready is not False:
                    machine.upgrade_end(ts)
            if prev.ready is False and cur.ready is not False:
                machine.ready(ts)
                notready_since = None
            if prev.unschedulable and not cur.unschedulable:
                machine.uncordon(ts)
            prev = cur
        steps.extend(machine.out)
    return steps


def build_rollout_context(
    history: Iterable[NodeListSnapshot],
    *,
    spec: RolloutSpec | None = None,
    step_events: Iterable[StepEvent] = (),
    cluster_api: bool = False,
    now: float | None = None,
    params: RolloutParams | None = None,
) -> RolloutContext | None:
    params = params or RolloutParams()
    snapshots = sorted(history, key=lambda s: s.ts)
    if now is None:
        now = snapshots[-1].ts if snapshots else (spec.created_at if spec is not None else None)
    if now is None:
        return None
    snapshots = [s for s in snapshots if s.ts <= now]
    events = sorted((e for e in step_events if e.ts_start <= now), key=lambda e: (e.ts_start, e.kind, e.node))

    if spec is not None:
        started_at = spec.started_at if spec.started_at is not None else spec.created_at
        first = next((k for k, s in enumerate(snapshots) if s.ts > started_at), len(snapshots))
        trigger = _find_trigger(snapshots, first)
        at_start = [s for s in snapshots if s.ts <= started_at]
        base = at_start[-1] if at_start else (snapshots[0] if snapshots else None)
        from_id = (
            trigger.from_identity
            if trigger is not None
            else _most_common(_identities(base).values())
            if base is not None
            else ""
        )
        to_id = version_identity(spec.to_version) or (trigger.to_identity if trigger is not None else "")
        from_display, to_display = _display(from_id, to_id) if to_id else (from_id, "")
        from_version = spec.from_version or from_display
        to_version = spec.to_version or to_display
        start_index = next((k for k, s in enumerate(snapshots) if s.ts >= started_at), len(snapshots))
        ended_at, _ = _find_end(snapshots, start_index, to_version, now, params.end_grace_seconds)
    else:
        found: tuple[_Trigger, float | None] | None = None
        search = 1
        while True:
            trigger = _find_trigger(snapshots, search)
            if trigger is None:
                break
            from_version, to_version = _display(trigger.from_identity, trigger.to_identity)
            ended_at, search = _find_end(snapshots, trigger.index, to_version, now, params.end_grace_seconds)
            found = (trigger, ended_at)
            if ended_at is None or search >= len(snapshots):
                break
        if found is None:
            return None
        trigger, ended_at = found
        started_at = trigger.started_at
        from_version, to_version = _display(trigger.from_identity, trigger.to_identity)

    end = epoch(iso(ended_at)) if ended_at is not None else now
    derived = _derive_steps(snapshots, started_at, end)
    explicit = [_Step(e.kind, e.node, e.ts_start, e.ts_end) for e in events if e.ts_start <= end]
    steps = _to_steps([*derived, *explicit])

    latest = snapshots[-1] if snapshots else None
    current = sorted(n.name for n in latest.nodes) if latest is not None else []
    versions = {n.name: n.kubelet_version for n in latest.nodes} if latest is not None else {}
    replayed = {
        e.node
        for e in events
        if e.kind in ("node_upgrade", "node_replace") and e.ts_end is not None and e.ts_end <= now
    }
    upgraded = [n for n in current if version_matches(versions[n], to_version) or n in replayed]
    upgraded += sorted(replayed - set(current)) if latest is None else []
    pending = [n for n in current if n not in upgraded]

    kind = spec.kind if spec is not None and spec.kind is not None else _kind(steps, cluster_api=cluster_api)
    return RolloutContext(
        rollout_id=_rollout_id(spec, started_at),
        kind=kind,
        from_version=from_version,
        to_version=to_version,
        started_at=iso(started_at),
        ended_at=iso(ended_at) if ended_at is not None else None,
        steps=steps,
        cohorts={"upgraded": tuple(upgraded), "pending": tuple(pending)},
    )

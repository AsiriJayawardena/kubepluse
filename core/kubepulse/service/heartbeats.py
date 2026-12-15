"""Agent heartbeats: Leases `kubepulse-agent-<node>` in `kubepulse-agent` (crds.md, "Heartbeat").

A node is **silent** when its Lease was last renewed more than 3 x `agent.heartbeatSeconds` ago,
**reporting** when it was renewed more recently, and **missing** when it has no Lease (no agent
on it yet, or `agent.enabled: false`). Only the renew time is kept from each Lease.

Leases are excluded from the generic informers (data-formats §1), so a dedicated informer over the
agent namespace feeds this tracker.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from kubepulse.service.crds import AGENT_LEASE_PREFIX

AgentState = Literal["reporting", "silent", "missing"]
SILENT_FACTOR = 3


def parse_time(value: object) -> float | None:
    """RFC 3339 (Kubernetes Time or MicroTime) to a POSIX timestamp."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


@dataclass(frozen=True)
class AgentStatus:
    node: str
    state: AgentState
    renewed_at: float | None
    age_seconds: float | None


@dataclass(frozen=True)
class Transition:
    node: str
    state: AgentState
    previous: AgentState
    age_seconds: float | None


class _LeaseStage:
    """Pages of a Lease list, reduced to renew times as they arrive."""

    def __init__(self, tracker: HeartbeatTracker) -> None:
        self._tracker = tracker
        self._fresh: dict[str, float] = {}

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        for raw in raw_objects:
            entry = HeartbeatTracker._entry(raw)
            if entry is not None and entry[1] is not None:
                self._fresh[entry[0]] = entry[1]

    def commit(self) -> None:
        self._tracker._swap(self._fresh)


class HeartbeatTracker:
    """Informer sink for agent Leases, plus silent/recovered transitions."""

    def __init__(self, heartbeat_seconds: int, *, clock: Callable[[], float] = time.time) -> None:
        self.threshold = SILENT_FACTOR * heartbeat_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._renewed: dict[str, float] = {}
        self._last_state: dict[str, AgentState] = {}
        self.failure: str | None = None
        self.listed = False

    # ------------------------------------------------------------ InformerSink

    @staticmethod
    def _entry(raw: Mapping[str, Any]) -> tuple[str, float | None] | None:
        metadata = raw.get("metadata")
        name = metadata.get("name") if isinstance(metadata, Mapping) else None
        if not isinstance(name, str) or not name.startswith(AGENT_LEASE_PREFIX):
            return None
        spec = raw.get("spec")
        spec = spec if isinstance(spec, Mapping) else {}
        renewed = parse_time(spec.get("renewTime")) or parse_time(spec.get("acquireTime"))
        return name[len(AGENT_LEASE_PREFIX) :], renewed

    def begin_replace(self, name: str) -> _LeaseStage:
        return _LeaseStage(self)

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        stage = self.begin_replace(name)
        stage.add_page(raw_objects)
        stage.commit()

    def _swap(self, fresh: dict[str, float]) -> None:
        with self._lock:
            self._renewed = fresh
            self.listed = True
            self.failure = None

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:
        entry = self._entry(raw)
        if entry is None:
            return
        node, renewed = entry
        with self._lock:
            if event_type == "DELETED":
                self._renewed.pop(node, None)
            elif renewed is not None:
                self._renewed[node] = renewed

    def mark_failed(self, name: str, reason: str) -> None:
        with self._lock:
            self.failure = reason

    # ------------------------------------------------------------ reads

    def status(self, node: str, now: float | None = None) -> AgentStatus:
        now = self._clock() if now is None else now
        with self._lock:
            renewed = self._renewed.get(node)
        if renewed is None:
            return AgentStatus(node, "missing", None, None)
        age = max(0.0, now - renewed)
        return AgentStatus(node, "silent" if age > self.threshold else "reporting", renewed, age)

    def summary(self, nodes: Iterable[str]) -> dict[str, int]:
        counts = {"reporting": 0, "silent": 0, "missing": 0}
        now = self._clock()
        for node in nodes:
            counts[self.status(node, now).state] += 1
        return counts

    def evaluate(self, nodes: Iterable[str]) -> list[Transition]:
        """States now; transitions to or from `silent` since the previous call (none on the first)."""
        now = self._clock()
        transitions: list[Transition] = []
        current: dict[str, AgentState] = {}
        for node in sorted(set(nodes)):
            status = self.status(node, now)
            current[node] = status.state
            previous = self._last_state.get(node)
            if previous is None or previous == status.state:
                continue
            if status.state == "silent" or previous == "silent":
                transitions.append(Transition(node, status.state, previous, status.age_seconds))
        self._last_state = current
        return transitions

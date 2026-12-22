"""Agent heartbeats: Leases `kubepulse-agent-<node>` in `kubepulse-agent` (crds.md, "Heartbeat").

A node is **silent** when its Lease was last renewed more than its own silence threshold ago,
**reporting** when it was renewed more recently, and **missing** when it has no Lease (no agent
on it yet, or `agent.enabled: false`). Only the renew time and the threshold are kept from each Lease.

The threshold comes from the node's Lease, because large-cluster mode scales the agent's interval
(agent-protocol.md): `spec.leaseDurationSeconds` (3 x the effective interval) when it is an integer
from 3 to 900, else the annotation `kubepulse.example.io/heartbeat-seconds` x 3 when that is an
integer from 1 to 300, else 3 x the configured `agent.heartbeatSeconds`.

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

from prometheus_client import Gauge

from kubepulse.service.crds import AGENT_LEASE_PREFIX

AgentState = Literal["reporting", "silent", "missing"]
SILENT_FACTOR = 3
HEARTBEAT_ANNOTATION = "kubepulse.example.io/heartbeat-seconds"
MIN_LEASE_SECONDS = 3
MAX_LEASE_SECONDS = 900
MAX_INTERVAL_SECONDS = 300

SILENCE_THRESHOLD = Gauge(
    "kubepulse_core_agent_silence_threshold_seconds",
    "Largest per-node agent silence threshold among the nodes counted at the last summary.",
)


def _whole_seconds(value: object) -> int | None:
    """An integer from a number or a decimal string; booleans, floats and anything else are None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdecimal():
        return int(value.strip())
    return None


def lease_threshold(raw: Mapping[str, Any], default: float) -> float:
    """The silence threshold one Lease states, or `default` when it states none that is sane."""
    spec = raw.get("spec")
    duration = _whole_seconds(spec.get("leaseDurationSeconds")) if isinstance(spec, Mapping) else None
    if duration is not None and MIN_LEASE_SECONDS <= duration <= MAX_LEASE_SECONDS:
        return float(duration)
    metadata = raw.get("metadata")
    annotations = metadata.get("annotations") if isinstance(metadata, Mapping) else None
    interval = (
        _whole_seconds(annotations.get(HEARTBEAT_ANNOTATION)) if isinstance(annotations, Mapping) else None
    )
    if interval is not None and 1 <= interval <= MAX_INTERVAL_SECONDS:
        return float(SILENT_FACTOR * interval)
    return default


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
    threshold_seconds: float | None = None  # this node's silence threshold; None when missing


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
        self._fresh: dict[str, tuple[float, float]] = {}

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        for raw in raw_objects:
            entry = self._tracker._parse(raw)
            if entry is not None and entry[1] is not None:
                self._fresh[entry[0]] = (entry[1], entry[2])

    def commit(self) -> None:
        self._tracker._swap(self._fresh)


class HeartbeatTracker:
    """Informer sink for agent Leases, plus silent/recovered transitions."""

    def __init__(self, heartbeat_seconds: int, *, clock: Callable[[], float] = time.time) -> None:
        self.threshold = SILENT_FACTOR * heartbeat_seconds  # the fallback for a Lease that states none
        self._clock = clock
        self._lock = threading.Lock()
        self._renewed: dict[str, tuple[float, float]] = {}  # node -> (renewed, threshold)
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

    def _parse(self, raw: Mapping[str, Any]) -> tuple[str, float | None, float] | None:
        entry = self._entry(raw)
        if entry is None:
            return None
        return entry[0], entry[1], lease_threshold(raw, float(self.threshold))

    def begin_replace(self, name: str) -> _LeaseStage:
        return _LeaseStage(self)

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        stage = self.begin_replace(name)
        stage.add_page(raw_objects)
        stage.commit()

    def _swap(self, fresh: dict[str, tuple[float, float]]) -> None:
        with self._lock:
            self._renewed = fresh
            self.listed = True
            self.failure = None

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:
        entry = self._parse(raw)
        if entry is None:
            return
        node, renewed, threshold = entry
        with self._lock:
            if event_type == "DELETED":
                self._renewed.pop(node, None)
            elif renewed is not None:
                self._renewed[node] = (renewed, threshold)

    def mark_failed(self, name: str, reason: str) -> None:
        with self._lock:
            self.failure = reason

    # ------------------------------------------------------------ reads

    def status(self, node: str, now: float | None = None) -> AgentStatus:
        now = self._clock() if now is None else now
        with self._lock:
            held = self._renewed.get(node)
        if held is None:
            return AgentStatus(node, "missing", None, None)
        renewed, threshold = held
        age = max(0.0, now - renewed)
        return AgentStatus(node, "silent" if age > threshold else "reporting", renewed, age, threshold)

    def summary(self, nodes: Iterable[str]) -> dict[str, int]:
        counts = {"reporting": 0, "silent": 0, "missing": 0}
        now = self._clock()
        largest = float(self.threshold)
        for node in nodes:
            status = self.status(node, now)
            counts[status.state] += 1
            if status.threshold_seconds is not None:
                largest = max(largest, status.threshold_seconds)
        SILENCE_THRESHOLD.set(largest)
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

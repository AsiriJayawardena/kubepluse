"""Incident types (data-formats §9, `kubepulse-incident/v1`).

`Incident` is the frozen, spec-shaped view that the engine returns and the store keeps; `to_dict`
gives the §9 JSON with keys in spec order and `from_dict` reads it back (for `IncidentEngine.restore`
after a leader change). Times are UTC strings `YYYY-MM-DDTHH:MM:SSZ`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, Literal, cast

FORMAT: Final = "kubepulse-incident/v1"

EntityKind = Literal["workload", "node", "cluster"]
State = Literal["open", "resolved"]
IncidentType = Literal[
    "image_pull",
    "crash_loop",
    "oom",
    "config_error",
    "unschedulable",
    "probe_failure",
    "node_down",
    "node_pressure",
    "network",
    "unknown",
]
Severity = Literal["low", "medium", "high", "critical"]
TriggerKind = Literal["reason", "event", "detection", "rule"]
UpdateKind = Literal["opened", "updated", "resolved", "reopened"]
# `unknown`: core cannot read the agent Leases right now (data-formats §9, "Core"); no agent signal.
AgentState = Literal["reporting", "silent", "missing", "unknown"]

ENTITY_KINDS: Final = ("workload", "node", "cluster")
STATES: Final = ("open", "resolved")
TYPES: Final = (
    "image_pull",
    "crash_loop",
    "oom",
    "config_error",
    "unschedulable",
    "probe_failure",
    "node_down",
    "node_pressure",
    "network",
    "unknown",
)
SEVERITIES: Final = ("low", "medium", "high", "critical")  # ascending
TRIGGER_KINDS: Final = ("reason", "event", "detection", "rule")
CLUSTER: Final = "cluster"
LOG_LEVELS: Final = ("error", "warn", "info", "unknown")
MAX_LOG_LINES: Final = 3  # of one restart (crds.md, "Before a restart")
MAX_LOG_TEXT: Final = 256  # characters of one pattern
MAX_TRIGGERS: Final = 500
MAX_POD_KEYS: Final = 50
MAX_LINKED_CHANGES: Final = 50

# ---------------------------------------------------------------- time


def parse_time(value: object) -> datetime | None:
    """An RFC 3339 string (Kubernetes Time or MicroTime) or a datetime, as an aware UTC datetime."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def format_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def require_time(value: object, what: str) -> datetime:
    parsed = parse_time(value)
    if parsed is None:
        raise ValueError(f"{what}: not a timestamp")
    return parsed


# ---------------------------------------------------------------- keys


def node_key(name: str) -> str:
    return f"/Node//{name}"


def node_name(key: str) -> str | None:
    """The node name of a Node object key, or None for any other key."""
    return key[len("/Node//") :] if key.startswith("/Node//") else None


def key_kind(key: str) -> tuple[str, str]:
    """(group, kind) of an object key `group/kind/namespace/name`; ("", "") for `cluster`."""
    parts = key.split("/", 3)
    return (parts[0], parts[1]) if len(parts) == 4 else ("", "")


def incident_id(entity_kind: str, entity_key: str, opened_at: str) -> str:
    digest = hashlib.sha256("\x00".join((entity_kind, entity_key, opened_at)).encode("utf-8"))
    return "i_" + digest.hexdigest()[:16]


# ---------------------------------------------------------------- parts


@dataclass(frozen=True)
class Trigger:
    kind: TriggerKind
    ref: str
    ts: str

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "ref": self.ref, "ts": self.ts}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Trigger:
        kind = str(data.get("kind"))
        if kind not in TRIGGER_KINDS:
            raise ValueError(f"trigger kind {kind!r}")
        return cls(cast(TriggerKind, kind), str(data.get("ref") or ""), str(data.get("ts") or ""))


@dataclass(frozen=True)
class Cause:
    """The matched rule row, the likely trigger change and the row's fixed confidence."""

    rule: str
    change_id: str | None
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule, "change_id": self.change_id, "confidence": self.confidence}


@dataclass(frozen=True)
class Affected:
    pods: int = 0
    nodes: tuple[str, ...] = ()
    pod_keys: tuple[str, ...] = ()
    workloads: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "pods": self.pods,
            "nodes": list(self.nodes),
            "pod_keys": list(self.pod_keys),
            "workloads": list(self.workloads),
        }


@dataclass(frozen=True)
class LogLine:
    level: str
    text: str


@dataclass(frozen=True)
class LastLog:
    """The last patterns of one container, in the order of its log. `node` is where the report came from
    and is not stored."""

    pod: str  # object key
    container: str
    at: str
    lines: tuple[LogLine, ...]
    node: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pod": self.pod,
            "container": self.container,
            "at": self.at,
            "lines": [{"level": line.level, "text": line.text} for line in self.lines],
        }

    @classmethod
    def from_dict(cls, data: object, *, pod: str | None = None, node: str | None = None) -> LastLog | None:
        """One entry of a stored incident, or of a report (`pod` given). None when it is unusable."""
        if not isinstance(data, Mapping):
            return None
        key, container, at = pod or data.get("pod"), data.get("container"), data.get("at")
        if not (isinstance(key, str) and key and isinstance(container, str) and container):
            return None
        raw = data.get("lines")
        if not isinstance(at, str) or parse_time(at) is None or not isinstance(raw, list):
            return None
        lines = tuple(line for line in map(_line, raw[:MAX_LOG_LINES]) if line is not None)
        return cls(key, container, at, lines, node) if lines else None


def _line(raw: object) -> LogLine | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("text"), str):
        return None
    # A log can hold escape sequences. What cannot be printed becomes a space.
    text = " ".join("".join(c if c.isprintable() else " " for c in raw["text"]).split())[:MAX_LOG_TEXT]
    level = raw.get("level")
    return LogLine(level if level in LOG_LEVELS else "unknown", text) if text else None


@dataclass(frozen=True)
class Maintenance:
    """The planned maintenance an incident's signals started in (§9, Lifecycle "Planned maintenance"):
    the node (the first of `nodes`), every node of the incident under maintenance when it was decided
    (`nodes`; empty reads as `(node,)`), the node's cordon record (`change_id`, `manager`, `since` =
    the record's `ts`), when the maintenance ended (`until`, the earliest end among `nodes`; None
    while it goes on) and the watched rollout the node belongs to."""

    node: str
    change_id: str
    since: str
    manager: str | None = None
    until: str | None = None
    rollout_id: str | None = None
    nodes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Always sorted and holding `node`, so `Maintenance(node="w", ...)` equals the stored form.
        object.__setattr__(self, "nodes", tuple(sorted(set(self.nodes) | {self.node})))

    def to_dict(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "nodes": list(self.nodes),
            "change_id": self.change_id,
            "manager": self.manager,
            "since": self.since,
            "until": self.until,
            "rollout_id": self.rollout_id,
        }

    @classmethod
    def from_dict(cls, data: object) -> Maintenance | None:
        """A stored `maintenance` object, or None for null or one without a node, change or time.
        One stored before `nodes` existed reads as `[node]`."""
        if not isinstance(data, Mapping):
            return None
        node, change_id, since = data.get("node"), data.get("change_id"), data.get("since")
        if not (isinstance(node, str) and node and isinstance(change_id, str) and change_id):
            return None
        if parse_time(since) is None:
            return None
        raw_nodes = data.get("nodes")
        nodes = tuple(n for n in raw_nodes if isinstance(n, str) and n) if isinstance(raw_nodes, list) else ()
        return cls(
            node=node,
            change_id=change_id,
            since=str(since),
            manager=_opt_str(data.get("manager")),
            until=_opt_str(data.get("until")),
            rollout_id=_opt_str(data.get("rollout_id")),
            nodes=nodes,
        )


@dataclass(frozen=True)
class Incident:
    """One incident (§9). Built by `IncidentEngine`; never mutated."""

    id: str
    entity_kind: EntityKind
    entity_key: str
    state: State
    opened_at: str
    type: IncidentType
    severity: Severity
    likely_cause: str
    cause: Cause
    resolved_at: str | None = None
    reopened_at: str | None = None
    last_signal_at: str | None = None
    affected: Affected = field(default_factory=Affected)
    during_rollout: str | None = None
    triggers: tuple[Trigger, ...] = ()
    linked_changes: tuple[str, ...] = ()
    linked_findings: tuple[str, ...] = ()
    analyses: tuple[str, ...] = ()
    maintenance: Maintenance | None = None
    last_logs: tuple[LastLog, ...] = ()

    @property
    def during_maintenance(self) -> bool:
        """§9 `during_maintenance`: true exactly when `maintenance` is set."""
        return self.maintenance is not None

    def to_dict(self) -> dict[str, Any]:
        """The §9 JSON shape, keys in spec order."""
        return {
            "id": self.id,
            "entity": {"kind": self.entity_kind, "key": self.entity_key},
            "state": self.state,
            "opened_at": self.opened_at,
            "resolved_at": self.resolved_at,
            "reopened_at": self.reopened_at,
            "last_signal_at": self.last_signal_at,
            "type": self.type,
            "severity": self.severity,
            "likely_cause": self.likely_cause,
            "cause": self.cause.to_dict(),
            "affected": self.affected.to_dict(),
            "during_rollout": self.during_rollout,
            "during_maintenance": self.during_maintenance,
            "maintenance": self.maintenance.to_dict() if self.maintenance is not None else None,
            "last_logs": [entry.to_dict() for entry in self.last_logs],
            "triggers": [t.to_dict() for t in self.triggers],
            "linked_changes": list(self.linked_changes),
            "linked_findings": list(self.linked_findings),
            "analyses": list(self.analyses),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Incident:
        """Read a §9 document back (a stored incident). Raises ValueError on an invalid one."""
        entity = data.get("entity")
        if not isinstance(entity, Mapping):
            raise ValueError("incident: entity missing")
        kind, state = str(entity.get("kind")), str(data.get("state"))
        itype, severity = str(data.get("type")), str(data.get("severity"))
        if (
            kind not in ENTITY_KINDS
            or state not in STATES
            or itype not in TYPES
            or severity not in SEVERITIES
        ):
            raise ValueError("incident: unknown entity kind, state, type or severity")
        raw_cause, raw_affected = data.get("cause"), data.get("affected")
        cause: Mapping[str, Any] = raw_cause if isinstance(raw_cause, Mapping) else {}
        affected: Mapping[str, Any] = raw_affected if isinstance(raw_affected, Mapping) else {}
        confidence = cause.get("confidence")
        return cls(
            id=str(data.get("id") or ""),
            entity_kind=cast(EntityKind, kind),
            entity_key=str(entity.get("key") or ""),
            state=cast(State, state),
            opened_at=str(data.get("opened_at") or ""),
            type=cast(IncidentType, itype),
            severity=cast(Severity, severity),
            likely_cause=str(data.get("likely_cause") or ""),
            cause=Cause(
                rule=str(cause.get("rule") or ""),
                change_id=str(cause["change_id"]) if cause.get("change_id") else None,
                confidence=float(confidence) if isinstance(confidence, int | float) else 0.0,
            ),
            resolved_at=_opt_str(data.get("resolved_at")),
            reopened_at=_opt_str(data.get("reopened_at")),
            last_signal_at=_opt_str(data.get("last_signal_at")),
            affected=Affected(
                pods=int(affected.get("pods") or 0),
                nodes=tuple(str(n) for n in affected.get("nodes") or ()),
                pod_keys=tuple(str(p) for p in affected.get("pod_keys") or ()),
                workloads=tuple(str(w) for w in affected.get("workloads") or ()),
            ),
            during_rollout=_opt_str(data.get("during_rollout")),
            triggers=tuple(
                Trigger.from_dict(t) for t in data.get("triggers") or () if isinstance(t, Mapping)
            ),
            linked_changes=tuple(str(c) for c in data.get("linked_changes") or ()),
            linked_findings=tuple(str(f) for f in data.get("linked_findings") or ()),
            analyses=tuple(str(a) for a in data.get("analyses") or ()),
            maintenance=Maintenance.from_dict(data.get("maintenance")),
            last_logs=tuple(
                entry for raw in data.get("last_logs") or () if (entry := LastLog.from_dict(raw)) is not None
            ),
        )


def _opt_str(value: object) -> str | None:
    return str(value) if isinstance(value, str) and value else None


@dataclass(frozen=True)
class IncidentUpdate:
    """One lifecycle step for core to store and announce.

    `kind` is `opened`, `updated`, `resolved` or `reopened` (announced as `incident.opened`).
    `fields` names the §9 fields an `updated` changed (never `last_signal_at` alone).
    """

    kind: UpdateKind
    incident: Incident
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentProblem:
    """An agent silent on a `Ready` node: a KubePulse problem, reported as a finding (§9)."""

    node: str
    since: str | None
    detections: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"node": self.node, "since": self.since, "detections": list(self.detections)}

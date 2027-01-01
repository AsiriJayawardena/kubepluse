"""The findings store's operations. Synchronous; core calls them through `asyncio.to_thread`.

- Writes are serialised by one lock (single writer; SQLite allows one writer at a time anyway).
- Every operation is timed in `kubepulse_core_store_seconds{op}`.
- Lists use keyset pagination. A cursor is the base64url JSON of the last row's sort key; it is
  opaque to clients (docs/specs/api.md, Conventions).

Finding identity is the data-formats §4 id (sha256 of kb_id + object key + field), so re-running an
assessment updates the same rows. A finding that an assessment reported before and no longer
reports is resolved; one that comes back is reopened. Findings reported by a different assessment
are never resolved by this one.

Change records (data-formats §8) are inserted in batches; an id that is already stored is skipped
(the id is deterministic, so a second replica or a new leader writing the same record is a no-op).
They are listed newest first and pruned by `core.changes.retentionDays`.

Rollouts (revision 0005) are upserted by the leader once per evaluated window, together with their
steps and one recommendation row per (rollout, window); finished ones are pruned with detections.

Incidents (revision 0006, data-formats §9) are upserted by the leader's incident controller: the row,
its triggers (only the differences are written) and its links (replaced when they changed);
`touch_incidents` refreshes `last_signal_at` alone. Revision 0012 adds the planned-maintenance
`maintenance` object and its `during_maintenance` flag (the API's filter), both written from the §9
document. Resolved ones are pruned by `incidents.retentionDays`. Agent problems are runtime
findings with no assessment (`sync_runtime_findings`), so an assessment run never resolves them.

Kubernetes Events (revision 0008, data-formats §10) are merged by the leader's Events store in
batches: one row per episode of (regarding, reason, reporting controller), counted idempotently per
Event object, so a relist or a new leader never counts twice (`store/events.py` holds the
statements). They are pruned by `collection.events.retentionDays`, 10,000 rows per transaction.

Incident analyses (revision 0007, api.md "Incident analyses") are jobs like remediations, started
under the same start lock and counted with them against `remediation.limits.concurrentJobs`. An
analysis id joins its incident's `analyses` link in the transaction that creates the job; the
controller's re-saves never remove analysis links (it does not know about jobs on other replicas).

Runtime settings overrides (revision 0010, config.md "Runtime overrides") are one row per key; a
change writes the rows and its `settings.update` audit action in one transaction.

A remediation's PullRequest (revision 0011, api.md "Pull requests") is a JSON column on its row,
claimed in one transaction (`claim_pull_request`) so two requests never open two pull requests.

Approved fixes (revision 0014, data-formats §11) change only through `start_fix` and `change_fix`: one
decision per transaction, under the start lock, with its audit entry (`store/fixes.py`). The ones that
are being planned count against `remediation.limits.concurrentJobs` like the other jobs.
"""

from __future__ import annotations

import base64
import binascii
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, TypeVar

from sqlalchemy import (
    ColumnElement,
    Engine,
    Float,
    Select,
    and_,
    case,
    delete,
    func,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker
from sqlalchemy.sql.functions import FunctionElement

from kubepulse.kb.model import SEVERITIES, severity_rank
from kubepulse.service.metrics import STORE_SECONDS
from kubepulse.snapshot.formats import utc_now
from kubepulse.store import events as event_ops
from kubepulse.store import fixes as fix_ops
from kubepulse.store.events import EventFilter, EventObservation, MergeStats
from kubepulse.store.models import (
    AnalysisRecord,
    Assessment,
    AuditRecord,
    Change,
    Detection,
    Finding,
    FixRecord,
    IncidentLink,
    IncidentRecord,
    IncidentTriggerRecord,
    KubeEventRecord,
    ProviderCall,
    RecommendationRecord,
    Remediation,
    Rollout,
    RolloutStepRecord,
    SettingsOverride,
    SnapshotRecord,
)

T = TypeVar("T")
HISTORY_LIMIT: Final = 100
STATUSES: Final = ("open", "resolved")
ACTIVE_STATES: Final = ("queued", "running")
AUDIT_TYPES: Final = ("action", "provider_call")
INTERRUPTED: Final = "interrupted"
FLAG_SOURCE_ROWS: Final = 500_000  # stored detections read to restore the engine's flagged points
# `pg_advisory_xact_lock` key that serialises remediation starts across replicas on Postgres
# (ASCII "kprm" as a 32-bit integer). SQLite needs none: core's write lock and SQLite's single
# writer already serialise them, and SQLite runs a single replica.
REMEDIATION_START_LOCK: Final = 0x6B70726D


class _Epoch(FunctionElement[float]):
    """POSIX seconds of a stored RFC 3339 UTC text timestamp (`2026-12-11T10:00:00Z`), per dialect."""

    type = Float()
    inherit_cache = True
    name = "kubepulse_epoch"


@compiles(_Epoch, "sqlite")
def _epoch_sqlite(element: _Epoch, compiler: Any, **kw: Any) -> str:
    return f"CAST(strftime('%s', {compiler.process(element.clauses, **kw)}) AS REAL)"


@compiles(_Epoch, "postgresql")
def _epoch_postgres(element: _Epoch, compiler: Any, **kw: Any) -> str:
    return f"EXTRACT(EPOCH FROM CAST({compiler.process(element.clauses, **kw)} AS TIMESTAMPTZ))"


def _epoch(column: ColumnElement[Any]) -> _Epoch:
    return _Epoch(column)


def episode_starts(
    *, from_ts: str, to_ts: str, gap_seconds: float, after: Sequence[Any] | None, limit: int
) -> Select[Any]:
    """The timeline's detection episode starts (`Store.timeline_detections`) as one statement.

    The window reads `gap_seconds` before `from_ts`, so an episode that began earlier is seen to
    continue. `LAG(ts)` per (detector, entity kind, entity, top feature), ordered by (ts, id), gives
    each detection its predecessor; a start has none, or one more than `gap_seconds` earlier.
    """
    lead = (datetime.fromtimestamp(_parse_ts(from_ts) - gap_seconds, UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    top = func.coalesce(Detection.contributing_signals[(0, "feature")].as_string(), "")
    previous = (
        func.lag(Detection.ts)
        .over(
            partition_by=(Detection.detector, Detection.entity_kind, Detection.entity, top),
            order_by=(Detection.ts, Detection.id),
        )
        .label("previous_ts")
    )
    window = (
        select(
            Detection.id,
            Detection.ts,
            Detection.detector,
            Detection.entity_kind,
            Detection.entity,
            Detection.risk,
            top.label("feature"),
            previous,
        )
        .where(Detection.ts >= lead, Detection.ts <= to_ts)
        .subquery("episodes")
    )
    c = window.c
    conditions: list[ColumnElement[bool]] = [
        c.ts >= from_ts,
        or_(c.previous_ts.is_(None), (_epoch(c.ts) - _epoch(c.previous_ts)) > gap_seconds),
    ]
    if after is not None:
        c_ts, c_type, c_ref = (str(v) for v in after)
        if c_type < "detection":  # `keyset_after`, with the item type fixed to "detection"
            conditions.append(c.ts <= c_ts)
        elif c_type > "detection":
            conditions.append(c.ts < c_ts)
        else:
            conditions.append(or_(c.ts < c_ts, and_(c.ts == c_ts, c.id > c_ref)))
    return (
        select(c.id, c.ts, c.detector, c.entity_kind, c.entity, c.feature, c.risk)
        .where(*conditions)
        .order_by(c.ts.desc(), c.id)
        .limit(limit)
    )


class LimitError(Exception):
    """A remediation request over `remediation.limits` (api.md, "Remediation jobs").

    `kind` is `per_finding` (409) or `concurrent` (429); `active` names the blocking jobs.
    """

    def __init__(self, kind: str, active: list[str]) -> None:
        super().__init__(kind)
        self.kind = kind
        self.active = active


class CursorError(ValueError):
    """A pagination cursor that this store did not issue."""


def encode_cursor(values: Sequence[Any]) -> str:
    raw = json.dumps(list(values), separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, length: int) -> list[Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, binascii.Error, UnicodeError):
        raise CursorError("invalid cursor") from None
    if not isinstance(values, list) or len(values) != length:
        raise CursorError("invalid cursor")
    if not all(isinstance(v, str | int) and not isinstance(v, bool) for v in values):
        raise CursorError("invalid cursor")
    return values


@dataclass
class Page:
    items: list[dict[str, Any]]
    next_cursor: str | None


@dataclass(frozen=True)
class FindingFilter:
    severity: tuple[str, ...] = ()
    phase: str | None = None
    kb_id: str | None = None
    namespace: str | None = None
    kind: str | None = None
    q: str | None = None
    status: str | None = "open"  # None = all
    assessment_id: str | None = None
    node: str | None = None


@dataclass(frozen=True)
class ChangeFilter:
    from_ts: str | None = None  # inclusive, YYYY-MM-DDTHH:MM:SSZ
    to_ts: str | None = None  # inclusive
    namespace: str | None = None  # "" = cluster-scoped objects
    kind: str | None = None
    name: str | None = None
    object_key: str | None = None
    actors: tuple[str, ...] = ()  # empty = every actor
    categories: tuple[str, ...] = ()  # empty = every category


@dataclass(frozen=True)
class DetectionFilter:
    entity_kind: str | None = None
    entity: str | None = None
    feature: str | None = None  # any contributing signal with this feature
    detector: str | None = None
    min_risk: float | None = None  # inclusive
    from_ts: str | None = None  # inclusive, YYYY-MM-DDTHH:MM:SSZ
    to_ts: str | None = None  # inclusive
    rollout_id: str | None = None  # tied to this rollout
    step_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True)
class IncidentFilter:
    states: tuple[str, ...] = ()  # empty = every state
    types: tuple[str, ...] = ()
    severities: tuple[str, ...] = ()
    namespace: str | None = None  # "" = entities without a namespace (nodes, the cluster)
    entity_kind: str | None = None
    entity: str | None = None  # exact entity key
    maintenance: bool | None = None  # during_maintenance; None = both


@dataclass
class RunOutcome:
    created: list[dict[str, Any]] = field(default_factory=list)
    reopened: list[dict[str, Any]] = field(default_factory=list)
    resolved: list[dict[str, Any]] = field(default_factory=list)
    updated: int = 0


@dataclass(frozen=True)
class ChangeHeads:
    """One incremental read of change records (`Store.change_heads_since`)."""

    items: list[dict[str, Any]]  # the linking fields of §8 records, in insert order
    last: int  # the sequence number to read after next time
    top: int  # the highest sequence number stored when read


# The §8 fields linking and planned maintenance read (data-formats §9, "Link", "Planned
# maintenance"), with the insert sequence number first.
_CHANGE_HEAD: Final = (
    Change.seq,
    Change.id,
    Change.ts,
    Change.object_key,
    Change.op,
    Change.category,
    Change.fields,
    Change.summary,
    Change.manager,
    Change.actor,
)


def _change_head(row: Sequence[Any]) -> dict[str, Any]:
    _, change_id, ts, object_key, op, category, fields, summary, manager, actor = row
    return {
        "id": change_id,
        "ts": ts,
        "object": object_key,
        "op": op,
        "category": category,
        "fields": list(fields or ()),
        "summary": list(summary or ()),
        "manager": manager,
        "actor": actor,
    }


# ---------------------------------------------------------------- row <-> document


def _object_label(row: Finding) -> str:
    return (
        f"{row.object_kind}/{row.object_namespace}/{row.object_name}"
        if row.object_namespace
        else (f"{row.object_kind}/{row.object_name}")
    )


def finding_document(row: Finding) -> dict[str, Any]:
    """data-formats §4 fields plus the lifecycle fields the API adds."""
    return {
        "id": row.id,
        "kb_id": row.kb_id,
        "phase": row.phase,
        "category": row.category,
        "severity": row.severity,
        "confidence": row.confidence,
        "object": {
            "apiVersion": row.object_api_version,
            "kind": row.object_kind,
            "namespace": row.object_namespace or None,
            "name": row.object_name,
        },
        "field": row.field,
        "evidence": row.evidence,
        "message": row.message,
        "remediation_hint": row.remediation_hint,
        "sources": row.sources,
        "snapshot_id": row.snapshot_id,
        "current_version": row.current_version,
        "target_version": row.target_version,
        "kb_version": row.kb_version,
        "created_at": row.created_at,
        "status": row.status,
        "assessment_id": row.assessment_id,
        "first_seen": row.first_seen,
        "last_seen": row.last_seen,
        "resolved_at": row.resolved_at,
    }


def object_key_of(obj: Mapping[str, Any]) -> str:
    api_version = str(obj.get("apiVersion") or "")
    group = api_version.rpartition("/")[0]
    return "/".join(
        [group, str(obj.get("kind") or ""), str(obj.get("namespace") or ""), str(obj.get("name") or "")]
    )


def assessment_document(row: Assessment) -> dict[str, Any]:
    return {
        "id": row.id,
        "target_version": row.target_version,
        "scope": row.scope,
        "namespaces": row.namespaces,
        "include_readiness": row.include_readiness,
        "phase": row.phase,
        "generation": row.generation,
        "observed_generation": row.observed_generation,
        "runs": row.runs,
        "snapshot_id": row.snapshot_id,
        "current_version": row.current_version,
        "kb_version": row.kb_version,
        "summary": {s: int(row.summary.get(s, 0)) for s in reversed(SEVERITIES)} if row.summary else None,
        "coverage": row.coverage,
        "errors": row.errors,
        "message": row.message,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
    }


def snapshot_document(row: SnapshotRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "source": row.source,
        "trigger": row.trigger,
        "collected_at": row.collected_at,
        "server_version": row.server_version,
        "object_count": row.object_count,
        "nodefacts_count": row.nodefacts_count,
        "resource_counts": row.resource_counts,
        "node_versions": row.node_versions,
        "warnings": row.warnings,
    }


def audit_document(row: AuditRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "ts": row.ts,
        "actor": row.actor,
        "action": row.action,
        "target": row.target,
        "request_id": row.request_id,
        "detail": row.detail,
    }


def _override_document(row: SettingsOverride) -> dict[str, Any]:
    return {"value": (row.value or {}).get("v"), "updated_at": row.updated_at, "updated_by": row.updated_by}


def remediation_document(row: Remediation) -> dict[str, Any]:
    """The `Remediation` shape of `GET /api/v1/remediations/{id}` (api.md, "Remediation jobs"). It has the
    number of tries; `Store.remediation_tries` has what came of each."""
    return {
        "id": row.id,
        "finding_id": row.finding_id,
        "state": row.state,
        "grounded": row.grounded,
        "provider": row.provider,
        "model": row.model,
        "prompt_version": row.prompt_version,
        "requested_by": row.requested_by,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "error": row.error,
        "suggestion": row.suggestion,
        "validation": row.validation,
        "tries": len(row.tries) if row.tries else None,
        "pack": row.pack,
        "provider_calls": row.provider_calls,
        "pull_request": row.pull_request,
    }


def provider_call_document(row: ProviderCall) -> dict[str, Any]:
    """The data-formats §6 ProviderCall."""
    return {
        "id": row.id,
        "ts": row.ts,
        "kind": row.kind,
        "provider": row.provider,
        "model": row.model,
        "params": dict(row.params),
        "prompt_sha256": row.prompt_sha256,
        "prompt_redacted": row.prompt_redacted,
        "response": row.response,
        "outcome": row.outcome,
        "error": row.error,
        "latency_ms": row.latency_ms,
        "tokens_in": row.tokens_in,
        "tokens_out": row.tokens_out,
        "cost_usd": row.cost_usd,
        "suggestion_id": row.suggestion_id,
        "analysis_id": row.analysis_id,
        "fix_id": row.fix_id,
    }


def analysis_document(row: AnalysisRecord) -> dict[str, Any]:
    """The `AnalysisJob` shape of `GET /api/v1/analyses/{id}` (api.md, "Incident analyses")."""
    return {
        "id": row.id,
        "incident_id": row.incident_id,
        "state": row.state,
        "outcome": row.outcome,
        "trigger": row.trigger,
        "provider": row.provider,
        "model": row.model,
        "prompt_version": row.prompt_version,
        "pack_sha256": row.prompt_sha256,
        "requested_by": row.requested_by,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "error": row.error,
        "analysis": row.analysis,
        "checks": row.checks,
        "pack": row.pack,
        "provider_calls": row.provider_calls,
    }


def change_document(row: Change) -> dict[str, Any]:
    """The data-formats §8 document."""
    return {
        "id": row.id,
        "ts": row.ts,
        "object": row.object_key,
        "op": row.op,
        "generation": {"before": row.generation_before, "after": row.generation_after},
        "manager": row.manager,
        "manager_operation": row.manager_operation,
        "actor": row.actor,
        "category": row.category,
        "summary": list(row.summary),
        "fields": list(row.fields),
        "diff": dict(row.diff),
    }


def detection_document(row: Detection) -> dict[str, Any]:
    """The data-formats §5 document (without the API's `series_feature`)."""
    return {
        "id": row.id,
        "ts": row.ts,
        "detector": row.detector,
        "mode": row.mode,
        "entity_kind": row.entity_kind,
        "entity": row.entity,
        "risk": row.risk,
        "contributing_signals": [dict(s) for s in row.contributing_signals],
        "explanation": row.explanation,
        "rollout_id": row.rollout_id,
        "step_id": row.step_id,
        # Revision 0013 (§5 "Late windows"); a row without `evaluated_at` reads its insert time.
        "evaluated_at": row.evaluated_at or row.created_at,
        "late": bool(row.late),
    }


# (link kind, §9 field) of `incident_links`, in document order.
INCIDENT_LINKS: Final = (
    ("change", "linked_changes"),
    ("finding", "linked_findings"),
    ("analysis", "analyses"),
)
IN_CHUNK: Final = 500  # ids per IN (...) list


def _chunks[T](values: Sequence[T], size: int = IN_CHUNK) -> Iterator[Sequence[T]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def incident_namespace(entity_kind: str, entity_key: str) -> str:
    """The namespace of a workload entity's key; "" for nodes and the cluster."""
    parts = entity_key.split("/", 3)
    return parts[2] if entity_kind == "workload" and len(parts) == 4 else ""


def incident_document(
    row: IncidentRecord, links: Mapping[str, list[str]], triggers: list[dict[str, Any]] | None
) -> dict[str, Any]:
    """The data-formats §9 document (with `triggers`), or the API's IncidentSummary (without them,
    with `trigger_count`) when `triggers` is None."""
    doc: dict[str, Any] = {
        "id": row.id,
        "entity": {"kind": row.entity_kind, "key": row.entity_key},
        "state": row.state,
        "opened_at": row.opened_at,
        "resolved_at": row.resolved_at,
        "reopened_at": row.reopened_at,
        "last_signal_at": row.last_signal_at,
        "type": row.type,
        "severity": row.severity,
        "likely_cause": row.likely_cause,
        "cause": dict(row.cause),
        "affected": dict(row.affected),
        "during_rollout": row.during_rollout,
        "during_maintenance": row.maintenance is not None,
        "maintenance": _maintenance_document(row.maintenance),
    }
    if triggers is None:
        doc["trigger_count"] = row.trigger_count
    else:
        doc["last_logs"] = list(row.last_logs or ())
        doc["triggers"] = triggers
    for kind, name in INCIDENT_LINKS:
        doc[name] = list(links.get(kind, ()))
    return doc


def _maintenance_document(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The stored §9 `maintenance` object; one stored before `nodes` existed reads as `[node]`."""
    if raw is None:
        return None
    doc = dict(raw)
    if not isinstance(doc.get("nodes"), list) and isinstance(doc.get("node"), str):
        doc["nodes"] = [doc["node"]]
    return doc


def _incident_values(doc: Mapping[str, Any], trigger_count: int) -> dict[str, Any]:
    entity = doc.get("entity") or {}
    kind, key = str(entity.get("kind") or ""), str(entity.get("key") or "")
    raw_maintenance = doc.get("maintenance")
    maintenance = dict(raw_maintenance) if isinstance(raw_maintenance, Mapping) else None
    return {
        "entity_kind": kind,
        "entity_key": key,
        "namespace": incident_namespace(kind, key),
        "state": str(doc["state"]),
        "type": str(doc["type"]),
        "severity": str(doc["severity"]),
        "opened_at": str(doc["opened_at"]),
        "resolved_at": doc.get("resolved_at"),
        "reopened_at": doc.get("reopened_at"),
        "last_signal_at": doc.get("last_signal_at"),
        "likely_cause": str(doc.get("likely_cause") or ""),
        "cause": dict(doc.get("cause") or {}),
        "affected": dict(doc.get("affected") or {}),
        "during_rollout": doc.get("during_rollout"),
        "during_maintenance": maintenance is not None,
        "maintenance": maintenance,
        "last_logs": list(doc.get("last_logs") or ()),
        "trigger_count": trigger_count,
    }


def _finding_values(doc: Mapping[str, Any], assessment_id: str | None, now: str) -> dict[str, Any]:
    """The columns of a finding row from a §4 document (`record_run`, `sync_runtime_findings`)."""
    obj = doc["object"]
    return {
        "kb_id": doc["kb_id"],
        "phase": doc.get("phase") or "pre-change",
        "category": doc.get("category"),
        "severity": doc["severity"],
        "severity_rank": severity_rank(doc["severity"]),
        "confidence": doc.get("confidence"),
        "object_api_version": obj.get("apiVersion") or "",
        "object_kind": obj.get("kind") or "",
        "object_namespace": obj.get("namespace") or "",
        "object_name": obj.get("name") or "",
        "object_key": object_key_of(obj),
        "field": doc.get("field"),
        "evidence": dict(doc.get("evidence") or {}),
        "message": doc.get("message") or "",
        "remediation_hint": doc.get("remediation_hint"),
        "sources": list(doc.get("sources") or []),
        "snapshot_id": doc.get("snapshot_id"),
        "current_version": doc.get("current_version"),
        "target_version": doc.get("target_version"),
        "kb_version": doc.get("kb_version"),
        "assessment_id": assessment_id,
        "last_seen": now,
    }


ROLLOUT_COLUMNS: Final = (
    "id",
    "cr_name",
    "cr_uid",
    "origin",
    "phase",
    "reason",
    "kind",
    "from_version",
    "to_version",
    "started_at",
    "ended_at",
    "cohorts",
    "current_step",
    "action",
    "risk",
    "recommendation",
    "hysteresis",
    "status",
    "settled_at",
    "created_at",
    "updated_at",
)
# data-formats §5 step order, for steps that share a start.
STEP_KIND_ORDER: Final = (
    "cp_upgrade",
    "node_cordon",
    "node_drain",
    "node_upgrade",
    "node_uncordon",
    "node_replace",
)
ROLLOUT_HISTORY_LIMIT: Final = 1440


def rollout_row(row: Rollout) -> dict[str, Any]:
    """Every column of a rollout, for the leader's planning (internal; never served as is)."""
    return {column: getattr(row, column) for column in ROLLOUT_COLUMNS}


def rollout_summary(row: Mapping[str, Any]) -> dict[str, Any]:
    """The `Rollout` shape of `GET /api/v1/rollouts` (api.md, "Rollouts")."""
    cohorts = row.get("cohorts") or {}
    return {
        "id": row["id"],
        "name": row.get("cr_name"),
        "origin": row["origin"],
        "phase": row["phase"],
        "reason": row.get("reason"),
        "kind": row["kind"],
        "from_version": row.get("from_version") or "",
        "to_version": row.get("to_version") or "",
        "started_at": row["started_at"],
        "ended_at": row.get("ended_at"),
        "cohorts": {
            "upgraded": len(cohorts.get("upgraded") or []),
            "pending": len(cohorts.get("pending") or []),
        },
        "current_step": row.get("current_step"),
        "recommendation": row.get("recommendation"),
        "updated_at": row["updated_at"],
    }


def step_document(row: RolloutStepRecord) -> dict[str, Any]:
    """data-formats §5 RolloutStep."""
    return {"id": row.id, "kind": row.kind, "node": row.node, "ts_start": row.ts_start, "ts_end": row.ts_end}


def _step_key(doc: Mapping[str, Any]) -> tuple[str, int, str]:
    kind = str(doc["kind"])
    rank = STEP_KIND_ORDER.index(kind) if kind in STEP_KIND_ORDER else len(STEP_KIND_ORDER)
    return (str(doc["ts_start"]), rank, str(doc["node"]))


def recommendation_document(row: RecommendationRecord) -> dict[str, Any]:
    """data-formats §5 Recommendation."""
    return {
        "rollout_id": row.rollout_id,
        "ts": row.ts,
        "action": row.action,
        "risk": row.risk,
        "reasons": list(row.reasons),
        "hysteresis": {"state": row.state, "since": row.since},
    }


def _detection_row(doc: Mapping[str, Any], now: str) -> dict[str, Any]:
    signals = [dict(s) for s in doc.get("contributing_signals") or []]
    return {
        "id": str(doc["id"]),
        "ts": str(doc["ts"]),
        "detector": str(doc["detector"]),
        "mode": str(doc["mode"]),
        "entity_kind": str(doc["entity_kind"]),
        "entity": str(doc["entity"]),
        "risk": float(doc["risk"]),
        "contributing_signals": signals,
        "features": "|" + "|".join(str(s.get("feature", "")) for s in signals) + "|" if signals else "",
        "explanation": str(doc.get("explanation") or ""),
        "rollout_id": doc.get("rollout_id"),
        "step_id": doc.get("step_id"),
        "created_at": now,
        "evaluated_at": str(doc.get("evaluated_at") or now),
        "late": bool(doc.get("late")),
    }


def _parse_ts(value: str) -> float:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()


def _change_row(doc: Mapping[str, Any], now: str) -> dict[str, Any]:
    group, kind, namespace, name = [*str(doc["object"]).split("/", 3), "", "", "", ""][:4]
    generation = doc.get("generation") or {}
    diff = dict(doc.get("diff") or {})
    return {
        "id": str(doc["id"]),
        "ts": str(doc["ts"]),
        "object_key": str(doc["object"]),
        "api_group": group,
        "kind": kind,
        "namespace": namespace,
        "name": name,
        "uid": doc.get("uid"),
        "op": str(doc["op"]),
        "actor": str(doc["actor"]),
        "manager": doc.get("manager"),
        "manager_operation": doc.get("manager_operation"),
        "category": str(doc["category"]),
        "generation_before": generation.get("before"),
        "generation_after": generation.get("after"),
        "summary": list(doc.get("summary") or []),
        "fields": list(doc.get("fields") or []),
        "diff": diff,
        "redacted": bool(diff.get("redacted")),
        "created_at": now,
    }


def keyset_after(
    ts_column: InstrumentedAttribute[Any],
    ref_column: InstrumentedAttribute[Any],
    item_type: str,
    after: Sequence[Any],
) -> ColumnElement[bool]:
    """Timeline keyset: items after the cursor `(ts, type, ref)` in (ts desc, type asc, ref asc) order."""
    c_ts, c_type, c_ref = (str(v) for v in after)
    if item_type > c_type:
        return ts_column <= c_ts
    if item_type < c_type:
        return ts_column < c_ts
    return or_(ts_column < c_ts, and_(ts_column == c_ts, ref_column > c_ref))


def _history(row_history: list[Any], event: str, ts: str, assessment_id: str | None) -> list[Any]:
    return [*row_history, {"ts": ts, "event": event, "assessment_id": assessment_id}][-HISTORY_LIMIT:]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def lock_remediation_starts(session: Session) -> None:
    """Serialise remediation starts across replicas for the rest of this transaction.

    A row lock (`SELECT ... FOR UPDATE`) cannot lock the absence of rows, so the limit check
    (count, then insert) takes a transaction-scoped advisory lock on Postgres, released at commit or
    rollback. SQLite needs nothing more: core's write lock serialises writers in the process, and
    SQLite runs one replica.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": REMEDIATION_START_LOCK})


# ---------------------------------------------------------------- the store


class Store:
    def __init__(self, engine: Engine, *, clock: Callable[[], str] = utc_now) -> None:
        self.engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        self._write_lock = threading.Lock()
        self._clock = clock

    def close(self) -> None:
        self.engine.dispose()

    @contextmanager
    def _timed(self, op: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        finally:
            STORE_SECONDS.labels(op=op).observe(time.monotonic() - started)

    @contextmanager
    def _write(self, op: str) -> Iterator[Session]:
        with self._timed(op), self._write_lock, self._sessions.begin() as session:
            yield session

    @contextmanager
    def _read(self, op: str) -> Iterator[Session]:
        with self._timed(op), self._sessions() as session:
            yield session

    def ping(self) -> bool:
        with self._read("ping") as session:
            return session.execute(text("SELECT 1")).scalar() == 1

    @property
    def single_writer(self) -> bool:
        """True for SQLite: one process (the chart runs one replica) owns the store, so a job left
        queued or running when that process started belongs to a process that is gone."""
        return self.engine.dialect.name == "sqlite"

    # ------------------------------------------------------------ assessments

    def get_assessment_row(self, assessment_id: str) -> dict[str, Any] | None:
        with self._read("assessment_get") as session:
            row = session.get(Assessment, assessment_id)
            if row is None:
                return None
            doc = assessment_document(row)
            doc["uid"] = row.uid
            doc["rerun_token"] = row.rerun_token
            doc["finding_ids"] = list(row.finding_ids)
            return doc

    def upsert_assessment(self, assessment_id: str, **values: Any) -> dict[str, Any]:
        """Create or update an assessment row. Unknown columns raise TypeError."""
        now = self._clock()
        allowed = set(Assessment.__table__.columns.keys()) - {"id", "created_at"}
        unknown = set(values) - allowed
        if unknown:
            raise TypeError(f"unknown assessment fields {sorted(unknown)}")
        with self._write("assessment_upsert") as session:
            row = session.get(Assessment, assessment_id)
            if row is None:
                row = Assessment(
                    id=assessment_id,
                    target_version=values.get("target_version", ""),
                    scope="cluster",
                    namespaces=[],
                    include_readiness=True,
                    phase="Pending",
                    generation=0,
                    runs=0,
                    summary={},
                    errors=[],
                    finding_ids=[],
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_at = now
            session.flush()
            return assessment_document(row)

    def ensure_assessment(self, assessment_id: str, **values: Any) -> bool:
        """Insert an assessment row (phase Pending) only when it is absent; True when inserted.

        Never touches an existing row: the controller owns `phase` once it has started.
        """
        now = self._clock()
        allowed = {"target_version", "scope", "namespaces", "include_readiness"}
        unknown = set(values) - allowed
        if unknown:
            raise TypeError(f"unknown assessment fields {sorted(unknown)}")
        with self._write("assessment_ensure") as session:
            if session.get(Assessment, assessment_id) is not None:
                return False
            session.add(
                Assessment(
                    id=assessment_id,
                    target_version=values.get("target_version", ""),
                    scope=values.get("scope", "cluster"),
                    namespaces=list(values.get("namespaces") or []),
                    include_readiness=bool(values.get("include_readiness", True)),
                    phase="Pending",
                    generation=0,
                    runs=0,
                    summary={},
                    errors=[],
                    finding_ids=[],
                    created_at=now,
                    updated_at=now,
                )
            )
            return True

    def list_assessments(self, *, limit: int, cursor: str | None = None) -> Page:
        with self._read("assessment_list") as session:
            query = select(Assessment)
            if cursor:
                created, last_id = decode_cursor(cursor, 2)
                query = query.where(
                    or_(
                        Assessment.created_at < created,
                        and_(Assessment.created_at == created, Assessment.id < last_id),
                    )
                )
            rows = session.scalars(
                query.order_by(Assessment.created_at.desc(), Assessment.id.desc()).limit(limit + 1)
            ).all()
            items = [assessment_document(r) for r in rows[:limit]]
            next_cursor = (
                encode_cursor([rows[limit - 1].created_at, rows[limit - 1].id]) if len(rows) > limit else None
            )
            return Page(items, next_cursor)

    def latest_assessment(self) -> dict[str, Any] | None:
        with self._read("assessment_latest") as session:
            row = session.scalars(
                select(Assessment)
                .where(Assessment.completed_at.is_not(None))
                .order_by(Assessment.completed_at.desc(), Assessment.id.desc())
                .limit(1)
            ).first()
            return assessment_document(row) if row is not None else None

    # ------------------------------------------------------------ findings

    @staticmethod
    def _upsert_findings(
        session: Session,
        findings: Sequence[Mapping[str, Any]],
        assessment_id: str | None,
        now: str,
        outcome: RunOutcome,
    ) -> None:
        """Insert new findings, update known ones and reopen resolved ones (in `outcome`)."""
        new_ids = [str(f["id"]) for f in findings]
        existing = (
            {r.id: r for r in session.scalars(select(Finding).where(Finding.id.in_(new_ids)))}
            if new_ids
            else {}
        )
        for doc in findings:
            values = _finding_values(doc, assessment_id, now)
            row = existing.get(str(doc["id"]))
            if row is None:
                row = Finding(
                    id=str(doc["id"]),
                    status="open",
                    created_at=doc.get("created_at") or now,
                    first_seen=now,
                    history=_history([], "created", now, assessment_id),
                    **values,
                )
                session.add(row)
                session.flush()
                outcome.created.append(finding_document(row))
                continue
            for key, value in values.items():
                setattr(row, key, value)
            if row.status != "open":
                row.status = "open"
                row.resolved_at = None
                row.history = _history(list(row.history), "reopened", now, assessment_id)
                session.flush()
                outcome.reopened.append(finding_document(row))
            else:
                outcome.updated += 1

    @staticmethod
    def _resolve_findings(session: Session, stale: Sequence[Finding], now: str, outcome: RunOutcome) -> None:
        for row in stale:
            row.status = "resolved"
            row.resolved_at = now
            row.history = _history(list(row.history), "resolved", now, row.assessment_id)
            session.flush()
            outcome.resolved.append(finding_document(row))

    def record_run(self, assessment_id: str, findings: Sequence[Mapping[str, Any]]) -> RunOutcome:
        """Upsert one assessment run's findings; resolve this assessment's findings that disappeared."""
        now = self._clock()
        outcome = RunOutcome()
        new_ids = [str(f["id"]) for f in findings]
        with self._write("findings_record") as session:
            self._upsert_findings(session, findings, assessment_id, now, outcome)
            stale = session.scalars(
                select(Finding).where(
                    Finding.assessment_id == assessment_id,
                    Finding.status == "open",
                    Finding.id.not_in(new_ids) if new_ids else true(),
                )
            ).all()
            self._resolve_findings(session, stale, now, outcome)
        return outcome

    def sync_runtime_findings(self, kb_id: str, findings: Sequence[Mapping[str, Any]]) -> RunOutcome:
        """Upsert the built-in runtime findings of one `kb_id` (agent problems, data-formats §9
        "Core") and resolve that kb_id's open runtime findings that are no longer reported. They
        belong to no assessment (`assessment_id` null), so an assessment run never resolves them."""
        now = self._clock()
        outcome = RunOutcome()
        new_ids = [str(f["id"]) for f in findings]
        with self._write("findings_runtime") as session:
            self._upsert_findings(session, findings, None, now, outcome)
            stale = session.scalars(
                select(Finding).where(
                    Finding.kb_id == kb_id,
                    Finding.assessment_id.is_(None),
                    Finding.status == "open",
                    Finding.id.not_in(new_ids) if new_ids else true(),
                )
            ).all()
            self._resolve_findings(session, stale, now, outcome)
        return outcome

    def open_finding_refs(self) -> list[dict[str, Any]]:
        """`{id, kb_id, severity, object_key}` of every open finding (incident links, data-formats §9;
        `GET /map`)."""
        with self._read("finding_refs") as session:
            rows = session.execute(
                select(Finding.id, Finding.kb_id, Finding.severity, Finding.object_key).where(
                    Finding.status == "open"
                )
            ).all()
        return [{"id": i, "kb_id": k, "severity": s, "object_key": o} for i, k, s, o in rows]

    def open_findings_of(self, kb_ids: Sequence[str]) -> list[dict[str, Any]]:
        """The same for these KB entries, with `field`, `target_version` and `evidence` (`GET /map`)."""
        columns = (
            Finding.id,
            Finding.kb_id,
            Finding.severity,
            Finding.object_key,
            Finding.field,
            Finding.target_version,
            Finding.evidence,
        )
        out: list[dict[str, Any]] = []
        with self._read("findings_of") as session:
            for chunk in _chunks(sorted(set(kb_ids))):
                rows = session.execute(
                    select(*columns).where(Finding.status == "open", Finding.kb_id.in_(chunk))
                ).mappings()
                out += [dict(row) for row in rows]
        return out

    def get_finding(self, finding_id: str) -> dict[str, Any] | None:
        with self._read("finding_get") as session:
            row = session.get(Finding, finding_id)
            if row is None:
                return None
            doc = finding_document(row)
            doc["history"] = list(row.history)
            return doc

    def list_findings(self, flt: FindingFilter, *, limit: int, cursor: str | None = None) -> Page:
        with self._read("finding_list") as session:
            query = select(Finding)
            if flt.status:
                query = query.where(Finding.status == flt.status)
            if flt.severity:
                query = query.where(Finding.severity.in_(flt.severity))
            if flt.phase:
                query = query.where(Finding.phase == flt.phase)
            if flt.kb_id:
                query = query.where(Finding.kb_id == flt.kb_id)
            if flt.namespace is not None:
                query = query.where(Finding.object_namespace == flt.namespace)
            if flt.kind:
                query = query.where(Finding.object_kind == flt.kind)
            if flt.assessment_id:
                query = query.where(Finding.assessment_id == flt.assessment_id)
            if flt.node:
                query = query.where(Finding.object_kind == "Node", Finding.object_name == flt.node)
            if flt.q:
                pattern = f"%{_escape_like(flt.q.lower())}%"
                query = query.where(
                    or_(
                        func.lower(Finding.message).like(pattern, escape="\\"),
                        func.lower(Finding.object_name).like(pattern, escape="\\"),
                        func.lower(Finding.kb_id).like(pattern, escape="\\"),
                    )
                )
            if cursor:
                rank, kb_id, key, last_id = decode_cursor(cursor, 4)
                query = query.where(
                    or_(
                        Finding.severity_rank < rank,
                        and_(
                            Finding.severity_rank == rank,
                            or_(
                                Finding.kb_id > kb_id,
                                and_(
                                    Finding.kb_id == kb_id,
                                    or_(
                                        Finding.object_key > key,
                                        and_(Finding.object_key == key, Finding.id > last_id),
                                    ),
                                ),
                            ),
                        ),
                    )
                )
            query = query.order_by(
                Finding.severity_rank.desc(), Finding.kb_id, Finding.object_key, Finding.id
            ).limit(limit + 1)
            rows = session.scalars(query).all()
            items = [finding_document(r) for r in rows[:limit]]
            next_cursor = None
            if len(rows) > limit:
                last = rows[limit - 1]
                next_cursor = encode_cursor([last.severity_rank, last.kb_id, last.object_key, last.id])
            return Page(items, next_cursor)

    def severity_counts(self, *, status: str = "open") -> dict[str, int]:
        with self._read("finding_counts") as session:
            rows = session.execute(
                select(Finding.severity, func.count())
                .where(Finding.status == status)
                .group_by(Finding.severity)
            ).all()
            counts = dict.fromkeys(reversed(SEVERITIES), 0)
            for severity, count in rows:
                counts[str(severity)] = int(count)
            return counts

    def open_finding_counts_by_node(self) -> dict[str, int]:
        with self._read("finding_counts_node") as session:
            rows = session.execute(
                select(Finding.object_name, func.count())
                .where(Finding.status == "open", Finding.object_kind == "Node")
                .group_by(Finding.object_name)
            ).all()
            return {str(name): int(count) for name, count in rows}

    def open_finding_counts_by_object(self, keys: Sequence[str]) -> dict[str, int]:
        """Open findings per object key, for these keys only (`GET /workloads`); absent keys have none."""
        counts: dict[str, int] = {}
        with self._read("finding_counts_object") as session:
            for chunk in _chunks(sorted(set(keys))):
                rows = session.execute(
                    select(Finding.object_key, func.count())
                    .where(Finding.status == "open", Finding.object_key.in_(chunk))
                    .group_by(Finding.object_key)
                ).all()
                counts.update({str(key): int(count) for key, count in rows})
        return counts

    # ------------------------------------------------------------ snapshots

    def add_snapshot(self, meta: Mapping[str, Any], *, trigger: str, path: str, nodefacts_count: int) -> None:
        now = self._clock()
        with self._write("snapshot_add") as session:
            row = session.get(SnapshotRecord, meta["id"])
            if row is None:
                row = SnapshotRecord(id=meta["id"], created_at=now)
                session.add(row)
            row.source = meta.get("source") or "informer"
            row.trigger = trigger
            row.collected_at = meta.get("collected_at") or now
            row.path = path
            row.server_version = meta.get("server_version")
            row.object_count = int(sum((meta.get("resource_counts") or {}).values()))
            row.nodefacts_count = nodefacts_count
            row.resource_counts = dict(meta.get("resource_counts") or {})
            row.node_versions = dict(meta.get("node_versions") or {})
            row.warnings = list(meta.get("warnings") or [])

    def get_snapshot(self, snapshot_id: str) -> tuple[dict[str, Any], str] | None:
        """(document, relative path) of a snapshot."""
        with self._read("snapshot_get") as session:
            row = session.get(SnapshotRecord, snapshot_id)
            return (snapshot_document(row), row.path) if row is not None else None

    def list_snapshots(self, *, limit: int, cursor: str | None = None) -> Page:
        with self._read("snapshot_list") as session:
            query = select(SnapshotRecord)
            if cursor:
                collected, last_id = decode_cursor(cursor, 2)
                query = query.where(
                    or_(
                        SnapshotRecord.collected_at < collected,
                        and_(SnapshotRecord.collected_at == collected, SnapshotRecord.id < last_id),
                    )
                )
            rows = session.scalars(
                query.order_by(SnapshotRecord.collected_at.desc(), SnapshotRecord.id.desc()).limit(limit + 1)
            ).all()
            items = [snapshot_document(r) for r in rows[:limit]]
            next_cursor = (
                encode_cursor([rows[limit - 1].collected_at, rows[limit - 1].id])
                if len(rows) > limit
                else None
            )
            return Page(items, next_cursor)

    def prune_snapshots(self, keep: int, *, protect: Sequence[str] = ()) -> list[str]:
        """Delete all but the newest `keep` snapshot rows (never those in `protect`). Returns their paths."""
        with self._write("snapshot_prune") as session:
            rows = session.scalars(
                select(SnapshotRecord).order_by(SnapshotRecord.collected_at.desc(), SnapshotRecord.id.desc())
            ).all()
            removed: list[str] = []
            for row in rows[keep:]:
                if row.id in protect:
                    continue
                removed.append(row.path)
                session.delete(row)
            return removed

    # ------------------------------------------------------------ change journal

    def add_changes(self, records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Insert §8 documents (plus an optional `uid`) in one transaction; skip ids already stored.

        Returns the documents that were new, in input order. Duplicates within the batch count once.
        """
        if not records:
            return []
        now = self._clock()
        unique: dict[str, Mapping[str, Any]] = {}
        for doc in records:
            unique.setdefault(str(doc["id"]), doc)
        with self._write("changes_add") as session:
            existing = set(session.scalars(select(Change.id).where(Change.id.in_(list(unique)))))
            fresh = [doc for change_id, doc in unique.items() if change_id not in existing]
            if fresh:
                rows = [_change_row(doc, now) for doc in fresh]
                insert = postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
                session.execute(insert(Change).on_conflict_do_nothing(index_elements=["id"]), rows)
        return [{k: v for k, v in doc.items() if k != "uid"} for doc in fresh]

    def get_change(self, change_id: str) -> dict[str, Any] | None:
        with self._read("change_get") as session:
            row = session.scalars(select(Change).where(Change.id == change_id)).first()
            return change_document(row) if row is not None else None

    def get_changes(self, change_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """§8 documents of the given ids that are stored, by id."""
        ids = list(dict.fromkeys(str(c) for c in change_ids))
        out: dict[str, dict[str, Any]] = {}
        with self._read("change_get_many") as session:
            for chunk in _chunks(ids):
                for row in session.scalars(select(Change).where(Change.id.in_(list(chunk)))):
                    out[row.id] = change_document(row)
        return out

    def list_changes(self, flt: ChangeFilter, *, limit: int, cursor: str | None = None) -> Page:
        """Newest first, by (ts, insert order)."""
        with self._read("change_list") as session:
            query = select(Change)
            if flt.from_ts:
                query = query.where(Change.ts >= flt.from_ts)
            if flt.to_ts:
                query = query.where(Change.ts <= flt.to_ts)
            if flt.namespace is not None:
                query = query.where(Change.namespace == flt.namespace)
            if flt.kind:
                query = query.where(Change.kind == flt.kind)
            if flt.name:
                query = query.where(Change.name == flt.name)
            if flt.object_key:
                query = query.where(Change.object_key == flt.object_key)
            if flt.actors:
                query = query.where(Change.actor.in_(flt.actors))
            if flt.categories:
                query = query.where(Change.category.in_(flt.categories))
            if cursor:
                ts, seq = decode_cursor(cursor, 2)
                query = query.where(or_(Change.ts < ts, and_(Change.ts == ts, Change.seq < seq)))
            rows = session.scalars(query.order_by(Change.ts.desc(), Change.seq.desc()).limit(limit + 1)).all()
            items = [change_document(r) for r in rows[:limit]]
            next_cursor = (
                encode_cursor([rows[limit - 1].ts, rows[limit - 1].seq]) if len(rows) > limit else None
            )
            return Page(items, next_cursor)

    # The incident controller's change reads (data-formats §9, "Change records for linking"): only the
    # columns linking reads, never the diff, so a term's cache stays small and cheap to fill.

    def max_change_seq(self) -> int:
        """The highest insert sequence number stored (0 when there is none)."""
        with self._read("change_max_seq") as session:
            return int(session.scalar(select(func.max(Change.seq))) or 0)

    def change_heads_since(self, seq: int, *, limit: int) -> ChangeHeads:
        """Linking fields of the records inserted after `seq` (insert order, at most `limit`), the
        sequence number to read after next time, and the highest one stored."""
        with self._read("change_heads_since") as session:
            rows = session.execute(
                select(*_CHANGE_HEAD).where(Change.seq > seq).order_by(Change.seq).limit(limit)
            ).all()
            top = int(session.scalar(select(func.max(Change.seq))) or 0)
        items = [_change_head(r) for r in rows]
        return ChangeHeads(items, int(rows[-1][0]) if rows else seq, top)

    def change_heads_between(
        self, from_ts: str, to_ts: str | None, *, limit: int, after: tuple[str, int] | None = None
    ) -> tuple[list[dict[str, Any]], tuple[str, int] | None]:
        """Linking fields of the records with `from_ts <= ts <= to_ts` (no upper bound for None),
        oldest first by (ts, seq), after the keyset `after`; and the keyset of the next page."""
        with self._read("change_heads_between") as session:
            query = select(*_CHANGE_HEAD).where(Change.ts >= from_ts)
            if to_ts is not None:
                query = query.where(Change.ts <= to_ts)
            if after is not None:
                query = query.where(
                    or_(Change.ts > after[0], and_(Change.ts == after[0], Change.seq > after[1]))
                )
            rows = session.execute(query.order_by(Change.ts, Change.seq).limit(limit)).all()
        items = [_change_head(r) for r in rows]
        last = rows[-1] if len(rows) == limit else None
        return items, (str(last[2]), int(last[0])) if last is not None else None

    def prune_changes(self, retention_days: int, *, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("changes_prune") as session:
            result = session.execute(delete(Change).where(Change.ts < cutoff))
            return int(getattr(result, "rowcount", 0) or 0)

    # ------------------------------------------------------------ timeline sources

    def timeline_changes(
        self,
        *,
        from_ts: str,
        to_ts: str,
        actors: Sequence[str],
        after: Sequence[Any] | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Change documents in the window, in timeline order (ts desc, id asc), after the cursor."""
        with self._read("timeline_changes") as session:
            query = select(Change).where(Change.ts >= from_ts, Change.ts <= to_ts)
            if actors:
                query = query.where(Change.actor.in_(list(actors)))
            if after is not None:
                query = query.where(keyset_after(Change.ts, Change.id, "change", after))
            rows = session.scalars(query.order_by(Change.ts.desc(), Change.id).limit(limit)).all()
            return [change_document(r) for r in rows]

    def timeline_findings(
        self, *, from_ts: str, to_ts: str, after: Sequence[Any] | None, limit: int
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """(ts, "opened" | "resolved", finding) in the window, in timeline order, after the cursor."""
        out: list[tuple[str, str, dict[str, Any]]] = []
        with self._read("timeline_findings") as session:
            for event, column in (("opened", Finding.first_seen), ("resolved", Finding.resolved_at)):
                query = select(Finding).where(column.is_not(None), column >= from_ts, column <= to_ts)
                if after is not None:
                    query = query.where(keyset_after(column, Finding.id, "finding", after))
                rows = session.scalars(query.order_by(column.desc(), Finding.id).limit(limit)).all()
                out.extend((str(getattr(r, column.key)), event, finding_document(r)) for r in rows)
        return out

    # ------------------------------------------------------------ audit

    def add_audit(
        self,
        *,
        actor: str,
        action: str,
        target: str | None = None,
        request_id: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        with self._write("audit_add") as session:
            session.add(
                AuditRecord(
                    ts=self._clock(),
                    actor=actor,
                    action=action,
                    target=target,
                    request_id=request_id,
                    detail=dict(detail or {}),
                )
            )

    # ------------------------------------------------------------ settings overrides (revision 0010)

    def settings_overrides(self) -> dict[str, dict[str, Any]]:
        """Every stored override: key -> `{value, updated_at, updated_by}` (config.md "Runtime
        overrides"). The value is unwrapped from its `{"v": value}` column form."""
        with self._read("settings_overrides") as session:
            rows = session.scalars(select(SettingsOverride).order_by(SettingsOverride.key)).all()
            return {row.key: _override_document(row) for row in rows}

    def save_settings_overrides(
        self,
        *,
        set_values: Mapping[str, Any],
        reset: Sequence[str],
        actor: str,
        request_id: str | None,
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """Store `set_values` and delete `reset` in one transaction, together with the audit action
        `settings.update` (`{set, reset, previous}`). Returns every override after the change and the
        keys whose stored value changed (a set to the same value, or a reset of an absent key, is
        no change). The caller has validated the keys and values."""
        now = self._clock()
        changed: list[str] = []
        with self._write("settings_save") as session:
            existing = {
                row.key: row
                for row in session.scalars(
                    select(SettingsOverride).where(SettingsOverride.key.in_([*set_values, *reset]))
                )
            }
            previous = {
                key: (existing[key].value or {}).get("v") if key in existing else None
                for key in [*set_values, *reset]
            }
            for key, value in set_values.items():
                row = existing.get(key)
                if row is None:
                    session.add(
                        SettingsOverride(
                            key=key,
                            value={"v": value},
                            updated_at=now,
                            updated_by=actor,
                            request_id=request_id,
                        )
                    )
                    changed.append(key)
                elif (row.value or {}).get("v") != value or "v" not in (row.value or {}):
                    row.value = {"v": value}
                    row.updated_at, row.updated_by, row.request_id = now, actor, request_id
                    changed.append(key)
            for key in reset:
                row = existing.get(key)
                if row is not None:
                    session.delete(row)
                    changed.append(key)
            session.add(
                AuditRecord(
                    ts=now,
                    actor=actor,
                    action="settings.update",
                    target="settings",
                    request_id=request_id,
                    detail={"set": dict(set_values), "reset": list(reset), "previous": previous},
                )
            )
            session.flush()
            rows = session.scalars(select(SettingsOverride).order_by(SettingsOverride.key)).all()
            return {row.key: _override_document(row) for row in rows}, sorted(changed)

    def list_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._read("audit_list") as session:
            rows = session.scalars(select(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit)).all()
            return [audit_document(r) for r in rows]

    def prune_audit(self, retention_days: int, *, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("audit_prune") as session:
            result = session.execute(delete(AuditRecord).where(AuditRecord.ts < cutoff))
            return int(getattr(result, "rowcount", 0) or 0)

    def audit_page(
        self,
        *,
        from_ts: str | None,
        to_ts: str | None,
        types: Sequence[str],
        limit: int,
        cursor: str | None = None,
    ) -> Page:
        """Audit actions and provider calls on one axis, (ts desc, type asc, ref asc).

        `ref` is the provider-call id or the action's integer id as text. The cursor is the triple
        of the last item returned, so each source resumes after it on its own.
        """
        after = decode_cursor(cursor, 3) if cursor else None
        chosen = tuple(types) or AUDIT_TYPES
        items: list[tuple[str, str, int | str, dict[str, Any]]] = []
        with self._read("audit_page") as session:
            if "provider_call" in chosen:
                query = select(ProviderCall)
                if from_ts:
                    query = query.where(ProviderCall.ts >= from_ts)
                if to_ts:
                    query = query.where(ProviderCall.ts <= to_ts)
                if after is not None:
                    query = query.where(
                        keyset_after(ProviderCall.ts, ProviderCall.id, "provider_call", after)
                    )
                rows = session.scalars(
                    query.order_by(ProviderCall.ts.desc(), ProviderCall.id).limit(limit + 1)
                )
                for row in rows:
                    doc = provider_call_document(row)
                    items.append((row.ts, "provider_call", row.id, {"provider_call": doc, "action": None}))
            if "action" in chosen:
                actions = select(AuditRecord)
                if from_ts:
                    actions = actions.where(AuditRecord.ts >= from_ts)
                if to_ts:
                    actions = actions.where(AuditRecord.ts <= to_ts)
                if after is not None:
                    c_ts, c_type, c_ref = (str(v) for v in after)
                    if c_type < "action":
                        actions = actions.where(AuditRecord.ts <= c_ts)
                    elif c_type > "action":
                        actions = actions.where(AuditRecord.ts < c_ts)
                    else:
                        if not c_ref.isdigit():
                            raise CursorError("invalid cursor")
                        actions = actions.where(
                            or_(
                                AuditRecord.ts < c_ts,
                                and_(AuditRecord.ts == c_ts, AuditRecord.id > int(c_ref)),
                            )
                        )
                for audit_row in session.scalars(
                    actions.order_by(AuditRecord.ts.desc(), AuditRecord.id).limit(limit + 1)
                ):
                    items.append(
                        (
                            audit_row.ts,
                            "action",
                            audit_row.id,
                            {"provider_call": None, "action": audit_document(audit_row)},
                        )
                    )
        ordered = sorted(items, key=lambda i: (i[1], i[2]))
        ordered = sorted(ordered, key=lambda i: i[0], reverse=True)
        page = ordered[:limit]
        out = [{"ts": ts, "type": kind, "ref": str(ref), **body} for ts, kind, ref, body in page]
        next_cursor = None
        if len(ordered) > limit:
            last = page[-1]
            next_cursor = encode_cursor([last[0], last[1], str(last[2])])
        return Page(out, next_cursor)

    # ------------------------------------------------------------ remediation jobs and provider calls

    def start_remediation(
        self,
        *,
        remediation_id: str,
        finding_id: str,
        grounded: bool,
        provider: str,
        model: str,
        prompt_version: str,
        requested_by: str,
        request_id: str | None,
        owner: str | None,
        per_finding: int,
        concurrent: int,
        stale_before: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Insert a queued job unless a limit is reached (LimitError). One transaction.

        Jobs still queued or running with `updated_at` before `stale_before` are failed first as
        `interrupted` (a replica that died mid-job), so they never block the limits forever.
        Returns (the new job, the jobs just failed as interrupted).

        Counting and inserting happen in one transaction that holds the start lock: core's write
        lock in this process, plus a transaction-scoped advisory lock on Postgres, so two replicas
        cannot both see room under a limit and both insert. Active incident analyses and fixes that
        are being planned count toward `concurrent` too (api.md, "Rate limits and safety").
        """
        now = self._clock()
        swept = self.sweep_remediations(stale_before=stale_before)  # kept even when a limit refuses
        with self._write("remediation_start") as session:
            lock_remediation_starts(session)
            active = session.scalars(
                select(Remediation)
                .where(Remediation.state.in_(ACTIVE_STATES))
                .order_by(Remediation.created_at.desc(), Remediation.id.desc())
            ).all()
            same = [r.id for r in active if r.finding_id == finding_id]
            if len(same) >= per_finding:
                raise LimitError("per_finding", same)
            others = [*self._active_analysis_ids(session), *fix_ops.active_ids(session)]
            if len(active) + len(others) >= concurrent:
                raise LimitError("concurrent", [*(r.id for r in active), *others])
            row = Remediation(
                id=remediation_id,
                finding_id=finding_id,
                state="queued",
                grounded=grounded,
                provider=provider,
                model=model,
                prompt_version=prompt_version,
                requested_by=requested_by,
                request_id=request_id,
                owner=owner,
                provider_calls=0,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return remediation_document(row), swept

    def sweep_remediations(self, *, stale_before: str | None) -> list[dict[str, Any]]:
        """Fail queued or running jobs as `interrupted` and return them.

        With `stale_before`, only jobs not updated since then (past their deadline). With None,
        every active job: only at start-up of a single-writer (SQLite) store, where no other
        process can be running one.
        """
        now = self._clock()
        with self._write("remediation_sweep") as session:
            query = select(Remediation).where(Remediation.state.in_(ACTIVE_STATES))
            if stale_before is not None:
                query = query.where(Remediation.updated_at < stale_before)
            swept = []
            for row in session.scalars(query).all():
                row.state, row.error = "failed", INTERRUPTED
                row.completed_at, row.updated_at = now, now
                swept.append(remediation_document(row))
            return swept

    def update_remediation(self, remediation_id: str, **values: Any) -> dict[str, Any] | None:
        """Set columns of a job that is still queued or running (unknown columns raise TypeError);
        `updated_at` follows.

        Returns None, changing nothing, when the job is missing or already finished: a job that a
        sweep failed as `interrupted` never flips back to running or completed.
        """
        allowed = set(Remediation.__table__.columns.keys()) - {"id", "finding_id", "created_at", "updated_at"}
        unknown = set(values) - allowed
        if unknown:
            raise TypeError(f"unknown remediation fields {sorted(unknown)}")
        with self._write("remediation_update") as session:
            row = session.get(Remediation, remediation_id)
            if row is None or row.state not in ACTIVE_STATES:
                return None
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_at = self._clock()
            session.flush()
            return remediation_document(row)

    def fail_active_remediations(self, ids: Sequence[str], error: str) -> list[dict[str, Any]]:
        """Fail the jobs among `ids` that are still queued or running (core stopping)."""
        if not ids:
            return []
        now = self._clock()
        with self._write("remediation_fail") as session:
            rows = session.scalars(
                select(Remediation).where(Remediation.id.in_(list(ids)), Remediation.state.in_(ACTIVE_STATES))
            ).all()
            for row in rows:
                row.state, row.error, row.completed_at, row.updated_at = "failed", error, now, now
            return [remediation_document(r) for r in rows]

    def get_remediation(self, remediation_id: str) -> dict[str, Any] | None:
        with self._read("remediation_get") as session:
            row = session.get(Remediation, remediation_id)
            return remediation_document(row) if row is not None else None

    def remediation_tries(self, remediation_id: str) -> list[dict[str, Any]]:
        """Every answer of a job with its checks (data-formats §6 "Second try"); [] when it has none."""
        with self._read("remediation_tries") as session:
            row = session.get(Remediation, remediation_id)
            return list(row.tries or []) if row is not None else []

    def list_remediations(self, finding_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """A finding's newest jobs first."""
        with self._read("remediation_list") as session:
            rows = session.scalars(
                select(Remediation)
                .where(Remediation.finding_id == finding_id)
                .order_by(Remediation.created_at.desc(), Remediation.id.desc())
                .limit(limit)
            ).all()
            return [remediation_document(r) for r in rows]

    # ------------------------------------------------------------ pull requests (revision 0011)

    def claim_pull_request(
        self, remediation_id: str, record: Mapping[str, Any], *, stale_before: str
    ) -> tuple[str, dict[str, Any] | None]:
        """Store `record` (a `creating` PullRequest) on a completed remediation unless it already has
        one, in one transaction: (outcome, the PullRequest now stored).

        Outcomes: `claimed`; `exists` (open, merged or closed); `in_progress` (another attempt is
        `creating` and was updated at or after `stale_before`); `missing` (no such remediation). A
        `failed` attempt, or a `creating` one older than `stale_before` (its replica stopped), is
        replaced. The write lock serialises claims in this process; on Postgres the row lock does
        across replicas.
        """
        with self._write("pull_request_claim") as session:
            query = select(Remediation).where(Remediation.id == remediation_id)
            if session.get_bind().dialect.name == "postgresql":
                query = query.with_for_update()
            row = session.scalars(query).first()
            if row is None:
                return "missing", None
            current = dict(row.pull_request) if row.pull_request else None
            if current is not None:
                state = current.get("state")
                if state in ("open", "merged", "closed"):
                    return "exists", current
                if state == "creating" and str(current.get("updated_at") or "") >= stale_before:
                    return "in_progress", current
            row.pull_request = dict(record)
            return "claimed", dict(record)

    def set_pull_request(self, remediation_id: str, record: Mapping[str, Any]) -> dict[str, Any] | None:
        """Replace a remediation's PullRequest; the remediation document, or None when it is gone."""
        with self._write("pull_request_set") as session:
            row = session.get(Remediation, remediation_id)
            if row is None:
                return None
            row.pull_request = dict(record)
            session.flush()
            return remediation_document(row)

    def add_provider_calls(self, records: Sequence[Mapping[str, Any]]) -> None:
        """Store ProviderCall documents and count them on their remediation or incident analysis
        (one transaction). A fix has no count: its calls are found by their `fix_id`."""
        if not records:
            return
        with self._write("provider_calls_add") as session:
            counts: dict[str, int] = {}
            analysis_counts: dict[str, int] = {}
            for doc in records:
                session.add(
                    ProviderCall(
                        id=str(doc["id"]),
                        ts=str(doc["ts"]),
                        kind=str(doc.get("kind") or "remediation"),
                        provider=str(doc["provider"]),
                        model=str(doc["model"]),
                        params=dict(doc.get("params") or {}),
                        prompt_sha256=str(doc["prompt_sha256"]),
                        prompt_redacted=str(doc["prompt_redacted"]),
                        response=doc.get("response"),
                        outcome=str(doc["outcome"]),
                        error=doc.get("error"),
                        latency_ms=int(doc.get("latency_ms") or 0),
                        tokens_in=doc.get("tokens_in"),
                        tokens_out=doc.get("tokens_out"),
                        cost_usd=doc.get("cost_usd"),
                        suggestion_id=doc.get("suggestion_id"),
                        analysis_id=doc.get("analysis_id"),
                        fix_id=doc.get("fix_id"),
                    )
                )
                if doc.get("suggestion_id"):
                    counts[str(doc["suggestion_id"])] = counts.get(str(doc["suggestion_id"]), 0) + 1
                if doc.get("analysis_id"):
                    key = str(doc["analysis_id"])
                    analysis_counts[key] = analysis_counts.get(key, 0) + 1
            for remediation_id, count in counts.items():
                row = session.get(Remediation, remediation_id)
                if row is not None:
                    row.provider_calls = row.provider_calls + count
            for analysis_id, count in analysis_counts.items():
                analysis = session.get(AnalysisRecord, analysis_id)
                if analysis is not None:
                    analysis.provider_calls = analysis.provider_calls + count

    def list_provider_calls(
        self,
        *,
        suggestion_id: str | None = None,
        analysis_id: str | None = None,
        fix_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._read("provider_calls_list") as session:
            query = select(ProviderCall)
            if suggestion_id is not None:
                query = query.where(ProviderCall.suggestion_id == suggestion_id)
            if analysis_id is not None:
                query = query.where(ProviderCall.analysis_id == analysis_id)
            if fix_id is not None:
                query = query.where(ProviderCall.fix_id == fix_id)
            rows = session.scalars(query.order_by(ProviderCall.seq).limit(limit)).all()
            return [provider_call_document(r) for r in rows]

    def last_provider_outcome(self) -> str | None:
        """How the last request to the model ended, for any feature. One that was cancelled says nothing
        about the model and does not count."""
        with self._read("provider_calls_last") as session:
            query = select(ProviderCall.outcome).where(ProviderCall.outcome != "cancelled")
            return session.scalars(query.order_by(ProviderCall.seq.desc()).limit(1)).first()

    def prune_provider_calls(self, retention_days: int, *, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("provider_calls_prune") as session:
            result = session.execute(delete(ProviderCall).where(ProviderCall.ts < cutoff))
            return int(getattr(result, "rowcount", 0) or 0)

    def prune_remediations(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Delete finished jobs (completed or failed) older than the retention; never active ones."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("remediations_prune") as session:
            result = session.execute(
                delete(Remediation).where(
                    Remediation.state.not_in(ACTIVE_STATES),
                    Remediation.completed_at.is_not(None),
                    Remediation.completed_at < cutoff,
                )
            )
            return int(getattr(result, "rowcount", 0) or 0)

    def timeline_remediations(
        self, *, from_ts: str, to_ts: str, after: Sequence[Any] | None, limit: int
    ) -> list[tuple[dict[str, Any], str | None]]:
        """(finished job, the finding's object key or None) in the window, in timeline order."""
        with self._read("timeline_remediations") as session:
            query = (
                select(Remediation, Finding.object_key)
                .outerjoin(Finding, Finding.id == Remediation.finding_id)
                .where(
                    Remediation.completed_at.is_not(None),
                    Remediation.completed_at >= from_ts,
                    Remediation.completed_at <= to_ts,
                )
            )
            if after is not None:
                query = query.where(
                    keyset_after(Remediation.completed_at, Remediation.id, "remediation", after)
                )
            rows = session.execute(
                query.order_by(Remediation.completed_at.desc(), Remediation.id).limit(limit)
            ).all()
            return [(remediation_document(row), key) for row, key in rows]

    # ------------------------------------------------------------ incident analyses (api.md)

    @staticmethod
    def _active_analysis_ids(session: Session) -> list[str]:
        return list(
            session.scalars(
                select(AnalysisRecord.id)
                .where(AnalysisRecord.state.in_(ACTIVE_STATES))
                .order_by(AnalysisRecord.created_at.desc(), AnalysisRecord.id.desc())
            )
        )

    def start_analysis(
        self,
        *,
        analysis_id: str,
        incident_id: str,
        provider: str,
        model: str,
        prompt_version: str,
        prompt_sha256: str,
        trigger: str,
        requested_by: str,
        request_id: str | None,
        owner: str | None,
        pack: Mapping[str, Any] | None,
        per_incident: int,
        concurrent: int,
        stale_before: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        """Queue an incident analysis, or answer the one that already covers the same evidence.

        Returns (the job, the jobs just failed as interrupted, reused). In one transaction under the
        remediation start lock:

        1. an analysis of this incident with the same `prompt_sha256`, provider and model that is
           queued, running, or completed with outcome `ok` or `insufficient_context` is returned as
           it is (`reused`: no new job, no provider call);
        2. otherwise `per_incident` active analyses of the incident raise LimitError("per_incident"),
           and `concurrent` active remediation and analysis jobs and fixes that are being planned
           together LimitError("concurrent");
        3. otherwise the job is inserted and its id appended to the incident's `analyses` link.

        Analyses still active with `updated_at` before `stale_before` are failed first as
        `interrupted` (kept even when a limit refuses).
        """
        now = self._clock()
        swept = self.sweep_analyses(stale_before=stale_before)
        with self._write("analysis_start") as session:
            lock_remediation_starts(session)
            earlier = session.scalars(
                select(AnalysisRecord)
                .where(
                    AnalysisRecord.incident_id == incident_id,
                    AnalysisRecord.prompt_sha256 == prompt_sha256,
                    AnalysisRecord.provider == provider,
                    AnalysisRecord.model == model,
                    or_(
                        AnalysisRecord.state.in_(ACTIVE_STATES),
                        and_(
                            AnalysisRecord.state == "completed",
                            AnalysisRecord.outcome.in_(("ok", "insufficient_context")),
                        ),
                    ),
                )
                .order_by(AnalysisRecord.created_at.desc(), AnalysisRecord.id.desc())
                .limit(1)
            ).first()
            if earlier is not None:
                return analysis_document(earlier), swept, True
            active = session.execute(
                select(AnalysisRecord.id, AnalysisRecord.incident_id)
                .where(AnalysisRecord.state.in_(ACTIVE_STATES))
                .order_by(AnalysisRecord.created_at.desc(), AnalysisRecord.id.desc())
            ).all()
            mine = [str(i) for i, incident in active if incident == incident_id]
            if len(mine) >= per_incident:
                raise LimitError("per_incident", mine)
            remediations = list(
                session.scalars(
                    select(Remediation.id)
                    .where(Remediation.state.in_(ACTIVE_STATES))
                    .order_by(Remediation.created_at.desc(), Remediation.id.desc())
                )
            )
            others = [*remediations, *fix_ops.active_ids(session)]
            if len(active) + len(others) >= concurrent:
                raise LimitError("concurrent", [*(str(i) for i, _ in active), *others])
            row = AnalysisRecord(
                id=analysis_id,
                incident_id=incident_id,
                state="queued",
                outcome=None,
                trigger=trigger,
                provider=provider,
                model=model,
                prompt_version=prompt_version,
                prompt_sha256=prompt_sha256,
                requested_by=requested_by,
                request_id=request_id,
                owner=owner,
                pack=dict(pack) if pack is not None else None,
                provider_calls=0,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            last = session.scalar(
                select(func.max(IncidentLink.position)).where(
                    IncidentLink.incident_id == incident_id, IncidentLink.kind == "analysis"
                )
            )
            session.add(
                IncidentLink(
                    incident_id=incident_id,
                    kind="analysis",
                    ref=analysis_id,
                    position=0 if last is None else int(last) + 1,
                )
            )
            session.flush()
            return analysis_document(row), swept, False

    def sweep_analyses(self, *, stale_before: str | None) -> list[dict[str, Any]]:
        """Fail queued or running analyses as `interrupted` and return them (as `sweep_remediations`)."""
        now = self._clock()
        with self._write("analysis_sweep") as session:
            query = select(AnalysisRecord).where(AnalysisRecord.state.in_(ACTIVE_STATES))
            if stale_before is not None:
                query = query.where(AnalysisRecord.updated_at < stale_before)
            swept = []
            for row in session.scalars(query).all():
                row.state, row.error = "failed", INTERRUPTED
                row.completed_at, row.updated_at = now, now
                swept.append(analysis_document(row))
            return swept

    def update_analysis(self, analysis_id: str, **values: Any) -> dict[str, Any] | None:
        """Set columns of an analysis that is still queued or running (unknown columns raise
        TypeError); `updated_at` follows. None, changing nothing, when it is missing or finished."""
        allowed = set(AnalysisRecord.__table__.columns.keys()) - {
            "id",
            "incident_id",
            "prompt_sha256",
            "created_at",
            "updated_at",
        }
        unknown = set(values) - allowed
        if unknown:
            raise TypeError(f"unknown analysis fields {sorted(unknown)}")
        with self._write("analysis_update") as session:
            row = session.get(AnalysisRecord, analysis_id)
            if row is None or row.state not in ACTIVE_STATES:
                return None
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_at = self._clock()
            session.flush()
            return analysis_document(row)

    def fail_active_analyses(self, ids: Sequence[str], error: str) -> list[dict[str, Any]]:
        """Fail the analyses among `ids` that are still queued or running (core stopping)."""
        if not ids:
            return []
        now = self._clock()
        with self._write("analysis_fail") as session:
            rows = session.scalars(
                select(AnalysisRecord).where(
                    AnalysisRecord.id.in_(list(ids)), AnalysisRecord.state.in_(ACTIVE_STATES)
                )
            ).all()
            for row in rows:
                row.state, row.error, row.completed_at, row.updated_at = "failed", error, now, now
            return [analysis_document(r) for r in rows]

    def get_analysis(self, analysis_id: str) -> dict[str, Any] | None:
        with self._read("analysis_get") as session:
            row = session.get(AnalysisRecord, analysis_id)
            return analysis_document(row) if row is not None else None

    def list_analyses(self, incident_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """An incident's newest analyses first."""
        with self._read("analysis_list") as session:
            rows = session.scalars(
                select(AnalysisRecord)
                .where(AnalysisRecord.incident_id == incident_id)
                .order_by(AnalysisRecord.created_at.desc(), AnalysisRecord.id.desc())
                .limit(limit)
            ).all()
            return [analysis_document(r) for r in rows]

    def prune_analyses(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Delete finished analyses completed before the cutoff, with their incident link; never
        active ones."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("analyses_prune") as session:
            ids = list(
                session.scalars(
                    select(AnalysisRecord.id).where(
                        AnalysisRecord.state.not_in(ACTIVE_STATES),
                        AnalysisRecord.completed_at.is_not(None),
                        AnalysisRecord.completed_at < cutoff,
                    )
                )
            )
            for chunk in _chunks(ids):
                session.execute(
                    delete(IncidentLink).where(
                        IncidentLink.kind == "analysis", IncidentLink.ref.in_(list(chunk))
                    )
                )
                session.execute(delete(AnalysisRecord).where(AnalysisRecord.id.in_(list(chunk))))
            return len(ids)

    # ------------------------------------------------------------ runtime detections

    def add_detections(self, records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Insert §5 documents in one transaction; skip ids already stored.

        Returns the documents that were new, in input order. Duplicates within the batch count once.
        """
        if not records:
            return []
        now = self._clock()
        unique: dict[str, Mapping[str, Any]] = {}
        for doc in records:
            unique.setdefault(str(doc["id"]), doc)
        with self._write("detections_add") as session:
            existing = set(session.scalars(select(Detection.id).where(Detection.id.in_(list(unique)))))
            fresh = [doc for detection_id, doc in unique.items() if detection_id not in existing]
            if fresh:
                rows = [_detection_row(doc, now) for doc in fresh]
                insert = postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
                session.execute(insert(Detection).on_conflict_do_nothing(index_elements=["id"]), rows)
        return [dict(doc) for doc in fresh]

    def get_detection(self, detection_id: str) -> dict[str, Any] | None:
        with self._read("detection_get") as session:
            row = session.get(Detection, detection_id)
            return detection_document(row) if row is not None else None

    def list_detections(self, flt: DetectionFilter, *, limit: int, cursor: str | None = None) -> Page:
        """Newest first, ordered by (ts desc, id asc); the cursor is that pair."""
        with self._read("detection_list") as session:
            query = select(Detection)
            if flt.entity_kind:
                query = query.where(Detection.entity_kind == flt.entity_kind)
            if flt.entity is not None:
                query = query.where(Detection.entity == flt.entity)
            if flt.detector:
                query = query.where(Detection.detector == flt.detector)
            if flt.feature:
                query = query.where(Detection.features.like(f"%|{_escape_like(flt.feature)}|%", escape="\\"))
            if flt.min_risk is not None:
                query = query.where(Detection.risk >= flt.min_risk)
            if flt.from_ts:
                query = query.where(Detection.ts >= flt.from_ts)
            if flt.to_ts:
                query = query.where(Detection.ts <= flt.to_ts)
            if flt.rollout_id:
                query = query.where(Detection.rollout_id == flt.rollout_id)
            if flt.step_id:
                query = query.where(Detection.step_id == flt.step_id)
            if flt.mode:
                query = query.where(Detection.mode == flt.mode)
            if cursor:
                ts, detection_id = decode_cursor(cursor, 2)
                query = query.where(
                    or_(
                        Detection.ts < str(ts),
                        and_(Detection.ts == str(ts), Detection.id > str(detection_id)),
                    )
                )
            rows = session.scalars(query.order_by(Detection.ts.desc(), Detection.id).limit(limit + 1)).all()
            items = [detection_document(r) for r in rows[:limit]]
            next_cursor = (
                encode_cursor([rows[limit - 1].ts, rows[limit - 1].id]) if len(rows) > limit else None
            )
            return Page(items, next_cursor)

    def prune_detections(self, retention_days: int, *, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("detections_prune") as session:
            result = session.execute(delete(Detection).where(Detection.ts < cutoff))
            return int(getattr(result, "rowcount", 0) or 0)

    def node_detections(self, node: str, *, since_ts: str, limit: int = 20) -> list[dict[str, Any]]:
        """The node's detections since `since_ts`, newest first."""
        with self._read("detection_node") as session:
            rows = session.scalars(
                select(Detection)
                .where(Detection.entity_kind == "node", Detection.entity == node, Detection.ts >= since_ts)
                .order_by(Detection.ts.desc(), Detection.id)
                .limit(limit)
            ).all()
            return [detection_document(r) for r in rows]

    def detection_stats_by_node(self, *, since_ts: str) -> dict[str, tuple[int, float]]:
        """node -> (detections since `since_ts`, highest risk)."""
        with self._read("detection_stats") as session:
            rows = session.execute(
                select(Detection.entity, func.count(), func.max(Detection.risk))
                .where(Detection.entity_kind == "node", Detection.ts >= since_ts)
                .group_by(Detection.entity)
            ).all()
            return {str(entity): (int(count), float(top)) for entity, count, top in rows}

    def detection_counts(self, *, since_ts: str, investigate: float, pause: float) -> dict[str, int]:
        """Detections since `since_ts` (all have risk >= 0.3) and those past the thresholds."""
        with self._read("detection_counts") as session:
            total, high, top = session.execute(
                select(
                    func.count(),
                    func.coalesce(func.sum(case((Detection.risk >= investigate, 1), else_=0)), 0),
                    func.coalesce(func.sum(case((Detection.risk >= pause, 1), else_=0)), 0),
                ).where(Detection.ts >= since_ts)
            ).one()
            return {"last_24h": int(total), "investigate": int(high), "pause": int(top)}

    def recent_detections(self, *, since_ts: str, min_risk: float, limit: int) -> list[dict[str, Any]]:
        """§5 documents with risk at least `min_risk` whose `ts` is at or after `since_ts`, or late
        ones (§5 "Late windows") whose `evaluated_at` is: the incident controller's detection input
        (data-formats §9, "Core"). Newest `ts` first (then id), at most `limit`."""
        with self._read("detection_recent") as session:
            rows = session.scalars(
                select(Detection)
                .where(
                    Detection.risk >= min_risk,
                    or_(
                        Detection.ts >= since_ts,
                        and_(Detection.late.is_(True), Detection.evaluated_at >= since_ts),
                    ),
                )
                .order_by(Detection.ts.desc(), Detection.id)
                .limit(limit)
            ).all()
            return [detection_document(r) for r in rows]

    def flag_sources(self, *, since_ts: str, min_risk: float) -> list[dict[str, Any]]:
        """Detections since `since_ts` with risk at least `min_risk`, newest first, as
        `{ts, entity_kind, risk, contributing_signals}`: what the runtime engine flags in fits
        (`RuntimeEngine.restore_flags`). At most `FLAG_SOURCE_ROWS`; the oldest are dropped first."""
        with self._read("flag_sources") as session:
            rows = session.execute(
                select(Detection.ts, Detection.entity_kind, Detection.risk, Detection.contributing_signals)
                .where(Detection.ts >= since_ts, Detection.risk >= min_risk)
                .order_by(Detection.ts.desc(), Detection.id)
                .limit(FLAG_SOURCE_ROWS)
            ).all()
        return [
            {
                "ts": str(ts),
                "entity_kind": str(kind),
                "risk": float(risk),
                "contributing_signals": signals or [],
            }
            for ts, kind, risk, signals in rows
        ]

    def timeline_detections(
        self, *, from_ts: str, to_ts: str, gap_seconds: float, after: Sequence[Any] | None, limit: int
    ) -> list[dict[str, Any]]:
        """Episode starts in the window, in timeline order (ts desc, id asc), after the cursor.

        An episode is consecutive detections for the same (detector, entity kind, entity, top
        contributing feature); one more than `gap_seconds` after the previous starts a new episode.
        A detection that starts an episode inside the window has its predecessor (if any) at most
        `gap_seconds` earlier, so reading that far back before `from_ts` is enough.

        The database finds the starts (`episode_starts`: `LAG()` over each episode key, SQLite 3.25+
        and Postgres) and returns only them, newest first and at most `limit`, so no read cap can
        drop the newest rows of a busy window.
        """
        statement = episode_starts(
            from_ts=from_ts, to_ts=to_ts, gap_seconds=gap_seconds, after=after, limit=limit
        )
        with self._read("timeline_detections") as session:
            rows = session.execute(statement).all()
        return [
            {
                "id": str(detection_id),
                "ts": str(ts),
                "detector": str(detector),
                "entity_kind": str(kind),
                "entity": str(entity),
                "feature": str(feature or ""),
                "risk": float(risk),
            }
            for detection_id, ts, detector, kind, entity, feature, risk in rows
        ]

    # ------------------------------------------------------------ rollouts

    def rollout_rows(self) -> list[dict[str, Any]]:
        """Every stored rollout with all columns, oldest start first (retention keeps them few)."""
        with self._read("rollout_rows") as session:
            rows = session.scalars(select(Rollout).order_by(Rollout.started_at, Rollout.id)).all()
            return [rollout_row(r) for r in rows]

    def get_rollout_row(self, rollout_id: str) -> dict[str, Any] | None:
        with self._read("rollout_get") as session:
            row = session.get(Rollout, rollout_id)
            return rollout_row(row) if row is not None else None

    def save_rollout(
        self,
        values: Mapping[str, Any],
        steps: Sequence[Mapping[str, Any]] = (),
        recommendation: Mapping[str, Any] | None = None,
    ) -> None:
        """Upsert one rollout, its steps and this window's recommendation in one transaction.

        `values` holds `id` and the columns to set (all required columns for a new rollout). Steps
        are inserted or updated by id. The recommendation is inserted once per (rollout, `ts`): a
        window scored again keeps its first row. Nothing is ever deleted here: a new RolloutMonitor
        under an old name has its own id (data-formats §5 `rollout_id`), so it never meets the
        older rollout's rows.
        """
        now = self._clock()
        rollout_id = str(values["id"])
        with self._write("rollout_save") as session:
            row = session.get(Rollout, rollout_id)
            fields = {k: v for k, v in values.items() if k in ROLLOUT_COLUMNS and k != "id"}
            fields.pop("created_at", None)
            fields.pop("updated_at", None)
            if row is None:
                session.add(Rollout(id=rollout_id, created_at=now, updated_at=now, **fields))
            else:
                for key, value in fields.items():
                    setattr(row, key, value)
                row.updated_at = now
            if steps:
                wanted = {str(s["id"]): s for s in steps}
                existing = {
                    r.id: r
                    for r in session.scalars(
                        select(RolloutStepRecord).where(
                            RolloutStepRecord.rollout_id == rollout_id,
                            RolloutStepRecord.id.in_(list(wanted)),
                        )
                    )
                }
                for step_id, step in wanted.items():
                    record = existing.get(step_id)
                    current = (
                        str(step["kind"]),
                        str(step["node"]),
                        str(step["ts_start"]),
                        step.get("ts_end"),
                    )
                    if record is None:
                        session.add(
                            RolloutStepRecord(
                                rollout_id=rollout_id,
                                id=step_id,
                                kind=current[0],
                                node=current[1],
                                ts_start=current[2],
                                ts_end=current[3],
                                created_at=now,
                                updated_at=now,
                            )
                        )
                    elif (record.kind, record.node, record.ts_start, record.ts_end) != current:
                        record.kind, record.node, record.ts_start, record.ts_end = current
                        record.updated_at = now
            ts = (recommendation or {}).get("ts")
            if recommendation is not None and ts:
                stored = session.scalar(
                    select(RecommendationRecord.seq).where(
                        RecommendationRecord.rollout_id == rollout_id, RecommendationRecord.ts == str(ts)
                    )
                )
                if stored is None:
                    hysteresis = recommendation.get("hysteresis") or {}
                    session.add(
                        RecommendationRecord(
                            rollout_id=rollout_id,
                            ts=str(ts),
                            action=str(recommendation["action"]),
                            risk=float(recommendation["risk"]),
                            state=str(hysteresis.get("state") or recommendation["action"]),
                            since=hysteresis.get("since"),
                            reasons=list(recommendation.get("reasons") or []),
                            created_at=now,
                        )
                    )

    def update_rollout(self, rollout_id: str, **values: Any) -> dict[str, Any] | None:
        """Set some columns of a stored rollout; None when it is not stored."""
        with self._write("rollout_update") as session:
            row = session.get(Rollout, rollout_id)
            if row is None:
                return None
            for key, value in values.items():
                if key in ROLLOUT_COLUMNS and key not in ("id", "created_at", "updated_at"):
                    setattr(row, key, value)
            row.updated_at = self._clock()
            return rollout_row(row)

    def list_rollouts(self, *, phases: Sequence[str] = (), limit: int, cursor: str | None = None) -> Page:
        """Newest first by (started_at desc, id asc); the cursor is that pair."""
        with self._read("rollout_list") as session:
            query = select(Rollout)
            if phases:
                query = query.where(Rollout.phase.in_(list(phases)))
            if cursor:
                started, rollout_id = decode_cursor(cursor, 2)
                query = query.where(
                    or_(
                        Rollout.started_at < str(started),
                        and_(Rollout.started_at == str(started), Rollout.id > str(rollout_id)),
                    )
                )
            rows = session.scalars(
                query.order_by(Rollout.started_at.desc(), Rollout.id).limit(limit + 1)
            ).all()
            items = [rollout_summary(rollout_row(r)) for r in rows[:limit]]
            next_cursor = (
                encode_cursor([rows[limit - 1].started_at, rows[limit - 1].id]) if len(rows) > limit else None
            )
            return Page(items, next_cursor)

    def rollout_steps(self, rollout_id: str) -> list[dict[str, Any]]:
        """The rollout's stored steps, oldest first (data-formats §5 order)."""
        with self._read("rollout_steps") as session:
            rows = session.scalars(
                select(RolloutStepRecord).where(RolloutStepRecord.rollout_id == rollout_id)
            ).all()
            return sorted((step_document(r) for r in rows), key=_step_key)

    def open_rollout_steps(self, rollout_id: str) -> list[dict[str, str]]:
        """`{kind, node}` of the rollout's steps that have not ended (`GET /map`)."""
        with self._read("rollout_open_steps") as session:
            rows = session.execute(
                select(RolloutStepRecord.kind, RolloutStepRecord.node).where(
                    RolloutStepRecord.rollout_id == rollout_id, RolloutStepRecord.ts_end.is_(None)
                )
            ).all()
        return [{"kind": kind, "node": node} for kind, node in rows]

    def rollout_history(self, rollout_id: str, *, limit: int = ROLLOUT_HISTORY_LIMIT) -> list[dict[str, Any]]:
        """The latest `limit` recommendations of the rollout, oldest first."""
        with self._read("rollout_history") as session:
            rows = session.scalars(
                select(RecommendationRecord)
                .where(RecommendationRecord.rollout_id == rollout_id)
                .order_by(RecommendationRecord.ts.desc())
                .limit(limit)
            ).all()
            return [recommendation_document(r) for r in reversed(rows)]

    def count_rollouts(self, phase: str = "Watching") -> int:
        with self._read("rollout_count") as session:
            return int(session.scalar(select(func.count()).where(Rollout.phase == phase)) or 0)

    def prune_rollouts(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Delete rollouts that ended before the cutoff (with their steps and history), and every
        recommendation row older than it. Returns the number of rollouts deleted."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("rollout_prune") as session:
            ended = func.coalesce(Rollout.ended_at, Rollout.updated_at)
            ids = list(session.scalars(select(Rollout.id).where(Rollout.phase != "Watching", ended < cutoff)))
            if ids:
                session.execute(delete(RolloutStepRecord).where(RolloutStepRecord.rollout_id.in_(ids)))
                session.execute(delete(RecommendationRecord).where(RecommendationRecord.rollout_id.in_(ids)))
                session.execute(delete(Rollout).where(Rollout.id.in_(ids)))
            session.execute(delete(RecommendationRecord).where(RecommendationRecord.ts < cutoff))
            return len(ids)

    def timeline_steps(
        self, *, from_ts: str, to_ts: str, after: Sequence[Any] | None, limit: int
    ) -> list[dict[str, Any]]:
        """Step starts in the window, in timeline order (ts desc, id asc), after the cursor.

        A step stored under two rollouts (one superseded the other) is one item, under the older
        rollout: the earliest `started_at`, the smaller id on a tie (api.md, "Phasing"). The step id
        is a hash of its kind, node and start, so one id is one step whatever rollout holds it. A
        step whose rollout row is gone sorts last and keeps its rollout id, without versions.
        """
        with self._read("timeline_steps") as session:
            # The partition is one step id; every row of it has the same start, so the cursor can
            # be applied before ranking.
            where = [RolloutStepRecord.ts_start >= from_ts, RolloutStepRecord.ts_start <= to_ts]
            if after is not None:
                where.append(keyset_after(RolloutStepRecord.ts_start, RolloutStepRecord.id, "step", after))
            started = func.coalesce(Rollout.started_at, "9999-12-31T23:59:59Z")
            ranked = (
                select(
                    RolloutStepRecord.id.label("id"),
                    RolloutStepRecord.kind.label("kind"),
                    RolloutStepRecord.node.label("node"),
                    RolloutStepRecord.ts_start.label("ts_start"),
                    RolloutStepRecord.rollout_id.label("rollout_id"),
                    Rollout.from_version.label("from_version"),
                    Rollout.to_version.label("to_version"),
                    func.row_number()
                    .over(partition_by=RolloutStepRecord.id, order_by=(started, RolloutStepRecord.rollout_id))
                    .label("rank"),
                )
                .outerjoin(Rollout, Rollout.id == RolloutStepRecord.rollout_id)
                .where(*where)
                .subquery()
            )
            rows = session.execute(
                select(
                    ranked.c.id,
                    ranked.c.kind,
                    ranked.c.node,
                    ranked.c.ts_start,
                    ranked.c.rollout_id,
                    ranked.c.from_version,
                    ranked.c.to_version,
                )
                .where(ranked.c.rank == 1)
                .order_by(ranked.c.ts_start.desc(), ranked.c.id)
                .limit(limit)
            ).all()
        out = []
        for step_id, kind, node, ts_start, rollout_id, from_version, to_version in rows:
            out.append(
                {
                    "id": str(step_id),
                    "kind": str(kind),
                    "node": str(node),
                    "ts_start": str(ts_start),
                    "rollout_id": str(rollout_id),
                    "from_version": str(from_version or ""),
                    "to_version": str(to_version or ""),
                }
            )
        return out

    # ------------------------------------------------------------ incidents (data-formats §9)

    @staticmethod
    def _incident_links(session: Session, ids: Sequence[str]) -> dict[str, dict[str, list[str]]]:
        out: dict[str, dict[str, list[str]]] = {i: {} for i in ids}
        for chunk in _chunks(list(ids)):
            rows = session.execute(
                select(IncidentLink.incident_id, IncidentLink.kind, IncidentLink.ref)
                .where(IncidentLink.incident_id.in_(list(chunk)))
                .order_by(IncidentLink.incident_id, IncidentLink.kind, IncidentLink.position)
            ).all()
            for incident_id, kind, ref in rows:
                out[str(incident_id)].setdefault(str(kind), []).append(str(ref))
        return out

    @staticmethod
    def _incident_triggers(session: Session, ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {i: [] for i in ids}
        for chunk in _chunks(list(ids)):
            rows = session.scalars(
                select(IncidentTriggerRecord)
                .where(IncidentTriggerRecord.incident_id.in_(list(chunk)))
                .order_by(IncidentTriggerRecord.ts, IncidentTriggerRecord.kind, IncidentTriggerRecord.ref)
            ).all()
            for row in rows:
                out[row.incident_id].append({"kind": row.kind, "ref": row.ref, "ts": row.ts})
        return out

    def _incident_documents(self, session: Session, rows: Sequence[IncidentRecord]) -> list[dict[str, Any]]:
        ids = [r.id for r in rows]
        links = self._incident_links(session, ids)
        triggers = self._incident_triggers(session, ids)
        return [incident_document(r, links[r.id], triggers[r.id]) for r in rows]

    def save_incidents(self, docs: Sequence[Mapping[str, Any]]) -> None:
        """Upsert §9 documents in one transaction: the row, its triggers (only the differences are
        written) and its links (replaced when they changed).

        Analysis links are only ever added here: the stored ones are kept, in order, and a
        document's analysis ids that are not stored yet follow them. The controller's documents do
        not know about analysis jobs another replica started (`start_analysis` links those), so a
        re-save must never drop them; retention removes them with their analysis."""
        if not docs:
            return
        now = self._clock()
        with self._write("incidents_save") as session:
            for doc in docs:
                incident_id = str(doc["id"])
                triggers: dict[tuple[str, str], str] = {}
                for trigger in doc.get("triggers") or ():
                    triggers.setdefault(
                        (str(trigger["kind"]), str(trigger["ref"])), str(trigger.get("ts") or "")
                    )
                values = _incident_values(doc, len(triggers))
                row = session.get(IncidentRecord, incident_id)
                if row is None:
                    session.add(IncidentRecord(id=incident_id, created_at=now, updated_at=now, **values))
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
                    row.updated_at = now
                stored = {
                    (str(t.kind), str(t.ref)): t
                    for t in session.scalars(
                        select(IncidentTriggerRecord).where(IncidentTriggerRecord.incident_id == incident_id)
                    )
                }
                for trigger_key, record in stored.items():
                    if trigger_key not in triggers:
                        session.delete(record)
                    elif record.ts != triggers[trigger_key]:
                        record.ts = triggers[trigger_key]
                for (kind, ref), ts in triggers.items():
                    if (kind, ref) not in stored:
                        session.add(IncidentTriggerRecord(incident_id=incident_id, kind=kind, ref=ref, ts=ts))
                current = sorted(
                    (str(k), str(r), int(p))
                    for k, r, p in session.execute(
                        select(IncidentLink.kind, IncidentLink.ref, IncidentLink.position).where(
                            IncidentLink.incident_id == incident_id
                        )
                    ).all()
                )
                stored_analyses = [r for k, r, _ in sorted(current, key=lambda c: c[2]) if k == "analysis"]
                wanted: list[tuple[str, str, int]] = []
                for kind, name in INCIDENT_LINKS:
                    refs = list(dict.fromkeys(str(r) for r in doc.get(name) or ()))
                    if kind == "analysis":
                        refs = list(dict.fromkeys([*stored_analyses, *refs]))
                    wanted.extend((kind, ref, position) for position, ref in enumerate(refs))
                if current != sorted(wanted):
                    session.execute(delete(IncidentLink).where(IncidentLink.incident_id == incident_id))
                    session.add_all(
                        IncidentLink(incident_id=incident_id, kind=k, ref=r, position=p) for k, r, p in wanted
                    )

    def touch_incidents(self, seen: Mapping[str, str]) -> None:
        """Set `last_signal_at` of stored incidents (id -> time): the cheap per-evaluation upsert."""
        groups: dict[str, list[str]] = {}
        for incident_id, ts in seen.items():
            groups.setdefault(str(ts), []).append(str(incident_id))
        if not groups:
            return
        with self._write("incidents_touch") as session:
            for ts, ids in groups.items():
                for chunk in _chunks(ids):
                    session.execute(
                        update(IncidentRecord)
                        .where(IncidentRecord.id.in_(list(chunk)))
                        .values(last_signal_at=ts)
                    )

    def incidents_for_restore(self, *, resolved_since: str) -> list[dict[str, Any]]:
        """§9 documents of the open incidents and those resolved at or after `resolved_since`."""
        with self._read("incidents_restore") as session:
            rows = session.scalars(
                select(IncidentRecord)
                .where(
                    or_(
                        IncidentRecord.state == "open",
                        and_(
                            IncidentRecord.state == "resolved", IncidentRecord.resolved_at >= resolved_since
                        ),
                    )
                )
                .order_by(IncidentRecord.opened_at, IncidentRecord.id)
            ).all()
            return self._incident_documents(session, rows)

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._read("incident_get") as session:
            row = session.get(IncidentRecord, incident_id)
            return self._incident_documents(session, [row])[0] if row is not None else None

    def list_incidents(self, flt: IncidentFilter, *, limit: int, cursor: str | None = None) -> Page:
        """IncidentSummary documents, newest first by (opened_at desc, id asc); the cursor is that pair."""
        with self._read("incident_list") as session:
            query = select(IncidentRecord)
            if flt.states:
                query = query.where(IncidentRecord.state.in_(list(flt.states)))
            if flt.types:
                query = query.where(IncidentRecord.type.in_(list(flt.types)))
            if flt.severities:
                query = query.where(IncidentRecord.severity.in_(list(flt.severities)))
            if flt.namespace is not None:
                query = query.where(IncidentRecord.namespace == flt.namespace)
            if flt.entity_kind:
                query = query.where(IncidentRecord.entity_kind == flt.entity_kind)
            if flt.entity is not None:
                query = query.where(IncidentRecord.entity_key == flt.entity)
            if flt.maintenance is not None:
                query = query.where(IncidentRecord.during_maintenance == flt.maintenance)
            if cursor:
                opened, incident_id = decode_cursor(cursor, 2)
                query = query.where(
                    or_(
                        IncidentRecord.opened_at < str(opened),
                        and_(IncidentRecord.opened_at == str(opened), IncidentRecord.id > str(incident_id)),
                    )
                )
            rows = session.scalars(
                query.order_by(IncidentRecord.opened_at.desc(), IncidentRecord.id).limit(limit + 1)
            ).all()
            page = list(rows[:limit])
            links = self._incident_links(session, [r.id for r in page])
            items = [incident_document(r, links[r.id], None) for r in page]
            next_cursor = (
                encode_cursor([rows[limit - 1].opened_at, rows[limit - 1].id]) if len(rows) > limit else None
            )
            return Page(items, next_cursor)

    def incident_counts(self) -> dict[str, int]:
        """The overview's `incidents`: open incidents and those of them at `critical`."""
        with self._read("incident_counts") as session:
            total, critical = session.execute(
                select(
                    func.count(),
                    func.coalesce(func.sum(case((IncidentRecord.severity == "critical", 1), else_=0)), 0),
                ).where(IncidentRecord.state == "open")
            ).one()
            return {"open": int(total), "critical": int(critical)}

    def open_incident_refs(self) -> list[dict[str, Any]]:
        """`{id, type, severity, entity_kind, entity_key}` of every open incident (`GET /map`)."""
        columns = (
            IncidentRecord.id,
            IncidentRecord.type,
            IncidentRecord.severity,
            IncidentRecord.entity_kind,
            IncidentRecord.entity_key,
        )
        with self._read("incident_refs") as session:
            rows = session.execute(select(*columns).where(IncidentRecord.state == "open")).mappings()
            return [dict(row) for row in rows]

    def open_incident_counts_by_entity(self, keys: Sequence[str]) -> dict[str, int]:
        """Open incidents per entity key, for these keys only (`GET /workloads`)."""
        counts: dict[str, int] = {}
        with self._read("incident_counts_entity") as session:
            for chunk in _chunks(sorted(set(keys))):
                rows = session.execute(
                    select(IncidentRecord.entity_key, func.count())
                    .where(IncidentRecord.state == "open", IncidentRecord.entity_key.in_(chunk))
                    .group_by(IncidentRecord.entity_key)
                ).all()
                counts.update({str(key): int(count) for key, count in rows})
        return counts

    def timeline_incidents(
        self, *, from_ts: str, to_ts: str, after: Sequence[Any] | None, limit: int
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """(ts, "opened" | "reopened" | "resolved", incident) in the window, in timeline order, after
        the cursor. The incident is `{id, entity, type, severity}`."""
        out: list[tuple[str, str, dict[str, Any]]] = []
        columns = (
            ("opened", IncidentRecord.opened_at),
            ("reopened", IncidentRecord.reopened_at),
            ("resolved", IncidentRecord.resolved_at),
        )
        with self._read("timeline_incidents") as session:
            for event, column in columns:
                query = select(IncidentRecord).where(column.is_not(None), column >= from_ts, column <= to_ts)
                if after is not None:
                    query = query.where(keyset_after(column, IncidentRecord.id, "incident", after))
                rows = session.scalars(query.order_by(column.desc(), IncidentRecord.id).limit(limit)).all()
                out.extend(
                    (
                        str(getattr(r, column.key)),
                        event,
                        {
                            "id": r.id,
                            "entity": {"kind": r.entity_kind, "key": r.entity_key},
                            "type": r.type,
                            "severity": r.severity,
                        },
                    )
                    for r in rows
                )
        return out

    def prune_incidents(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Delete incidents resolved before the cutoff, with their triggers and links."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("incidents_prune") as session:
            ids = list(
                session.scalars(
                    select(IncidentRecord.id).where(
                        IncidentRecord.state == "resolved", IncidentRecord.resolved_at < cutoff
                    )
                )
            )
            for chunk in _chunks(ids):
                session.execute(
                    delete(IncidentTriggerRecord).where(IncidentTriggerRecord.incident_id.in_(list(chunk)))
                )
                session.execute(delete(IncidentLink).where(IncidentLink.incident_id.in_(list(chunk))))
                session.execute(delete(IncidentRecord).where(IncidentRecord.id.in_(list(chunk))))
            return len(ids)

    # ------------------------------------------------------------ Kubernetes Events (revision 0008)

    def merge_events(self, observations: Sequence[EventObservation]) -> MergeStats:
        """Merge Event versions into their episode rows (data-formats §10) in one transaction."""
        if not observations:
            return MergeStats()
        with self._write("events_merge") as session:
            return event_ops.merge_events(session, observations, now=self._clock())

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        with self._read("event_get") as session:
            row = session.get(KubeEventRecord, event_id)
            return event_ops.event_document(row) if row is not None else None

    def list_events(self, flt: EventFilter, *, limit: int, cursor: str | None = None) -> Page:
        """Latest occurrence first, by (ts desc, id asc)."""
        after = decode_cursor(cursor, 2) if cursor else None
        with self._read("event_list") as session:
            rows = session.scalars(event_ops.list_statement(flt, after=after, limit=limit + 1)).all()
            items = [event_ops.event_document(r) for r in rows[:limit]]
            next_cursor = (
                encode_cursor([rows[limit - 1].ts, rows[limit - 1].id]) if len(rows) > limit else None
            )
            return Page(items, next_cursor)

    def event_rows_since(
        self, since: str, *, reasons: Sequence[str], kinds: Sequence[tuple[str, str]], limit: int
    ) -> list[dict[str, Any]]:
        """Rows whose latest occurrence is at or after `since` (the incident controller's input)."""
        with self._read("event_rows_since") as session:
            statement = event_ops.rows_since_statement(since, reasons=reasons, kinds=kinds, limit=limit)
            return [event_ops.event_document(r) for r in session.scalars(statement)]

    def event_rows_about(self, keys: Sequence[str], *, since: str, limit: int) -> list[dict[str, Any]]:
        """Rows about these objects active at or after `since` (an analysis pack's E items)."""
        if not keys:
            return []
        with self._read("event_rows_about") as session:
            statement = event_ops.rows_about_statement(keys, since=since, limit=limit)
            return [event_ops.event_document(r) for r in session.scalars(statement)]

    def timeline_events(
        self, *, from_ts: str, to_ts: str, after: Sequence[Any] | None, limit: int
    ) -> list[dict[str, Any]]:
        """Warning rows by `first_seen` in the window, in timeline order, after the cursor."""
        condition = (
            keyset_after(KubeEventRecord.first_seen, KubeEventRecord.id, "event", after)
            if after is not None
            else None
        )
        with self._read("timeline_events") as session:
            statement = event_ops.timeline_statement(
                from_ts=from_ts, to_ts=to_ts, after=condition, limit=limit
            )
            return [event_ops.event_document(r) for r in session.scalars(statement)]

    def prune_events(
        self, retention_days: int, *, now: datetime | None = None, chunk: int = event_ops.PRUNE_CHUNK
    ) -> int:
        """Delete rows whose latest occurrence is older than the retention, `chunk` per transaction,
        so the write lock is never held for long."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime(event_ops.TS_FORMAT)
        removed = 0
        while True:
            with self._write("events_prune") as session:
                count = event_ops.prune_chunk(session, cutoff, chunk=chunk)
            removed += count
            if count < chunk:
                return removed

    def count_events(self) -> int:
        with self._read("events_count") as session:
            return event_ops.count_rows(session)

    # ------------------------------------------------------------ approved fixes (revision 0014)

    @contextmanager
    def _decision(self, op: str) -> Iterator[Session]:
        """A write transaction that nobody else's decision can overlap, on any replica."""
        with self._write(op) as session:
            lock_remediation_starts(session)
            yield session

    def start_fix(
        self,
        fix_id: str,
        *,
        trigger: fix_ops.Trigger,
        ask_model: bool,
        requested_by: str,
        request_id: str | None,
        text: str,
        check: Callable[[fix_ops.Facts], None],
        audit: fix_ops.Audit | None = None,
    ) -> dict[str, Any]:
        """Store a request for a fix (`planning`), unless `check` raises. One decision (store/fixes.py)."""
        with self._decision("fix_start") as session:
            return fix_ops.start(
                session,
                fix_id,
                trigger=trigger,
                ask_model=ask_model,
                requested_by=requested_by,
                request_id=request_id,
                text=text,
                audit=audit,
                check=check,
                now=self._clock(),
            )

    def change_fix(
        self, fix_id: str, decide: Callable[[fix_ops.Facts], fix_ops.Change | None]
    ) -> fix_ops.Changed | None:
        """One decision about a fix (store/fixes.py): `decide` gets the facts and returns the change,
        None for no change, or raises. The result is None when nothing was changed."""
        with self._decision("fix_change") as session:
            return fix_ops.change(session, fix_id, decide, now=self._clock())

    def get_fix(self, fix_id: str) -> dict[str, Any] | None:
        with self._read("fix_get") as session:
            row = session.get(FixRecord, fix_id)
            return fix_ops.fix_document(row) if row is not None else None

    def stored_fix(self, fix_id: str) -> fix_ops.StoredFix | None:
        """The fix with what only core needs, also after its end."""
        with self._read("fix_stored") as session:
            row = session.get(FixRecord, fix_id)
            return fix_ops.stored_fix(row) if row is not None else None

    def list_fixes(self, flt: fix_ops.FixFilter, *, limit: int, cursor: str | None = None) -> Page:
        """Newest first, by (created_at desc, id desc), without `pack` and `timeline`."""
        after = decode_cursor(cursor, 2) if cursor else None
        with self._read("fix_list") as session:
            rows = session.scalars(fix_ops.list_statement(flt, after=after, limit=limit + 1)).all()
            last = rows[limit - 1] if len(rows) > limit else None
            next_cursor = encode_cursor([last.created_at, last.id]) if last is not None else None
            return Page([fix_ops.fix_summary(row) for row in rows[:limit]], next_cursor)

    def open_fixes(self) -> list[fix_ops.StoredFix]:
        """Every fix that has not ended, the oldest first. A failed undo that a person has acknowledged
        counts as ended."""
        with self._read("fix_open") as session:
            return [fix_ops.stored_fix(row) for row in session.scalars(fix_ops.open_statement())]

    def fix_counts(self) -> dict[str, int]:
        with self._read("fix_counts") as session:
            return fix_ops.counts(session)

    def fix_pause(self) -> fix_ops.Pause | None:
        """The runtime override of `remediation.fix.paused`, None when nobody has set it."""
        with self._read("fix_pause") as session:
            return fix_ops.pause(session)

    def unacknowledged_fix(self) -> str | None:
        """The fix whose undo failed and that no person has confirmed to have seen."""
        with self._read("fix_unacknowledged") as session:
            return fix_ops.unacknowledged(session)

    def recent_choice_ms(self, limit: int = 20) -> list[int]:
        with self._read("fix_choice_ms") as session:
            return [int(ms) for ms in session.scalars(fix_ops.choice_ms_statement(limit)) if ms is not None]

    def timeline_fixes(
        self, *, from_ts: str, to_ts: str, after: Sequence[Any] | None, limit: int
    ) -> list[tuple[str, dict[str, Any]]]:
        """(when the fixer wrote, fix) in the window, in timeline order, after the cursor."""
        with self._read("timeline_fixes") as session:
            query = select(FixRecord).where(FixRecord.applied_at >= from_ts, FixRecord.applied_at <= to_ts)
            if after is not None:
                query = query.where(keyset_after(FixRecord.applied_at, FixRecord.id, "remediation", after))
            rows = session.scalars(query.order_by(FixRecord.applied_at.desc(), FixRecord.id).limit(limit))
            return [(str(row.applied_at), fix_ops.fix_summary(row)) for row in rows]

    def prune_fixes(self, retention_days: int, *, now: datetime | None = None) -> int:
        """Delete fixes that ended before the cutoff; never one that is open or whose failed undo nobody
        has acknowledged."""
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("fixes_prune") as session:
            result = session.execute(delete(FixRecord).where(fix_ops.ended_before(cutoff)))
            return int(getattr(result, "rowcount", 0) or 0)

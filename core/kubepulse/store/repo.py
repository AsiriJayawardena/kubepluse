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

from sqlalchemy import ColumnElement, Engine, and_, delete, func, or_, select, text, true
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker

from kubepulse.kb.model import SEVERITIES, severity_rank
from kubepulse.service.metrics import STORE_SECONDS
from kubepulse.snapshot.formats import utc_now
from kubepulse.store.models import Assessment, AuditRecord, Change, Finding, SnapshotRecord

T = TypeVar("T")
HISTORY_LIMIT: Final = 100
STATUSES: Final = ("open", "resolved")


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


@dataclass
class RunOutcome:
    created: list[dict[str, Any]] = field(default_factory=list)
    reopened: list[dict[str, Any]] = field(default_factory=list)
    resolved: list[dict[str, Any]] = field(default_factory=list)
    updated: int = 0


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


def _history(row_history: list[Any], event: str, ts: str, assessment_id: str) -> list[Any]:
    return [*row_history, {"ts": ts, "event": event, "assessment_id": assessment_id}][-HISTORY_LIMIT:]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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

    def record_run(self, assessment_id: str, findings: Sequence[Mapping[str, Any]]) -> RunOutcome:
        """Upsert one assessment run's findings; resolve this assessment's findings that disappeared."""
        now = self._clock()
        outcome = RunOutcome()
        new_ids = [str(f["id"]) for f in findings]
        with self._write("findings_record") as session:
            existing = (
                {r.id: r for r in session.scalars(select(Finding).where(Finding.id.in_(new_ids)))}
                if new_ids
                else {}
            )
            for doc in findings:
                obj = doc["object"]
                values = {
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
            stale = session.scalars(
                select(Finding).where(
                    Finding.assessment_id == assessment_id,
                    Finding.status == "open",
                    Finding.id.not_in(new_ids) if new_ids else true(),
                )
            ).all()
            for row in stale:
                row.status = "resolved"
                row.resolved_at = now
                row.history = _history(list(row.history), "resolved", now, assessment_id)
                session.flush()
                outcome.resolved.append(finding_document(row))
        return outcome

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

    def list_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._read("audit_list") as session:
            rows = session.scalars(select(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit)).all()
            return [audit_document(r) for r in rows]

    def prune_audit(self, retention_days: int, *, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._write("audit_prune") as session:
            result = session.execute(delete(AuditRecord).where(AuditRecord.ts < cutoff))
            return int(getattr(result, "rowcount", 0) or 0)

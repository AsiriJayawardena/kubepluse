"""Events-store test helpers: recorded-style Event objects and the store backend.

`DraftEventRepo` is the Events-store part of `store.repo.Store` while the `events` table has no
Alembic revision yet (Phase A of the Events store): the same method names and signatures, the same
write lock and session pattern, over a SQLite file whose `events` table comes from the draft model's
own metadata. Phase B moves these methods into `Store` and `backend()` returns a migrated `Store`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from incidentfixtures import ts
from kubepulse.store import events as event_ops
from kubepulse.store.db import sqlite_engine
from kubepulse.store.events import EventFilter, EventObservation, KubeEventRecord, MergeStats
from kubepulse.store.repo import Page, decode_cursor, encode_cursor, keyset_after


class DraftEventRepo:
    """The Store's Events-store methods (blocking; core calls them off the event loop)."""

    def __init__(self, path: Path, *, clock: Callable[[], str] = lambda: ts(0)) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.engine = sqlite_engine(path)
        KubeEventRecord.metadata.create_all(self.engine)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)
        self._write_lock = threading.Lock()
        self._clock = clock

    def close(self) -> None:
        self.engine.dispose()

    @contextmanager
    def _write(self, op: str) -> Iterator[Session]:
        with self._write_lock, self._sessions.begin() as session:
            yield session

    @contextmanager
    def _read(self, op: str) -> Iterator[Session]:
        with self._sessions() as session:
            yield session

    # ------------------------------------------------------------ the methods Phase B adds to Store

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
        with self._read("event_rows_since") as session:
            statement = event_ops.rows_since_statement(since, reasons=reasons, kinds=kinds, limit=limit)
            return [event_ops.event_document(r) for r in session.scalars(statement)]

    def event_rows_about(self, keys: Sequence[str], *, since: str, limit: int) -> list[dict[str, Any]]:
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


def backend(tmp_path: Path, *, clock: Callable[[], str] = lambda: ts(0)) -> DraftEventRepo:
    """The Events-store backend of a test (Phase B: a migrated `Store`)."""
    return DraftEventRepo(tmp_path / "events.db", clock=clock)


# ---------------------------------------------------------------- Event objects


def k8s_event(
    reason: str,
    note: str,
    *,
    name: str,
    kind: str = "Pod",
    namespace: str = "s14",
    first: str,
    last: str | None = None,
    count: int = 1,
    uid: str | None = None,
    type_: str = "Warning",
    controller: str | None = "kubelet",
    series: bool = False,
    event_name: str | None = None,
    api_version: str = "v1",
) -> dict[str, Any]:
    """An events.k8s.io/v1 Event as the API server returns it in a list (no kind or apiVersion).

    `series=False` is the form of an Event written through core/v1 (the kubelet): `deprecated*`
    fields carry the count and times. `series=True` is the events.k8s.io form: `eventTime` and
    `series {count, lastObservedTime}` (MicroTime).
    """
    regarding: dict[str, Any] = {"apiVersion": api_version, "kind": kind, "name": name}
    if kind != "Node":
        regarding["namespace"] = namespace
    metadata = {
        "name": event_name or f"{name}.{reason.lower()}",
        "namespace": namespace if kind != "Node" else "default",
        "uid": uid or f"uid-{namespace}-{name}-{reason}",
        "resourceVersion": "1",
        "creationTimestamp": first,
    }
    doc: dict[str, Any] = {
        "metadata": metadata,
        "reason": reason,
        "note": note,
        "type": type_,
        "regarding": regarding,
        "action": "Pulling",
        "reportingInstance": "worker-1",
    }
    if controller is not None:
        doc["reportingController"] = controller
    if series:
        doc["eventTime"] = first.replace("Z", ".123456Z")
        if count > 1:
            doc["series"] = {"count": count, "lastObservedTime": (last or first).replace("Z", ".654321Z")}
    else:
        doc["eventTime"] = None
        doc["deprecatedFirstTimestamp"] = first
        doc["deprecatedLastTimestamp"] = last or first
        doc["deprecatedCount"] = count
        doc["deprecatedSource"] = {"component": "kubelet", "host": "worker-1"}
    return doc


def core_v1_event(
    reason: str, message: str, *, name: str, namespace: str = "s14", first: str, last: str, count: int = 1
) -> dict[str, Any]:
    """A core/v1 Event (the involvedObject form)."""
    return {
        "metadata": {
            "name": f"{name}.{reason.lower()}",
            "namespace": namespace,
            "uid": f"v1-{name}-{reason}",
        },
        "involvedObject": {"apiVersion": "v1", "kind": "Pod", "name": name, "namespace": namespace},
        "reason": reason,
        "message": message,
        "type": "Warning",
        "source": {"component": "kubelet", "host": "worker-1"},
        "firstTimestamp": first,
        "lastTimestamp": last,
        "count": count,
    }


def after_seconds(base: str, seconds: float) -> str:
    return (
        datetime.strptime(base, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) + timedelta(seconds=seconds)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

"""The Events store's statements (data-formats §10; api.md "Events"). Synchronous, session-level.

Nothing here opens a session, takes core's write lock or encodes cursors: `Store` (store/repo.py)
wraps each function in its write lock or a read session, as it does for every other table. This
module never imports store/repo.py, so repo.py can import it.

**Rows.** One row per episode of (`regarding`, `reason`, `reporting_controller`): occurrences at most
`EPISODE_GAP` apart. `uids` maps each Event object counted in the row to `[count, last occurrence]`,
so that seeing an object again (a relist, a new leader's first list, a watch event that changed
nothing) adds only the increase of its own count. It holds at most `MAX_UIDS` objects (the oldest
dropped first) and never leaves the store.

**Merging** (`merge_events`) runs in one transaction per batch:
1. one version per Event object: the newest (its count, first and last occurrence, newest message);
2. per key, the stored rows that end at most `EPISODE_GAP` before the batch's earliest occurrence;
3. per object: the row that already counts it, else the newest row whose episode is within the gap
   of the occurrence, else a new row with a deterministic id (`event_id`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Final

from sqlalchemy import (
    JSON,
    ColumnElement,
    Index,
    Integer,
    Select,
    String,
    Text,
    and_,
    delete,
    func,
    or_,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

TS_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
EPISODE_GAP: Final = timedelta(hours=1)  # the default Event TTL (`--event-ttl`)
MAX_UIDS: Final = 128  # Event objects remembered per row for idempotent counting
NOTE_LIMIT: Final = 1024
PRUNE_CHUNK: Final = 10_000
TYPES: Final = ("Normal", "Warning")

# Column widths (Postgres enforces them; service/eventstore.py cuts values to fit).
REGARDING_WIDTH: Final = 1024
NAME_WIDTH: Final = 253
REASON_WIDTH: Final = 128
TYPE_WIDTH: Final = 16
CONTROLLER_WIDTH: Final = 256
UID_WIDTH: Final = 128


# ---------------------------------------------------------------- the model
#
# DRAFT (Phase A): the model sits on its own declarative base so it stays out of `Base.metadata`
# until its Alembic revision lands. Phase B moves `KubeEventRecord` to store/models.py on `Base`
# and imports it here.


class _DraftBase(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSON, list[Any]: JSON}


TS = String(32)


class KubeEventRecord(_DraftBase):
    """A stored Kubernetes Event episode (data-formats §10). `ts` is the latest occurrence."""

    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[str] = mapped_column(TS)
    first_seen: Mapped[str] = mapped_column(TS)
    regarding: Mapped[str] = mapped_column(String(REGARDING_WIDTH))
    api_group: Mapped[str] = mapped_column(String(NAME_WIDTH), default="")
    kind: Mapped[str] = mapped_column(String(NAME_WIDTH), default="")
    namespace: Mapped[str] = mapped_column(String(NAME_WIDTH), default="")
    name: Mapped[str] = mapped_column(String(NAME_WIDTH), default="")
    reason: Mapped[str] = mapped_column(String(REASON_WIDTH))
    type: Mapped[str] = mapped_column(String(TYPE_WIDTH))
    reporting_controller: Mapped[str] = mapped_column(String(CONTROLLER_WIDTH), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    count: Mapped[int] = mapped_column(Integer, default=1)
    uids: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (
        Index("ix_events_ts", "ts", "id"),
        Index("ix_events_first_seen", "first_seen", "id"),
        Index("ix_events_object", "regarding", "ts"),
        Index("ix_events_reason", "reason", "ts"),
    )


# ---------------------------------------------------------------- inputs and outputs


@dataclass(frozen=True)
class EventObservation:
    """One version of one Kubernetes Event object, parsed and scrubbed (`service.eventstore.observe`).

    `count` is the object's own occurrence count; times are `YYYY-MM-DDTHH:MM:SSZ`.
    """

    uid: str
    regarding: str
    reason: str
    type: str
    reporting_controller: str
    note: str
    count: int
    first_seen: str
    last_seen: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.regarding, self.reason, self.reporting_controller)

    def covers(self, other: EventObservation) -> bool:
        """True when `other` (the same object) adds nothing to this version."""
        return (
            self.count >= other.count
            and self.last_seen >= other.last_seen
            and self.first_seen <= other.first_seen
        )

    def merged(self, other: EventObservation) -> EventObservation:
        """The newest knowledge of one object from two versions: the higher count, the earliest
        first and latest last occurrence, and the message of the later one."""
        newer = other if (other.last_seen, other.count) >= (self.last_seen, self.count) else self
        return replace(
            newer,
            count=max(self.count, other.count),
            first_seen=min(self.first_seen, other.first_seen),
            last_seen=max(self.last_seen, other.last_seen),
        )


@dataclass
class MergeStats:
    """What one `merge_events` call did, per object version: a new row, a row it changed, or
    nothing new (`unchanged`). `occurrences` adds up the count increases."""

    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    occurrences: int = 0


@dataclass(frozen=True)
class EventFilter:
    from_ts: str | None = None  # inclusive: rows with ts at or after it
    to_ts: str | None = None  # inclusive: rows with first_seen at or before it
    object_key: str | None = None
    namespace: str | None = None  # "" = cluster-scoped objects
    kind: str | None = None
    reasons: tuple[str, ...] = ()  # empty = every reason
    types: tuple[str, ...] = ()  # empty = every type


# ---------------------------------------------------------------- helpers


def split_key(key: str) -> tuple[str, str, str, str]:
    """(group, kind, namespace, name) of an object key `group/kind/namespace/name`."""
    group, kind, namespace, name = [*key.split("/", 3), "", "", "", ""][:4]
    return group, kind, namespace, name


def event_id(regarding: str, reason: str, controller: str, first_seen: str) -> str:
    digest = hashlib.sha256("\x00".join((regarding, reason, controller, first_seen)).encode("utf-8"))
    return "e_" + digest.hexdigest()[:16]


def shift(ts: str, delta: timedelta) -> str:
    return (datetime.strptime(ts, TS_FORMAT).replace(tzinfo=UTC) + delta).strftime(TS_FORMAT)


def event_document(row: KubeEventRecord) -> dict[str, Any]:
    """The API's KubeEvent (data-formats §10); `uids` never leaves the store."""
    return {
        "id": row.id,
        "ts": row.ts,
        "first_seen": row.first_seen,
        "type": row.type,
        "reason": row.reason,
        "regarding": row.regarding,
        "note": row.note,
        "reporting_controller": row.reporting_controller,
        "count": row.count,
    }


def _uid_entry(raw: Any) -> tuple[int, str]:
    if isinstance(raw, list | tuple) and len(raw) == 2:
        count, last = raw
        return (int(count) if isinstance(count, int) else 0, str(last) if isinstance(last, str) else "")
    return (0, "")


def _bounded(uids: Mapping[str, Any]) -> dict[str, Any]:
    """At most MAX_UIDS objects: the ones seen most recently (ties by uid)."""
    if len(uids) <= MAX_UIDS:
        return dict(uids)
    newest = sorted(uids.items(), key=lambda item: (_uid_entry(item[1])[1], item[0]), reverse=True)
    return dict(newest[:MAX_UIDS])


def _within(row: KubeEventRecord, obs: EventObservation) -> bool:
    """The occurrence is at most EPISODE_GAP after the row's end or before its start."""
    after_end = obs.first_seen <= shift(row.ts, EPISODE_GAP)
    before_start = obs.last_seen >= shift(row.first_seen, -EPISODE_GAP)
    return after_end and before_start


def _episode(rows: Sequence[KubeEventRecord], obs: EventObservation) -> KubeEventRecord | None:
    for row in rows:
        if obs.uid in (row.uids or {}):
            return row
    candidates = [row for row in rows if _within(row, obs)]
    return max(candidates, key=lambda r: (r.ts, r.id), default=None)


def _new_row(obs: EventObservation, now: str) -> KubeEventRecord:
    group, kind, namespace, name = split_key(obs.regarding)
    return KubeEventRecord(
        id=event_id(obs.regarding, obs.reason, obs.reporting_controller, obs.first_seen),
        ts=obs.last_seen,
        first_seen=obs.first_seen,
        regarding=obs.regarding,
        api_group=group[:NAME_WIDTH],
        kind=kind[:NAME_WIDTH],
        namespace=namespace[:NAME_WIDTH],
        name=name[:NAME_WIDTH],
        reason=obs.reason,
        type=obs.type,
        reporting_controller=obs.reporting_controller,
        note=obs.note,
        count=max(1, obs.count),
        uids={obs.uid: [obs.count, obs.last_seen]},
        created_at=now,
        updated_at=now,
    )


def _apply(row: KubeEventRecord, obs: EventObservation, now: str) -> int | None:
    """Fold one object version into its row. Returns the occurrences added, or None when the
    version added nothing (the row is untouched)."""
    uids = dict(row.uids or {})
    previous = uids.get(obs.uid)
    prev_count, prev_last = _uid_entry(previous)
    delta = max(0, obs.count - prev_count)
    changed = False
    if delta:
        row.count = row.count + delta
        changed = True
    if obs.first_seen < row.first_seen:
        row.first_seen = obs.first_seen
        changed = True
    if obs.last_seen > row.ts or (obs.last_seen == row.ts and delta):
        if obs.last_seen > row.ts:
            row.ts = obs.last_seen
        if (row.note, row.type) != (obs.note, obs.type):
            row.note = obs.note
            row.type = obs.type
        changed = True
    entry = [max(prev_count, obs.count), max(prev_last, obs.last_seen)]
    if previous != entry:
        uids[obs.uid] = entry
        row.uids = _bounded(uids)
        changed = True
    if not changed:
        return None
    row.updated_at = now
    return delta


# ---------------------------------------------------------------- statements


def merge_events(session: Session, observations: Sequence[EventObservation], *, now: str) -> MergeStats:
    """Merge object versions into their rows (module docstring). Call inside a write transaction."""
    stats = MergeStats()
    latest: dict[str, EventObservation] = {}
    for obs in observations:
        current = latest.get(obs.uid)
        latest[obs.uid] = obs if current is None else current.merged(obs)
    groups: dict[tuple[str, str, str], list[EventObservation]] = {}
    for obs in latest.values():
        groups.setdefault(obs.key, []).append(obs)
    for key in sorted(groups):
        batch = sorted(groups[key], key=lambda o: (o.first_seen, o.last_seen, o.uid))
        regarding, reason, controller = key
        lower = shift(batch[0].first_seen, -EPISODE_GAP)
        rows = list(
            session.scalars(
                select(KubeEventRecord).where(
                    KubeEventRecord.regarding == regarding,
                    KubeEventRecord.reason == reason,
                    KubeEventRecord.reporting_controller == controller,
                    KubeEventRecord.ts >= lower,
                )
            )
        )
        for obs in batch:
            row = _episode(rows, obs)
            if row is None:
                row = _new_row(obs, now)
                session.add(row)
                rows.append(row)
                stats.inserted += 1
                stats.occurrences += row.count
                continue
            added = _apply(row, obs, now)
            if added is None:
                stats.unchanged += 1
            else:
                stats.updated += 1
                stats.occurrences += added
    return stats


def list_statement(flt: EventFilter, *, after: Sequence[Any] | None, limit: int) -> Select[KubeEventRecord]:
    """`GET /events`: newest occurrence first, by (ts desc, id asc), after the cursor `(ts, id)`."""
    query = select(KubeEventRecord)
    if flt.from_ts:
        query = query.where(KubeEventRecord.ts >= flt.from_ts)
    if flt.to_ts:
        query = query.where(KubeEventRecord.first_seen <= flt.to_ts)
    if flt.object_key:
        query = query.where(KubeEventRecord.regarding == flt.object_key)
    if flt.namespace is not None:
        query = query.where(KubeEventRecord.namespace == flt.namespace)
    if flt.kind:
        query = query.where(KubeEventRecord.kind == flt.kind)
    if flt.reasons:
        query = query.where(KubeEventRecord.reason.in_(flt.reasons))
    if flt.types:
        query = query.where(KubeEventRecord.type.in_(flt.types))
    if after is not None:
        c_ts, c_id = (str(v) for v in after)
        query = query.where(
            or_(KubeEventRecord.ts < c_ts, and_(KubeEventRecord.ts == c_ts, KubeEventRecord.id > c_id))
        )
    return query.order_by(KubeEventRecord.ts.desc(), KubeEventRecord.id).limit(limit)


def rows_since_statement(
    since: str, *, reasons: Sequence[str], kinds: Sequence[tuple[str, str]], limit: int
) -> Select[KubeEventRecord]:
    """The incident controller's input: rows whose latest occurrence is at or after `since`, with
    one of `reasons` (any when empty) about objects of one of `kinds` (any when empty), newest first."""
    query = select(KubeEventRecord).where(KubeEventRecord.ts >= since)
    if reasons:
        query = query.where(KubeEventRecord.reason.in_(list(reasons)))
    if kinds:
        query = query.where(
            or_(*(and_(KubeEventRecord.api_group == g, KubeEventRecord.kind == k) for g, k in kinds))
        )
    return query.order_by(KubeEventRecord.ts.desc(), KubeEventRecord.id).limit(limit)


def rows_about_statement(keys: Sequence[str], *, since: str, limit: int) -> Select[KubeEventRecord]:
    """An analysis pack's E items: rows about these objects active at or after `since`, newest first."""
    return (
        select(KubeEventRecord)
        .where(KubeEventRecord.regarding.in_(list(keys)), KubeEventRecord.ts >= since)
        .order_by(KubeEventRecord.ts.desc(), KubeEventRecord.id)
        .limit(limit)
    )


def timeline_statement(
    *, from_ts: str, to_ts: str, after: ColumnElement[bool] | None, limit: int
) -> Select[KubeEventRecord]:
    """Timeline `event` items: Warning rows by `first_seen` in the window, in timeline order
    (first_seen desc, id asc). `after` is the caller's keyset condition over (first_seen, id)."""
    query = select(KubeEventRecord).where(
        KubeEventRecord.type == "Warning",
        KubeEventRecord.first_seen >= from_ts,
        KubeEventRecord.first_seen <= to_ts,
    )
    if after is not None:
        query = query.where(after)
    return query.order_by(KubeEventRecord.first_seen.desc(), KubeEventRecord.id).limit(limit)


def prune_chunk(session: Session, cutoff: str, *, chunk: int = PRUNE_CHUNK) -> int:
    """Delete up to `chunk` rows whose latest occurrence is before `cutoff`; returns how many."""
    ids = select(KubeEventRecord.id).where(KubeEventRecord.ts < cutoff).limit(chunk)
    result = session.execute(delete(KubeEventRecord).where(KubeEventRecord.id.in_(ids)))
    return int(getattr(result, "rowcount", 0) or 0)


def count_rows(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(KubeEventRecord)) or 0)

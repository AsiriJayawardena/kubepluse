"""The Events store's statements (data-formats §10; api.md "Events"). Synchronous, session-level.

Nothing here opens a session, takes core's write lock or encodes cursors: `Store` (store/repo.py)
wraps each function in its write lock or a read session, as it does for every other table. This
module never imports store/repo.py, so repo.py can import it. The model is `models.KubeEventRecord`
(revision 0008).

**Rows.** One row per episode of (`regarding`, `reason`, `reporting_controller`) about one object:
occurrences at most `EPISODE_GAP` apart, and never two `regarding` uids (a StatefulSet pod re-created
under its name starts a new row). `uids` maps each Event object counted in the row to
`[count, last occurrence]`, plus the object's `regarding` uid when it names one, so that seeing an
object again (a relist, a new leader's first list, a watch event that changed nothing) adds only the
increase of its own count. It holds at most `MAX_UIDS` objects (the oldest dropped first) and never
leaves the store; the row's `regarding_uid` (its newest object's that names one) goes to the
incident controller through `event_document`, and the API's KubeEvent model drops it.

**Merging** (`merge_events`) runs in one transaction per batch:
1. one version per Event object: the newest (its count, first and last occurrence, newest message);
2. per key, the stored rows that end at most `EPISODE_GAP` before the batch's earliest occurrence;
3. per object: the row that already counts it, else the newest row about the same object (`regarding`
   uids equal, or either unknown) whose episode is within the gap of the occurrence, else a new row
   with a deterministic id (`event_id`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import ColumnElement, Select, and_, delete, func, or_, select
from sqlalchemy.orm import Session

from kubepulse.store.models import KubeEventRecord

TS_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
EPISODE_GAP: Final = timedelta(hours=1)  # the default Event TTL (`--event-ttl`)
MAX_UIDS: Final = 128  # Event objects remembered per row for idempotent counting
NOTE_LIMIT: Final = 1024
PRUNE_CHUNK: Final = 10_000
TYPES: Final = ("Normal", "Warning")

# Column widths of `models.KubeEventRecord` (Postgres enforces them; service/eventstore.py cuts
# values to fit).
REGARDING_WIDTH: Final = 1024
NAME_WIDTH: Final = 253
REASON_WIDTH: Final = 128
TYPE_WIDTH: Final = 16
CONTROLLER_WIDTH: Final = 256
UID_WIDTH: Final = 128


# ---------------------------------------------------------------- inputs and outputs


@dataclass(frozen=True)
class EventObservation:
    """One version of one Kubernetes Event object, parsed and scrubbed (`service.eventstore.observe`).

    `count` is the object's own occurrence count; times are `YYYY-MM-DDTHH:MM:SSZ`. `regarding_uid`
    is the uid of the object the Event is about ("" when it names none).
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
    regarding_uid: str = ""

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


def event_id(regarding: str, reason: str, controller: str, first_seen: str, regarding_uid: str = "") -> str:
    """A row's id: the key and the `first_seen` it was created with, plus the `regarding` uid when
    known (a re-created object's first row never collides with its predecessor's)."""
    parts = (regarding, reason, controller, first_seen) + ((regarding_uid,) if regarding_uid else ())
    digest = hashlib.sha256("\x00".join(parts).encode("utf-8"))
    return "e_" + digest.hexdigest()[:16]


def shift(ts: str, delta: timedelta) -> str:
    return (datetime.strptime(ts, TS_FORMAT).replace(tzinfo=UTC) + delta).strftime(TS_FORMAT)


def event_document(row: KubeEventRecord) -> dict[str, Any]:
    """The API's KubeEvent (data-formats §10) plus `regarding_uid` for the incident controller (the
    API's response model drops it); `uids` never leaves the store."""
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
        "regarding_uid": row_regarding_uid(row) or None,
    }


def _uid_entry(raw: Any) -> tuple[int, str, str]:
    """(count, last occurrence, regarding uid) of one `uids` entry; rows stored before the regarding
    uid was kept have `[count, last]` entries."""
    if isinstance(raw, list | tuple) and len(raw) in (2, 3):
        count, last = raw[0], raw[1]
        regarding_uid = raw[2] if len(raw) == 3 and isinstance(raw[2], str) else ""
        return (
            int(count) if isinstance(count, int) else 0,
            str(last) if isinstance(last, str) else "",
            regarding_uid,
        )
    return (0, "", "")


def row_regarding_uid(row: KubeEventRecord) -> str:
    """The `regarding` uid of the row's newest Event object that names one, or ""."""
    best_last, best_uid = "", ""
    for raw in (row.uids or {}).values():
        _, last, regarding_uid = _uid_entry(raw)
        if regarding_uid and (not best_uid or last > best_last):
            best_last, best_uid = last, regarding_uid
    return best_uid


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


def _same_object(row: KubeEventRecord, obs: EventObservation) -> bool:
    """False when the row is about another object of the same name (a different `regarding` uid);
    True when the uids match or either is unknown."""
    if not obs.regarding_uid:
        return True
    known = row_regarding_uid(row)
    return not known or known == obs.regarding_uid


def _episode(rows: Sequence[KubeEventRecord], obs: EventObservation) -> KubeEventRecord | None:
    for row in rows:
        if obs.uid in (row.uids or {}):
            return row
    candidates = [row for row in rows if _within(row, obs) and _same_object(row, obs)]
    return max(candidates, key=lambda r: (r.ts, r.id), default=None)


def _uid_value(count: int, last: str, regarding_uid: str) -> list[Any]:
    return [count, last, regarding_uid] if regarding_uid else [count, last]


def _new_row(obs: EventObservation, now: str) -> KubeEventRecord:
    group, kind, namespace, name = split_key(obs.regarding)
    return KubeEventRecord(
        id=event_id(obs.regarding, obs.reason, obs.reporting_controller, obs.first_seen, obs.regarding_uid),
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
        uids={obs.uid: _uid_value(obs.count, obs.last_seen, obs.regarding_uid)},
        created_at=now,
        updated_at=now,
    )


def _apply(row: KubeEventRecord, obs: EventObservation, now: str) -> int | None:
    """Fold one object version into its row. Returns the occurrences added, or None when the
    version added nothing (the row is untouched)."""
    uids = dict(row.uids or {})
    previous = uids.get(obs.uid)
    prev_count, prev_last, prev_regarding = _uid_entry(previous)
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
    entry = _uid_value(
        max(prev_count, obs.count), max(prev_last, obs.last_seen), obs.regarding_uid or prev_regarding
    )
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

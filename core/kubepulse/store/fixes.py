"""The store's part of approved fixes (data-formats §11; ADR-0011; revision 0014). Session-level.

One row per fix. It outlives the RemediationFix in the cluster and is kept for `audit.retentionDays`.

**Every change of a fix is a decision** (`change`). It takes the write lock before it reads anything, so
no other replica can change what it reads until it has stored its answer. The caller's function gets the
`Facts` and returns a `Change`, None for no change, or raises. The new states, the values and the audit
entries are stored together or not at all. A state is stored only when §11 lets it follow (`NEXT`).

This module decides nothing. The rules are in `kubepulse.fixes`. It never imports store/repo.py, so
repo.py can import it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy import text as sql
from sqlalchemy.orm import Session

from kubepulse.store.models import (
    AnalysisRecord,
    AuditRecord,
    Finding,
    FixRecord,
    IncidentRecord,
    Remediation,
    SettingsOverride,
)

FORMAT: Final = "kubepulse-fix/v1"
PAUSED_KEY: Final = "remediation.fix.paused"
FIRST: Final = "planning"

# What may follow each state (data-formats §11, "States"). Nothing follows an end.
NEXT: Final[Mapping[str, frozenset[str]]] = {
    "planning": frozenset({"choosing", "no_action", "rejected", "failed"}),
    "choosing": frozenset({"checking", "rejected", "failed"}),
    "checking": frozenset({"awaiting_approval", "refused", "rejected", "failed"}),
    "awaiting_approval": frozenset({"applying", "rejected", "expired", "refused"}),
    "applying": frozenset({"verifying", "refused", "superseded", "undo_failed"}),
    "verifying": frozenset({"fixed", "undoing", "partly_works", "superseded", "undo_failed"}),
    "undoing": frozenset({"undone", "undo_failed", "superseded"}),
    "partly_works": frozenset({"fixed", "undoing", "superseded", "undo_failed"}),
    "undo_failed": frozenset({"undoing"}),
    "fixed": frozenset(),
    "undone": frozenset(),
    "superseded": frozenset(),
    "no_action": frozenset(),
    "refused": frozenset(),
    "rejected": frozenset(),
    "expired": frozenset(),
    "failed": frozenset(),
}
STATES: Final = tuple(NEXT)
ENDED: Final = frozenset(state for state, after in NEXT.items() if not after)
PLANNED: Final = ("planning", "choosing", "checking")  # they do not survive a restart of core
WORKING: Final = ("planning", "choosing")  # they use core or the model: `remediation.limits` counts them
IN_HAND: Final = ("applying", "verifying", "undoing")  # only one fix at a time may be here
ACTIVE_JOBS: Final = ("queued", "running")  # of the other jobs

# What `Change.values` may set. The rest is fixed at the start, or follows from the steps.
VALUES: Final = frozenset(
    {
        "owner",
        "plan_hash",
        "candidates",
        "dropped",
        "choice",
        "choice_ms",
        "approval",
        "verification",
        "undo",
        "baseline",
        "undo_requests",
        "pack",
        "error",
        "expires_at",
        "applied_at",
        "undo_command",
        "acknowledged_at",
    }
)

Trigger = tuple[str, str]  # ("finding" or "incident", id)


class TransitionError(ValueError):
    """A state that §11 does not allow here. It is a mistake in the program, never an answer to a person."""


@dataclass(frozen=True)
class Step:
    """A new state, with one sentence for people. `at`: when it happened, if not just now."""

    state: str
    text: str
    at: str | None = None


@dataclass(frozen=True)
class Audit:
    actor: str
    action: str
    detail: Mapping[str, Any] = field(default_factory=dict)
    request_id: str | None = None


@dataclass(frozen=True)
class Change:
    steps: tuple[Step, ...] = ()
    values: Mapping[str, Any] = field(default_factory=dict)
    audit: tuple[Audit, ...] = ()


@dataclass(frozen=True)
class Pause:
    """The runtime override of `remediation.fix.paused`."""

    paused: bool
    by: str
    at: str


@dataclass(frozen=True)
class StoredFix:
    """A fix with what only core's controller needs to know about it."""

    document: dict[str, Any]
    owner: str | None  # the process that plans it; None until a leader picked it up
    ask_model: bool
    undo_command: str | None  # what undoes the change by hand, once it is made
    baseline: Mapping[str, Any] | None = None  # how things were just before the change
    undo_requests: int = 0  # how often a person asked for the undo


@dataclass(frozen=True)
class Changed:
    fix: StoredFix
    states: tuple[str, ...]  # the new states, in their order

    @property
    def document(self) -> dict[str, Any]:
        return self.fix.document


@dataclass(frozen=True)
class FixFilter:
    states: tuple[str, ...] = ()  # empty = every state
    finding: str | None = None
    incident: str | None = None


# ---------------------------------------------------------------- the documents


def fix_document(row: FixRecord) -> dict[str, Any]:
    """The data-formats §11 document, keys in spec order."""
    return {
        "format": FORMAT,
        "id": row.id,
        "state": row.state,
        "trigger": {"type": row.trigger_type, "id": row.trigger_id},
        "requested_by": row.requested_by,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "plan_hash": row.plan_hash,
        "candidates": list(row.candidates or ()),
        "dropped": list(row.dropped or ()),
        "choice": row.choice,
        "approval": row.approval,
        "verification": row.verification,
        "undo": row.undo,
        "pack": row.pack,
        "timeline": list(row.timeline or ()),
        "error": row.error,
    }


def stored_fix(row: FixRecord) -> StoredFix:
    return StoredFix(
        fix_document(row),
        row.owner,
        row.ask_model,
        row.undo_command,
        row.baseline,
        row.undo_requests,
    )


def fix_summary(row: FixRecord) -> dict[str, Any]:
    """The same without `pack` and `timeline`, for lists."""
    return {key: value for key, value in fix_document(row).items() if key not in ("pack", "timeline")}


# ---------------------------------------------------------------- what a decision can look at


class Facts:
    """The fix and what else counts, read in the decision's own transaction when it is asked for."""

    def __init__(self, session: Session, now: str, row: FixRecord | None) -> None:
        self._session = session
        self._row = row
        self.now = now

    @property
    def fix(self) -> StoredFix | None:
        return None if self._row is None else stored_fix(self._row)

    @property
    def pause(self) -> Pause | None:
        return pause(self._session)

    @property
    def unacknowledged(self) -> str | None:
        return unacknowledged(self._session)

    @property
    def in_progress(self) -> str | None:
        """Another fix that was approved and has not come to its end."""
        query = select(FixRecord.id).where(FixRecord.state.in_(IN_HAND))
        if self._row is not None:
            query = query.where(FixRecord.id != self._row.id)
        return self._session.scalars(query.order_by(FixRecord.id).limit(1)).first()

    @property
    def jobs(self) -> list[str]:
        """Every job that counts against `remediation.limits.concurrentJobs`."""
        found: list[str] = []
        for table in (Remediation, AnalysisRecord):
            found += self._session.scalars(select(table.id).where(table.state.in_(ACTIVE_JOBS)))
        return found + active_ids(self._session)

    def written_since(self, since: str) -> list[str]:
        """When the fixer made its changes since then, the earliest first."""
        query = select(FixRecord.applied_at).where(FixRecord.applied_at >= since)
        return [str(at) for at in self._session.scalars(query.order_by(FixRecord.applied_at))]

    def open_for(self, trigger: Trigger) -> str | None:
        """The newest fix of this finding or incident that has not ended."""
        kind, ref = trigger
        query = select(FixRecord.id).where(
            FixRecord.trigger_type == kind, FixRecord.trigger_id == ref, _is_open()
        )
        newest = query.order_by(FixRecord.created_at.desc(), FixRecord.id.desc()).limit(1)
        return self._session.scalars(newest).first()

    def knows(self, trigger: Trigger) -> bool:
        kind, ref = trigger
        table = Finding if kind == "finding" else IncidentRecord
        return self._session.get(table, ref) is not None


def _is_open() -> ColumnElement[bool]:
    """Not ended. A failed undo that a person has seen counts as ended."""
    return and_(
        FixRecord.state.not_in(sorted(ENDED)),
        or_(FixRecord.state != "undo_failed", FixRecord.acknowledged_at.is_(None)),
    )


def pause(session: Session) -> Pause | None:
    """The stored override; None when nobody has set one, so the chart's value counts."""
    row = session.get(SettingsOverride, PAUSED_KEY)
    if row is None:
        return None
    return Pause((row.value or {}).get("v") is True, row.updated_by, row.updated_at)


def unacknowledged(session: Session) -> str | None:
    query = select(FixRecord.id).where(FixRecord.state == "undo_failed", FixRecord.acknowledged_at.is_(None))
    return session.scalars(query.order_by(FixRecord.created_at, FixRecord.id).limit(1)).first()


def active_ids(session: Session) -> list[str]:
    """The fixes that count against `remediation.limits.concurrentJobs`."""
    query = select(FixRecord.id).where(FixRecord.state.in_(WORKING))
    return list(session.scalars(query.order_by(FixRecord.created_at.desc(), FixRecord.id.desc())))


# ---------------------------------------------------------------- decisions


def take_write_lock(session: Session) -> None:
    """Make every other writer of a SQLite file wait until this transaction ends.

    A SELECT does not: two processes, or two stores on one file, could read the same facts and then
    write, one after the other. A write does, even one that changes no row. On Postgres the caller
    takes an advisory lock instead (`repo.lock_remediation_starts`)."""
    if session.get_bind().dialect.name == "sqlite":
        session.execute(sql("UPDATE fixes SET updated_at = updated_at WHERE id = ''"))


def start(
    session: Session,
    fix_id: str,
    *,
    trigger: Trigger,
    ask_model: bool,
    requested_by: str,
    request_id: str | None,
    text: str,
    audit: Audit | None,
    check: Callable[[Facts], None],
    now: str,
) -> dict[str, Any]:
    """Store a new fix unless `check` raises."""
    take_write_lock(session)
    check(Facts(session, now, None))
    row = FixRecord(
        id=fix_id,
        state=FIRST,
        trigger_type=trigger[0],
        trigger_id=trigger[1],
        ask_model=ask_model,
        requested_by=requested_by,
        request_id=request_id,
        candidates=[],
        dropped=[],
        timeline=[{"at": now, "state": FIRST, "text": text}],
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    if audit is not None:
        _add_audit(session, fix_id, audit, now)
    session.flush()
    return fix_document(row)


def change(
    session: Session, fix_id: str, decide: Callable[[Facts], Change | None], *, now: str
) -> Changed | None:
    """One decision about a fix (module docstring). None: nothing was changed."""
    take_write_lock(session)
    row = session.get(FixRecord, fix_id)
    decided = decide(Facts(session, now, row))
    if decided is None or row is None:
        return None
    if unknown := sorted(set(decided.values) - VALUES):
        raise TypeError(f"these parts of a fix cannot be set: {', '.join(unknown)}")
    entries = []
    for step in decided.steps:
        if step.state not in NEXT[row.state]:
            raise TransitionError(f"{row.state} is not followed by {step.state}")
        row.state = step.state
        if step.state == "undo_failed":
            row.acknowledged_at = None  # every failure has to be seen
        entries.append({"at": step.at or now, "state": step.state, "text": step.text})
    if entries:
        row.timeline = [*(row.timeline or ()), *entries]
        row.completed_at = now if row.state in ENDED else None
    for name, value in decided.values.items():
        setattr(row, name, value)
    row.updated_at = now
    for entry in decided.audit:
        _add_audit(session, fix_id, entry, now)
    session.flush()
    return Changed(stored_fix(row), tuple(step.state for step in decided.steps))


def _add_audit(session: Session, fix_id: str, entry: Audit, now: str) -> None:
    session.add(
        AuditRecord(
            ts=now,
            actor=entry.actor,
            action=entry.action,
            target=f"RemediationFix/{fix_id}",
            request_id=entry.request_id,
            detail=dict(entry.detail),
        )
    )


# ---------------------------------------------------------------- reads


def open_statement() -> Select[FixRecord]:
    """Every fix that has not ended, the oldest first."""
    return select(FixRecord).where(_is_open()).order_by(FixRecord.created_at, FixRecord.id)


def list_statement(flt: FixFilter, *, after: Sequence[Any] | None, limit: int) -> Select[FixRecord]:
    """The newest first, by (created_at desc, id desc)."""
    query = select(FixRecord)
    if flt.states:
        query = query.where(FixRecord.state.in_(flt.states))
    for kind, ref in (("finding", flt.finding), ("incident", flt.incident)):
        if ref is not None:
            query = query.where(FixRecord.trigger_type == kind, FixRecord.trigger_id == ref)
    if after is not None:
        created, last = (str(value) for value in after)
        query = query.where(
            or_(FixRecord.created_at < created, and_(FixRecord.created_at == created, FixRecord.id < last))
        )
    return query.order_by(FixRecord.created_at.desc(), FixRecord.id.desc()).limit(limit)


def counts(session: Session) -> dict[str, int]:
    """The overview's `fixes`."""
    by_state: dict[str, int] = {}
    query = select(FixRecord.state, func.count()).where(_is_open()).group_by(FixRecord.state)
    for state, count in session.execute(query):
        by_state[str(state)] = int(count)
    return {
        "waiting": by_state.get("awaiting_approval", 0),
        "watching": sum(by_state.get(state, 0) for state in IN_HAND),
        "undo_failed": by_state.get("undo_failed", 0),
    }


def ended_before(cutoff: str) -> ColumnElement[bool]:
    """What the retention may delete: never an open fix, or a failed undo that nobody has seen."""
    seen = and_(FixRecord.state == "undo_failed", FixRecord.acknowledged_at < cutoff)
    return or_(FixRecord.completed_at < cutoff, seen)


def choice_ms_statement(limit: int) -> Select[int | None]:
    """How long the last picks of a model took, the newest first."""
    query = select(FixRecord.choice_ms).where(FixRecord.choice_ms.is_not(None))
    return query.order_by(FixRecord.created_at.desc(), FixRecord.id.desc()).limit(limit)

"""The decision table: what the fixer does next with one fix. Pure: no requests, no clock, no state.

`next_step` looks at the resource, the target as it is now, the time, what the operator allowed and the
recent changes. It returns exactly one step: the first rule that matches wins. A fix is found in
`Applying` only when the write got no clear answer or the fixer restarted, because otherwise the write
goes straight on to `Verifying`.

    Pending     no approval, and withdrawn or expired            wait: it ends without a change
                the plan does not match its own hash             Refused
                a candidate without a dry run is not allowed     its check fails, without a request
                the policy that guards the fixer is not proven   wait: a dry run would say too little
                a candidate without a dry run                    send its dry run
                every dry run failed                             Refused, with each reason
                otherwise                                        Checked
    Checked     no approval                                      wait
                withdrawn, judged or undone before the write     Refused
                the approval is for another plan                 Refused
                the plan has expired                             Refused
                the approval is more than 2 minutes old          Refused
                the approval lies in the future                  Refused
                the approved candidate is not in the plan        Refused
                its dry run did not pass                         Refused
                its target is not allowed                        Refused
                too many changes in the last hour                Refused
                another change is made, watched or undone        wait
                the policy that guards the fixer is not proven   wait: the approval runs out
                the target cannot be read                        wait: the approval runs out
                the target is gone, replaced or being deleted    Refused
                the change does not fit the target now           Refused
                otherwise                                        write
    Applying    the target cannot be read                        wait
                the target is gone or replaced                   Superseded
                a changed field holds the fix's value            Verifying
                a changed field cannot be compared for 10 min    UndoFailed: nobody can tell
                a changed field cannot be compared               wait
                only old values, 60 seconds after the intent     Refused: nothing was changed
                only old values                                  wait: the write may still arrive
                otherwise                                        Superseded
    Verifying   a person asked for the undo                      Undoing
                the verdict is works                             Done
                the target cannot be read                        wait
                the target is gone or replaced                   Superseded
                no changed field holds the fix's value           Superseded
                the verdict is does_not_work                     Undoing
                the verdict is cannot_tell                       Undoing
                the verdict is partly_works                      wait: for a person
                before undoAt                                    wait
                the API server is only just back                 wait longer, 10 minutes in all
                otherwise                                        Undoing
    Undoing     the target cannot be read                        wait
                the target is gone or replaced                   Superseded
                refused for 10 minutes                           UndoFailed
                refused a moment ago                             wait
                a changed field holds the fix's value            send the undo
                a changed field holds the old value              Done: the old values are back
                otherwise                                        Superseded
    UndoFailed  a person asked for the undo again                Undoing
                otherwise                                        wait
    Done        always                                           wait
    Superseded  always                                           wait
    Refused     always                                           wait
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.fields import FIX, OLD, UNKNOWN
from kubepulse.fixer.model import (
    APPLYING,
    CHECKED,
    DONE,
    IN_HAND,
    PENDING,
    REFUSED,
    SUPERSEDED,
    UNDO_FAILED,
    UNDOING,
    VERIFYING,
    Candidate,
    Fix,
    plan_hash,
)

APPROVAL_S: Final = 120  # an approval is used within this time or not at all
IN_FLIGHT_S: Final = 60  # a write without an answer can still arrive this long after the intent
SIGNALS_S: Final = 80  # after an outage core's signals need this long to be fresh (a NodeReport's age)
MAX_EXTRA_S: Final = 600  # how long the waits after outages last, all together
UNDO_FOR_S: Final = 600  # how long a refused undo, or a look that is refused, is tried again

WRITTEN: Final = "The change is written and waits for a verdict."

# Where the target is.
HERE: Final = "here"
DELETING: Final = "deleting"
GONE: Final = "gone"
REPLACED: Final = "replaced"  # another object with the same name

GONE_TEXT: Final = {
    GONE: "the object no longer exists",
    REPLACED: "the object was deleted and created again",
    DELETING: "the object is being deleted",
}


# ---------------------------------------------------------------- what the table looks at


@dataclass(frozen=True)
class Seen:
    """The target as the fixer just read it."""

    place: str = HERE
    refusal: str | None = None  # before the write: why the change does not fit the target
    fields: tuple[str, ...] = ()  # after the write: what each changed field holds (fields.FIX, OLD...)
    changed_by: str | None = None  # who wrote the fields that hold something else, when known


@dataclass(frozen=True)
class Now:
    at: datetime  # the wall clock, to compare with times that other programs wrote
    since_write: float = 0.0  # seconds since the write, on the fixer's own clock
    api_back_for: float = 0.0  # seconds since when the API server has answered every time
    undo_refused_for: float = 0.0  # seconds since the undo was refused for the first time
    may_retry: bool = True  # False for a short while after a refused undo
    guarded: bool = True  # the admission policy `kubepulse-fixer-guard` has proven to be at work


@dataclass(frozen=True)
class Recent:
    changes: int = 0  # changes made in the last hour, undos not counted
    another: bool = False  # another change is being made, watched or undone


def recent(fixes: Iterable[Fix], fix: Fix, now: datetime) -> Recent:
    """Counted from the stored objects, so a restart does not start the count again."""
    changes, another = 0, False
    for other in fixes:
        if other.applied is not None and other.phase != REFUSED:
            changes += (other.applied.at or other.applied.intent_at) > now - timedelta(hours=1)
        if other.uid != fix.uid and other.phase in IN_HAND:
            # A partly working fix can wait for its person for days. It does not hold up the others.
            another = another or not (other.phase == VERIFYING and other.verdict == "partly_works")
    return Recent(changes, another)


# ---------------------------------------------------------------- what it can answer


@dataclass(frozen=True)
class Wait:
    """Nothing to do now."""


@dataclass(frozen=True)
class DryRun:
    """Send the change of one candidate with dryRun=All and store the result."""

    candidate: Candidate


@dataclass(frozen=True)
class FailCheck:
    """Store a failed check without asking the API server."""

    candidate: Candidate
    detail: str


@dataclass(frozen=True)
class Enter:
    """Store a new phase. The target is not touched."""

    phase: str
    message: str
    undo_reason: str | None = None  # an undo begins, for this reason
    undo_result: str | None = None  # an undo ended like this


@dataclass(frozen=True)
class Write:
    """Store the intent and the undo, then make the change."""

    candidate: Candidate


@dataclass(frozen=True)
class WaitLonger:
    """Give core more time for a verdict, because the API server was away."""

    seconds: int


@dataclass(frozen=True)
class Undo:
    """Put the old values back into the fields that still hold the fix's values."""


Step = Wait | DryRun | FailCheck | Enter | Write | WaitLonger | Undo


def refused(reason: str) -> Enter:
    return Enter(REFUSED, sentence(f"Nothing was changed: {reason}"))


def sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?", "…")) else text + "."


# ---------------------------------------------------------------- the table


def in_order(fixes: Iterable[Fix]) -> list[Fix]:
    """The fixes that may need a step, the most urgent first: what was changed, a failed undo, the oldest
    approval, then plans that wait for their dry run."""

    def key(fix: Fix) -> tuple[int, str]:
        if fix.phase in IN_HAND:
            return 0, "" if fix.applied is None else fix.applied.intent_at.isoformat()
        if fix.phase == UNDO_FAILED:
            return 1, fix.created
        if fix.phase == CHECKED:
            return 2, "" if fix.approval is None else fix.approval.at.isoformat()
        return 3, fix.created

    open_fixes = [
        f
        for f in fixes
        if f.phase in (*IN_HAND, UNDO_FAILED, PENDING) or (f.phase == CHECKED and f.approval is not None)
    ]
    return sorted(open_fixes, key=lambda f: (*key(f), f.name))


def needs_target(fix: Fix) -> bool:
    """Whether the table looks at the target for this fix."""
    return fix.phase in IN_HAND or (fix.phase == CHECKED and fix.approval is not None)


def is_active(fix: Fix) -> bool:
    """A fix that is approved, watched or being undone: the fixer then looks every 2 seconds."""
    return needs_target(fix) or (fix.phase == UNDO_FAILED and fix.undo_requests > fix.undo_answers)


def next_step(fix: Fix, seen: Seen | None, now: Now, allowed: AllowList, others: Recent) -> Step:
    """The first rule that matches. `seen` is None when the target was not read, or could not be read
    because the API server does not answer."""
    if fix.phase == PENDING:
        return _pending(fix, now, allowed)
    if fix.phase == CHECKED:
        return _checked(fix, seen, now, allowed, others)
    if fix.phase == APPLYING:
        return _applying(fix, seen, now)
    if fix.phase == VERIFYING:
        return _verifying(fix, seen, now)
    if fix.phase == UNDOING:
        return _undoing(seen, now)
    if fix.phase == UNDO_FAILED and fix.undo_requests > fix.undo_answers:
        return Enter(UNDOING, "A person asked for the undo again.", undo_reason="requested")
    return Wait()


def _pending(fix: Fix, now: Now, allowed: AllowList) -> Step:
    if fix.approval is None and (fix.withdrawn or now.at >= fix.expires_at):
        return Wait()
    if fix.plan_hash != plan_hash(fix.candidates):
        return refused("the plan does not match its own hash")
    for candidate in fix.candidates:
        if candidate.id not in fix.checks:
            if (reason := allowed.why_not(candidate.target)) is not None:
                return FailCheck(candidate, reason)
            return DryRun(candidate) if now.guarded else Wait()
    if "pass" not in fix.checks.values():
        details = {c["candidateId"]: c.get("detail") for c in fix.status.get("checks") or ()}
        return refused("; ".join(f"{c.id}: {details.get(c.id)}" for c in fix.candidates))
    return Enter(CHECKED, "The plan is checked and waits for an approval.")


def _checked(fix: Fix, seen: Seen | None, now: Now, allowed: AllowList, others: Recent) -> Step:
    approval = fix.approval
    if approval is None:
        return Wait()
    if fix.withdrawn or fix.verdict is not None or fix.undo_requests:
        return refused("the plan was withdrawn before the write")
    if not approval.plan_hash == fix.plan_hash == plan_hash(fix.candidates):
        return refused("the approval is for another plan")
    if now.at >= fix.expires_at:
        return refused("the plan has expired")
    age = (now.at - approval.at).total_seconds()
    if age > APPROVAL_S:
        why = ", because another change was still in progress" if others.another else ""
        return refused(f"the approval is more than 2 minutes old{why}")
    if age < -APPROVAL_S:
        return refused("the approval lies in the future; the clocks of core and the fixer differ")
    candidate = fix.candidate(approval.candidate_id)
    if candidate is None:
        return refused("the approval names a candidate the plan does not have")
    if fix.checks.get(candidate.id) != "pass":
        return refused(f"the dry run of {candidate.id} did not pass")
    if (reason := allowed.why_not(candidate.target)) is not None:
        return refused(reason)
    if others.changes >= allowed.max_per_hour:
        return refused(f"the limit of changes in one hour ({allowed.max_per_hour}) is reached")
    if others.another or not now.guarded or seen is None:
        return Wait()
    if seen.place != HERE:
        return refused(GONE_TEXT[seen.place])
    if seen.refusal is not None:
        return refused(seen.refusal)
    return Write(candidate)


def _applying(fix: Fix, seen: Seen | None, now: Now) -> Step:
    """The intent is stored, and nobody knows whether the write arrived. It is never sent again: the
    object says what happened."""
    if seen is None or fix.applied is None:
        return Wait()
    if seen.place in (GONE, REPLACED):
        return _superseded(seen)
    if FIX in seen.fields:
        return Enter(VERIFYING, WRITTEN)
    since_intent = (now.at - fix.applied.intent_at).total_seconds()
    if UNKNOWN in seen.fields:
        if since_intent < UNDO_FOR_S:
            return Wait()
        return Enter(UNDO_FAILED, "Nobody can tell whether the change arrived.", undo_result="failed")
    if set(seen.fields) == {OLD}:
        if since_intent < IN_FLIGHT_S:
            return Wait()
        return refused("the API server did not answer in time, and the old values are still there")
    return _superseded(seen)


def _verifying(fix: Fix, seen: Seen | None, now: Now) -> Step:
    applied = fix.applied
    if fix.undo_requests > fix.undo_answers:
        return Enter(UNDOING, "A person asked for the undo.", undo_reason="requested")
    if fix.verdict == "works":
        return Enter(DONE, "The change works and stays.")
    if seen is None or applied is None or applied.at is None or applied.undo_at is None:
        return Wait()
    if seen.place in (GONE, REPLACED) or not {FIX, UNKNOWN} & set(seen.fields):
        return _superseded(seen)
    if fix.verdict == "does_not_work":
        return Enter(UNDOING, "The change does not work.", undo_reason="does_not_work")
    if fix.verdict == "cannot_tell":
        return Enter(UNDOING, "Nobody can tell whether the change works.", undo_reason="cannot_tell")
    if fix.verdict == "partly_works" or now.since_write < (applied.undo_at - applied.at).total_seconds():
        return Wait()
    candidate = fix.candidate(applied.candidate_id)
    fresh = (0 if candidate is None else candidate.hold_s) + SIGNALS_S
    longer = min(fresh - now.api_back_for, MAX_EXTRA_S - applied.extra_s)
    if longer > 0:
        return WaitLonger(math.ceil(longer))
    return Enter(UNDOING, "No verdict arrived in time.", undo_reason="no_verdict")


def _undoing(seen: Seen | None, now: Now) -> Step:
    if seen is None:
        return Wait()
    if seen.place in (GONE, REPLACED):
        return _superseded(seen)
    if {FIX, UNKNOWN} & set(seen.fields):
        if now.undo_refused_for >= UNDO_FOR_S:
            return Enter(UNDO_FAILED, "The old values are not back.", undo_result="failed")
        return Undo() if now.may_retry else Wait()
    if OLD in seen.fields:
        kept = " Another program changed some of the same fields, and that change stays."
        only_old = set(seen.fields) == {OLD}
        return Enter(DONE, "The old values are back." + ("" if only_old else kept), undo_result="restored")
    return _superseded(seen)


def _superseded(seen: Seen) -> Enter:
    """None of the fix's values is left, so there is nothing to undo."""
    if seen.place in (GONE, REPLACED):
        text = f"After the write {GONE_TEXT[seen.place]}."
    else:
        who = seen.changed_by or "Another program"
        text = f"{who} changed the same fields after the write. That change stays."
    return Enter(SUPERSEDED, text, undo_result="superseded")

"""What core does next about an open fix. Pure: the record, the resource and the time go in.

Which of the two counts for what is the table "The record and the resource" in data-formats §11.
`next_change` says how the record goes on, `next_patch` what the resource has to hear. A decision of a
person is stored in the record first and sent afterwards, so after a crash the next round sends it.

    planning, choosing    paused                                     rejected
                          another process planned it                 failed: interrupted
    checking              the same, and:
                          the fixer has checked the plan             awaiting_approval, or refused
                          no answer of the fixer for 5 minutes       failed
    awaiting_approval     paused                                     rejected
                          nobody decided in time                     expired
                          the resource is gone                       refused
    applying              how things are before the change           store it
                          the resource does not have the approval    send it, for 2 minutes
                          paused, or the approval was not used       withdraw it, then refused
                          the resource is gone before the write      refused
    verifying             the signals allow a verdict                store it, then send it
                          a person asked for the undo                send that, and give no verdict
    applying, verifying,  the fixer owes an answer for 5 minutes and  undo_failed, or fixed when the change
    undoing, partly_works does not run, or for 25 minutes            works
    partly_works          a person keeps it, or wants the undo       send the verdict works, or the undo
    undo_failed           a person asked for the undo again          send that
                          a person has seen it, and the fixer is     tell it to leave the change alone, or
                          back                                       what was decided before
    applying and later    the fixer went on                          the same states, one by one
                          the resource is gone after the write       undo_failed, or fixed when it worked
    every end             the resource still waits                   withdraw it
                          the fixer has not heard the verdict yet    send it
    no record             the change is older than a day             tell the fixer to leave it alone

While approved fixes are switched off there is no fixer, and core may not read the resource.
`switched_off` then ends what is open, so nothing waits for an answer that cannot come.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.fixer.decide import APPROVAL_S, MAX_EXTRA_S, UNDO_FOR_S
from kubepulse.fixer.model import (
    APPLYING,
    CHECKED,
    DONE,
    REFUSED,
    SUPERSEDED,
    UNDO_FAILED,
    UNDOING,
    VERIFYING,
    Fix,
    format_time,
)
from kubepulse.fixes import resource
from kubepulse.fixes.model import Plan
from kubepulse.fixes.record import Record, about, approved, entered, seconds_between, undo_with, verdict
from kubepulse.fixes.resource import BEFORE_WRITE
from kubepulse.fixes.verdict import judge
from kubepulse.fixes.verify import Reading
from kubepulse.store.fixes import ENDED, NEXT, PLANNED, Audit, Change, Step, StoredFix

CHECK_S: Final = 300  # the fixer checks a plan within seconds; after this time it is not running
# The fixer refuses an approval that is 2 minutes old. Its clock may be up to 2 minutes behind core's, so
# only after 4 minutes can core be sure that it will not use the approval any more.
GIVE_UP_S: Final = 2 * APPROVAL_S
# How long the fixer may owe an answer. Without a fresh Lease it does not run. One that runs may wait after an
# outage and try a refused undo again, 10 minutes each.
SILENT_S: Final = 300.0
SLOW_S: Final = SILENT_S + MAX_EXTRA_S + UNDO_FOR_S
FORGOTTEN_S: Final = 86400.0  # a change without a record is left alone when its time was over a day ago

FIXER: Final = "kubepulse-fixer"  # who the audit log names for what nobody asked for
CORE: Final = "kubepulse-core"
INTERRUPTED: Final = "interrupted"
WORKS: Final = "works"
PARTLY_WORKS: Final = "partly_works"
SWITCHED_OFF: Final = "Approved fixes were switched off (remediation.fix.enabled)"

_ENDS: Final = {SUPERSEDED: "superseded", UNDO_FAILED: "undo_failed", REFUSED: "refused"}
_MADE: Final = "The change is made. KubePulse watches whether it works."
_WORKED: Final = "The change works, and nobody undid it."
_UNDONE_BECAUSE: Final = {
    "no_verdict": "No verdict arrived in time, so the old values come back.",
    "does_not_work": "The change does not work, so the old values come back.",
    "cannot_tell": "Nobody can tell whether the change works, so the old values come back.",
    "requested": "A person asked for the undo, so the old values come back.",
}


@dataclass(frozen=True)
class Gone:
    """There is no such resource, or nobody can read it. `last` is how it was when it was deleted, when
    core saw that."""

    last: Fix | None = None


@dataclass(frozen=True)
class Paused:
    text: str  # one sentence for people
    by: str | None = None  # None: the chart says so


@dataclass(frozen=True)
class Look:
    """What core knows about a fix besides its record."""

    resource: Fix | Gone | None = None  # None: not known at the moment
    paused: Paused | None = None
    working: bool = False  # this process plans the fix
    plan: Plan | None = None  # of a fix this process plans
    command: str | None = None  # what undoes the change by hand
    baseline: Mapping[str, Any] | None = None  # how things are now, before the change (`verify.baseline`)
    readings: Sequence[Reading] | None = None  # the signals now; None: nobody looked in this round
    watched_since: str = ""  # since when this process has looked at them regularly
    helped: bool = False  # more pods work than before the change, but not all (`verify.helped`)
    owed_s: float = 0.0  # so long core has seen, without a break, that the fixer has something to do
    fixer_runs: bool = True  # it renewed its Lease lately


# ---------------------------------------------------------------- how the record goes on


def next_change(fix: StoredFix, look: Look, now: str) -> Change | None:
    """The next states and values of an open fix, None when there is nothing new."""
    record = fix.document
    state = record["state"]
    if look.paused is not None and (state in PLANNED or state == "awaiting_approval"):
        audit = Audit(look.paused.by or CORE, "fix.reject", {**about(record), "reason": "paused"})
        return Change((Step("rejected", look.paused.text),), audit=(audit,))
    if state in PLANNED:
        if not look.working:
            return None if fix.owner is None else failed(INTERRUPTED, "Core was restarted meanwhile.")
        return _checking(record, look, now) if state == "checking" else None
    if state == "awaiting_approval":
        return _waiting(record, look.resource, now)
    seen = look.resource
    if isinstance(seen, Gone):
        told = None if seen.last is None else _follow(fix, seen.last, look)
        return told or _lost(fix, seen.last, look, now)
    if seen is None:
        return None
    return _follow(fix, seen, look) or _judge(fix, seen, look, now) or _silent(fix, seen, look, now)


def failed(error: str, text: str) -> Change:
    """Planning ended without a plan."""
    return Change((Step("failed", text),), {"error": error})


def _refused(text: str) -> Change:
    return Change((Step("refused", text),), {"error": text})


def _checking(record: Record, look: Look, now: str) -> Change | None:
    seen, plan = look.resource, look.plan
    if isinstance(seen, Fix) and plan is not None and seen.phase in (CHECKED, REFUSED):
        checked = plan.with_dry_runs(resource.dry_runs(seen))
        values = {"candidates": [c.to_dict() for c in checked.candidates]}
        if seen.phase == REFUSED:
            refusal = _refused(_message(seen))
            return Change(refusal.steps, {**refusal.values, **values})
        ready = sum(c.approvable for c in checked.candidates)
        text = f"{ready} of {len(checked.candidates)} changes can be approved. A person decides."
        return Change((Step("awaiting_approval", text),), values)
    if seconds_between(entered(record), now) < CHECK_S:
        return None
    error = f"{FIXER} did not check the plan within {CHECK_S // 60} minutes"
    return failed(error, "The fixer did not answer. Its pod may not run, or it may not be ready.")


def _waiting(record: Record, seen: Fix | Gone | None, now: str) -> Change | None:
    if now >= record["expires_at"]:
        return Change((Step("expired", "Nobody decided in time."),))
    if isinstance(seen, Gone):
        return _refused("The RemediationFix is gone, so this plan can no longer be approved.")
    if seen is not None and (seen.withdrawn or seen.phase not in BEFORE_WRITE):
        return _refused("The fixer no longer accepts an approval for this plan.")
    return None


def _follow(fix: StoredFix, seen: Fix, look: Look) -> Change | None:
    """After the approval the resource says what happened."""
    record = fix.document
    if seen.phase in BEFORE_WRITE:
        if record["state"] != "applying":
            return None
        if not seen.withdrawn:
            first = fix.baseline is None and look.baseline is not None
            return Change(values={"baseline": look.baseline}) if first else None
        why = "The fixer did not use the approval in time." if look.paused is None else look.paused.text
        return _refused(f"{why} Nothing was changed.")
    steps = _steps(record["state"], _path(seen))
    command = fix.undo_command or look.command
    values: dict[str, Any] = {}
    audit: list[Audit] = []
    if record["state"] == "applying" and steps and seen.applied is not None:
        values |= {"applied_at": format_time(seen.applied.at or seen.applied.intent_at)}
        values |= {"undo_command": command}
        detail = {**about(record), "candidate": seen.applied.candidate_id}
        audit.append(Audit(FIXER, "fix.apply", detail))
    watched = resource.verification(seen, record["verification"])
    undone = resource.undo(seen, record["undo"], command)
    values |= {
        name: found
        for name, found in (("verification", watched), ("undo", undone))
        if found is not None and found != record[name]
    }
    states = [step.state for step in steps]
    if "undoing" in states and undone is not None and undone["reason"] != "requested":
        audit.append(Audit(FIXER, "fix.undo", {**about(record), "reason": undone["reason"]}))
    if states[-1:] == ["refused"]:
        values["error"] = _message(seen)
    return Change(steps, values, tuple(audit)) if steps or values else None


def _judge(fix: StoredFix, seen: Fix, look: Look, now: str) -> Change | None:
    """What the signals say about a change that is watched. A verdict is given once. Only a change that
    partly works is looked at further, because a person still decides about it."""
    record, chosen = fix.document, approved(fix.document)
    watched = record["verification"]
    if look.readings is None or chosen is None or watched is None or seen.phase != VERIFYING:
        return None
    if watched["verdict"] not in (None, "partly_works") or fix.undo_requests > seen.undo_answers:
        return None
    found = judge(
        look.readings,
        watched["signals"],
        hold_s=chosen["hold_s"],
        undo_at=watched["undo_at"],
        now=now,
        watched_since=look.watched_since,
        partly=look.helped,
    )
    changed = {**watched, "signals": list(found.signals)}
    if watched["verdict"] is not None or found.verdict is None:
        return Change(values={"verification": changed}) if changed != watched else None
    changed |= {"verdict": found.verdict, "detail": found.detail}
    steps = (Step("partly_works", found.detail),) if found.verdict == "partly_works" else ()
    detail = {**about(record), "verdict": found.verdict, "detail": found.detail}
    return Change(steps, {"verification": changed}, (Audit(CORE, "fix.verdict", detail),))


def _message(seen: Fix) -> str:
    return str(seen.status.get("message") or "The fixer gave no reason.")


def _path(seen: Fix) -> list[Step]:
    """The states a resource has gone through since the write, the oldest first."""
    applied = seen.applied
    undo: Mapping[str, Any] = seen.status.get("undo") or {}
    path = []
    if applied is not None and applied.at is not None:
        path.append(Step("verifying", _MADE, format_time(applied.at)))
    if undo.get("startedAt"):
        text = _UNDONE_BECAUSE.get(str(undo.get("reason")), _UNDONE_BECAUSE["requested"])
        path.append(Step("undoing", text, undo["startedAt"]))
    end = _ENDS.get(seen.phase)
    if seen.phase == DONE:
        end = "undone" if undo.get("result") == "restored" else "fixed"
    if end is not None:
        path.append(Step(end, _message(seen), undo.get("completedAt")))
    return path


def _steps(state: str, path: Sequence[Step]) -> tuple[Step, ...]:
    """What of the path the record does not have yet."""
    if path and path[-1].state == state:
        return ()
    steps = []
    for step in path:
        if step.state in NEXT[state]:
            steps.append(step)
            state = step.state
    return tuple(steps)


def owes(seen: Fix, now: str) -> bool:
    """Whether it is the fixer's turn after the write. It waits for core or a person otherwise."""
    if seen.phase in (APPLYING, UNDOING):
        return True
    if seen.phase != VERIFYING:
        return False
    if seen.undo_requests > seen.undo_answers or seen.verdict not in (None, PARTLY_WORKS):
        return True
    undo_at = None if seen.applied is None else seen.applied.undo_at
    return seen.verdict is None and undo_at is not None and now > format_time(undo_at)


def _silent(fix: StoredFix, seen: Fix, look: Look, now: str) -> Change | None:
    """The fixer does not answer. Nothing else would ever end this fix, and it holds up all others. When the
    fixer comes back, it finishes what was decided, and the record follows."""
    record = fix.document
    if record["state"] == "undo_failed" or look.owed_s < (SLOW_S if look.fixer_runs else SILENT_S):
        return None
    if verdict(record) == "works":
        return Change((Step("fixed", _WORKED),))
    error = "The fixer does not answer, so the change may still be there."
    if seen.phase == APPLYING:
        error = "The fixer does not answer, and nobody can tell whether the change was made."
    return _cannot_undo(fix, error, fix.undo_command or look.command, now)


def _lost(fix: StoredFix, last: Fix | None, look: Look, now: str) -> Change | None:
    """Nobody can undo the change any more, and nobody can say what the fixer did last."""
    record = fix.document
    if record["state"] == "undo_failed":
        return None
    if verdict(record) == "works":
        return Change((Step("fixed", _WORKED),))
    error = "The RemediationFix is gone, so the fixer cannot undo the change any more."
    if record["state"] == "applying":
        if last is not None and last.applied is None:
            return _refused("The RemediationFix was deleted before the write. Nothing was changed.")
        error = "The RemediationFix is gone, and nobody can tell whether the change was made."
    return _cannot_undo(fix, error, fix.undo_command or look.command, now)


def _cannot_undo(fix: StoredFix, error: str, command: str | None, now: str) -> Change:
    undo = undo_with(
        fix.document,
        result="failed",
        completed_at=now,
        remaining=[],
        changed_by=None,
        error=error,
        command=command,
        acknowledged=None,
    )
    return Change((Step("undo_failed", error),), {"undo": undo})


def switched_off(fix: StoredFix, now: str) -> Change | None:
    """How an open fix ends when the operator has switched the feature off."""
    record = fix.document
    state = record["state"]
    if state in PLANNED or state == "awaiting_approval":
        audit = Audit(CORE, "fix.reject", {**about(record), "reason": "switched off"})
        return Change((Step("rejected", f"{SWITCHED_OFF}."),), audit=(audit,))
    if state == "undo_failed":
        return None
    if verdict(record) == "works":
        return Change((Step("fixed", _WORKED),))
    known = "KubePulse can neither watch the change nor undo it."
    if state == "applying":
        known = "nobody can tell whether the change was made."
    return _cannot_undo(fix, f"{SWITCHED_OFF}, and {known}", fix.undo_command, now)


# ---------------------------------------------------------------- what the resource has to hear


def next_patch(fix: StoredFix | None, seen: Fix, now: str, paused: Paused | None) -> Mapping[str, Any] | None:
    """A merge patch, or None. `fix` is None when there is no record."""
    if seen.phase not in BEFORE_WRITE:
        return _forgotten(seen, now) if fix is None else _after_the_write(fix, seen, now)
    if seen.withdrawn:
        return None
    if fix is None or fix.document["state"] in ENDED:
        return resource.WITHDRAW
    record = fix.document
    if record["state"] != "applying":
        return None
    age = seconds_between(record["approval"]["at"], now)
    if paused is not None or age >= (APPROVAL_S if seen.approval is None else GIVE_UP_S):
        return resource.WITHDRAW
    if seen.approval is None and fix.baseline is not None:
        return resource.approval_patch(record["approval"], record["plan_hash"])
    return None


def _forgotten(seen: Fix, now: str) -> Mapping[str, Any] | None:
    """Nobody expects any more that a change is undone whose time was over long ago."""
    undo_at = None if seen.applied is None else seen.applied.undo_at
    if seen.phase != VERIFYING or seen.verdict is not None or undo_at is None:
        return None
    if seconds_between(format_time(undo_at), now) < FORGOTTEN_S:
        return None
    return {"spec": resource.verdict(WORKS, "KubePulse has no record of this change, so it stays.", now)}


def _decided(fix: StoredFix, seen: Fix) -> tuple[str, str] | None:
    """The verdict that the fixer has not heard yet, and why."""
    record = fix.document
    found = verdict(record)
    taken_over = record["state"] == "undo_failed" and (record["undo"] or {}).get("acknowledged")
    if taken_over and found in (None, PARTLY_WORKS) and fix.undo_requests <= seen.undo_answers:
        # A person looks after the change now. An undo long afterwards would surprise everybody.
        return WORKS, "A person has seen that KubePulse could not undo this change, and looks after it."
    return None if found is None else (found, record["verification"]["detail"])


def _after_the_write(fix: StoredFix, seen: Fix, now: str) -> Mapping[str, Any] | None:
    """The verdict, and the undo that a person asked for."""
    record, decided = fix.document, _decided(fix, seen)
    spec: dict[str, Any] = {}
    open_to_it = seen.phase == VERIFYING and seen.verdict in (None, PARTLY_WORKS)
    if open_to_it and decided is not None and decided[0] != seen.verdict:
        spec |= resource.verdict(*decided, now)
    if seen.phase in (VERIFYING, UNDO_FAILED) and fix.undo_requests > seen.undo_requests:
        spec |= resource.undo_request(record["undo"]["requested_by"], fix.undo_requests, now)
    return {"spec": spec} if spec else None

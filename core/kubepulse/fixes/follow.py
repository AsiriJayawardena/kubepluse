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
    applying              the resource does not have the approval    send it, for 2 minutes
                          paused, or the approval was not used       withdraw it, then refused
                          the resource is gone before the write      refused
    applying and later    the fixer went on                          the same states, one by one
                          the resource is gone after the write       undo_failed
    every end             the resource still waits                   withdraw it
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.fixer.decide import APPROVAL_S
from kubepulse.fixer.model import (
    CHECKED,
    DONE,
    PENDING,
    REFUSED,
    SUPERSEDED,
    UNDO_FAILED,
    Fix,
    format_time,
)
from kubepulse.fixes import resource
from kubepulse.fixes.model import Plan
from kubepulse.fixes.record import Record, about, entered, seconds_between
from kubepulse.store.fixes import ENDED, NEXT, PLANNED, Audit, Change, Step, StoredFix

CHECK_S: Final = 300  # the fixer checks a plan within seconds; after this time it is not running
# The fixer refuses an approval that is 2 minutes old. Its clock may be up to 2 minutes behind core's, so
# only after 4 minutes can core be sure that it will not use the approval any more.
GIVE_UP_S: Final = 2 * APPROVAL_S

FIXER: Final = "kubepulse-fixer"  # who the audit log names for what nobody asked for
CORE: Final = "kubepulse-core"
INTERRUPTED: Final = "interrupted"

_BEFORE_WRITE: Final = (PENDING, CHECKED)
_ENDS: Final = {SUPERSEDED: "superseded", UNDO_FAILED: "undo_failed", REFUSED: "refused"}
_MADE: Final = "The change is made. KubePulse watches whether it works."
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
    return None if seen is None else _follow(fix, seen, look)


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
    if seen is not None and (seen.withdrawn or seen.phase not in _BEFORE_WRITE):
        return _refused("The fixer no longer accepts an approval for this plan.")
    return None


def _follow(fix: StoredFix, seen: Fix, look: Look) -> Change | None:
    """After the approval the resource says what happened."""
    record = fix.document
    if seen.phase in _BEFORE_WRITE:
        if record["state"] != "applying" or not seen.withdrawn:
            return None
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


def _message(seen: Fix) -> str:
    return str(seen.status.get("message") or "The fixer gave no reason.")


def _path(seen: Fix) -> list[Step]:
    """The states a resource has gone through since the write, the oldest first."""
    applied, undo = seen.applied, seen.status.get("undo") or {}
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


def _lost(fix: StoredFix, last: Fix | None, look: Look, now: str) -> Change | None:
    """Nobody can undo the change any more, and nobody can say what the fixer did last."""
    record = fix.document
    if record["state"] == "undo_failed":
        return None
    error = "The RemediationFix is gone, so the fixer cannot undo the change any more."
    if record["state"] == "applying":
        if last is not None and last.applied is None:
            return _refused("The RemediationFix was deleted before the write. Nothing was changed.")
        error = "The RemediationFix is gone, and nobody can tell whether the change was made."
    before = record["undo"] or {}
    undo = {
        "reason": before.get("reason"),
        "requested_by": before.get("requested_by"),
        "result": "failed",
        "started_at": before.get("started_at"),
        "completed_at": now,
        "remaining": [],
        "changed_by": None,
        "error": error,
        "command": fix.undo_command or look.command,
        "acknowledged": None,
    }
    return Change((Step("undo_failed", error),), {"undo": undo})


# ---------------------------------------------------------------- what the resource has to hear


def next_patch(
    record: Record | None, seen: Fix, now: str, paused: Paused | None
) -> Mapping[str, Any] | None:
    """A merge patch, or None. `record` is None when there is none, or when the fix has ended."""
    if seen.withdrawn or seen.phase not in _BEFORE_WRITE:
        return None
    if record is None or record["state"] in ENDED:
        return resource.WITHDRAW
    if record["state"] != "applying":
        return None
    age = seconds_between(record["approval"]["at"], now)
    if paused is not None or age >= (APPROVAL_S if seen.approval is None else GIVE_UP_S):
        return resource.WITHDRAW
    if seen.approval is None:
        return resource.approval_patch(record["approval"], record["plan_hash"])
    return None

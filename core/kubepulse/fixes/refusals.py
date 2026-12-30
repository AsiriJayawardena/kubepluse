"""Why a request about a fix is turned down, in the order of api.md, "Fixes". Pure: on the store's `Facts`.

Each function runs inside the transaction that stores its result (`store/fixes.py`), so what it reads
cannot change before the decision is stored. It raises `JobRefused`, which the API answers as a problem.

`approving` is the only place in core that leads to `applying`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from kubepulse.fixes.follow import Paused
from kubepulse.fixes.record import (
    Record,
    about,
    candidate,
    seconds_after,
    seconds_between,
    undo_with,
    verdict,
)
from kubepulse.fixes.verdict import MAX_DETAIL
from kubepulse.remediation.jobs import RETRY_AFTER_SECONDS, JobRefused
from kubepulse.store.fixes import PLANNED, Audit, Change, Facts, Pause, Step, Trigger

MAX_NAME: Final = 80
HOUR_S: Final = 3600
CAN_BE_REJECTED: Final = (*PLANNED, "awaiting_approval")
CAN_BE_UNDONE: Final = ("verifying", "partly_works", "undo_failed")


@dataclass(frozen=True)
class Here:
    """What the transaction cannot read in the store: this replica's settings and its cache."""

    paused_in_chart: bool = False
    synced: bool = True
    concurrent_jobs: int = 4
    max_per_hour: int = 4


@dataclass(frozen=True)
class Approval:
    """What the approve route got from a person."""

    plan_hash: str
    candidate_id: str
    stated_name: str
    by: str
    request_id: str | None = None


def disabled() -> JobRefused:
    return JobRefused(403, "fix-disabled", "approved fixes are switched off (remediation.fix.enabled)")


def why_paused(stored: Pause | None, in_chart: bool) -> Paused | None:
    """The stored override wins over the chart (config.md, "Runtime overrides")."""
    if stored is None:
        return Paused("Fixing is paused in the chart (remediation.fix.paused).") if in_chart else None
    return Paused(f"Fixing was paused by {stored.by}.", stored.by) if stored.paused else None


# ---------------------------------------------------------------- what counts for planning and approving


def _may_change_anything(facts: Facts, here: Here) -> None:
    if (paused := why_paused(facts.pause, here.paused_in_chart)) is not None:
        raise JobRefused(409, "fix-paused", paused.text, extra={"reason": paused.text})
    if (failed := facts.unacknowledged) is not None:
        reason = "The undo of an earlier fix failed. A person has to look at it first."
        raise JobRefused(409, "fix-paused", reason, extra={"reason": reason, "unacknowledged_fix_id": failed})


def _needs_cache(here: Here) -> None:
    if not here.synced:
        raise JobRefused(
            503,
            "cache-not-synced",
            "the cluster cache is not synced yet; retry shortly",
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        )


def _the_fix(facts: Facts) -> Record:
    if facts.fix is None:
        raise JobRefused(404, "not-found", "fix not found")
    return facts.fix.document


def _wrong_state(record: Record, wanted: str) -> JobRefused:
    state = record["state"]
    return JobRefused(
        409, "wrong-state", f"the fix is {state.replace('_', ' ')}, {wanted}", extra={"state": state}
    )


# ---------------------------------------------------------------- the requests


def planning(facts: Facts, trigger: Trigger, here: Here) -> None:
    """Whether a fix may be planned for this finding or incident."""
    _may_change_anything(facts, here)
    if not facts.knows(trigger):
        raise JobRefused(404, "not-found", f"{trigger[0]} not found")
    _needs_cache(here)
    if (running := facts.open_for(trigger)) is not None:
        raise JobRefused(
            409,
            "fix-in-progress",
            f"this {trigger[0]} already has a fix that has not ended",
            extra={"fix_id": running},
        )
    if len(jobs := facts.jobs) >= here.concurrent_jobs:
        raise JobRefused(
            429,
            "too-many-jobs",
            f"{len(jobs)} jobs are queued or running (remediation.limits.concurrentJobs)",
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        )


def approving(
    facts: Facts, wanted: Approval, here: Here, *, changed: str | None, not_allowed: str | None
) -> Change:
    """A person's approval of one candidate. `changed` says why the plan no longer fits its target, and
    `not_allowed` why the operator does not let KubePulse make this change now; both None when it is fine."""
    _may_change_anything(facts, here)
    record = _the_fix(facts)
    _needs_cache(here)
    if record["state"] == "expired":
        raise _expired()
    if record["state"] != "awaiting_approval":
        raise _wrong_state(record, "so it does not wait for an approval")
    if wanted.plan_hash != record["plan_hash"]:
        raise JobRefused(409, "plan-changed", "this is not the plan of this fix; load the fix again")
    if changed is not None:
        raise JobRefused(409, "plan-changed", f"the plan no longer fits its object: {changed}")
    if (other := facts.in_progress) is not None:
        raise JobRefused(
            409, "fix-in-progress", "another change is made or watched now", extra={"fix_id": other}
        )
    chosen = candidate(record, wanted.candidate_id)
    if chosen is None:
        raise JobRefused(409, "not-approvable", "the plan has no candidate with this id")
    if (reason := chosen["not_approvable_reason"] or not_allowed) is not None:
        raise JobRefused(409, "not-approvable", f"{chosen['id']} cannot be approved: {reason}")
    if facts.now >= record["expires_at"]:
        raise _expired()
    name = _name(wanted.stated_name)
    _enforce_limit(facts, here.max_per_hour)
    approval: dict[str, Any] = {
        "candidate_id": chosen["id"],
        "by": wanted.by,
        "stated_name": name,
        "name_verified": False,  # everybody shares the dashboard token
        "at": facts.now,
    }
    detail = {
        **about({**record, "approval": approval}),
        "candidate": chosen["id"],
        "plan_hash": wanted.plan_hash,
        "stated_name": name,
    }
    return Change(
        steps=(Step("applying", f"{chosen['id']} was approved. The fixer makes the change."),),
        values={"approval": approval},
        audit=(Audit(wanted.by, "fix.approve", detail, wanted.request_id),),
    )


def _name(stated: str) -> str:
    name = stated.strip()
    if not 1 <= len(name) <= MAX_NAME:
        raise JobRefused(422, "validation", f"stated_name must have 1 to {MAX_NAME} characters")
    return name


def _expired() -> JobRefused:
    return JobRefused(410, "expired", "nobody decided in time; ask for a new fix")


def _enforce_limit(facts: Facts, most: int) -> None:
    """Counted from the changes the fixer has made. The fixer counts again before it writes."""
    written = facts.written_since(seconds_after(facts.now, -HOUR_S))
    if len(written) < most:
        return
    wait = HOUR_S - seconds_between(written[len(written) - most], facts.now)
    raise JobRefused(
        429,
        "too-many-fixes",
        f"{len(written)} changes were made in the last hour (remediation.fix.maxPerHour)",
        headers={"Retry-After": str(max(1, int(wait) + 1))},
    )


def rejecting(facts: Facts, *, by: str, reason: str, request_id: str | None) -> Change:
    """A person declines a plan, or cancels one that is still being made. It works while paused."""
    record = _the_fix(facts)
    if record["state"] not in CAN_BE_REJECTED:
        raise _wrong_state(record, "so it can no longer be declined")
    did = "Declined" if record["state"] == "awaiting_approval" else "Cancelled"
    text, detail = f"{did} by {by}.", about(record)
    if reason:
        text, detail = f"{did} by {by}: {reason}", {**detail, "reason": reason}
    return Change((Step("rejected", text),), audit=(Audit(by, "fix.reject", detail, request_id),))


# ---------------------------------------------------------------- after the change


def undoing(facts: Facts, *, by: str, request_id: str | None, gone: bool) -> Change:
    """A person wants the old values back. `gone`: the RemediationFix no longer exists, so the fixer has
    nothing to undo from. The leader sends the request, and the fixer answers it in the resource."""
    record = _the_fix(facts)
    state, found = record["state"], verdict(record)
    if state not in CAN_BE_UNDONE:
        raise _wrong_state(record, "so there is nothing to undo")
    if gone:
        raise _wrong_state(record, "and its RemediationFix is gone: undo the change by hand")
    assert facts.fix is not None  # noqa: S101 - `_the_fix` has read it
    if state != "undo_failed":
        if found == "works":
            raise _wrong_state(record, "and it is kept already")
        if facts.fix.undo_requests or found in ("does_not_work", "cannot_tell"):
            raise _wrong_state(record, "and its undo is on the way")
    return Change(
        values={
            "undo_requests": facts.fix.undo_requests + 1,
            "undo": undo_with(record, requested_by=by, acknowledged=None),
            "acknowledged_at": None,  # whoever asks again wants to see the new result
        },
        audit=(Audit(by, "fix.undo", {**about(record), "reason": "requested"}, request_id),),
    )


def keeping(facts: Facts, *, by: str, request_id: str | None) -> Change:
    """A person keeps a change that partly works. The fix ends when the fixer has the verdict."""
    record = _the_fix(facts)
    if record["state"] != "partly_works":
        raise _wrong_state(record, "so there is nothing to decide about")
    assert facts.fix is not None  # noqa: S101 - `_the_fix` has read it
    if verdict(record) != "partly_works":
        raise _wrong_state(record, "and it is kept already")
    if facts.fix.undo_requests:
        raise _wrong_state(record, "and its undo is on the way")
    watched = record["verification"]
    kept = {**watched, "verdict": "works", "detail": f"Kept by {by}. {watched['detail']}"[:MAX_DETAIL]}
    return Change(values={"verification": kept}, audit=(Audit(by, "fix.keep", about(record), request_id),))


def acknowledging(facts: Facts, *, by: str, stated_name: str, request_id: str | None) -> Change:
    """A person has seen that an undo failed, so new fixes are possible again."""
    record = _the_fix(facts)
    if record["state"] != "undo_failed":
        raise _wrong_state(record, "so there is no failed undo to confirm")
    if (record["undo"] or {}).get("acknowledged") is not None:
        raise _wrong_state(record, "and a person has confirmed that already")
    name = _name(stated_name)
    seen = {"by": by, "stated_name": name, "at": facts.now}
    detail = {**about(record), "stated_name": name}
    return Change(
        values={"undo": undo_with(record, acknowledged=seen), "acknowledged_at": facts.now},
        audit=(Audit(by, "fix.acknowledge", detail, request_id),),
    )

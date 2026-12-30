"""The loop: read, ask `decide`, do that one step, store the result.

A round lists the RemediationFix objects and goes through them, the most urgent first. It ends with the
first step it takes, so every step starts from what the API server says now. Everything that matters is
in the stored objects. `_Memory` holds only times on the fixer's own clock and numbers of tries, so a
restart loses nothing.

**The write** has five parts, in this order:
1. the dry run of exactly the request that will be sent. Its answer gives the undo;
2. the proof that the admission policy `kubepulse-fixer-guard` is at work;
3. the intent and the undo are stored;
4. the change is sent, once;
5. the result is stored.

After a stop between 3 and 5 the fix is found in `Applying`. Then only the object can tell whether the
change arrived, and the fixer asks it (`decide`, "Applying").

**The proof** (`FixerApi.unguarded`) is also asked for at the start and before every undo. While it is
missing, each round asks again, and no candidate is dry-run or written. An undo goes ahead without it.

Logs name fixes, candidates, phases and HTTP codes, never a value or a message of the API server.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from kubepulse.fixer import change
from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.api import FixerApi, LostLeaseError, may_pass_later, nothing_changed
from kubepulse.fixer.change import Sets
from kubepulse.fixer.decide import (
    DELETING,
    GONE,
    GONE_TEXT,
    HERE,
    REPLACED,
    WRITTEN,
    DryRun,
    Enter,
    FailCheck,
    Now,
    Seen,
    Undo,
    Wait,
    WaitLonger,
    Write,
    in_order,
    is_active,
    needs_target,
    next_step,
    recent,
    refused,
    sentence,
)
from kubepulse.fixer.fields import FIX, UNKNOWN, CannotChangeError
from kubepulse.fixer.metrics import APPLIED, REFUSED, UNCLEAR, FixerMetrics
from kubepulse.fixer.model import (
    APPLYING,
    CHECKED,
    ENDED,
    GUARD,
    UNDO_FAILED,
    UNDOING,
    VERIFYING,
    Applied,
    BadFix,
    Candidate,
    Fix,
    Target,
    format_time,
    parse_fix,
    parse_time,
    plan_hash,
)
from kubepulse.fixer.model import REFUSED as REFUSED_PHASE
from kubepulse.fixer.owners import ChangedBy, who_changed
from kubepulse.fixer.privacy import MAX_DETAIL, cut, readable
from kubepulse.remediation.gitops.jsonpatch import json_equal
from kubepulse.service.kube import KubeApiError

log = logging.getLogger(__name__)

IDLE_S: Final = 5.0
ACTIVE_S: Final = 2.0  # while a fix is approved, watched or being undone
TRIES: Final = 3  # dry runs without a verdict, one after the other, before the check fails
MAX_INTENT_S: Final = 10.0  # storing the intent may take this long; decide.IN_FLIGHT_S relies on it
MAX_BACKOFF_S: Final = 30.0  # between two tries of a refused undo
MAX_MESSAGE: Final = 1024


class _No(Exception):
    """A change that cannot be made. `later`: another try may get another answer."""

    def __init__(self, reason: str, *, later: bool = False) -> None:
        self.later = later
        super().__init__(reason)


class NotStoredError(Exception):
    """The API server dropped a part of the status: the cluster's CRD is older than this fixer."""

    def __init__(self, fix: Fix) -> None:
        self.fix = fix  # as it is stored now
        super().__init__("the RemediationFix CRD of this cluster is older than the fixer")


@dataclass
class _Memory:
    """What this process knows about one fix beyond the stored object."""

    written_at: float | None = None  # when the change was sent
    dry_runs: int = 0  # without a verdict, one after the other
    refusals: int = 0  # of the undo, one after the other
    refused_since: float | None = None
    next_undo: float = 0.0


@dataclass(frozen=True)
class _Found:
    """A target that could be read, with the ReplicaSets the change needs."""

    obj: Mapping[str, Any]
    sets: Sets
    operations: Sequence[Mapping[str, Any]] = ()  # before the write: what to send

    def readable(self, error: KubeApiError) -> str:
        return readable(error, change.hidden_texts(self.obj, self.sets))


@dataclass(frozen=True)
class _Look:
    seen: Seen | None  # what `decide` gets
    found: _Found | None = None
    changed_by: ChangedBy | None = None
    trouble: str = ""  # why the target could not be read or compared


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Fixer:
    """One term as the leader. A new term, like a new process, starts with a new Fixer."""

    def __init__(
        self,
        api: FixerApi,
        allowed: AllowList,
        metrics: FixerMetrics,
        *,
        wall: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        progress: Callable[[], None] = lambda: None,
    ) -> None:
        self._api = api
        self._allowed = allowed
        self._metrics = metrics
        self._wall = wall
        self._monotonic = monotonic
        self._progress = progress
        self._memories: dict[str, _Memory] = {}
        self._answers_since: float | None = None  # the API server has answered every list since then
        self._unguarded: str | None = None  # why the admission policy is not proven; None: not asked yet
        self._pause = ACTIVE_S

    @property
    def reads(self) -> bool:
        """Whether the last list of the RemediationFix objects succeeded."""
        return self._answers_since is not None

    @property
    def unguarded(self) -> str:
        """Why no change is made: the admission policy is not proven to be at work."""
        return self._unguarded or ""

    def _prove_guard(self) -> bool:
        before, self._unguarded = self._unguarded, self._api.unguarded()
        if self._unguarded and not before:
            log.warning("the admission policy %s is not proven to be at work; no change is made", GUARD)
        elif before != self._unguarded == "":
            log.info("the admission policy %s is at work", GUARD)
        return not self._unguarded

    def round(self) -> float:
        """Take at most one step. Returns how many seconds to wait before the next round."""
        self._progress()
        try:
            listed = self._api.fixes()
        except KubeApiError as exc:
            log.warning("the RemediationFix objects cannot be listed (%s)", exc.status)
            self._answers_since = None
            for memory in self._memories.values():
                memory.refused_since = None  # an outage is no refusal
            return self._pause
        if self._answers_since is None:
            self._answers_since = self._monotonic()
        fixes = list(self._parse(listed))
        self._memories = {fix.uid: self._memories.get(fix.uid) or _Memory() for fix in fixes}
        self._metrics.show(fixes)
        if self._unguarded != "":
            self._prove_guard()
        for fix in in_order(fixes):
            self._progress()
            if self._try_step(fix, fixes):
                return 0.0
        self._pause = ACTIVE_S if any(is_active(fix) for fix in fixes) else IDLE_S
        return self._pause

    def _parse(self, listed: Iterable[Mapping[str, Any]]) -> Iterable[Fix]:
        for obj in listed:
            try:
                yield parse_fix(obj)
            except BadFix as exc:
                self._end_unreadable(obj, str(exc))

    def _end_unreadable(self, obj: Mapping[str, Any], why: str) -> None:
        """A resource that makes no sense. The CRD's schema prevents it, so somebody went around it, and
        the fixer neither makes nor undoes a change from it."""
        status = dict(obj.get("status") or {})
        name = str(obj["metadata"]["name"])
        if status.get("phase") in ENDED:
            return
        ended = UNDO_FAILED if status.get("applied") else REFUSED_PHASE
        log.error("%s cannot be read and ends as %s", name, ended)
        status |= {"phase": ended, "message": f"The fixer cannot read this resource: {why}."}
        try:
            self._api.store(name, obj["metadata"]["resourceVersion"], status)
        except KubeApiError as exc:
            log.warning("%s: its status cannot be stored (%s)", name, exc.status)

    # ------------------------------------------------------------ one step

    def _try_step(self, fix: Fix, fixes: Sequence[Fix]) -> bool:
        """Whether a step was taken. A fix in trouble never keeps the others from theirs."""
        try:
            return self._step(fix, fixes)
        except LostLeaseError:
            raise
        except KubeApiError as exc:
            log.warning("%s: its status cannot be stored (%s)", fix.name, exc.status)
        except Exception as exc:  # noqa: BLE001 - the undo of another fix must still get its turn
            log.error("%s: unexpected %s", fix.name, exc.__class__.__name__)
        return False

    def _step(self, fix: Fix, fixes: Sequence[Fix]) -> bool:
        memory = self._memories[fix.uid]
        look = self._look(fix) if needs_target(fix) else _Look(None)
        now = self._now(fix, memory)
        step = next_step(fix, look.seen, now, self._allowed, recent(fixes, fix, now.at))
        match step:
            case DryRun(candidate):
                return self._check(fix, candidate, memory)
            case FailCheck(candidate, detail):
                self._store_check(fix, candidate, detail)
            case Write(candidate) if look.found is not None:
                return self._write(fix, candidate, look.found, memory)
            case WaitLonger(seconds):
                self._wait_longer(fix, seconds, now)
            case Undo():
                self._undo(fix, look, memory)
            case Enter():
                self._enter(fix, step, look, memory)
            case Wait() | Write():
                return False
        return True

    def _now(self, fix: Fix, memory: _Memory) -> Now:
        here, at = self._monotonic(), self._wall()
        if memory.written_at is None and fix.applied is not None:  # written by an earlier process
            sent = fix.applied.at or fix.applied.intent_at
            memory.written_at = here - max(0.0, (at - sent).total_seconds())
        return Now(
            at=at,
            since_write=0.0 if memory.written_at is None else here - memory.written_at,
            api_back_for=0.0 if self._answers_since is None else here - self._answers_since,
            undo_refused_for=0.0 if memory.refused_since is None else here - memory.refused_since,
            may_retry=here >= memory.next_undo,
            guarded=not self._unguarded,
        )

    def _save(self, fix: Fix, changes: Mapping[str, Any]) -> Fix:
        """Store a changed status, None for a part to drop. Returns the fix as it is stored now."""
        merged = {"phase": fix.phase, **fix.status, "observedPlanHash": plan_hash(fix.candidates), **changes}
        status = {key: value for key, value in merged.items() if value is not None}
        if "message" in status:
            status["message"] = cut(status["message"], MAX_MESSAGE)
        answer = self._api.store(fix.name, fix.resource_version, status)
        stored = replace(
            fix, resource_version=answer["metadata"]["resourceVersion"], phase=status["phase"], status=status
        )
        if not json_equal(answer.get("status"), status):
            raise NotStoredError(stored)
        if status["phase"] != fix.phase:
            log.info("%s: %s", fix.name, status["phase"])
        return stored

    # ------------------------------------------------------------ looking at the target

    def _look(self, fix: Fix) -> _Look:
        candidate = None if fix.approval is None else fix.candidate(fix.approval.candidate_id)
        if candidate is None:
            return _Look(None)
        if fix.phase == CHECKED:
            return self._look_before(candidate)
        return _Look(None) if fix.applied is None else self._look_after(fix, fix.applied, candidate)

    def _look_before(self, candidate: Candidate) -> _Look:
        """Before the write: does the change still fit the target?"""
        if self._allowed.why_not(candidate.target) is not None:
            return _Look(None)  # the decision table refuses it, and nothing is read
        try:
            obj = self._api.target(candidate.target)
            if obj is None or (place := _place(candidate.target, obj)) != HERE:
                return _Look(Seen(GONE if obj is None else place))
            sets = self._api.replica_sets(candidate)
            return _Look(Seen(), _Found(obj, sets, change.operations(candidate, obj, sets)))
        except CannotChangeError as exc:
            return _Look(Seen(refusal=str(exc)))
        except KubeApiError as exc:
            trouble = f"the target cannot be read: {readable(exc)}"
            return _Look(None if may_pass_later(exc) else Seen(refusal=trouble), trouble=trouble)

    def _look_after(self, fix: Fix, applied: Applied, candidate: Candidate) -> _Look:
        """After the write: whose values does the target hold?"""
        cannot = Seen(fields=(UNKNOWN,))
        if (reason := self._allowed.why_not(candidate.target)) is not None:
            return _Look(cannot, trouble=reason)
        try:
            obj = self._api.target(candidate.target)
            if obj is None or (place := _place(candidate.target, obj)) == REPLACED:
                return _Look(Seen(GONE if obj is None else REPLACED))
            sets = self._api.replica_sets(candidate)
            held = change.holds(candidate, applied, obj, sets)
        except CannotChangeError as exc:
            return _Look(cannot, trouble=str(exc))
        except KubeApiError as exc:
            trouble = f"the target cannot be read: {readable(exc)}"
            return _Look(None if exc.status == 0 else cannot, trouble=trouble)
        theirs = change.changed_by_others(held, undoing=fix.phase == UNDOING)
        changed_by = who_changed(obj, theirs) if theirs else None
        states = tuple(state for _, state in held)
        seen = Seen(place, fields=states, changed_by=None if changed_by is None else changed_by.manager)
        return _Look(seen, _Found(obj, sets), changed_by)

    # ------------------------------------------------------------ the dry run

    def _check(self, fix: Fix, candidate: Candidate, memory: _Memory) -> bool:
        try:
            look = self._look_before(candidate)
            if look.found is None:
                seen = look.seen or Seen(refusal=look.trouble)
                raise _No(seen.refusal or GONE_TEXT[seen.place], later=look.seen is None)
            self._rehearse(candidate, look.found)
        except _No as no:
            if no.later and self._once_more(memory):
                return False
            self._store_check(fix, candidate, str(no))
        else:
            self._store_check(fix, candidate, None)
        memory.dry_runs = 0
        return True

    def _store_check(self, fix: Fix, candidate: Candidate, problem: str | None) -> None:
        check = {
            "candidateId": candidate.id,
            "result": "pass" if problem is None else "fail",
            "at": format_time(self._wall()),
            **({} if problem is None else {"detail": cut(problem, MAX_DETAIL)}),
        }
        self._save(fix, {"checks": [*(fix.status.get("checks") or ()), check]})

    def _rehearse(self, candidate: Candidate, found: _Found) -> dict[str, Any]:
        """The dry run of exactly what will be sent. Returns the undo of the change."""
        try:
            answer = self._api.change(candidate.target, found.obj, found.operations, dry_run=True)
            return change.undo_of(candidate, found.obj, answer, found.sets)
        except CannotChangeError as exc:
            raise _No(str(exc)) from None
        except KubeApiError as exc:
            raise _No(found.readable(exc), later=may_pass_later(exc)) from None

    def _once_more(self, memory: _Memory) -> bool:
        memory.dry_runs += 1
        return memory.dry_runs < TRIES

    # ------------------------------------------------------------ the write

    def _write(self, fix: Fix, candidate: Candidate, found: _Found, memory: _Memory) -> bool:
        # 1. The check can be half an hour old.
        try:
            undo = self._rehearse(candidate, found)
        except _No as no:
            if no.later and self._once_more(memory):
                return False
            self._refuse(fix, str(no))
            return True
        memory.dry_runs = 0

        # 2. Without the admission policy only the fixer's own code would hold it to the list.
        if not self._prove_guard():
            return False

        # 3. Without a stored undo there is no write.
        started = self._monotonic()
        applied = {"candidateId": candidate.id, "intentAt": format_time(self._wall()), **undo}
        intent = {"phase": APPLYING, "message": "The change is being written.", "applied": applied}
        try:
            fix = self._save(fix, intent)
        except NotStoredError as exc:
            self._refuse(exc.fix, f"{exc} and does not keep the undo")
            return True
        except KubeApiError as exc:
            if may_pass_later(exc):
                raise
            self._refuse(fix, f"the undo cannot be stored: {found.readable(exc)}")
            return True
        if self._monotonic() - started > MAX_INTENT_S:
            self._refuse(fix, "it took too long to store the old values")
            return True

        # 4. Once.
        sent_at, memory.written_at = self._wall(), self._monotonic()
        try:
            answer = self._api.change(candidate.target, found.obj, found.operations)
        except KubeApiError as exc:
            return self._not_written(fix, candidate, found, exc)
        self._count(candidate.target, APPLIED)

        # 5. The API server's own words for the values, now from the real write.
        with suppress(CannotChangeError):  # then the undo from the dry run stays
            applied |= change.undo_of(candidate, found.obj, answer, found.sets)
        self._save(fix, _watching(applied, candidate, sent_at))
        return True

    def _not_written(self, fix: Fix, candidate: Candidate, found: _Found, exc: KubeApiError) -> bool:
        if not nothing_changed(exc):
            log.warning("%s: no clear answer to the write (%s)", fix.name, exc.status)
            self._count(candidate.target, UNCLEAR)
            return False  # still Applying: from now on the object decides
        self._count(candidate.target, REFUSED)
        if not may_pass_later(exc):
            self._refuse(fix, found.readable(exc))
            return True
        message = "The object had just changed, or the API server was busy. The fixer looks again."
        self._save(fix, {"phase": CHECKED, "message": message, "applied": None})
        return False

    def _refuse(self, fix: Fix, reason: str) -> None:
        self._save(fix, {"phase": REFUSED_PHASE, "message": refused(reason).message, "applied": None})

    def _count(self, target: Target, result: str) -> None:
        self._metrics.writes.labels(target.kind, result).inc()

    # ------------------------------------------------------------ after the write

    def _wait_longer(self, fix: Fix, seconds: int, now: Now) -> None:
        applied = dict(fix.status["applied"])
        until = parse_time(applied["at"]) + timedelta(seconds=math.ceil(now.since_write) + seconds)
        applied |= {
            "undoAt": format_time(until),
            "extraSeconds": applied.get("extraSeconds", 0) + seconds,
        }
        message = f"The API server was away. The fixer waits {seconds} s longer for a verdict."
        self._save(fix, {"applied": applied, "message": message})

    def _undo(self, fix: Fix, look: _Look, memory: _Memory) -> None:
        """One try. Whether the old values are back is for the next look to say, except for a clear no."""
        problem = look.trouble
        applied = fix.applied
        candidate = None if applied is None else fix.candidate(applied.candidate_id)
        if look.found is not None and applied is not None and candidate is not None:
            problem = self._send_undo(fix, candidate, applied, look.found)
        if not problem:
            return
        now = self._monotonic()
        undo = dict(fix.status.get("undo") or {})
        if memory.refused_since is None:
            memory.refused_since = now
            if memory.refusals == 0 and undo.get("error"):  # refused before this process started
                since = (self._wall() - parse_time(undo["startedAt"])).total_seconds()
                memory.refused_since -= max(0.0, since)
        memory.refusals += 1
        memory.next_undo = now + min(MAX_BACKOFF_S, 2.0**memory.refusals)
        undo |= {"attempts": undo.get("attempts", 0) + 1, "error": cut(problem, MAX_DETAIL)}
        self._save(fix, {"undo": undo})

    def _send_undo(self, fix: Fix, candidate: Candidate, applied: Applied, found: _Found) -> str:
        """Why the old values are not back, or nothing."""
        self._prove_guard()  # for the probe and the log: an undo is not lost over a missing proof
        try:
            operations = change.restoring(candidate, applied, found.obj, found.sets)
            answer = self._api.change(candidate.target, found.obj, operations)
        except CannotChangeError as exc:
            return str(exc)
        except KubeApiError as exc:
            log.warning("%s: the undo was not accepted (%s)", fix.name, exc.status)
            self._count(candidate.target, REFUSED if nothing_changed(exc) else UNCLEAR)
            return found.readable(exc)
        self._count(candidate.target, APPLIED)
        if FIX in {state for _, state in change.holds(candidate, applied, answer, found.sets)}:
            return "the API server accepted the undo, but an admission webhook puts the fix's values back"
        return ""

    def _enter(self, fix: Fix, step: Enter, look: _Look, memory: _Memory) -> None:
        changes: dict[str, Any] = {"phase": step.phase, "message": step.message}
        applied = fix.applied
        candidate = None if applied is None else fix.candidate(applied.candidate_id)
        now = format_time(self._wall())
        if step.phase == VERIFYING and applied is not None and candidate is not None:
            changes = _watching(fix.status["applied"], candidate, applied.intent_at)
        if step.phase == REFUSED_PHASE:
            changes["applied"] = None  # nothing was changed, so there is nothing to undo
        if step.undo_reason is not None:
            memory.refusals, memory.refused_since, memory.next_undo = 0, None, 0.0
            changes["undo"] = {
                "reason": step.undo_reason,
                "requestCount": fix.undo_requests,
                "startedAt": now,
                "attempts": 0,
            }
        if step.undo_result is not None:
            undo = {**(fix.status.get("undo") or {}), "result": step.undo_result, "completedAt": now}
            if look.changed_by is not None:
                undo["changedBy"] = look.changed_by.to_status()
            error = undo.pop("error", "") or look.trouble
            if step.phase == UNDO_FAILED and applied is not None and candidate is not None:
                obj, sets = (None, {}) if look.found is None else (look.found.obj, look.found.sets)
                undo["remaining"] = change.remaining(candidate, applied, obj, sets)
                undo["error"] = cut(error, MAX_DETAIL)
                changes["message"] = f"{step.message.rstrip('.')}: {sentence(error)}"
            changes["undo"] = undo
        self._save(fix, changes)
        if step.undo_result is not None:
            self._metrics.undos.labels(step.undo_result).inc()


def _place(target: Target, obj: Mapping[str, Any]) -> str:
    if obj["metadata"].get("uid") != target.uid:
        return REPLACED
    return DELETING if obj["metadata"].get("deletionTimestamp") else HERE


def _watching(applied: Mapping[str, Any], candidate: Candidate, at: datetime) -> dict[str, Any]:
    """The status of a change that has arrived."""
    until = at + timedelta(seconds=candidate.wait_s)
    times = {"at": format_time(at), "undoAt": format_time(until)}
    return {"phase": VERIFYING, "message": WRITTEN, "applied": {**applied, **times}}

"""The fixer's decision table, row by row (`kubepulse.fixer.decide`, crds.md "RemediationFix").

`ROWS` has one case for every row of the table in the module's docstring, in the same order, and
`test_every_row_of_the_table_has_a_case` keeps the two in step.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from kubepulse.fixer import decide
from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.decide import (
    DELETING,
    GONE,
    REPLACED,
    DryRun,
    Enter,
    FailCheck,
    Now,
    Recent,
    Seen,
    Step,
    Undo,
    Wait,
    WaitLonger,
    Write,
)
from kubepulse.fixer.fields import FIX, OLD, OTHER, UNKNOWN
from kubepulse.fixer.model import (
    APPLYING,
    CHECKED,
    DONE,
    PENDING,
    PHASES,
    REFUSED,
    SUPERSEDED,
    UNDO_FAILED,
    UNDOING,
    VERIFYING,
    Applied,
    Approval,
    Candidate,
    Fix,
    Target,
    plan_hash,
)

NOW = datetime(2026, 12, 27, 9, 30, tzinfo=UTC)
ALLOWED = AllowList(frozenset({"shop"}), frozenset(), 4)

A1 = Candidate(
    id="A1",
    action="rollback_change",
    target=Target("apps/v1", "Deployment", "shop", "web", "u-web"),
    operations=({"op": "replace", "path": "/spec/replicas", "value": 2},),
    previous_revision=None,
    replaces=None,
    hold_s=60,
    wait_s=600,
)
ELSEWHERE = replace(A1, id="A2", target=replace(A1.target, namespace="other"))


def approved(
    seconds_ago: float = 10, *, candidate: str = "A1", of: tuple[Candidate, ...] = (A1,)
) -> Approval:
    return Approval(candidate, plan_hash(of), NOW - timedelta(seconds=seconds_ago))


def applied(seconds_ago: float = 100, *, extra: int = 0) -> Applied:
    at = NOW - timedelta(seconds=seconds_ago)
    return Applied("A1", at, at, (), None, at + timedelta(seconds=A1.wait_s), extra)


def intent(seconds_ago: float) -> Applied:
    return replace(applied(seconds_ago), at=None, undo_at=None)


def a_fix(phase: str, *, candidates: tuple[Candidate, ...] = (A1,), **changes: Any) -> Fix:
    base = Fix(
        name="fx-1",
        uid="u-1",
        resource_version="7",
        created="2026-12-27T09:00:00Z",
        plan_hash=plan_hash(candidates),
        expires_at=NOW + timedelta(minutes=30),
        candidates=candidates,
        phase=phase,
        checks={} if phase == PENDING else {"A1": "pass"},
    )
    return replace(base, **changes)


def watched(phase: str = VERIFYING, **changes: Any) -> Fix:
    return a_fix(phase, **{"approval": approved(100), "applied": applied(), **changes})


IDLE = Now(NOW, since_write=100, api_back_for=9999)
ALONE = Recent()


@dataclass(frozen=True)
class Row:
    phase: str
    rule: str
    fix: Fix
    expect: Step | str  # the exact step, or the phase that is entered
    seen: Seen | None = field(default_factory=Seen)
    now: Now = IDLE
    others: Recent = ALONE
    says: str = ""  # part of the message

    def __str__(self) -> str:
        return f"{self.phase}-{self.rule}".replace(" ", "_")


STILL = Seen(fields=(FIX,))
FAILED = {"checks": [{"candidateId": "A1", "result": "fail", "detail": "no such image"}]}

ROWS = [
    # ------------------------------------------------------------ Pending
    Row(PENDING, "no approval, and withdrawn or expired", a_fix(PENDING, withdrawn=True), Wait()),
    Row(PENDING, "no approval, and withdrawn or expired", a_fix(PENDING, expires_at=NOW), Wait()),
    Row(
        PENDING,
        "the plan does not match its own hash",
        a_fix(PENDING, plan_hash="0" * 64),
        REFUSED,
        says="hash",
    ),
    Row(
        PENDING,
        "a candidate without a dry run is not allowed",
        a_fix(PENDING, candidates=(A1, ELSEWHERE), checks={"A1": "pass"}),
        FailCheck(ELSEWHERE, "nothing in the namespace other may be changed"),
    ),
    Row(
        PENDING,
        "the policy that guards the fixer is not proven",
        a_fix(PENDING),
        Wait(),
        now=replace(IDLE, guarded=False),
    ),
    Row(PENDING, "a candidate without a dry run", a_fix(PENDING), DryRun(A1)),
    Row(
        PENDING,
        "every dry run failed",
        a_fix(PENDING, checks={"A1": "fail"}, status=FAILED),
        REFUSED,
        says="A1: no such image",
    ),
    Row(PENDING, "otherwise", a_fix(PENDING, checks={"A1": "pass"}), CHECKED),
    # ------------------------------------------------------------ Checked
    Row(CHECKED, "no approval", a_fix(CHECKED), Wait()),
    Row(CHECKED, "no approval", a_fix(CHECKED, withdrawn=True), Wait()),
    *(
        Row(
            CHECKED,
            "withdrawn, judged or undone before the write",
            a_fix(CHECKED, approval=approved(), **early),
            REFUSED,
            says="withdrawn",
        )
        for early in ({"withdrawn": True}, {"verdict": "works"}, {"undo_requests": 1})
    ),
    Row(
        CHECKED,
        "the approval is for another plan",
        a_fix(CHECKED, approval=replace(approved(), plan_hash="0" * 64)),
        REFUSED,
        says="another plan",
    ),
    Row(
        CHECKED,
        "the approval is for another plan",  # approval and plan agree, but the candidates say otherwise
        a_fix(CHECKED, approval=replace(approved(), plan_hash="0" * 64), plan_hash="0" * 64),
        REFUSED,
        says="another plan",
    ),
    Row(
        CHECKED,
        "the plan has expired",
        a_fix(CHECKED, approval=approved(), expires_at=NOW),
        REFUSED,
        says="expired",
    ),
    Row(
        CHECKED,
        "the approval is more than 2 minutes old",
        a_fix(CHECKED, approval=approved(121)),
        REFUSED,
        says="more than 2 minutes old.",
    ),
    Row(
        CHECKED,
        "the approval is more than 2 minutes old",
        a_fix(CHECKED, approval=approved(121)),
        REFUSED,
        others=Recent(another=True),
        says="because another change was still in progress",
    ),
    Row(
        CHECKED,
        "the approval lies in the future",
        a_fix(CHECKED, approval=approved(-121)),
        REFUSED,
        says="clocks",
    ),
    Row(
        CHECKED,
        "the approved candidate is not in the plan",
        a_fix(CHECKED, approval=approved(candidate="A5")),
        REFUSED,
        says="does not have",
    ),
    Row(
        CHECKED,
        "its dry run did not pass",
        a_fix(CHECKED, approval=approved(), checks={"A1": "fail"}),
        REFUSED,
        says="dry run of A1",
    ),
    Row(
        CHECKED,
        "its target is not allowed",
        a_fix(
            CHECKED,
            candidates=(ELSEWHERE,),
            approval=approved(candidate="A2", of=(ELSEWHERE,)),
            checks={"A2": "pass"},
        ),
        REFUSED,
        says="namespace other",
    ),
    Row(
        CHECKED,
        "too many changes in the last hour",
        a_fix(CHECKED, approval=approved()),
        REFUSED,
        others=Recent(changes=4),
        says="one hour (4)",
    ),
    Row(
        CHECKED,
        "another change is made, watched or undone",
        a_fix(CHECKED, approval=approved()),
        Wait(),
        others=Recent(another=True),
    ),
    Row(
        CHECKED,
        "the policy that guards the fixer is not proven",
        a_fix(CHECKED, approval=approved()),
        Wait(),
        now=replace(IDLE, guarded=False),
    ),
    Row(CHECKED, "the target cannot be read", a_fix(CHECKED, approval=approved()), Wait(), seen=None),
    *(
        Row(
            CHECKED,
            "the target is gone, replaced or being deleted",
            a_fix(CHECKED, approval=approved()),
            REFUSED,
            seen=Seen(place),
            says=says,
        )
        for place, says in (
            (GONE, "no longer exists"),
            (REPLACED, "created again"),
            (DELETING, "being deleted"),
        )
    ),
    Row(
        CHECKED,
        "the change does not fit the target now",
        a_fix(CHECKED, approval=approved()),
        REFUSED,
        seen=Seen(refusal="/spec/replicas has changed since the plan was made"),
        says="/spec/replicas has changed",
    ),
    Row(CHECKED, "otherwise", a_fix(CHECKED, approval=approved(119)), Write(A1), others=Recent(changes=3)),
    # ------------------------------------------------------------ Applying
    Row(APPLYING, "the target cannot be read", a_fix(APPLYING, applied=intent(300)), Wait(), seen=None),
    Row(
        APPLYING,
        "the target is gone or replaced",
        a_fix(APPLYING, applied=intent(5)),
        SUPERSEDED,
        seen=Seen(GONE),
    ),
    Row(
        APPLYING,
        "a changed field holds the fix's value",
        a_fix(APPLYING, applied=intent(300)),
        VERIFYING,
        seen=Seen(fields=(OTHER, FIX)),
    ),
    Row(
        APPLYING,
        "a changed field cannot be compared for 10 min",
        a_fix(APPLYING, applied=intent(600)),
        UNDO_FAILED,
        seen=Seen(fields=(UNKNOWN,)),
        says="Nobody can tell whether the change arrived",
    ),
    Row(
        APPLYING,
        "a changed field cannot be compared",
        a_fix(APPLYING, applied=intent(300)),
        Wait(),
        seen=Seen(fields=(OLD, UNKNOWN)),
    ),
    Row(
        APPLYING,
        "only old values, 60 seconds after the intent",
        a_fix(APPLYING, applied=intent(60)),
        REFUSED,
        seen=Seen(fields=(OLD, OLD)),
        says="Nothing was changed",
    ),
    Row(APPLYING, "only old values", a_fix(APPLYING, applied=intent(59)), Wait(), seen=Seen(fields=(OLD,))),
    Row(
        APPLYING,
        "otherwise",
        a_fix(APPLYING, applied=intent(5)),
        SUPERSEDED,
        seen=Seen(fields=(OLD, OTHER), changed_by="kubectl-edit"),
        says="kubectl-edit changed the same fields",
    ),
    # ------------------------------------------------------------ Verifying
    Row(
        VERIFYING,
        "a person asked for the undo",
        watched(undo_requests=1, verdict="works"),
        Enter(UNDOING, "A person asked for the undo.", undo_reason="requested"),
    ),
    Row(VERIFYING, "the verdict is works", watched(verdict="works"), DONE, seen=None),
    Row(VERIFYING, "the target cannot be read", watched(verdict="does_not_work"), Wait(), seen=None),
    Row(
        VERIFYING,
        "the target is gone or replaced",
        watched(verdict="does_not_work"),
        SUPERSEDED,
        seen=Seen(REPLACED),
        says="created again",
    ),
    *(
        Row(
            VERIFYING,
            "no changed field holds the fix's value",
            watched(),
            SUPERSEDED,
            seen=Seen(fields=fields),
        )
        for fields in ((OLD,), (OTHER,), (OLD, OTHER))
    ),
    *(
        Row(
            VERIFYING,
            f"the verdict is {verdict}",
            watched(verdict=verdict),
            UNDOING,
            seen=Seen(fields=fields),
        )
        for verdict in ("does_not_work", "cannot_tell")
        for fields in ((FIX,), (OTHER, FIX), (UNKNOWN,))
    ),
    Row(
        VERIFYING,
        "the verdict is partly_works",
        watched(verdict="partly_works"),
        Wait(),
        seen=STILL,
        now=Now(NOW, since_write=1e6, api_back_for=1e6),
    ),
    Row(VERIFYING, "before undoAt", watched(), Wait(), seen=STILL, now=Now(NOW, since_write=599.9)),
    Row(
        VERIFYING,
        "the API server is only just back",
        watched(),
        WaitLonger(130),
        seen=STILL,
        now=Now(NOW, since_write=700, api_back_for=10),
    ),
    Row(
        VERIFYING,
        "the API server is only just back",  # never more than 10 minutes, whatever comes
        watched(applied=applied(extra=550)),
        WaitLonger(50),
        seen=STILL,
        now=Now(NOW, since_write=700, api_back_for=10),
    ),
    *(
        Row(
            VERIFYING,
            "otherwise",
            watched(applied=applied(extra=extra)),
            Enter(UNDOING, "No verdict arrived in time.", undo_reason="no_verdict"),
            seen=STILL,
            now=Now(NOW, since_write=600, api_back_for=back),
        )
        for extra, back in ((0, 140), (600, 0))
    ),
    # ------------------------------------------------------------ Undoing
    Row(UNDOING, "the target cannot be read", watched(phase=UNDOING), Wait(), seen=None),
    Row(UNDOING, "the target is gone or replaced", watched(phase=UNDOING), SUPERSEDED, seen=Seen(GONE)),
    Row(
        UNDOING,
        "refused for 10 minutes",
        watched(phase=UNDOING),
        Enter(UNDO_FAILED, "The old values are not back.", undo_result="failed"),
        seen=Seen(fields=(UNKNOWN,)),
        now=Now(NOW, undo_refused_for=600),
    ),
    Row(
        UNDOING,
        "refused a moment ago",
        watched(phase=UNDOING),
        Wait(),
        seen=STILL,
        now=Now(NOW, undo_refused_for=599, may_retry=False),
    ),
    *(
        Row(
            UNDOING,
            "a changed field holds the fix's value",
            watched(phase=UNDOING),
            Undo(),
            seen=Seen(fields=fields),
        )
        for fields in ((FIX,), (OLD, FIX), (OTHER, FIX), (UNKNOWN,))
    ),
    Row(
        UNDOING,
        "a changed field holds the old value",
        watched(phase=UNDOING),
        Enter(DONE, "The old values are back.", undo_result="restored"),
        seen=Seen(fields=(OLD, OLD)),
        now=Now(NOW, undo_refused_for=9999),
    ),
    Row(
        UNDOING,
        "a changed field holds the old value",
        watched(phase=UNDOING),
        DONE,
        seen=Seen(fields=(OLD, OTHER)),
        says="that change stays",
    ),
    Row(UNDOING, "otherwise", watched(phase=UNDOING), SUPERSEDED, seen=Seen(fields=(OTHER,))),
    # ------------------------------------------------------------ the ends
    Row(
        UNDO_FAILED,
        "a person asked for the undo again",
        watched(phase=UNDO_FAILED, undo_requests=2, undo_answers=1),
        Enter(UNDOING, "A person asked for the undo again.", undo_reason="requested"),
    ),
    Row(UNDO_FAILED, "otherwise", watched(phase=UNDO_FAILED, undo_requests=1, undo_answers=1), Wait()),
    *(
        Row(phase, "always", watched(phase=phase, verdict="does_not_work", undo_requests=3), Wait())
        for phase in (DONE, SUPERSEDED, REFUSED)
    ),
]


@pytest.mark.parametrize("row", ROWS, ids=str)
def test_the_decision_table(row: Row) -> None:
    step = decide.next_step(row.fix, row.seen, row.now, ALLOWED, row.others)
    if isinstance(row.expect, str):
        assert isinstance(step, Enter)
        assert step.phase == row.expect
        assert row.says in step.message
    else:
        assert step == row.expect


def table_in_the_docstring() -> list[tuple[str, str, str]]:
    rows, phase = [], ""
    for line in (decide.__doc__ or "").splitlines():
        if match := re.match(r"^    (\w+)?\s+(\S.*?)\s{2,}(\S.*)$", line):
            phase = match[1] or phase
            rows.append((phase, match[2], match[3]))
    return rows


def test_every_row_of_the_table_has_a_case() -> None:
    documented = [(phase, rule) for phase, rule, _ in table_in_the_docstring()]
    tested = list(dict.fromkeys((row.phase, row.rule) for row in ROWS))
    assert tested == documented
    assert {phase for phase, _ in documented} == set(PHASES)


def test_the_table_names_the_step_that_is_taken() -> None:
    steps = {(phase, rule): result for phase, rule, result in table_in_the_docstring()}
    words = {
        Wait: "wait",
        WaitLonger: "wait longer",
        DryRun: "send its dry run",
        FailCheck: "its check fails",
        Write: "write",
        Undo: "send the undo",
    }
    for row in ROWS:
        said = steps[(row.phase, row.rule)]
        step = decide.next_step(row.fix, row.seen, row.now, ALLOWED, row.others)
        assert said.startswith(step.phase if isinstance(step, Enter) else words[type(step)]), row


# ---------------------------------------------------------------- the changes of the last hour


def test_changes_are_counted_from_what_is_stored() -> None:
    def done(name: str, minutes_ago: float, phase: str = DONE) -> Fix:
        return a_fix(phase, name=name, uid=name, applied=applied(minutes_ago * 60))

    fix = a_fix(CHECKED, approval=approved())
    others = [
        done("a", 1),
        done("b", 59, UNDO_FAILED),
        done("c", 59.9, SUPERSEDED),
        done("d", 61),  # more than an hour ago
        replace(done("e", 1, REFUSED), applied=intent(60)),  # nothing was written
    ]
    assert decide.recent([fix, *others], fix, NOW) == Recent(changes=3, another=False)
    # A write without an answer counts from its intent: it may have arrived.
    unclear = a_fix(APPLYING, name="f", uid="f", applied=intent(30))
    assert decide.recent([fix, *others, unclear], fix, NOW) == Recent(changes=4, another=True)


@pytest.mark.parametrize(
    ("phase", "verdict", "another"),
    [
        (APPLYING, None, True),
        (VERIFYING, None, True),
        (VERIFYING, "does_not_work", True),
        (VERIFYING, "partly_works", False),  # it waits for a person, perhaps for days
        (UNDOING, "partly_works", True),
        (UNDO_FAILED, None, False),
        (DONE, "works", False),
        (CHECKED, None, False),
    ],
)
def test_one_change_at_a_time(phase: str, verdict: str | None, another: bool) -> None:
    fix = a_fix(CHECKED, approval=approved())
    other = a_fix(phase, uid="u-2", verdict=verdict, applied=applied(7200))
    assert decide.recent([fix, other], fix, NOW).another is another
    assert decide.recent([fix], fix, NOW).another is False


# ---------------------------------------------------------------- the order of work


def test_what_was_changed_comes_first_then_the_oldest_approval() -> None:
    def named(name: str, fix: Fix) -> Fix:
        return replace(fix, name=name, uid=name)

    fixes = [
        named("new-plan", a_fix(PENDING, created="2026-12-27T09:20:00Z")),
        named("old-plan", a_fix(PENDING, created="2026-12-27T09:10:00Z")),
        named("approved-late", a_fix(CHECKED, approval=approved(10))),
        named("approved-early", a_fix(CHECKED, approval=approved(50))),
        named("waits-for-a-person", a_fix(CHECKED)),
        named("finished", a_fix(DONE)),
        named("failed-undo", a_fix(UNDO_FAILED, applied=applied(5000))),
        named("watched", watched()),
    ]
    assert [f.name for f in decide.in_order(fixes)] == [
        "watched",
        "failed-undo",
        "approved-early",
        "approved-late",
        "old-plan",
        "new-plan",
    ]


@pytest.mark.parametrize(
    ("fix", "target", "active"),
    [
        (a_fix(PENDING), False, False),
        (a_fix(CHECKED), False, False),
        (a_fix(CHECKED, approval=approved()), True, True),
        (a_fix(APPLYING, applied=intent(1)), True, True),
        (watched(), True, True),
        (watched(phase=UNDOING), True, True),
        (watched(phase=UNDO_FAILED, undo_requests=1, undo_answers=1), False, False),
        (watched(phase=UNDO_FAILED, undo_requests=2, undo_answers=1), False, True),
        (watched(phase=DONE), False, False),
    ],
)
def test_when_the_target_is_read_and_when_the_fixer_looks_often(fix: Fix, target: bool, active: bool) -> None:
    assert decide.needs_target(fix) is target
    assert decide.is_active(fix) is active

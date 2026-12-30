"""Store revision 0014: approved fixes (data-formats §11; ADR-0011).

The states follow each other as the table of the spec says, and nothing else can be stored. A decision
reads its facts and stores its result in one transaction, whichever replica makes it.
"""

from __future__ import annotations

import itertools
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, text

from kubepulse.store.db import current_revision, downgrade, sqlite_engine, upgrade
from kubepulse.store.fixes import ENDED, NEXT, Audit, Change, Facts, FixFilter, Step, TransitionError
from kubepulse.store.repo import CursorError, LimitError, Store

from conftest import REPO_ROOT

PREVIOUS, REVISION = "0013", "0014"
START = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC)
FIRST, SECOND, THIRD = (f"fx_{n:016x}" for n in (1, 2, 3))
PAUSED = "remediation.fix.paused"


def at(minutes: float) -> str:
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def __init__(self) -> None:
        self.minutes = 0.0

    def __call__(self) -> str:
        return at(self.minutes)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Store:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    return Store(engine, clock=clock)


def request(store: Store, fix_id: str = FIRST, *, trigger: str = "f_1", **more: Any) -> dict[str, Any]:
    given: dict[str, Any] = {
        "trigger": ("finding", trigger),
        "ask_model": True,
        "requested_by": "token",
        "request_id": "r-1",
        "text": "Asked for by token.",
        "check": lambda facts: None,
        **more,
    }
    return store.start_fix(fix_id, **given)


def go(store: Store, *states: str, fix_id: str = FIRST, **values: Any) -> dict[str, Any]:
    changed = store.change_fix(fix_id, lambda facts: Change(tuple(Step(s, s) for s in states), values))
    assert changed is not None
    return changed.document


TO: dict[str, tuple[str, ...]] = {  # one legal way to each state
    "planning": (),
    "choosing": ("choosing",),
    "checking": ("choosing", "checking"),
    "awaiting_approval": ("choosing", "checking", "awaiting_approval"),
    "applying": ("choosing", "checking", "awaiting_approval", "applying"),
}
TO["verifying"] = (*TO["applying"], "verifying")
TO["undoing"] = (*TO["verifying"], "undoing")
TO["partly_works"] = (*TO["verifying"], "partly_works")
TO["undo_failed"] = (*TO["undoing"], "undo_failed")
TO["fixed"] = (*TO["verifying"], "fixed")
TO["undone"] = (*TO["undoing"], "undone")
TO["superseded"] = (*TO["applying"], "superseded")
TO["no_action"] = ("no_action",)
TO["refused"] = (*TO["checking"], "refused")
TO["rejected"] = ("rejected",)
TO["expired"] = (*TO["awaiting_approval"], "expired")
TO["failed"] = ("failed",)


# ---------------------------------------------------------------- the states


def table_of_the_spec() -> dict[str, set[str]]:
    """The states of data-formats §11 and what may follow each of them."""
    whole = (REPO_ROOT / "docs" / "specs" / "data-formats.md").read_text("utf-8")
    section = whole[whole.index("## 11. Fixes") : whole.index("**Candidate** (at most 6")]
    out: dict[str, set[str]] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 4 and cells[0].startswith("`") and cells[0] != "State":
            after = set() if cells[2] == "end" else set(re.findall(r"`([a-z_]+)`", cells[2]))
            out |= dict.fromkeys(re.findall(r"`([a-z_]+)`", cells[0]), after)
    return out


def test_the_states_are_those_of_the_spec() -> None:
    assert {state: set(after) for state, after in NEXT.items()} == table_of_the_spec()
    assert set(TO) == set(NEXT)
    assert {state for state, after in NEXT.items() if not after} == ENDED


def test_only_one_state_leads_to_applying() -> None:
    assert [state for state, after in NEXT.items() if "applying" in after] == ["awaiting_approval"]


@pytest.mark.parametrize("state", list(NEXT))
def test_a_state_is_followed_only_by_what_the_table_allows(store: Store, clock: Clock, state: str) -> None:
    for number, after in enumerate(NEXT, start=1):
        fix_id = f"fx_{number:016x}"
        clock.minutes = 0
        before = request(store, fix_id, trigger=f"f_{number}")
        if TO[state]:
            before = go(store, *TO[state], fix_id=fix_id)
        assert before["state"] == state
        clock.minutes = 5
        if after in NEXT[state]:
            stored = go(store, after, fix_id=fix_id)
            assert stored["timeline"] == [*before["timeline"], {"at": at(5), "state": after, "text": after}]
            assert store.get_fix(fix_id) == stored
            continue
        with pytest.raises(TransitionError, match=f"{state} .* {after}"):
            go(store, after, fix_id=fix_id, error="must not be stored")
        assert store.get_fix(fix_id) == before


def test_several_steps_are_stored_together_or_not_at_all(store: Store) -> None:
    request(store)
    done = go(store, *TO["applying"])
    assert [entry["state"] for entry in done["timeline"]] == ["planning", *TO["applying"]]
    with pytest.raises(TransitionError):
        go(store, "verifying", "undone")
    assert store.get_fix(FIRST) == done


def test_a_step_keeps_the_time_at_which_it_happened(store: Store, clock: Clock) -> None:
    """The fixer wrote while core was away: the record says when, not when core heard of it."""
    request(store)
    go(store, *TO["applying"])
    clock.minutes = 9
    steps = (Step("verifying", "written", at=at(3)), Step("undoing", "taken back", at=at(8)))
    changed = store.change_fix(FIRST, lambda facts: Change(steps, {"applied_at": at(3)}))
    assert changed is not None
    assert [(e["at"], e["state"]) for e in changed.document["timeline"]][-2:] == [
        (at(3), "verifying"),
        (at(8), "undoing"),
    ]
    assert changed.states == ("verifying", "undoing")


def test_an_end_is_dated_and_a_failed_undo_is_no_end(store: Store, clock: Clock) -> None:
    request(store)
    go(store, *TO["undo_failed"])
    clock.minutes = 60 * 24 * 400
    assert store.prune_fixes(90, now=START + timedelta(days=400)) == 0
    go(store, "undoing", "undone")
    assert store.prune_fixes(90, now=START + timedelta(days=400)) == 0  # it ended only now
    assert store.prune_fixes(90, now=START + timedelta(days=491)) == 1
    assert store.get_fix(FIRST) is None


def test_every_failed_undo_has_to_be_seen(store: Store) -> None:
    request(store)
    go(store, *TO["undo_failed"])
    store.change_fix(FIRST, lambda facts: Change((), {"acknowledged_at": at(1)}))
    go(store, "undoing")  # a person asks again
    assert store.prune_fixes(90, now=START + timedelta(days=400)) == 0
    go(store, "undo_failed")
    assert store.unacknowledged_fix() == FIRST
    store.change_fix(FIRST, lambda facts: Change((), {"acknowledged_at": at(2)}))
    assert store.prune_fixes(90, now=START + timedelta(days=400)) == 1


# ---------------------------------------------------------------- the document


def test_a_new_fix_and_its_parts(store: Store) -> None:
    created = request(store)
    assert created == {
        "format": "kubepulse-fix/v1",
        "id": FIRST,
        "state": "planning",
        "trigger": {"type": "finding", "id": "f_1"},
        "requested_by": "token",
        "created_at": at(0),
        "expires_at": None,
        "plan_hash": None,
        "candidates": [],
        "dropped": [],
        "choice": None,
        "approval": None,
        "verification": None,
        "undo": None,
        "pack": None,
        "timeline": [{"at": at(0), "state": "planning", "text": "Asked for by token."}],
        "error": None,
    }
    whole = go(
        store,
        "choosing",
        candidates=[{"id": "A1"}],
        dropped=[{"action": "scale_out"}],
        plan_hash="0" * 64,
        pack={"items": [], "metadata": {}},
        choice={"by": "model"},
        approval={"by": "token"},
        verification={"verdict": None},
        undo={"result": "restored"},
        expires_at=at(60),
        error="why",
    )
    assert store.get_fix(FIRST) == whole
    assert whole["candidates"] == [{"id": "A1"}]
    assert (whole["expires_at"], whole["error"], whole["choice"]) == (at(60), "why", {"by": "model"})
    [listed] = store.list_fixes(FixFilter(), limit=10).items
    assert listed == {key: value for key, value in whole.items() if key not in ("pack", "timeline")}


def test_nobody_can_store_a_column_that_does_not_exist_or_is_fixed(store: Store) -> None:
    request(store)
    for name in ("colour", "id", "state", "timeline", "created_at", "trigger_id", "requested_by"):
        with pytest.raises(TypeError, match=name):
            store.change_fix(FIRST, lambda facts, name=name: Change((), {name: "x"}))  # type: ignore[misc]


def test_a_decision_against_it_changes_nothing(store: Store) -> None:
    before = request(store)
    assert store.change_fix(FIRST, lambda facts: None) is None

    def refuse(facts: Facts) -> Change:
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        store.change_fix(FIRST, refuse)
    assert store.get_fix(FIRST) == before
    seen: list[Any] = []
    assert store.change_fix("fx_unknown", lambda facts: seen.append(facts.fix)) is None
    assert seen == [None]


def test_a_decision_and_its_audit_entry_are_one(store: Store) -> None:
    request(store, audit=Audit("token", "fix.request", {"finding": "f_1"}, request_id="r-1"))
    entry = Audit("token", "fix.reject", {"reason": "not now"}, request_id="r-2")
    store.change_fix(FIRST, lambda facts: Change((Step("rejected", "Declined."),), audit=(entry,)))
    rejected, asked = store.list_audit()
    assert {k: rejected[k] for k in ("actor", "action", "target", "request_id", "detail")} == {
        "actor": "token",
        "action": "fix.reject",
        "target": f"RemediationFix/{FIRST}",
        "request_id": "r-2",
        "detail": {"reason": "not now"},
    }
    assert (asked["action"], asked["request_id"]) == ("fix.request", "r-1")
    with pytest.raises(TransitionError):  # nothing is audited that did not happen
        store.change_fix(FIRST, lambda facts: Change((Step("applying", "x"),), audit=(entry,)))
    assert len(store.list_audit()) == 2


# ---------------------------------------------------------------- the facts of a decision


def look[T](store: Store, read: Callable[[Facts], T], fix_id: str = FIRST) -> T:
    out: list[T] = []
    store.change_fix(fix_id, lambda facts: out.append(read(facts)))
    return out[0]


def test_the_pause_is_read_from_the_store(store: Store, clock: Clock) -> None:
    request(store)
    assert look(store, lambda facts: facts.pause) is None  # nobody has set it: the chart's value counts
    clock.minutes = 2
    for value in (True, False):
        store.save_settings_overrides(set_values={PAUSED: value}, reset=[], actor="ann", request_id=None)
        pause = look(store, lambda facts: facts.pause)
        assert pause is not None
        assert (pause.paused, pause.by, pause.at) == (value, "ann", at(2))
        assert store.fix_pause() == pause


def test_another_fix_that_was_approved_is_seen(store: Store) -> None:
    request(store)
    request(store, SECOND, trigger="f_2")
    for state in ("applying", "verifying", "undoing"):
        go(store, *(TO[state] if state == "applying" else (state,)), fix_id=SECOND)
        assert look(store, lambda facts: facts.in_progress) == SECOND
        assert look(store, lambda facts: facts.in_progress, SECOND) is None  # it is not in its own way
    go(store, "undone", fix_id=SECOND)
    assert look(store, lambda facts: facts.in_progress) is None


def test_a_partly_working_fix_does_not_hold_up_others(store: Store) -> None:
    request(store)
    request(store, SECOND, trigger="f_2")
    go(store, *TO["partly_works"], fix_id=SECOND)
    assert look(store, lambda facts: facts.in_progress) is None


def test_a_failed_undo_is_seen_until_a_person_has_seen_it(store: Store) -> None:
    request(store)
    request(store, SECOND, trigger="f_2")
    go(store, *TO["undo_failed"], fix_id=SECOND)
    assert look(store, lambda facts: facts.unacknowledged) == SECOND
    assert store.unacknowledged_fix() == SECOND
    store.change_fix(SECOND, lambda facts: Change((), {"acknowledged_at": at(1)}))
    assert look(store, lambda facts: facts.unacknowledged) is None
    assert store.unacknowledged_fix() is None


def test_the_changes_of_the_last_hour_are_counted_from_their_write(store: Store) -> None:
    request(store)
    for number, minutes in enumerate((0, 20, 59, 61), start=2):
        request(store, f"fx_{number:016x}", trigger=f"f_{number}")
        go(store, *TO["superseded"], fix_id=f"fx_{number:016x}", applied_at=at(minutes))
    assert look(store, lambda facts: facts.written_since(at(20))) == [at(20), at(59), at(61)]


def test_a_fix_for_the_same_trigger_that_has_not_ended_is_seen(store: Store) -> None:
    request(store)
    trigger = ("finding", "f_1")
    assert look(store, lambda facts: facts.open_for(trigger)) == FIRST
    assert look(store, lambda facts: facts.open_for(("incident", "f_1"))) is None
    go(store, *TO["undo_failed"])
    assert look(store, lambda facts: facts.open_for(trigger)) == FIRST
    store.change_fix(FIRST, lambda facts: Change((), {"acknowledged_at": at(1)}))
    assert look(store, lambda facts: facts.open_for(trigger)) is None  # a person has seen it
    request(store, SECOND)
    go(store, "rejected", fix_id=SECOND)
    assert look(store, lambda facts: facts.open_for(trigger)) is None


def test_the_trigger_is_looked_up_in_the_same_transaction(store: Store) -> None:
    request(store)
    assert not look(store, lambda facts: facts.knows(("finding", "f_1")))
    assert not look(store, lambda facts: facts.knows(("incident", "i_1")))


def _remediation(store: Store, number: int, concurrent: int) -> None:
    store.start_remediation(
        remediation_id=f"s_{number:016x}",
        finding_id=f"f_{number}",
        grounded=True,
        provider="replay",
        model="m",
        prompt_version="remediate.v1",
        requested_by="token",
        request_id=None,
        owner=None,
        per_finding=1,
        concurrent=concurrent,
        stale_before="1970-01-01T00:00:00Z",
    )


def _analysis(store: Store, number: int, concurrent: int) -> None:
    store.start_analysis(
        analysis_id=f"a_{number:016x}",
        incident_id=f"i_{number}",
        provider="replay",
        model="m",
        prompt_version="incident.v1",
        prompt_sha256=f"{number:064x}",
        trigger="request",
        requested_by="token",
        request_id=None,
        owner=None,
        pack=None,
        per_incident=1,
        concurrent=concurrent,
        stale_before="1970-01-01T00:00:00Z",
    )


def test_planned_fixes_and_the_other_jobs_share_one_limit(store: Store) -> None:
    request(store)
    for start in (_remediation, _analysis):
        with pytest.raises(LimitError) as caught:
            start(store, 9, 1)
        assert (caught.value.kind, caught.value.active) == ("concurrent", [FIRST])
    _remediation(store, 1, 3)
    _analysis(store, 2, 3)
    assert sorted(look(store, lambda facts: facts.jobs)) == [f"a_{2:016x}", FIRST, f"s_{1:016x}"]
    go(store, "choosing")
    assert FIRST in look(store, lambda facts: facts.jobs)
    go(store, "checking")  # the fixer's work, which needs neither the model nor core's processor
    assert FIRST not in look(store, lambda facts: facts.jobs)


def test_two_replicas_never_decide_on_the_same_facts(tmp_path: Path, clock: Clock) -> None:
    """Both read "no other fix is in progress" and both write it down: that is what must not happen."""
    path = tmp_path / "shared.db"
    upgrade(sqlite_engine(path))
    replicas = [Store(sqlite_engine(path), clock=clock) for _ in range(2)]

    class BusyError(Exception):
        pass

    for turn in range(15):
        ids = [f"fx_{turn:08x}{n:08x}" for n in (1, 2)]
        for fix_id in ids:
            request(replicas[0], fix_id, trigger=fix_id)
            go(replicas[0], *TO["awaiting_approval"], fix_id=fix_id)
        barrier, won, lost = threading.Barrier(2), [], []

        def approve(
            replica: Store,
            fix_id: str,
            barrier: threading.Barrier = barrier,
            won: list[str] = won,
            lost: list[str] = lost,
        ) -> None:
            def decide(facts: Facts) -> Change:
                if facts.in_progress:
                    raise BusyError
                return Change((Step("applying", "approved"),))

            barrier.wait()
            try:
                replica.change_fix(fix_id, decide)
                won.append(fix_id)
            except BusyError:
                lost.append(fix_id)

        threads = [
            threading.Thread(target=approve, args=(replica, fix_id))
            for replica, fix_id in zip(replicas, ids, strict=True)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert (len(won), len(lost)) == (1, 1)
        go(replicas[0], "refused", fix_id=won[0])


# ---------------------------------------------------------------- lists, counts and the timeline


def test_the_newest_fixes_come_first_page_by_page(store: Store, clock: Clock) -> None:
    ids = [f"fx_{n:016x}" for n in range(1, 8)]
    for number, fix_id in enumerate(ids):
        clock.minutes = number // 2  # two in the same second
        kind = "incident" if number % 2 else "finding"
        request(store, fix_id, trigger=f"x_{number}", check=lambda facts: None)
        if kind == "incident":
            go(store, "rejected", fix_id=fix_id)
    found: list[str] = []
    cursor = None
    for _ in itertools.count():
        page = store.list_fixes(FixFilter(), limit=3, cursor=cursor)
        found += [fix["id"] for fix in page.items]
        if (cursor := page.next_cursor) is None:
            break
    assert found == [ids[6], ids[5], ids[4], ids[3], ids[2], ids[1], ids[0]]
    only = FixFilter(states=("rejected",))
    assert [f["id"] for f in store.list_fixes(only, limit=9).items] == [ids[5], ids[3], ids[1]]
    assert [f["id"] for f in store.list_fixes(FixFilter(finding="x_2"), limit=9).items] == [ids[2]]
    assert store.list_fixes(FixFilter(incident="x_2"), limit=9).items == []
    with pytest.raises(CursorError):
        store.list_fixes(FixFilter(), limit=3, cursor="nonsense")


def test_the_counts_of_the_overview(store: Store) -> None:
    assert store.fix_counts() == {"waiting": 0, "watching": 0, "undo_failed": 0}
    states = ("awaiting_approval", "applying", "verifying", "undoing", "undo_failed", "fixed", "planning")
    for number, state in enumerate(states, start=1):
        request(store, f"fx_{number:016x}", trigger=f"f_{number}")
        if TO[state]:
            go(store, *TO[state], fix_id=f"fx_{number:016x}")
    assert store.fix_counts() == {"waiting": 1, "watching": 3, "undo_failed": 1}
    store.change_fix(f"fx_{5:016x}", lambda facts: Change((), {"acknowledged_at": at(1)}))
    assert store.fix_counts()["undo_failed"] == 0


def test_what_the_controller_looks_at(store: Store) -> None:
    request(store)
    request(store, SECOND, trigger="f_2", ask_model=False)
    request(store, THIRD, trigger="f_3")
    go(store, "rejected", fix_id=THIRD)
    store.change_fix(SECOND, lambda facts: Change((), {"owner": "core-1"}))
    first, second = store.open_fixes()
    assert (first.document["id"], first.owner, first.ask_model) == (FIRST, None, True)
    assert (second.document["id"], second.owner, second.ask_model) == (SECOND, "core-1", False)


def test_the_timeline_has_only_what_wrote_something(store: Store) -> None:
    for number, minutes in enumerate((5, 7, 7, None), start=1):
        fix_id = f"fx_{number:016x}"
        request(store, fix_id, trigger=f"f_{number}")
        if minutes is None:
            go(store, "rejected", fix_id=fix_id)
        else:
            go(store, *TO["superseded"], fix_id=fix_id, applied_at=at(minutes))

    def ids(after: Any = None, **window: Any) -> list[str]:
        given = {"from_ts": at(0), "to_ts": at(60), "limit": 9, **window}
        return [fix["id"] for _, fix in store.timeline_fixes(after=after, **given)]

    assert ids() == [SECOND, THIRD, FIRST]
    assert ids(limit=1) == [SECOND]
    assert ids((at(7), "remediation", SECOND)) == [THIRD, FIRST]
    assert ids((at(7), "step", "x")) == [FIRST]  # everything of that second came before
    assert ids(from_ts=at(6)) == [SECOND, THIRD]


# ---------------------------------------------------------------- the calls to the model


def call(number: int, fix_id: str | None = FIRST, outcome: str = "ok") -> dict[str, Any]:
    return {
        "id": f"c_{number:016x}",
        "ts": at(number),
        "kind": "fix_choice",
        "provider": "replay",
        "model": "m",
        "params": {},
        "prompt_sha256": "0" * 64,
        "prompt_redacted": "### system\n...",
        "response": "{}",
        "outcome": outcome,
        "latency_ms": 1,
        "fix_id": fix_id,
    }


def test_the_calls_of_a_pick_name_their_fix(store: Store) -> None:
    assert store.last_provider_outcome() is None
    store.add_provider_calls([call(1), call(2, "fx_other"), call(3, outcome="timeout")])
    assert [c["id"] for c in store.list_provider_calls(fix_id=FIRST)] == [f"c_{n:016x}" for n in (1, 3)]
    assert store.list_provider_calls(fix_id=FIRST)[0]["fix_id"] == FIRST
    assert store.last_provider_outcome() == "timeout"
    store.add_provider_calls([call(4, outcome="cancelled")])  # it says nothing about the model
    assert store.last_provider_outcome() == "timeout"


def test_the_last_picks_of_a_model(store: Store, clock: Clock) -> None:
    for number in range(1, 6):
        clock.minutes = number
        request(store, f"fx_{number:016x}", trigger=f"f_{number}")
        if number != 3:  # the rules decided
            go(store, "choosing", fix_id=f"fx_{number:016x}", choice_ms=number * 1000)
    assert store.recent_choice_ms(3) == [5000, 4000, 2000]


# ---------------------------------------------------------------- the revision


def test_revision_0014_upgrades_a_populated_store_and_downgrades_cleanly(tmp_path: Path) -> None:
    engine = sqlite_engine(tmp_path / "m.db")
    upgrade(engine, PREVIOUS)
    assert "fixes" not in inspect(engine).get_table_names()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO provider_calls (id, ts, kind, provider, model, params, prompt_sha256, "
                "prompt_redacted, outcome, latency_ms, suggestion_id) VALUES ('c_1', :ts, 'remediation', "
                "'replay', 'm', '{}', 'x', 'y', 'ok', 5, 's_1')"
            ),
            {"ts": at(0)},
        )
    upgrade(engine, REVISION)
    assert current_revision(engine) == REVISION
    store = Store(engine)
    [old] = store.list_provider_calls(suggestion_id="s_1")
    assert (old["fix_id"], old["latency_ms"]) == (None, 5)
    upgrade(engine)  # today's models read the columns later revisions add (0015: remediations.tries)
    request(store)
    store.add_provider_calls([call(1)])
    downgrade(engine, PREVIOUS)
    assert "fixes" not in inspect(engine).get_table_names()
    assert "fix_id" not in {c["name"] for c in inspect(engine).get_columns("provider_calls")}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM provider_calls")).scalar() == 2
    upgrade(engine)
    assert Store(engine).list_fixes(FixFilter(), limit=5).items == []

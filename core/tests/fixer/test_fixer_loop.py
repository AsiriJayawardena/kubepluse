"""The fixer against a fake API server: one fix from the plan to its end (crds.md "RemediationFix")."""

from __future__ import annotations

import pytest

from fixerfake import IMAGE, Bench, candidate, deployment, op


def watched(bench: Bench | None = None) -> Bench:
    """An approved change that is written and waits for its verdict."""
    bench = (bench or Bench().plan()).run(6)
    assert bench.phase() == "Checked"
    bench.approve().run(3)
    assert bench.phase() == "Verifying"
    return bench


# ---------------------------------------------------------------- the usual ways


def test_a_plan_is_checked_without_changing_anything() -> None:
    bench = Bench().plan(candidate(), candidate(op("replace", "/spec/replicas", 9), cid="A2")).run(6)
    status = bench.status()
    assert status["phase"] == "Checked"
    assert [(c["candidateId"], c["result"]) for c in status["checks"]] == [("A1", "pass"), ("A2", "pass")]
    assert status["observedPlanHash"] == bench.fix()["spec"]["planHash"]
    bench.run(600)
    assert bench.phase() == "Checked"
    assert bench.writes() == [], "nobody approved it"
    assert bench.target()["metadata"]["generation"] == 1


def test_a_change_that_works_stays() -> None:
    bench = watched()
    applied = bench.status()["applied"]
    assert applied["undoOperations"] == [op("test", IMAGE, "web:1"), op("replace", IMAGE, "web:2")]
    assert applied["at"] == applied["intentAt"]
    assert applied["undoAt"] == applied["at"].replace("09:0", "09:1"), "waitSeconds is 10 minutes"
    bench.run(100).judge("works").run(3)
    assert (bench.phase(), bench.image()) == ("Done", "web:1")
    bench.run(3600)
    assert bench.image() == "web:1"
    assert len(bench.writes()) == 1
    assert bench.metric("kubepulse_fixer_writes_total", kind="Deployment", result="applied") == 1


@pytest.mark.parametrize("verdict", ["does_not_work", "cannot_tell"])
def test_a_change_that_is_not_confirmed_is_undone(verdict: str) -> None:
    bench = watched().run(30).judge(verdict).run(5)
    undo = bench.status()["undo"]
    assert (bench.phase(), undo["reason"], undo["result"]) == ("Done", verdict, "restored")
    assert {"startedAt", "completedAt"} <= undo.keys()
    assert bench.target()["spec"] == deployment()["spec"]
    assert len(bench.writes()) == 2
    assert bench.metric("kubepulse_fixer_undo_total", result="restored") == 1


def test_without_a_verdict_the_change_is_undone_at_undo_at() -> None:
    bench = watched().run(590)
    assert (bench.phase(), bench.image()) == ("Verifying", "web:1")
    bench.run(12)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert bench.status()["undo"]["reason"] == "no_verdict"


@pytest.mark.parametrize(("keep", "image"), [(True, "web:1"), (False, "web:2")])
def test_a_change_that_works_partly_waits_for_a_person(keep: bool, image: str) -> None:
    bench = watched().run(550).judge("partly_works").run(7200)
    assert (bench.phase(), bench.image()) == ("Verifying", "web:1"), "the person has not decided yet"
    (bench.judge("works") if keep else bench.ask_undo()).run(5)
    assert (bench.phase(), bench.image()) == ("Done", image)
    if not keep:
        assert bench.status()["undo"]["reason"] == "requested"


def test_a_person_can_ask_for_the_undo_while_the_change_is_watched() -> None:
    bench = watched().ask_undo().run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")

"""The fixer when things go wrong: lost answers, restarts, other programs' changes, an API server that is
away, and permissions that are taken away (crds.md "RemediationFix", rules 4 to 7).

What must hold every time: the change is sent at most once, nobody else's change is overwritten, and the
status says what is true about the object.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import pytest

from fixerfake import (
    IMAGE,
    Bench,
    Call,
    Hook,
    Stopped,
    candidate,
    deployment,
    no,
    op,
    previous_revision,
    replica_set,
)
from kubepulse.fixer.api import LostLeaseError
from kubepulse.remediation.gitops.jsonpatch import resolve
from kubepulse.service.kube import KubeApiError

ARGO = "argocd-controller"


def checked(*candidates: dict[str, Any]) -> Bench:
    bench = Bench().plan(*candidates).run(6)
    assert bench.phase() == "Checked"
    return bench


def watched(*candidates: dict[str, Any]) -> Bench:
    bench = checked(*candidates).approve().run(3)
    assert bench.phase() == "Verifying"
    return bench


def just_before(wanted: Callable[[Call], bool], act: Callable[[], None]) -> Hook:
    """Something happens right before the first request like this arrives."""
    done: list[bool] = []

    def hook(call: Call, when: str) -> None:
        if when == "before" and not done and wanted(call):
            done.append(True)
            act()

    return hook


# ---------------------------------------------------------------- trouble at any request


def two_revisions() -> Bench:
    return Bench([deployment(), replica_set("web-aaa", "web:1"), replica_set("web-bbb", "web:2")])


def everybody_does_their_part(bench: Bench, verdict: str) -> Callable[[], None]:
    """A person approves once, and core judges once."""

    def core() -> None:
        spec, phase = bench.fix()["spec"], bench.phase()
        if phase == "Checked" and "approval" not in spec:
            bench.approve()
        elif phase == "Verifying" and "verdict" not in spec:
            bench.judge(verdict)

    return core


def trouble(kind: str, number: int, side: str) -> Hook:
    def hook(call: Call, when: str) -> None:
        if (call.number, when) == (number, side):
            if kind == "the process stops":
                raise Stopped
            raise KubeApiError(0 if kind == "the connection breaks" else 504, "trouble")

    return hook


def story(plan: dict[str, Any], verdict: str, *hooks: Hook) -> Bench:
    bench = two_revisions().plan(plan)
    bench.core = everybody_does_their_part(bench, verdict)
    bench.server.hooks.extend(hooks)
    return bench.run(300)


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize("kind", ["the process stops", "the connection breaks", "a gateway gives up"])
@pytest.mark.parametrize("verdict", ["works", "does_not_work"])
@pytest.mark.parametrize("plan", [candidate(), previous_revision()], ids=["operations", "revision"])
def test_trouble_at_any_single_request(plan: dict[str, Any], verdict: str, kind: str, side: str) -> None:
    """One run without trouble counts the requests. Then each of them gets the trouble once: also between
    the intent and the write, between the write and its result, and at the undo."""
    quiet = story(plan, verdict)
    assert quiet.phase() == "Done"
    ends = set()
    last = next(c.number for c in reversed(quiet.server.calls) if c.method == "PATCH")
    for number in range(last + 1):
        bench = story(plan, verdict, trouble(kind, number, side))
        where = f"request {number}: {quiet.server.calls[number].method} {quiet.server.calls[number].path}"
        ends.add(bench.phase())
        assert bench.phase() in ("Done", "Refused"), where

        changed = bench.phase() == "Done" and verdict == "works"
        assert bench.target()["spec"] == deployment(image="web:1" if changed else "web:2")["spec"], where
        sent = [str(call.body) for call in bench.writes()]
        assert sum("web:1" in body for body in sent) <= 1, f"{where}: the change was sent twice"
        assert ("applied" in bench.status()) == (bench.phase() == "Done"), where
    assert "Done" in ends


# ---------------------------------------------------------------- an unclear answer


def test_a_write_that_never_arrived_is_not_sent_again() -> None:
    bench = checked()
    bench.server.lose(lambda call: call.write, "before")
    bench.approve().run(55)
    assert bench.phase() == "Applying", "it may still arrive"
    bench.run(10)
    assert bench.phase() == "Refused"
    assert "the API server did not answer in time, and the old values are still there" in bench.message()
    assert (bench.image(), len(bench.writes())) == ("web:2", 1)
    assert bench.metric("kubepulse_fixer_writes_total", kind="Deployment", result="unclear") == 1


def test_a_write_whose_answer_was_lost_is_found_on_the_object() -> None:
    bench = checked()
    bench.server.lose(lambda call: call.write, "after")
    bench.approve().run(5)
    assert (bench.phase(), bench.image(), len(bench.writes())) == ("Verifying", "web:1", 1)
    applied = bench.status()["applied"]
    assert applied["at"] == applied["intentAt"], "the wait counts from the intent"
    bench.judge("does_not_work").run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")


def test_a_write_that_arrives_late_is_still_watched() -> None:
    """The connection broke, and the API server works on the request 30 seconds later."""
    bench = checked()
    bench.server.lose(lambda call: call.write, "before")
    bench.approve().run(30)
    late = bench.writes()[0]
    bench.server.edit("deployments", "web", *late.body[1:], by="kubepulse-fixer")
    bench.run(5)
    assert (bench.phase(), bench.image()) == ("Verifying", "web:1")


@pytest.mark.parametrize("side", ["before", "after"])
def test_an_undo_without_an_answer_is_looked_up_on_the_object(side: str) -> None:
    bench = watched()
    bench.server.lose(lambda call: call.write, side, times=2)
    bench.judge("does_not_work").run(20)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert len(bench.writes()) == (4 if side == "before" else 2), "the change, and the undos"
    assert "error" not in bench.status()["undo"]


# ---------------------------------------------------------------- someone else's changes


def test_another_field_may_change_before_the_write() -> None:
    bench = checked()
    bench.server.edit("deployments", "web", op("replace", "/spec/replicas", 7), by=ARGO)
    bench.approve().run(3).judge("does_not_work").run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert bench.target()["spec"]["replicas"] == 7


@pytest.mark.parametrize(
    ("operation", "phase", "image"),
    [
        (op("replace", "/spec/replicas", 7), "Verifying", "web:1"),
        (op("replace", IMAGE, "web:3"), "Refused", "web:3"),
    ],
    ids=["another field", "the same field"],
)
def test_a_change_between_the_look_and_the_write(operation: dict[str, Any], phase: str, image: str) -> None:
    """The write names the version it was computed from, so the API server refuses it."""
    bench = checked()

    def argo() -> None:
        bench.server.edit("deployments", "web", operation, by=ARGO)

    bench.server.hooks.append(just_before(lambda call: call.write, argo))
    bench.approve().run(5)
    assert (bench.phase(), bench.image()) == (phase, image)
    assert bench.target()["spec"]["replicas"] == (7 if phase == "Verifying" else 3)
    if phase == "Refused":
        assert f"{IMAGE} has changed since the plan was made" in bench.message()


def test_someone_changes_the_same_field_while_it_is_watched() -> None:
    bench = watched()
    bench.server.edit("deployments", "web", op("replace", IMAGE, "web:3"), by=ARGO)
    at = bench.clock.wall().strftime("%Y-%m-%dT%H:%M:%SZ")
    bench.run(5)
    assert (bench.phase(), bench.image()) == ("Superseded", "web:3")
    undo = bench.status()["undo"]
    assert (undo["result"], undo["changedBy"]) == ("superseded", {"manager": ARGO, "at": at})
    assert bench.message() == f"{ARGO} changed the same fields after the write. That change stays."
    bench.judge("does_not_work").run(700)
    assert (bench.image(), len(bench.writes())) == ("web:3", 1)


def test_someone_puts_the_old_value_back_while_it_is_watched() -> None:
    bench = watched()
    bench.server.edit("deployments", "web", op("replace", IMAGE, "web:2"), by="kubectl-edit")
    bench.run(5)
    assert bench.phase() == "Superseded"
    assert bench.status()["undo"]["changedBy"]["manager"] == "kubectl-edit"


def test_another_field_may_change_while_it_is_watched() -> None:
    bench = watched()
    bench.server.edit("deployments", "web", op("replace", "/spec/replicas", 7), by=ARGO)
    bench.judge("does_not_work").run(5)
    assert (bench.phase(), bench.image(), bench.target()["spec"]["replicas"]) == ("Done", "web:2", 7)


def test_only_what_is_still_the_fixs_comes_back() -> None:
    bench = watched(candidate(op("replace", IMAGE, "web:1"), op("replace", "/spec/replicas", 5)))
    bench.server.edit("deployments", "web", op("replace", "/spec/replicas", 7), by=ARGO)
    bench.judge("does_not_work").run(5)
    assert (bench.phase(), bench.image(), bench.target()["spec"]["replicas"]) == ("Done", "web:2", 7)
    assert bench.status()["undo"]["changedBy"]["manager"] == ARGO
    assert "Another program changed some of the same fields" in bench.message()


@pytest.mark.parametrize(
    ("operation", "phase", "image"),
    [
        (op("replace", "/spec/replicas", 7), "Done", "web:2"),
        (op("replace", IMAGE, "web:3"), "Superseded", "web:3"),
    ],
    ids=["another field", "the same field"],
)
def test_a_change_during_the_undo(operation: dict[str, Any], phase: str, image: str) -> None:
    bench = watched()

    def argo() -> None:
        bench.server.edit("deployments", "web", operation, by=ARGO)

    bench.server.hooks.append(just_before(lambda call: call.write, argo))
    bench.judge("does_not_work").run(10)
    assert (bench.phase(), bench.image()) == (phase, image)


@pytest.mark.parametrize("during_undo", [False, True])
def test_the_object_is_deleted_and_created_again(during_undo: bool) -> None:
    bench = watched()

    def recreate() -> None:
        bench.server.update(bench.target(), event_type="DELETED")
        new = deployment(image="web:1")  # it even holds the fix's value
        new["metadata"]["uid"] = "uid-new"
        bench.server.add(new)

    if during_undo:
        bench.server.hooks.append(just_before(lambda call: call.write, recreate))
        bench.judge("does_not_work")
    else:
        recreate()
    bench.run(10)
    assert (bench.phase(), bench.image()) == ("Superseded", "web:1")
    assert bench.message() == "After the write the object was deleted and created again."


# ---------------------------------------------------------------- an API server that is away


def test_the_api_server_is_away_when_the_wait_ends() -> None:
    """Core needs fresh signals first: holdSeconds plus 80 s."""
    bench = watched().run(500)
    bench.server.away = True
    bench.run(200)
    bench.server.away = False
    bench.run(130)
    assert (bench.phase(), bench.image()) == ("Verifying", "web:1")
    assert bench.status()["applied"]["extraSeconds"] == 140
    assert "waits 140 s longer" in bench.message()
    bench.run(15)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert bench.status()["undo"]["reason"] == "no_verdict"


def test_the_verdict_after_an_outage_counts() -> None:
    bench = watched().run(500)
    bench.server.away = True
    bench.run(200)
    bench.server.away = False
    bench.run(100).judge("works").run(3)
    assert (bench.phase(), bench.image()) == ("Done", "web:1")


def test_an_api_server_that_comes_and_goes_does_not_keep_an_unconfirmed_change_for_ever() -> None:
    bench = watched().run(590)
    while bench.phase() == "Verifying" and bench.clock.seconds < 5000:
        bench.server.away = True
        bench.run(10)
        bench.server.away = False
        bench.run(60)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert bench.status()["applied"]["extraSeconds"] == 600
    assert bench.clock.seconds < 10 + 600 + 600 + 100


def test_an_outage_long_before_the_end_changes_nothing() -> None:
    bench = watched().run(100)
    bench.server.away = True
    bench.run(60)
    bench.server.away = False
    bench.run(430)
    assert bench.phase() == "Verifying"
    bench.run(15)
    assert bench.phase() == "Done"
    assert "extraSeconds" not in bench.status()["applied"]


# ---------------------------------------------------------------- an undo that is refused


def test_the_permission_is_taken_away_before_the_undo() -> None:
    bench = watched()
    bench.server.denied.add(("patch", "deployments"))
    bench.judge("does_not_work").run(60)
    undo = bench.status()["undo"]
    assert bench.phase() == "Undoing"
    assert undo["attempts"] >= 4
    assert undo["error"].startswith('deployments "web" is forbidden')

    bench.run(530)
    assert bench.phase() == "Undoing", "it tries for 10 minutes"
    bench.run(50)
    undo = bench.status()["undo"]
    assert (bench.phase(), undo["result"], bench.image()) == ("UndoFailed", "failed", "web:1")
    assert undo["remaining"] == [{"path": IMAGE, "now": "web:1", "before": "web:2"}]
    assert bench.message().startswith('The old values are not back: deployments "web" is forbidden')
    assert bench.metric("kubepulse_fixer_undo_total", result="failed") == 1
    tries = len(bench.writes())
    assert tries < 40, "with a growing pause between them"
    bench.run(3600)
    assert len(bench.writes()) == tries, "from now on a person decides"

    # Asked again without the permission, it fails again. With it, the old values come back.
    bench.ask_undo(1).run(3)
    assert (bench.phase(), bench.status()["undo"]["reason"]) == ("Undoing", "requested")
    assert "remaining" not in bench.status()["undo"]
    bench.run(700)
    assert bench.phase() == "UndoFailed"
    bench.server.denied.clear()
    bench.ask_undo(2).run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert "error" not in bench.status()["undo"]


def test_an_undo_that_may_not_even_look_fails_with_everything_it_wrote() -> None:
    bench = watched()
    bench.server.denied.add(("get", "deployments"))
    bench.judge("does_not_work").run(640)
    assert bench.phase() == "UndoFailed"
    assert bench.status()["undo"]["remaining"] == [{"path": IMAGE, "now": "web:1", "before": "web:2"}]
    assert "the target cannot be read" in bench.message()


def test_an_operator_who_takes_the_namespace_away_gets_a_failed_undo_and_no_write() -> None:
    bench = watched()
    bench.namespaces = ("other",)
    bench.restart().judge("does_not_work").run(640)
    assert (bench.phase(), len(bench.writes())) == ("UndoFailed", 1)
    assert "nothing in the namespace shop may be changed" in bench.message()


def test_a_write_nobody_can_look_up_any_more_ends_and_lets_the_others_go_on() -> None:
    """The answer is lost, the pod restarts, and the operator has taken the namespace off the list."""
    bench = Bench([deployment(), deployment("api")], namespaces=("shop",))
    bench.plan().run(6)
    bench.server.lose(lambda call: call.write, "after")
    bench.approve().run(1)
    assert bench.phase() == "Applying"
    bench.namespaces, bench.allow = ("other",), ("apps/v1/Deployment/shop/api",)
    bench.restart().run(590)
    assert bench.phase() == "Applying"
    bench.run(20)
    assert bench.phase() == "UndoFailed"
    assert bench.message() == (
        "Nobody can tell whether the change arrived: nothing in the namespace shop may be changed."
    )
    assert bench.status()["undo"]["remaining"] == [{"path": IMAGE, "now": "web:1", "before": "web:2"}]
    bench.plan(candidate(of="api"), name="fx-2").run(6).approve("fx-2").run(5)
    assert bench.phase("fx-2") == "Verifying"

    # Back on the list, a person asks for the undo.
    bench.namespaces = ("shop",)
    bench.restart().ask_undo().run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")


def test_a_webhook_that_puts_the_fixs_value_back() -> None:
    bench = watched()

    def webhook(new: dict[str, Any], _: bool) -> None:
        new["spec"]["template"]["spec"]["containers"][0]["image"] = "web:1"

    bench.server.webhooks.append(webhook)
    bench.judge("does_not_work").run(640)
    assert bench.phase() == "UndoFailed"
    assert "an admission webhook puts the fix's values back" in bench.message()


def test_ten_minutes_of_refusals_are_counted_across_restarts() -> None:
    bench = watched()
    bench.server.denied.add(("patch", "deployments"))
    start = bench.clock.seconds
    bench.judge("does_not_work")
    while bench.phase() != "UndoFailed":
        bench.run(100).restart()
        assert bench.clock.seconds - start < 900
    assert bench.clock.seconds - start > 600


def test_an_outage_is_no_refusal() -> None:
    bench = watched()
    bench.server.denied.add(("patch", "deployments"))
    bench.judge("does_not_work").run(300)
    bench.server.away = True
    bench.run(900)
    bench.server.away = False
    bench.run(30)
    assert bench.phase() == "Undoing"
    bench.server.denied.clear()
    bench.run(50)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")


# ---------------------------------------------------------------- restarts and a second pod


@pytest.mark.parametrize("gone_for", [5, 590, 7200])
def test_after_a_restart_the_wait_counts_from_the_write(gone_for: float) -> None:
    """A new process gives core the same time as after an outage, and then the change is undone."""
    bench = watched().restart(after=gone_for)
    bench.run(max(0, 600 - gone_for) + 150)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")


def test_a_verdict_that_came_while_the_fixer_was_away() -> None:
    assert watched().judge("works").restart(after=3000).run(5).image() == "web:1"
    bench = watched().judge("does_not_work").restart(after=3000).run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")


def test_a_pod_without_the_lease_sends_nothing() -> None:
    bench = Bench().plan()
    bench.leads = False
    with pytest.raises(LostLeaseError):
        bench.fixer.round()
    assert not [call for call in bench.server.calls if call.method == "PATCH"]


def test_a_pod_that_loses_the_lease_between_the_intent_and_the_write() -> None:
    """It does not write. The next one waits, sees the old values, and says so."""
    bench = checked().approve()
    first = bench.fixer

    def lose_the_lease(call: Call, when: str) -> None:
        if when == "after" and call.status and "Applying" in str(call.body):
            bench.leads = False

    bench.server.hooks.append(lose_the_lease)
    with pytest.raises(LostLeaseError):
        first.round()
    assert (bench.phase(), bench.writes()) == ("Applying", [])

    bench.server.hooks.clear()
    bench.leads = True
    bench.restart().run(70)
    assert (bench.phase(), bench.image(), bench.writes()) == ("Refused", "web:2", [])


def test_two_fixers_at_once_still_write_once() -> None:
    """The Lease prevents this. If it ever fails, the resource versions still do."""
    bench = checked().approve()
    second = bench.another_fixer()
    for fixer in itertools.islice(itertools.cycle([bench.fixer, second]), 12):
        fixer.round()
        bench.clock.seconds += 0.1
    assert (bench.phase(), bench.image(), len(bench.writes())) == ("Verifying", "web:1", 1)


# ---------------------------------------------------------------- the resource itself


@pytest.mark.parametrize(
    ("strict", "says"),
    [
        (True, 'the undo cannot be stored: strict decoding error: unknown field "status.applied.undoRev'),
        (False, "the RemediationFix CRD of this cluster is older than the fixer and does not keep the undo"),
    ],
)
def test_no_write_when_the_undo_cannot_be_stored(strict: bool, says: str) -> None:
    """Helm never upgrades a CRD, so an older one can meet a newer fixer."""
    bench = two_revisions().plan(previous_revision()).run(6)
    bench.server.unknown, bench.server.strict = "undoRevision", strict
    bench.approve().run(5)
    assert (bench.phase(), bench.image(), bench.writes()) == ("Refused", "web:2", [])
    assert says in bench.message()


def test_no_write_when_storing_the_intent_took_too_long() -> None:
    bench = checked()

    def slow(call: Call, when: str) -> None:
        if when == "after" and call.status and "Applying" in str(call.body):
            bench.clock.seconds += 11

    bench.server.hooks.append(slow)
    bench.approve().run(15)
    assert (bench.phase(), bench.writes()) == ("Refused", [])
    assert "it took too long to store the old values" in bench.message()


def test_a_resource_that_makes_no_sense_changes_nothing() -> None:
    """Someone wrote past the schema, or wrote a status for a change that nobody approved."""
    bench = checked()
    fix = bench.fix()
    undo = [op("test", IMAGE, "web:2"), op("replace", IMAGE, "evil:1")]
    times = {
        "intentAt": "2026-12-27T09:00:00Z",
        "at": "2026-12-27T09:00:00Z",
        "undoAt": "2026-12-27T09:10:00Z",
    }
    fix["status"] |= {"phase": "Undoing", "applied": {"candidateId": "A1", "undoOperations": undo, **times}}
    bench.server.update(fix)
    bench.run(60)
    assert (bench.phase(), bench.image(), bench.writes()) == ("UndoFailed", "web:2", [])
    assert "not about the approved candidate" in bench.message()

    bench = checked()
    fix = bench.fix()
    fix["spec"]["candidates"][0]["previousRevision"] = previous_revision()["previousRevision"]
    bench.server.update(fix)
    bench.run(10)
    assert (bench.phase(), bench.writes()) == ("Refused", [])
    assert "needs either operations or" in bench.message()


def test_a_fix_in_trouble_does_not_keep_the_others_from_their_undo() -> None:
    """The status of one fix cannot be stored any more, and another one breaks the fixer's own code."""
    bench = Bench([deployment(), deployment("api"), deployment("db")])
    bench.plan(name="fx-a").plan(candidate(of="api"), name="fx-b").run(6)
    bench.approve("fx-b").run(5)
    assert bench.phase("fx-b") == "Verifying"

    def refuse(call: Call, when: str) -> None:
        if when == "before" and call.status and "fx-a" in call.path:
            raise no(422, "Invalid", "status.message: Too long")

    bench.server.hooks.append(refuse)
    bench.approve("fx-a", plan="0" * 64)
    bench.plan(candidate(of="db"), name="fx-c")
    bench.judge("does_not_work", "fx-b").run(10)
    assert (bench.phase("fx-b"), bench.image("api")) == ("Done", "web:2")
    assert (bench.phase("fx-a"), bench.phase("fx-c")) == ("Checked", "Checked")


def test_the_whole_of_an_odd_object_survives() -> None:
    """Values that JSON and the API server treat in their own way: null, slashes, quotes, whole numbers."""
    note = "/metadata/labels/example.dev~1note"
    bench = watched(
        candidate(
            op("test", note, None),
            op("add", "/metadata/labels", {"example.dev/note": "a"}),
            op("add", "/spec/template/spec/tolerations", [{"key": "<a>&b", "operator": "Exists"}]),
            op("replace", "/spec/template/spec/containers/0/resources/limits/memory", "1024Mi"),
        )
    )
    limits = resolve(bench.target(), ["spec", "template", "spec", "containers", "0", "resources", "limits"])
    assert limits == {"memory": "1Gi"}, "as the API server writes it"
    bench.judge("does_not_work").run(5)
    assert bench.phase() == "Done"
    assert bench.target()["spec"] == deployment()["spec"]
    assert "labels" not in bench.target()["metadata"]

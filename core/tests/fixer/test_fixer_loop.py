"""The fixer against a fake API server: one fix from the plan to its end (crds.md "RemediationFix")."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import pytest

from fixerfake import (
    IMAGE,
    PASSWORD,
    Bench,
    Webhook,
    candidate,
    deployment,
    no,
    op,
    previous_revision,
    replica_set,
)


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
    assert applied["undoOperations"] == [
        op("test", IMAGE.replace("image", "name"), "web"),  # by hand, it never hits another container
        op("test", IMAGE, "web:1"),
        op("replace", IMAGE, "web:2"),
    ]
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


# ---------------------------------------------------------------- the dry run


def denies(status: int, reason: str, message: str, *, only_dry_runs: bool = False) -> Webhook:
    def webhook(new: dict[str, Any], dry_run: bool) -> None:
        if dry_run or not only_dry_runs:
            raise no(status, reason, message)

    return webhook


NO_DIGEST = 'admission webhook "policy.example.com" denied the request: images need a digest'
NO_DRY_RUN = 'admission webhook "old.example.com" does not support dry run'


@pytest.mark.parametrize(
    ("status", "reason", "message"),
    [
        (403, "Forbidden", NO_DIGEST),
        (400, "BadRequest", NO_DRY_RUN),
        (400, "BadRequest", 'strict decoding error: unknown field "spec.replica"'),
    ],
)
def test_a_dry_run_that_fails_says_why(status: int, reason: str, message: str) -> None:
    bench = Bench()
    bench.server.webhooks.append(denies(status, reason, message))
    bench.plan(candidate(), candidate(op("replace", "/spec/replicas", 9), cid="A2")).run(6)
    assert [(c["result"], c["detail"]) for c in bench.status()["checks"]] == [("fail", message)] * 2
    assert bench.phase() == "Refused"
    assert bench.message() == f"Nothing was changed: A1: {message}; A2: {message}."


def test_one_candidate_that_passes_is_enough_and_only_that_one_can_be_applied() -> None:
    bench = Bench().plan(candidate(op("replace", "/spec/nope/deeper", 1)), candidate(cid="A2")).run(6)
    first, second = bench.status()["checks"]
    assert (first["result"], second["result"]) == ("fail", "pass")
    assert "no longer fits the object" in first["detail"]
    assert bench.phase() == "Checked"
    bench.approve(cid="A1").run(3)
    assert_refused(bench, "the dry run of A1 did not pass")


def test_a_dry_run_without_an_answer_is_tried_three_times() -> None:
    broken = 'Internal error occurred: failed calling webhook "w.example.com": connection refused'
    bench = Bench()
    bench.server.webhooks.append(denies(500, "InternalError", broken))
    bench.plan().run(9)
    assert bench.phase() == "None", "two tries are not enough"
    bench.run(6)
    assert (bench.phase(), bench.status()["checks"][0]["detail"]) == ("Refused", broken)

    bench = Bench()
    bench.server.lose(lambda call: call.dry_run, "before", times=2)
    bench.plan().run(20)
    assert bench.phase() == "Checked"


def test_a_change_that_could_not_be_undone_fails_its_check() -> None:
    """Its old value may not be stored, so there would be no undo, so there is no change."""
    env = "/spec/template/spec/containers/0/env"
    bench = Bench().plan(candidate(op("remove", env))).run(6)
    assert bench.phase() == "Refused"
    assert bench.status()["checks"][0]["detail"].startswith(f"{env} holds a value KubePulse never stores")
    assert PASSWORD not in json.dumps(bench.status())


def test_what_the_operator_did_not_list_is_not_even_read() -> None:
    bench = Bench(namespaces=("other",)).plan().run(6)
    assert_refused(bench, "nothing in the namespace shop may be changed")
    secret = candidate()
    secret["target"] |= {"apiVersion": "v1", "kind": "Secret"}
    bench.plan(secret, name="fx-2").run(6)
    assert "Secrets are never read or changed" in bench.message("fx-2")
    assert {call.path.split("/")[-1] for call in bench.server.calls if call.method == "GET"} == {
        "remediationfixes"
    }


# ---------------------------------------------------------------- when nothing is written


def assert_refused(bench: Bench, reason: str) -> None:
    assert bench.phase() == "Refused"
    assert bench.message().startswith("Nothing was changed: ")
    assert reason in bench.message()
    assert "applied" not in bench.status()
    assert bench.writes() == []


def replaced(bench: Bench, **metadata: Any) -> None:
    """The object is deleted and created again under the same name."""
    bench.server.update(bench.target(), event_type="DELETED")
    new = deployment()
    new["metadata"] |= {"uid": "uid-new", **metadata}
    bench.server.add(new)


REFUSALS: dict[str, tuple[Callable[[Bench], object], str]] = {
    "the approval is for another plan": (lambda b: b.approve(plan="0" * 64), "for another plan"),
    "it is too old": (lambda b: b.approve(age=125), "more than 2 minutes old"),
    "it lies in the future": (lambda b: b.approve(age=-300), "the clocks of core and the fixer differ"),
    "the plan has expired": (lambda b: b.run(1800).approve(), "the plan has expired"),
    "the plan is withdrawn": (lambda b: b.approve().tell(withdrawn=True), "withdrawn before the write"),
    "no such candidate": (lambda b: b.approve(cid="A6"), "a candidate the plan does not have"),
    "the object is gone": (
        lambda b: (b.server.update(b.target(), event_type="DELETED"), b.approve()),
        "the object no longer exists",
    ),
    "another object": (lambda b: (replaced(b), b.approve()), "was deleted and created again"),
    "it is being deleted": (
        lambda b: (replaced(b, uid="uid-web", deletionTimestamp="2026-12-27T09:00:00Z"), b.approve()),
        "the object is being deleted",
    ),
    "the same field changed": (
        lambda b: (b.server.edit("deployments", "web", op("replace", IMAGE, "web:3")), b.approve()),
        f"{IMAGE} has changed since the plan was made",
    ),
    "it may no longer be read": (
        lambda b: (b.server.denied.add(("get", "deployments")), b.approve()),
        "the target cannot be read: deployments",
    ),
    "a webhook refuses it now": (
        lambda b: (b.server.webhooks.append(denies(403, "Forbidden", NO_DIGEST)), b.approve()),
        NO_DIGEST,
    ),
}


@pytest.mark.parametrize("why", REFUSALS)
def test_every_reason_not_to_write(why: str) -> None:
    arrange, says = REFUSALS[why]
    bench = Bench().plan().run(6)
    assert bench.phase() == "Checked"
    before = bench.server.get_object("apps", "deployments", "web", "shop")
    arrange(bench)
    bench.run(3)
    assert_refused(bench, says)
    if why in ("the plan is withdrawn", "a webhook refuses it now"):
        assert bench.target() == before
    bench.run(600)
    assert bench.writes() == [], "refused is refused"


def test_a_write_the_api_server_refuses_changes_nothing() -> None:
    """The dry run passed, and the real request does not."""

    def webhook(new: dict[str, Any], dry_run: bool) -> None:
        if not dry_run:
            raise no(403, "Forbidden", f'{NO_DIGEST}, got "{PASSWORD}"')

    bench = Bench().plan().run(6)
    bench.server.webhooks.append(webhook)
    bench.approve().run(3)
    assert bench.phase() == "Refused"
    assert bench.message() == f'Nothing was changed: {NO_DIGEST}, got "<redacted>".'
    assert "applied" not in bench.status()
    assert (bench.image(), len(bench.writes())) == ("web:2", 1)
    assert bench.metric("kubepulse_fixer_writes_total", kind="Deployment", result="refused") == 1


def test_an_operator_who_takes_a_namespace_off_the_list_stops_the_write() -> None:
    bench = Bench(namespaces=("shop", "other")).plan().run(6)
    bench.namespaces = ("other",)
    bench.restart().approve().run(3)
    assert_refused(bench, "nothing in the namespace shop may be changed")


def test_an_object_listed_by_name_can_be_changed_and_its_neighbour_cannot() -> None:
    def peer(name: str) -> dict[str, Any]:
        kind = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer"}
        selector = "has(node-role.kubernetes.io/master)"
        return {**kind, "metadata": {"name": name, "uid": f"uid-{name}"}, "spec": {"nodeSelector": selector}}

    def change(name: str, cid: str) -> dict[str, Any]:
        out = candidate(op("replace", "/spec/nodeSelector", "has(rr)"), cid=cid, action="accept_new_label")
        kind = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer"}
        return {**out, "target": {**kind, "name": name, "uid": f"uid-{name}"}}

    allow = ("crd.projectcalico.org/v1/BGPPeer//mine",)
    bench = Bench([peer("mine"), peer("other")], namespaces=(), allow=allow)
    bench.plan(change("mine", "A1"), change("other", "A2")).run(6)
    assert [c["result"] for c in bench.status()["checks"]] == ["pass", "fail"]
    assert "not on the list of objects" in bench.status()["checks"][1]["detail"]
    bench.approve().run(3)

    def selector(name: str) -> str:
        found = bench.server.get_object("crd.projectcalico.org", "bgppeers", name)
        assert found is not None
        return str(found["spec"]["nodeSelector"])

    assert (selector("mine"), selector("other")) == ("has(rr)", "has(node-role.kubernetes.io/master)")
    bench.judge("does_not_work").run(3)
    assert selector("mine") == "has(node-role.kubernetes.io/master)"


def test_a_kind_the_cluster_does_not_have_fails_the_check() -> None:
    target = {"apiVersion": "example.dev/v1", "kind": "Widget", "namespace": "shop", "name": "w", "uid": "u"}
    peer = {**target, "apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer"}
    allow = ("example.dev/v1/Widget/shop/w", "crd.projectcalico.org/v1/BGPPeer/shop/w")
    bench = Bench(allow=allow).plan(
        {**candidate(), "target": target}, {**candidate(cid="A2"), "target": peer}
    )
    details = [c["detail"] for c in bench.run(6).status()["checks"]]
    assert details == ["this cluster has no Widget of example.dev/v1", "a BGPPeer has no namespace"]


# ---------------------------------------------------------------- one at a time, and not too many


def two_deployments(max_per_hour: int = 4) -> Bench:
    bench = Bench([deployment(), deployment("api")], max_per_hour=max_per_hour)
    return bench.plan().plan(candidate(of="api"), name="fx-2").run(6)


def test_the_second_change_waits_for_the_end_of_the_first() -> None:
    bench = two_deployments().approve()
    bench.run(1).approve("fx-2").run(20)
    assert (bench.phase(), bench.phase("fx-2")) == ("Verifying", "Checked")
    bench.judge("works").run(5)
    assert (bench.phase(), bench.phase("fx-2")) == ("Done", "Verifying")


def test_an_approval_does_not_wait_longer_than_two_minutes() -> None:
    bench = two_deployments().approve()
    bench.run(1).approve("fx-2").run(125)
    assert bench.phase("fx-2") == "Refused"
    assert "because another change was still in progress" in bench.message("fx-2")
    assert bench.image("api") == "web:2"


def test_a_change_that_waits_for_a_person_does_not_hold_up_the_others() -> None:
    bench = two_deployments().approve().run(5).judge("partly_works").run(5).approve("fx-2").run(5)
    assert (bench.phase(), bench.phase("fx-2")) == ("Verifying", "Verifying")


def test_plans_are_checked_while_another_change_is_watched() -> None:
    bench = watched()
    bench.plan(candidate(op("replace", "/spec/replicas", 5)), name="fx-2").run(4)
    assert (bench.phase(), bench.phase("fx-2")) == ("Verifying", "Checked")


@pytest.mark.parametrize("restart", [False, True])
def test_the_limit_per_hour_counts_what_is_stored(restart: bool) -> None:
    bench = two_deployments(max_per_hour=1).approve().run(5).judge("does_not_work").run(5)
    assert bench.phase() == "Done"
    if restart:
        bench.restart()
    bench.approve("fx-2").run(5)
    assert bench.phase("fx-2") == "Refused"
    assert "the limit of changes in one hour (1) is reached" in bench.message("fx-2")
    bench.run(3600).plan(candidate(of="api"), name="fx-3").run(6).approve("fx-3").run(5)
    assert bench.phase("fx-3") == "Verifying"


def test_the_pace_five_seconds_when_idle_and_two_when_a_change_is_watched() -> None:
    def lists_in_a_minute(bench: Bench) -> int:
        before = len(bench.server.calls)
        bench.run(60)
        return sum(c.path.endswith("/remediationfixes") for c in bench.server.calls[before:])

    assert lists_in_a_minute(Bench().plan().run(6)) == 12
    assert lists_in_a_minute(watched()) == 30


# ---------------------------------------------------------------- previous_revision


def two_revisions() -> Bench:
    older = replica_set("web-aaa", "web:1", password="an older password")  # noqa: S106
    return Bench([deployment(), older, replica_set("web-bbb", "web:2")]).plan(previous_revision())


def test_a_deployment_goes_back_to_an_earlier_revision_and_forward_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    bench = watched(two_revisions())
    assert bench.status()["applied"]["undoRevision"] == {"replicaSet": "web-bbb", "uid": "uid-web-bbb"}
    assert "undoOperations" not in bench.status()["applied"]
    container = bench.target()["spec"]["template"]["spec"]["containers"][0]
    assert (container["image"], container["env"][0]["value"]) == ("web:1", "an older password")
    assert bench.target()["spec"]["template"]["metadata"]["labels"] == {"app": "web"}

    bench.judge("does_not_work").run(5)
    assert (bench.phase(), bench.status()["undo"]["result"]) == ("Done", "restored")
    assert bench.target()["spec"] == deployment()["spec"]

    said = json.dumps(bench.fix()) + caplog.text + bench.metrics.text().decode()
    assert PASSWORD not in said
    assert "an older password" not in said


def test_an_earlier_revision_without_a_right_of_the_current_one_fails_the_check() -> None:
    """The fixer sees both templates. The undo would have to give the right back, which the policy refuses."""
    current, newer = deployment(), replica_set("web-bbb", "web:2")
    for obj in (current, newer):
        obj["spec"]["template"]["spec"]["hostNetwork"] = True
    bench = Bench([current, replica_set("web-aaa", "web:1"), newer]).plan(previous_revision()).run(6)
    assert bench.phase() == "Refused"
    assert bench.status()["checks"][0]["detail"] == (
        "the change could not be undone, because the fixer may not give a pod template hostNetwork, hostPID, "
        "hostIPC or the host's user namespace (hostNetwork)"
    )
    assert bench.writes() == []


def test_no_template_value_gets_out_through_a_message(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    quoting = f'env[0]: Invalid value: "{PASSWORD}": bad, was "an older password", now {PASSWORD}'
    bench = two_revisions()
    bench.server.webhooks.append(denies(422, "Invalid", quoting))
    bench.run(6)
    assert bench.status()["checks"][0]["detail"] == (
        'env[0]: Invalid value: bad, was "<redacted>", now <redacted>'
    )
    said = json.dumps(bench.fix()) + caplog.text
    assert PASSWORD not in said
    assert "an older password" not in said


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda b: b.server.update(replica_set("web-aaa", "web:1"), event_type="DELETED"), "web-aaa"),
        (lambda b: b.server.edit("deployments", "web", op("replace", IMAGE, "web:3")), "another version"),
    ],
)
def test_a_revision_that_no_longer_fits_is_refused(change: Callable[[Bench], None], says: str) -> None:
    bench = two_revisions().run(6)
    change(bench)
    assert_refused(bench.approve().run(3), says)


def test_someone_rolls_out_a_new_version_while_the_old_one_is_watched() -> None:
    bench = watched(two_revisions())
    bench.server.edit("deployments", "web", op("replace", IMAGE, "web:3"), by="argocd-controller")
    bench.run(5)
    assert (bench.phase(), bench.image()) == ("Superseded", "web:3")
    assert bench.status()["undo"]["changedBy"]["manager"] == "argocd-controller"


def test_without_the_old_replicaset_the_undo_fails_and_says_so() -> None:
    bench = watched(two_revisions())
    bench.server.update(replica_set("web-bbb", "web:2"), event_type="DELETED")
    bench.judge("does_not_work").run(700)
    assert (bench.phase(), bench.image()) == ("UndoFailed", "web:1")
    assert "the ReplicaSet web-bbb is gone, and the old pod template with it" in bench.message()
    assert bench.status()["undo"]["remaining"] == [
        {"path": "/spec/template", "now": "ReplicaSet web-aaa", "before": "ReplicaSet web-bbb"}
    ]

"""The fixer proves that the admission policy `kubepulse-fixer-guard` is at work before it changes anything
(crds.md "RemediationFix", rule 3)."""

from __future__ import annotations

import logging

import pytest

from fixerfake import IMAGE, NAMESPACE, Bench, Call, denied_by, no, op
from kubepulse.service.kube import KubeApiError

NO_PROOF = {
    "there is no policy": None,
    "the permission is missing": no(403, "Forbidden", 'leases is forbidden: User "x" cannot create it'),
    "another policy refuses": denied_by("some-other-policy"),
    "a webhook refuses": no(403, "Forbidden", 'admission webhook "guard" denied the request: no'),
    "the API server is busy": no(429, "TooManyRequests", "try again later"),
    "a gateway quotes the policy": no(502, "BadGateway", denied_by("kubepulse-fixer-guard").message),
    "no answer": KubeApiError(0, "unreachable (ProtocolError)"),
}
unproven = pytest.mark.parametrize("answer", list(NO_PROOF.values()), ids=[k.replace(" ", "-") for k in NO_PROOF])


def approved(bench: Bench) -> Bench:
    bench.run(6)
    assert bench.phase() == "Checked"
    return bench.approve()


def kinds(calls: list[Call]) -> list[str]:
    """What the fixer sent, reads left out."""
    out = []
    for call in calls:
        if call.method != "GET":
            names = [("proof", call.proof), ("store", call.status), ("dry run", call.dry_run)]
            out.append(next((name for name, is_it in names if is_it), "write"))
    return out


def test_it_asks_when_it_starts_and_right_before_every_change_and_undo() -> None:
    bench = Bench().plan().run(6)
    assert kinds(bench.server.calls) == ["proof", "dry run", "store", "store"]
    before = len(bench.server.calls)
    bench.approve().run(3)
    assert bench.phase() == "Verifying"
    assert kinds(bench.server.calls[before:]) == ["dry run", "proof", "store", "write", "store"]
    before = len(bench.server.calls)
    bench.judge("does_not_work").run(3)
    assert bench.phase() == "Done"
    assert kinds(bench.server.calls[before:]) == ["store", "proof", "write", "store"]
    leases = {name for _, name in bench.server.collections["coordination.k8s.io", "leases"].objects}
    assert leases == set(), "the question creates nothing"


@unproven
def test_without_the_proof_a_plan_is_not_checked(answer: KubeApiError | None) -> None:
    """A dry run would pass that the policy refuses later."""
    bench = Bench().plan()
    there, bench.server.guard = bench.server.guard, answer
    bench.run(60)
    assert bench.phase() == "None"
    assert set(kinds(bench.server.calls)) == {"proof"}
    assert len(bench.server.calls) >= 20, "it asks again in every round"
    assert bench.fixer.unguarded
    bench.server.guard = there
    bench.run(6)
    assert (bench.phase(), bench.fixer.unguarded) == ("Checked", "")


@unproven
def test_without_the_proof_an_approved_change_is_not_made(answer: KubeApiError | None) -> None:
    bench = approved(Bench().plan())
    there, bench.server.guard = bench.server.guard, answer
    bench.run(60)
    assert (bench.phase(), bench.writes(), bench.image()) == ("Checked", [], "web:2")
    assert "applied" not in bench.status()
    bench.server.guard = there
    bench.run(5)
    assert (bench.phase(), bench.image()) == ("Verifying", "web:1"), "the policy is back within two minutes"


def test_an_approval_runs_out_while_the_proof_is_missing() -> None:
    bench = approved(Bench().plan())
    bench.server.guard = None
    bench.run(130)
    assert (bench.phase(), bench.writes()) == ("Refused", [])
    assert "more than 2 minutes old" in bench.message()


@unproven
def test_an_undo_is_tried_without_the_proof(answer: KubeApiError | None) -> None:
    """It only puts old values back, and nobody else would do it."""
    bench = approved(Bench().plan()).run(3)
    assert bench.image() == "web:1"
    bench.server.guard = answer
    bench.judge("does_not_work").run(5)
    assert (bench.phase(), bench.image()) == ("Done", "web:2")
    assert bench.fixer.unguarded


def test_a_change_that_is_watched_goes_on_without_the_proof() -> None:
    bench = approved(Bench().plan()).run(3).restart()
    bench.server.guard = None
    bench.run(5).judge("works").run(3)
    assert (bench.phase(), bench.image()) == ("Done", "web:1")


def test_a_new_pod_asks_for_itself() -> None:
    bench = approved(Bench().plan())
    bench.server.guard = None
    bench.restart().run(5)
    assert (bench.phase(), bench.writes()) == ("Checked", [])


def test_the_reason_is_for_the_probe_and_the_log_names_the_code_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    bench = Bench().plan()
    bench.server.guard = no(403, "Forbidden", "leases is forbidden: a long story")
    bench.run(60)
    assert bench.fixer.unguarded == (
        "the admission policy kubepulse-fixer-guard is not proven to be at work: "
        "leases is forbidden: a long story"
    )
    assert "a long story" not in caplog.text
    assert caplog.text.count("not proven") == 1, "once, not in every round"
    bench.server.guard = None
    bench.run(5)
    assert bench.fixer.unguarded.endswith("a request passed that it must refuse")
    bench.server.guard = denied_by("kubepulse-fixer-guard")
    bench.run(5)
    assert "kubepulse-fixer-guard is at work" in caplog.text


def test_the_question_goes_to_its_own_namespace_only() -> None:
    bench = Bench().plan(name="fx-1").run(6)
    (proof,) = [call for call in bench.server.calls if call.proof]
    assert proof.path == f"/apis/coordination.k8s.io/v1/namespaces/{NAMESPACE}/leases"
    assert proof.body["metadata"] == {"name": "kubepulse-fixer-guard-check", "namespace": NAMESPACE}
    assert op("test", IMAGE, "web:2") not in proof.body.values()

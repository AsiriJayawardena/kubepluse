"""One fix from the request to its end: core's controller, the store and the real fixer (data-formats §11)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fixcore import APPLIED, V1, V2, Bench, bench, image, made, new_pods, refused
from fixerfake import no
from fixfixtures import edited, s5, s7, s14
from incidentfixtures import pod

REQUESTED = ("token", "fix.request")
APPROVED = ("token", "fix.approve")
JUDGED = ("kubepulse-core", "fix.verdict")
TO_THE_PLAN = ["planning", "choosing", "checking", "awaiting_approval"]
TO_THE_CHANGE = [*TO_THE_PLAN, "applying", "verifying"]


CRASHING = {"ready": False, "waiting": ("CrashLoopBackOff", "back-off")}


# ---------------------------------------------------------------- the three ends


def test_a_fix_that_works(tmp_path: Path) -> None:
    b = made(tmp_path)
    assert image(b) == V1
    b.run(2)
    assert b.signals()["rollout_complete"] == "not_met"  # the controller has not seen the change yet
    b.deploy("s14-web", pods=new_pods())
    b.run(110)
    assert set(b.signals().values()) == {"met"}
    assert b.fix()["verification"]["verdict"] is None
    fix = b.run_until("fixed", at_most=30)
    assert (fix["verification"]["verdict"], fix["undo"]) == ("works", None)
    assert (b.phase(), image(b)) == ("Done", V1)
    assert b.states() == [*TO_THE_CHANGE, "fixed"]
    assert b.audit() == [REQUESTED, APPROVED, APPLIED, JUDGED]
    news = [e["state"] for kind, e in b.leader.published if kind == "fix.updated"]
    assert (news[0], news[-1]) == ("planning", "fixed")
    assert "verifying" in news
    assert {s["name"]: s["result"] for s in fix["verification"]["signals"]} == b.signals()


def test_a_fix_that_makes_it_worse_is_undone_at_once(tmp_path: Path) -> None:
    b = made(tmp_path)
    began = b.clock.seconds
    b.deploy("s14-web", new=1, ready=2, pods=new_pods(1, **CRASHING))
    fix = b.run_until("undone")
    assert b.clock.seconds - began < 30
    assert fix["verification"]["verdict"] == "does_not_work"
    assert "again-0: CrashLoopBackOff" in fix["verification"]["detail"]
    assert (fix["undo"]["reason"], fix["undo"]["result"]) == ("does_not_work", "restored")
    assert (b.phase(), image(b)) == ("Done", V2)
    assert b.states() == [*TO_THE_CHANGE, "undoing", "undone"]
    assert b.audit()[-2:] == [JUDGED, ("kubepulse-fixer", "fix.undo")]


def test_a_fix_that_never_gets_ready_is_undone_when_the_time_is_over(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", new=1, ready=3, total=4)
    b.run(560, every=10)
    assert b.fix()["state"] == "verifying"
    fix = b.run_until("undone", at_most=60)
    assert fix["verification"]["verdict"] == "does_not_work"
    assert fix["undo"]["reason"] == "does_not_work"  # core was faster than the fixer's own clock
    assert fix["verification"]["detail"].startswith("The time is over. Only 1 of 3 pods")


# ---------------------------------------------------------------- better, but not good


def half_ready(tmp_path: Path) -> Bench:
    """One pod of three was ready before the change, and two are after it."""
    world = s14()
    world.objects[0]["status"] |= {"readyReplicas": 1, "availableReplicas": 1}
    b = bench(tmp_path, world, "s14")
    b.plan()
    b.approve()
    b.run_until("verifying", at_most=30)
    late = pod("late", uid="uid-late", phase="Pending", ready=False, running=False)
    b.deploy("s14-web", new=3, ready=2, pods=[*new_pods(2), late])
    b.run(560, every=10)
    b.run_until("partly_works", at_most=60)
    return b


def test_a_person_keeps_what_partly_works(tmp_path: Path) -> None:
    b = half_ready(tmp_path)
    assert b.states() == [*TO_THE_CHANGE, "partly_works"]
    assert (b.phase(), b.resource()["spec"]["verdict"]["result"]) == ("Verifying", "partly_works")
    b.run(900, every=10)  # it waits for a person as long as it takes
    assert (b.fix()["state"], image(b)) == ("partly_works", V1)
    b.do("keep")
    assert refused(lambda: b.do("keep")).problem_type == "wrong-state"
    assert refused(lambda: b.do("undo")).problem_type == "wrong-state"
    fix = b.run_until("fixed", at_most=10)
    assert fix["verification"]["verdict"] == "works"
    assert fix["verification"]["detail"].startswith("Kept by token. More pods work than before")
    assert b.resource()["spec"]["verdict"]["result"] == "works"
    assert b.audit()[-1] == ("token", "fix.keep")


def test_a_person_undoes_what_partly_works(tmp_path: Path) -> None:
    b = half_ready(tmp_path)
    b.do("undo")
    assert refused(lambda: b.do("undo")).problem_type == "wrong-state"
    assert refused(lambda: b.do("keep")).problem_type == "wrong-state"
    fix = b.run_until("undone", at_most=10)
    assert (fix["undo"]["reason"], fix["undo"]["requested_by"]) == ("requested", "token")
    assert (fix["verification"]["verdict"], image(b)) == ("partly_works", V2)
    assert b.audit()[-1] == ("token", "fix.undo")  # once: the fixer only did what was asked


# ---------------------------------------------------------------- a person steps in


def test_a_person_wants_the_old_values_back(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    b.do("undo")
    assert refused(lambda: b.do("undo")).problem_type == "wrong-state"
    fix = b.run_until("undone", at_most=10)
    assert (fix["undo"]["reason"], fix["verification"]["verdict"]) == ("requested", None)
    assert refused(lambda: b.do("undo")).problem_type == "wrong-state"
    assert ("kubepulse-core", "fix.verdict") not in b.audit()


def test_somebody_else_changes_the_same_field(tmp_path: Path) -> None:
    b = made(tmp_path)
    path = "/spec/template/spec/containers/0/image"
    b.server.edit("deployments", "s14-web", {"op": "replace", "path": path, "value": "web:3"})
    fix = b.run_until("superseded", at_most=30)
    assert image(b) == "web:3"
    assert fix["undo"] is None or fix["undo"]["result"] == "superseded"


def test_an_undo_that_fails_blocks_until_a_person_has_seen_it(tmp_path: Path) -> None:
    b = made(tmp_path)

    def stopped(call: Any, when: str) -> None:
        if when == "before" and call.write:
            raise no(422, "Invalid", 'admission webhook "policy" denied the request')

    b.server.hooks.append(stopped)
    b.do("undo")
    fix = b.run_until("undo_failed", at_most=1300, every=10)
    assert (b.phase(), image(b)) == ("UndoFailed", V1)
    assert fix["undo"]["command"].startswith("kubectl patch deployment.apps/s14-web -n s14 --type=json -p")
    assert b.leader.controller.counts() == {"waiting": 0, "watching": 0, "undo_failed": 1}

    first = b.fix_id
    blocked = refused(b.ask)
    assert (blocked.problem_type, blocked.extra["unacknowledged_fix_id"]) == ("fix-paused", first)
    assert refused(lambda: b.do("acknowledge", stated_name="  ")).status == 422
    seen = b.do("acknowledge", stated_name=" Ada ")
    assert seen["undo"]["acknowledged"] == {"by": "token", "stated_name": "Ada", "at": b.clock.text()}
    assert refused(lambda: b.do("acknowledge", stated_name="Ada")).problem_type == "wrong-state"
    assert b.audit()[-1] == ("token", "fix.acknowledge")
    b.run(10)
    assert b.fix()["undo"]["acknowledged"]["stated_name"] == "Ada"  # the rounds keep it

    # The person has removed the policy and asks again.
    b.server.hooks.clear()
    again = b.do("undo")
    assert again["undo"]["acknowledged"] is None
    fix = b.run_until("undone", at_most=30)
    assert image(b) == V2
    assert b.states()[-4:] == ["undoing", "undo_failed", "undoing", "undone"]
    assert b.resource()["spec"]["undoRequest"]["count"] == 2


# ---------------------------------------------------------------- core is not there


def test_core_dies_while_it_watches(tmp_path: Path) -> None:
    """Nobody confirms the change, so the fixer undoes it, and the next core reads that in the resource."""
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    b.run(700, core=False, every=5)
    assert (b.phase(), image(b)) == ("Done", V2)
    assert b.fix()["state"] == "verifying"
    b.restart_core()
    fix = b.run_until("undone", at_most=10)
    assert (fix["undo"]["reason"], fix["verification"]["verdict"]) == ("no_verdict", None)
    assert b.states() == [*TO_THE_CHANGE, "undoing", "undone"]
    assert ("kubepulse-fixer", "fix.undo") in b.audit()


def test_a_new_core_goes_on_with_the_watch(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    b.run(100)
    since = {s["since"] for s in b.fix()["verification"]["signals"]}
    b.restart_core()
    b.run(100)
    assert b.fix()["state"] == "verifying"  # the old core's 100 seconds do not count
    assert min(s["since"] for s in b.fix()["verification"]["signals"]) > max(since)
    b.run_until("fixed", at_most=40)


def test_the_signals_are_missing_while_core_does_not_see_the_cluster(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.deploy("s14-web", pods=new_pods())
    b.run(60)
    b.leader.behind = True
    b.run(60)
    assert set(b.signals().values()) == {"missing"}
    b.leader.behind = False
    b.run(100)
    assert b.fix()["state"] == "verifying"
    b.run_until("fixed", at_most=40)


def test_a_change_that_nobody_can_see_is_undone(tmp_path: Path) -> None:
    b = made(tmp_path)
    b.leader.behind = True
    fix = b.run_until("undone", every=5)
    assert (fix["verification"]["verdict"], fix["undo"]["reason"]) == ("cannot_tell", "cannot_tell")


def test_a_change_that_did_not_work_is_not_offered_again(tmp_path: Path) -> None:
    """A person asks again right after the undo: the killed pods are gone, no new one has been killed."""
    b = bench(tmp_path, s7(), "s7", actions=["raise_memory_limit"])
    b.plan()
    b.approve()
    b.run_until("verifying", at_most=30)
    killed = {"ready": False, "last": ("OOMKilled", 137, b.clock.text())}
    again = pod("s7-mem-2", namespace="s7", owner="s7-mem", uid="uid-2", **killed)
    b.deploy("s7-mem", new=1, ready=0, pods=[again])
    first = b.run_until("undone")
    assert first["undo"]["reason"] == "does_not_work"
    b.deploy("s7-mem", new=1, ready=0, pods=[])
    second = b.plan()
    path = "/spec/template/spec/containers/0/resources/limits/memory"
    offered = sorted(e["after"] for c in second["candidates"] for e in c["diff"] if e["path"] == path)
    assert offered == ["1024Mi", "256Mi", "512Mi"]
    (tried,) = [d for d in second["dropped"] if "undid it" in d["reason"]]
    assert "to 128Mi" in tried["title"]
    b.do("reject", reason="")
    b.clock.seconds += 86400  # a day later the cluster may have changed
    assert any("to 128Mi" in c["title"] for c in b.plan()["candidates"])


# ---------------------------------------------------------------- other changes


def test_more_memory(tmp_path: Path) -> None:
    b = bench(tmp_path, s7(), "s7", actions=["raise_memory_limit"])
    fix = b.plan()
    assert {c["action"] for c in fix["candidates"] if c["approvable"]} == {"raise_memory_limit"}
    b.approve()
    b.run_until("verifying", at_most=30)
    b.run(2)
    assert b.signals()["rollout_complete"] == "not_met"
    b.deploy("s7-mem", new=1, ready=1, pods=[pod("s7-mem-2", namespace="s7", owner="s7-mem", uid="uid-2")])
    b.run(290, every=10)
    assert b.fix()["state"] == "verifying"  # 300 seconds: the app has to run into its limit first
    b.run_until("fixed", at_most=60)
    assert b.signals()["new_pods_scheduled"] == "met"


READY = {"conditions": [{"type": "Ready", "status": "True"}]}


def report(name: str, b: Bench, dns: float) -> dict[str, Any]:
    return {
        "apiVersion": "kubepulse.example.io/v1alpha1",
        "kind": "NodeReport",
        "metadata": {"name": name},
        "status": {"reportedAt": b.clock.text(), "probes": {"dnsSuccess": dns, "crossNodeSuccess": 1.0}},
    }


COREDNS = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "kube-system", "name": "coredns"}


def test_cluster_dns(tmp_path: Path) -> None:
    b = bench(tmp_path, s5(), objects=[COREDNS])
    b.server.update(edited(b.get("nodes", "worker"), lambda n: n["status"].update(READY)))
    b.server.add(report("worker", b, 0.0))
    dns = pod("coredns-1", namespace="kube-system", owner="coredns", node="worker")
    dns["metadata"]["labels"] = {"k8s-app": "kube-dns"}
    b.server.add(dns)
    b.plan()
    b.approve()
    b.run_until("verifying", at_most=30)
    b.run(12)
    assert b.signals() == {"dns": "not_met", "dns_pods": "met"}
    b.server.update(report("worker", b, 1.0))
    b.run(20)
    assert b.signals()["dns"] == "met"
    b.run(80)
    assert b.signals()["dns"] == "missing"  # the agent went silent, and its last word is too old
    for _ in range(9):
        b.server.update(report("worker", b, 1.0))
        b.run(20)
    assert b.fix()["state"] == "fixed"


def test_the_change_of_a_configmap_is_undone_when_dns_gets_worse(tmp_path: Path) -> None:
    b = bench(tmp_path, s5(), objects=[COREDNS])
    dns = pod("coredns-1", namespace="kube-system", owner="coredns", node="worker")
    dns["metadata"]["labels"] = {"k8s-app": "kube-dns"}
    b.server.add(dns)
    b.plan()
    b.approve()
    b.run_until("verifying", at_most=30)

    def fail(p: dict[str, Any]) -> None:
        p["status"]["conditions"] = [{"type": "Ready", "status": "False"}]

    b.server.update(edited(b.get("pods", "coredns-1"), fail))
    fix = b.run_until("undone", at_most=40)
    assert "coredns-1" in fix["verification"]["detail"]

"""The four changes that remove a risk before an upgrade, from the finding to the verdict: the real analyzer
says whether the finding is gone, on what core's cache shows after the change."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from fixcore import Bench
from fixfixtures import s1, with_uids
from upgradefixtures import Case, s3, s6, s11

READY = {"conditions": [{"type": "Ready", "status": "True"}]}


def bench(tmp_path: Path, case: Case, *namespaces: str, **options: Any) -> Bench:
    case = with_uids(case)
    objects = [dict(o) for o in case.snapshot.objects]
    for obj in objects:
        if obj["kind"] == "Node":
            obj["status"] = {**(obj.get("status") or {}), **READY}
    return Bench(tmp_path, objects, namespaces=list(namespaces), **options).add_finding(case)


def approved(b: Bench, action: str) -> Bench:
    fix = b.plan()
    [chosen] = [c for c in fix["candidates"] if c["action"] == action]
    assert chosen["approvable"], chosen["not_approvable_reason"]
    b.approve(chosen["id"])
    b.run_until("verifying", at_most=30)
    b.run(2)
    return b


def settle(b: Bench, plural: str, name: str, status: dict[str, Any]) -> None:
    """The controller of an object has seen its newest version."""
    obj = b.get(plural, name)
    seen = {"observedGeneration": obj["metadata"]["generation"]}
    b.server.update({**obj, "status": {**(obj.get("status") or {}), **seen, **status}})


# ---------------------------------------------------------------- S1: a selector on the old label

PEER = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "name": "peer-with-route-reflectors"}
NODES = ("cp-1", "worker-1", "worker-2", "worker-3")


def reports(b: Bench, **ratios: float) -> None:
    for node in NODES:
        probes = {"crossNodeSuccess": ratios.get(node.replace("-", "_"), 1.0), "dnsSuccess": 1.0}
        b.server.add(
            {
                "apiVersion": "kubepulse.example.io/v1alpha1",
                "kind": "NodeReport",
                "metadata": {"name": node},
                "status": {"reportedAt": b.clock.text(), "probes": probes},
            }
        )


def test_the_selector_accepts_the_new_label(tmp_path: Path) -> None:
    b = bench(tmp_path, s1(), objects=[PEER])
    reports(b)
    approved(b, "accept_new_label")
    assert set(b.signals()) == {"finding_gone", "same_nodes", "cross_node", "cross_node_kept"}
    for _ in range(9):
        assert b.fix()["state"] == "verifying"
        reports(b)
        b.run(20)
    fix = b.run_until("fixed", at_most=20)
    signals = {s["name"]: s for s in fix["verification"]["signals"]}
    assert (signals["same_nodes"]["before"], signals["same_nodes"]["value"]) == ("4 nodes", "4 nodes")
    assert signals["cross_node"]["value"] == "100% on cp-1"


def test_a_node_that_is_cut_off_ends_the_wait(tmp_path: Path) -> None:
    b = bench(tmp_path, s1(), objects=[PEER])
    reports(b)
    approved(b, "accept_new_label")
    reports(b, worker_2=0.3)
    began = b.clock.seconds
    fix = b.run_until("undone", at_most=100)
    assert 45 <= b.clock.seconds - began <= 70  # one bad round of probes proves nothing
    assert "worker-2: 100% to 30%" in fix["verification"]["detail"]
    selector = b.get("bgppeers", PEER["name"])["spec"]["peerSelector"]
    assert selector == "has(node-role.kubernetes.io/master)"


def test_without_node_reports_nobody_can_tell(tmp_path: Path) -> None:
    fix = approved(bench(tmp_path, s1(), objects=[PEER]), "accept_new_label").run_until("undone", every=10)
    assert fix["verification"]["verdict"] == "cannot_tell"
    assert (
        "There is no fresh report from cp-1, worker-1, worker-2 and 1 more." in fix["verification"]["detail"]
    )


def test_a_report_from_the_future_does_not_count(tmp_path: Path) -> None:
    """The clock of a node is five minutes ahead, and its agent has stopped."""
    b = bench(tmp_path, s1(), objects=[PEER])
    b.clock.seconds += 300
    reports(b)
    b.clock.seconds -= 300
    approved(b, "accept_new_label")
    assert b.signals()["cross_node"] == "missing"


# ---------------------------------------------------------------- S11: a new taint


def test_the_daemonset_tolerates_the_new_taint(tmp_path: Path) -> None:
    b = approved(bench(tmp_path, s11(), "s11"), "add_toleration")
    assert b.signals()["finding_gone"] == "met"
    assert b.signals()["rollout_complete"] == "not_met"
    counts = {
        "desiredNumberScheduled": 3,
        "updatedNumberScheduled": 3,
        "numberReady": 3,
        "numberAvailable": 3,
    }
    settle(b, "daemonsets", "s11-agent", counts)
    b.run(50)
    assert b.fix()["state"] == "verifying"
    b.run_until("fixed", at_most=30)


# ---------------------------------------------------------------- S3: one copy of a webhook


def test_a_second_copy_of_the_webhook(tmp_path: Path) -> None:
    b = approved(bench(tmp_path, s3(), "s3-webhook"), "scale_out")
    assert b.signals() == {"finding_gone": "not_met", "rollout_complete": "not_met"}
    [first] = [
        o for (space, _), o in b.server.collections[("", "pods")].objects.items() if space == "s3-webhook"
    ]
    second = copy.deepcopy(first)
    second["metadata"] |= {"name": "s3-webhook-2", "uid": "uid-second"}
    counts = {"replicas": 2, "updatedReplicas": 2, "readyReplicas": 2, "availableReplicas": 2}
    settle(b, "deployments", "s3-webhook", counts)
    b.server.add(second)
    b.run(20)
    assert b.signals() == {"finding_gone": "not_met", "rollout_complete": "met"}  # both on one node
    second["spec"]["nodeName"] = next(n for n in ("s3-worker", "w-2") if n != first["spec"]["nodeName"])
    b.server.update(second)
    b.run(50)
    assert b.fix()["state"] == "verifying"
    b.run_until("fixed", at_most=30)


# ---------------------------------------------------------------- S6: a budget that blocks every drain


def test_the_budget_lets_a_drain_through(tmp_path: Path) -> None:
    b = approved(bench(tmp_path, s6(), "s6"), "relax_pdb")
    assert b.signals() == {"finding_gone": "not_met", "disruption_allowed": "not_met"}
    settle(b, "poddisruptionbudgets", "s6-critical", {"disruptionsAllowed": 1})
    fix = b.run_until("fixed", at_most=20)
    assert fix["verification"]["detail"] == "Every signal is good."


def test_a_budget_that_still_blocks_is_undone(tmp_path: Path) -> None:
    b = approved(bench(tmp_path, s6(), "s6"), "relax_pdb")
    settle(b, "poddisruptionbudgets", "s6-critical", {"disruptionsAllowed": 0})
    b.run_until("undone", at_most=150)
    assert b.get("poddisruptionbudgets", "s6-critical")["spec"]["minAvailable"] == 1


# ---------------------------------------------------------------- the finding itself


def test_a_finding_that_is_resolved_needs_no_fix(tmp_path: Path) -> None:
    b = bench(tmp_path, s6(), "s6")
    b.store.sync_runtime_findings(str(b.store.get_finding(b.trigger[1])["kb_id"]), [])  # type: ignore[index]
    b.ask()
    fix = b.run_until("no_action", at_most=10)
    assert fix["timeline"][-1]["text"] == "The finding is resolved, so there is nothing to fix."
    assert fix["plan_hash"] is None


def test_an_entry_that_is_gone_leaves_the_question_open(tmp_path: Path) -> None:
    """The knowledge base was replaced while the change was watched."""
    b = approved(bench(tmp_path, s11(), "s11"), "add_toleration")
    b.entries.clear()
    b.run(20)
    assert b.signals()["finding_gone"] == "missing"

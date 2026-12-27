"""The actions for findings (data-formats §11): for each one a case where it is offered, and cases where it
is not. The table has one action for each check kind, so a second candidate can only come from a second
object: two backends of one webhook."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from fixfixtures import plan_case, s1, with_uids
from kubepulse.fixes.model import Candidate, Plan
from kubepulse.prechange.analyzer import analyze
from upgradefixtures import (
    NEW_TOLERATION,
    OLD_TOLERATION,
    Case,
    case,
    pdb_entry,
    ready_pod,
    replica_set,
    s3,
    s3_objects,
    s6,
    s6_objects,
    s11_entry,
    s11_objects,
    webhook_entry,
)

from conftest import CONTROL_PLANE, MASTER, cp_node, k8s_node, make_entry, snapshot_of, workload

SPEC = "/spec/template/spec"
AFFINITY = "requiredDuringSchedulingIgnoredDuringExecution"


def only(plan: Plan) -> Candidate:
    (candidate,) = plan.candidates
    assert plan.dropped == ()
    return candidate


def refused(plan: Plan) -> str:
    assert plan.candidates == ()
    (reason,) = [d.reason for d in plan.dropped]
    return reason


# ---------------------------------------------------------------- accept_new_label


def label_entry(replacement: str | None = CONTROL_PLANE) -> Any:
    params = {"label_key": MASTER, "nodes_losing_label": MASTER}
    if replacement:
        params["replacement_label_key"] = replacement
    return make_entry("k8s-1.24-label", "selector_depends_on_label", params)


def label_case(obj: dict[str, Any], entry: Any = None, number: int = 0) -> Case:
    """The finding about `obj`; the one with this number when there are more."""
    snapshot = snapshot_of([cp_node(taint_master=False), k8s_node("worker"), obj])
    entry = entry or label_entry()
    findings = analyze(snapshot, [entry], target="1.24").to_dict()["findings"]
    return with_uids(Case(snapshot, entry, findings[number]))


def test_a_selector_accepts_both_labels() -> None:
    candidate = only(plan_case(with_uids(s1())))
    old = f"has({MASTER})"
    assert candidate.operations == (
        {"op": "test", "path": "/spec/peerSelector", "value": old},
        {"op": "replace", "path": "/spec/peerSelector", "value": f"{old} || has({CONTROL_PLANE})"},
    )
    assert "selects the same" in candidate.effect.detail
    assert not candidate.restarts_pods


def test_the_node_selector_of_a_pod_moves_to_node_affinity() -> None:
    """`nodeSelector` cannot say "or". What else it asks for stays where it is."""
    chosen = {MASTER: "", "kubernetes.io/hostname": "cp-1"}
    candidate = only(plan_case(label_case(workload("Deployment", "web", {"nodeSelector": chosen}))))
    terms = [
        {"matchExpressions": [{"key": key, "operator": "In", "values": [""]}]}
        for key in (MASTER, CONTROL_PLANE)
    ]
    assert candidate.operations == (
        {"op": "test", "path": f"{SPEC}/nodeSelector/node-role.kubernetes.io~1master", "value": ""},
        {"op": "remove", "path": f"{SPEC}/nodeSelector/node-role.kubernetes.io~1master"},
        {"op": "test", "path": f"{SPEC}/affinity"},
        {
            "op": "add",
            "path": f"{SPEC}/affinity",
            "value": {"nodeAffinity": {AFFINITY: {"nodeSelectorTerms": terms}}},
        },
    )
    assert (candidate.effect.result, candidate.restarts_pods) == ("pass", True)
    alone = only(plan_case(label_case(workload("DaemonSet", "agent", {"nodeSelector": {MASTER: ""}}))))
    assert alone.operations is not None
    assert alone.operations[1] == {"op": "remove", "path": f"{SPEC}/nodeSelector"}


def test_an_affinity_keeps_its_other_conditions() -> None:
    zone = {"key": "kubernetes.io/hostname", "operator": "In", "values": ["cp-1", "worker"]}
    master = {"key": MASTER, "operator": "Exists"}
    affinity = {"nodeAffinity": {AFFINITY: {"nodeSelectorTerms": [{"matchExpressions": [zone, master]}]}}}
    candidate = only(plan_case(label_case(workload("StatefulSet", "db", {"affinity": affinity}))))
    assert candidate.operations is not None
    assert candidate.operations[-1]["value"] == [
        {"matchExpressions": [zone, master]},
        {"matchExpressions": [zone, {"key": CONTROL_PLANE, "operator": "Exists"}]},
    ]


def test_a_label_in_both_places_needs_one_change() -> None:
    """The analyzer reports nodeSelector and affinity separately, and each finding gets the same change:
    one of them alone would leave the pods without a node."""
    terms = [{"matchExpressions": [{"key": MASTER, "operator": "Exists"}]}]
    pod = {
        "affinity": {"nodeAffinity": {AFFINITY: {"nodeSelectorTerms": terms}}},
        "nodeSelector": {MASTER: ""},
    }
    db = workload("StatefulSet", "db", pod)
    first, second = (only(plan_case(label_case(db, number=n))) for n in (0, 1))
    assert first.operations == second.operations
    assert first.effect.result == second.effect.result == "pass"


def test_a_list_of_selectors_gets_another_alternative() -> None:
    advertisement = {
        "apiVersion": "metallb.io/v1beta1",
        "kind": "L2Advertisement",
        "metadata": {"name": "lan", "namespace": "metallb-system"},
        "spec": {"nodeSelectors": [{"matchLabels": {MASTER: ""}}]},
    }
    candidate = only(plan_case(label_case(advertisement)))
    assert candidate.operations is not None
    assert candidate.operations[-1]["value"] == [
        {"matchLabels": {MASTER: ""}},
        {"matchLabels": {CONTROL_PLANE: ""}},
    ]


def test_a_selector_without_or_and_a_label_without_a_successor_get_no_fix() -> None:
    policy = {
        "apiVersion": "cilium.io/v2alpha1",
        "kind": "CiliumL2AnnouncementPolicy",
        "metadata": {"name": "lan"},
        "spec": {"nodeSelector": {"matchLabels": {MASTER: ""}}},
    }
    assert "cannot say" in refused(plan_case(label_case(policy)))
    web = workload("Deployment", "web", {"nodeSelector": {MASTER: ""}})
    reason = refused(plan_case(label_case(web, label_entry(replacement=None))))
    assert reason == "no label is known to replace it"


# ---------------------------------------------------------------- add_toleration


def taint_case(objects: list[dict[str, Any]], entry: Any = None) -> Case:
    made = case(objects, entry or s11_entry(), current="1.23", target="1.24", name="s11-agent")
    return with_uids(made)


def test_the_new_taint_is_tolerated_too() -> None:
    candidate = only(plan_case(taint_case(s11_objects())))
    assert candidate.operations == (
        {"op": "test", "path": f"{SPEC}/tolerations", "value": [OLD_TOLERATION]},
        {"op": "add", "path": f"{SPEC}/tolerations/-", "value": NEW_TOLERATION},
    )
    assert "runs on the same 3 nodes" in candidate.effect.detail


def test_a_first_toleration_and_a_taint_with_a_value() -> None:
    entry = make_entry(
        "k8s-1.24-taint",
        "toleration_missing_for_taint",
        {
            "taint": {"key": "example.com/pool", "value": "infra", "effect": "NoExecute"},
            "nodes_gaining_taint": "kubernetes.io/hostname=worker",
        },
    )
    objects = s11_objects()
    del objects[-1]["spec"]["template"]["spec"]["tolerations"]
    candidate = only(plan_case(taint_case(objects, entry)))
    toleration = {"key": "example.com/pool", "operator": "Equal", "value": "infra", "effect": "NoExecute"}
    assert candidate.operations == (
        {"op": "test", "path": f"{SPEC}/tolerations"},
        {"op": "add", "path": f"{SPEC}/tolerations", "value": [toleration]},
    )


# ---------------------------------------------------------------- scale_out


def autoscaler(name: str) -> dict[str, Any]:
    return {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": {"name": name, "namespace": "s3-webhook"},
        "spec": {
            "minReplicas": 1,
            "maxReplicas": 3,
            "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "s3-webhook"},
        },
    }


def test_the_backend_of_a_strict_webhook_gets_a_second_copy() -> None:
    candidate = only(plan_case(with_uids(s3())))
    assert candidate.operations == (
        {"op": "test", "path": "/spec/replicas", "value": 1},
        {"op": "replace", "path": "/spec/replicas", "value": 2},
    )
    assert candidate.title == "Run 2 copies of Deployment s3-webhook/s3-webhook instead of 1"
    assert (candidate.undo_summary, candidate.restarts_pods) == ("Goes back to 1 copy", False)


def test_no_second_copy_where_it_cannot_help() -> None:
    assert "autoscaler" in refused(plan_case(with_uids(s3([autoscaler("s3-webhook")])))).lower()
    pinned = with_uids(s3())
    deployment = pinned.snapshot.by_key["apps/Deployment/s3-webhook/s3-webhook"]
    deployment["spec"]["template"]["spec"]["nodeSelector"] = {"kubernetes.io/hostname": "worker"}
    assert "can run on worker only" in refused(plan_case(pinned))
    twice = with_uids(s3())
    twice.snapshot.by_key["apps/Deployment/s3-webhook/s3-webhook"]["spec"]["replicas"] = 3
    assert refused(plan_case(twice)) == "it already asks for 3 copies"


def test_a_daemon_set_has_no_number_of_copies() -> None:
    objects = [o for o in s3_objects() if o["kind"] not in ("Deployment", "ReplicaSet")]
    pod = next(o for o in objects if o["kind"] == "Pod")
    pod["metadata"]["ownerReferences"][0].update(kind="DaemonSet", name="s3-webhook")
    agent = workload("DaemonSet", "s3-webhook", {}, namespace="s3-webhook")
    made = case([*objects, agent], webhook_entry(), current="1.31", target="1.32", name="s3-fail-closed")
    assert refused(plan_case(with_uids(made))) == "nothing sets how many copies of it run"


def test_a_backend_without_a_pod_is_found_by_its_labels() -> None:
    objects = [o for o in s3_objects() if o["kind"] != "Pod"]
    made = case(objects, webhook_entry(), current="1.31", target="1.32", name="s3-fail-closed")
    candidate = only(plan_case(with_uids(made)))
    assert candidate.title.startswith("Run 2 copies of Deployment s3-webhook/s3-webhook")
    assert "no pod of the Deployment s3-webhook/s3-webhook is ready" in candidate.effect.detail


def test_two_backends_of_one_webhook_compete() -> None:
    """The Service picks the pods of two Deployments, and one of them is being removed."""
    objects = s3_objects()
    second = copy.deepcopy(next(o for o in objects if o["kind"] == "Deployment"))
    second["metadata"]["name"] = "s3-webhook-next"
    labels = second["spec"]["template"]["metadata"]["labels"]
    pod = ready_pod("next-1", "s3-webhook", "worker", labels, ("ReplicaSet", "s3-webhook-next-1"))
    sets = replica_set("s3-webhook-next-1", "s3-webhook", "s3-webhook-next")
    made = case(
        [*objects, second, sets, pod], webhook_entry(), current="1.31", target="1.32", name="s3-fail-closed"
    )
    plan = plan_case(with_uids(made))
    assert sorted(c.target.name for c in plan.candidates) == ["s3-webhook", "s3-webhook-next"]


# ---------------------------------------------------------------- relax_pdb


def test_a_budget_gives_up_one_pod_at_a_time() -> None:
    candidate = only(plan_case(with_uids(s6())))
    assert candidate.operations == (
        {"op": "test", "path": "/spec/minAvailable", "value": 1},
        {"op": "remove", "path": "/spec/minAvailable"},
        {"op": "test", "path": "/spec/maxUnavailable"},
        {"op": "add", "path": "/spec/maxUnavailable", "value": 1},
    )
    assert (candidate.hold_s, candidate.wait_s, candidate.undo_summary) == (
        0,
        120,
        "Puts minAvailable: 1 back",
    )
    (flag,) = candidate.unsafe
    assert (flag.category, flag.borderline) == ("removes_availability_protection", True)


@pytest.mark.parametrize("value", [0, "0%"])
def test_a_budget_that_allows_nothing_allows_one(value: Any) -> None:
    objects = s6_objects(pinned=False, replicas=2)
    objects[-1]["spec"] = {"maxUnavailable": value, "selector": objects[-1]["spec"]["selector"]}
    made = case(objects, pdb_entry(), current="1.31", target="1.32", name="s6-critical")
    candidate = only(plan_case(with_uids(made)))
    assert candidate.operations == (
        {"op": "test", "path": "/spec/maxUnavailable", "value": value},
        {"op": "replace", "path": "/spec/maxUnavailable", "value": 1},
    )


def test_a_budget_over_two_workloads_is_not_changed() -> None:
    objects = s6_objects(pinned=False)
    labels = objects[-1]["spec"]["selector"]["matchLabels"]
    other = workload("StatefulSet", "s6-store", {}, namespace="s6")
    pod = ready_pod("s6-store-0", "s6", "worker2", labels, ("StatefulSet", "s6-store"))
    objects[-1]["spec"]["minAvailable"] = 2
    made = case([*objects, other, pod], pdb_entry(), current="1.31", target="1.32", name="s6-critical")
    assert refused(plan_case(with_uids(made))) == (
        "it covers the pods of 2 workloads: Deployment s6/s6-critical, StatefulSet s6/s6-store"
    )


def test_a_change_that_would_not_help_is_dropped_with_the_reason() -> None:
    """Both pods can run on one node only, so a budget of one still stops its drain."""
    reason = refused(plan_case(with_uids(s6(pinned=True, replicas=2))))
    assert reason.startswith(
        "the risk would still be there: the budget allows 1 disruption, but 2 of its pods"
    )

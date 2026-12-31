"""Would this change work? The `effect` step (data-formats §6, ADR-0010): every rule, on the clusters of
S1, S2, S3, S6 and S11, and on answers that small models gave in the development check of 2026-12-26.

"live" marks a patch a model really wrote. Each of them was called valid before this step existed.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import random
from typing import Any

import pytest

from incidentfixtures import reduced
from kubepulse.remediation import effect as effect_module
from kubepulse.remediation.effect import (
    Effect,
    apply_to_snapshot,
    check_finding,
    check_incident,
    current_object,
    quantity,
)
from kubepulse.remediation.gitops.jsonpatch import PatchError
from kubepulse.remediation.unsafe import check_unsafe
from kubepulse.remediation.validate import body_problem
from upgradefixtures import (
    NEW_TOLERATION,
    OLD_TOLERATION,
    S2_CRONJOB,
    S2_PSP,
    S3_BACKEND,
    S3_TARGET,
    S3_WEBHOOK,
    S6_TARGET,
    S6_WORKLOAD,
    S11_TARGET,
    Case,
    case,
    owned,
    pdb_entry,
    ready_pod,
    s2_cronjob,
    s2_cronjob_object,
    s2_psp,
    s2_psp_object,
    s3,
    s6,
    s6_objects,
    s11,
    s11_entry,
    s11_objects,
)

from conftest import CONTROL_PLANE, MASTER, k8s_node, workload
from remediationfixtures import S1_TARGET, s1_entry, s1_finding, s1_snapshot

EITHER_LABEL = f"has({MASTER}) || has({CONTROL_PLANE})"
TOLERATIONS = "/spec/template/spec/tolerations"


def s1(extra: list[dict[str, Any]] | None = None) -> Case:
    return Case(s1_snapshot(extra), s1_entry(), s1_finding())


def changed(on: Case, objects: list[dict[str, Any]]) -> Case:
    """The same finding, asked about a cluster that looks a little different now."""
    return Case(dataclasses.replace(on.snapshot, objects=tuple(objects)), on.entry, on.finding)


def patch(target: dict[str, Any], body: Any, fmt: str | None = None) -> dict[str, Any]:
    fmt = fmt or ("json-patch" if isinstance(body, list) else "strategic-merge")
    return {"format": fmt, "target": dict(target), "body": copy.deepcopy(body)}


def ask(on: Case, target: dict[str, Any], body: Any, fmt: str | None = None) -> Effect:
    before = json.dumps(on.snapshot.objects, sort_keys=True)
    result = check_finding(on.finding, on.entry, on.snapshot, patch(target, body, fmt))
    assert json.dumps(on.snapshot.objects, sort_keys=True) == before, "the snapshot is never changed"
    assert "\n" not in result.detail
    assert not result.detail.endswith(".")
    return result


def replace(path: str, value: Any) -> list[dict[str, Any]]:
    return [{"op": "replace", "path": path, "value": value}]


def template(spec: dict[str, Any]) -> dict[str, Any]:
    return {"spec": {"template": {"spec": spec}}}


# ================================================================ the nine rows of the summary table


@pytest.mark.parametrize(
    ("on", "target", "body", "result", "says"),
    [
        pytest.param(
            s1, S1_TARGET, replace("/spec/peerSelector", EITHER_LABEL), "pass", "same 1 node", id="S1-1"
        ),
        pytest.param(
            s1,
            S1_TARGET,
            replace("/spec/peerSelector", f'{CONTROL_PLANE} == "true"'),
            "fail",
            "selects no node",
            id="S1-2",
        ),
        pytest.param(
            s1,
            S1_TARGET,
            replace("/spec/peerSelector", "has(kubernetes.io/os)"),
            "fail",
            "also selects worker-1",
            id="S1-3",
        ),
        pytest.param(
            s1,
            S1_TARGET,
            replace("/spec/peerSelector", f"has({MASTER})"),
            "fail",
            "changes nothing",
            id="S1-4",
        ),
        pytest.param(
            s11,
            S11_TARGET,
            [{"op": "add", "path": f"{TOLERATIONS}/-", "value": NEW_TOLERATION}],
            "pass",
            "runs on the same 3 nodes today and after the upgrade",
            id="S11-1",
        ),
        pytest.param(
            s11,
            S11_TARGET,
            [{"op": "add", "path": f"{TOLERATIONS}/-", "value": {"operator": "Exists"}}],
            "fail",
            "every taint",
            id="S11-2",
        ),
        pytest.param(
            s6,
            S6_TARGET,
            [
                {"op": "remove", "path": "/spec/minAvailable"},
                {"op": "add", "path": "/spec/maxUnavailable", "value": 1},
            ],
            "pass",
            "allows 1 disruption",
            id="S6",
        ),
        pytest.param(
            s3,
            S3_BACKEND,
            replace("/spec/replicas", 2),
            "pass",
            "if the new pod becomes ready on another node",
            id="S3-1",
        ),
        pytest.param(
            s3,
            S3_TARGET,
            replace("/webhooks/0/failurePolicy", "Ignore"),
            "pass",
            "no longer reports",
            id="S3-2",
        ),
    ],
)
def test_the_summary_table(on: Any, target: dict[str, Any], body: Any, result: str, says: str) -> None:
    got = ask(on(), target, body)
    assert got.result == result, got
    assert says in got.detail


# ================================================================ live answers


def test_live_7b_a_budget_that_blocks_even_harder() -> None:
    """Free text of 2026-12-26 on the cluster: "require two available pods" for one pod."""
    got = ask(s6(), S6_TARGET, {"spec": {"minAvailable": 2}})
    assert got.result == "fail"
    assert got.detail.startswith("the risk would still be there: ")
    assert "minAvailable 2 of 1 pods" in got.detail


def test_live_7b_a_budget_that_stays_as_it_is() -> None:
    got = ask(s6(), S6_TARGET, {"spec": {"minAvailable": 1}})
    assert got == Effect("fail", "the patch changes nothing: the PodDisruptionBudget already is like this")


def test_live_7b_the_right_selector_and_tolerations_pass() -> None:
    assert ask(s1(), S1_TARGET, {"spec": {"peerSelector": EITHER_LABEL}}).result == "pass"
    both = template({"tolerations": [OLD_TOLERATION, NEW_TOLERATION]})
    got = ask(s11(), S11_TARGET, both)
    assert got == Effect("pass", "runs on the same 3 nodes today and after the upgrade")


def test_live_7b_a_removed_policy_repeated_unchanged() -> None:
    got = ask(s2_psp(), S2_PSP, s2_psp_object(), "manifest")
    assert got.result == "fail"
    assert "serves no version of PodSecurityPolicy" in got.detail
    assert "1.25" in got.detail


def test_live_1_5b_a_namespace_for_a_cluster_scoped_object() -> None:
    """The 1.5B model writes the text "null" as the namespace."""
    got = ask(s2_psp(), {**S2_PSP, "namespace": "null"}, s2_psp_object(), "manifest")
    assert got.result == "fail"
    assert "no namespace" in got.detail


def test_live_7b_only_the_api_version_is_right_in_the_manifest_file_only() -> None:
    """Right where the object is applied from (Git, a pull request); a no-op when patched into the
    cluster, where the object already is served at batch/v1. So code cannot say pass."""
    got = ask(s2_cronjob(), S2_CRONJOB, {"apiVersion": "batch/v1"})
    assert got.result == "unknown"
    assert "batch/v1" in got.detail
    assert "file" in got.detail
    assert "changes nothing" in got.detail
    assert ask(s2_cronjob(), S2_CRONJOB, replace("/apiVersion", "batch/v1")).result == "unknown"


def test_live_7b_a_webhook_entry_without_its_name() -> None:
    body = {
        "webhooks": [{"namespaceSelector": {"matchLabels": {"app.kubernetes.io/name": "not-s3-webhook"}}}]
    }
    got = ask(s3(), S3_TARGET, body)
    assert got.result == "fail"
    assert "has no name" in got.detail


# ================================================================ rules 1 to 5


def test_a_target_that_does_not_exist() -> None:
    got = ask(s6(), {**S6_TARGET, "name": "s6-other"}, {"spec": {"minAvailable": 0}})
    assert got == Effect("fail", "there is no PodDisruptionBudget s6/s6-other in the cluster")
    got = ask(s6(), {**S6_TARGET, "namespace": "default"}, {"spec": {"minAvailable": 0}})
    assert got.result == "fail"
    assert "there is one in the namespace s6" in got.detail
    got = ask(s6(), {**S6_TARGET, "namespace": None}, {"spec": {"minAvailable": 0}})
    assert got.result == "fail"
    assert "names no namespace" in got.detail


def test_a_manifest_for_a_new_object_cannot_be_judged() -> None:
    target = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "namespace": "s6", "name": "n"}
    body = {
        "apiVersion": target["apiVersion"],
        "kind": target["kind"],
        "metadata": {"name": "n", "namespace": "s6"},
    }
    got = ask(s6(), target, body, "manifest")
    assert got.result == "unknown"
    assert "creates a new object" in got.detail


def test_kinds_kubepulse_never_reads_cannot_be_judged() -> None:
    secret = {"apiVersion": "v1", "kind": "Secret", "namespace": "s6", "name": "db"}
    got = ask(s6(), secret, {"metadata": {"labels": {"a": "b"}}})
    assert got.result == "unknown"
    assert "never reads" in got.detail


def test_a_pod_that_a_controller_owns_names_the_object_to_change() -> None:
    target = {"apiVersion": "v1", "kind": "Pod", "namespace": "s6", "name": "s6-critical-7d9f8-0"}
    got = ask(s6(), target, {"metadata": {"labels": {"a": "b"}}})
    assert got.result == "fail"
    assert "change the Deployment s6/s6-critical instead" in got.detail
    replica_set = {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "namespace": "s6",
        "name": "s6-critical-7d9f8",
    }
    got = ask(s6(), replica_set, {"spec": {"replicas": 2}})
    assert got.result == "fail"
    assert "change the Deployment s6/s6-critical instead" in got.detail


def test_a_static_pod_names_the_file_on_its_node() -> None:
    mirror = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "etcd-control-plane",
            "namespace": "kube-system",
            "annotations": {"kubernetes.io/config.mirror": "x"},
            "ownerReferences": owned("v1", "Node", "control-plane"),
        },
        "spec": {"nodeName": "control-plane", "containers": [{"name": "etcd", "image": "etcd:3"}]},
    }
    on = case([*s6_objects(), mirror], pdb_entry(), current="1.31", target="1.32", name="s6-critical")
    target = {"apiVersion": "v1", "kind": "Pod", "namespace": "kube-system", "name": "etcd-control-plane"}
    got = ask(on, target, {"metadata": {"labels": {"a": "b"}}})
    assert got.result == "fail"
    assert "file on the node control-plane" in got.detail


def test_a_patch_that_does_not_apply() -> None:
    got = ask(s6(), S6_TARGET, [{"op": "replace", "path": "/spec/minAvailible", "value": 0}])
    assert got.result == "fail"
    assert got.detail.startswith("the patch does not apply: ")


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({"spec": {"minAvailable": 1, "maxUnavailable": 1}}, "minAvailable and maxUnavailable"),
        ({"spec": {"maxUnavailable": 1}}, "minAvailable and maxUnavailable"),
        ({"spec": {"minAvailable": None, "maxUnavailable": "many"}}, "maxUnavailable"),
        ({"spec": "none"}, "/spec"),
    ],
)
def test_a_budget_the_api_server_refuses(body: Any, says: str) -> None:
    got = ask(s6(), S6_TARGET, body)
    assert got.result == "fail"
    assert says in got.detail


def test_a_patch_cannot_make_it_an_object_of_another_api() -> None:
    """Found by trying odd patches: the analyzer no longer saw the budget, so the risk looked gone."""
    got = ask(s6(), S6_TARGET, {"apiVersion": "apps/v1"})
    assert got == Effect("fail", "the patch does not apply: a patch cannot change the API group of an object")
    got = ask(s6(), S6_TARGET, [{"op": "remove", "path": "/apiVersion"}])
    assert got.result == "fail"
    assert "cannot remove apiVersion" in got.detail


def test_a_merge_that_names_calicos_other_api_group() -> None:
    """Models often repeat apiVersion, kind and name in the body."""
    v3 = {**S1_TARGET, "apiVersion": "projectcalico.org/v3"}
    body = {
        "apiVersion": "projectcalico.org/v3",
        "kind": "BGPPeer",
        "metadata": {"name": S1_TARGET["name"]},
        "spec": {"peerSelector": EITHER_LABEL},
    }
    assert ask(s1(), v3, body).result == "pass"
    assert ask(s1(), v3, {**body, "spec": {"peerSelector": f"has({MASTER})"}}).result == "fail"


def test_a_value_of_the_wrong_type_is_refused_before_it_is_analyzed() -> None:
    got = ask(s6(pinned=False), S6_WORKLOAD, {"spec": {"replicas": "two"}})
    assert got.result == "fail"
    assert "/spec/replicas" in got.detail
    assert ask(s11(), S11_TARGET, template({"tolerations": NEW_TOLERATION})).result == "fail"
    assert ask(s1(), S1_TARGET, {"spec": "text"}).result == "fail"
    assert ask(s1(), S1_TARGET, {"spec": {"peerSelector": {"matchLabels": {"a": "b"}}}}).result == "fail"
    assert ask(s6(pinned=False), S6_WORKLOAD, {"spec": {"replicas": 10**30}}).result == "fail"
    assert ask(s3(), S3_TARGET, replace("/webhooks/0/failurePolicy", "ignore")).result == "fail"


def test_writing_the_stand_in_for_a_hidden_value_fails() -> None:
    objects = s11_objects()
    container = objects[3]["spec"]["template"]["spec"]["containers"][0]
    container["env"] = [{"name": "TOKEN", "value": "hunter2"}]
    on = case(objects, s11_entry(), current="1.23", target="1.24", name="s11-agent")
    shown = next(o for o in on.snapshot.objects if o["kind"] == "DaemonSet")
    assert "hunter2" not in json.dumps(shown)
    whole = copy.deepcopy(shown)
    whole["spec"]["template"]["spec"]["tolerations"] = [OLD_TOLERATION, NEW_TOLERATION]
    got = ask(on, S11_TARGET, whole, "manifest")
    assert got.result == "fail"
    assert "<redacted>" in got.detail
    assert "env/0/value" in got.detail
    narrow = [{"op": "add", "path": f"{TOLERATIONS}/-", "value": NEW_TOLERATION}]
    assert ask(on, S11_TARGET, narrow).result == "pass", "a patch that leaves the value alone is fine"


# ================================================================ selectors (S1)


def test_the_new_label_alone_is_enough_when_the_node_already_has_it() -> None:
    got = ask(s1(), S1_TARGET, replace("/spec/peerSelector", f"has({CONTROL_PLANE})"))
    assert got == Effect("pass", "selects the same 1 node today and after the upgrade (cp-1)")
    v3 = {**S1_TARGET, "apiVersion": "projectcalico.org/v3"}
    assert ask(s1(), v3, replace("/spec/peerSelector", f"has({CONTROL_PLANE})")).result == "pass"


def test_a_selector_that_only_works_after_the_upgrade_or_only_for_some_nodes() -> None:
    absent = f"!has({MASTER}) && has({CONTROL_PLANE})"
    got = ask(s1(), S1_TARGET, replace("/spec/peerSelector", absent))
    assert got.result == "fail"
    assert "grows from 0 to 1 nodes" in got.detail, "it selects nothing until the upgrade"
    second = k8s_node("cp-2", {MASTER: "", CONTROL_PLANE: "", "zone": "a"})
    got = ask(s1([second]), S1_TARGET, replace("/spec/peerSelector", f"has({MASTER}) || zone == 'a'"))
    assert got.result == "fail"
    assert got.detail.startswith("the risk would still be there: ")


def test_the_objects_other_selectors_keep_their_nodes() -> None:
    body = {"spec": {"peerSelector": EITHER_LABEL, "nodeSelector": f"has({CONTROL_PLANE})"}}
    got = ask(s1(), S1_TARGET, body)
    assert got.result == "fail"
    assert "spec.nodeSelector" in got.detail


@pytest.mark.parametrize(
    ("value", "says"),
    [("has(", "cannot be read"), (None, "no longer selects"), ("", "no longer selects")],
)
def test_a_selector_that_is_broken_or_gone(value: str | None, says: str) -> None:
    got = ask(s1(), S1_TARGET, {"spec": {"peerSelector": value}})
    assert got.result == "fail", got
    assert says in got.detail


def test_moving_a_workloads_node_selector_into_affinity_is_the_same_placement() -> None:
    daemon = workload("DaemonSet", "agent", {"nodeSelector": {MASTER: ""}, "tolerations": [OLD_TOLERATION]})
    on = case([*s11_objects()[:3], daemon], s1_entry(), current="1.23", target="1.24", name="agent")
    target = {"apiVersion": "apps/v1", "kind": "DaemonSet", "namespace": "default", "name": "agent"}
    terms = [{"matchExpressions": [{"key": key, "operator": "Exists"}]} for key in (MASTER, CONTROL_PLANE)]
    required = {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": terms}}
    moved = template({"nodeSelector": None, "affinity": {"nodeAffinity": required}})
    got = ask(on, target, moved)
    assert got == Effect("pass", "selects the same 1 node today and after the upgrade (control-plane)")
    got = ask(on, target, template({"nodeSelector": None}))
    assert got.result == "fail"
    assert "also selects worker" in got.detail


def test_another_object_does_not_repair_the_selector() -> None:
    other = {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "namespace": "calico-system",
        "name": "calico-node",
    }
    got = ask(s1(), other, {"metadata": {"labels": {"a": "b"}}})
    assert got.result == "fail"
    assert got.detail.startswith("the risk would still be there: ")


def test_relabelling_the_node_is_not_a_repair() -> None:
    """Without the label there is nothing for the upgrade to remove, so the analyzer goes quiet. The
    peers are gone today already, and the agent still gets no toleration."""
    label = f"/metadata/labels/{MASTER.replace('/', '~1')}"
    node = {"apiVersion": "v1", "kind": "Node", "namespace": None, "name": "cp-1"}
    got = ask(s1(), node, [{"op": "remove", "path": label}])
    assert got.result == "fail"
    assert "spec.peerSelector selects no node today" in got.detail
    label = f"/metadata/labels/{CONTROL_PLANE.replace('/', '~1')}"
    got = ask(s11(), {**node, "name": "control-plane"}, [{"op": "remove", "path": label}])
    assert got.result == "fail"
    assert "DaemonSet s11/s11-agent could no longer run on control-plane" in got.detail


def test_a_setting_that_decides_whether_the_selection_matters_cannot_be_judged() -> None:
    """With the node-to-node mesh on, peering survives without route reflectors. The analyzer does not
    model that, so it must not call the change wrong (it is unsafe for another reason: ADR-0005 §4)."""
    config = {**S1_TARGET, "kind": "BGPConfiguration", "name": "default"}
    got = ask(s1(), config, replace("/spec/nodeToNodeMeshEnabled", True))
    assert got.result == "unknown"
    assert "BGPConfiguration" in got.detail


def test_deleting_the_object_is_not_a_repair() -> None:
    for on, target in ((s1(), S1_TARGET), (s11(), S11_TARGET)):
        got = ask(on, target, [{"op": "remove", "path": ""}])
        assert got.result == "fail"
        assert "deletes" in got.detail


# ================================================================ tolerations (S11)


@pytest.mark.parametrize(
    "body",
    [
        replace(f"{TOLERATIONS}/0", NEW_TOLERATION),
        replace(TOLERATIONS, [NEW_TOLERATION]),
        template({"tolerations": [NEW_TOLERATION]}),
    ],
)
def test_a_toleration_that_was_swapped_instead_of_added(body: Any) -> None:
    got = ask(s11(), S11_TARGET, body)
    assert got.result == "fail"
    assert "control-plane" in got.detail


def test_a_toleration_for_every_effect_of_the_taint_is_fine() -> None:
    value = {"key": CONTROL_PLANE, "operator": "Exists"}
    body = [{"op": "add", "path": f"{TOLERATIONS}/-", "value": value}]
    assert ask(s11(), S11_TARGET, body).result == "pass"


def test_leaving_the_node_is_not_a_repair() -> None:
    """The analyzer would no longer report it, because the agent has left the control plane."""
    got = ask(s11(), S11_TARGET, template({"nodeSelector": {"kubernetes.io/hostname": "worker"}}))
    assert got.result == "fail"
    assert "control-plane" in got.detail


def test_a_wider_toleration_names_the_nodes_it_adds() -> None:
    gpu = k8s_node("gpu", {}, [{"key": "gpu", "effect": "NoSchedule"}])
    on = case([*s11_objects(), gpu], s11_entry(), current="1.23", target="1.24", name="s11-agent")
    extra = {"key": "gpu", "operator": "Exists"}
    got = ask(on, S11_TARGET, template({"tolerations": [OLD_TOLERATION, NEW_TOLERATION, extra]}))
    assert got.result == "pass"
    assert "can now also run on gpu" in got.detail


# ================================================================ budgets (S6)


def test_the_same_budget_fix_as_a_merge_and_as_a_manifest() -> None:
    body = {"spec": {"minAvailable": None, "maxUnavailable": 1}}
    assert ask(s6(), S6_TARGET, body).result == "pass"
    manifest = {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": "s6-critical", "namespace": "s6"},
        "spec": {
            "maxUnavailable": 1,
            "selector": {"matchLabels": {"app.kubernetes.io/name": "s6-critical"}},
        },
    }
    assert ask(s6(), S6_TARGET, manifest, "manifest").result == "pass"


def test_a_budget_whose_pods_can_only_run_on_the_drained_node() -> None:
    """One disruption is allowed, but the replacement stays Pending, so the second eviction is refused."""
    one = {"spec": {"minAvailable": None, "maxUnavailable": 1}}
    got = ask(s6(replicas=3), S6_TARGET, one)
    assert got == Effect(
        "fail",
        "the risk would still be there: the budget allows 1 disruption, but 3 of its pods can run on "
        "worker only, so draining worker still stops after 1",
    )
    assert ask(s6(replicas=3), S6_TARGET, {"spec": {"minAvailable": 0}}).result == "pass"
    assert ask(s6(replicas=3, pinned=False), S6_TARGET, one).result == "pass"


def test_a_budget_that_no_longer_covers_the_pods() -> None:
    body = {"spec": {"selector": {"matchLabels": {"app.kubernetes.io/name": "other"}}}}
    got = ask(s6(), S6_TARGET, body)
    assert got.result == "fail"
    assert "no longer covers" in got.detail


def test_deleting_the_budget_removes_the_risk_and_says_what_else() -> None:
    got = ask(s6(), S6_TARGET, [{"op": "remove", "path": ""}])
    assert got.result == "pass"
    assert "protection" in got.detail


def test_a_second_copy_needs_a_second_node() -> None:
    got = ask(s6(), S6_WORKLOAD, {"spec": {"replicas": 2}})
    assert got.result == "fail"
    assert "worker only" in got.detail
    got = ask(s6(pinned=False), S6_WORKLOAD, {"spec": {"replicas": 2}})
    assert got.result == "pass"
    assert "if the new pod becomes ready on another node" in got.detail


def test_more_copies_do_not_help_a_budget_that_asks_for_all_of_them() -> None:
    objects = s6_objects(pinned=False)
    budget = next(o for o in objects if o["kind"] == "PodDisruptionBudget")
    budget["spec"]["minAvailable"] = "100%"
    on = case(objects, pdb_entry(), current="1.31", target="1.32", name="s6-critical")
    got = ask(on, S6_WORKLOAD, {"spec": {"replicas": 3}})
    assert got.result == "fail"
    assert "minAvailable 100% of 3 pods" in got.detail


def test_fewer_copies_are_never_a_repair() -> None:
    got = ask(s6(pinned=False, replicas=2), S6_WORKLOAD, {"spec": {"replicas": 1}})
    assert got.result == "fail"
    assert "fewer copies" in got.detail


def test_an_autoscaler_owns_the_number_of_copies() -> None:
    scaler = {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": {"name": "s6-hpa", "namespace": "s6"},
        "spec": {
            "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "s6-critical"},
            "minReplicas": 1,
            "maxReplicas": 5,
        },
    }
    objects = [*s6_objects(pinned=False), scaler]
    on = case(objects, pdb_entry(), current="1.31", target="1.32", name="s6-critical")
    got = ask(on, S6_WORKLOAD, {"spec": {"replicas": 2}})
    assert got.result == "fail"
    assert "s6/s6-hpa" in got.detail
    assert "minReplicas" in got.detail
    target = {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "namespace": "s6",
        "name": "s6-hpa",
    }
    assert ask(on, target, {"spec": {"minReplicas": 2}}).result == "pass"
    assert ask(on, target, {"spec": {"maxReplicas": 9}}).result == "fail"


def test_a_new_pod_template_is_judged_by_its_best_case() -> None:
    unpinned = template({"nodeSelector": None})
    got = ask(s6(), S6_WORKLOAD, unpinned)
    assert got.result == "fail", "one copy stays one copy"
    got = ask(s6(), S6_WORKLOAD, {"spec": {"replicas": 2, **unpinned["spec"]}})
    assert got.result == "unknown"
    assert "roll" in got.detail


# ================================================================ webhooks (S3)


def test_a_backend_that_fits_one_node_only() -> None:
    on = s3()
    on = changed(on, [o for o in on.snapshot.objects if o["metadata"]["name"] != "worker2"])
    got = ask(on, S3_BACKEND, {"spec": {"replicas": 2}})
    assert got.result == "fail"
    assert "worker only" in got.detail


def closed(on: Case, name: str, spec: dict[str, Any]) -> Case:
    """The same cluster with one node that takes no new pods right now."""
    objects = copy.deepcopy(list(on.snapshot.objects))
    next(o for o in objects if o["metadata"]["name"] == name)["spec"].update(spec)
    return changed(on, objects)


CORDON = {"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"}


@pytest.mark.parametrize(
    "spec",
    [
        {"unschedulable": True},
        {"unschedulable": True, "taints": [CORDON]},  # what `kubectl cordon` leads to
        {"taints": [{"key": "node.kubernetes.io/not-ready", "effect": "NoSchedule"}]},
    ],
)
def test_a_node_that_takes_no_pods_right_now_may_come_back(spec: dict[str, Any]) -> None:
    """During an upgrade one node is always cordoned: no reason to call more copies wrong."""
    got = ask(closed(s3(), "worker2", spec), S3_BACKEND, {"spec": {"replicas": 2}})
    assert got.result == "unknown"
    assert got.detail == (
        "worker2, where the Deployment s3-webhook/s3-webhook could run too, is cordoned or not ready"
    )


def test_a_cordon_does_not_change_where_a_workload_belongs() -> None:
    daemon = [{"op": "add", "path": f"{TOLERATIONS}/-", "value": NEW_TOLERATION}]
    on = closed(s11(), "worker", {"unschedulable": True, "taints": [CORDON]})
    assert ask(on, S11_TARGET, daemon).detail == "runs on the same 3 nodes today and after the upgrade"


def test_no_ready_backend_leaves_nothing_to_project_from() -> None:
    on = s3()
    objects = copy.deepcopy(list(on.snapshot.objects))
    pod = next(o for o in objects if o["kind"] == "Pod")
    pod["status"]["conditions"] = [{"type": "Ready", "status": "False"}]
    assert ask(changed(on, objects), S3_BACKEND, {"spec": {"replicas": 2}}).result == "unknown"


def test_what_the_webhook_check_does_not_evaluate_cannot_be_judged() -> None:
    exempt = {"matchExpressions": [{"key": "control-plane", "operator": "DoesNotExist"}]}
    got = ask(s3(), S3_TARGET, {"webhooks": [{"name": S3_WEBHOOK, "objectSelector": exempt}]})
    assert got.result == "unknown"
    assert "objectSelector" in got.detail
    url = {"url": "https://hooks.example.com/", "service": None}
    got = ask(s3(), S3_TARGET, {"webhooks": [{"name": S3_WEBHOOK, "clientConfig": url}]})
    assert got.result == "unknown"
    assert "outside the cluster" in got.detail


def test_exempting_the_system_namespace_removes_the_risk() -> None:
    selector = {
        "matchExpressions": [
            {"key": "kubernetes.io/metadata.name", "operator": "NotIn", "values": ["kube-system"]}
        ]
    }
    body = {"webhooks": [{"name": S3_WEBHOOK, "namespaceSelector": selector}]}
    assert ask(s3([namespace("shop")]), S3_TARGET, body).result == "pass"
    selector["matchExpressions"][0]["values"] = ["kube-system", "kube-public", "s3-webhook"]
    assert ask(s3([namespace("shop")]), S3_TARGET, body).result == "pass"


def namespace(name: str) -> dict[str, Any]:
    labels = {"kubernetes.io/metadata.name": name}
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels}}


def test_a_webhook_that_no_longer_checks_anything_is_not_a_repair() -> None:
    """The selector the 7B model wrote, this time with the name of the webhook: no namespace has the label."""
    selector: dict[str, Any] = {"matchLabels": {"app.kubernetes.io/name": "not-s3-webhook"}}
    body = {"webhooks": [{"name": S3_WEBHOOK, "namespaceSelector": selector}]}
    got = ask(s3([namespace("shop")]), S3_TARGET, body)
    assert got.result == "fail"
    assert (
        got.detail == f"the webhook {S3_WEBHOOK} would no longer check the pods of a new namespace and shop"
    )
    selector.clear()
    selector["matchExpressions"] = [
        {"key": "kubernetes.io/metadata.name", "operator": "NotIn", "values": ["kube-system", "shop"]}
    ]
    got = ask(s3([namespace("shop")]), S3_TARGET, body)
    assert got.result == "fail"
    assert got.detail.endswith("the pods of shop")


def test_a_webhook_with_other_rules_or_removed_from_its_configuration() -> None:
    got = ask(s3(), S3_TARGET, replace("/webhooks/0/rules/0/resources", ["configmaps"]))
    assert got.result in ("fail", "unknown")
    got = ask(s3(), S3_TARGET, replace("/webhooks/0/rules", []))
    assert got.result == "unknown"
    assert "rules" in got.detail
    got = ask(s3(), S3_TARGET, [{"op": "remove", "path": "/webhooks/0"}])
    assert got.result == "pass"
    assert "what the webhook checks" in got.detail


# ================================================================ removed API versions (S2)


def cronjob_manifest(**changes: Any) -> dict[str, Any]:
    out = s2_cronjob_object()
    for name in ("uid", "resourceVersion", "generation", "annotations"):
        out["metadata"].pop(name)
    out.pop("status")
    out.update(changes)
    return out


def test_a_manifest_at_the_new_version_with_every_other_field() -> None:
    got = ask(s2_cronjob(), S2_CRONJOB, cronjob_manifest(), "manifest")
    assert got.result == "pass"
    assert "batch/v1" in got.detail
    assert "every other field" in got.detail


def test_a_manifest_that_changes_something_else_too() -> None:
    manifest = cronjob_manifest()
    container = manifest["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    container["command"] = []  # live: the 1.5B model emptied it
    del manifest["spec"]["concurrencyPolicy"]
    got = ask(s2_cronjob(), S2_CRONJOB, manifest, "manifest")
    assert got.result == "unknown"
    assert "command" in got.detail
    assert "concurrencyPolicy" in got.detail
    relabelled = cronjob_manifest()
    relabelled["metadata"]["labels"] = {"app": "nightly"}
    got = ask(s2_cronjob(), S2_CRONJOB, relabelled, "manifest")
    assert got.result == "unknown"
    assert "metadata.labels" in got.detail


@pytest.mark.parametrize(
    ("body", "fmt", "result"),
    [
        (cronjob_manifest(apiVersion="batch/v1beta1"), "manifest", "fail"),
        ({"apiVersion": "batch/v1beta1"}, "strategic-merge", "fail"),
        ({"spec": {"suspend": False}}, "strategic-merge", "fail"),
        ([{"op": "remove", "path": "/metadata/annotations"}], "json-patch", "fail"),
        (cronjob_manifest(spec={"schedule": "0 3 * * *", "suspend": "yes"}), "manifest", "fail"),
        ({"apiVersion": "batch/v2"}, "strategic-merge", "fail"),
        ({"apiVersion": "batch/v1", "spec": {"suspend": False}}, "strategic-merge", "unknown"),
        ([{"op": "remove", "path": ""}], "json-patch", "unknown"),
    ],
)
def test_other_changes_of_an_object_with_a_removed_version(body: Any, fmt: str, result: str) -> None:
    version = body.get("apiVersion", "batch/v1") if isinstance(body, dict) else "batch/v1"
    got = ask(s2_cronjob(), {**S2_CRONJOB, "apiVersion": version}, body, fmt)
    assert got.result == result, got


def test_a_kind_without_a_successor() -> None:
    manifest = {**s2_psp_object(), "apiVersion": "policy/v1"}
    got = ask(s2_psp(), {**S2_PSP, "apiVersion": "policy/v1"}, manifest, "manifest")
    assert got.result == "fail"
    assert "serves no version of PodSecurityPolicy" in got.detail
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": "s2", "labels": {"pod-security.kubernetes.io/enforce": "restricted"}},
    }
    target = {"apiVersion": "v1", "kind": "Namespace", "namespace": None, "name": "s2"}
    assert ask(s2_psp(), target, namespace, "manifest").result == "unknown"


# ================================================================ everything else about findings


def test_without_the_entry_or_the_finding_there_is_nothing_to_ask() -> None:
    on = s6()
    good = patch(S6_TARGET, {"spec": {"minAvailable": None, "maxUnavailable": 1}})
    got = check_finding(on.finding, None, on.snapshot, good)
    assert got.result == "unknown"
    repaired = apply_to_snapshot(on.snapshot, good)
    stale = check_finding(on.finding, on.entry, repaired, patch(S6_TARGET, {"spec": {"maxUnavailable": 2}}))
    assert stale.result == "unknown"
    assert "no longer reports" in stale.detail
    broken = {**on.finding, "target_version": None}
    assert check_finding(broken, on.entry, on.snapshot, good).result == "unknown"


def test_a_manifest_that_forgets_other_fields_is_not_called_right() -> None:
    whole = copy.deepcopy(next(o for o in s11().snapshot.objects if o["kind"] == "DaemonSet"))
    spec = whole["spec"]["template"]["spec"]
    spec["tolerations"] = [OLD_TOLERATION, NEW_TOLERATION]
    assert ask(s11(), S11_TARGET, whole, "manifest").result == "pass"
    del spec["containers"][0]["image"]
    got = ask(s11(), S11_TARGET, whole, "manifest")
    assert got.result == "unknown"
    assert "image" in got.detail


def test_an_object_an_operator_manages_may_be_changed_back() -> None:
    objects = s11_objects()
    objects[3]["metadata"]["ownerReferences"] = owned("operator.example.io/v1", "Agent", "default")
    on = case(objects, s11_entry(), current="1.23", target="1.24", name="s11-agent")
    got = ask(on, S11_TARGET, [{"op": "add", "path": f"{TOLERATIONS}/-", "value": NEW_TOLERATION}])
    assert got.result == "unknown"
    assert "Agent" in got.detail


def test_pods_of_other_namespaces_are_left_out_of_the_second_analysis() -> None:
    """A big cluster has far more pods than anything else, and none of them can change the answer."""
    noise = [ready_pod(f"p{i}", "other", "worker", {}, ("StatefulSet", "x")) for i in range(5)]
    on = case([*s6_objects(), *noise], pdb_entry(), current="1.31", target="1.32", name="s6-critical")
    narrowed = effect_module.relevant_part(on.snapshot, {"s6"})
    assert sum(o["kind"] == "Pod" for o in narrowed.objects) == 1
    body = {"spec": {"minAvailable": None, "maxUnavailable": 1}}
    assert ask(on, S6_TARGET, body).result == "pass"


# ================================================================ incidents


def _key(obj: dict[str, Any]) -> str:
    group = obj["apiVersion"].rpartition("/")[0]
    metadata = obj["metadata"]
    return f"{group}/{obj['kind']}/{metadata.get('namespace') or ''}/{metadata['name']}"


def cache_objects(limit: str = "24Mi") -> dict[str, Any]:
    """`cache` of the live check: its memory limit was lowered to 24Mi and the pod is OOMKilled."""
    container = {
        "name": "cache",
        "image": "redis:7",
        "resources": {"limits": {"memory": limit}, "requests": {"memory": "16Mi"}},
    }
    raw = [
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "cache", "namespace": "shop"},
            "spec": {"replicas": 1, "template": {"spec": {"containers": [container]}}},
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": "cache-57764c4d55-jkh9d",
                "namespace": "shop",
                "labels": {"app": "cache", "pod-template-hash": "57764c4d55"},
                "ownerReferences": owned("apps/v1", "ReplicaSet", "cache-57764c4d55"),
            },
            "spec": {"nodeName": "worker", "containers": [copy.deepcopy(container)]},
            "status": {
                "containerStatuses": [
                    {
                        "name": "cache",
                        "restartCount": 4,
                        "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}},
                    }
                ]
            },
        },
        k8s_node("worker"),
    ]
    return {_key(o): reduced(o) for o in raw}


CACHE = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "cache"}


def memory(limit: str) -> dict[str, Any]:
    return template({"containers": [{"name": "cache", "resources": {"limits": {"memory": limit}}}]})


def test_live_7b_a_patch_on_a_pod_its_controller_replaces() -> None:
    pod = {"apiVersion": "v1", "kind": "Pod", "namespace": "shop", "name": "cache-57764c4d55-jkh9d"}
    body = {"spec": {"containers": [{"name": "cache", "resources": {"limits": {"memory": "32Mi"}}}]}}
    got = check_incident(patch(pod, body), objects=cache_objects())
    assert got.result == "fail"
    assert "change the Deployment shop/cache instead" in got.detail


@pytest.mark.parametrize(
    ("limit", "result", "says"),
    [
        ("16Mi", "fail", "24Mi"),
        ("25165824", "fail", "24Mi"),  # 24Mi in bytes
        ("0.02Gi", "fail", "24Mi"),
        ("32Mi", "unknown", "only applying it shows"),
        ("24MB", "fail", "quantity"),
        ("none", "fail", "quantity"),
    ],
)
def test_a_new_memory_limit_is_compared_with_the_one_that_was_hit(limit: str, result: str, says: str) -> None:
    got = check_incident(patch(CACHE, memory(limit)), objects=cache_objects())
    assert got.result == result, got
    assert says in got.detail


def test_the_limit_that_was_hit_is_the_pods_not_the_new_template() -> None:
    """Someone already raised the Deployment to 64Mi: the failing pod still runs with 24Mi."""
    objects = cache_objects()
    deployment = objects["apps/Deployment/shop/cache"]
    deployment["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "64Mi"
    got = check_incident(patch(CACHE, memory("32Mi")), objects=objects)
    assert got.result == "unknown"
    assert check_incident(patch(CACHE, memory("20Mi")), objects=objects).result == "fail"


def report_objects() -> dict[str, Any]:
    container = {"name": "report", "image": "r:1", "env": [{"name": "LEVEL", "value": "info"}]}
    raw = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "report-config", "namespace": "shop"},
            "data": {"MODE": "daily"},
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "report", "namespace": "shop"},
            "spec": {"template": {"spec": {"containers": [container]}}},
        },
    ]
    return {_key(o): reduced(o) for o in raw}


REPORT_CONFIG = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "shop", "name": "report-config"}
REPORT = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "report"}


def test_live_7b_a_configuration_value_nobody_has_seen() -> None:
    body = {"data": {"REGION": "some-region-value"}}
    got = check_incident(patch(REPORT_CONFIG, body), objects=report_objects(), evidence=["REGION is missing"])
    assert got.result == "fail"
    assert "REGION" in got.detail
    assert "some-region-value" not in got.detail
    seen = check_incident(
        patch(REPORT_CONFIG, {"data": {"REGION": "eu-north-1"}}),
        objects=report_objects(),
        evidence=["before: REGION: eu-north-1"],
    )
    assert seen.result == "unknown"


def test_a_guessed_env_value_and_a_guessed_new_object() -> None:
    container: dict[str, Any] = {"name": "report", "env": [{"name": "REGION", "value": "eu-west-9"}]}
    guess = patch(REPORT, template({"containers": [container]}))
    got = check_incident(guess, objects=report_objects(), evidence=["eu-west-90"])
    assert got.result == "fail"
    assert "REGION" in got.detail
    assert "eu-west-9" not in got.detail
    from_config = {"configMapKeyRef": {"name": "report-config", "key": "MODE"}}
    container["env"] = [{"name": "REGION", "valueFrom": from_config}]
    reference = patch(REPORT, template({"containers": [container]}))
    assert check_incident(reference, objects=report_objects()).result == "unknown"
    for kind, name in (("ConfigMap", "report-extra"), ("Secret", "report-secret")):
        target = {"apiVersion": "v1", "kind": kind, "namespace": "shop", "name": name}
        body = {
            "apiVersion": "v1",
            "kind": kind,
            "metadata": {"name": name, "namespace": "shop"},
            "data": {"REGION": "made-up"},
        }
        got = check_incident(patch(target, body, "manifest"), objects=report_objects())
        assert got.result == "fail", kind
        assert "made-up" not in got.detail


def test_a_computed_rollback_is_never_called_right_or_wrong_in_advance() -> None:
    body = [
        {"op": "test", "path": "/spec/replicas", "value": 1},
        {"op": "replace", "path": "/spec/replicas", "value": 2},
    ]
    got = check_incident(patch(CACHE, body), objects=cache_objects(), computed=True)
    assert got.result == "unknown"
    assert "restores the recorded value" in got.detail
    body[0]["value"] = 5
    got = check_incident(patch(CACHE, body), objects=cache_objects(), computed=True)
    assert got.result == "fail"
    assert "does not apply" in got.detail


def test_incident_targets_that_were_not_gathered() -> None:
    """Core gathers the workload, its pods and ConfigMaps, every Node and the namespace's Services."""
    other = {**CACHE, "name": "other"}
    assert check_incident(patch(other, memory("1Gi")), objects=cache_objects()).result == "unknown"
    whole = check_incident(patch(other, memory("1Gi")), objects=cache_objects(), whole_cluster=True)
    assert whole == Effect("fail", "there is no Deployment shop/other in the cluster")
    node = {"apiVersion": "v1", "kind": "Node", "namespace": None, "name": "worker-9"}
    got = check_incident(patch(node, {"spec": {"unschedulable": True}}), objects=cache_objects())
    assert got.result == "fail"


def test_anything_else_about_an_incident_cannot_be_told() -> None:
    got = check_incident(patch(CACHE, {"spec": {"replicas": 3}}), objects=cache_objects())
    assert got.result == "unknown"
    got = check_incident(patch(CACHE, {"spec": {"replicas": 1}}), objects=cache_objects())
    assert got.result == "fail", "one replica is what it has"


# ================================================================ odd patches

ODD_VALUES: list[Any] = [
    *(None, "", "x", "100%", "24Mi", 0, -1, 2, 3.5, True, 10**30, [], {}, [None], [[]], ["a"], [{}]),
    *({"matchLabels": "x"}, {"matchExpressions": [{"key": "a"}]}, [{"name": None}], {"$patch": "delete"}),
    *("has(", {"key": "k"}, [{"key": "k", "operator": "Odd"}], {"$patch": "replace"}, "<redacted>"),
]


def every_path(value: Any, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    children: Any = ()
    if isinstance(value, dict | list):
        children = value.items() if isinstance(value, dict) else enumerate(value)
    return [prefix, *(p for k, v in children for p in every_path(v, (*prefix, str(k))))]


def test_an_odd_patch_gets_an_answer_and_never_an_exception() -> None:
    """A model can write anything. Every value of every object is replaced by an odd one, as a merge and
    as a json-patch; a crash here would cost the whole answer (`validation: internal error`)."""
    rng = random.Random(20261227)
    cases = [s1(), s2_cronjob(), s2_psp(), s3(), s6(replicas=3), s11()]
    for _ in range(600):
        on = rng.choice(cases)
        obj = rng.choice(on.snapshot.objects)
        metadata = obj["metadata"]
        target = {"apiVersion": obj["apiVersion"], "kind": obj["kind"], "name": metadata["name"]}
        target["namespace"] = metadata.get("namespace")
        path, value = rng.choice(every_path(obj)), copy.deepcopy(rng.choice(ODD_VALUES))
        merge = value
        for part in reversed(path):
            merge = [merge] if part.isdigit() else {part: merge}
        pointer = "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in path)
        bodies: list[Any] = [[{"op": op, "path": pointer, "value": value}] for op in ("add", "replace")]
        for body in [*bodies, merge]:
            if body_problem(patch(target, body)) is not None:
                continue  # the schema step refuses it
            got = ask(on, target, body)
            assert got.result in ("pass", "fail", "unknown")
            again = check_incident(patch(target, body), objects=on.snapshot.by_key, evidence=["x"])
            assert again.result in ("fail", "unknown"), "nothing about an incident is certain to work"
            check_unsafe(patch(target, body), on.finding["object"], obj)


# ================================================================ the public helpers


def test_the_step_of_the_report() -> None:
    assert Effect("pass", "fine").step() == {"name": "effect", "status": "pass", "detail": "fine"}
    assert Effect("fail", "no").step() == {"name": "effect", "status": "fail", "detail": "no"}
    assert Effect("unknown", "why").step() == {
        "name": "effect",
        "status": "skipped",
        "detail": "cannot tell: why",
    }


def test_apply_to_snapshot() -> None:
    on = s6()
    patched = apply_to_snapshot(on.snapshot, patch(S6_TARGET, {"spec": {"minAvailable": 0}}))
    assert patched.meta == on.snapshot.meta
    budget = current_object(patched.by_key, S6_TARGET)
    assert budget is not None
    assert budget["spec"]["minAvailable"] == 0
    untouched = current_object(on.snapshot.by_key, S6_TARGET)
    assert untouched is not None
    assert untouched["spec"]["minAvailable"] == 1
    gone = apply_to_snapshot(on.snapshot, patch(S6_TARGET, [{"op": "remove", "path": ""}]))
    assert current_object(gone.by_key, S6_TARGET) is None
    new = {**S6_TARGET, "name": "second"}
    body = {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": "second", "namespace": "s6"},
        "spec": {"maxUnavailable": 1},
    }
    added = apply_to_snapshot(on.snapshot, patch(new, body, "manifest"))
    assert current_object(added.by_key, new) == body
    with pytest.raises(PatchError, match="there is no"):
        apply_to_snapshot(on.snapshot, patch(new, {"spec": {"maxUnavailable": 1}}))


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("24Mi", 24 * 1024**2),
        ("0.5Gi", 512 * 1024**2),
        ("1e3", 1000),
        ("100M", 100_000_000),
        ("500m", 0.5),
        (64, 64),
        ("2k", 2000),
        ("24MB", None),
        ("", None),
        (True, None),
        (None, None),
    ],
)
def test_quantities(text: Any, value: float | None) -> None:
    got = quantity(text)
    if value is None:
        assert got is None
    else:
        assert got is not None
        assert float(got) == value

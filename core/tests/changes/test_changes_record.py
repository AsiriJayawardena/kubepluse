"""Change records (data-formats §8) from recorded-style objects: diff, attribution, hiding, skips.

Fixtures cover a kubectl apply, a kubectl label, a Helm upgrade, server-side apply, a controller
update, status-only noise, ignored annotations, creates and deletes, Nodes, ConfigMaps inside and
outside the allowlist, env literals, annotation tokens, sensitive flags, owned objects and Secrets.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from kubepulse.changes.attribution import attribute, normalise_time
from kubepulse.changes.record import ChangePolicy, ChangeRecord, build_record, record_id

from changefixtures import (
    ARG_CANARY,
    CM_CANARY,
    CM_CANARY_2,
    ENV_CANARY,
    ENV_CANARY_2,
    JOURNAL_CANARIES,
    OBSERVED,
    T0,
    T1,
    TOKEN_CANARY,
    TOKEN_CANARY_2,
    configmap,
    deployment,
    mf,
    node,
    record,
    touch,
)


def must(rec: ChangeRecord | None) -> ChangeRecord:
    assert rec is not None
    return rec


def no_canaries(rec: ChangeRecord) -> None:
    text = json.dumps(rec.document())
    for canary in JOURNAL_CANARIES:
        assert canary not in text


# ---------------------------------------------------------------- kubectl, helm, controllers


def test_kubectl_apply_image_change_is_the_spec_example() -> None:
    old = deployment()
    new = deployment(
        image="registry.example/web:v2",
        generation=42,
        rv="1001",
        managed=[mf("kubectl-client-side-apply", T1), mf("kube-controller-manager", T0)],
    )
    rec = must(record("update", old, new))
    assert rec.document() == {
        "id": rec.id,
        "ts": T1,
        "object": "apps/Deployment/shop/web",
        "op": "update",
        "generation": {"before": 41, "after": 42},
        "manager": "kubectl-client-side-apply",
        "manager_operation": "Update",
        "actor": "user",
        "category": "workload",
        "summary": ["image web: registry.example/web:v1 → registry.example/web:v2"],
        "fields": ["spec.template.spec.containers[web].image"],
        "diff": {
            "format": "json-patch",
            "ops": [
                {
                    "op": "replace",
                    "path": "/spec/template/spec/containers/0/image",
                    "value": "registry.example/web:v2",
                    "before": "registry.example/web:v1",
                }
            ],
            "redacted": False,
        },
    }
    assert rec.id.startswith("c_")
    assert len(rec.id) == 18
    no_canaries(rec)


def test_kubectl_label_adds_a_label_without_a_generation_change() -> None:
    old = deployment()
    new = deployment(
        rv="1001",
        labels={"app": "web", "team": "shop"},
        managed=[*deployment()["metadata"]["managedFields"], mf("kubectl-label", T1)],
    )
    rec = must(record("update", old, new))
    assert (rec.manager, rec.actor, rec.ts) == ("kubectl-label", "user", T1)
    assert rec.generation_before == rec.generation_after == 41
    assert rec.summary == ("label team=shop added",)
    assert rec.fields == ("metadata.labels.team",)
    assert rec.diff["ops"] == [{"op": "add", "path": "/metadata/labels/team", "value": "shop"}]
    assert rec.category == "workload"


def test_helm_upgrade_changes_replicas_and_resources() -> None:
    old = deployment(managed=[mf("helm", T0), mf("kube-controller-manager", T0)])
    new = deployment(
        replicas=5,
        memory="512Mi",
        generation=42,
        rv="1001",
        managed=[mf("helm", T1), mf("kube-controller-manager", T0)],
    )
    rec = must(record("update", old, new))
    assert (rec.manager, rec.manager_operation, rec.actor) == ("helm", "Update", "user")
    assert rec.summary == ("resources web: limits.memory 256Mi → 512Mi", "replicas 3 → 5")
    assert set(rec.fields) == {"spec.replicas", "spec.template.spec.containers[web].resources.limits.memory"}
    ops = {op["path"]: op for op in rec.diff["ops"]}
    assert ops["/spec/replicas"] == {"op": "replace", "path": "/spec/replicas", "value": 5, "before": 3}


def test_server_side_apply_reports_the_apply_operation() -> None:
    old = deployment(managed=[mf("kubectl", T0, operation="Apply")])
    new = deployment(
        image="registry.example/web:v3",
        generation=42,
        rv="1001",
        managed=[mf("kubectl", T1, operation="Apply")],
    )
    rec = must(record("update", old, new))
    assert (rec.manager, rec.manager_operation, rec.actor) == ("kubectl", "Apply", "user")


def test_controller_scale_is_attributed_to_the_controller() -> None:
    old = deployment()
    new = deployment(
        replicas=6,
        generation=42,
        rv="1001",
        managed=[mf("kubectl-client-side-apply", T0), mf("kube-controller-manager", T1)],
    )
    rec = must(record("update", old, new))
    assert (rec.manager, rec.actor) == ("kube-controller-manager", "controller")
    assert rec.summary == ("replicas 3 → 6",)


def test_configured_controller_managers_decide_the_actor() -> None:
    old = deployment(managed=[mf("argocd-controller", T0)])
    new = deployment(
        image="registry.example/web:v2", generation=42, rv="1001", managed=[mf("argocd-controller", T1)]
    )
    default = must(record("update", old, new))
    assert default.actor == "user"
    policy = ChangePolicy.from_config(["deployment.kubernetes.io/revision"], ["argocd-controller"])
    assert must(record("update", old, new, policy=policy)).actor == "controller"


# ---------------------------------------------------------------- noise that is not a change


def test_status_only_update_produces_no_record() -> None:
    old = deployment()
    new = touch(
        deployment(status={"replicas": 3, "readyReplicas": 1, "conditions": [{"type": "Available"}]}),
        rv="1001",
        managed=[mf("kubectl-client-side-apply", T0), mf("kube-controller-manager", T1)],
    )
    assert record("update", old, new) is None


def test_resource_version_and_managed_fields_churn_produce_no_record() -> None:
    old = deployment()
    new = touch(
        old, rv="1002", managed=[mf("kubectl-client-side-apply", T1), mf("kube-controller-manager", T1)]
    )
    new["metadata"]["finalizers"] = ["example.com/cleanup"]
    new["metadata"]["ownerReferences"] = [{"kind": "App", "name": "x", "uid": "u", "apiVersion": "v1"}]
    assert record("update", old, new) is None


def test_ignored_annotations_produce_no_record() -> None:
    old = deployment(annotations={"deployment.kubernetes.io/revision": "7"})
    new = deployment(rv="1001", annotations={"deployment.kubernetes.io/revision": "8"})
    assert record("update", old, new) is None
    # ConfigMap-lock leader election heartbeats are ignored by default as well.
    lock = configmap(
        "ingress-lock", {}, annotations={"control-plane.alpha.kubernetes.io/leader": '{"renew":"1"}'}
    )
    renewed = configmap(
        "ingress-lock",
        {},
        rv="501",
        annotations={"control-plane.alpha.kubernetes.io/leader": '{"renew":"2"}'},
    )
    assert record("update", lock, renewed) is None


def test_node_conditions_and_heartbeats_are_not_changes() -> None:
    old = node()
    new = node(rv="301", ready="False")
    new["metadata"]["annotations"]["node.alpha.kubernetes.io/ttl"] = "15"
    assert record("update", old, new) is None


# ---------------------------------------------------------------- creates and deletes


def test_create_names_the_creator_and_carries_no_ops() -> None:
    created = configmap("app-config", {"mode": "fast"}, managed=[mf("helm", T1, api_version="v1")])
    rec = must(record("create", None, created))
    assert (rec.op, rec.manager, rec.actor, rec.ts) == ("create", "helm", "user", T1)
    assert rec.summary == ("created",)
    assert rec.diff == {"format": "json-patch", "ops": [], "redacted": False}
    assert rec.generation_before is None
    assert rec.category == "config"


def test_delete_keeps_the_body_as_before_and_has_no_manager() -> None:
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "uid": "uid-svc",
            "resourceVersion": "77",
            "labels": {"app": "web"},
            "managedFields": [mf("kubectl-client-side-apply", T0, api_version="v1")],
        },
        "spec": {"selector": {"app": "web"}, "ports": [{"port": 80, "protocol": "TCP", "targetPort": 8080}]},
        "status": {"loadBalancer": {}},
    }
    rec = must(record("delete", service, None))
    assert (rec.op, rec.manager, rec.manager_operation, rec.actor) == ("delete", None, None, "unknown")
    assert rec.ts == OBSERVED
    assert rec.summary == ("deleted",)
    assert rec.category == "network"
    assert rec.diff["ops"] == [
        {
            "op": "remove",
            "path": "",
            "before": {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"labels": {"app": "web"}, "name": "web", "namespace": "shop"},
                "spec": {
                    "selector": {"app": "web"},
                    "ports": [{"port": 80, "protocol": "TCP", "targetPort": 8080}],
                },
            },
        }
    ]
    assert rec.diff["redacted"] is False


def test_delete_of_an_object_with_env_literals_is_redacted() -> None:
    rec = must(record("delete", deployment(), None))
    before = rec.diff["ops"][0]["before"]
    assert before["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] == "<redacted>"
    assert rec.diff["redacted"] is True
    no_canaries(rec)


# ---------------------------------------------------------------- hidden values


def test_env_value_change_names_the_variable_only() -> None:
    old = deployment()
    new = deployment(
        env=[{"name": "PLAIN", "value": ENV_CANARY_2}],
        generation=42,
        rv="1001",
        managed=[mf("kubectl-edit", T1), mf("kube-controller-manager", T0)],
    )
    rec = must(record("update", old, new))
    assert rec.summary == ("env web: ~PLAIN",)
    assert rec.fields == ("spec.template.spec.containers[web].env[PLAIN].value",)
    assert rec.diff["ops"] == [
        {
            "op": "replace",
            "path": "/spec/template/spec/containers/0/env/0/value",
            "key": "PLAIN",
            "value_changed": True,
        }
    ]
    assert rec.diff["redacted"] is True
    no_canaries(rec)


def test_env_list_growth_replaces_the_list_with_redacted_values() -> None:
    old = deployment()
    new = deployment(
        env=[{"name": "PLAIN", "value": ENV_CANARY}, {"name": "EXTRA", "value": ENV_CANARY_2}],
        generation=42,
        rv="1001",
    )
    rec = must(record("update", old, new))
    assert rec.summary == ("env web: +EXTRA",)
    (op,) = rec.diff["ops"]
    assert op["path"] == "/spec/template/spec/containers/0/env"
    assert op["value"] == [{"name": "PLAIN", "value": "<redacted>"}, {"name": "EXTRA", "value": "<redacted>"}]
    assert rec.diff["redacted"] is True
    no_canaries(rec)


def test_configmap_outside_the_allowlist_records_key_names_only() -> None:
    old = configmap("app-settings", {"password": CM_CANARY, "old": "x"})
    new = configmap(
        "app-settings",
        {"password": CM_CANARY_2, "extra": "y"},
        rv="501",
        managed=[mf("kubectl-edit", T1, api_version="v1")],
    )
    rec = must(record("update", old, new))
    assert rec.summary == ("configmap keys: +extra, -old, ~password",)
    assert rec.fields == ("data.extra", "data.old", "data.password")
    assert rec.diff["ops"] == [
        {"op": "add", "path": "/data/extra", "key": "extra", "value_changed": True},
        {"op": "remove", "path": "/data/old", "key": "old", "value_changed": True},
        {"op": "replace", "path": "/data/password", "key": "password", "value_changed": True},
    ]
    assert rec.diff["redacted"] is True
    assert rec.category == "config"
    no_canaries(rec)


def test_configmap_value_change_alone_is_seen_through_digests() -> None:
    old = configmap("app-settings", {"password": CM_CANARY})
    new = configmap("app-settings", {"password": CM_CANARY_2}, rv="501")
    rec = must(record("update", old, new))
    assert rec.summary == ("configmap keys: ~password",)
    no_canaries(rec)
    # The same value again is no change.
    assert record("update", old, configmap("app-settings", {"password": CM_CANARY}, rv="502")) is None


def test_allowlisted_configmap_keeps_values_and_before() -> None:
    old = configmap("kube-proxy", {"config.conf": "mode: iptables\n"}, namespace="kube-system")
    new = configmap("kube-proxy", {"config.conf": "mode: ipvs\n"}, namespace="kube-system", rv="501")
    rec = must(record("update", old, new))
    assert rec.diff["ops"] == [
        {"op": "replace", "path": "/data/config.conf", "value": "mode: ipvs\n", "before": "mode: iptables\n"}
    ]
    assert rec.diff["redacted"] is False
    assert rec.summary == ("configmap keys: ~config.conf",)


def test_annotation_values_are_never_kept() -> None:
    old = deployment(annotations={"example.com/api-token": TOKEN_CANARY, "team": "shop"})
    new = deployment(
        rv="1001",
        annotations={"example.com/api-token": TOKEN_CANARY_2, "owner": "ops"},
        managed=[mf("kubectl-annotate", T1)],
    )
    rec = must(record("update", old, new))
    assert rec.summary == (
        "annotation example.com/api-token changed",
        "annotation owner added",
        "annotation team removed",
    )
    assert rec.diff["ops"] == [
        {
            "op": "replace",
            "path": "/metadata/annotations/example.com~1api-token",
            "key": "example.com/api-token",
            "value_changed": True,
        },
        {"op": "add", "path": "/metadata/annotations/owner", "key": "owner", "value_changed": True},
        {"op": "remove", "path": "/metadata/annotations/team", "key": "team", "value_changed": True},
    ]
    # Annotation values are never kept, and do not by themselves block a rollback.
    assert rec.diff["redacted"] is False
    no_canaries(rec)


def test_pod_template_annotation_added_from_nothing() -> None:
    old = deployment()
    new = copy.deepcopy(old)
    new["metadata"]["resourceVersion"] = "1001"
    new["metadata"]["generation"] = 42
    new["spec"]["template"]["metadata"]["annotations"] = {"kubectl.kubernetes.io/restartedAt": T1}
    rec = must(record("update", old, new))
    assert rec.summary == ("template annotation kubectl.kubernetes.io/restartedAt added",)
    assert rec.diff["ops"] == [
        {
            "op": "add",
            "path": "/spec/template/metadata/annotations/kubectl.kubernetes.io~1restartedAt",
            "key": "kubectl.kubernetes.io/restartedAt",
            "value_changed": True,
        }
    ]
    assert T1 not in json.dumps(rec.diff)


def test_sensitive_flag_values_are_hidden() -> None:
    old = deployment()
    old["spec"]["template"]["spec"]["containers"][0]["args"] = ["--port=8080", f"--db-password={ARG_CANARY}"]
    new = copy.deepcopy(old)
    new["metadata"].update(resourceVersion="1001", generation=42)
    new["spec"]["template"]["spec"]["containers"][0]["args"] = ["--port=9090", "--db-password=rotated"]
    rec = must(record("update", old, new))
    ops = {op["path"]: op for op in rec.diff["ops"]}
    assert ops["/spec/template/spec/containers/0/args/0"]["before"] == "--port=8080"
    assert ops["/spec/template/spec/containers/0/args/1"] == {
        "op": "replace",
        "path": "/spec/template/spec/containers/0/args/1",
        "key": "--db-password",
        "value_changed": True,
    }
    assert rec.diff["redacted"] is True
    assert "rotated" not in json.dumps(rec.document())
    no_canaries(rec)


# ---------------------------------------------------------------- nodes


def test_node_cordon_taint_label_and_kubelet_version() -> None:
    base = node()
    cordoned = node(
        rv="301",
        unschedulable=True,
        managed=[mf("kubelet", T0, api_version="v1"), mf("kubectl-cordon", T1, api_version="v1")],
    )
    rec = must(record("update", base, cordoned))
    assert (rec.summary, rec.manager, rec.actor, rec.category) == (
        ("cordoned",),
        "kubectl-cordon",
        "user",
        "node",
    )
    assert rec.diff["ops"] == [{"op": "add", "path": "/spec/unschedulable", "value": True}]

    tainted = node(
        rv="302",
        unschedulable=True,
        taints=[{"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"}],
        managed=[
            mf("kubelet", T0, api_version="v1"),
            mf("kubectl-cordon", T1, api_version="v1"),
            mf("kube-controller-manager", "2026-12-13T10:42:09Z", api_version="v1"),
        ],
    )
    rec = must(record("update", cordoned, tainted))
    assert (rec.summary, rec.actor) == (("taint +node.kubernetes.io/unschedulable:NoSchedule",), "controller")

    relabelled = node(rv="303", labels={"kubernetes.io/hostname": "worker-1"}, kubelet="v1.24.17")
    old = node(rv="300", labels={"kubernetes.io/hostname": "worker-1", "node-role.kubernetes.io/master": ""})
    rec = must(record("update", old, relabelled))
    assert rec.summary == ("label node-role.kubernetes.io/master removed", "kubelet v1.23.17 → v1.24.17")
    assert rec.fields == ("metadata.labels[node-role.kubernetes.io/master]", "status.nodeInfo.kubeletVersion")

    uncordoned = node(rv="304")
    assert must(record("update", cordoned, uncordoned)).summary == ("uncordoned",)


# S15 control on kind: `kubectl cordon`, the node lifecycle controller's taint, `kubectl uncordon`,
# then the controller removing its taint. kubectl writes without --field-manager, so its manager is
# the binary's name; the cordon's entry owns only `spec.unschedulable`.
KUBECTL = "kubectl.exe"
UNSCHEDULABLE_TAINT = [{"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"}]
T_TAINT = "2026-12-13T10:42:09Z"
T_KCM_OLD = "2026-12-13T09:00:00Z"


def test_kubectl_cordon_then_uncordon_are_both_the_users() -> None:
    base = node(
        managed=[
            mf("kubelet", T0, api_version="v1"),
            mf("kube-controller-manager", T_KCM_OLD, api_version="v1"),
        ]
    )
    cordoned = node(
        rv="301",
        unschedulable=True,
        managed=[
            mf("kubelet", T0, api_version="v1"),
            mf("kube-controller-manager", T_KCM_OLD, api_version="v1"),
            mf(KUBECTL, T1, api_version="v1"),
        ],
    )
    cordon = must(record("update", base, cordoned))
    assert (cordon.summary, cordon.manager, cordon.manager_operation, cordon.actor, cordon.ts) == (
        ("cordoned",),
        KUBECTL,
        "Update",
        "user",
        T1,
    )

    # The controller's own taint: its entry's time moves, so it is the writer.
    tainted = node(
        rv="302",
        unschedulable=True,
        taints=UNSCHEDULABLE_TAINT,
        managed=[
            mf("kubelet", T0, api_version="v1"),
            mf("kube-controller-manager", T_TAINT, api_version="v1"),
            mf(KUBECTL, T1, api_version="v1"),
        ],
    )
    taint = must(record("update", cordoned, tainted))
    assert (taint.manager, taint.actor, taint.ts) == ("kube-controller-manager", "controller", T_TAINT)

    # `kubectl uncordon` removes spec.unschedulable: kubectl's only field, so its entry is dropped and
    # no entry's time moves. The controller's entry is the newest left; it did not do this.
    uncordoned = node(
        rv="303",
        taints=UNSCHEDULABLE_TAINT,
        managed=[
            mf("kubelet", T0, api_version="v1"),
            mf("kube-controller-manager", T_TAINT, api_version="v1"),
        ],
    )
    uncordon = must(record("update", tainted, uncordoned))
    assert (uncordon.summary, uncordon.manager, uncordon.manager_operation, uncordon.actor) == (
        ("uncordoned",),
        KUBECTL,
        "Update",
        "user",
    )
    assert uncordon.ts == OBSERVED  # the vanished entry's time is the cordon's, not this change's

    # The controller then removes its taint. It still owns other fields, so its entry stays with its
    # old time and nothing vanishes: the newest entry, which is the controller's.
    untainted = node(
        rv="304",
        managed=[
            mf("kubelet", T0, api_version="v1"),
            mf("kube-controller-manager", T_TAINT, api_version="v1"),
        ],
    )
    untaint = must(record("update", uncordoned, untainted))
    assert (untaint.summary, untaint.manager, untaint.actor) == (
        ("taint -node.kubernetes.io/unschedulable:NoSchedule",),
        "kube-controller-manager",
        "controller",
    )


def test_a_controller_removing_its_own_last_field_stays_the_controller() -> None:
    old = node(
        rv="310",
        taints=[{"key": "node.kubernetes.io/not-ready", "effect": "NoExecute"}],
        managed=[mf("kubelet", T1, api_version="v1"), mf("node-controller", T0, api_version="v1")],
    )
    new = node(rv="311", managed=[mf("kubelet", T1, api_version="v1")])
    rec = must(
        record("update", old, new, policy=ChangePolicy.from_config((), ("kubelet", "node-controller")))
    )
    assert (rec.manager, rec.actor) == ("node-controller", "controller")


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        # A removal: the only vanished manager made it, whatever is newer.
        (
            [mf("helm", T0), mf("kubectl", T1), mf("kube-controller-manager", "2026-12-13T11:00:00Z")],
            [mf("helm", T0), mf("kube-controller-manager", "2026-12-13T11:00:00Z")],
            ("kubectl", None, "removed"),
        ),
        # A writer took the field over from a manager that owned only it: the touched entry wins.
        (
            [mf("helm", T0), mf("kubectl-edit", T0)],
            [mf("kubectl-edit", T1)],
            ("kubectl-edit", T1, "touched"),
        ),
        # Two managers vanished: ambiguous, so the newest entry left.
        (
            [mf("a", T0), mf("b", T0), mf("helm", T1)],
            [mf("helm", T1)],
            ("helm", None, "newest"),
        ),
        # One manager's two entries (Update and Apply) vanished: still one manager.
        (
            [mf("kubectl", T0), mf("kubectl", T1, operation="Apply"), mf("helm", T0)],
            [mf("helm", T0)],
            ("kubectl", None, "removed"),
        ),
    ],
)
def test_attribution_of_a_removal_names_the_vanished_entry(
    old: list[dict[str, Any]], new: list[dict[str, Any]], expected: tuple[str, str | None, str]
) -> None:
    a = attribute(
        {"metadata": {"managedFields": old}}, {"metadata": {"managedFields": new}}, controller_managers=()
    )
    assert (a.manager, a.time, a.basis) == expected


# ---------------------------------------------------------------- what is never recorded


def test_secrets_and_never_collected_kinds_are_never_recorded() -> None:
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "db", "namespace": "shop", "uid": "s", "resourceVersion": "1"},
        "data": {"password": "c2VjcmV0"},
    }
    changed = copy.deepcopy(secret)
    changed["data"]["password"] = "b3RoZXI="  # noqa: S105 - a fake Secret that must never be recorded
    policy = ChangePolicy()
    for op, old, new in (("create", None, secret), ("update", secret, changed), ("delete", secret, None)):
        assert build_record(op, old, new, policy=policy, observed_at=OBSERVED) is None  # type: ignore[arg-type]
    lookalike = {**secret, "apiVersion": "example.dev/v1"}
    assert build_record("create", None, lookalike, policy=policy, observed_at=OBSERVED) is None
    lease = {
        "apiVersion": "coordination.k8s.io/v1",
        "kind": "Lease",
        "metadata": {"name": "l", "namespace": "x"},
    }
    assert build_record("create", None, lease, policy=policy, observed_at=OBSERVED) is None


def test_owned_objects_and_runtime_state_are_skipped() -> None:
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "web-abc",
            "namespace": "shop",
            "uid": "p",
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "ReplicaSet",
                    "name": "web-1",
                    "uid": "r",
                    "controller": True,
                }
            ],
            "managedFields": [mf("kube-controller-manager", T1, api_version="v1")],
        },
        "spec": {"containers": [{"name": "web", "image": "a"}]},
    }
    policy = ChangePolicy()
    assert build_record("create", None, pod, policy=policy, observed_at=OBSERVED) is None
    assert build_record("delete", pod, None, policy=policy, observed_at=OBSERVED) is None
    bare = copy.deepcopy(pod)
    del bare["metadata"]["ownerReferences"]
    assert (
        must(build_record("create", None, bare, policy=policy, observed_at=OBSERVED)).category == "workload"
    )
    handle = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "IPAMHandle",
        "metadata": {"name": "k8s-pod-network.abc"},
        "spec": {"handleID": "abc", "block": {"10.244.1.0/26": 1}},
    }
    assert build_record("create", None, handle, policy=policy, observed_at=OBSERVED) is None


# ---------------------------------------------------------------- ids, attribution and time


def test_ids_are_deterministic() -> None:
    old = deployment()
    new = deployment(image="registry.example/web:v2", generation=42, rv="1001")
    first, second = must(record("update", old, new)), must(record("update", old, new))
    assert first.id == second.id
    other = must(record("update", old, deployment(image="registry.example/web:v2", generation=42, rv="1002")))
    assert other.id != first.id
    assert record_id("k", "u", "create", "1") == record_id("k", "u", "create", "2")
    assert record_id("k", "u", "update", "1") != record_id("k", "u", "update", "2")
    assert record_id("k", "u", "create", None) != record_id("k", "u", "delete", None)


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        # The entry whose time moved wrote this change, even when another entry is newer.
        (
            [mf("helm", T0), mf("kube-controller-manager", "2026-12-13T11:00:00Z")],
            [mf("helm", T1), mf("kube-controller-manager", "2026-12-13T11:00:00Z")],
            ("helm", T1),
        ),
        # A relist that merged two writes: the newer touched entry wins.
        (
            [mf("helm", T0), mf("kubectl-edit", T0)],
            [mf("helm", T1), mf("kubectl-edit", "2026-12-13T10:43:00Z")],
            ("kubectl-edit", "2026-12-13T10:43:00Z"),
        ),
        # A new manager entry counts as touched.
        ([mf("helm", T0)], [mf("helm", T0), mf("kubectl-scale", T1)], ("kubectl-scale", T1)),
        # Nothing moved (same second, same manager): the newest entry, and no trusted time.
        ([mf("helm", T1)], [mf("helm", T1)], ("helm", None)),
    ],
)
def test_attribution_prefers_the_entry_this_change_touched(
    old: list[dict[str, Any]], new: list[dict[str, Any]], expected: tuple[str, str | None]
) -> None:
    a = attribute(
        {"metadata": {"managedFields": old}}, {"metadata": {"managedFields": new}}, controller_managers=()
    )
    assert (a.manager, a.time) == expected


def test_attribution_without_managed_fields_is_unknown() -> None:
    a = attribute(None, {"metadata": {}}, controller_managers=())
    assert (a.manager, a.actor) == (None, "unknown")


def test_untouched_entries_fall_back_to_the_observed_time() -> None:
    old = deployment(managed=[mf("helm", T1)])
    new = deployment(image="registry.example/web:v2", generation=42, rv="1001", managed=[mf("helm", T1)])
    rec = must(record("update", old, new))
    assert (rec.manager, rec.ts) == ("helm", OBSERVED)


def test_normalise_time() -> None:
    assert normalise_time("2026-12-13T10:42:07Z") == "2026-12-13T10:42:07Z"
    assert normalise_time("2026-12-13T12:42:07.5+02:00") == "2026-12-13T10:42:07Z"
    assert normalise_time("2026-12-13T10:42:07") is None
    assert normalise_time("yesterday") is None
    assert normalise_time(None) is None

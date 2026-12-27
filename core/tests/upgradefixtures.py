"""The clusters of scenarios S2, S3, S6 and S11 as small snapshots, each with its finding.

Trimmed from recorded runs on kind (the objects a fix touches, nothing else). The findings come from
the analyzer itself, with knowledge-base entries that have the same checks as the real ones, so a
test compares a fix with what KubePulse would really report. S1 lives in `remediationfixtures`.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import analyze
from kubepulse.snapshot.model import Snapshot

from conftest import CONTROL_PLANE, MASTER, k8s_node, make_entry, snapshot_of

LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


@dataclass(frozen=True)
class Case:
    """One finding, with everything the engine knows about it."""

    snapshot: Snapshot
    entry: KBEntry
    finding: dict[str, Any]


def case(objects: list[dict[str, Any]], entry: KBEntry, *, current: str, target: str, name: str) -> Case:
    """Analyze `objects` with `entry` and keep the finding about the object called `name`."""
    snapshot = snapshot_of(copy.deepcopy(objects), current=current)
    result = analyze(
        snapshot, [entry], target=target, include_readiness=True, generated_at="2026-12-27T00:00:00Z"
    ).to_dict()
    findings = [f for f in result["findings"] if f["object"]["name"] == name]
    assert len(findings) == 1, [f["object"] for f in result["findings"]]
    return Case(snapshot, entry, findings[0])


def owned(api_version: str, kind: str, name: str) -> list[dict[str, Any]]:
    return [{"apiVersion": api_version, "kind": kind, "name": name, "controller": True, "uid": "u"}]


def ready_pod(
    name: str, namespace: str, node: str, labels: dict[str, str], owner: tuple[str, str]
) -> dict[str, Any]:
    """A Ready pod owned by `owner` (kind, name) of the `apps` group."""
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": dict(labels),
            "ownerReferences": owned("apps/v1", *owner),
        },
        "spec": {"nodeName": node, "containers": [{"name": "server", "image": "app:1"}]},
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }


def replica_set(name: str, namespace: str, deployment: str) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "ownerReferences": owned("apps/v1", "Deployment", deployment),
        },
        "spec": {"replicas": 1, "template": {"spec": {"containers": [{"name": "server", "image": "app:1"}]}}},
    }


def nodes_131() -> list[dict[str, Any]]:
    """The three kind nodes of the 1.31 scenarios."""
    return [
        k8s_node("control-plane", {CONTROL_PLANE: ""}, [{"key": CONTROL_PLANE, "effect": "NoSchedule"}]),
        k8s_node("worker"),
        k8s_node("worker2"),
    ]


# ---------------------------------------------------------------- S11: a new taint (1.23 -> 1.24)

S11_TARGET = {"apiVersion": "apps/v1", "kind": "DaemonSet", "namespace": "s11", "name": "s11-agent"}
OLD_TOLERATION = {"key": MASTER, "operator": "Exists", "effect": "NoSchedule"}
NEW_TOLERATION = {"key": CONTROL_PLANE, "operator": "Exists", "effect": "NoSchedule"}


def s11_entry() -> KBEntry:
    entry: KBEntry = make_entry(
        "k8s-1.24-kubeadm-control-plane-taint-added",
        "toleration_missing_for_taint",
        {
            "taint": {"key": CONTROL_PLANE, "effect": "NoSchedule"},
            "nodes_gaining_taint": CONTROL_PLANE,
            "nodes_with_taint": {"key": MASTER, "effect": "NoSchedule"},
        },
    )
    return entry


def s11_objects() -> list[dict[str, Any]]:
    taint = [{"key": MASTER, "effect": "NoSchedule"}]
    labels = {"app.kubernetes.io/name": "s11-agent"}
    return [
        k8s_node("control-plane", {MASTER: "", CONTROL_PLANE: ""}, taint),
        k8s_node("worker"),
        k8s_node("worker2"),
        {
            "apiVersion": "apps/v1",
            "kind": "DaemonSet",
            "metadata": {"name": "s11-agent", "namespace": "s11"},
            "spec": {
                "selector": {"matchLabels": labels},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [{"name": "agent", "image": "app:1"}],
                        "tolerations": [dict(OLD_TOLERATION)],
                    },
                },
            },
        },
    ]


def s11() -> Case:
    return case(s11_objects(), s11_entry(), current="1.23", target="1.24", name="s11-agent")


# ---------------------------------------------------------------- S6: a budget that blocks every drain

S6_TARGET = {
    "apiVersion": "policy/v1",
    "kind": "PodDisruptionBudget",
    "namespace": "s6",
    "name": "s6-critical",
}
S6_WORKLOAD = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "s6", "name": "s6-critical"}


def pdb_entry() -> KBEntry:
    entry: KBEntry = make_entry(
        "readiness-pdb-blocks-drain", "pdb_blocks_drain", {}, version=None, trigger="any_upgrade"
    )
    return entry


def s6_objects(*, pinned: bool = True, replicas: int = 1) -> list[dict[str, Any]]:
    """`pinned`: the workload can run on `worker` only, as in the scenario."""
    label = "kubepulse.example.io/s6-pinned"
    labels = {"app.kubernetes.io/name": "s6-critical"}
    nodes = nodes_131()
    nodes[1]["metadata"]["labels"][label] = "true"
    spec: dict[str, Any] = {"containers": [{"name": "server", "image": "app:1"}]}
    if pinned:
        spec["nodeSelector"] = {label: "true"}
    return [
        *nodes,
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "s6-critical", "namespace": "s6"},
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": spec},
            },
        },
        replica_set("s6-critical-7d9f8", "s6", "s6-critical"),
        *(
            ready_pod(f"s6-critical-7d9f8-{i}", "s6", "worker", labels, ("ReplicaSet", "s6-critical-7d9f8"))
            for i in range(replicas)
        ),
        {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": {"name": "s6-critical", "namespace": "s6"},
            "spec": {"minAvailable": replicas, "selector": {"matchLabels": labels}},
            "status": {
                "disruptionsAllowed": 0,
                "currentHealthy": replicas,
                "desiredHealthy": replicas,
                "expectedPods": replicas,
            },
        },
    ]


def s6(**kwargs: Any) -> Case:
    return case(s6_objects(**kwargs), pdb_entry(), current="1.31", target="1.32", name="s6-critical")


# ---------------------------------------------------------------- S3: a fail-closed webhook with one backend

S3_TARGET = {
    "apiVersion": "admissionregistration.k8s.io/v1",
    "kind": "ValidatingWebhookConfiguration",
    "namespace": None,
    "name": "s3-fail-closed",
}
S3_BACKEND = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "s3-webhook", "name": "s3-webhook"}
S3_WEBHOOK = "pods.s3.kubepulse.example.io"


def webhook_entry() -> KBEntry:
    entry: KBEntry = make_entry(
        "readiness-webhook-fail-closed",
        "webhook_blocks_on_failure",
        {"min_ready_backends": 2, "namespaces_at_risk": ["kube-system"]},
        version=None,
        trigger="any_upgrade",
    )
    return entry


def s3_objects() -> list[dict[str, Any]]:
    labels = {"app.kubernetes.io/name": "s3-webhook"}
    pod_labels = {**labels, "pod-template-hash": "6fddd4b75f"}
    spec = {
        "affinity": {
            "podAntiAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {"labelSelector": {"matchLabels": labels}, "topologyKey": "kubernetes.io/hostname"}
                ]
            }
        },
        "containers": [
            {
                "name": "server",
                "image": "app:1",
                "readinessProbe": {"tcpSocket": {"port": 8443}},
                "resources": {"limits": {"memory": "64Mi"}},
            }
        ],
    }
    return [
        *nodes_131(),
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "s3-webhook", "namespace": "s3-webhook"},
            "spec": {"selector": labels, "ports": [{"port": 443, "targetPort": 8443}]},
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "s3-webhook", "namespace": "s3-webhook"},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": spec},
            },
        },
        replica_set("s3-webhook-6fddd4b75f", "s3-webhook", "s3-webhook"),
        ready_pod(
            "s3-webhook-6fddd4b75f-l5drz",
            "s3-webhook",
            "worker",
            pod_labels,
            ("ReplicaSet", "s3-webhook-6fddd4b75f"),
        ),
        {
            "apiVersion": "admissionregistration.k8s.io/v1",
            "kind": "ValidatingWebhookConfiguration",
            "metadata": {"name": "s3-fail-closed"},
            "webhooks": [
                {
                    "name": S3_WEBHOOK,
                    "admissionReviewVersions": ["v1"],
                    "clientConfig": {"service": {"name": "s3-webhook", "namespace": "s3-webhook"}},
                    "failurePolicy": "Fail",
                    "namespaceSelector": {},
                    "objectSelector": {},
                    "rules": [
                        {
                            "apiGroups": [""],
                            "apiVersions": ["v1"],
                            "operations": ["CREATE"],
                            "resources": ["pods"],
                            "scope": "Namespaced",
                        }
                    ],
                    "sideEffects": "None",
                }
            ],
        },
    ]


def s3(extra: list[dict[str, Any]] | None = None) -> Case:
    return case(
        [*s3_objects(), *(extra or [])],
        webhook_entry(),
        current="1.31",
        target="1.32",
        name="s3-fail-closed",
    )


# ---------------------------------------------------------------- S2: removed API versions (1.24 -> 1.25)

S2_CRONJOB = {"apiVersion": "batch/v1", "kind": "CronJob", "namespace": "s2", "name": "s2-nightly"}
S2_PSP = {
    "apiVersion": "policy/v1beta1",
    "kind": "PodSecurityPolicy",
    "namespace": None,
    "name": "s2-restricted",
}


def applied_with(api_version: str, kind: str) -> dict[str, str]:
    return {LAST_APPLIED: json.dumps({"apiVersion": api_version, "kind": kind})}


def s2_cronjob_object() -> dict[str, Any]:
    """Stored and served as batch/v1, but applied from a batch/v1beta1 manifest."""
    container = {
        "command": ["true"],
        "image": "busybox:1.36.1",
        "imagePullPolicy": "IfNotPresent",
        "name": "job",
        "resources": {},
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {
            "name": "s2-nightly",
            "namespace": "s2",
            "labels": {"app.kubernetes.io/part-of": "kubepulse-scenarios"},
            "annotations": applied_with("batch/v1beta1", "CronJob"),
            "uid": "67774099",
            "resourceVersion": "770",
            "generation": 1,
        },
        "spec": {
            "concurrencyPolicy": "Allow",
            "jobTemplate": {
                "spec": {"template": {"spec": {"containers": [container], "restartPolicy": "OnFailure"}}}
            },
            "schedule": "0 3 * * *",
            "suspend": True,
        },
        "status": {},
    }


def s2_psp_object() -> dict[str, Any]:
    return {
        "apiVersion": "policy/v1beta1",
        "kind": "PodSecurityPolicy",
        "metadata": {
            "name": "s2-restricted",
            "labels": {"app.kubernetes.io/part-of": "kubepulse-scenarios"},
            "annotations": applied_with("policy/v1beta1", "PodSecurityPolicy"),
        },
        "spec": {
            "allowPrivilegeEscalation": False,
            "requiredDropCapabilities": ["ALL"],
            "runAsUser": {"rule": "MustRunAsNonRoot"},
            "volumes": ["configMap", "emptyDir", "secret"],
        },
    }


def _removed(kind: str, group: str, replacement: str | None) -> KBEntry:
    params = {"group": group, "version": "v1beta1", "kind": kind}
    if replacement is not None:
        params["replacement"] = replacement
    entry: KBEntry = make_entry(
        f"k8s-1.25-kube-apiserver-{kind.lower()}-{group}-v1beta1-removed",
        "api_removed",
        params,
        version="1.25",
        change_type="api_removed",
    )
    return entry


def s2_cronjob() -> Case:
    objects = [*nodes_131(), s2_cronjob_object(), s2_psp_object()]
    entry = _removed("CronJob", "batch", "batch/v1")
    return case(objects, entry, current="1.24", target="1.25", name="s2-nightly")


def s2_psp() -> Case:
    objects = [*nodes_131(), s2_cronjob_object(), s2_psp_object()]
    entry = _removed("PodSecurityPolicy", "policy", None)
    return case(objects, entry, current="1.24", target="1.25", name="s2-restricted")

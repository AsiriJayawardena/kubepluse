"""Shared test data: realistic raw objects seeded with canary secrets that must never reach disk."""

from __future__ import annotations

import base64
import functools
import json
from pathlib import Path
from typing import Any

import pytest

# Paths for every test, whatever folder it lives in: never build one from a test file's __file__.
DATA_DIR = Path(__file__).parent / "data"
TESTS_DIR = Path(__file__).resolve().parent
CORE_DIR = TESTS_DIR.parent
PACKAGE_DIR = CORE_DIR / "kubepulse"
REPO_ROOT = CORE_DIR.parent

# For a core that runs its retention job at the start: the test data has fixed dates and gets older every day.
KEEP_ALL: dict[str, Any] = {
    "audit": {"retentionDays": 36500},
    "core": {"changes": {"retentionDays": 36500}},
}

# Canary values. None of them, nor their base64 forms, may appear in any written snapshot file.
CANARIES = (
    "CANARY-secret-data-7f3a",
    "CANARY-string-data-91bc",
    "CANARY-env-value-pod-22aa",
    "CANARY-env-value-cronjob-83de",
    "CANARY-env-value-crd-5c01",
    "CANARY-env-value-init-6d02",
    "CANARY-env-value-ephemeral-7e03",
    "CANARY-configmap-data-4b10",
    "CANARY-configmap-binary-0c0c",
    "CANARY-last-applied-a1a1",
    "CANARY-managed-fields-b2b2",
    "CANARY-event-message-c3c3",
    "CANARY-lease-holder-d4d4",
    "CANARY-endpoint-ip-e5e5",
    "CANARY-controllerrevision-f6f6",
    "CANARY-list-secret-0a0a",
    "CANARY-typed-list-secret-1b1b",
    "CANARY-metrics-2c2c",
    "CANARY-componentstatus-3d3d",
    "CANARY-endpointslice-4e4e",
    "CANARY-events-k8s-io-5f5f",
)


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def all_canary_forms() -> list[str]:
    return [*CANARIES, *(b64(c) for c in CANARIES)]


def node(name: str, *, control_plane: bool = False, version: str = "v1.23.17") -> dict[str, Any]:
    labels = {"kubernetes.io/hostname": name, "kubernetes.io/os": "linux"}
    if control_plane:
        labels["node-role.kubernetes.io/master"] = ""
        labels["node-role.kubernetes.io/control-plane"] = ""
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "labels": labels, "creationTimestamp": "2026-12-11T10:00:00Z"},
        "spec": {"podCIDR": "10.244.0.0/24"},
        "status": {
            "nodeInfo": {
                "kubeletVersion": version,
                "containerRuntimeVersion": "containerd://1.7.24",
                "kernelVersion": "6.8.0-45-generic",
                "osImage": "Debian GNU/Linux 12 (bookworm)",
            }
        },
    }


def last_applied(obj: dict[str, Any]) -> str:
    return json.dumps(obj)


def sample_raw_objects() -> list[dict[str, Any]]:
    """A small raw 'cluster' in arbitrary order, as a careless producer might pass it."""
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "db", "namespace": "shop"},
        "type": "Opaque",
        "data": {"password": b64(CANARIES[0])},
        "stringData": {"token": CANARIES[1]},
    }
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "web-1",
            "namespace": "shop",
            "managedFields": [
                {
                    "manager": "kubectl-client-side-apply",
                    "operation": "Update",
                    "apiVersion": "v1",
                    "time": "2026-12-11T10:00:00Z",
                    "fieldsType": "FieldsV1",
                    "fieldsV1": {"f:metadata": {"f:annotations": {CANARIES[10]: {}}}},
                }
            ],
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": last_applied(
                    {
                        "apiVersion": "v1",
                        "kind": "Pod",
                        "spec": {
                            "containers": [{"name": "web", "env": [{"name": "X", "value": CANARIES[9]}]}]
                        },
                    }
                ),
                "team": "shop",
            },
        },
        "spec": {
            "nodeName": "worker-1",
            "initContainers": [
                {"name": "init", "image": "busybox", "env": [{"name": "I", "value": CANARIES[5]}]}
            ],
            "containers": [
                {
                    "name": "web",
                    "image": "nginx:1.27",
                    "env": [
                        {"name": "PLAIN", "value": CANARIES[2]},
                        {
                            "name": "FROM_SECRET",
                            "valueFrom": {"secretKeyRef": {"name": "db", "key": "password"}},
                        },
                    ],
                }
            ],
            "ephemeralContainers": [
                {"name": "debug", "image": "busybox", "env": [{"name": "E", "value": CANARIES[6]}]}
            ],
        },
    }
    cronjob = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "report", "namespace": "shop"},
        "spec": {
            "schedule": "0 * * * *",
            "jobTemplate": {
                "spec": {
                    "template": {
                        "spec": {
                            "restartPolicy": "Never",
                            "containers": [
                                {
                                    "name": "report",
                                    "image": "report:1",
                                    "env": [{"name": "K", "value": CANARIES[3]}],
                                }
                            ],
                        }
                    }
                }
            },
        },
    }
    crd_with_template = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Rollout",
        "metadata": {"name": "canary", "namespace": "shop"},
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"name": "app", "image": "app:2", "env": [{"name": "C", "value": CANARIES[4]}]}
                    ]
                }
            }
        },
    }
    configmap_private = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "app-settings", "namespace": "shop"},
        "data": {"b.properties": CANARIES[7], "a.json": "{}"},
        "binaryData": {"blob.bin": b64(CANARIES[8])},
    }
    configmap_kube_proxy = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "kube-proxy", "namespace": "kube-system"},
        "data": {"config.conf": "mode: iptables\n"},
    }
    configmap_kubelet_versioned = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "kubelet-config-1.23", "namespace": "kube-system"},
        "data": {"kubelet": "cgroupDriver: systemd\n"},
    }
    configmap_calico = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "calico-config", "namespace": "kube-system"},
        "data": {"veth_mtu": "1440"},
    }
    configmap_fake_calico = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "calico-config", "namespace": "shop"},
        "data": {"veth_mtu": "workload-owned"},
    }
    bgppeer = {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
        "metadata": {
            "name": "peer-with-route-reflectors",
            "annotations": {
                "kubectl.kubernetes.io/last-applied-configuration": last_applied(
                    {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "spec": {}}
                )
            },
        },
        "spec": {"nodeSelector": "all()", "peerSelector": "has(node-role.kubernetes.io/master)"},
    }
    event = {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {"name": "web-1.1", "namespace": "shop"},
        "message": CANARIES[11],
    }
    events_k8s_io = {
        "apiVersion": "events.k8s.io/v1",
        "kind": "Event",
        "metadata": {"name": "web-1.2", "namespace": "shop"},
        "note": CANARIES[20],
    }
    lease = {
        "apiVersion": "coordination.k8s.io/v1",
        "kind": "Lease",
        "metadata": {"name": "kube-scheduler", "namespace": "kube-system"},
        "spec": {"holderIdentity": CANARIES[12]},
    }
    endpoints = {
        "apiVersion": "v1",
        "kind": "Endpoints",
        "metadata": {"name": "web", "namespace": "shop"},
        "subsets": [{"addresses": [{"ip": CANARIES[13]}]}],
    }
    endpointslice = {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": {"name": "web-abc", "namespace": "shop"},
        "endpoints": [{"addresses": [CANARIES[19]]}],
    }
    revision = {
        "apiVersion": "apps/v1",
        "kind": "ControllerRevision",
        "metadata": {"name": "ds-1", "namespace": "kube-system"},
        "data": {"spec": {"template": {"metadata": {"annotations": {"x": CANARIES[14]}}}}},
        "revision": 1,
    }
    component_status = {
        "apiVersion": "v1",
        "kind": "ComponentStatus",
        "metadata": {"name": "etcd-0"},
        "conditions": [{"message": CANARIES[18]}],
    }
    pod_metrics = {
        "apiVersion": "metrics.k8s.io/v1beta1",
        "kind": "PodMetrics",
        "metadata": {"name": "web-1", "namespace": "shop"},
        "containers": [{"name": CANARIES[17], "usage": {"cpu": "1m"}}],
    }
    generic_list = {
        "apiVersion": "v1",
        "kind": "List",
        "metadata": {},
        "items": [
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": "listed", "namespace": "shop"},
                "data": {"k": b64(CANARIES[15])},
            },
            {
                "apiVersion": "v1",
                "kind": "List",
                "items": [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "shop"}}],
            },
        ],
    }
    typed_secret_list = {
        "apiVersion": "v1",
        "kind": "SecretList",
        "metadata": {"resourceVersion": "1"},
        "items": [{"metadata": {"name": "raw", "namespace": "shop"}, "data": {"k": b64(CANARIES[16])}}],
    }
    return [
        pod,
        secret,
        node("worker-1"),
        cronjob,
        configmap_private,
        bgppeer,
        event,
        events_k8s_io,
        node("cp-1", control_plane=True),
        lease,
        configmap_kube_proxy,
        endpoints,
        endpointslice,
        crd_with_template,
        revision,
        configmap_kubelet_versioned,
        component_status,
        pod_metrics,
        configmap_calico,
        configmap_fake_calico,
        generic_list,
        typed_secret_list,
    ]


# ---------------------------------------------------------------- analyzer helpers (Phase 1)

SCHEMA_PATH = DATA_DIR / "kb-entry.schema.json"
TEST_KB = DATA_DIR / "kb"
S1_ID = "k8s-1.24-kubeadm-master-label-removed"
S1_POSITIVE = TEST_KB / "fixtures" / S1_ID / "positive"
S1_NEGATIVE = TEST_KB / "fixtures" / S1_ID / "negative"
MASTER = "node-role.kubernetes.io/master"
CONTROL_PLANE = "node-role.kubernetes.io/control-plane"


def kb_entry_dict(
    entry_id: str,
    kind: str,
    params: dict[str, Any],
    *,
    severity: str = "high",
    version: str | None = "1.24",
    trigger: str | None = None,
    change_type: str = "behavior_changed",
    component: str = "kubernetes",
    message: str = "{object}: {detail}",
) -> dict[str, Any]:
    """A schema-valid KB entry mapping (fixtures paths point at the test-local S1 fixtures)."""
    applies: dict[str, Any] = {}
    if version is not None:
        applies["version"] = version
    if trigger is not None:
        applies["trigger"] = trigger
    return {
        "id": entry_id,
        "title": f"Test entry {entry_id}",
        "component": component,
        "change_type": change_type,
        "applies": applies,
        "severity": severity,
        "check": {"kind": kind, "params": params},
        "message": message,
        "remediation_hint": "Test remediation hint.",
        "sources": [
            {
                "url": "https://example.invalid/changelog",
                "kind": "changelog",
                "quote": "A quote of at least ten characters.",
                "retrieved": "2026-12-12",
            }
        ],
        "review": {"status": "draft"},
        "fixtures": {
            "positive": f"fixtures/{S1_ID}/positive",
            "negative": f"fixtures/{S1_ID}/negative",
        },
    }


@functools.cache
def _validator() -> Any:
    from kubepulse.kb.loader import load_schema

    return load_schema(SCHEMA_PATH)


def make_entry(entry_id: str, kind: str, params: dict[str, Any], **kwargs: Any) -> Any:
    """A `KBEntry`, validated against the test copy of the schema first."""
    from kubepulse.kb.model import KBEntry

    raw = kb_entry_dict(entry_id, kind, params, **kwargs)
    errors = [e.message for e in _validator().iter_errors(raw)]
    assert not errors, errors
    return KBEntry.from_dict(raw)


def k8s_node(
    name: str, labels: dict[str, str] | None = None, taints: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "labels": {"kubernetes.io/hostname": name, **(labels or {})}},
        "spec": {},
    }
    if taints:
        obj["spec"]["taints"] = taints
    return obj


def cp_node(name: str = "cp-1", *, taint_master: bool = True) -> dict[str, Any]:
    taints = [{"key": MASTER, "effect": "NoSchedule"}] if taint_master else None
    return k8s_node(name, {MASTER: "", CONTROL_PLANE: ""}, taints)


def workload(
    kind: str,
    name: str,
    pod_spec: dict[str, Any],
    *,
    namespace: str = "default",
    owner: tuple[str, str, str] | None = None,
) -> dict[str, Any]:
    """A workload object of `kind` with `pod_spec`; `owner` is (apiVersion, kind, name) of its controller."""
    groups = {
        "Pod": "v1",
        "Deployment": "apps/v1",
        "DaemonSet": "apps/v1",
        "StatefulSet": "apps/v1",
        "ReplicaSet": "apps/v1",
        "Job": "batch/v1",
        "CronJob": "batch/v1",
    }
    spec = {"containers": [{"name": "c", "image": "busybox:1.36"}], **pod_spec}
    obj: dict[str, Any] = {
        "apiVersion": groups[kind],
        "kind": kind,
        "metadata": {"name": name, "namespace": namespace},
    }
    if kind == "Pod":
        obj["spec"] = spec
    elif kind == "CronJob":
        obj["spec"] = {"schedule": "* * * * *", "jobTemplate": {"spec": {"template": {"spec": spec}}}}
    else:
        obj["spec"] = {"template": {"spec": spec}}
    if owner is not None:
        api_version, owner_kind, owner_name = owner
        obj["metadata"]["ownerReferences"] = [
            {
                "apiVersion": api_version,
                "kind": owner_kind,
                "name": owner_name,
                "controller": True,
                "uid": "u",
            }
        ]
    return obj


def bgppeer(
    name: str, peer_selector: str | None, *, group: str = "crd.projectcalico.org/v1"
) -> dict[str, Any]:
    spec: dict[str, Any] = {"nodeSelector": "all()"}
    if peer_selector is not None:
        spec["peerSelector"] = peer_selector
    return {"apiVersion": group, "kind": "BGPPeer", "metadata": {"name": name}, "spec": spec}


def snapshot_of(objects: list[dict[str, Any]], *, current: str = "1.23") -> Any:
    """An in-memory fixture-form snapshot of `objects` (reduced and sorted like a real one)."""
    from kubepulse.snapshot.formats import FORMAT
    from kubepulse.snapshot.model import Snapshot, SnapshotMeta
    from kubepulse.snapshot.writer import build_payload

    payload = build_payload(objects)
    meta = SnapshotMeta(format=FORMAT, id=payload.id, source="fixture", current_version=current)
    return Snapshot(meta=meta, objects=tuple(payload.objects), nodefacts=(), form="fixture")


def assert_no_canaries(directory: Path) -> None:
    """No canary value (raw or base64) appears in any file under `directory`."""
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        content = path.read_bytes().decode("utf-8")
        for canary in all_canary_forms():
            assert canary not in content, f"{canary} leaked into {path.name}"


@pytest.fixture
def raw_objects() -> list[dict[str, Any]]:
    return sample_raw_objects()

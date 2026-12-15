"""Recorded-style objects for the change-journal tests.

Objects are written as the API server returns them (raw, with managedFields and status) and go
through the same reduction and hidden-value digests as the cluster cache (`ingest_with_digests`),
so a test sees exactly what the journal sees in core.

Manager names below are illustrative inputs for attribution, not a claim about which name a given
tool writes into managedFields.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from kubepulse.changes.record import ChangePolicy, ChangeRecord, Op, build_record
from kubepulse.service.cache import ingest_with_digests
from kubepulse.service.discovery import ApiResource

from kubefake import resource_for

T0 = "2026-12-13T10:00:00Z"
T1 = "2026-12-13T10:42:07Z"
OBSERVED = "2026-12-13T10:42:08Z"

# Canary values: none may appear in any change record, store row, API response or SSE payload.
ENV_CANARY = "CANARY-journal-env-71c2"
ENV_CANARY_2 = "CANARY-journal-env-new-88d1"
CM_CANARY = "CANARY-journal-configmap-3e9f"
CM_CANARY_2 = "CANARY-journal-configmap-new-5a40"
TOKEN_CANARY = "eyJhbGciOiJIUzI1NiJ9.CANARY-journal-annotation-token-9b7e.c2lnbmF0dXJl"  # noqa: S105 - canary
TOKEN_CANARY_2 = "eyJhbGciOiJIUzI1NiJ9.CANARY-journal-annotation-token-new-0d13.c2lnbmF0dXJl"  # noqa: S105 - canary
ARG_CANARY = "CANARY-journal-arg-password-6f21"
JOURNAL_CANARIES = (
    ENV_CANARY,
    ENV_CANARY_2,
    CM_CANARY,
    CM_CANARY_2,
    TOKEN_CANARY,
    TOKEN_CANARY_2,
    ARG_CANARY,
)


def mf(manager: str, time: str, operation: str = "Update", api_version: str = "apps/v1") -> dict[str, Any]:
    return {
        "manager": manager,
        "operation": operation,
        "apiVersion": api_version,
        "time": time,
        "fieldsType": "FieldsV1",
        "fieldsV1": {"f:spec": {}},
    }


def deployment(
    *,
    name: str = "web",
    namespace: str = "shop",
    image: str = "registry.example/web:v1",
    generation: int = 41,
    rv: str = "1000",
    replicas: int = 3,
    managed: list[dict[str, Any]] | None = None,
    labels: Mapping[str, str] | None = None,
    annotations: Mapping[str, str] | None = None,
    env: list[dict[str, Any]] | None = None,
    memory: str = "256Mi",
    status: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "uid": f"uid-{namespace}-{name}",
            "resourceVersion": rv,
            "generation": generation,
            "labels": dict(labels if labels is not None else {"app": name}),
            "annotations": dict(
                annotations if annotations is not None else {"deployment.kubernetes.io/revision": "7"}
            ),
            "managedFields": managed
            if managed is not None
            else [mf("kubectl-client-side-apply", T0), mf("kube-controller-manager", T0)],
        },
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name}},
                "spec": {
                    "containers": [
                        {
                            "name": name,
                            "image": image,
                            "env": env if env is not None else [{"name": "PLAIN", "value": ENV_CANARY}],
                            "resources": {"limits": {"memory": memory}},
                        }
                    ]
                },
            },
        },
        "status": dict(status if status is not None else {"replicas": replicas, "readyReplicas": replicas}),
    }


def configmap(
    name: str,
    data: Mapping[str, str],
    *,
    namespace: str = "shop",
    rv: str = "500",
    managed: list[dict[str, Any]] | None = None,
    annotations: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "name": name,
        "namespace": namespace,
        "uid": f"uid-cm-{namespace}-{name}",
        "resourceVersion": rv,
        "managedFields": managed if managed is not None else [mf("helm", T0, api_version="v1")],
    }
    if annotations is not None:
        metadata["annotations"] = dict(annotations)
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata, "data": dict(data)}


def node(
    name: str = "worker-1",
    *,
    rv: str = "300",
    labels: Mapping[str, str] | None = None,
    unschedulable: bool = False,
    taints: list[dict[str, Any]] | None = None,
    kubelet: str = "v1.23.17",
    ready: str = "True",
    managed: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    spec: dict[str, Any] = {"podCIDR": "10.244.1.0/24"}
    if unschedulable:
        spec["unschedulable"] = True
    if taints:
        spec["taints"] = taints
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": name,
            "uid": f"uid-node-{name}",
            "resourceVersion": rv,
            "labels": dict(labels if labels is not None else {"kubernetes.io/hostname": name}),
            "annotations": {"node.alpha.kubernetes.io/ttl": "0"},
            "managedFields": managed if managed is not None else [mf("kubelet", T0, api_version="v1")],
        },
        "spec": spec,
        "status": {
            "conditions": [{"type": "Ready", "status": ready, "lastHeartbeatTime": T0}],
            "nodeInfo": {"kubeletVersion": kubelet, "containerRuntimeVersion": "containerd://1.7.24"},
        },
    }


def touch(obj: Mapping[str, Any], *, rv: str, managed: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A copy with a new resourceVersion (and managedFields, if given), as the server returns it."""
    out = copy.deepcopy(dict(obj))
    out["metadata"]["resourceVersion"] = rv
    if managed is not None:
        out["metadata"]["managedFields"] = managed
    return out


def reduced(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    resource: ApiResource = resource_for(raw)
    obj, digests = ingest_with_digests(resource, raw)
    assert obj is not None
    return obj, digests


def record(
    op: Op,
    old_raw: Mapping[str, Any] | None,
    new_raw: Mapping[str, Any] | None,
    *,
    policy: ChangePolicy | None = None,
) -> ChangeRecord | None:
    """`build_record` on objects reduced exactly as the cache reduces them."""
    old, old_digests = reduced(old_raw) if old_raw is not None else (None, {})
    new, new_digests = reduced(new_raw) if new_raw is not None else (None, {})
    return build_record(
        op,
        old,
        new,
        policy=policy or ChangePolicy(),
        observed_at=OBSERVED,
        old_digests=old_digests,
        new_digests=new_digests,
    )

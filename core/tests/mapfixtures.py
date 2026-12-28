"""Objects and a filled cluster cache for the tests of the cluster map (`GET /map`).

`cache_of(*objects)` holds what an informer would have listed, after the same reduction. The makers
below write the few fields the map reads, plus some it must never show (`CANARY`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from incidentfixtures import at, ts
from kubepulse.service.cache import ClusterCache
from kubepulse.service.clustermap import Built, MapInputs, build_map
from kubepulse.service.discovery import ApiResource

LW = frozenset({"list", "watch"})
CANARY = "CANARY-map-5b0e"
RESOURCES = (
    ApiResource("", "v1", "pods", "Pod", True, LW),
    ApiResource("", "v1", "nodes", "Node", False, LW),
    ApiResource("", "v1", "services", "Service", True, LW),
    ApiResource("apps", "v1", "deployments", "Deployment", True, LW),
    ApiResource("apps", "v1", "replicasets", "ReplicaSet", True, LW),
    ApiResource("apps", "v1", "statefulsets", "StatefulSet", True, LW),
    ApiResource("apps", "v1", "daemonsets", "DaemonSet", True, LW),
    ApiResource("batch", "v1", "jobs", "Job", True, LW),
    ApiResource("batch", "v1", "cronjobs", "CronJob", True, LW),
    ApiResource("networking.k8s.io", "v1", "ingresses", "Ingress", True, LW),
    ApiResource("policy", "v1", "poddisruptionbudgets", "PodDisruptionBudget", True, LW),
    ApiResource(
        "admissionregistration.k8s.io",
        "v1",
        "validatingwebhookconfigurations",
        "ValidatingWebhookConfiguration",
        False,
        LW,
    ),
)
NAMES = {(r.group, r.kind): r.name for r in RESOURCES}


def fill(
    cache: ClusterCache,
    objects: Iterable[Mapping[str, Any]],
    known: bool = False,
    refused: Iterable[str] = (),
) -> None:
    """List `objects` into `cache`, as the informers do. `known`: its resources are registered already.
    `refused`: names of resources core may not list."""
    grouped: dict[str, list[Mapping[str, Any]]] = {r.name: [] for r in RESOURCES}
    for obj in objects:
        group = str(obj["apiVersion"]).rpartition("/")[0]
        grouped[NAMES[(group, str(obj["kind"]))]].append(obj)
    for resource in RESOURCES:
        if not known or not cache.has_resource(resource.name):
            cache.register(resource)
        if resource.name in refused:
            cache.mark_failed(resource.name, "forbidden")
        else:
            cache.replace(resource.name, grouped[resource.name])
    cache.discovered = True


def cache_of(*objects: Mapping[str, Any], refused: Iterable[str] = ()) -> ClusterCache:
    cache = ClusterCache()
    fill(cache, objects, refused=refused)
    return cache


def built(*objects: Mapping[str, Any], now: float = 0, refused: Iterable[str] = (), **inputs: Any) -> Built:
    return build_map(MapInputs(cache=cache_of(*objects, refused=refused), now=at(now), **inputs))


def document(result: Built) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(result.answer.body)
    return out


def the_map(*objects: Mapping[str, Any], now: float = 0, **inputs: Any) -> dict[str, Any]:
    return document(built(*objects, now=now, **inputs))


def named(rows: Iterable[Mapping[str, Any]], name: str) -> Mapping[str, Any]:
    """The one row with this name."""
    [row] = [r for r in rows if r["name"] == name]
    return row


# ---------------------------------------------------------------- objects


def owner(kind: str, name: str, api_version: str = "apps/v1") -> list[dict[str, Any]]:
    return [{"apiVersion": api_version, "kind": kind, "name": name, "uid": f"uid-{name}", "controller": True}]


def make_node(
    name: str,
    *,
    cordoned: bool = False,
    ready: str = "True",
    zone: str | None = None,
    pool: str | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    labels = {"kubernetes.io/hostname": name}
    if zone:
        labels["topology.kubernetes.io/zone"] = zone
    if pool:
        labels["cloud.google.com/gke-nodepool"] = pool
    if role:
        labels[f"node-role.kubernetes.io/{role}"] = ""
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "labels": labels},
        "spec": {"unschedulable": True} if cordoned else {},
        "status": {
            "conditions": [{"type": "Ready", "status": ready, "message": f"kubelet: {CANARY}"}],
            "nodeInfo": {"kubeletVersion": "v1.34.2"},
        },
    }


def make_pod(
    name: str,
    node: str | None = "worker-1",
    *,
    namespace: str = "shop",
    app: str = "web",
    controller: tuple[str, ...] | None = ("StatefulSet",),
    ready: bool = True,
    phase: str = "Running",
    created: float = -3600,
    deleting: bool = False,
    waiting: str | None = None,
    exit_code: int | None = None,
    init: bool = False,
    restarts: int = 0,
    unschedulable: str | None = None,
    priority: str | None = None,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """`controller`: the kind, then its apiVersion when it is not `apps/v1`; its name is `app`. `init`: the
    waiting or ended container is an init container."""
    metadata: dict[str, Any] = {
        "name": name,
        "namespace": namespace,
        "creationTimestamp": ts(created),
        "labels": dict(labels if labels is not None else {"app": app}),
    }
    if controller:
        metadata["ownerReferences"] = owner(controller[0], app, *controller[1:])
    if deleting:
        metadata["deletionTimestamp"] = ts(0)
    state: dict[str, Any] = {"running": {}}
    if waiting:
        state = {"waiting": {"reason": waiting, "message": f"{waiting}: {CANARY}"}}
    if exit_code is not None:
        state = {"terminated": {"reason": "Error", "exitCode": exit_code, "message": CANARY}}
    conditions = [
        {
            "type": "Ready",
            "status": "True" if ready else "False",
            "reason": None if ready else "ContainersNotReady",
            "message": f"containers with unready status: [{CANARY}]",
        }
    ]
    if unschedulable:
        conditions = [
            {"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": unschedulable}
        ]
    main = {"name": "main", "image": f"registry/{CANARY}:v1", "ready": ready, "restartCount": restarts}
    status: dict[str, Any] = {"phase": phase, "conditions": conditions}
    if not unschedulable:
        status["containerStatuses"] = [{**main, "state": {} if init else state}]
    if init:
        status["initContainerStatuses"] = [{**main, "name": "init", "state": state}]
    spec: dict[str, Any] = {
        "containers": [
            {
                "name": "main",
                "image": f"registry/{CANARY}:v1",
                "env": [{"name": "PASSWORD", "value": CANARY}],
                "envFrom": [{"secretRef": {"name": f"{CANARY}-env"}}],
            }
        ],
        "volumes": [{"name": "tls", "secret": {"secretName": f"{CANARY}-tls"}}],
        "imagePullSecrets": [{"name": f"{CANARY}-pull"}],
    }
    if node:
        spec["nodeName"] = node
    if priority:
        spec["priorityClassName"] = priority
    return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec, "status": status}


def workload(
    kind: str,
    name: str = "web",
    *,
    namespace: str = "shop",
    want: int = 1,
    have: int = 1,
    controller: tuple[str, ...] | None = None,
    status: Mapping[str, Any] | None = None,
    **spec: Any,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"name": name, "namespace": namespace}
    if controller:
        metadata["ownerReferences"] = owner(*controller)
    counted: dict[str, Any] = {"readyReplicas": have, "availableReplicas": have, "updatedReplicas": want}
    if kind == "DaemonSet":
        counted = {
            "desiredNumberScheduled": want,
            "numberReady": have,
            "numberAvailable": have,
            "updatedNumberScheduled": want,
        }
    template = {"spec": {"containers": [{"name": "main", "env": [{"name": "TOKEN", "value": CANARY}]}]}}
    return {
        "apiVersion": "batch/v1" if kind in ("Job", "CronJob") else "apps/v1",
        "kind": kind,
        "metadata": metadata,
        "spec": {"template": template, **({} if kind == "DaemonSet" else {"replicas": want}), **spec},
        "status": dict(status) if status is not None else counted,
    }


def make_service(name: str = "web", app: str | None = "web", **spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": "shop"},
        "spec": {"type": "ClusterIP", **({"selector": {"app": app}} if app else {}), **spec},
    }


def ingress(*backends: str, hosts: Iterable[str] = ("shop.example",), **spec: Any) -> dict[str, Any]:
    paths = [{"path": f"/{b}", "backend": {"service": {"name": b, "port": {"number": 80}}}} for b in backends]
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": {"name": "front", "namespace": "shop"},
        "spec": {
            "tls": [{"hosts": list(hosts), "secretName": f"{CANARY}-certificate"}],
            "rules": [{"host": h, "http": {"paths": paths}} for h in hosts],
            **spec,
        },
    }


def budget(name: str = "web", app: str = "web", *, allowed: int | None = None, **spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": name, "namespace": "shop"},
        "spec": {"selector": {"matchLabels": {"app": app}}, **(spec or {"minAvailable": 1})},
        "status": {} if allowed is None else {"disruptionsAllowed": allowed},
    }


def webhook(
    *services: str, policy: str | None = "Fail", url: str | None = None, groups: tuple[str, ...] = ("",)
) -> dict[str, Any]:
    clients: list[dict[str, Any]] = [{"service": {"namespace": "shop", "name": s}} for s in services]
    if url:
        clients.append({"url": url})
    return {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingWebhookConfiguration",
        "metadata": {"name": "policy"},
        "webhooks": [
            {
                "name": f"check-{n}.shop.example",
                "clientConfig": {**client, "caBundle": CANARY},
                "rules": [{"operations": ["CREATE"], "apiGroups": list(groups), "resources": ["pods"]}],
                **({"failurePolicy": policy} if policy else {}),
            }
            for n, client in enumerate(clients)
        ],
    }


# ---------------------------------------------------------------- what the store holds


def finding(object_key: str, severity: str = "high", number: int = 1, **extra: Any) -> dict[str, Any]:
    head = {"id": f"f_{number:016d}", "kb_id": f"kb-{number}", "severity": severity, "object_key": object_key}
    return {**head, **extra}


def node_set_finding(object_key: str, before: list[str], after: list[str], **evidence: Any) -> dict[str, Any]:
    return finding(
        object_key,
        "critical",
        field="spec.nodeSelector",
        target_version="1.24",
        evidence={"before": before, "after": after, **evidence},
    )


def incident(entity_key: str, number: int = 1, **values: Any) -> dict[str, Any]:
    kind = {"/Node": "node"}.get(entity_key[:5], "workload" if entity_key else "cluster")
    return {
        "id": f"i_{number:016d}",
        "type": "image_pull",
        "severity": "high",
        "entity_kind": kind,
        "entity_key": entity_key,
        **values,
    }


def watched(upgraded: list[str], pending: list[str], **values: Any) -> dict[str, Any]:
    return {
        "id": "r_0000000000000001",
        "from_version": "1.34",
        "to_version": "1.35",
        "started_at": ts(-900),
        "cohorts": {"upgraded": upgraded, "pending": pending},
        "action": "continue",
        **values,
    }

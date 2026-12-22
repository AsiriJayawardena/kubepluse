"""Recorded-style objects for the incident tests (data-formats §9).

Pods, Nodes and Events are written as the API server returns them and parsed with the library's own
parsers. Change records go through the same reduction and hidden-value digests as the cluster cache
(`reduce_object` + `hidden_digests`, as `service.cache.ingest_with_digests` does), so a test sees
exactly what the journal records in core.

Messages are typical kubelet, scheduler and node-controller texts; manager names are illustrative
inputs for attribution, not claims about what a given tool writes into managedFields.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from kubepulse.changes.hidden import hidden_digests
from kubepulse.changes.record import ChangePolicy, ChangeRecord, Op, build_record
from kubepulse.incidents import (
    EventRecord,
    NodeState,
    PodState,
    event_from_object,
    node_from_object,
    pod_from_object,
)
from kubepulse.snapshot.reduce import reduce_object

T0 = datetime(2026, 12, 17, 10, 0, 0, tzinfo=UTC)
REGISTRY = "kind-registry:5000"

# Canary values: none may appear in any pack item (sent or real) or incident document.
ENV_CANARY = "CANARY-incident-env-4d1e"
ENV_CANARY_2 = "CANARY-incident-env-new-9a3c"
CM_CANARY = "CANARY-incident-configmap-77b0"

NOT_FOUND = (
    f'rpc error: code = NotFound desc = failed to pull and unpack image "{REGISTRY}/s14-web:v2": '
    f'failed to resolve reference "{REGISTRY}/s14-web:v2": {REGISTRY}/s14-web:v2: not found'
)
BACKOFF_PULL = f'Back-off pulling image "{REGISTRY}/s14-web:v2"'
TAINT_MESSAGE = (
    "0/3 nodes are available: 1 node(s) had untolerated taint {node-role.kubernetes.io/control-plane: }, "
    "2 node(s) had untolerated taint {dedicated: gpu}. preemption: 0/3 nodes are available: "
    "3 Preemption is not helpful for scheduling."
)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def ts(seconds: float) -> str:
    return at(seconds).strftime("%Y-%m-%dT%H:%M:%SZ")


def mf(manager: str, time: str, operation: str = "Update", api_version: str = "apps/v1") -> dict[str, Any]:
    return {"manager": manager, "operation": operation, "apiVersion": api_version, "time": time}


# ---------------------------------------------------------------- workloads


def deployment(
    name: str = "s14-web",
    namespace: str = "s14",
    *,
    image: str = f"{REGISTRY}/s14-web:v1",
    generation: int = 1,
    rv: str = "100",
    replicas: int = 3,
    available: int = 3,
    env: list[dict[str, Any]] | None = None,
    configmap: str | None = None,
    managed: list[dict[str, Any]] | None = None,
    tolerations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    container: dict[str, Any] = {
        "name": "web",
        "image": image,
        "env": env if env is not None else [{"name": "MODE", "value": ENV_CANARY}],
        "readinessProbe": {"httpGet": {"path": "/healthz", "port": 8080}},
    }
    spec: dict[str, Any] = {"containers": [container]}
    if configmap:
        spec["volumes"] = [{"name": "config", "configMap": {"name": configmap}}]
        container["volumeMounts"] = [{"name": "config", "mountPath": "/etc/s14"}]
    if tolerations:
        spec["tolerations"] = tolerations
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "uid": f"uid-{namespace}-{name}",
            "resourceVersion": rv,
            "generation": generation,
            "labels": {"app": name},
            "managedFields": managed if managed is not None else [mf("kubectl-client-side-apply", ts(-3600))],
        },
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {"app": name}},
            "template": {"metadata": {"labels": {"app": name}}, "spec": spec},
        },
        "status": {"replicas": replicas, "readyReplicas": available, "availableReplicas": available},
    }


def bump(
    obj: Mapping[str, Any], *, rv: str, managed: list[dict[str, Any]], generation: int | None = None
) -> dict[str, Any]:
    out = copy.deepcopy(dict(obj))
    out["metadata"]["resourceVersion"] = rv
    out["metadata"]["managedFields"] = managed
    if generation is not None:
        out["metadata"]["generation"] = generation
    return out


def configmap(name: str, data: Mapping[str, str], namespace: str = "s14") -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": namespace, "uid": f"uid-cm-{name}", "resourceVersion": "10"},
        "data": dict(data),
    }


def service(name: str, selector: Mapping[str, str], namespace: str = "s14") -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {"selector": dict(selector), "ports": [{"port": 80, "targetPort": 8080}]},
    }


# ---------------------------------------------------------------- pods


def pod(
    name: str,
    *,
    namespace: str = "s14",
    owner: str = "s14-web",
    template_hash: str = "6c8d9f7b5",
    owner_kind: str = "ReplicaSet",
    node: str | None = "worker-1",
    image: str = f"{REGISTRY}/s14-web:v1",
    phase: str = "Running",
    ready: bool = True,
    running: bool = True,
    waiting: tuple[str, str] | None = None,
    last: tuple[str, int, str] | None = None,
    restarts: int = 0,
    unschedulable: tuple[str, str] | None = None,
    ready_since: str | None = None,
    deleting: bool = False,
    configmap_name: str | None = None,
    uid: str | None = None,
    created: str | None = None,
) -> dict[str, Any]:
    """A Pod as the API server returns it. `waiting` = (reason, message); `last` = (reason, exit
    code, finishedAt) of the last termination; `unschedulable` = (message, lastTransitionTime);
    `uid` and `created` (creationTimestamp) tell a pod re-created under its name from the old one."""
    owner_name = f"{owner}-{template_hash}" if owner_kind == "ReplicaSet" else owner
    api_version = "batch/v1" if owner_kind == "Job" else "apps/v1"
    metadata: dict[str, Any] = {
        "name": name,
        "namespace": namespace,
        "uid": uid or f"uid-pod-{name}",
        "labels": {"app": owner, "pod-template-hash": template_hash},
        "ownerReferences": [
            {
                "apiVersion": api_version,
                "kind": owner_kind,
                "name": owner_name,
                "uid": "x",
                "controller": True,
            }
        ],
    }
    if deleting:
        metadata["deletionTimestamp"] = ts(0)
    if created:
        metadata["creationTimestamp"] = created
    spec: dict[str, Any] = {"containers": [{"name": "web", "image": image}]}
    if node:
        spec["nodeName"] = node
    if configmap_name:
        spec["volumes"] = [{"name": "config", "configMap": {"name": configmap_name}}]
        spec["containers"][0]["envFrom"] = [{"configMapRef": {"name": f"{configmap_name}-env"}}]
    state: dict[str, Any]
    if waiting:
        state = {"waiting": {"reason": waiting[0], "message": waiting[1]}}
    elif running:
        state = {"running": {"startedAt": ts(-60)}}
    else:
        state = {}
    status_container: dict[str, Any] = {
        "name": "web",
        "image": image,
        "ready": ready,
        "restartCount": restarts,
        "state": state,
    }
    if last:
        status_container["lastState"] = {
            "terminated": {"reason": last[0], "exitCode": last[1], "finishedAt": last[2]}
        }
    conditions: list[dict[str, Any]] = [
        {
            "type": "Ready",
            "status": "True" if ready else "False",
            "lastTransitionTime": ready_since or ts(-60),
        }
    ]
    if unschedulable:
        conditions = [
            {
                "type": "PodScheduled",
                "status": "False",
                "reason": "Unschedulable",
                "message": unschedulable[0],
                "lastTransitionTime": unschedulable[1],
            }
        ]
    status: dict[str, Any] = {"phase": phase, "conditions": conditions}
    if not unschedulable:
        status["containerStatuses"] = [status_container]
    return {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec, "status": status}


def pods(*raw: Mapping[str, Any]) -> list[PodState]:
    return [pod_from_object(p) for p in raw]


# ---------------------------------------------------------------- nodes


def node(
    name: str = "worker-1",
    *,
    ready: str = "True",
    since: str | None = None,
    reason: str = "KubeletReady",
    message: str = "kubelet is posting ready status",
    control_plane: bool = False,
    taints: list[dict[str, Any]] | None = None,
    pressure: str | None = None,
    labels: Mapping[str, str] | None = None,
    rv: str = "50",
    managed: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    node_labels = dict(labels if labels is not None else {"kubernetes.io/hostname": name})
    if control_plane:
        node_labels["node-role.kubernetes.io/control-plane"] = ""
    conditions = [
        {
            "type": "Ready",
            "status": ready,
            "reason": reason,
            "message": message,
            "lastTransitionTime": since or ts(-86400),
        },
        {
            "type": "MemoryPressure",
            "status": "True" if pressure == "MemoryPressure" else "False",
            "reason": "KubeletHasInsufficientMemory" if pressure else "KubeletHasSufficientMemory",
            "message": "kubelet has insufficient memory available"
            if pressure
            else "kubelet has sufficient memory",
            "lastTransitionTime": since or ts(-86400),
        },
    ]
    spec: dict[str, Any] = {"podCIDR": "10.244.1.0/24"}
    if taints:
        spec["taints"] = taints
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": name,
            "uid": f"uid-node-{name}",
            "resourceVersion": rv,
            "labels": node_labels,
            "managedFields": managed
            if managed is not None
            else [mf("kubelet", ts(-86400), api_version="v1")],
        },
        "spec": spec,
        "status": {
            "conditions": conditions,
            "addresses": [
                {"type": "InternalIP", "address": "172.18.0.3"},
                {"type": "Hostname", "address": name},
            ],
            "nodeInfo": {"kubeletVersion": "v1.31.0"},
        },
    }


def node_state(
    raw: Mapping[str, Any], *, agent: str = "reporting", agent_since: str | None = None
) -> NodeState:
    return node_from_object(raw, agent=agent, agent_since=agent_since)  # type: ignore[arg-type]


NOT_READY_UNKNOWN = {"reason": "NodeStatusUnknown", "message": "Kubelet stopped posting node status."}


# ---------------------------------------------------------------- events


def event(
    reason: str,
    note: str,
    *,
    kind: str = "Pod",
    name: str,
    namespace: str = "s14",
    first: str,
    last: str,
    count: int = 1,
    uid: str | None = None,
    type_: str = "Warning",
    controller: str = "kubelet",
    object_uid: str | None = None,
) -> dict[str, Any]:
    """An events.k8s.io/v1 Event as the API server returns it. `object_uid` is `regarding.uid`."""
    regarding: dict[str, Any] = {"apiVersion": "v1", "kind": kind, "name": name}
    if kind != "Node":
        regarding["namespace"] = namespace
    if object_uid is not None:
        regarding["uid"] = object_uid
    return {
        "apiVersion": "events.k8s.io/v1",
        "kind": "Event",
        "metadata": {
            "name": f"{name}.{reason}",
            "namespace": namespace,
            "uid": uid or str(uuid.uuid5(uuid.NAMESPACE_URL, f"event/{namespace}/{name}/{reason}")),
        },
        "eventTime": None,
        "reason": reason,
        "note": note,
        "type": type_,
        "regarding": regarding,
        "reportingController": controller,
        "deprecatedFirstTimestamp": first,
        "deprecatedLastTimestamp": last,
        "deprecatedCount": count,
    }


def events(*raw: Mapping[str, Any]) -> list[EventRecord]:
    out = []
    for r in raw:
        parsed = event_from_object(r)
        assert parsed is not None
        out.append(parsed)
    return out


# ---------------------------------------------------------------- change records


def _reduced(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    obj = reduce_object(raw)
    assert obj is not None
    return obj, hidden_digests(raw)


def reduced(raw: Mapping[str, Any]) -> dict[str, Any]:
    return _reduced(raw)[0]


def record(
    op: Op,
    old_raw: Mapping[str, Any] | None,
    new_raw: Mapping[str, Any] | None,
    *,
    observed: str = "",
    policy: ChangePolicy | None = None,
) -> ChangeRecord:
    old, old_digests = _reduced(old_raw) if old_raw is not None else (None, {})
    new, new_digests = _reduced(new_raw) if new_raw is not None else (None, {})
    built = build_record(
        op,
        old,
        new,
        policy=policy or ChangePolicy(),
        observed_at=observed or ts(0),
        old_digests=old_digests,
        new_digests=new_digests,
    )
    assert built is not None
    return built


KUBECTL = "kubectl.exe"  # kubectl without --field-manager writes as its binary's name (S15 on Windows)
CORDON_TAINT = {"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"}


def cordon_state(
    name: str, *, rv: str, unschedulable: bool, taint: bool, managed: list[dict[str, Any]]
) -> dict[str, Any]:
    raw = node(name, rv=rv, taints=[dict(CORDON_TAINT)] if taint else None, managed=managed)
    if unschedulable:
        raw["spec"]["unschedulable"] = True
    return raw


def drain_records(
    name: str = "worker-2", *, cordon_s: float, uncordon_s: float
) -> tuple[ChangeRecord, ChangeRecord, ChangeRecord, ChangeRecord]:
    """The S15 control's Node records: `kubectl cordon` at `cordon_s`, the node lifecycle controller's
    `node.kubernetes.io/unschedulable` taint 1 s later, `kubectl uncordon` at `uncordon_s` (kubectl's
    entry owned only `spec.unschedulable`, so it vanishes and core stamps the record when it sees it),
    and the controller removing its taint 1 s later (its entry stays, with its old time)."""
    kubelet = mf("kubelet", ts(-86400), api_version="v1")
    kcm_old = mf("kube-controller-manager", ts(-86400), api_version="v1")
    kcm = mf("kube-controller-manager", ts(cordon_s + 1), api_version="v1")
    kubectl = mf(KUBECTL, ts(cordon_s), api_version="v1")
    base = cordon_state(name, rv="60", unschedulable=False, taint=False, managed=[kubelet, kcm_old])
    cordoned = cordon_state(
        name, rv="61", unschedulable=True, taint=False, managed=[kubelet, kcm_old, kubectl]
    )
    tainted = cordon_state(name, rv="62", unschedulable=True, taint=True, managed=[kubelet, kcm, kubectl])
    uncordoned = cordon_state(name, rv="63", unschedulable=False, taint=True, managed=[kubelet, kcm])
    untainted = cordon_state(name, rv="64", unschedulable=False, taint=False, managed=[kubelet, kcm])
    return (
        record("update", base, cordoned, observed=ts(cordon_s)),
        record("update", cordoned, tainted, observed=ts(cordon_s + 1)),
        record("update", tainted, uncordoned, observed=ts(uncordon_s)),
        record("update", uncordoned, untainted, observed=ts(uncordon_s + 1)),
    )


def cordon_by(manager: str, name: str = "worker-2", *, at_s: float, controller: bool) -> ChangeRecord:
    """A cordon of `name` written by `manager` at T0 + at_s. `controller` lists the manager in
    `core.changes.controllerManagers` (an autoscaler's scale-down, say), so the record's actor is
    `controller`; otherwise it is `user`."""
    kubelet = mf("kubelet", ts(-86400), api_version="v1")
    base = cordon_state(name, rv="60", unschedulable=False, taint=False, managed=[kubelet])
    cordoned = cordon_state(
        name,
        rv="61",
        unschedulable=True,
        taint=False,
        managed=[kubelet, mf(manager, ts(at_s), api_version="v1")],
    )
    managers = ChangePolicy().controller_managers | ({manager} if controller else set())
    return record(
        "update", base, cordoned, observed=ts(at_s), policy=ChangePolicy(controller_managers=managers)
    )


# S15 control on kind: the bundled VictoriaMetrics StatefulSet's local-path volume is pinned to worker-2.
VM_NS, VM_POD = "kubepulse-system", "kubepulse-vm-0"
VM_KEY = f"apps/StatefulSet/{VM_NS}/kubepulse-vm"
OLD_VM, NEW_VM = "uid-vm-old", "uid-vm-new"
VOLUME_MESSAGE = (
    "0/3 nodes are available: 1 node(s) had untolerated taint {node-role.kubernetes.io/control-plane: }, "
    "1 node(s) had volume node affinity conflict, 1 node(s) were unschedulable. preemption: 0/3 nodes "
    "are available: 3 Preemption is not helpful for scheduling."
)
REFUSED = (
    'Readiness probe failed: Get "http://10.244.2.9:8428/health": dial tcp 10.244.2.9:8428: '
    "connect: connection refused"
)


def s15_vm_pod(t: float, *, scheduled_at: float, ready_at: float) -> dict[str, Any]:
    """`kubepulse-vm-0` through a drain of worker-2: evicted at 15 s, deleted at 35 s and re-created
    under its name (a new uid), Pending until worker-2 is uncordoned at `scheduled_at`, then
    starting until Ready at `ready_at`."""
    if t < 35:
        return pod(
            VM_POD,
            namespace=VM_NS,
            owner="kubepulse-vm",
            owner_kind="StatefulSet",
            node="worker-2",
            deleting=t >= 15,
            uid=OLD_VM,
            created=ts(-86400),
        )
    if t < scheduled_at:
        return pod(
            VM_POD,
            namespace=VM_NS,
            owner="kubepulse-vm",
            owner_kind="StatefulSet",
            node=None,
            phase="Pending",
            ready=False,
            unschedulable=(VOLUME_MESSAGE, ts(35)),
            uid=NEW_VM,
            created=ts(35),
        )
    ready = t >= ready_at
    return pod(
        VM_POD,
        namespace=VM_NS,
        owner="kubepulse-vm",
        owner_kind="StatefulSet",
        node="worker-2",
        ready=ready,
        ready_since=ts(ready_at if ready else scheduled_at),
        uid=NEW_VM,
        created=ts(35),
    )


def image_change(new_tag: str = "v2", *, at_s: float = 0) -> tuple[ChangeRecord, dict[str, Any]]:
    """`kubectl set image deploy/s14-web web=<registry>/s14-web:<tag>` at T0 + at_s."""
    old = deployment()
    new = deployment(image=f"{REGISTRY}/s14-web:{new_tag}", generation=2, rv="101")
    new["metadata"]["managedFields"] = [
        mf("kubectl-client-side-apply", ts(-3600)),
        mf("kubectl-set", ts(at_s)),
    ]
    return record("update", old, new), new


def all_texts(items: Sequence[Any]) -> str:
    return "\n".join(f"{i.id} {i.kind} {i.text} {i.source}" for i in items)

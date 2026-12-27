"""Workloads from the cluster cache, for `GET /workloads` and `/workloads/{ns}/{kind}/{name}`
(api.md "Workloads").

Everything is read from the (reduced) objects the cache holds: replicas and status from the
workload's own spec and status, images from its pod template, pods through each pod's controller
chain. Nothing here does I/O or decides anything about risk; the API adds the findings and incident
counts from the store. The builders iterate every pod, so callers run them on a worker thread.

Not served yet (api.md): per-workload risk (no detection has entity kind `workload`) and
log-template trends (core does not read the agents' templates yet).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from kubepulse.service.cache import ClusterCache
from kubepulse.service.eventstore import scrub_note
from kubepulse.snapshot.formats import api_group

# The kinds that have a workload page, with their API group (the path names the kind only).
GROUPS: Final[dict[str, str]] = {
    "Deployment": "apps",
    "StatefulSet": "apps",
    "DaemonSet": "apps",
    "ReplicaSet": "apps",
    "Job": "batch",
    "CronJob": "batch",
}
KINDS: Final = tuple(GROUPS)
REPLICA_KINDS: Final = frozenset({"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet"})
POD_LIST_LIMIT: Final = 100
MESSAGE_LIMIT: Final = 1024
MAX_CHAIN: Final = 4

Lookup = Callable[[str], Mapping[str, Any] | None]


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, (dict, Mapping)) else {}  # dict first: the abstract check is slow


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def workload_key(namespace: str, kind: str, name: str) -> str:
    """The object key (`apps/Deployment/shop/web`), as incidents name their workload entity."""
    return f"{GROUPS.get(kind, '')}/{kind}/{namespace}/{name}"


def key_of(obj: Mapping[str, Any]) -> str:
    metadata = _map(obj.get("metadata"))
    group = api_group(str(obj.get("apiVersion") or ""))
    return f"{group}/{obj.get('kind') or ''}/{metadata.get('namespace') or ''}/{metadata.get('name') or ''}"


def controller_ref(obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for ref in _list(_map(obj.get("metadata")).get("ownerReferences")):
        if isinstance(ref, (dict, Mapping)) and ref.get("controller") is True:
            return ref
    return None


def _ref_key(ref: Mapping[str, Any], namespace: str) -> str:
    group = api_group(str(ref.get("apiVersion") or ""))
    return f"{group}/{ref.get('kind') or ''}/{namespace}/{ref.get('name') or ''}"


def owner_of(obj: Mapping[str, Any]) -> dict[str, str] | None:
    """The controller ownerReference as `{kind, name}`, or None."""
    ref = controller_ref(obj)
    if ref is None:
        return None
    return {"kind": str(ref.get("kind") or ""), "name": str(ref.get("name") or "")}


def is_top_level(obj: Mapping[str, Any]) -> bool:
    """Not controlled by another workload of the six kinds (a Deployment's ReplicaSet, a CronJob's
    Job). A ReplicaSet owned by something else (an Argo Rollout) stays top level."""
    ref = controller_ref(obj)
    if ref is None:
        return True
    kind = str(ref.get("kind") or "")
    return not (kind in GROUPS and api_group(str(ref.get("apiVersion") or "")) == GROUPS[kind])


def pod_chain(pod: Mapping[str, Any], lookup: Lookup) -> list[str]:
    """Keys of the controllers above a pod, nearest first (ReplicaSet, then Deployment). Without the
    ReplicaSet in the cache, the Deployment comes from the pod-template-hash suffix, as the incident
    library resolves it."""
    metadata = _map(pod.get("metadata"))
    namespace = str(metadata.get("namespace") or "")
    ref = controller_ref(pod)
    if ref is None:
        return []
    key = _ref_key(ref, namespace)
    chain = [key]
    for _ in range(MAX_CHAIN):
        parent = lookup(key)
        if parent is None:
            if len(chain) == 1:
                guessed = _deployment_from_hash(key, pod)
                if guessed is not None:
                    chain.append(guessed)
            break
        parent_ref = controller_ref(parent)
        if parent_ref is None:
            break
        key = _ref_key(parent_ref, namespace)
        chain.append(key)
    return chain


def _deployment_from_hash(owner: str, pod: Mapping[str, Any]) -> str | None:
    group, kind, namespace, name = owner.split("/", 3)
    template_hash = _str(_map(_map(pod.get("metadata")).get("labels")).get("pod-template-hash"))
    if group == "apps" and kind == "ReplicaSet" and template_hash and name.endswith("-" + template_hash):
        return f"apps/Deployment/{namespace}/{name[: -len(template_hash) - 1]}"
    return None


# ---------------------------------------------------------------- one workload's fields


def _conditions(obj: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [c for c in _list(_map(obj.get("status")).get("conditions")) if isinstance(c, Mapping)]


def _condition(obj: Mapping[str, Any], kind: str) -> Mapping[str, Any] | None:
    return next((c for c in _conditions(obj) if c.get("type") == kind), None)


def replicas_of(obj: Mapping[str, Any]) -> dict[str, int | None] | None:
    """`{desired, ready, available, updated}` for the four `apps` kinds, else None."""
    kind = obj.get("kind")
    spec, status = _map(obj.get("spec")), _map(obj.get("status"))
    if kind == "DaemonSet":
        return {
            "desired": _int(status.get("desiredNumberScheduled")) or 0,
            "ready": _int(status.get("numberReady")) or 0,
            "available": _int(status.get("numberAvailable")) or 0,
            "updated": _int(status.get("updatedNumberScheduled")) or 0,
        }
    if kind not in REPLICA_KINDS:
        return None
    desired = _int(spec.get("replicas"))
    ready = _int(status.get("readyReplicas")) or 0
    available = _int(status.get("availableReplicas"))
    return {
        "desired": 1 if desired is None else desired,
        "ready": ready,
        # A StatefulSet before availableReplicas existed reports its ready count.
        "available": available if available is not None else (ready if kind == "StatefulSet" else 0),
        "updated": None if kind == "ReplicaSet" else (_int(status.get("updatedReplicas")) or 0),
    }


def job_of(obj: Mapping[str, Any]) -> dict[str, Any] | None:
    """Job and CronJob counters; None for the other kinds."""
    kind = obj.get("kind")
    spec, status = _map(obj.get("spec")), _map(obj.get("status"))
    if kind == "Job":
        return {
            "active": _int(status.get("active")) or 0,
            "succeeded": _int(status.get("succeeded")) or 0,
            "failed": _int(status.get("failed")) or 0,
            "completions": _int(spec.get("completions")),
            "schedule": None,
            "last_schedule_time": None,
            "last_successful_time": None,
        }
    if kind == "CronJob":
        return {
            "active": len(_list(status.get("active"))),
            "succeeded": None,
            "failed": None,
            "completions": None,
            "schedule": _str(spec.get("schedule")),
            "last_schedule_time": _str(status.get("lastScheduleTime")),
            "last_successful_time": _str(status.get("lastSuccessfulTime")),
        }
    return None


def status_of(obj: Mapping[str, Any]) -> str:
    """api.md "Workloads" `status`, first match wins."""
    kind = obj.get("kind")
    metadata, spec, status = _map(obj.get("metadata")), _map(obj.get("spec")), _map(obj.get("status"))
    if (kind == "Deployment" and spec.get("paused") is True) or (
        kind in ("Job", "CronJob") and spec.get("suspend") is True
    ):
        return "suspended"
    progressing = _condition(obj, "Progressing")
    if (
        kind == "Deployment"
        and progressing is not None
        and progressing.get("reason") == "ProgressDeadlineExceeded"
    ):
        return "failed"
    if kind == "Job":
        failed, complete = _condition(obj, "Failed"), _condition(obj, "Complete")
        if failed is not None and failed.get("status") == "True":
            return "failed"
        if complete is not None and complete.get("status") == "True":
            return "complete"
        return "progressing" if (_int(status.get("active")) or 0) > 0 else "unknown"
    if kind == "CronJob":
        return "scheduled"
    replicas = replicas_of(obj)
    if replicas is None:
        return "unknown"
    if replicas["desired"] == 0:
        return "scaled_down"
    if not status:
        return "unknown"
    generation, observed = _int(metadata.get("generation")), _int(status.get("observedGeneration"))
    updated = replicas["updated"]
    desired = replicas["desired"] or 0
    if (generation is not None and observed is not None and observed < generation) or (
        updated is not None and updated < desired
    ):
        return "progressing"
    if (replicas["available"] or 0) < desired:
        return "degraded"
    return "available"


def pod_spec_of(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    spec = _map(obj.get("spec"))
    if obj.get("kind") == "CronJob":
        spec = _map(_map(spec.get("jobTemplate")).get("spec"))
    return _map(_map(spec.get("template")).get("spec"))


def images_of(obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The pod template's containers, then init containers, in spec order."""
    pod_spec = pod_spec_of(obj)
    out: list[dict[str, Any]] = []
    for field_name, init in (("containers", False), ("initContainers", True)):
        for container in _list(pod_spec.get(field_name)):
            container = _map(container)
            out.append(
                {
                    "container": str(container.get("name") or ""),
                    "image": str(container.get("image") or ""),
                    "init": init,
                }
            )
    return out


def conditions_of(obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Status conditions; messages scrubbed of credentials like Event notes (data-formats §10)."""
    out = []
    for condition in _conditions(obj):
        message = _str(condition.get("message"))
        out.append(
            {
                "type": str(condition.get("type") or ""),
                "status": str(condition.get("status") or ""),
                "reason": _str(condition.get("reason")),
                "message": scrub_note(message)[:MESSAGE_LIMIT] if message else None,
                "last_transition_time": _str(condition.get("lastTransitionTime")),
            }
        )
    return out


def selector_of(obj: Mapping[str, Any]) -> dict[str, str]:
    labels = _map(_map(_map(obj.get("spec")).get("selector")).get("matchLabels"))
    return {str(k): str(v) for k, v in labels.items()}


# ---------------------------------------------------------------- pods


def _pod_ready(pod: Mapping[str, Any]) -> bool:
    return any(
        isinstance(c, Mapping) and c.get("type") == "Ready" and c.get("status") == "True"
        for c in _list(_map(pod.get("status")).get("conditions"))
    )


def _pod_restarts(pod: Mapping[str, Any]) -> int:
    status = _map(pod.get("status"))
    return sum(
        _int(_map(c).get("restartCount")) or 0
        for name in ("containerStatuses", "initContainerStatuses")
        for c in _list(status.get(name))
    )


def _waiting_reason(pod: Mapping[str, Any]) -> str | None:
    for c in _list(_map(pod.get("status")).get("containerStatuses")):
        reason = _str(_map(_map(_map(c).get("state")).get("waiting")).get("reason"))
        if reason:
            return reason
    return None


@dataclass
class PodTally:
    total: int = 0
    ready: int = 0
    restarts: int = 0
    pods: list[dict[str, Any]] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {"total": self.total, "ready": self.ready, "restarts": self.restarts}


def tally_pods(
    pods: Iterable[Mapping[str, Any]], lookup: Lookup, *, details_for: str | None = None
) -> dict[str, PodTally]:
    """Workload key -> its current pods' counts. A pod counts for every controller in its chain (a
    Deployment's pod for its ReplicaSet and the Deployment). `details_for` also keeps the pod list
    of that one workload (`pod_list`)."""
    tallies: dict[str, PodTally] = {}
    for pod in pods:
        chain = pod_chain(pod, lookup)
        if not chain:
            continue
        ready, restarts = _pod_ready(pod), _pod_restarts(pod)
        for key in dict.fromkeys(chain):
            tally = tallies.setdefault(key, PodTally())
            tally.total += 1
            tally.ready += int(ready)
            tally.restarts += restarts
            if key == details_for:
                metadata, spec, status = (
                    _map(pod.get("metadata")),
                    _map(pod.get("spec")),
                    _map(pod.get("status")),
                )
                tally.pods.append(
                    {
                        "name": str(metadata.get("name") or ""),
                        "node": _str(spec.get("nodeName")),
                        "phase": _str(status.get("phase")),
                        "ready": ready,
                        "restarts": restarts,
                        "waiting_reason": _waiting_reason(pod),
                    }
                )
    return tallies


def workload_document(obj: Mapping[str, Any], tally: PodTally | None) -> dict[str, Any]:
    """The api.md Workload, without the store's counts (`open_findings`, `open_incidents`)."""
    metadata = _map(obj.get("metadata"))
    return {
        "key": key_of(obj),
        "api_version": str(obj.get("apiVersion") or ""),
        "kind": str(obj.get("kind") or ""),
        "namespace": str(metadata.get("namespace") or ""),
        "name": str(metadata.get("name") or ""),
        "created_at": _str(metadata.get("creationTimestamp")),
        "owner": owner_of(obj),
        "status": status_of(obj),
        "replicas": replicas_of(obj),
        "job": job_of(obj),
        "images": images_of(obj),
        "pods": (tally or PodTally()).counts(),
    }


def workload_detail(obj: Mapping[str, Any], tally: PodTally | None) -> dict[str, Any]:
    pods = sorted((tally or PodTally()).pods, key=lambda p: str(p["name"]))
    return {
        **workload_document(obj, tally),
        "selector": selector_of(obj),
        "conditions": conditions_of(obj),
        "pod_list": pods[:POD_LIST_LIMIT],
    }


# ---------------------------------------------------------------- from the cache


class WorkloadReader:
    """Reads workloads and pods from the cluster cache (thread-safe reads; blocking-free but
    O(pods), so the API calls it on a worker thread)."""

    def __init__(self, cache: ClusterCache) -> None:
        self.cache = cache
        self.names = {(r.group, r.kind): r.name for r in cache.resources()}

    def lookup(self, key: str) -> Mapping[str, Any] | None:
        parts = key.split("/", 3)
        if len(parts) != 4:
            return None
        name = self.names.get((parts[0], parts[1]))
        return self.cache.get(name, key) if name is not None else None

    def _pods(self) -> list[dict[str, Any]]:
        name = self.names.get(("", "Pod"))
        return self.cache.list_objects(name) if name is not None else []

    def page(
        self, *, namespace: str | None, kinds: Iterable[str], after: tuple[str, str, str] | None, limit: int
    ) -> tuple[list[dict[str, Any]], bool]:
        """Top-level workloads ordered by (namespace, kind, name) after the cursor; and whether more
        follow."""
        rows: list[tuple[tuple[str, str, str], Mapping[str, Any]]] = []
        for kind in kinds:
            name = self.names.get((GROUPS[kind], kind))
            if name is None:
                continue
            for obj in self.cache.list_objects(name):
                metadata = _map(obj.get("metadata"))
                ns = str(metadata.get("namespace") or "")
                if namespace is not None and ns != namespace:
                    continue
                if not is_top_level(obj):
                    continue
                sort_key = (ns, kind, str(metadata.get("name") or ""))
                if after is not None and sort_key <= after:
                    continue
                rows.append((sort_key, obj))
        rows.sort(key=lambda r: r[0])
        page = rows[:limit]
        if not page:
            return [], False
        tallies = tally_pods(self._pods(), self.lookup)
        docs = [workload_document(obj, tallies.get(key_of(obj))) for _, obj in page]
        return docs, len(rows) > limit

    def detail(self, namespace: str, kind: str, name: str) -> dict[str, Any] | None:
        key = workload_key(namespace, kind, name)
        obj = self.lookup(key)
        if obj is None:
            return None
        tallies = tally_pods(self._pods(), self.lookup, details_for=key)
        return workload_detail(obj, tallies.get(key))

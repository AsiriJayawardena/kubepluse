"""Change records (data-formats §8, `kubepulse-change/v1`) from informer add, update and delete events.

`build_record` is a pure function of the reduced old and new objects, the cache's hidden-value
digests and the policy (`core.changes`). It returns None when the event is not a desired-state
change:

- Secrets and every other never-collected kind (defence in depth: the informers exclude them);
- objects with a controller owner reference (Pods of a ReplicaSet, ReplicaSets of a Deployment,
  Jobs of a CronJob, ...): the owner's own change is the one recorded;
- runtime state that CNIs and KubePulse's agents keep in custom resources (`SKIPPED_KINDS`);
- updates whose comparable forms are equal: status-only updates, resourceVersion, managedFields,
  finalizers, owner references and ignored annotations.

Creates carry no diff ops (undoing a create is a delete). Deletes carry one `remove` of the whole
desired-state body as `before`, so a delete can be undone where nothing was redacted.

Record ids are deterministic (object uid + op, plus the resourceVersion for updates), so a record
seen by two replicas, or written again after a leader change, is stored once.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from kubepulse.changes.attribution import Actor, attribute
from kubepulse.changes.diff import (
    Patch,
    changed_field_paths,
    comparable,
    raw_ops,
    render_field,
    render_ops,
    whole_object_op,
)
from kubepulse.changes.summary import WORKLOAD_POD_SPECS, pod_spec_path, summarize
from kubepulse.service.crds import GROUP as KUBEPULSE_GROUP
from kubepulse.snapshot.formats import SnapshotFormatError, is_excluded_kind, key_parts

FORMAT: Final = "kubepulse-change/v1"
Op = Literal["create", "update", "delete"]
Category = Literal["workload", "config", "network", "scheduling", "policy", "node", "other"]
OPS: Final = ("create", "update", "delete")
ACTORS: Final = ("user", "controller", "unknown")
CATEGORIES: Final = ("workload", "config", "network", "scheduling", "policy", "node", "other")

# Lock heartbeats of ConfigMap-based leader election: a write every few seconds, never a change.
BUILTIN_IGNORED_ANNOTATIONS: Final = frozenset({"control-plane.alpha.kubernetes.io/leader"})
DEFAULT_IGNORED_ANNOTATIONS: Final = frozenset({"deployment.kubernetes.io/revision"})
DEFAULT_CONTROLLER_MANAGERS: Final = frozenset({"kube-controller-manager", "kube-scheduler", "kubelet"})

# Custom resources that hold runtime state, not configuration: CNI IP allocations and endpoint
# bookkeeping (one write per pod start), and KubePulse's own agent telemetry.
SKIPPED_KINDS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("crd.projectcalico.org", "IPAMBlock"),
        ("crd.projectcalico.org", "IPAMHandle"),
        ("crd.projectcalico.org", "BlockAffinity"),
        ("projectcalico.org", "IPAMBlock"),
        ("projectcalico.org", "IPAMHandle"),
        ("projectcalico.org", "BlockAffinity"),
        ("cilium.io", "CiliumEndpoint"),
        ("cilium.io", "CiliumEndpointSlice"),
        ("cilium.io", "CiliumIdentity"),
        ("cilium.io", "CiliumNode"),
        (KUBEPULSE_GROUP, "NodeFacts"),
        (KUBEPULSE_GROUP, "NodeReport"),
    }
)

CATEGORY_BY_KIND: Final[dict[tuple[str, str], Category]] = {
    ("", "Node"): "node",
    ("", "ConfigMap"): "config",
    ("", "Namespace"): "config",
    ("", "ServiceAccount"): "config",
    ("", "PersistentVolume"): "config",
    ("", "PersistentVolumeClaim"): "config",
    ("", "Service"): "network",
    ("", "ResourceQuota"): "policy",
    ("", "LimitRange"): "policy",
    ("policy", "PodDisruptionBudget"): "policy",
    ("autoscaling", "HorizontalPodAutoscaler"): "workload",
}
CATEGORY_BY_GROUP: Final[dict[str, Category]] = {
    "networking.k8s.io": "network",
    "gateway.networking.k8s.io": "network",
    "crd.projectcalico.org": "network",
    "projectcalico.org": "network",
    "cilium.io": "network",
    "metallb.io": "network",
    "admissionregistration.k8s.io": "policy",
    "rbac.authorization.k8s.io": "policy",
    "kyverno.io": "policy",
    "templates.gatekeeper.sh": "policy",
    "constraints.gatekeeper.sh": "policy",
    "apiextensions.k8s.io": "config",
    "apiregistration.k8s.io": "config",
    "storage.k8s.io": "config",
    "scheduling.k8s.io": "scheduling",
    "node.k8s.io": "node",
}
SCHEDULING_FIELDS: Final = re.compile(
    r"\.(nodeSelector|affinity|tolerations|topologySpreadConstraints|priorityClassName|schedulerName|nodeName)"
    r"([.\[]|$)"
)


@dataclass(frozen=True)
class ChangePolicy:
    """`core.changes` as the record builder needs it."""

    ignore_annotations: frozenset[str] = DEFAULT_IGNORED_ANNOTATIONS | BUILTIN_IGNORED_ANNOTATIONS
    controller_managers: frozenset[str] = DEFAULT_CONTROLLER_MANAGERS

    @classmethod
    def from_config(
        cls, ignore_annotations: Iterable[str], controller_managers: Iterable[str]
    ) -> ChangePolicy:
        return cls(
            frozenset(ignore_annotations) | BUILTIN_IGNORED_ANNOTATIONS,
            frozenset(controller_managers),
        )


@dataclass(frozen=True)
class ChangeRecord:
    id: str
    ts: str
    object: str
    op: Op
    generation_before: int | None
    generation_after: int | None
    manager: str | None
    manager_operation: str | None
    actor: Actor
    category: Category
    summary: tuple[str, ...]
    fields: tuple[str, ...]
    diff: Mapping[str, Any] = field(default_factory=dict)
    uid: str | None = None

    @property
    def redacted(self) -> bool:
        return bool(self.diff.get("redacted"))

    def document(self) -> dict[str, Any]:
        """The data-formats §8 document."""
        return {
            "id": self.id,
            "ts": self.ts,
            "object": self.object,
            "op": self.op,
            "generation": {"before": self.generation_before, "after": self.generation_after},
            "manager": self.manager,
            "manager_operation": self.manager_operation,
            "actor": self.actor,
            "category": self.category,
            "summary": list(self.summary),
            "fields": list(self.fields),
            "diff": dict(self.diff),
        }


# ---------------------------------------------------------------- helpers


def controlled(obj: Mapping[str, Any] | None) -> bool:
    """True when the object has an owner reference with `controller: true`."""
    metadata = obj.get("metadata") if obj is not None else None
    owners = metadata.get("ownerReferences") if isinstance(metadata, Mapping) else None
    return any(isinstance(o, Mapping) and o.get("controller") is True for o in owners or [])


def _generation(obj: Mapping[str, Any] | None) -> int | None:
    metadata = obj.get("metadata") if obj is not None else None
    value = metadata.get("generation") if isinstance(metadata, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _meta_str(obj: Mapping[str, Any] | None, key: str) -> str | None:
    metadata = obj.get("metadata") if obj is not None else None
    value = metadata.get(key) if isinstance(metadata, Mapping) else None
    return value if isinstance(value, str) and value else None


def category_of(group: str, kind: str, obj: Mapping[str, Any], fields: Iterable[str] = ()) -> Category:
    if (group, kind) in WORKLOAD_POD_SPECS or pod_spec_path(group, kind, obj) is not None:
        listed = list(fields)
        if listed and all(SCHEDULING_FIELDS.search(f) for f in listed):
            return "scheduling"
        return "workload"
    known = CATEGORY_BY_KIND.get((group, kind))
    if known is not None:
        return known
    return CATEGORY_BY_GROUP.get(group, "other")


def record_id(key: str, uid: str | None, op: str, resource_version: str | None) -> str:
    parts = [key, uid or "", op, (resource_version or "") if op == "update" else ""]
    return "c_" + hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:16]


def _identity_body(obj: Mapping[str, Any], body: Mapping[str, Any]) -> dict[str, Any]:
    """The delete `before` body: apiVersion, kind, name and namespace plus the desired state."""
    metadata = dict(body.get("metadata") or {})
    for key in ("namespace", "name"):
        value = _meta_str(obj, key)
        if value:
            metadata[key] = value
    return {"apiVersion": obj.get("apiVersion"), "kind": obj.get("kind"), **body, "metadata": metadata}


# ---------------------------------------------------------------- the builder


def build_record(
    op: Op,
    old: Mapping[str, Any] | None,
    new: Mapping[str, Any] | None,
    *,
    policy: ChangePolicy,
    observed_at: str,
    old_digests: Mapping[str, str] | None = None,
    new_digests: Mapping[str, str] | None = None,
) -> ChangeRecord | None:
    """The change record for one cache event, or None when it is not a desired-state change.

    `old` is None for a create; `new` is None for a delete (then `old` is the last state seen).
    """
    subject = new if new is not None else old
    if subject is None or (op == "create" and new is None) or (op == "delete" and old is None):
        return None
    if op == "update" and (old is None or new is None):
        return None
    try:
        group, kind, _namespace, _name = key_parts(subject)
    except SnapshotFormatError:
        return None
    if is_excluded_kind(group, kind) or (group, kind) in SKIPPED_KINDS:
        return None
    if controlled(subject) or (op == "update" and controlled(old)):
        return None
    key = "/".join((group, kind, _namespace, _name))
    ignored = policy.ignore_annotations
    attribution = attribute(
        old if op == "update" else None, new, controller_managers=policy.controller_managers
    )

    fields: list[str] = []
    patch = Patch()
    summary = ["created"]
    if op == "update" and old is not None and new is not None:
        before = comparable(old, digests=old_digests, ignored=ignored)
        after = comparable(new, digests=new_digests, ignored=ignored)
        ops = raw_ops(before, after)
        paths = changed_field_paths(before, after)
        if not ops and not paths:
            return None
        fields = [render_field(p) for p in paths]
        patch = render_ops(ops)
        summary = summarize(group, kind, before, after, paths)
    elif op == "delete" and old is not None:
        body = comparable(old, digests=old_digests, ignored=ignored)
        patch = whole_object_op("remove", _identity_body(old, body))
        summary = ["deleted"]

    ts = (attribution.time if op != "delete" else None) or observed_at
    return ChangeRecord(
        id=record_id(key, _meta_str(subject, "uid"), op, _meta_str(subject, "resourceVersion")),
        ts=ts,
        object=key,
        op=op,
        generation_before=_generation(old),
        generation_after=_generation(new),
        manager=attribution.manager,
        manager_operation=attribution.operation,
        actor=attribution.actor,
        category=category_of(group, kind, subject, fields),
        summary=tuple(summary),
        fields=tuple(fields),
        diff=patch.document(),
        uid=_meta_str(subject, "uid"),
    )

"""Pod and node facts shared by the readiness checks (`pdb_blocks_drain`, `webhook_blocks_on_failure`).

- Terminal pods are those in phase `Succeeded` or `Failed`.
- A pod is Ready when its `status.conditions` has `type: Ready` with `status: "True"`. This is the
  disruption controller's notion of healthy (`apipod.IsPodReady`) and, for webhooks, the stand-in
  for ready endpoints, because Endpoints and EndpointSlices are not in snapshots.
- A control-plane node carries `node-role.kubernetes.io/control-plane` or
  `node-role.kubernetes.io/master` (data-formats §3.2).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Final

from kubepulse.graph.graph import ContextGraph

TERMINAL_PHASES: Final = frozenset({"Succeeded", "Failed"})
MIRROR_ANNOTATION: Final = "kubernetes.io/config.mirror"
CONTROL_PLANE_LABELS: Final = ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")


def is_terminal(pod: Mapping[str, Any]) -> bool:
    return (pod.get("status") or {}).get("phase") in TERMINAL_PHASES


def is_ready(pod: Mapping[str, Any]) -> bool:
    for condition in (pod.get("status") or {}).get("conditions") or []:
        if isinstance(condition, Mapping) and condition.get("type") == "Ready":
            return condition.get("status") == "True"
    return False


def is_deleting(pod: Mapping[str, Any]) -> bool:
    return (pod.get("metadata") or {}).get("deletionTimestamp") is not None


def bypasses_pdb(pod: Mapping[str, Any]) -> bool:
    """True for a selected pod that a node drain never sends through the PDB (data-formats §3.2).

    - DaemonSet-owned pods: `kubectl drain --ignore-daemonsets` skips them.
    - Mirror pods (annotation `kubernetes.io/config.mirror`): static pods, which drain skips.
    - `Pending` pods and pods with a `deletionTimestamp`: the eviction API admits them without
      consulting the PDB. Source (v1.31.0, read 2026-12-12):
      https://github.com/kubernetes/kubernetes/blob/v1.31.0/pkg/registry/core/pod/storage/eviction.go
      `canIgnorePDB`, "returns true for pod conditions that allow the pod to be deleted without
      checking PDBs": `pod.Status.Phase == api.PodSucceeded || pod.Status.Phase == api.PodFailed ||
      pod.Status.Phase == api.PodPending || !pod.ObjectMeta.DeletionTimestamp.IsZero()`.
      (`Succeeded` and `Failed` pods are never selected, see `is_terminal`.)
    These pods still count in the allowed-disruptions arithmetic.
    """
    metadata = pod.get("metadata") or {}
    if not isinstance(metadata, Mapping):
        return False
    annotations = metadata.get("annotations")
    if isinstance(annotations, Mapping) and MIRROR_ANNOTATION in annotations:
        return True
    for owner in metadata.get("ownerReferences") or []:
        if isinstance(owner, Mapping) and owner.get("kind") == "DaemonSet":
            return True
    return (pod.get("status") or {}).get("phase") == "Pending" or is_deleting(pod)


def pod_labels(pod: Mapping[str, Any]) -> Mapping[str, str]:
    labels = (pod.get("metadata") or {}).get("labels") or {}
    return {str(k): str(v) for k, v in labels.items()} if isinstance(labels, Mapping) else {}


def pods_by_namespace(graph: ContextGraph) -> dict[str, list[str]]:
    """Namespace -> keys of the core Pods in it, in key order."""
    out: dict[str, list[str]] = defaultdict(list)
    for key, ref in graph.refs.items():
        if ref.group == "" and ref.kind == "Pod":
            out[ref.namespace].append(key)
    return {ns: sorted(keys) for ns, keys in out.items()}


def control_plane_nodes(graph: ContextGraph, names: Iterable[str]) -> list[str]:
    """The named nodes that are control-plane nodes, sorted."""
    out = []
    for name in names:
        node = graph.nodes.get(name)
        if node is not None and any(label in node.labels for label in CONTROL_PLANE_LABELS):
            out.append(name)
    return sorted(out)

"""The context graph over a snapshot (graph-model skill).

Vertices are the snapshot's objects and Nodes. Computed edges:

- `selects(obj -> node)`: an adapter field (path, selector text) matches the node.
- `schedulable_on(workload -> node)`: placement (nodeSelector AND required affinity) holds and every
  NoSchedule/NoExecute taint is tolerated (DaemonSet default tolerations included).
- `owns(owner -> obj)`: ownerReferences.
- `runs_on(pod -> node)`: `spec.nodeName`.
- `backs(service -> pod)`: Service `spec.selector` over Pods in its namespace.

Plus an index from label key to the selector fields that reference it. Calico objects are
de-duplicated by (kind, namespace, name), keeping the `crd.projectcalico.org` object
(data-formats §1, decision of 2026-12-12).

The graph is pure: it reads the snapshot and never changes it. Counterfactuals go through
`NodeView.without_label` / `NodeView.with_taint`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from kubepulse.graph.adapters import (
    CALICO_GROUPS,
    CALICO_STORAGE_GROUP,
    PENDING_NODE_SELECTOR_FIELDS,
    Adapter,
    FieldSelection,
    adapter_for,
    pod_spec_of,
)
from kubepulse.graph.model import GraphError, NodeState, NodeView, ObjectRef
from kubepulse.graph.paths import get_path
from kubepulse.graph.selectors import (
    NodePlacement,
    NodeSelection,
    SelectorError,
    Toleration,
    daemonset_default_tolerations,
    label_selector_from_map,
    node_placement,
    tolerations_from_spec,
    untolerated_taints,
)
from kubepulse.snapshot.formats import api_group
from kubepulse.snapshot.model import Snapshot


@dataclass(frozen=True)
class SelectorBinding:
    """One selector field of one object (a source of `selects` edges and a label-index entry)."""

    ref: ObjectRef
    adapter: Adapter
    field: FieldSelection
    selection: NodeSelection
    root: bool  # False when a controller that owns the object is in the snapshot

    @property
    def criticality(self) -> str:
        return self.adapter.criticality


@dataclass(frozen=True)
class SelectsEdge:
    source: ObjectRef
    node: str
    field: str
    selector: str
    adapter: str


@dataclass(frozen=True)
class Workload:
    """An object with a pod spec, with its parsed placement and effective tolerations."""

    ref: ObjectRef
    adapter: Adapter
    pod_spec_path: str
    placement: NodePlacement
    tolerations: tuple[Toleration, ...]
    host_network: bool
    root: bool

    @property
    def kind(self) -> str:
        return self.ref.kind

    @property
    def tolerations_field(self) -> str:
        return f"{self.pod_spec_path}.tolerations"

    def schedulable(self, node: NodeState) -> bool:
        return self.placement.matches_node(node) and not untolerated_taints(self.tolerations, node.taints)


def _controller_owner(obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for ref in (obj.get("metadata") or {}).get("ownerReferences") or []:
        if isinstance(ref, Mapping) and ref.get("controller") is True:
            return ref
    return None


def _owner_keys(obj: Mapping[str, Any], namespace: str) -> list[tuple[str, Mapping[str, Any]]]:
    out = []
    for ref in (obj.get("metadata") or {}).get("ownerReferences") or []:
        if not isinstance(ref, Mapping):
            continue
        group = api_group(str(ref.get("apiVersion") or ""))
        kind, name = str(ref.get("kind") or ""), str(ref.get("name") or "")
        out.append((f"{group}/{kind}/{namespace}/{name}", ref))
        if namespace:
            out.append((f"{group}/{kind}//{name}", ref))  # cluster-scoped owner (for example a Node)
    return out


def dedupe_calico(objects: Iterable[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], list[ObjectRef]]:
    """Drop `projectcalico.org` objects that also exist as `crd.projectcalico.org` objects.

    Returns the kept objects (input order) and the dropped references.
    """
    items = list(objects)
    stored: set[tuple[str, str, str]] = set()
    for obj in items:
        ref = ObjectRef.of(obj)
        if ref.group == CALICO_STORAGE_GROUP:
            stored.add((ref.kind, ref.namespace, ref.name))
    kept: list[Mapping[str, Any]] = []
    dropped: list[ObjectRef] = []
    for obj in items:
        ref = ObjectRef.of(obj)
        if (
            ref.group in CALICO_GROUPS
            and ref.group != CALICO_STORAGE_GROUP
            and (ref.kind, ref.namespace, ref.name) in stored
        ):
            dropped.append(ref)
            continue
        kept.append(obj)
    return kept, dropped


class ContextGraph:
    """Objects, nodes, computed edges and the label-key index for one snapshot."""

    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.errors: list[GraphError] = []
        objects, self.calico_duplicates = dedupe_calico(snapshot.objects)
        self.objects: tuple[Mapping[str, Any], ...] = tuple(objects)
        self.refs: dict[str, ObjectRef] = {}
        self.by_key: dict[str, Mapping[str, Any]] = {}
        for obj in self.objects:
            ref = ObjectRef.of(obj)
            self.refs[ref.key] = ref
            self.by_key[ref.key] = obj

        nodes = [
            NodeState.from_object(obj, self.errors)
            for obj in self.objects
            if obj.get("kind") == "Node" and api_group(str(obj.get("apiVersion", ""))) == ""
        ]
        self.nodes = NodeView.of(nodes)

        self.bindings: list[SelectorBinding] = []
        self.workloads: list[Workload] = []
        for key, obj in self.by_key.items():
            ref = self.refs[key]
            adapter = adapter_for(ref.group, ref.kind)
            if adapter is None:
                self._check_unknown_adapter(ref, obj)
                continue
            root = self._is_root(obj, ref)
            for field in adapter.extract(obj):
                if field.selection is None:
                    detail = field.error or "cannot parse"
                    self.errors.append(GraphError(ref, "unparsed_selector", detail, field.field))
                    continue
                self.bindings.append(SelectorBinding(ref, adapter, field, field.selection, root))
            if adapter.pod_spec_path is not None:
                workload = self._workload(ref, obj, adapter, adapter.pod_spec_path, root)
                if workload is not None:
                    self.workloads.append(workload)

    # ------------------------------------------------------------ construction helpers

    def _is_root(self, obj: Mapping[str, Any], ref: ObjectRef) -> bool:
        owner = _controller_owner(obj)
        if owner is None:
            return True
        return not any(key in self.by_key for key, ref_ in _owner_keys(obj, ref.namespace) if ref_ is owner)

    def _check_unknown_adapter(self, ref: ObjectRef, obj: Mapping[str, Any]) -> None:
        if ref.group in ("", "apps", "batch"):
            return
        for path in PENDING_NODE_SELECTOR_FIELDS:
            if get_path(obj, path) is not None:
                self.errors.append(
                    GraphError(
                        ref,
                        "unknown_adapter",
                        f"{path} is not evaluated: no adapter for {ref.group}/{ref.kind}",
                        path,
                    )
                )

    def _workload(
        self, ref: ObjectRef, obj: Mapping[str, Any], adapter: Adapter, path: str, root: bool
    ) -> Workload | None:
        spec = pod_spec_of(obj, path)
        if spec is None:
            return None
        try:
            placement = node_placement(spec)
        except SelectorError:
            return None  # already reported per field by the adapter extractor
        try:
            tolerations = tolerations_from_spec(spec)
        except SelectorError as exc:
            self.errors.append(GraphError(ref, "unparsed_selector", str(exc), f"{path}.tolerations"))
            return None
        host_network = spec.get("hostNetwork") is True
        if ref.kind == "DaemonSet":
            tolerations = tolerations + daemonset_default_tolerations(host_network)
        return Workload(ref, adapter, path, placement, tolerations, host_network, root)

    # ------------------------------------------------------------ edges

    def selected_nodes(self, binding: SelectorBinding, view: NodeView | None = None) -> tuple[str, ...]:
        return (view or self.nodes).select(binding.selection)

    def selects(self, view: NodeView | None = None) -> list[SelectsEdge]:
        """`selects(obj -> node)` edges under a node view (the snapshot by default)."""
        edges = []
        for binding in self.bindings:
            for node in self.selected_nodes(binding, view):
                edges.append(
                    SelectsEdge(
                        binding.ref, node, binding.field.field, binding.field.text, binding.adapter.name
                    )
                )
        return edges

    def schedulable_on(
        self, workload: Workload, view: NodeView | None = None, names: Sequence[str] | None = None
    ) -> tuple[str, ...]:
        """Nodes (optionally only `names`) the workload can schedule onto under a node view."""
        nodes = view or self.nodes
        candidates = (nodes.get(n) for n in names) if names is not None else iter(nodes)
        return tuple(sorted(n.name for n in candidates if n is not None and workload.schedulable(n)))

    @cached_property
    def owns(self) -> list[tuple[str, str]]:
        """(owner key, owned key) for every ownerReference whose owner is in the snapshot."""
        edges = set()
        for key, obj in self.by_key.items():
            for owner_key, _ in _owner_keys(obj, self.refs[key].namespace):
                if owner_key in self.by_key:
                    edges.add((owner_key, key))
        return sorted(edges)

    @cached_property
    def controllers(self) -> dict[str, str]:
        """Owned key -> key of its controller (`ownerReferences[].controller: true`), when in the snapshot."""
        out = {}
        for key, obj in self.by_key.items():
            owner = _controller_owner(obj)
            if owner is None:
                continue
            for owner_key, ref in _owner_keys(obj, self.refs[key].namespace):
                if ref is owner and owner_key in self.by_key:
                    out[key] = owner_key
                    break
        return out

    def controller_chain(self, key: str) -> list[str]:
        """Keys of the controllers above `key`, nearest first (cycle-safe)."""
        chain: list[str] = []
        current = self.controllers.get(key)
        while current is not None and current not in chain and current != key:
            chain.append(current)
            current = self.controllers.get(current)
        return chain

    @cached_property
    def runs_on(self) -> dict[str, str]:
        """Pod key -> node name (`spec.nodeName`), for nodes in the snapshot."""
        out = {}
        for key, obj in self.by_key.items():
            ref = self.refs[key]
            if ref.group == "" and ref.kind == "Pod":
                node = (obj.get("spec") or {}).get("nodeName")
                if isinstance(node, str) and self.nodes.get(node) is not None:
                    out[key] = node
        return dict(sorted(out.items()))

    @cached_property
    def backs(self) -> list[tuple[str, str]]:
        """(service key, pod key): a Service selects Pods in its namespace. No selector, no edges."""
        pods_by_ns: dict[str, list[tuple[str, Mapping[str, str]]]] = defaultdict(list)
        for key, obj in self.by_key.items():
            ref = self.refs[key]
            if ref.group == "" and ref.kind == "Pod":
                pods_by_ns[ref.namespace].append((key, (obj.get("metadata") or {}).get("labels") or {}))
        edges: list[tuple[str, str]] = []
        for key, obj in self.by_key.items():
            ref = self.refs[key]
            if ref.group != "" or ref.kind != "Service":
                continue
            raw = (obj.get("spec") or {}).get("selector")
            if not raw:
                continue
            try:
                selector = label_selector_from_map(raw)
            except SelectorError as exc:
                self.errors.append(GraphError(ref, "unparsed_selector", str(exc), "spec.selector"))
                continue
            edges.extend((key, pod) for pod, labels in pods_by_ns[ref.namespace] if selector.matches(labels))
        return sorted(edges)

    @cached_property
    def label_index(self) -> Mapping[str, tuple[SelectorBinding, ...]]:
        """Label key -> selector fields that reference it, in object-key order."""
        index: dict[str, list[SelectorBinding]] = defaultdict(list)
        for binding in self.bindings:
            for key in sorted(binding.selection.keys()):
                index[key].append(binding)
        return {k: tuple(v) for k, v in sorted(index.items())}

    def sorted_errors(self) -> list[GraphError]:
        return sorted(set(self.errors), key=GraphError.sort_key)

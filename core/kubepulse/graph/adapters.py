"""Adapter registry: which fields of which kinds select nodes, in which selector language, how critical.

Each adapter declares its API groups (served and stored), kind, criticality and an extractor that
returns `FieldSelection`s (field path, parsed selector). A field that cannot be parsed yields a
`SelectorError`, which the graph records as an `unparsed_selector` error.

- Calico BGPPeer (network-control-plane): `spec.nodeSelector` (absent: `spec.node`, else all
  nodes) and `spec.peerSelector`.
- Calico IPPool (network-control-plane): `spec.nodeSelector` (absent: `all()`).
- Core workloads (workload; severity rules elevate kube-system): pod spec `nodeSelector` and
  required node affinity; tolerations feed `schedulable_on`.

Calico semantics: the BGPPeer and IPPool field docs in the Calico CRDs (`crd.projectcalico.org/v1`,
`libcalico-go/lib/apis/v3/bgppeer.go` and `ippool.go`): "If this is not set, and no nodeSelector is
specified, then this BGP peer selects all nodes in the cluster"; an IPPool `nodeSelector` defaults
to `all()`. An absent or empty `peerSelector` means the peer is given by `peerIP`, so no nodes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from kubepulse.graph.selectors import (
    NodeLike,
    NodeSelection,
    SelectorError,
    label_selector_from_map,
    node_affinity_from_dict,
    parse_calico_selector,
    required_affinity_of,
)

Criticality = Literal["network-control-plane", "network", "storage", "workload"]
Language = Literal["calico", "kubernetes-map", "kubernetes-node-affinity", "node-name"]

CALICO_GROUPS: Final = ("crd.projectcalico.org", "projectcalico.org")
CALICO_STORAGE_GROUP: Final = "crd.projectcalico.org"


@dataclass(frozen=True)
class NameSelection:
    """Selects one node by name (Calico BGPPeer `spec.node`)."""

    node: str

    @property
    def text(self) -> str:
        return f"node == {self.node!r}"

    def keys(self) -> frozenset[str]:
        return frozenset()

    def matches_node(self, node: NodeLike) -> bool:
        return node.name == self.node


@dataclass(frozen=True)
class FieldSelection:
    """One selector field of one object: path, language and the parsed selector (or its parse error)."""

    field: str
    language: Language
    selects: Literal["nodes", "workloads"]
    raw: Any
    selection: NodeSelection | None
    error: str | None = None

    @property
    def text(self) -> str:
        if self.selection is not None:
            return self.selection.text
        return str(self.raw)


Extractor = Callable[[Mapping[str, Any]], list[FieldSelection]]


@dataclass(frozen=True)
class Adapter:
    name: str
    groups: tuple[str, ...]
    kind: str
    criticality: Criticality
    extract: Extractor
    pod_spec_path: str | None = None  # core workloads only


# ---------------------------------------------------------------- Calico


def _calico_field(field: str, raw: Any) -> FieldSelection:
    try:
        selection: NodeSelection = parse_calico_selector(raw)
    except SelectorError as exc:
        return FieldSelection(field, "calico", "nodes", raw, None, str(exc))
    return FieldSelection(field, "calico", "nodes", raw, selection)


def _bgppeer(obj: Mapping[str, Any]) -> list[FieldSelection]:
    spec = obj.get("spec") or {}
    out: list[FieldSelection] = []
    node_selector = spec.get("nodeSelector")
    if isinstance(node_selector, str) and node_selector.strip():
        out.append(_calico_field("spec.nodeSelector", node_selector))
    elif isinstance(spec.get("node"), str) and spec["node"]:
        out.append(
            FieldSelection("spec.node", "node-name", "nodes", spec["node"], NameSelection(spec["node"]))
        )
    else:
        out.append(_calico_field("spec.nodeSelector", "all()"))
    peer_selector = spec.get("peerSelector")
    if isinstance(peer_selector, str) and peer_selector.strip():
        out.append(_calico_field("spec.peerSelector", peer_selector))
    elif peer_selector is not None and not isinstance(peer_selector, str):
        out.append(
            FieldSelection("spec.peerSelector", "calico", "nodes", peer_selector, None, "not a string")
        )
    return out


def _ippool(obj: Mapping[str, Any]) -> list[FieldSelection]:
    spec = obj.get("spec") or {}
    node_selector = spec.get("nodeSelector")
    if isinstance(node_selector, str) and node_selector.strip():
        return [_calico_field("spec.nodeSelector", node_selector)]
    return [_calico_field("spec.nodeSelector", "all()")]


# ---------------------------------------------------------------- core workloads

# Where each workload kind keeps its pod spec.
POD_SPEC_PATHS: Final[Mapping[tuple[str, str], str]] = {
    ("", "Pod"): "spec",
    ("", "ReplicationController"): "spec.template.spec",
    ("apps", "Deployment"): "spec.template.spec",
    ("apps", "DaemonSet"): "spec.template.spec",
    ("apps", "StatefulSet"): "spec.template.spec",
    ("apps", "ReplicaSet"): "spec.template.spec",
    ("batch", "Job"): "spec.template.spec",
    ("batch", "CronJob"): "spec.jobTemplate.spec.template.spec",
}


def pod_spec_of(obj: Mapping[str, Any], path: str) -> Mapping[str, Any] | None:
    value: Any = obj
    for part in path.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value if isinstance(value, Mapping) else None


def _workload_extractor(path: str) -> Extractor:
    def extract(obj: Mapping[str, Any]) -> list[FieldSelection]:
        spec = pod_spec_of(obj, path)
        if spec is None:
            return []
        out: list[FieldSelection] = []
        raw_selector = spec.get("nodeSelector")
        if raw_selector:
            field = f"{path}.nodeSelector"
            try:
                out.append(
                    FieldSelection(
                        field, "kubernetes-map", "nodes", raw_selector, label_selector_from_map(raw_selector)
                    )
                )
            except SelectorError as exc:
                out.append(FieldSelection(field, "kubernetes-map", "nodes", raw_selector, None, str(exc)))
        required = required_affinity_of(spec)
        if required is not None:
            field = f"{path}.affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution"
            try:
                out.append(
                    FieldSelection(
                        field,
                        "kubernetes-node-affinity",
                        "nodes",
                        required,
                        node_affinity_from_dict(required),
                    )
                )
            except SelectorError as exc:
                out.append(
                    FieldSelection(field, "kubernetes-node-affinity", "nodes", required, None, str(exc))
                )
        return out

    return extract


# ---------------------------------------------------------------- registry


def _build_registry() -> dict[tuple[str, str], Adapter]:
    adapters: list[Adapter] = []
    for group in CALICO_GROUPS:
        adapters.append(Adapter("calico-bgppeer", (group,), "BGPPeer", "network-control-plane", _bgppeer))
        adapters.append(Adapter("calico-ippool", (group,), "IPPool", "network-control-plane", _ippool))
    for (group, kind), path in POD_SPEC_PATHS.items():
        adapters.append(
            Adapter(f"workload-{kind.lower()}", (group,), kind, "workload", _workload_extractor(path), path)
        )
    return {(group, a.kind): a for a in adapters for group in a.groups}


REGISTRY: Final[Mapping[tuple[str, str], Adapter]] = _build_registry()

# Kinds that select nodes but have no adapter yet (graph-model skill: confirm against the pinned
# versions first). Their objects produce `unknown_adapter` errors so they are never silently ignored.
PENDING_NODE_SELECTOR_FIELDS: Final = ("spec.nodeSelector", "spec.nodeSelectors")


def adapter_for(group: str, kind: str) -> Adapter | None:
    return REGISTRY.get((group, kind))

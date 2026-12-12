"""Graph vertices: object references, node state, and the copy-on-write node view used for counterfactuals."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from kubepulse.graph.selectors import NodeSelection, SelectorError, Taint
from kubepulse.snapshot.formats import api_group


@dataclass(frozen=True, order=True)
class ObjectRef:
    """`{apiVersion, kind, namespace, name}` of an object; `key` is `group/kind/namespace/name`."""

    group: str
    kind: str
    namespace: str
    name: str
    api_version: str = field(compare=False)

    @classmethod
    def of(cls, obj: Mapping[str, Any]) -> ObjectRef:
        api_version = str(obj.get("apiVersion") or "")
        metadata = obj.get("metadata") or {}
        return cls(
            group=api_group(api_version),
            kind=str(obj.get("kind") or ""),
            namespace=str(metadata.get("namespace") or ""),
            name=str(metadata.get("name") or ""),
            api_version=api_version,
        )

    @property
    def key(self) -> str:
        return f"{self.group}/{self.kind}/{self.namespace}/{self.name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "apiVersion": self.api_version,
            "kind": self.kind,
            "namespace": self.namespace or None,
            "name": self.name,
        }


@dataclass(frozen=True)
class GraphError:
    """`{object, error, detail}` (data-formats §4).

    `error` is unparsed_selector (a selector that does not parse), unparsed_value (any other value
    that cannot be compared: a version, a non-scalar, embedded YAML, an image tag), unknown_adapter
    or missing_facts.
    """

    object: ObjectRef | None
    error: str
    detail: str
    field: str | None = None

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.object.key if self.object else "", self.field or "", self.error, self.detail)

    def to_dict(self) -> dict[str, Any]:
        return {
            "object": self.object.to_dict() if self.object else None,
            "error": self.error,
            "field": self.field,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class NodeState:
    """A node as selectors see it: name, labels and taints (immutable)."""

    name: str
    labels: Mapping[str, str]
    taints: tuple[Taint, ...] = ()

    @classmethod
    def from_object(cls, obj: Mapping[str, Any], errors: list[GraphError] | None = None) -> NodeState:
        metadata = obj.get("metadata") or {}
        labels = {str(k): str(v) for k, v in (metadata.get("labels") or {}).items()}
        taints: list[Taint] = []
        for raw in (obj.get("spec") or {}).get("taints") or []:
            try:
                taints.append(Taint.from_dict(raw))
            except SelectorError as exc:
                if errors is not None:
                    errors.append(GraphError(ObjectRef.of(obj), "unparsed_selector", str(exc), "spec.taints"))
        return cls(name=str(metadata.get("name")), labels=MappingProxyType(labels), taints=tuple(taints))

    def without_label(self, key: str) -> NodeState:
        if key not in self.labels:
            return self
        labels = {k: v for k, v in self.labels.items() if k != key}
        return NodeState(self.name, MappingProxyType(labels), self.taints)

    def with_label(self, key: str, value: str) -> NodeState:
        """Add a label if the node does not have it (an existing value is kept)."""
        if key in self.labels:
            return self
        return NodeState(self.name, MappingProxyType({**self.labels, key: value}), self.taints)

    def with_taint(self, taint: Taint) -> NodeState:
        # A node holds at most one taint per (key, effect); adding replaces the value.
        kept = tuple(t for t in self.taints if (t.key, t.effect) != (taint.key, taint.effect))
        return NodeState(self.name, self.labels, tuple(sorted((*kept, taint))))


class NodeView:
    """A copy-on-write view over the snapshot's nodes.

    `without_label` and `with_taint` return a new view that shares every unchanged node with its
    parent; the snapshot itself is never modified. `changed` names the nodes that differ from the base.
    """

    def __init__(
        self, base: Mapping[str, NodeState], overrides: Mapping[str, NodeState] | None = None
    ) -> None:
        self._base = base
        self._overrides: Mapping[str, NodeState] = MappingProxyType(dict(overrides or {}))

    @classmethod
    def of(cls, nodes: Iterable[NodeState]) -> NodeView:
        return cls(MappingProxyType({n.name: n for n in sorted(nodes, key=lambda n: n.name)}))

    def __iter__(self) -> Iterator[NodeState]:
        for name in self._base:
            yield self._overrides.get(name, self._base[name])

    def __len__(self) -> int:
        return len(self._base)

    def get(self, name: str) -> NodeState | None:
        return self._overrides.get(name) or self._base.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._base)

    @property
    def changed(self) -> frozenset[str]:
        return frozenset(self._overrides)

    def _with(self, updates: Mapping[str, NodeState]) -> NodeView:
        merged = dict(self._overrides)
        for name, state in updates.items():
            if state == self._base[name]:
                merged.pop(name, None)
            else:
                merged[name] = state
        return NodeView(self._base, merged)

    def without_label(self, key: str, names: Iterable[str]) -> NodeView:
        """The view after removing label `key` from the named nodes."""
        updates = {}
        for name in names:
            node = self.get(name)
            if node is not None:
                updates[name] = node.without_label(key)
        return self._with(updates)

    def with_label(self, key: str, value: str, names: Iterable[str]) -> NodeView:
        """The view after adding label `key` (where absent) to the named nodes."""
        updates = {}
        for name in names:
            node = self.get(name)
            if node is not None:
                updates[name] = node.with_label(key, value)
        return self._with(updates)

    def with_taint(self, taint: Taint, names: Iterable[str]) -> NodeView:
        """The view after adding `taint` to the named nodes."""
        updates = {}
        for name in names:
            node = self.get(name)
            if node is not None:
                updates[name] = node.with_taint(taint)
        return self._with(updates)

    def select(self, selection: NodeSelection) -> tuple[str, ...]:
        """Names of nodes the selection matches, sorted."""
        return tuple(node.name for node in self if selection.matches_node(node))

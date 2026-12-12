"""The nodes a node-level check looks at: Node objects and NodeFacts records, joined by node name."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kubepulse.graph.model import GraphError, ObjectRef
from kubepulse.prechange.context import AnalysisContext
from kubepulse.snapshot.nodefacts import NodeFacts


@dataclass(frozen=True)
class NodeSubject:
    """One node: its Node object (None if only NodeFacts exist) and NodeFacts record (None if absent)."""

    name: str
    ref: ObjectRef
    obj: Mapping[str, Any] | None
    facts: NodeFacts | None


def node_subjects(ctx: AnalysisContext) -> list[NodeSubject]:
    """Every node of the snapshot, sorted by name.

    A NodeFacts record without a Node object (an agent that reported before the Node was listed)
    gets a synthetic `v1/Node` reference, so its findings still name a node.
    """
    graph = ctx.graph
    facts = ctx.graph.snapshot.nodefacts_by_node
    objects: dict[str, tuple[ObjectRef, Mapping[str, Any]]] = {}
    for key, obj in graph.by_key.items():
        ref = graph.refs[key]
        if ref.group == "" and ref.kind == "Node":
            objects[ref.name] = (ref, obj)
    out: list[NodeSubject] = []
    for name in sorted(objects.keys() | facts.keys()):
        found = objects.get(name)
        ref = found[0] if found else ObjectRef("", "Node", "", name, "v1")
        out.append(NodeSubject(name, ref, found[1] if found else None, facts.get(name)))
    return out


def missing_facts(subject: NodeSubject, field: str, what: str) -> GraphError:
    """The `missing_facts` error for a node whose facts the check needs but does not have.

    The detail does not name the KB entry, so the same gap reported by several entries is one error.
    """
    return GraphError(subject.ref, "missing_facts", f"{what} for node {subject.name}", field)

"""`toleration_missing_for_taint`: workloads that schedule onto nodes today but not once they gain a taint.

Counterfactual: add `taint` to every node matching `nodes_gaining_taint` on a copy-on-write view.
Only workloads that are `schedulable_on` at least one affected node now are candidates; a finding
reports the affected nodes they lose. DaemonSet default tolerations are included (graph). Objects
owned by a controller in the snapshot are reported through the controller.

`nodes_with_taint{key, effect?}` narrows the affected nodes to those that carry a taint with that
key today (any value; any effect when `effect` is omitted). For example 1.24 adds the
`node-role.kubernetes.io/control-plane` taint only to nodes that already carry the
`node-role.kubernetes.io/master` taint.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kubepulse.graph.model import NodeState
from kubepulse.graph.selectors import SelectorError, Taint, parse_label_selector
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
from kubepulse.prechange.severity import toleration_severity

CONFIDENCE = 0.9


def _carries(node: NodeState, spec: Mapping[str, Any]) -> bool:
    """`nodes_with_taint{key, effect?}`: the node has a taint with that key (any value) and effect."""
    key, effect = str(spec["key"]), spec.get("effect")
    return any(t.key == key and (effect is None or t.effect == effect) for t in node.taints)


def check_toleration_missing_for_taint(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    graph = ctx.graph
    raw_taint = entry.params["taint"]
    taint = Taint(
        key=str(raw_taint["key"]), effect=str(raw_taint["effect"]), value=str(raw_taint.get("value") or "")
    )
    try:
        gaining = parse_label_selector(str(entry.params["nodes_gaining_taint"]))
    except SelectorError:
        return result  # rejected by KB validation; never reached for a loaded entry
    existing = entry.params.get("nodes_with_taint")
    affected = [
        n.name for n in graph.nodes if gaining.matches_node(n) and (existing is None or _carries(n, existing))
    ]
    if not affected:
        return result
    after_view = graph.nodes.with_taint(taint, affected)
    kinds = set(entry.params.get("workload_kinds") or ())

    for workload in graph.workloads:
        if not workload.root or (kinds and workload.kind not in kinds):
            continue
        before_affected = graph.schedulable_on(workload, names=affected)
        if not before_affected:
            continue
        after_affected = graph.schedulable_on(workload, after_view, names=affected)
        lost = sorted(set(before_affected) - set(after_affected))
        if not lost:
            continue
        before = graph.schedulable_on(workload)
        after = graph.schedulable_on(workload, after_view)
        detail = f"loses {len(lost)} of {len(before)} schedulable nodes" + (
            " and can no longer schedule anywhere" if not after else ""
        )
        evidence: dict[str, Any] = {
            "taint": taint.text,
            "nodes_gaining_taint": affected,
            "effective_tolerations": [
                {"key": t.key, "operator": t.operator or "Equal", "value": t.value, "effect": t.effect}
                for t in workload.tolerations
            ],
            "before": list(before),
            "after": list(after),
            "nodes_lost": lost,
            "criticality": workload.adapter.criticality,
            "detail": detail,
        }
        if existing is not None:
            evidence["nodes_with_taint"] = dict(existing)
        result.findings.append(
            Finding(
                entry=entry,
                ref=workload.ref,
                field=workload.tolerations_field,
                severity=toleration_severity(
                    entry.severity, workload.ref.namespace, workload.adapter.criticality
                ),
                confidence=CONFIDENCE,
                evidence=evidence,
                message_values={"taint": taint.text, "node": ", ".join(lost)},
            )
        )
    return result

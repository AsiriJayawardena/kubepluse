"""`toleration_missing_for_taint`: workloads that schedule onto nodes today but not once they gain a taint.

Counterfactual: add `taint` to every node matching `nodes_gaining_taint` on a copy-on-write view.
Only workloads that are `schedulable_on` at least one affected node now are candidates; a finding
reports the affected nodes they lose. DaemonSet default tolerations are included (graph). Objects
owned by a controller in the snapshot are reported through the controller.
"""

from __future__ import annotations

from kubepulse.graph.selectors import SelectorError, Taint, parse_label_selector
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
from kubepulse.prechange.severity import toleration_severity

CONFIDENCE = 0.9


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
    affected = [n.name for n in graph.nodes if gaining.matches_node(n)]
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
        evidence = {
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

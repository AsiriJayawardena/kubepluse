"""`selector_depends_on_label`: does an object's node selection change when nodes lose a label?

Counterfactual: on a copy-on-write node view, remove `label_key` from every node matching
`nodes_losing_label` (and, with `replacement_label_key`, add the replacement where it is missing,
modelling a rename). Then, for every selector field that references `label_key` (label index),
compare the selected node sets before and after. Only a change produces a finding, so a selector
that accepts the old OR the new label produces none.

Workload fields are evaluated per field (nodeSelector, required affinity), without taints: the
question is which nodes the selector picks. Objects owned by a controller in the snapshot are
reported through their controller (a Deployment, not its ReplicaSets and Pods).
"""

from __future__ import annotations

from kubepulse.graph.selectors import SelectorError, parse_label_selector
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
from kubepulse.prechange.severity import selector_severity

CONFIDENCE = 0.95


def _detail(before: tuple[str, ...], after: tuple[str, ...]) -> str:
    lost = sorted(set(before) - set(after))
    gained = sorted(set(after) - set(before))
    if lost and not after:
        return "selection becomes empty"
    if lost and gained:
        return f"selection changes: loses {', '.join(lost)}; gains {', '.join(gained)}"
    if lost:
        return f"selection shrinks from {len(before)} to {len(after)} nodes (loses {', '.join(lost)})"
    return f"selection grows from {len(before)} to {len(after)} nodes (gains {', '.join(gained)})"


def check_selector_depends_on_label(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    graph = ctx.graph
    label_key = str(entry.params["label_key"])
    replacement = entry.params.get("replacement_label_key")
    try:
        losing = parse_label_selector(str(entry.params["nodes_losing_label"]))
    except SelectorError:
        return result  # rejected by KB validation; never reached for a loaded entry
    losing_nodes = [n for n in graph.nodes if losing.matches_node(n) and label_key in n.labels]
    affected = [n.name for n in losing_nodes]
    if not affected:
        return result
    after_view = graph.nodes.without_label(label_key, affected)
    if isinstance(replacement, str) and replacement:
        for node in losing_nodes:
            after_view = after_view.with_label(replacement, node.labels[label_key], [node.name])

    for binding in graph.label_index.get(label_key, ()):
        if not binding.root:
            continue
        before = graph.selected_nodes(binding)
        after = graph.selected_nodes(binding, after_view)
        if before == after:
            continue
        lost = sorted(set(before) - set(after))
        gained = sorted(set(after) - set(before))
        severity = selector_severity(entry.severity, before, after, binding.criticality)
        evidence = {
            "selector": binding.field.text,
            "selector_language": binding.field.language,
            "label_key": label_key,
            "nodes_losing_label": affected,
            "before": list(before),
            "after": list(after),
            "nodes_lost": lost,
            "nodes_gained": gained,
            "adapter": binding.adapter.name,
            "criticality": binding.criticality,
            "detail": _detail(before, after),
        }
        result.findings.append(
            Finding(
                entry=entry,
                ref=binding.ref,
                field=binding.field.field,
                severity=severity,
                confidence=CONFIDENCE,
                evidence=evidence,
                message_values={
                    "label_key": label_key,
                    "node": ", ".join(lost or gained),
                    "value": binding.field.text,
                },
            )
        )
    return result

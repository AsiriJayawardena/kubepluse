"""`node_requirement`: a node's status field or node fact satisfies `at_risk_when` (data-formats §3.2).

Params: `source` (`node_status` or `node_facts`), `field`, `parse` (`raw`, `runtime_version`, `semver`,
`kernel`), the predicate `at_risk_when{operator, value, runtime?}` (`kubepulse.prechange.predicates`),
and the optional `when_absent` and `unless` (`kubepulse.prechange.nodereq`).

- `node_status`: `field` is a dot path from the Node object (`status.nodeInfo.containerRuntimeVersion`).
  An absent or null value is no finding and no error.
- `node_facts`: `field` is a dot path into the NodeFacts record (`kubelet.version`, `cgroup.version`,
  `runtime.version`, `kernel_modules[]`). A node with no record, or with an absent or null value,
  records a `missing_facts` error: facts that were not collected are never read as "fine".
- `when_absent` (node facts only): the value used when the leaf is absent or null but its parent is
  present, because `kubelet.config` is the kubelet config file as written and leaves defaults out. An
  absent or null parent is still `missing_facts`. The finding's evidence says the default was used.
- `unless`: a second predicate on the same node, evaluated only where `at_risk_when` holds. When it
  holds, the node is not at risk and is listed in `coverage.not_evaluated` (reason `exempt: ...`). When
  its value cannot be read (absent with no default, missing parent or record, a non-scalar) the node
  stays at risk and the gap is an error: a missing exemption is never read as "exempt".
- `[]` in `field` iterates a list; the node fires when any item satisfies the predicate.

`parse`:
- `raw` (default): the value is rendered as text and compared.
- `semver`: the value must be a semantic version (`v` prefix, pre-release and build suffixes allowed);
  one that is not is an `unparsed_value` error and the predicate is false. Non-`semver_*` operators
  then compare the original text.
- `kernel`: the value is reduced to its leading `v?N(.N){0,2}` (`parse_kernel_release`), so
  `5.10.0-21-amd64` is `5.10.0`; no leading number is `unparsed_value`. `semver_*` operators compare the
  reduced version; other operators compare the original text.
- `runtime_version`: `containerd://1.7.24` becomes runtime `containerd` and version `1.7.24`, and the
  predicate is applied to the version. With `at_risk_when.runtime` set, nodes whose runtime differs
  (compared case-insensitively) are skipped. A bare version (no `://`), as in the NodeFacts field
  `runtime.version`, takes the runtime name from the sibling `name` field when there is one.

The finding names the Node and carries `field`, `value` (the original text), the operator and the
expected values.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kubepulse.graph.model import GraphError
from kubepulse.graph.paths import Segment, Slot, resolve
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.nodes import NodeSubject, missing_facts, node_subjects
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding, NotEvaluated
from kubepulse.prechange.nodereq import Exemption, NodeRequirementParamsError, NodeRequirementSpec
from kubepulse.prechange.predicates import Evaluation, Predicate, render_value
from kubepulse.prechange.semver import parse_kernel_release, try_parse_version
from kubepulse.snapshot.nodefacts import parse_runtime_version

CONFIDENCE = 0.9


def _runtime_name_hint(record: Mapping[str, Any], segments: tuple[Segment, ...]) -> str | None:
    """For a field like `runtime.version`, the sibling `runtime.name`."""
    if len(segments) < 2 or segments[-1] != ("key", "version") or any(k == "list" for k, _ in segments):
        return None
    parent: Any = record
    for _, key in segments[:-1]:
        parent = parent.get(key) if isinstance(parent, Mapping) else None
    name = parent.get("name") if isinstance(parent, Mapping) else None
    return name if isinstance(name, str) and name else None


def _evaluate(
    pred: Predicate, parse: str, target: Any, name_hint: str | None
) -> tuple[Evaluation, dict[str, Any]]:
    """Apply `parse` then the predicate. The dict is extra evidence about what was parsed."""
    if target is None:
        return Evaluation("missing"), {}
    text = render_value(target)
    if text is None:
        return Evaluation("unparsed", None, f"{type(target).__name__} value is not a scalar"), {}
    if parse == "semver":
        if try_parse_version(text) is None:
            return Evaluation("unparsed", text, f"{text!r} is not a semantic version"), {}
        return pred.evaluate_text(text), {}
    if parse == "kernel":
        kernel = parse_kernel_release(text)
        if kernel is None:
            return Evaluation("unparsed", text, f"{text!r} has no leading numeric kernel version"), {}
        inner = (
            pred.evaluate_text(str(kernel))
            if pred.operator.startswith("semver_")
            else pred.evaluate_text(text)
        )
        return Evaluation(inner.status, text, inner.detail), {"parsed_version": str(kernel)}
    if parse == "runtime_version":
        runtime = parse_runtime_version(text)
        name = runtime.name or name_hint
        if runtime.version is None:
            return Evaluation("missing", text), {}
        parsed = {"runtime": name, "version": runtime.version}
        if pred.runtime is not None and (name or "").lower() != pred.runtime.lower():
            return Evaluation("no_match", text), parsed
        inner = pred.evaluate_text(runtime.version)
        return Evaluation(inner.status, text, inner.detail), parsed
    return pred.evaluate_text(text), {}


def _root(source: str, subject: NodeSubject) -> Mapping[str, Any] | None:
    """The document `field` is read from: the Node object or the NodeFacts record; None when absent."""
    if source == "node_status":
        return subject.obj
    return subject.facts.to_dict() if subject.facts is not None else None


def _read(
    root: Mapping[str, Any],
    segments: tuple[Segment, ...],
    has_default: bool,
    default: Any,
) -> list[tuple[Any, bool]]:
    """`(value, defaulted)` for each location at `segments`; None for absent or null.

    With a default, a leaf that is absent or null under a present parent takes it (`defaulted`). An
    absent or null parent stays None, so the caller reports `missing_facts`.
    """
    if not has_default:
        return [(slot.value if slot.present else None, False) for slot in resolve(root, segments)]
    parents = resolve(root, segments[:-1]) if len(segments) > 1 else [Slot("", True, root)]
    key = segments[-1][1]
    out: list[tuple[Any, bool]] = []
    for parent in parents:
        if not parent.present:
            out.append((None, False))
        elif isinstance(parent.value, Mapping):
            child = parent.value.get(key)
            out.append((default, True) if child is None else (child, False))
    return out


def _detail(field: str, rendered: str | None, pred: Predicate, defaulted: bool) -> str:
    rule = f"({pred.operator} {', '.join(pred.values)})"
    if defaulted:
        return f"{field} is absent; the default {rendered} applies {rule}"
    return f"{field} is {rendered} {rule}"


def _exemption(
    ex: Exemption, source: str, subject: NodeSubject, result: CheckResult
) -> tuple[bool | None, dict[str, Any]]:
    """Evaluate `unless` for one at-risk node: (held, evidence). `held` is None when it cannot be read."""
    evidence: dict[str, Any] = {
        "field": ex.field,
        "operator": ex.predicate.operator,
        "expected": list(ex.predicate.values),
        "value": None,
        "held": None,
    }
    root = _root(source, subject)
    if root is None:
        result.errors.append(missing_facts(subject, ex.field, "no NodeFacts record"))
        return None, evidence
    reads = _read(root, ex.segments, ex.has_default, ex.default)
    value, defaulted = reads[0] if reads else (None, False)
    if value is None:
        result.errors.append(missing_facts(subject, ex.field, f"{ex.field} is null or absent"))
        return None, evidence
    evaluation = ex.predicate.evaluate(value)
    evidence["value"] = evaluation.rendered
    if defaulted:
        evidence["default_used"] = True
    if evaluation.status == "unparsed":
        result.errors.append(
            GraphError(subject.ref, "unparsed_value", f"{ex.field}: {evaluation.detail}", ex.field)
        )
        return None, evidence
    held = evaluation.matched
    evidence["held"] = held
    return held, evidence


def check_node_requirement(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    try:
        spec = NodeRequirementSpec.from_params(entry.params)
    except NodeRequirementParamsError:
        return result  # rejected by KB validation; never reached for a loaded entry
    source, field, pred = spec.source, spec.field, spec.predicate
    for subject in node_subjects(ctx):
        root = _root(source, subject)
        if root is None:
            if source == "node_facts":
                result.errors.append(missing_facts(subject, field, "no NodeFacts record"))
            continue
        name_hint = _runtime_name_hint(root, spec.segments) if source == "node_facts" else None
        matched: list[tuple[Evaluation, dict[str, Any], bool]] = []
        seen_value = False
        for target, defaulted in _read(root, spec.segments, spec.has_default, spec.default):
            evaluation, parsed = _evaluate(pred, spec.parse, target, name_hint)
            if evaluation.status == "missing":
                continue
            seen_value = True
            if evaluation.status == "unparsed":
                result.errors.append(
                    GraphError(subject.ref, "unparsed_value", f"{field}: {evaluation.detail}", field)
                )
            elif evaluation.matched:
                matched.append((evaluation, parsed, defaulted))
        if not seen_value and source == "node_facts":
            result.errors.append(missing_facts(subject, field, f"{field} is null or absent"))
        if not matched:
            continue
        evaluation, parsed, defaulted = matched[0]
        evidence: dict[str, Any] = {
            "source": source,
            "field": field,
            "value": evaluation.rendered,
            "operator": pred.operator,
            "expected": list(pred.values),
            "node": subject.name,
            **parsed,
            "detail": _detail(field, evaluation.rendered, pred, defaulted),
        }
        if defaulted:
            evidence["default_used"] = True
        if spec.unless is not None:
            held, unless_evidence = _exemption(spec.unless, source, subject, result)
            if held:
                reason = (
                    f"exempt: {spec.unless.field} {spec.unless.predicate.operator} "
                    f"{', '.join(spec.unless.predicate.values)}"
                )
                if unless_evidence.get("default_used"):
                    reason += " (default used)"
                result.not_evaluated.append(NotEvaluated(subject.ref, spec.unless.field, reason))
                continue
            evidence["unless"] = unless_evidence
        result.findings.append(
            Finding(
                entry=entry,
                ref=subject.ref,
                field=field,
                severity=entry.severity,
                confidence=CONFIDENCE,
                evidence=evidence,
                message_values={"node": subject.name, "value": evaluation.rendered},
            )
        )
    return result

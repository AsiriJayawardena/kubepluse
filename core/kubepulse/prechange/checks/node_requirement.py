"""`node_requirement`: a node's status field or node fact satisfies `at_risk_when` (data-formats §3.2).

Params: `source` (`node_status` or `node_facts`), `field`, `parse` (`raw`, `runtime_version`, `semver`,
`kernel`) and the predicate `at_risk_when{operator, value, runtime?}` (`kubepulse.prechange.predicates`).

- `node_status`: `field` is a dot path from the Node object (`status.nodeInfo.containerRuntimeVersion`).
  An absent or null value is no finding and no error.
- `node_facts`: `field` is a dot path into the NodeFacts record (`kubelet.version`, `cgroup.version`,
  `runtime.version`, `kernel_modules[]`). A node with no record, or with an absent or null value,
  records a `missing_facts` error: facts that were not collected are never read as "fine".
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
from kubepulse.graph.paths import PathError, Segment, parse_path, resolve
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.nodes import NodeSubject, missing_facts, node_subjects
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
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


def _subject_targets(
    source: str, subject: NodeSubject, segments: tuple[Segment, ...]
) -> tuple[list[Any], str | None] | None:
    """The values at `field` for one node, plus the runtime-name hint; None when there is nothing to read."""
    if source == "node_status":
        if subject.obj is None:
            return None
        return [slot.value if slot.present else None for slot in resolve(subject.obj, segments)], None
    if subject.facts is None:
        return None
    record = subject.facts.to_dict()
    return [slot.value if slot.present else None for slot in resolve(record, segments)], _runtime_name_hint(
        record, segments
    )


def check_node_requirement(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    params = entry.params
    source, field = str(params["source"]), str(params["field"])
    parse = str(params.get("parse") or "raw")
    try:
        segments = parse_path(field)
        pred = Predicate.from_params(params["at_risk_when"])
    except (PathError, ValueError):
        return result  # rejected by KB validation; never reached for a loaded entry
    for subject in node_subjects(ctx):
        read = _subject_targets(source, subject, segments)
        if read is None:
            if source == "node_facts":
                result.errors.append(missing_facts(subject, field, "no NodeFacts record"))
            continue
        targets, name_hint = read
        matched: list[tuple[Evaluation, dict[str, Any]]] = []
        seen_value = False
        for target in targets:
            evaluation, parsed = _evaluate(pred, parse, target, name_hint)
            if evaluation.status == "missing":
                continue
            seen_value = True
            if evaluation.status == "unparsed":
                result.errors.append(
                    GraphError(subject.ref, "unparsed_value", f"{field}: {evaluation.detail}", field)
                )
            elif evaluation.matched:
                matched.append((evaluation, parsed))
        if not seen_value and source == "node_facts":
            result.errors.append(missing_facts(subject, field, f"{field} is null or absent"))
        if not matched:
            continue
        evaluation, parsed = matched[0]
        evidence: dict[str, Any] = {
            "source": source,
            "field": field,
            "value": evaluation.rendered,
            "operator": pred.operator,
            "expected": list(pred.values),
            "node": subject.name,
            **parsed,
            "detail": f"{field} is {evaluation.rendered} ({pred.operator} {', '.join(pred.values)})",
        }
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

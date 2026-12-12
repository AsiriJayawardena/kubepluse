"""`config_value`: a field in a config object satisfies `at_risk_when` (data-formats §3.2).

Params: `object{kind, name, namespace?, apiVersion?}`, `path` and the predicate `at_risk_when`
(`kubepulse.prechange.predicates`).

- Objects match on kind and name; `namespace` and `apiVersion` narrow the match when given (an entry
  without `namespace` matches the object in every namespace).
- `path` is a dot path from the object root, or `data.<key>|yaml.<path>`: everything between `data.`
  and `|` is the ConfigMap key (so `config.conf` works), the value is parsed as YAML and `<path>` is
  resolved inside it. `[]` iterates lists; the object fires when any item satisfies the predicate.
- A path that is absent (or null) is no finding and no error. ConfigMaps outside the snapshot's
  allowlist carry no data, so they never fire.
- A value that cannot be compared (embedded YAML that does not parse, a mapping where a scalar was
  expected, a non-version under `semver_*`) is false and records an `unparsed_value` error.

The finding names the config object; `field` is `path` as written in the entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kubepulse.graph.model import GraphError, ObjectRef
from kubepulse.graph.paths import ConfigPath, PathError, parse_config_path, resolve
from kubepulse.kb.model import KBEntry
from kubepulse.kb.yamlio import YamlError, load_text
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
from kubepulse.prechange.predicates import Evaluation, Predicate

CONFIDENCE = 0.9


def _targets(obj: Mapping[str, Any], path: ConfigPath) -> list[Any] | str:
    """The values at the path (None for absent ones), or an error text when embedded YAML cannot be read."""
    outer = [slot.value if slot.present else None for slot in resolve(obj, path.container)]
    if path.embedded is None:
        return outer
    values: list[Any] = []
    for raw in outer:
        if raw is None:
            continue
        if not isinstance(raw, str):
            return f"expected embedded YAML text, found {type(raw).__name__}"
        try:
            document = load_text(raw)
        except YamlError as exc:
            return str(exc)
        values.extend(slot.value if slot.present else None for slot in resolve(document, path.embedded))
    return values


def _matches_object(spec: Mapping[str, Any], ref: ObjectRef) -> bool:
    if ref.kind != spec["kind"] or ref.name != spec["name"]:
        return False
    if spec.get("namespace") is not None and ref.namespace != spec["namespace"]:
        return False
    return spec.get("apiVersion") is None or ref.api_version == spec["apiVersion"]


def check_config_value(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    params = entry.params
    raw_path = str(params["path"])
    try:
        path = parse_config_path(raw_path)
        pred = Predicate.from_params(params["at_risk_when"])
    except (PathError, ValueError):
        return result  # rejected by KB validation; never reached for a loaded entry
    graph = ctx.graph
    for key, obj in graph.by_key.items():
        ref = graph.refs[key]
        if not _matches_object(params["object"], ref):
            continue
        targets = _targets(obj, path)
        if isinstance(targets, str):
            result.errors.append(GraphError(ref, "unparsed_value", f"{raw_path}: {targets}", raw_path))
            continue
        matched: Evaluation | None = None
        for target in targets:
            evaluation = pred.evaluate(target)
            if evaluation.status == "unparsed":
                result.errors.append(
                    GraphError(ref, "unparsed_value", f"{raw_path}: {evaluation.detail}", raw_path)
                )
            elif evaluation.matched and matched is None:
                matched = evaluation
        if matched is None:
            continue
        result.findings.append(
            Finding(
                entry=entry,
                ref=ref,
                field=raw_path,
                severity=entry.severity,
                confidence=CONFIDENCE,
                evidence={
                    "path": raw_path,
                    "value": matched.rendered,
                    "operator": pred.operator,
                    "expected": list(pred.values),
                    "detail": f"{raw_path} is {matched.rendered} ({pred.operator} {', '.join(pred.values)})",
                },
                message_values={"value": matched.rendered},
            )
        )
    return result

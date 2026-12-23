"""Expected units for each E1 input, read from the scenario's `scenario.yaml` (docs/specs/scenarios.md) or,
for `--dev` inputs, from the synthetic generator's `synthetic.json`.

The config names, per input, the dotted path inside `scenario.yaml` that holds the expected findings
(`ground_truth.pre_change.expected_findings`, `control.expected_findings`) or an explicit empty list.
Each expected finding becomes `{category, kind, namespace, name, kb_id, min_severity}`; the category comes
from the KB entry. A `kb_id` missing from the KB keeps category `unknown` and is flagged: it can only ever
be a false negative, for every tool.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from experiments.common.normalize import KBInfo, norm_ns


def dotted(doc: Any, path: str) -> Any:
    node = doc
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            raise KeyError(f"{path}: no key {part!r}")
        node = node[part]
    return node


def expected_units(
    findings: list[Any] | None, *, input_id: str, target: str, kb: Mapping[str, KBInfo], source: str
) -> list[dict[str, Any]]:
    out = []
    for f in findings or []:
        if not isinstance(f, Mapping):
            raise ValueError(f"{source}: expected finding is not a mapping: {f!r}")
        obj = f.get("object") or {}
        kb_id = str(f.get("kb_id"))
        info = kb.get(kb_id)
        out.append(
            {
                "input_id": input_id,
                "target": target,
                "category": info.category if info else "unknown",
                "kind": str(obj.get("kind")),
                "namespace": norm_ns(obj.get("namespace")),
                "name": str(obj.get("name")),
                "kb_id": kb_id,
                "kb_known": info is not None,
                "min_severity": f.get("min_severity"),
                "source": source,
            }
        )
    return out


def from_scenario(
    scenario_yaml: Path, spec: str | list[Any], *, input_id: str, target: str, kb: Mapping[str, KBInfo]
) -> list[dict[str, Any]]:
    if isinstance(spec, list):
        return expected_units(spec, input_id=input_id, target=target, kb=kb, source="config")
    doc = yaml.safe_load(scenario_yaml.read_text(encoding="utf-8"))
    findings = dotted(doc, spec)
    if findings is not None and not isinstance(findings, list):
        raise ValueError(f"{scenario_yaml}:{spec} is not a list")
    return expected_units(
        findings, input_id=input_id, target=target, kb=kb, source=f"{scenario_yaml.name}:{spec}"
    )

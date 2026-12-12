"""Fixture `expect.yaml` (docs/specs/data-formats.md §3.4): parsing and matching against findings.

```yaml
findings:                      # [] for negative fixtures
  - kb_id: k8s-1.24-kubeadm-master-label-removed
    object: {apiVersion: crd.projectcalico.org/v1, kind: BGPPeer, name: peer-with-route-reflectors}
    field: spec.peerSelector   # optional
    min_severity: high
    # optional: selection_before, selection_after, nodes_lost, value
```

Matching follows `scenarios/lib/scenario_tool.py` (`finding_matches`) so that KB fixtures and
scenario ground truth agree: kb_id, kind and name must be equal; namespace and the API group of
`apiVersion` are compared when given; `field` when given; the finding's severity must be at least
`min_severity`. The optional extra assertions compare against `evidence.before`, `evidence.after`,
`evidence.nodes_lost` (sets) and `evidence.value`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from kubepulse.kb.model import SEVERITIES, severity_rank
from kubepulse.kb.yamlio import YamlError, load_one
from kubepulse.snapshot.formats import api_group

EXPECT_FILE: Final = "expect.yaml"
_FINDING_KEYS: Final = frozenset(
    {"kb_id", "object", "field", "min_severity", "selection_before", "selection_after", "nodes_lost", "value"}
)
_OBJECT_KEYS: Final = frozenset({"apiVersion", "kind", "namespace", "name"})


class ExpectError(ValueError):
    """A malformed expect.yaml."""


@dataclass(frozen=True)
class ExpectedFinding:
    kb_id: str
    object: Mapping[str, Any]
    min_severity: str
    field: str | None = None
    selection_before: tuple[str, ...] | None = None
    selection_after: tuple[str, ...] | None = None
    nodes_lost: tuple[str, ...] | None = None
    value: Any = None
    has_value: bool = False

    @property
    def label(self) -> str:
        ns = self.object.get("namespace")
        where = f"{ns}/" if ns else ""
        field = f" {self.field}" if self.field else ""
        return f"{self.kb_id} {self.object.get('kind')}/{where}{self.object.get('name')}{field}"

    def matches(self, finding: Mapping[str, Any]) -> bool:
        if finding.get("kb_id") != self.kb_id:
            return False
        got = finding.get("object") or {}
        if got.get("kind") != self.object.get("kind") or got.get("name") != self.object.get("name"):
            return False
        if self.object.get("namespace") and self.object.get("namespace") != got.get("namespace"):
            return False
        want_version = self.object.get("apiVersion")
        if want_version and api_group(str(want_version)) != api_group(str(got.get("apiVersion") or "")):
            return False
        if self.field and self.field != finding.get("field"):
            return False
        severity = finding.get("severity")
        if severity not in SEVERITIES or severity_rank(str(severity)) < severity_rank(self.min_severity):
            return False
        evidence = finding.get("evidence") or {}
        for want, key in (
            (self.selection_before, "before"),
            (self.selection_after, "after"),
            (self.nodes_lost, "nodes_lost"),
        ):
            if want is not None and sorted(want) != sorted(evidence.get(key) or []):
                return False
        return not (self.has_value and evidence.get("value") != self.value)


def _str_list(raw: Any, where: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ExpectError(f"{where}: expected a list of strings")
    return tuple(raw)


def parse_expect(doc: Any, where: str = EXPECT_FILE) -> list[ExpectedFinding]:
    if not isinstance(doc, Mapping) or set(doc) != {"findings"}:
        raise ExpectError(f"{where}: expected a mapping with exactly one key, findings")
    raw_findings = doc["findings"]
    if raw_findings is None:
        raw_findings = []
    if not isinstance(raw_findings, list):
        raise ExpectError(f"{where}: findings must be a list ([] for negative fixtures)")
    out: list[ExpectedFinding] = []
    for i, raw in enumerate(raw_findings):
        at = f"{where}: findings[{i}]"
        if not isinstance(raw, Mapping):
            raise ExpectError(f"{at}: expected a mapping")
        unknown = sorted(set(map(str, raw)) - _FINDING_KEYS)
        if unknown:
            raise ExpectError(f"{at}: unknown keys {unknown}")
        for key in ("kb_id", "object", "min_severity"):
            if key not in raw:
                raise ExpectError(f"{at}: {key} is required")
        if not isinstance(raw["kb_id"], str):
            raise ExpectError(f"{at}.kb_id: expected a string")
        obj = raw["object"]
        if not isinstance(obj, Mapping) or not {"kind", "name"} <= set(obj) or set(obj) - _OBJECT_KEYS:
            raise ExpectError(f"{at}.object: expected {{apiVersion?, kind, namespace?, name}}")
        if not all(isinstance(v, str) for v in obj.values() if v is not None):
            raise ExpectError(f"{at}.object: values must be strings")
        if raw["min_severity"] not in SEVERITIES:
            raise ExpectError(f"{at}.min_severity: expected one of {list(SEVERITIES)}")
        field = raw.get("field")
        if field is not None and not isinstance(field, str):
            raise ExpectError(f"{at}.field: expected a string")
        out.append(
            ExpectedFinding(
                kb_id=raw["kb_id"],
                object=dict(obj),
                min_severity=raw["min_severity"],
                field=field,
                selection_before=_str_list(raw["selection_before"], f"{at}.selection_before")
                if "selection_before" in raw
                else None,
                selection_after=_str_list(raw["selection_after"], f"{at}.selection_after")
                if "selection_after" in raw
                else None,
                nodes_lost=_str_list(raw["nodes_lost"], f"{at}.nodes_lost") if "nodes_lost" in raw else None,
                value=raw.get("value"),
                has_value="value" in raw,
            )
        )
    return out


def load_expect(fixture_dir: Path) -> list[ExpectedFinding]:
    path = fixture_dir / EXPECT_FILE
    if not path.is_file():
        raise ExpectError(f"{fixture_dir.name}: {EXPECT_FILE} is missing")
    try:
        doc = load_one(path)
    except YamlError as exc:
        raise ExpectError(str(exc)) from exc
    return parse_expect(doc, f"{fixture_dir.name}/{EXPECT_FILE}")

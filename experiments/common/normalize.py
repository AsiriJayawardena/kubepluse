"""Map every tool's output to evaluation units (experiment-run skill, E1 "Normalization").

A **unit** is `(object, category, target version)` within one input. The object is `(kind, namespace,
name)`: the API group and version are not part of it, because KubePulse names the live object (for example
`batch/v1` CronJob) while scanners name the version they matched (`batch/v1beta1`), and some removals move
a kind between groups (`extensions` to `networking.k8s.io` Ingress). Namespaces are normalised: missing,
`null`, `""` and kubent's `<undefined>` all become `""`.

Each tool's items become units with one **class**:
- a scored E1 category (`SCORED_CATEGORIES`), or
- `deprecation`: deprecated but still served at the target (scanners' deprecated-only items, and KubePulse
  entries whose `change_type` is `deprecation_warning`). Reported, never counted as TP or FP;
- `addon_api`: a Pluto item for a non-Kubernetes component (cert-manager, istio). Reported, not scored;
- `other`: a KubePulse entry outside the scored categories (for example `taint_removed`). Reported.

Anything that cannot become a unit (an item without kind or name, an unknown KB id, output that is not the
documented JSON) is returned as an **unmapped** record with the reason, and written to `unmapped.jsonl`.
Nothing is dropped silently.

Documented formats (checked against outputs on synthetic inputs, `experiments/tests/data/`):
- KubePulse `findings.json` (data-formats §4): `findings[].{kb_id, category, severity, object{apiVersion,
  kind, namespace, name}, evidence}`; the category used here comes from the KB entry (`e1_category`).
- Pluto v5 `-o json`: `{"items": [{name, namespace?, filePath, api{version, kind, deprecated-in,
  removed-in, replacement-api, component}, deprecated, removed}], "target-versions": {...}}`; `items` is
  absent when nothing is found. `removed` is Pluto's own verdict for the target version.
- kubent 0.7 `-o json`: a list of `{Name, Namespace, Kind, ApiVersion, RuleSet, ReplaceWith, Since}`;
  `RuleSet` reads "Deprecated APIs removed in 1.NN".
- kubepug 1.7 `--format json`: `{"deprecated_apis": [...] | null, "deleted_apis": [...] | null}`, each
  `{group, kind, version, k8sversion, replacement, deleted_items: [{scope, objectname, namespace?,
  location}]}`. `deleted_apis` is kubepug's verdict "removed at --k8s-version".
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCORED_CATEGORIES = (
    "api_removed",
    "label_removed",
    "taint_added",
    "flag_removed",
    "node_requirement",
    "field_removed",
    "default_changed",
    "config_value",
    "component_version",
    "readiness",
)
UNSCORED_CLASSES = ("deprecation", "addon_api", "other")
TOOLS = ("kubepulse", "pluto", "kubent", "kubepug")
BASELINES = ("pluto", "kubent", "kubepug")

# KB change_type -> E1 category. `behavior_changed` is split by check kind; `deprecation_warning` is never
# a breakage at the target. Pre-registered in experiments/PREREG.md (E1, "Categories").
_CHANGE_TYPE_CATEGORY = {
    "api_removed": "api_removed",
    "label_removed": "label_removed",
    "label_renamed": "label_removed",
    "taint_added": "taint_added",
    "flag_removed": "flag_removed",
    "field_removed": "field_removed",
    "default_changed": "default_changed",
    "node_requirement": "node_requirement",
    "addon_compatibility": "component_version",
    "readiness": "readiness",
    "deprecation_warning": "deprecation",
}
_BEHAVIOR_CHANGED_BY_KIND = {"config_value": "config_value", "node_requirement": "node_requirement"}


def e1_category(change_type: str, check_kind: str) -> str:
    """The E1 class of a KB entry (one of SCORED_CATEGORIES or UNSCORED_CLASSES)."""
    if change_type == "behavior_changed":
        return _BEHAVIOR_CHANGED_BY_KIND.get(check_kind, "other")
    return _CHANGE_TYPE_CATEGORY.get(change_type, "other")


@dataclass(frozen=True)
class KBInfo:
    kb_id: str
    change_type: str
    check_kind: str
    category: str


def kb_categories(kb_dir: Path) -> dict[str, KBInfo]:
    """`{kb_id: KBInfo}` for every valid entry, loaded with core's loader (core's environment)."""
    from kubepulse.kb.loader import load_kb

    kb = load_kb(kb_dir, check_fixtures=False)
    return {
        e.id: KBInfo(e.id, e.change_type, e.check_kind, e1_category(e.change_type, e.check_kind))
        for e in kb.entries
    }


@dataclass
class Unit:
    input_id: str
    tool: str
    view: str
    category: str
    target: str
    kind: str
    namespace: str
    name: str
    api_version: str | None = None
    kb_ids: list[str] = field(default_factory=list)
    severity: str | None = None
    source: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.category, self.kind, self.namespace, self.name)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Unit:
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class Unmapped:
    input_id: str
    tool: str
    view: str
    reason: str
    raw: Any

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def norm_ns(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text in ("", "<undefined>", "null", "None") else text


_MINOR_RE = re.compile(r"v?(\d+)\.(\d+)")


def minor_tuple(version: str | None) -> tuple[int, int] | None:
    if not version:
        return None
    m = _MINOR_RE.search(str(version))
    return (int(m.group(1)), int(m.group(2))) if m else None


# ---------------------------------------------------------------- KubePulse


def from_kubepulse(
    doc: Any, *, input_id: str, view: str, target: str, kb: Mapping[str, KBInfo]
) -> tuple[list[Unit], list[Unmapped]]:
    units: list[Unit] = []
    unmapped: list[Unmapped] = []
    if not isinstance(doc, Mapping) or not isinstance(doc.get("findings"), list):
        return [], [Unmapped(input_id, "kubepulse", view, "not a kubepulse-finding/v1 document", _clip(doc))]
    for f in doc["findings"]:
        obj = f.get("object") if isinstance(f, Mapping) else None
        kb_id = f.get("kb_id") if isinstance(f, Mapping) else None
        if not isinstance(obj, Mapping) or not obj.get("kind") or not obj.get("name"):
            unmapped.append(Unmapped(input_id, "kubepulse", view, "finding without object kind/name", f))
            continue
        info = kb.get(str(kb_id))
        if info is None:
            unmapped.append(Unmapped(input_id, "kubepulse", view, f"kb_id {kb_id!r} not in the KB", f))
            continue
        evidence = f.get("evidence") or {}
        units.append(
            Unit(
                input_id=input_id,
                tool="kubepulse",
                view=view,
                category=info.category,
                target=target,
                kind=str(obj["kind"]),
                namespace=norm_ns(obj.get("namespace")),
                name=str(obj["name"]),
                api_version=str(evidence.get("api_version") or obj.get("apiVersion") or "") or None,
                kb_ids=[info.kb_id],
                severity=f.get("severity"),
                source={"finding_id": f.get("id"), "field": f.get("field"), "via": evidence.get("via")},
            )
        )
    return units, unmapped


# ---------------------------------------------------------------- Pluto


def from_pluto(doc: Any, *, input_id: str, view: str, target: str) -> tuple[list[Unit], list[Unmapped]]:
    units: list[Unit] = []
    unmapped: list[Unmapped] = []
    if not isinstance(doc, Mapping) or ("items" not in doc and "target-versions" not in doc):
        return [], [Unmapped(input_id, "pluto", view, "not Pluto JSON output", _clip(doc))]
    items = doc.get("items") or []
    if not isinstance(items, list):
        return [], [Unmapped(input_id, "pluto", view, "items is not a list", _clip(doc))]
    for item in items:
        api = item.get("api") if isinstance(item, Mapping) else None
        if not isinstance(api, Mapping) or not api.get("kind") or not item.get("name"):
            unmapped.append(Unmapped(input_id, "pluto", view, "item without api.kind or name", item))
            continue
        component = str(api.get("component") or "")
        if component != "k8s":
            cls = "addon_api"
        elif item.get("removed") is True:
            cls = "api_removed"
        elif item.get("deprecated") is True:
            cls = "deprecation"
        else:
            unmapped.append(Unmapped(input_id, "pluto", view, "neither deprecated nor removed", item))
            continue
        units.append(
            Unit(
                input_id=input_id,
                tool="pluto",
                view=view,
                category=cls,
                target=target,
                kind=str(api["kind"]),
                namespace=norm_ns(item.get("namespace")),
                name=str(item["name"]),
                api_version=str(api.get("version") or "") or None,
                source={
                    "removed_in": api.get("removed-in"),
                    "deprecated_in": api.get("deprecated-in"),
                    "component": component,
                    "file": _basename(item.get("filePath")),
                },
            )
        )
    return units, unmapped


# ---------------------------------------------------------------- kubent

_RULESET_RE = re.compile(r"removed in (\d+\.\d+)", re.IGNORECASE)


def from_kubent(doc: Any, *, input_id: str, view: str, target: str) -> tuple[list[Unit], list[Unmapped]]:
    units: list[Unit] = []
    unmapped: list[Unmapped] = []
    if doc is None:
        return [], []
    if not isinstance(doc, list):
        return [], [Unmapped(input_id, "kubent", view, "not kubent JSON output (a list)", _clip(doc))]
    tgt = minor_tuple(target)
    for item in doc:
        if not isinstance(item, Mapping) or not item.get("Kind") or not item.get("Name"):
            unmapped.append(Unmapped(input_id, "kubent", view, "item without Kind or Name", item))
            continue
        m = _RULESET_RE.search(str(item.get("RuleSet") or ""))
        removed = minor_tuple(m.group(1)) if m else None
        if removed is None or tgt is None:
            unmapped.append(Unmapped(input_id, "kubent", view, "RuleSet names no removal version", item))
            continue
        cls = "api_removed" if removed <= tgt else "deprecation"
        units.append(
            Unit(
                input_id=input_id,
                tool="kubent",
                view=view,
                category=cls,
                target=target,
                kind=str(item["Kind"]),
                namespace=norm_ns(item.get("Namespace")),
                name=str(item["Name"]),
                api_version=str(item.get("ApiVersion") or "") or None,
                source={
                    "rule_set": item.get("RuleSet"),
                    "since": item.get("Since"),
                    "replace_with": item.get("ReplaceWith"),
                },
            )
        )
    return units, unmapped


# ---------------------------------------------------------------- kubepug


def from_kubepug(doc: Any, *, input_id: str, view: str, target: str) -> tuple[list[Unit], list[Unmapped]]:
    units: list[Unit] = []
    unmapped: list[Unmapped] = []
    if not isinstance(doc, Mapping) or not ({"deprecated_apis", "deleted_apis"} & set(doc)):
        return [], [Unmapped(input_id, "kubepug", view, "not kubepug JSON output", _clip(doc))]
    for section, cls in (("deleted_apis", "api_removed"), ("deprecated_apis", "deprecation")):
        entries = doc.get(section) or []
        if not isinstance(entries, list):
            unmapped.append(Unmapped(input_id, "kubepug", view, f"{section} is not a list", _clip(entries)))
            continue
        for api in entries:
            if not isinstance(api, Mapping) or not api.get("kind"):
                unmapped.append(Unmapped(input_id, "kubepug", view, f"{section} entry without kind", api))
                continue
            group = str(api.get("group") or "")
            version = str(api.get("version") or "")
            items = api.get("deleted_items") or []
            if not items:
                unmapped.append(Unmapped(input_id, "kubepug", view, f"{section} entry without objects", api))
                continue
            for obj in items:
                if not isinstance(obj, Mapping) or not obj.get("objectname"):
                    unmapped.append(Unmapped(input_id, "kubepug", view, "object without objectname", obj))
                    continue
                units.append(
                    Unit(
                        input_id=input_id,
                        tool="kubepug",
                        view=view,
                        category=cls,
                        target=target,
                        kind=str(api["kind"]),
                        namespace=norm_ns(obj.get("namespace")),
                        name=str(obj["objectname"]),
                        api_version=f"{group}/{version}" if group else version or None,
                        source={
                            "k8sversion": api.get("k8sversion"),
                            "scope": obj.get("scope"),
                            "file": _basename(obj.get("location")),
                        },
                    )
                )
    return units, unmapped


# ---------------------------------------------------------------- dispatch and merging

PARSERS = {"pluto": from_pluto, "kubent": from_kubent, "kubepug": from_kubepug}


def parse_json_output(tool: str, text: str, *, input_id: str, view: str) -> tuple[Any, list[Unmapped]]:
    """The JSON document in a tool's stdout. Text that is not JSON becomes unmapped lines (one per line)."""
    stripped = text.strip()
    if not stripped:
        return None, []
    try:
        return json.loads(stripped), []
    except ValueError:
        pass
    # Some tools print a banner before the document: take the first line that starts a JSON value.
    lines = stripped.splitlines()
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("{", "[")):
            try:
                doc = json.loads("\n".join(lines[i:]))
            except ValueError:
                break
            return doc, [
                Unmapped(input_id, tool, view, "non-JSON output line", ln) for ln in lines[:i] if ln.strip()
            ]
    return None, [Unmapped(input_id, tool, view, "non-JSON output line", ln) for ln in lines if ln.strip()]


def baseline_units(
    tool: str, stdout: str, *, input_id: str, view: str, target: str
) -> tuple[list[Unit], list[Unmapped]]:
    doc, unmapped = parse_json_output(tool, stdout, input_id=input_id, view=view)
    if doc is None and tool != "kubent" and not unmapped and not stdout.strip():
        return [], [Unmapped(input_id, tool, view, "empty output", "")]
    units, more = PARSERS[tool](doc, input_id=input_id, view=view, target=target)
    return units, unmapped + more


def merge_units(units: Iterable[Unit]) -> list[Unit]:
    """One unit per (input, tool, key): views, API versions and KB ids are merged (sorted, deterministic)."""
    merged: dict[tuple[str, str, tuple[str, str, str, str]], Unit] = {}
    views: dict[tuple[str, str, tuple[str, str, str, str]], set[str]] = {}
    apis: dict[tuple[str, str, tuple[str, str, str, str]], set[str]] = {}
    for u in units:
        k = (u.input_id, u.tool, u.key)
        if k not in merged:
            merged[k] = Unit(**{**u.to_dict(), "kb_ids": list(u.kb_ids)})
            views[k] = set()
            apis[k] = set()
        else:
            m = merged[k]
            m.kb_ids = sorted(set(m.kb_ids) | set(u.kb_ids))
            m.severity = _max_severity(m.severity, u.severity)
        views[k].add(u.view)
        if u.api_version:
            apis[k].add(u.api_version)
    out = []
    for k in sorted(merged):
        m = merged[k]
        m.view = "+".join(sorted(views[k]))
        m.api_version = ",".join(sorted(apis[k])) or None
        m.kb_ids = sorted(set(m.kb_ids))
        out.append(m)
    return out


_SEVERITY = ("info", "low", "medium", "high", "critical")


def severity_at_least(severity: str | None, minimum: str | None) -> bool | None:
    if minimum is None:
        return True
    if severity not in _SEVERITY or minimum not in _SEVERITY:
        return None
    return _SEVERITY.index(severity) >= _SEVERITY.index(minimum)


def _max_severity(a: str | None, b: str | None) -> str | None:
    ranked = [s for s in (a, b) if s in _SEVERITY]
    return max(ranked, key=_SEVERITY.index) if ranked else (a or b)


def _basename(path: Any) -> str | None:
    if not path:
        return None
    return Path(str(path).replace("\\", "/")).name


def _clip(value: Any, limit: int = 2000) -> Any:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"

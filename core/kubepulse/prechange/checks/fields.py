"""`field_removed` and `default_changed`: a field at a dot path is set, absent, or equal to a value.

- `kinds[]` entries are `Kind` (any API group) or `group/Kind` (`""/Pod` is not needed: use `Pod`).
- `path` uses the dot-path grammar of `kubepulse.graph.paths` (`[]` iterates lists; `["a.b/c"]` quotes a
  key containing dots or slashes).
- `path_mode: pod_spec` resolves `path` relative to the kind's pod spec (`spec` of a Pod,
  `spec.template.spec` of a Deployment, ..., `spec.jobTemplate.spec.template.spec` of a CronJob; see
  `kubepulse.graph.adapters.POD_SPEC_PATHS`). The finding's `field` and `evidence.path` are then the
  full path from the object root. A listed kind without a pod spec is never matched in this mode.
- `field_removed` fires when the field is set (present and not null) at any location.
- `default_changed` with `fires_when: absent` fires when the field is absent at any location (the
  object relies on the default); with `fires_when: equals` when it equals `value`.

When an object and its controller are both of listed kinds, only the controller is reported (a
Deployment, not also its ReplicaSets and Pods). A ReplicaSet that wants no copies is the old version a
Deployment keeps for a rollback: when its Deployment was looked at and is fine, it is no finding.
`evidence.value` is the value at the first matching
location; `evidence.locations` lists every matching location.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from kubepulse.graph.adapters import POD_SPEC_PATHS
from kubepulse.graph.model import ObjectRef
from kubepulse.graph.paths import PathError, Slot, parse_path, resolve
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding

CONFIDENCE_FIELD_REMOVED = 0.9
CONFIDENCE_DEFAULT_CHANGED = 0.7  # relying on a default is not always harmful

Predicate = Callable[[Slot], bool]


def _equal(actual: Any, want: Any) -> bool:
    """YAML equality without Python's `True == 1`: booleans only equal booleans."""
    if isinstance(actual, bool) or isinstance(want, bool):
        return actual is want
    return bool(actual == want)


def _kind_matcher(kinds: list[str]) -> Callable[[ObjectRef], bool]:
    plain = {k for k in kinds if "/" not in k}
    qualified = {tuple(k.rsplit("/", 1)) for k in kinds if "/" in k}

    def matches(ref: ObjectRef) -> bool:
        return ref.kind in plain or (ref.group, ref.kind) in qualified

    return matches


def full_path(path: str, ref: ObjectRef, path_mode: str) -> str | None:
    """`path` resolved from the object root: `pod_spec` mode prefixes the kind's pod spec path.

    None when the mode is `pod_spec` and the kind has no pod spec (nothing to resolve there).
    """
    if path_mode != "pod_spec":
        return path
    prefix = POD_SPEC_PATHS.get((ref.group, ref.kind))
    if prefix is None:
        return None
    return prefix + path if path.startswith("[") else f"{prefix}.{path}"


def _run(
    entry: KBEntry, ctx: AnalysisContext, predicate: Predicate, confidence: float, detail: str
) -> CheckResult:
    result = CheckResult()
    path = str(entry.params["path"])
    path_mode = str(entry.params.get("path_mode") or "object")
    matches_kind = _kind_matcher([str(k) for k in entry.params["kinds"]])
    graph = ctx.graph
    candidates: dict[str, tuple[ObjectRef, str, list[Slot]]] = {}
    examined: set[str] = set()
    for key, obj in graph.by_key.items():
        ref = graph.refs[key]
        if not matches_kind(ref):
            continue
        where = full_path(path, ref, path_mode)
        if where is None:
            continue
        try:
            segments = parse_path(where)
        except PathError:
            return result  # rejected by KB validation; never reached for a loaded entry
        examined.add(key)
        hits = [slot for slot in resolve(obj, segments) if predicate(slot)]
        if hits:
            candidates[key] = (ref, where, hits)
    for key, (ref, where, hits) in candidates.items():
        if any(owner in candidates for owner in graph.controller_chain(key)):
            continue
        if _kept_for_rollback(ref, graph.by_key[key]) and graph.controllers.get(key) in examined:
            continue
        evidence: dict[str, Any] = {
            "path": where,
            "locations": [slot.path for slot in hits],
            "value": hits[0].value,
            "detail": f"{detail} at {', '.join(slot.path for slot in hits)}",
        }
        replacement = entry.params.get("replacement")
        if replacement:
            evidence["replacement"] = replacement
        result.findings.append(
            Finding(
                entry=entry,
                ref=ref,
                field=where,
                severity=entry.severity,
                confidence=confidence,
                evidence=evidence,
                message_values={"value": "" if hits[0].value is None else hits[0].value},
            )
        )
    return result


def _kept_for_rollback(ref: ObjectRef, obj: Mapping[str, Any]) -> bool:
    """A ReplicaSet that wants no copies."""
    return (ref.group, ref.kind) == ("apps", "ReplicaSet") and (obj.get("spec") or {}).get("replicas") == 0


def check_field_removed(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    return _run(entry, ctx, lambda slot: slot.present, CONFIDENCE_FIELD_REMOVED, "field is set")


def check_default_changed(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    params: Mapping[str, Any] = entry.params
    if params["fires_when"] == "absent":
        return _run(
            entry,
            ctx,
            lambda slot: not slot.present,
            CONFIDENCE_DEFAULT_CHANGED,
            "field is absent (relies on the default)",
        )
    want = params.get("value")
    return _run(
        entry,
        ctx,
        lambda slot: slot.present and _equal(slot.value, want),
        CONFIDENCE_DEFAULT_CHANGED,
        f"field equals {want!r}",
    )

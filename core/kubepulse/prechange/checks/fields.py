"""`field_removed` and `default_changed`: a field at a dot path is set, absent, or equal to a value.

- `kinds[]` entries are `Kind` (any API group) or `group/Kind` (`""/Pod` is not needed: use `Pod`).
- `path` uses the dot-path grammar of `kubepulse.graph.paths` (`[]` iterates lists; `["a.b/c"]` quotes a
  key containing dots or slashes).
- `field_removed` fires when the field is set (present and not null) at any location.
- `default_changed` with `fires_when: absent` fires when the field is absent at any location (the
  object relies on the default); with `fires_when: equals` when it equals `value`.

When an object and its controller are both of listed kinds, only the controller is reported (a
Deployment, not also its ReplicaSets and Pods). `evidence.value` is the value at the first matching
location; `evidence.locations` lists every matching location.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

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


def _run(
    entry: KBEntry, ctx: AnalysisContext, predicate: Predicate, confidence: float, detail: str
) -> CheckResult:
    result = CheckResult()
    path = str(entry.params["path"])
    try:
        segments = parse_path(path)
    except PathError:
        return result  # rejected by KB validation; never reached for a loaded entry
    matches_kind = _kind_matcher([str(k) for k in entry.params["kinds"]])
    graph = ctx.graph
    candidates: dict[str, tuple[ObjectRef, list[Slot]]] = {}
    for key, obj in graph.by_key.items():
        ref = graph.refs[key]
        if not matches_kind(ref):
            continue
        hits = [slot for slot in resolve(obj, segments) if predicate(slot)]
        if hits:
            candidates[key] = (ref, hits)
    for key, (ref, hits) in candidates.items():
        if any(owner in candidates for owner in graph.controller_chain(key)):
            continue
        evidence: dict[str, Any] = {
            "path": path,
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
                field=path,
                severity=entry.severity,
                confidence=confidence,
                evidence=evidence,
                message_values={"value": "" if hits[0].value is None else hits[0].value},
            )
        )
    return result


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

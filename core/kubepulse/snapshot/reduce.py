"""Privacy and reduction rules for snapshot objects (docs/specs/data-formats.md §1).

Standard library only. Every producer runs objects through `reduce_objects` before anything is
written to disk, and the writer runs it again (it is idempotent), so a producer bug cannot leak:

- Secrets, Events, Leases, Endpoints, EndpointSlices, ControllerRevisions, ComponentStatuses and
  anything in metrics.k8s.io are dropped, including inside `List` objects (nested lists too).
- ConfigMap `data` and `binaryData` survive only for the allowlist; other ConfigMaps keep their
  metadata plus `kubepulseRedactedKeys: [sorted key names]`.
- Every literal `env[].value` becomes "<redacted>"; `valueFrom` stays. The walk is generic: any
  `env` list of name/value entries anywhere in the object, which covers `containers`,
  `initContainers` and `ephemeralContainers` in Pods, workload templates, CronJob job templates and
  CRD pod templates (and step-style CRDs such as Tekton `steps[].env`).
- `metadata.managedFields` keeps only `{manager, operation, apiVersion, time}` per entry.
- `kubectl.kubernetes.io/last-applied-configuration` becomes the JSON string `{"apiVersion","kind"}`.

Manifest input (ADR-0008): with `manifest_identities=True`, used only for objects read from manifest
files (`--from-manifests`, a fixture's `manifests/`), an object of a never-collected kind other than
Secret is kept as its identity `{apiVersion, kind, metadata: {name, namespace}}` instead of being
dropped. Secrets in any group are still dropped. Live collection and snapshot directories never set it.

Never weaken these rules without an ADR.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from kubepulse.snapshot.formats import (
    LAST_APPLIED_ANNOTATION,
    MANAGED_FIELDS_KEPT,
    REDACTED,
    REDACTED_KEYS_FIELD,
    api_group,
    canonical_json,
    configmap_data_allowed,
    is_excluded_kind,
    is_secret_kind,
)

UNIDENTIFIED = "unidentified"


@dataclass
class ReductionResult:
    """Reduced objects plus what was dropped, keyed by `group/kind` (or `unidentified`)."""

    objects: list[dict[str, Any]] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    identities: int = 0  # never-collected manifest objects kept as identities only (ADR-0008)

    def warnings(self) -> list[str]:
        """Human-readable, deterministic warnings about dropped input."""
        return [
            f"dropped {count} {what} object(s) during reduction"
            for what, count in sorted(self.dropped.items())
        ]


def _is_list(obj: Mapping[str, Any]) -> bool:
    kind = obj.get("kind")
    items = obj.get("items")
    if not isinstance(kind, str) or not isinstance(items, list):
        return False
    return kind == "List" or (kind.endswith("List") and "spec" not in obj)


def flatten(objs: Iterable[Any]) -> Iterator[Any]:
    """Expand `List` and typed `<Kind>List` objects (recursively) into their items.

    Items of a typed list (for example a raw `SecretList` API response) may lack `kind` and
    `apiVersion`; they inherit them from the list so the exclusion rules still see them.
    """
    for obj in objs:
        if isinstance(obj, Mapping) and _is_list(obj):
            list_kind = obj["kind"]
            list_api_version = obj.get("apiVersion")
            item_kind = list_kind[: -len("List")] if list_kind != "List" else None
            items: list[Any] = []
            for item in obj["items"]:
                if isinstance(item, Mapping):
                    item = dict(item)
                    if "kind" not in item and item_kind:
                        item["kind"] = item_kind
                    if "apiVersion" not in item and isinstance(list_api_version, str) and item_kind:
                        item["apiVersion"] = list_api_version
                items.append(item)
            yield from flatten(items)
        else:
            yield obj


def _identity(obj: Mapping[str, Any]) -> tuple[str, str] | None:
    api_version = obj.get("apiVersion")
    kind = obj.get("kind")
    metadata = obj.get("metadata")
    if not isinstance(api_version, str) or not api_version or not isinstance(kind, str) or not kind:
        return None
    if not isinstance(metadata, Mapping) or not isinstance(metadata.get("name"), str):
        return None
    return api_group(api_version), kind


def _reduce_managed_fields(metadata: dict[str, Any]) -> None:
    if "managedFields" not in metadata:
        return
    entries = metadata["managedFields"]
    if not isinstance(entries, list):
        del metadata["managedFields"]
        return
    metadata["managedFields"] = [
        {k: entry[k] for k in MANAGED_FIELDS_KEPT if k in entry}
        for entry in entries
        if isinstance(entry, Mapping)
    ]


def reduce_last_applied(value: object) -> str:
    """Reduce a last-applied-configuration annotation value to `{"apiVersion","kind"}` (JSON string)."""
    api_version: Any = None
    kind: Any = None
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            api_version = parsed.get("apiVersion") if isinstance(parsed.get("apiVersion"), str) else None
            kind = parsed.get("kind") if isinstance(parsed.get("kind"), str) else None
    return canonical_json({"apiVersion": api_version, "kind": kind})


def _reduce_annotations(metadata: dict[str, Any]) -> None:
    annotations = metadata.get("annotations")
    if isinstance(annotations, dict) and LAST_APPLIED_ANNOTATION in annotations:
        annotations[LAST_APPLIED_ANNOTATION] = reduce_last_applied(annotations[LAST_APPLIED_ANNOTATION])


def _reduce_configmap(obj: dict[str, Any], namespace: str, name: str) -> None:
    if configmap_data_allowed(namespace, name):
        return
    keys: set[str] = set()
    previous = obj.get(REDACTED_KEYS_FIELD)
    if isinstance(previous, list):
        keys.update(k for k in previous if isinstance(k, str))
    for data_field in ("data", "binaryData"):
        data = obj.pop(data_field, None)
        if isinstance(data, Mapping):
            keys.update(str(k) for k in data)
    obj[REDACTED_KEYS_FIELD] = sorted(keys)


def redact_env(value: Any) -> None:
    """In place: every literal `value` in any `env` list of name/value entries becomes "<redacted>"."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "env" and isinstance(child, list):
                for entry in child:
                    if isinstance(entry, dict) and "value" in entry:
                        entry["value"] = REDACTED
            redact_env(child)
    elif isinstance(value, list):
        for child in value:
            redact_env(child)


def identity_only(obj: Mapping[str, Any]) -> dict[str, Any]:
    """`{apiVersion, kind, metadata: {name, namespace}}` of a keyable object (ADR-0008)."""
    metadata = obj["metadata"]
    kept: dict[str, Any] = {"name": metadata["name"]}
    namespace = metadata.get("namespace")
    if isinstance(namespace, str) and namespace:
        kept["namespace"] = namespace
    return {"apiVersion": obj["apiVersion"], "kind": obj["kind"], "metadata": kept}


def is_identity_only(obj: Mapping[str, Any]) -> bool:
    """An object of a never-collected kind (other than Secret) that manifest input keeps as identity."""
    identity = _identity(obj)
    if identity is None:
        return False
    group, kind = identity
    return is_excluded_kind(group, kind) and not is_secret_kind(kind)


def reduce_object(obj: Mapping[str, Any], *, manifest_identities: bool = False) -> dict[str, Any] | None:
    """Reduce one (non-List) object. Returns None if it must not be collected or cannot be keyed.

    With `manifest_identities` (manifest input only, ADR-0008), a never-collected kind other than
    Secret becomes its identity instead of None. The input is not modified.
    """
    identity = _identity(obj)
    if identity is None:
        return None
    group, kind = identity
    if is_excluded_kind(group, kind):
        if manifest_identities and not is_secret_kind(kind):
            return identity_only(obj)
        return None
    reduced: dict[str, Any] = copy.deepcopy(dict(obj))
    metadata: dict[str, Any] = reduced["metadata"]
    _reduce_managed_fields(metadata)
    _reduce_annotations(metadata)
    if group == "" and kind == "ConfigMap":
        namespace = metadata.get("namespace")
        _reduce_configmap(reduced, namespace if isinstance(namespace, str) else "", metadata["name"])
    redact_env(reduced)
    return reduced


def reduce_objects(objs: Iterable[Any], *, manifest_identities: bool = False) -> ReductionResult:
    """Flatten Lists and reduce every object, recording what was dropped. Idempotent.

    `manifest_identities` is for manifest input only (ADR-0008); see `reduce_object`.
    """
    result = ReductionResult()
    for obj in flatten(objs):
        identity = _identity(obj) if isinstance(obj, Mapping) else None
        reduced = (
            reduce_object(obj, manifest_identities=manifest_identities) if isinstance(obj, Mapping) else None
        )
        if reduced is None:
            what = f"{identity[0]}/{identity[1]}" if identity else UNIDENTIFIED
            result.dropped[what] = result.dropped.get(what, 0) + 1
            continue
        if manifest_identities and is_identity_only(reduced):
            result.identities += 1
        result.objects.append(reduced)
    return result

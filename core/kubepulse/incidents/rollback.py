"""Rollbacks computed from change records (data-formats §9, "Rollback"; ADR-0009).

A model may name a change id as a `rollback` action; it never writes the patch. `compute_rollback`
builds it from the record's `before` values (data-formats §8) as a §6 `json-patch`:

- ops are reversed, last first: `replace` -> `test` the recorded value, then `replace` with
  `before`; `add` -> `test`, then `remove`; `remove` -> `add` of `before`. The `test` ops make
  the patch fail when the field changed after the record;
- annotation values (never kept) and the kubelet version (not a patch) are left as they are, and
  the rollback says so in `notes`;
- no rollback is offered (`possible: False`, with the `reason`) for a create (undoing it is a
  delete), a delete (re-creating an object is not a patch), a `redacted` record (a hidden env
  literal, ConfigMap value or flag: the previous value is unknown), an op whose `value` or `before`
  holds the stand-in `"<redacted>"` anywhere inside it (a map of annotations removed whole is not
  marked `redacted`, yet its values are stand-ins: reversing it would write them), an object whose
  generation moved past the record or whose recorded fields no longer hold the recorded values (when
  the current object is given), and a record with nothing left to reverse.

Nothing here applies anything: the patch goes to the validation chain and to people (rule 15).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.incidents.links import change_document
from kubepulse.snapshot.formats import REDACTED

# The stable version of each group whose objects the journal records, for the patch target when the
# current object is not given. Another group needs the current object (or `api_version`).
DEFAULT_API_VERSIONS: Final[Mapping[str, str]] = {
    "": "v1",
    "apps": "apps/v1",
    "batch": "batch/v1",
    "policy": "policy/v1",
    "autoscaling": "autoscaling/v2",
    "networking.k8s.io": "networking.k8s.io/v1",
    "rbac.authorization.k8s.io": "rbac.authorization.k8s.io/v1",
    "admissionregistration.k8s.io": "admissionregistration.k8s.io/v1",
    "storage.k8s.io": "storage.k8s.io/v1",
    "scheduling.k8s.io": "scheduling.k8s.io/v1",
    "node.k8s.io": "node.k8s.io/v1",
    "apiextensions.k8s.io": "apiextensions.k8s.io/v1",
    "apiregistration.k8s.io": "apiregistration.k8s.io/v1",
    "certificates.k8s.io": "certificates.k8s.io/v1",
}
_MISSING: Final = object()
_SHOWN: Final = 120


@dataclass(frozen=True)
class Rollback:
    """A computed rollback, or the reason there is none."""

    change_id: str
    object: str
    possible: bool
    reason: str | None = None
    patch: Mapping[str, Any] | None = None
    description: str = ""
    steps: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    undo: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "change_id": self.change_id,
            "object": self.object,
            "possible": self.possible,
            "reason": self.reason,
            "patch": dict(self.patch) if self.patch is not None else None,
            "description": self.description,
            "steps": list(self.steps),
            "notes": list(self.notes),
            "undo": self.undo,
        }


def _show(value: Any) -> str:
    if value is _MISSING:
        return "(absent)"
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, separators=(",", ":"))
    return text if len(text) <= _SHOWN else text[: _SHOWN - 1] + "…"


def _tokens(pointer: str) -> list[str]:
    if pointer == "":
        return []
    return [t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:]]


def resolve_pointer(document: Any, pointer: str) -> Any:
    """The value at an RFC 6901 pointer, or `_MISSING`."""
    current = document
    for token in _tokens(pointer):
        if isinstance(current, Mapping):
            if token not in current:
                return _MISSING
            current = current[token]
        elif isinstance(current, list):
            if not token.isdigit() or int(token) >= len(current):
                return _MISSING
            current = current[int(token)]
        else:
            return _MISSING
    return current


def _is_annotation(pointer: str) -> bool:
    tokens = _tokens(pointer)
    return len(tokens) >= 2 and tokens[-2] == "annotations"


def _refused(change_id: str, key: str, reason: str, notes: list[str] | None = None) -> Rollback:
    return Rollback(
        change_id, key, False, reason, description=f"No rollback: {reason}", notes=tuple(notes or ())
    )


def _holds_stand_in(value: Any) -> bool:
    """True when `value` is, or holds anywhere inside it, the hidden-value stand-in `"<redacted>"`."""
    if isinstance(value, str):
        return value == REDACTED
    if isinstance(value, Mapping):
        return any(_holds_stand_in(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_stand_in(v) for v in value)
    return False


def _hidden_names(ops: list[Mapping[str, Any]]) -> list[str]:
    names = []
    for op in ops:
        if op.get("value_changed") and not _is_annotation(str(op.get("path") or "")):
            names.append(str(op.get("key") or op.get("path")))
        elif _holds_stand_in(op.get("value")) or _holds_stand_in(op.get("before")):
            names.append(str(op.get("path")))
    return sorted(set(names))


def compute_rollback(
    change: Any, *, current: Mapping[str, Any] | None = None, api_version: str | None = None
) -> Rollback:
    """The reverse patch of one change record (`ChangeRecord` or §8 document).

    `current` is the object as the cache holds it now (reduced); with it, a rollback is refused when
    the object moved on since the record. `api_version` names the patch target's version when the
    current object is not given and the group is not in `DEFAULT_API_VERSIONS`.
    """
    doc = change_document(change)
    change_id = str(doc.get("id") or "")
    key = str(doc.get("object") or "")
    parts = key.split("/", 3)
    if len(parts) != 4:
        return _refused(change_id, key, "the record names no object")
    group, kind, namespace, name = parts
    op = doc.get("op")
    if op == "create":
        return _refused(change_id, key, "the change created the object; undoing it would delete it")
    if op == "delete":
        return _refused(change_id, key, "the change deleted the object; re-creating it is not a patch")
    diff = doc.get("diff") if isinstance(doc.get("diff"), Mapping) else {}
    ops = [
        o for o in (diff.get("ops") if isinstance(diff, Mapping) else None) or [] if isinstance(o, Mapping)
    ]
    if isinstance(diff, Mapping) and diff.get("redacted"):
        hidden = _hidden_names(ops)
        what = ", ".join(hidden) if hidden else "a value"
        return _refused(
            change_id,
            key,
            f"the change touched hidden values ({what}); KubePulse never keeps them, "
            "so it can't restore them",
        )

    if current is not None:
        generation = doc.get("generation") if isinstance(doc.get("generation"), Mapping) else {}
        after = generation.get("after") if isinstance(generation, Mapping) else None
        now = (
            (current.get("metadata") or {}).get("generation")
            if isinstance(current.get("metadata"), Mapping)
            else None
        )
        if isinstance(after, int) and isinstance(now, int) and now != after:
            return _refused(change_id, key, f"the object changed since (generation {after} -> {now})")

    body: list[dict[str, Any]] = []
    steps: list[str] = []
    notes: list[str] = []
    for item in reversed(ops):
        path = str(item.get("path") or "")
        kind_of = item.get("op")
        if item.get("value_changed"):
            if _is_annotation(path):
                notes.append(
                    f"annotation {item.get('key')} changed; annotation values are never kept, "
                    "so it stays as it is"
                )
                continue
            return _refused(change_id, key, f"the change touched a hidden value at {path}")
        if path.startswith("/status/"):
            before, after_value = _show(item.get("before", _MISSING)), _show(item.get("value", _MISSING))
            notes.append(
                f"{path} changed from {before} to {after_value}; no patch changes it, so it stays as it is"
            )
            continue
        if _holds_stand_in(item.get("value")) or _holds_stand_in(item.get("before")):
            # A map removed whole (or replaced) that held annotations shows their values as the
            # stand-in without marking the record redacted: reversing it would write "<redacted>".
            return _refused(
                change_id,
                key,
                f"the recorded value at {path or '/'} holds hidden values (shown as {REDACTED}); "
                "KubePulse never keeps them, so it can't restore them",
            )
        if kind_of == "replace" and "value" in item and "before" in item:
            body += [
                {"op": "test", "path": path, "value": item["value"]},
                {"op": "replace", "path": path, "value": item["before"]},
            ]
            steps.append(f"{path}: {_show(item['value'])} -> {_show(item['before'])}")
        elif kind_of == "add" and "value" in item:
            body += [{"op": "test", "path": path, "value": item["value"]}, {"op": "remove", "path": path}]
            steps.append(f"{path}: {_show(item['value'])} -> (absent)")
        elif kind_of == "remove" and "before" in item:
            body.append({"op": "add", "path": path, "value": item["before"]})
            steps.append(f"{path}: (absent) -> {_show(item['before'])}")
        else:
            return _refused(change_id, key, f"the record's op at {path or '/'} has no value to reverse")
    if not body:
        return _refused(
            change_id, key, "nothing to roll back: " + ("; ".join(notes) or "the record has no ops"), notes
        )

    if current is not None:
        for test in (o for o in body if o["op"] == "test"):
            if resolve_pointer(current, test["path"]) != test["value"]:
                return _refused(change_id, key, f"{test['path']} no longer holds the recorded value")

    target_version = (
        (str(current["apiVersion"]) if current is not None and current.get("apiVersion") else None)
        or api_version
        or DEFAULT_API_VERSIONS.get(group)
    )
    if target_version is None:
        return _refused(
            change_id, key, f"the API version of group {group} is unknown; pass the current object"
        )

    where = f"{namespace}/{name}" if namespace else name
    summary = "; ".join(str(s) for s in doc.get("summary") or ())
    return Rollback(
        change_id=change_id,
        object=key,
        possible=True,
        patch={
            "format": "json-patch",
            "target": {
                "apiVersion": target_version,
                "kind": kind,
                "namespace": namespace or None,
                "name": name,
            },
            "body": body,
        },
        description=f"Roll back {kind} {where} to before change {change_id}: "
        + "; ".join(steps[:3])
        + (f" (+{len(steps) - 3} more)" if len(steps) > 3 else ""),
        steps=tuple(steps),
        notes=tuple(notes),
        undo=f"Re-apply change {change_id}" + (f" ({summary})" if summary else ""),
    )

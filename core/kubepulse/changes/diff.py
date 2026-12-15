"""Desired-state comparison of two reduced objects (data-formats §8, "What is recorded" and `diff`).

1. `comparable` turns a reduced object into the part the journal compares and records:
   - everything except `status`, `apiVersion`, `kind` and `metadata`; of `metadata` only
     `labels` and `annotations` (minus ignored annotations). Nodes keep only labels, taints,
     `spec.unschedulable` and the kubelet version.
   - hidden values become `Hidden` stand-ins: env literals, ConfigMap data outside the allowlist
     (rebuilt from the key names plus the cache's digests), **every annotation value**, and
     container `command`/`args` items that the NodeFacts flag redaction would hide.
2. `patch_ops` gives RFC 6902 ops with a `before` value on `replace` and `remove`. Maps are compared
   key by key; lists of the same length item by item (so an image change is
   `/spec/template/spec/containers/0/image`); lists whose length changed are replaced whole.
   An op on a hidden value carries `key` and `value_changed: true` and no value at all.
3. `changed_fields` names the changed fields for people: named list items by name
   (`spec.template.spec.containers[web].image`), map keys with dots or slashes in brackets
   (`metadata.labels[app.kubernetes.io/name]`).

`redacted` is true when an op lost a value other than an annotation value: annotation values are
never kept, and a rollback leaves annotations as they are (data-formats §8).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from kubepulse.changes.hidden import Hidden, HiddenKind, keyed_digest, pointer
from kubepulse.snapshot.diff import diff_snapshots
from kubepulse.snapshot.formats import REDACTED, REDACTED_KEYS_FIELD, api_group, configmap_data_allowed
from kubepulse.snapshot.nodefacts import redact_flags


class _Missing:
    __slots__ = ()

    def __repr__(self) -> str:
        return "MISSING"


MISSING: Final = _Missing()
DROPPED_TOP_LEVEL: Final = frozenset({"status", "metadata", "apiVersion", "kind", REDACTED_KEYS_FIELD})
FLAG_LISTS: Final = frozenset({"command", "args"})
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# A field path token: ("key", name) for a map key, ("name", name) for a named list item,
# ("index", i) for a list position.
Token = tuple[str, str | int]
FieldPath = tuple[Token, ...]


# ---------------------------------------------------------------- comparable forms


def _group_kind(obj: Mapping[str, Any]) -> tuple[str, str]:
    api_version = obj.get("apiVersion")
    kind = obj.get("kind")
    return (
        api_group(api_version) if isinstance(api_version, str) else "",
        kind if isinstance(kind, str) else "",
    )


def _hide_annotations(annotations: Any, ignored: frozenset[str]) -> dict[str, Any] | None:
    if not isinstance(annotations, Mapping):
        return None
    hidden = {
        str(k): Hidden(keyed_digest(v), str(k), "annotation")
        for k, v in annotations.items()
        if k not in ignored
    }
    return hidden or None


def _hide_flags(items: list[Any]) -> list[Any]:
    """Command or args items that the NodeFacts flag redaction would hide become `Hidden`."""
    if not all(isinstance(i, str) for i in items):
        return items
    redacted = redact_flags(items)
    out: list[Any] = []
    for index, (item, red) in enumerate(zip(items, redacted, strict=True)):
        if red == item:
            out.append(item)
            continue
        name = item.partition("=")[0] if item.startswith("-") else ""
        if not name and index > 0 and str(items[index - 1]).startswith("-"):
            name = str(items[index - 1])
        out.append(Hidden(keyed_digest(item), name or f"[{index}]", "arg"))
    return out


def _walk_hide(value: Any, path: list[str | int], digests: Mapping[str, str], ignored: frozenset[str]) -> Any:
    """Copy `value`, replacing env literals, nested annotation values and sensitive flags."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, child in value.items():
            key = str(key)
            if key == "metadata" and isinstance(child, Mapping):
                meta = {k: _walk_hide(v, [*path, key, k], digests, ignored) for k, v in child.items()}
                if "annotations" in child:
                    hidden = _hide_annotations(child["annotations"], ignored)
                    if hidden is None:
                        meta.pop("annotations", None)
                    else:
                        meta["annotations"] = hidden
                out[key] = meta
            elif key == "env" and isinstance(child, list):
                entries: list[Any] = []
                for index, entry in enumerate(child):
                    if isinstance(entry, Mapping) and "value" in entry:
                        copied = {
                            k: _walk_hide(v, [*path, key, index, k], digests, ignored)
                            for k, v in entry.items()
                        }
                        copied["value"] = Hidden(
                            digests.get(pointer([*path, key, index, "value"])),
                            str(entry.get("name", index)),
                            "env",
                        )
                        entries.append(copied)
                    else:
                        entries.append(_walk_hide(entry, [*path, key, index], digests, ignored))
                out[key] = entries
            elif key in FLAG_LISTS and isinstance(child, list):
                out[key] = _hide_flags(list(child))
            else:
                out[key] = _walk_hide(child, [*path, key], digests, ignored)
        return out
    if isinstance(value, list):
        return [_walk_hide(child, [*path, index], digests, ignored) for index, child in enumerate(value)]
    return value


def _configmap_data(obj: Mapping[str, Any], digests: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """`data`/`binaryData` of a non-allowlisted ConfigMap rebuilt as `{key: Hidden}` maps."""
    maps: dict[str, dict[str, Any]] = {}
    placed: set[str] = set()
    for data_field in ("data", "binaryData"):
        prefix = pointer([data_field]) + "/"
        for ptr, digest in digests.items():
            if ptr.startswith(prefix):
                key = ptr[len(prefix) :].replace("~1", "/").replace("~0", "~")
                maps.setdefault(data_field, {})[key] = Hidden(digest, key, "configmap")
                placed.add(key)
    names = obj.get(REDACTED_KEYS_FIELD)
    for key in names if isinstance(names, list) else []:
        if isinstance(key, str) and key not in placed:
            maps.setdefault("data", {})[key] = Hidden(None, key, "configmap")
    return maps


def _node_comparable(obj: Mapping[str, Any]) -> dict[str, Any]:
    metadata = obj.get("metadata") or {}
    spec = obj.get("spec") or {}
    out: dict[str, Any] = {"metadata": {}}
    labels = metadata.get("labels") if isinstance(metadata, Mapping) else None
    if isinstance(labels, Mapping) and labels:
        out["metadata"]["labels"] = dict(labels)
    node_spec: dict[str, Any] = {}
    if isinstance(spec, Mapping):
        taints = spec.get("taints")
        if isinstance(taints, list) and taints:
            node_spec["taints"] = [dict(t) if isinstance(t, Mapping) else t for t in taints]
        if spec.get("unschedulable"):
            node_spec["unschedulable"] = True
    out["spec"] = node_spec  # always present: a cordon is /spec/unschedulable, not /spec
    node_info = (obj.get("status") or {}).get("nodeInfo") if isinstance(obj.get("status"), Mapping) else None
    version = node_info.get("kubeletVersion") if isinstance(node_info, Mapping) else None
    if isinstance(version, str) and version:
        out["status"] = {"nodeInfo": {"kubeletVersion": version}}
    return out


def comparable(
    obj: Mapping[str, Any], *, digests: Mapping[str, str] | None = None, ignored: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """The desired-state form of a reduced object that the journal compares and records."""
    group, kind = _group_kind(obj)
    if group == "" and kind == "Node":
        return _node_comparable(obj)
    digests = digests or {}
    body = {k: v for k, v in obj.items() if k not in DROPPED_TOP_LEVEL}
    out: dict[str, Any] = _walk_hide(body, [], digests, ignored)
    metadata = obj.get("metadata") or {}
    meta: dict[str, Any] = {}
    if isinstance(metadata, Mapping):
        labels = metadata.get("labels")
        if isinstance(labels, Mapping) and labels:
            meta["labels"] = dict(labels)
        hidden = _hide_annotations(metadata.get("annotations"), ignored)
        if hidden is not None:
            meta["annotations"] = hidden
    out["metadata"] = meta
    if group == "" and kind == "ConfigMap":
        namespace = metadata.get("namespace") if isinstance(metadata, Mapping) else None
        name = metadata.get("name") if isinstance(metadata, Mapping) else None
        if not configmap_data_allowed(
            namespace if isinstance(namespace, str) else "", name if isinstance(name, str) else ""
        ):
            out.pop("data", None)
            out.pop("binaryData", None)
            out.update(_configmap_data(obj, digests))
    return out


# ---------------------------------------------------------------- JSON Patch with before values


def _is_hidden_map(value: Any) -> bool:
    return isinstance(value, Mapping) and bool(value) and all(isinstance(v, Hidden) for v in value.values())


@dataclass
class RawOp:
    op: str
    path: tuple[str | int, ...]
    value: Any = MISSING
    before: Any = MISSING


def _ops(old: Any, new: Any, path: tuple[str | int, ...], out: list[RawOp]) -> None:
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        for key in sorted(set(old) | set(new), key=str):
            child = (*path, key)
            if key not in new:
                if _is_hidden_map(old[key]):
                    _ops(old[key], {}, child, out)
                else:
                    out.append(RawOp("remove", child, before=old[key]))
            elif key not in old:
                if _is_hidden_map(new[key]):
                    _ops({}, new[key], child, out)
                else:
                    out.append(RawOp("add", child, value=new[key]))
            else:
                _ops(old[key], new[key], child, out)
        return
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, (o, n) in enumerate(zip(old, new, strict=True)):
            _ops(o, n, (*path, index), out)
        return
    if old == new and type(old) is type(new):
        return
    out.append(RawOp("replace", path, value=new, before=old))


def raw_ops(old: Any, new: Any) -> list[RawOp]:
    out: list[RawOp] = []
    _ops(old, new, (), out)
    return out


@dataclass
class _Lossy:
    lost: bool = False


def _plain(value: Any, lossy: _Lossy) -> Any:
    """A JSON value with every `Hidden` rendered as "<redacted>"; notes values lost to reduction."""
    if isinstance(value, Hidden):
        if value.kind != "annotation":
            lossy.lost = True
        return REDACTED
    if isinstance(value, Mapping):
        return {str(k): _plain(v, lossy) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v, lossy) for v in value]
    if value == REDACTED:
        lossy.lost = True
    return value


@dataclass
class Patch:
    ops: list[dict[str, Any]] = field(default_factory=list)
    redacted: bool = False

    def document(self) -> dict[str, Any]:
        return {"format": "json-patch", "ops": self.ops, "redacted": self.redacted}


def render_ops(ops: list[RawOp]) -> Patch:
    lossy = _Lossy()
    rendered: list[dict[str, Any]] = []
    for raw in ops:
        doc: dict[str, Any] = {"op": raw.op, "path": pointer(raw.path)}
        leaf = raw.value if isinstance(raw.value, Hidden) else raw.before
        if isinstance(leaf, Hidden):
            doc["key"] = leaf.key
            doc["value_changed"] = True
            if leaf.kind != "annotation":
                lossy.lost = True
        else:
            if raw.value is not MISSING:
                doc["value"] = _plain(raw.value, lossy)
            if raw.before is not MISSING:
                doc["before"] = _plain(raw.before, lossy)
        rendered.append(doc)
    return Patch(rendered, lossy.lost)


def whole_object_op(op: str, body: Mapping[str, Any]) -> Patch:
    """The diff of a delete: one `remove` of the whole document, keeping its body as `before`."""
    lossy = _Lossy()
    doc: dict[str, Any] = {"op": op, "path": ""}
    doc["before"] = _plain(body, lossy)
    return Patch([doc], lossy.lost)


# ---------------------------------------------------------------- named field paths


def _named(items: list[Any]) -> dict[str, Any] | None:
    """`{name: item}` when every item is a map with a unique string `name`; else None."""
    if not items:
        return {}
    out: dict[str, Any] = {}
    for item in items:
        name = item.get("name") if isinstance(item, Mapping) else None
        if not isinstance(name, str) or name in out:
            return None
        out[name] = item
    return out


def _is_flat_map(value: Any) -> bool:
    return isinstance(value, Mapping) and all(
        isinstance(v, str | int | float | bool | Hidden) or v is None for v in value.values()
    )


def _fields(old: Any, new: Any, path: FieldPath, out: list[FieldPath]) -> None:
    by_key = bool(path) and path[-1][0] == "key"
    if old is MISSING and by_key and _is_flat_map(new):
        old = {}
    if new is MISSING and by_key and _is_flat_map(old):
        new = {}
    if old is MISSING and by_key and isinstance(new, list) and _named(new):
        old = []
    if new is MISSING and by_key and isinstance(old, list) and _named(old):
        new = []
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        for key in sorted(set(old) | set(new), key=str):
            _fields(old.get(key, MISSING), new.get(key, MISSING), (*path, ("key", str(key))), out)
        return
    if isinstance(old, list) and isinstance(new, list):
        old_named, new_named = _named(old), _named(new)
        if old_named is not None and new_named is not None and (old_named or new_named):
            names = list(new_named) + [n for n in old_named if n not in new_named]
            for name in names:
                _fields(
                    old_named.get(name, MISSING), new_named.get(name, MISSING), (*path, ("name", name)), out
                )
            return
        if len(old) == len(new):
            for index, (o, n) in enumerate(zip(old, new, strict=True)):
                _fields(o, n, (*path, ("index", index)), out)
            return
        out.append(path)
        return
    if old is MISSING or new is MISSING or not (old == new and type(old) is type(new)):
        out.append(path)


def changed_field_paths(old: Any, new: Any) -> list[FieldPath]:
    out: list[FieldPath] = []
    _fields(old, new, (), out)
    return out


def render_field(path: FieldPath) -> str:
    text = ""
    for kind, value in path:
        if kind == "key":
            name = str(value)
            if _IDENT.match(name):
                text += f".{name}" if text else name
            else:
                text += f"[{name}]"
        else:
            text += f"[{value}]"
    return text


def lookup(obj: Any, path: FieldPath) -> Any:
    """The value at a field path, or MISSING."""
    current = obj
    for kind, value in path:
        if kind == "key":
            if not isinstance(current, Mapping) or value not in current:
                return MISSING
            current = current[value]
        elif kind == "name":
            named = _named(current) if isinstance(current, list) else None
            if named is None or value not in named:
                return MISSING
            current = named[value]
        else:
            if not isinstance(current, list) or not isinstance(value, int) or value >= len(current):
                return MISSING
            current = current[value]
    return current


def hidden_kind(value: Any) -> HiddenKind | None:
    return value.kind if isinstance(value, Hidden) else None


# ---------------------------------------------------------------- snapshot diff with the same hiding


def hide_object(obj: Mapping[str, Any]) -> dict[str, Any]:
    """A snapshot object with annotation values and sensitive container flags replaced by `Hidden`.

    Snapshot objects are already reduced (env literals, non-allowlisted ConfigMap data), so this
    adds the two things only the journal's diff used to hide.
    """
    return _walk_hide(dict(obj), [], {}, frozenset())  # type: ignore[no-any-return]


def _render_snapshot_op(op: Mapping[str, Any]) -> dict[str, Any]:
    value = op.get("value")
    if isinstance(value, Hidden):
        return {"op": op["op"], "path": op["path"], "key": value.key, "value_changed": True}
    out = dict(op)
    if "value" in out:
        out["value"] = _plain(value, _Lossy())
    return out


def hidden_snapshot_diff(a: Any, b: Any, *, include_status: bool = False) -> dict[str, Any]:
    """`snapshot.diff.diff_snapshots` with the journal's hiding: no annotation value and no
    sensitive container flag value (`--db-password=...`) in any patch (data-formats §8, §1).

    A hidden value that changed is an op `{op, path, key, value_changed: true}`.
    """
    first = dataclasses.replace(a, objects=tuple(hide_object(o) for o in a.objects))
    second = dataclasses.replace(b, objects=tuple(hide_object(o) for o in b.objects))
    doc = diff_snapshots(first, second, include_status=include_status)
    for change in doc["changed"]:
        change["patch"] = [_render_snapshot_op(op) for op in change["patch"]]
    return doc

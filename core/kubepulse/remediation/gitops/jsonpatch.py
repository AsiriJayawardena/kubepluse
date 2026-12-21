"""RFC 6902 JSON Patch on plain values, and strategic-merge patches turned into operations.

`apply` never changes its input: it returns a patched deep copy, or raises `PatchError` saying which
operation failed and why. `test` compares as JSON does (a number is not a boolean; 1 equals 1.0).

`strategic_ops` turns a strategic-merge patch into operations against one document, for the subset
that needs no schema: nested maps, `null` to remove a key, scalars, and lists of scalars (replaced
whole). A list of objects or a `$` directive needs the object's patch strategy and merge keys, which
a manifest file does not carry, so it is refused.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any, Final

OPS: Final = frozenset({"add", "remove", "replace", "move", "copy", "test"})


class PatchError(ValueError):
    """An operation that cannot be applied to the document."""


def parse_pointer(pointer: str) -> list[str]:
    """RFC 6901 tokens of a JSON pointer (`""` is the whole document)."""
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise PatchError(f"{pointer!r} is not a JSON pointer")
    return [t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:]]


def format_pointer(tokens: Sequence[str]) -> str:
    return "".join("/" + str(t).replace("~", "~0").replace("/", "~1") for t in tokens)


def _index(segment: str, length: int, *, allow_end: bool) -> int:
    if segment == "-" and allow_end:
        return length
    if not segment.isdigit() or (len(segment) > 1 and segment.startswith("0")):
        raise PatchError(f"{segment!r} is not an array index")
    index = int(segment)
    if index > length or (index == length and not allow_end):
        raise PatchError(f"index {index} is out of range")
    return index


def resolve(document: Any, tokens: Sequence[str]) -> Any:
    """The value at `tokens`; PatchError when a step is missing."""
    node = document
    for depth, token in enumerate(tokens):
        where = format_pointer(tokens[: depth + 1])
        if isinstance(node, dict):
            if token not in node:
                raise PatchError(f"{where} does not exist")
            node = node[token]
        elif isinstance(node, list):
            node = node[_index(token, len(node), allow_end=False)]
        else:
            raise PatchError(f"{where} does not exist (its parent is not an object or array)")
    return node


def json_equal(a: Any, b: Any) -> bool:
    """Equality as JSON sees it: booleans are not numbers; 1 == 1.0; containers compared deeply."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b, strict=True))
    return type(a) is type(b) and a == b


def _parent(document: Any, tokens: Sequence[str]) -> Any:
    parent = resolve(document, tokens[:-1])
    if not isinstance(parent, dict | list):
        raise PatchError(f"{format_pointer(tokens[:-1]) or '/'} is not an object or array")
    return parent


def _add(document: Any, tokens: list[str], value: Any) -> Any:
    if not tokens:
        return copy.deepcopy(value)
    parent = _parent(document, tokens)
    if isinstance(parent, dict):
        parent[tokens[-1]] = copy.deepcopy(value)
    else:
        parent.insert(_index(tokens[-1], len(parent), allow_end=True), copy.deepcopy(value))
    return document


def _remove(document: Any, tokens: list[str]) -> Any:
    if not tokens:
        raise PatchError("removing the whole document is not a patch PR mode applies")
    resolve(document, tokens)
    parent = _parent(document, tokens)
    if isinstance(parent, dict):
        del parent[tokens[-1]]
    else:
        del parent[_index(tokens[-1], len(parent), allow_end=False)]
    return document


def apply_one(document: Any, op: Mapping[str, Any]) -> Any:
    """Apply one operation in place (the document root may be replaced: use the return value)."""
    name = op.get("op")
    if name not in OPS:
        raise PatchError(f"unknown op {name!r}")
    tokens = parse_pointer(str(op.get("path", "")))
    if name == "add":
        return _add(document, tokens, op.get("value"))
    if name == "remove":
        return _remove(document, tokens)
    if name == "replace":
        resolve(document, tokens)
        if not tokens:
            return copy.deepcopy(op.get("value"))
        parent = _parent(document, tokens)
        if isinstance(parent, dict):
            parent[tokens[-1]] = copy.deepcopy(op.get("value"))
        else:
            parent[_index(tokens[-1], len(parent), allow_end=False)] = copy.deepcopy(op.get("value"))
        return document
    if name == "test":
        actual = resolve(document, tokens)
        if not json_equal(actual, op.get("value")):
            raise PatchError(f"test failed at {format_pointer(tokens) or '/'}: the value differs")
        return document
    source = parse_pointer(str(op.get("from", "")))
    value = copy.deepcopy(resolve(document, source))
    if name == "move":
        if tokens[: len(source)] == source and len(tokens) > len(source):
            raise PatchError("move: from is a parent of path")
        document = _remove(document, source)
    return _add(document, tokens, value)


def apply(document: Any, ops: Sequence[Mapping[str, Any]]) -> Any:
    """The patched deep copy of `document`; PatchError names the failing operation."""
    out = copy.deepcopy(document)
    for number, op in enumerate(ops):
        try:
            out = apply_one(out, op)
        except PatchError as exc:
            raise PatchError(f"operation {number} ({op.get('op')} {op.get('path', '')}): {exc}") from None
    return out


def primitives(document: Any, ops: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The operations as add, remove and replace only (move and copy resolved against the document
    as it is when they run; test checked and dropped). PatchError as `apply`."""
    out: list[dict[str, Any]] = []
    current = copy.deepcopy(document)
    for number, op in enumerate(ops):
        try:
            name = op.get("op")
            if name in ("move", "copy"):
                value = copy.deepcopy(resolve(current, parse_pointer(str(op.get("from", "")))))
                if name == "move":
                    out.append({"op": "remove", "path": op.get("from", "")})
                out.append({"op": "add", "path": op.get("path", ""), "value": value})
            elif name in ("add", "remove", "replace"):
                out.append({k: v for k, v in op.items() if k in ("op", "path", "value")})
            current = apply_one(current, op)
        except PatchError as exc:
            raise PatchError(f"operation {number} ({op.get('op')} {op.get('path', '')}): {exc}") from None
    return out


def strategic_ops(document: Any, patch: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Operations that apply a strategic-merge patch to `document`, or PatchError when the patch
    needs schema knowledge (lists of objects, `$` directives)."""
    ops: list[dict[str, Any]] = []

    def walk(current: Any, change: Mapping[str, Any], path: list[str]) -> None:
        for key, value in change.items():
            where = format_pointer([*path, str(key)])
            if str(key).startswith("$"):
                raise PatchError(f"{where}: the strategic-merge directive {key} needs the object's schema")
            exists = isinstance(current, dict) and key in current
            if value is None:
                if exists:
                    ops.append({"op": "remove", "path": where})
                continue
            if isinstance(value, Mapping):
                if exists and isinstance(current[key], dict):
                    walk(current[key], value, [*path, str(key)])
                else:
                    ops.append({"op": "add", "path": where, "value": _plain(value)})
                continue
            if isinstance(value, list) and any(isinstance(item, Mapping | list) for item in value):
                raise PatchError(
                    f"{where}: a strategic-merge patch that sets a list of objects needs the object's "
                    "merge keys; use a json-patch"
                )
            if not (exists and json_equal(current[key], value)):
                ops.append({"op": "add", "path": where, "value": copy.deepcopy(value)})

    walk(document, patch, [])
    return ops


def _plain(value: Any) -> Any:
    """A strategic-merge value with its `null` removals dropped (they remove nothing new)."""
    if isinstance(value, Mapping):
        if any(str(k).startswith("$") for k in value):
            raise PatchError("the strategic-merge patch uses a $ directive, which needs the object's schema")
        return {k: _plain(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        if any(isinstance(item, Mapping | list) for item in value):
            raise PatchError(
                "a strategic-merge patch that sets a list of objects needs the object's merge keys"
            )
        return copy.deepcopy(value)
    return value

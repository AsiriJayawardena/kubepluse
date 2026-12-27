"""The undo of single fields: which fields a change touches, what they held, how to put that back.

The undo comes from two real objects, never from the plan: the object read just before the write, and
the one the API server says it stores (the answer to the dry run, then to the write). So it holds the
values as the API server writes them: `1024Mi` in a plan is stored as `1Gi`.

What counts as one field:
- a list. Its items have no lasting address, so the whole old list comes back;
- except that a named list item (a container) is passed through by its name, and found again by it;
- a map key; or the highest part of the path that is missing before or after the change, because the
  API server drops a map that becomes empty.

`None` stands for an absent value. The API server treats a null and an absent field the same way.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.remediation.gitops.jsonpatch import (
    PatchError,
    apply_one,
    format_pointer,
    json_equal,
    parse_pointer,
    resolve,
)

# What a changed field holds now.
FIX: Final = "fix"  # still the value the fix wrote
OLD: Final = "old"  # the value from before the fix
OTHER: Final = "other"  # something else: another program changed it
UNKNOWN: Final = "unknown"  # the fixer cannot read or compare it now

LABELS_AND_ANNOTATIONS: Final = (["metadata", "labels"], ["metadata", "annotations"])


class CannotChangeError(ValueError):
    """The change does not fit the object as it is now. The text says why, and never quotes a value."""


def _place(operation: Mapping[str, Any]) -> list[str]:
    """The path of an operation. It must lie in `spec`, `data`, the labels or the annotations, so nobody
    can change a finalizer, an owner reference or the status through a fix, nor through its undo."""
    tokens = parse_pointer(str(operation["path"]))
    if tokens[:1] not in (["spec"], ["data"]) and tokens[:2] not in LABELS_AND_ANNOTATIONS:
        raise CannotChangeError(f"{operation['path']} is not a field the fixer may change")
    return tokens


def read(obj: Any, tokens: Sequence[str]) -> Any:
    try:
        return resolve(obj, tokens)
    except PatchError:
        return None


# ---------------------------------------------------------------- the change


def changed_object(obj: Mapping[str, Any], operations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The object after the plan's operations. CannotChangeError when a `test` fails or one does not fit."""
    out: Any = copy.deepcopy(dict(obj))
    for op in operations:
        tokens = _place(op)
        if op["op"] == "test":
            if not json_equal(read(out, tokens), op.get("value")):
                raise CannotChangeError(f"{op['path']} has changed since the plan was made")
            continue
        try:
            out = apply_one(out, op)
        except PatchError as exc:
            raise CannotChangeError(f"the change no longer fits the object ({exc})") from None
    return out  # type: ignore[no-any-return]


def to_send(operations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The operations that change something. The `test`s have been checked on the object just read, and
    the request names that object's resourceVersion, so nothing can change in between."""
    out = []
    for op in operations:
        if op["op"] == "test":
            continue
        sent = {"op": op["op"], "path": op["path"]}
        if op["op"] != "remove":
            sent["value"] = op.get("value")
        out.append(sent)
    return out


# ---------------------------------------------------------------- the undo


@dataclass(frozen=True)
class Field:
    tokens: tuple[str, ...]
    names: tuple[tuple[int, str], ...]  # named list items on the way: position in `tokens`, item name
    fix: Any
    old: Any

    @property
    def path(self) -> str:
        return format_pointer(self.tokens)

    def find(self, obj: Mapping[str, Any]) -> list[str] | None:
        """Where the field is now: a named item may have moved within its list. None when it is gone."""
        tokens = list(self.tokens)
        for position, name in self.names:
            items = read(obj, tokens[:position])
            index = _index_of(items, name) if isinstance(items, list) else None
            if index is None:
                return None
            tokens[position] = str(index)
        return tokens

    def state(self, obj: Mapping[str, Any]) -> str:
        tokens = self.find(obj)
        if tokens is None:
            return OTHER
        value = read(obj, tokens)
        if json_equal(value, self.old):
            return OLD
        if json_equal(value, self.fix) and (value is not None or read(obj, tokens[:-1]) is not None):
            return FIX
        return OTHER

    def restore(self, tokens: Sequence[str]) -> dict[str, Any]:
        path = format_pointer(tokens)
        if self.old is None:
            return {"op": "remove", "path": path}
        return {"op": "add" if self.fix is None else "replace", "path": path, "value": self.old}


def _index_of(items: list[Any], name: str) -> int | None:
    found = [i for i, item in enumerate(items) if isinstance(item, Mapping) and item.get("name") == name]
    return found[0] if len(found) == 1 else None


def _field_at(before: Any, tokens: Sequence[str]) -> tuple[list[str], list[tuple[int, str]]]:
    """The field that an operation at `tokens` touches in the object as it was."""
    names: list[tuple[int, str]] = []
    node = before
    for depth, token in enumerate(tokens):
        if isinstance(node, list):
            item = node[int(token)] if token.isdigit() and int(token) < len(node) else None
            name = item.get("name") if isinstance(item, Mapping) else None
            last = depth == len(tokens) - 1
            if last or not isinstance(name, str) or _index_of(node, name) is None:
                return list(tokens[:depth]), names
            names.append((depth, name))
            node = item
        else:
            node = node.get(token) if isinstance(node, Mapping) else None
            if node is None:
                return list(tokens[: depth + 1]), names
    return list(tokens), names


def _kept_by_server(
    after: Any, tokens: list[str], names: list[tuple[int, str]]
) -> tuple[list[str], list[tuple[int, str]]]:
    """The field, moved up while the stored object lost its place: an emptied map, a renamed item."""
    while True:
        lost = [depth for depth, name in names if read(after, [*tokens[: depth + 1], "name"]) != name]
        if lost:
            tokens = tokens[: lost[0]]
        elif len(tokens) > 1 and read(after, tokens[:-1]) is None:
            tokens = tokens[:-1]
        else:
            return tokens, names
        names = [(depth, name) for depth, name in names if depth < len(tokens)]


def touched(
    before: Mapping[str, Any], after: Mapping[str, Any], operations: Sequence[Mapping[str, Any]]
) -> tuple[Field, ...]:
    """The fields the operations changed, with the value before and the value the API server stores."""
    places = [
        _kept_by_server(after, *_field_at(before, parse_pointer(str(op["path"]))))
        for op in operations
        if op["op"] != "test"
    ]
    fields: list[Field] = []
    for tokens, names in sorted(places, key=lambda place: len(place[0])):
        if any(tuple(tokens[: len(f.tokens)]) == f.tokens for f in fields):
            continue  # part of a field that is already there
        fields.append(Field(tuple(tokens), tuple(names), read(after, tokens), read(before, tokens)))
    return tuple(f for f in fields if not json_equal(f.fix, f.old))


def restore(obj: Mapping[str, Any], fields: Sequence[Field]) -> list[dict[str, Any]]:
    """Operations that put the old value back into every field that still holds the fix's value."""
    out = []
    for field in fields:
        if field.state(obj) == FIX and (tokens := field.find(obj)) is not None:
            out.append(field.restore(tokens))
    return out


def to_operations(fields: Sequence[Field]) -> list[dict[str, Any]]:
    """`status.applied.undoOperations`. It also works by hand, as a JSON patch: each old value comes
    back only while the field still holds the fix's value."""
    out = []
    for field in fields:
        for position, name in field.names:
            path = format_pointer([*field.tokens[: position + 1], "name"])
            out.append({"op": "test", "path": path, "value": name})
        out.append({"op": "test", "path": field.path, "value": field.fix})
        out.append(field.restore(field.tokens))
    return out


def from_operations(operations: Sequence[Mapping[str, Any]]) -> tuple[Field, ...]:
    """The fields that `to_operations` wrote down. CannotChangeError when they are somewhere else than
    where a fix may change anything."""
    fields: list[Field] = []
    tests: dict[tuple[str, ...], Any] = {}
    for op in operations:
        tokens = tuple(_place(op))
        if op["op"] == "test":
            tests[tokens] = op.get("value")
            continue
        fix = tests.pop(tokens, None)
        names = tuple((len(path) - 2, str(name)) for path, name in tests.items())
        fields.append(Field(tokens, names, fix, op.get("value")))
        tests = {}
    return tuple(fields)

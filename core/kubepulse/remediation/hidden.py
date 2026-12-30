"""The values KubePulse hides in an object, and the ones a patch would lose (data-formats §6, "Effect").

A question shows a hidden value as "<redacted>": annotations, literal environment variables, the data of
most ConfigMaps, credentials in arguments and headers. A model that replaces or removes the whole map or
list around such values drops entries it could not see. `dropped` names them.

An entry that the patch itself names (`remove` at its path, `null` or `$patch: delete` for its key) is
the model's decision and is not in the result. Neither is anything below a list entry that is gone as a
whole, such as a container. Pure functions: no input is changed, and no hidden value is ever returned by
`dropped`, only its name.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.remediation.gitops import jsonpatch
from kubepulse.remediation.pack import clean_object
from kubepulse.remediation.patched import with_hidden_keys
from kubepulse.snapshot.formats import REDACTED

_CHANGES: Final = frozenset({"add", "remove", "replace", "move"})


@dataclass(frozen=True)
class _Entry:
    """One step of a place that leads into a list: the entry with this name, or with this number."""

    name: str


Place = tuple[str | _Entry, ...]


@dataclass(frozen=True)
class _Hidden:
    """A hidden value that is gone. `path` counts list entries, `place` names them: a place stays the same
    when the patch moves the entries of a list."""

    path: tuple[str, ...]
    place: Place
    name: str


def hidden_texts(objects: Iterable[Mapping[str, Any]], keep: frozenset[str] = frozenset()) -> set[str]:
    """The texts in `objects` that a question shows as "<redacted>". They must never leave the cluster."""
    out: set[str] = set()

    def walk(real: Any, shown: Any) -> None:
        if isinstance(real, str):
            if isinstance(shown, str) and REDACTED in shown and real != shown:
                pieces = {real} if shown == REDACTED else set(real.split()) - set(shown.split())
                out.update(pieces, (p.partition("=")[2] for p in pieces if "=" in p))
        elif isinstance(real, Mapping) and isinstance(shown, Mapping):
            for key in real.keys() & shown.keys():
                walk(real[key], shown[key])
        elif isinstance(real, list) and isinstance(shown, list):
            for a, b in zip(real, shown, strict=False):
                walk(a, b)

    for obj in objects:
        walk(obj, clean_object(obj, keep))
    return out - {"", REDACTED}


def dropped(
    before: Mapping[str, Any],
    patch: Mapping[str, Any],
    after: Mapping[str, Any],
    keep: frozenset[str] = frozenset(),
) -> dict[str, list[str]]:
    """JSON pointer of a map or list -> the names of its hidden entries that the patch drops without naming
    them. `after` is the patched object, and `keep` the annotations whose values the question showed."""
    base = with_hidden_keys(before)
    lost = list(_lost(base, clean_object(base, keep), after, (), ()))
    if not lost:
        return {}
    body = patch.get("body")
    if patch.get("format") == "json-patch":
        unnamed = _unnamed_by_operations(base, body if isinstance(body, list) else [], keep)
        lost = [h for h in lost if h.place in unnamed]
    elif patch.get("format") == "strategic-merge":
        lost = [h for h in lost if not _named(body, h.place)]
    else:
        return {}  # nothing says how a manifest is applied, and what its `metadata` leaves out stays
    out: dict[str, list[str]] = {}
    for hidden in lost:
        out.setdefault(jsonpatch.format_pointer(hidden.path[:-1]), []).append(hidden.name)
    return out


def _is_hidden(value: Any) -> bool:
    return isinstance(value, str) and REDACTED in value


def _entry_name(entry: Any) -> str | None:
    """What a list entry is called: its `name`, or the one in its `metadata`."""
    if not isinstance(entry, Mapping):
        return None
    metadata = entry.get("metadata")
    name = entry.get("name") or (metadata.get("name") if isinstance(metadata, Mapping) else None)
    return str(name) if name else None


def _twin(name: str, entries: Any) -> Any:
    found = (e for e in entries if _entry_name(e) == name) if isinstance(entries, list) else iter(())
    return next(found, None)


def _lost(real: Any, shown: Any, after: Any, path: tuple[str, ...], place: Place) -> Iterator[_Hidden]:
    """The hidden values of `real` that `after` no longer has. `shown` is `real` as a question shows it."""
    if isinstance(shown, Mapping):
        for key, child in shown.items():
            here, there = (*path, str(key)), (*place, str(key))
            now = after.get(key) if isinstance(after, Mapping) else None
            if not _is_hidden(child):
                yield from _lost(real.get(key), child, now, here, there)
            elif now is None:
                yield _Hidden(here, there, str(key))
    elif isinstance(shown, list):
        for index, child in enumerate(shown):
            here = (*path, str(index))
            name = _entry_name(child)
            if _is_hidden(child):
                if not isinstance(after, list) or real[index] not in after:
                    yield _Hidden(here, (*place, _Entry(str(index))), _argument(shown, index))
            elif name is None:
                now = after[index] if isinstance(after, list) and index < len(after) else None
                if now is not None:
                    yield from _lost(real[index], child, now, here, (*place, _Entry(str(index))))
            else:
                now, there = _twin(name, after), (*place, _Entry(name))
                if _is_hidden(child.get("value")):  # {name, value}: a variable or a header
                    if now is None or now.get("value") is None:
                        yield _Hidden(here, there, name)
                elif now is not None:
                    yield from _lost(real[index], child, now, here, there)


def _argument(shown: Sequence[Any], index: int) -> str:
    """How to call a hidden command-line argument: by its flag, else by its number."""
    flag = str(shown[index]).partition("=")[0]
    if flag.startswith("-") and REDACTED not in flag:
        return flag
    before = str(shown[index - 1]) if index else ""
    return before if before.startswith("-") and REDACTED not in before else f"argument {index}"


def _unnamed_by_operations(base: Mapping[str, Any], ops: Sequence[Any], keep: frozenset[str]) -> set[Place]:
    """The places a json-patch empties from above. One operation after the other, because each one can
    move the entries of a list that the next one counts."""
    out: set[Place] = set()
    now: Any = copy.deepcopy(dict(base))
    for op in ops:
        earlier, whole = now, op.get("op") == "remove" and not op.get("path")
        now = None if whole else jsonpatch.apply_one(copy.deepcopy(earlier), op)
        if op.get("op") not in _CHANGES or not isinstance(earlier, dict):
            continue
        named = [jsonpatch.parse_pointer(str(op[key])) for key in ("path", "from") if key in op]
        for hidden in _lost(earlier, clean_object(earlier, keep), now, (), ()):
            if not any(tuple(tokens[: len(hidden.path)]) == hidden.path for tokens in named):
                out.add(hidden.place)
    return out


def _named(body: Any, place: Place) -> bool:
    """Whether a merge says something about exactly this entry."""
    node = body
    for step in place:
        if isinstance(step, _Entry):
            node = _twin(step.name, node)
            if node is None:
                return False
        elif isinstance(node, Mapping) and step in node:
            node = node[step]
        else:
            return False
    return True

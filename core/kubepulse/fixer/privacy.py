"""Which values the fixer may store, and how much of an API server's message it may show.

An object can hold values KubePulse never keeps: env literals, ConfigMap data, annotation values,
credentials in container arguments (data-formats §1 and §8). The same functions that hide them from
snapshots and the change journal decide here, so there is one definition.

- A change that touches such a field is refused: its old value could not be stored, and without a stored
  undo there is no write.
- An API server's message can quote any part of the object. `readable` takes the quoted values and every
  hidden text out before a person, the status or a log sees it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from kubepulse.changes.diff import FLAG_LISTS, hide_object
from kubepulse.redaction import Redactor, scrub_credentials
from kubepulse.remediation.gitops.jsonpatch import PatchError, json_equal, resolve
from kubepulse.service.kube import KubeApiError
from kubepulse.snapshot.formats import REDACTED
from kubepulse.snapshot.reduce import reduce_object

MAX_DETAIL: Final = 400
# The annotation `kubectl rollout restart` sets. Its value is a time, so it may be kept.
RESTARTED_AT: Final = "kubectl.kubernetes.io/restartedAt"


def _is_time(value: object) -> bool:
    try:
        return isinstance(value, str) and datetime.fromisoformat(value) is not None
    except ValueError:
        return False


class ObjectView:
    """One object, next to the form of it that KubePulse may keep."""

    def __init__(self, obj: Mapping[str, Any]) -> None:
        self._obj = {k: v for k, v in obj.items() if k != "status"}
        reduced = reduce_object(self._obj)
        self._kept = None if reduced is None else hide_object(scrub_credentials(reduced))

    def hides(self, tokens: Sequence[str]) -> bool:
        """True when the value at this place must not be kept. An absent value hides nothing."""
        try:
            value = resolve(self._obj, tokens)
        except PatchError:
            return False
        if value is None:
            return False
        if list(tokens[-2:]) == ["annotations", RESTARTED_AT] and _is_time(value):
            return False
        try:
            return not json_equal(value, resolve(self._kept, tokens))
        except PatchError:
            return True

    def hidden_texts(self) -> set[str]:
        """Every text in the object that a message may not show: what must not be kept, and every
        container argument, because a password there can look like any other word."""
        obj = dict(self._obj)
        metadata = obj.get("metadata")
        if isinstance(metadata, Mapping):
            obj["metadata"] = {k: v for k, v in metadata.items() if k != "managedFields"}
        return set(_hidden(obj, self._kept))


def _hidden(value: Any, kept: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            known = isinstance(kept, Mapping) and key not in FLAG_LISTS
            yield from _hidden(child, kept.get(key) if known else None)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            known = isinstance(kept, list) and index < len(kept)
            yield from _hidden(child, kept[index] if known else None)
    elif isinstance(value, str) and value != kept:
        yield value


# ---------------------------------------------------------------- messages of the API server

# After these words the API server quotes the value it did not like (apimachinery field errors).
_QUOTING: Final = re.compile(r"(Invalid value|Unsupported value|Duplicate value|Not found): ")
# A failed decoding quotes a piece of the raw object.
_RAW_BYTES: Final = re.compile(r",? *error found in #\d+ byte of .*", re.DOTALL)
_PLACEHOLDER: Final = re.compile(r"\bTOKEN_\d+\b")
_CLOSING: Final = {"{": "}", "[": "]"}


def _after_quoted(text: str, start: int) -> int:
    """Where the quoted value that begins at `start` ends: a string, or a JSON or Go literal."""
    opened: list[str] = []
    in_string = False
    index = start
    while index < len(text):
        char = text[index]
        if in_string:
            if char == "\\":
                index += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in _CLOSING:
            opened.append(_CLOSING[char])
        elif opened and char == opened[-1]:
            opened.pop()
        elif not opened and char in ":,]":
            return index
        index += 1
    return index


def _without_quoted(text: str) -> str:
    out, position = [], 0
    while match := _QUOTING.search(text, position):
        out.append(text[position : match.end() - 2])
        position = _after_quoted(text, match.end())
    return "".join([*out, text[position:]])


def _without_texts(text: str, hidden: Collection[str]) -> str:
    """`text` without the hidden texts, as they are and as a quoted string writes them."""
    forms = set()
    for value in hidden:
        for part in (value, *value.splitlines()):
            forms |= {part.strip(), json.dumps(part, ensure_ascii=False)[1:-1].strip()}
    for form in sorted(forms, key=len, reverse=True):
        if len(form) >= 8:
            text = text.replace(form, REDACTED)
        elif len(form) >= 4:  # a short one only as a whole word; below that it says nothing
            text = re.sub(rf"(?<!\w){re.escape(form)}(?!\w)", REDACTED, text)
    return text


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def readable(error: KubeApiError, hidden: Collection[str] = ()) -> str:
    """Why a request failed, for a person: at most 400 characters and no value KubePulse hides."""
    if error.status == 0:
        return "the API server did not answer"
    text = _RAW_BYTES.sub("", _without_quoted(error.message))
    text = Redactor(("tokens",)).text(_without_texts(text, hidden))
    text = " ".join(_PLACEHOLDER.sub(REDACTED, text).split())
    return cut(text or f"the API server answered {error.status} {error.reason}", MAX_DETAIL)

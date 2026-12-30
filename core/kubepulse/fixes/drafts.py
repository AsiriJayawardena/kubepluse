"""What the actions of an approved fix share: a `Draft`, and operations that test what they replace."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kubepulse.changes.diff import hide_object
from kubepulse.changes.hidden import Hidden
from kubepulse.fixer.fields import read
from kubepulse.fixer.model import Target
from kubepulse.fixer.privacy import RESTARTED_AT
from kubepulse.graph.selectors import LabelSelector
from kubepulse.incidents.signals import resolve_workload
from kubepulse.prechange.checks.pods import is_terminal, pod_labels
from kubepulse.remediation.gitops.jsonpatch import format_pointer, parse_pointer
from kubepulse.remediation.patched import pod_spec_pointer
from kubepulse.snapshot.formats import REDACTED, api_group, object_key
from kubepulse.snapshot.model import Snapshot

Obj = Mapping[str, Any]
Operations = tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class Draft:
    """One possible change before it is checked, or (`reason`) why it is not offered."""

    action: str
    title: str
    obj: Obj  # the target as the snapshot holds it
    operations: Operations | None = None
    sets: tuple[Obj, Obj] | None = None  # previous_revision: the ReplicaSet to go back to, the current one
    undo: str = ""
    unknown: str | None = None  # what to say when code cannot tell whether it works
    reason: str | None = None
    # What a change that is not offered would have written, to tell it from one that was tried.
    would_write: Operations | None = None

    @property
    def complete(self) -> bool:
        """Whether it holds a change that could be made."""
        return self.operations is not None or self.sets is not None


def unstored(value: Any) -> Any:
    """A copy of an object or pod template in which every value KubePulse never stores (§1, §8) is a
    stand-in: annotation values, except the restart time, and credential flags. Two stand-ins are equal
    only when the values were, so a change still shows; `stood_in` gives what may be shown."""
    out = hide_object(value)
    _keep_restart_time(value, out)
    return out


def _keep_restart_time(source: Any, out: Any) -> None:
    if isinstance(out, dict):
        for key, child in out.items():
            if key == RESTARTED_AT and isinstance(child, Hidden):
                out[key] = source[key]
            else:
                _keep_restart_time(source[key], child)
    elif isinstance(out, list):
        for before, child in zip(source, out, strict=True):
            _keep_restart_time(before, child)


def stood_in(value: Any) -> Any:
    """The same with "<redacted>" in the place of each stand-in."""
    if isinstance(value, Hidden):
        return REDACTED
    if isinstance(value, Mapping):
        return {k: stood_in(v) for k, v in value.items()}
    return [stood_in(v) for v in value] if isinstance(value, list) else value


def target_of(obj: Obj) -> Target:
    metadata = obj.get("metadata") or {}
    return Target(
        api_version=str(obj.get("apiVersion") or ""),
        kind=str(obj.get("kind") or ""),
        namespace=str(metadata.get("namespace") or ""),
        name=str(metadata.get("name") or ""),
        uid=str(metadata.get("uid") or ""),
    )


def memory_limits(operations: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The memory limits these operations set, by the pointer of their container."""
    out: dict[str, str] = {}

    def walk(tokens: list[str], value: Any) -> None:
        if isinstance(value, Mapping):
            for key, inner in value.items():
                walk([*tokens, str(key)], inner)
        elif tokens[-3:] == ["resources", "limits", "memory"]:
            out[format_pointer(tokens[:-3])] = str(value)

    for op in operations:
        if op["op"] != "test" and "value" in op:
            walk(parse_pointer(str(op["path"])), op["value"])
    return out


def group_kind(obj: Obj) -> tuple[str, str]:
    return api_group(str(obj.get("apiVersion") or "")), str(obj.get("kind") or "")


def key_label(key: str) -> str:
    """`Deployment shop/web` for `apps/Deployment/shop/web`."""
    _, kind, namespace, name = key.split("/", 3)
    return f"{kind} {namespace}/{name}" if namespace else f"{kind} {name}"


def label(obj: Obj) -> str:
    return key_label(object_key(obj))


def setting(obj: Obj, tokens: Sequence[str], value: Any) -> Operations:
    """The operations that give one field a value: a test of what is there now, then the change. A map
    that is missing on the way is made. A test without a value means that the field is absent."""
    for depth in range(1, len(tokens) + 1):
        if read(obj, tokens[:depth]) is None:
            for token in reversed(tokens[depth:]):
                value = {token: value}
            path = format_pointer(tokens[:depth])
            return {"op": "test", "path": path}, {"op": "add", "path": path, "value": value}
    path = format_pointer(tokens)
    old = copy.deepcopy(read(obj, tokens))
    return {"op": "test", "path": path, "value": old}, {"op": "replace", "path": path, "value": value}


def removing(obj: Obj, tokens: Sequence[str]) -> Operations:
    path = format_pointer(tokens)
    old = copy.deepcopy(read(obj, tokens))
    return {"op": "test", "path": path, "value": old}, {"op": "remove", "path": path}


def spec_tokens(workload: Obj) -> list[str]:
    return parse_pointer(pod_spec_pointer(workload))


def controllers_of(snapshot: Snapshot, namespace: str, selector: LabelSelector) -> list[str]:
    """The keys of what runs the pods in `namespace` that a selector picks."""
    prefix = f"/Pod/{namespace}/"
    return sorted(
        {
            resolve_workload(pod, snapshot.get)
            for key, pod in snapshot.by_key.items()
            if key.startswith(prefix) and not is_terminal(pod) and selector.matches(pod_labels(pod))
        }
    )

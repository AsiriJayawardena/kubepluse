"""Which program changed a field, read from the object's `managedFields`.

The API server notes for every writer which fields it set last. The owner of a changed field is the one
who changed it. A removed field has no owner any more; then the newest writer is the best guess, without
the controller manager, which touches most workloads after any change.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.changes.attribution import normalise_time

FIELD_MANAGER: Final = "kubepulse-fixer"
CONTROLLER_MANAGER: Final = "kube-controller-manager"


@dataclass(frozen=True)
class ChangedBy:
    manager: str
    at: str | None

    def to_status(self) -> dict[str, str]:
        out = {"manager": self.manager[:128]}
        if self.at is not None:
            out["at"] = self.at
        return out


def _owns(owned: Any, node: Any, tokens: Sequence[str]) -> bool:
    """Whether a `fieldsV1` tree holds the field at `tokens` of `node`. A tree that ends early owns
    everything below: the API server treats that map or list as one value."""
    for token in tokens:
        if not isinstance(owned, Mapping):
            return False
        if not owned:
            return True
        if isinstance(node, list):
            node = node[int(token)] if token.isdigit() and int(token) < len(node) else None
            name = node.get("name") if isinstance(node, Mapping) else None
            key = next((k for k in owned if k.startswith("k:") and _key_name(k) == name), None)
        else:
            node = node.get(token) if isinstance(node, Mapping) else None
            key = f"f:{token}"
        if key is None or key not in owned:
            return False
        owned = owned[key]
    return True


def _key_name(key: str) -> Any:
    try:
        parsed = json.loads(key[2:])
    except ValueError:
        return None
    return parsed.get("name") if isinstance(parsed, Mapping) else None


def who_changed(obj: Mapping[str, Any], fields: Iterable[Sequence[str]]) -> ChangedBy | None:
    """The newest owner of one of these fields, or the newest writer when nobody owns them."""
    paths = [list(tokens) for tokens in fields]
    entries = [
        entry
        for entry in (obj.get("metadata") or {}).get("managedFields") or ()
        if isinstance(entry, Mapping) and entry.get("manager") and entry.get("subresource") != "status"
    ]
    owners = [e for e in entries if any(_owns(e.get("fieldsV1"), obj, tokens) for tokens in paths)]
    others = [e for e in entries if e["manager"] not in (FIELD_MANAGER, CONTROLLER_MANAGER)]
    candidates = owners or others
    if not candidates:
        return None
    newest = max(candidates, key=lambda e: normalise_time(e.get("time")) or "")
    return ChangedBy(str(newest["manager"]), normalise_time(newest.get("time")))

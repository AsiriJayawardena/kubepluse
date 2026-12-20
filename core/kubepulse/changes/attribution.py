"""Who changed an object: the manager (tool) and the actor class (data-formats §8 `manager`, `actor`).

The reduced managedFields keep `{manager, operation, apiVersion, time}` per entry; the old and new
entries are compared as whole tuples, so operation and time count. In this order (`basis`):

1. `touched`: an update refreshes the `time` of the entry it wrote, so the writer is an entry whose
   tuple is new compared with the previous object. Among those the newest wins (ties: the later
   entry). On a create every entry is new.
2. `removed`: nothing was touched, and exactly one manager's entry is gone. The API server drops a
   manager's entry when the last field it owned is removed, and a pure removal moves no `time`:
   `kubectl uncordon` removes `spec.unschedulable`, and the entry `kubectl cordon` wrote vanishes.
   That manager made the removal; the record's time is the time core observed it (the vanished
   entry's `time` is the earlier write).
3. `newest`: otherwise (several writes in the same second by the same manager, no managedFields
   before, several entries gone, or a removal by a manager that still owns other fields, which
   leaves no trace in the reduced form) the newest entry overall. This can name a controller for a
   user's removal; the §8 format has no attribution-confidence field, so `basis` stays internal.

A delete names no manager: managedFields record writers, not deleters, and KubePulse does not read
the API server's audit log.

`actor` is `controller` when the manager is in `core.changes.controllerManagers`, `user` for any
other manager, and `unknown` when there is none.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

Actor = Literal["user", "controller", "unknown"]
Basis = Literal["touched", "removed", "newest", "none"]
Entry = tuple[str, str, str, str]  # manager, operation, apiVersion, time


@dataclass(frozen=True)
class Attribution:
    manager: str | None
    operation: str | None
    actor: Actor
    time: str | None  # the chosen entry's time, normalised to YYYY-MM-DDTHH:MM:SSZ; None = not this change's
    basis: Basis = "none"


def normalise_time(value: Any) -> str | None:
    """An RFC 3339 timestamp as `YYYY-MM-DDTHH:MM:SSZ` (UTC), or None when it does not parse."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _entries(obj: Mapping[str, Any] | None) -> list[Entry]:
    metadata = obj.get("metadata") if obj is not None else None
    raw = metadata.get("managedFields") if isinstance(metadata, Mapping) else None
    out = []
    for entry in raw if isinstance(raw, list) else []:
        if (
            not isinstance(entry, Mapping)
            or not isinstance(entry.get("manager"), str)
            or not entry["manager"]
        ):
            continue
        out.append(
            (
                entry["manager"],
                str(entry.get("operation") or ""),
                str(entry.get("apiVersion") or ""),
                str(entry.get("time") or ""),
            )
        )
    return out


def _newest(entries: list[Entry]) -> Entry | None:
    best: Entry | None = None
    best_time = ""
    for entry in entries:
        when = normalise_time(entry[3]) or ""
        if best is None or when >= best_time:
            best, best_time = entry, when
    return best


def _vanished(previous: list[Entry], current: list[Entry]) -> list[Entry]:
    """Entries of the old object whose (manager, operation, apiVersion) the new object no longer has."""
    left = Counter(entry[:3] for entry in current)
    gone = []
    for entry in previous:
        if left[entry[:3]] > 0:
            left[entry[:3]] -= 1
        else:
            gone.append(entry)
    return gone


def actor_of(manager: str | None, controller_managers: Collection[str]) -> Actor:
    if not manager:
        return "unknown"
    return "controller" if manager in controller_managers else "user"


def attribute(
    old: Mapping[str, Any] | None,
    new: Mapping[str, Any] | None,
    *,
    controller_managers: Collection[str],
) -> Attribution:
    """Attribution of a create (old None), update, or delete (new None)."""
    if new is None:
        return Attribution(None, None, "unknown", None)
    current = _entries(new)
    old_entries = _entries(old)
    previous = Counter(old_entries)
    touched = []
    for entry in current:
        if previous[entry] > 0:
            previous[entry] -= 1
        else:
            touched.append(entry)
    chosen = _newest(touched)
    basis: Basis = "touched"
    if chosen is None:
        gone = _vanished(old_entries, current)
        if len({entry[0] for entry in gone}) == 1:
            chosen, basis = _newest(gone), "removed"
        else:
            chosen, basis = _newest(current), "newest"
    if chosen is None:
        return Attribution(None, None, "unknown", None)
    manager, operation, _, when = chosen
    return Attribution(
        manager,
        operation or None,
        actor_of(manager, controller_managers),
        normalise_time(when) if basis == "touched" else None,
        basis,
    )

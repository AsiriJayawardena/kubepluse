"""Who changed an object: the manager (tool) and the actor class (data-formats §8 `manager`, `actor`).

The reduced managedFields keep `{manager, operation, apiVersion, time}` per entry. An update
refreshes the `time` of the entries it touched, so the entry this change wrote is one whose tuple
is new compared with the previous object. Among those the newest wins (ties: the later entry). When
no entry changed (several writes in the same second by the same manager, or no managedFields
before) the newest entry overall is used. A delete names no manager: managedFields record writers,
not deleters, and KubePulse does not read the API server's audit log.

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


@dataclass(frozen=True)
class Attribution:
    manager: str | None
    operation: str | None
    actor: Actor
    time: str | None  # the chosen entry's time, normalised to YYYY-MM-DDTHH:MM:SSZ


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


def _entries(obj: Mapping[str, Any] | None) -> list[tuple[str, str, str, str]]:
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


def _newest(entries: list[tuple[str, str, str, str]]) -> tuple[str, str, str, str] | None:
    best: tuple[str, str, str, str] | None = None
    best_time = ""
    for entry in entries:
        when = normalise_time(entry[3]) or ""
        if best is None or when >= best_time:
            best, best_time = entry, when
    return best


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
    previous = Counter(_entries(old))
    touched = []
    for entry in current:
        if previous[entry] > 0:
            previous[entry] -= 1
        else:
            touched.append(entry)
    chosen = _newest(touched) or _newest(current)
    if chosen is None:
        return Attribution(None, None, "unknown", None)
    manager, operation, _, when = chosen
    return Attribution(
        manager,
        operation or None,
        actor_of(manager, controller_managers),
        normalise_time(when) if chosen in touched else None,
    )

"""Small questions about the stored record of a fix (data-formats §11), and its times. Pure."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from kubepulse.fixer.model import format_time, parse_time
from kubepulse.store.repo import object_key_of

Record = Mapping[str, Any]


def candidate(record: Record, candidate_id: str | None) -> Mapping[str, Any] | None:
    found: Mapping[str, Any] | None = next(
        (c for c in record["candidates"] if c["id"] == candidate_id), None
    )
    return found


def approved(record: Record) -> Mapping[str, Any] | None:
    approval = record["approval"]
    return None if approval is None else candidate(record, approval["candidate_id"])


def about(record: Record) -> dict[str, Any]:
    """What every audit entry of a fix says: the finding or incident, and the object once it is known."""
    trigger, chosen = record["trigger"], approved(record)
    concerned = record["candidates"] if chosen is None else [chosen]
    objects = {object_key_of(c["target"]) for c in concerned}
    known = {"object": objects.pop()} if len(objects) == 1 else {}
    return {trigger["type"]: trigger["id"], **known}


def entered(record: Record) -> str:
    """When the fix came into its state."""
    return str(record["timeline"][-1]["at"])


def seconds_between(earlier: str, later: str) -> float:
    return (parse_time(later) - parse_time(earlier)).total_seconds()


def seconds_after(at: str, seconds: float) -> str:
    return format_time(parse_time(at) + timedelta(seconds=seconds))

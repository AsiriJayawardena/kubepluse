"""Shared FastAPI dependencies: the service object, pagination parameters and store calls."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import Depends, Query, Request

from kubepulse.api.auth import require_read
from kubepulse.api.problems import ProblemError
from kubepulse.service.core import CoreService
from kubepulse.store.repo import CursorError

DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 500
TS_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"


def get_core(request: Request) -> CoreService:
    core: CoreService = request.app.state.core
    return core


Core = Annotated[CoreService, Depends(get_core)]
Reader = Annotated[str, Depends(require_read)]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size (default 50, max 500).")]
Cursor = Annotated[str | None, Query(max_length=2048, description="Opaque cursor from next_cursor.")]


async def store_call[T](call: Callable[[], T]) -> T:
    """Run a blocking store call off the event loop; a bad cursor becomes a 400 problem."""
    try:
        return await asyncio.to_thread(call)
    except CursorError:
        raise ProblemError(400, "invalid cursor", problem_type="invalid-cursor") from None


def not_found(what: str) -> ProblemError:
    return ProblemError(404, f"{what} not found", problem_type="not-found")


def invalid(detail: str) -> ProblemError:
    return ProblemError(400, detail, problem_type="invalid-parameter")


def parse_time(value: str | None, parameter: str) -> str | None:
    """An RFC 3339 timestamp with an offset, as the store's `YYYY-MM-DDTHH:MM:SSZ` (UTC)."""
    if value is None or value == "":
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise invalid(f"{parameter} must be an RFC 3339 timestamp such as 2026-12-13T10:00:00Z") from None
    if parsed.tzinfo is None:
        raise invalid(f"{parameter} needs a time zone offset (for example Z)")
    return parsed.astimezone(UTC).strftime(TS_FORMAT)


def format_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime(TS_FORMAT)


def parse_choices(value: str | None, allowed: tuple[str, ...], parameter: str) -> tuple[str, ...]:
    """A comma-separated list of allowed values; `all` (or nothing) means no filter (empty tuple)."""
    chosen = tuple(dict.fromkeys(v.strip() for v in (value or "").split(",") if v.strip()))
    if not chosen or "all" in chosen:
        return ()
    if any(v not in allowed for v in chosen):
        # The offending input is not echoed (problems.py).
        raise invalid(f"unknown {parameter} value; use {', '.join(allowed)} or all")
    return chosen

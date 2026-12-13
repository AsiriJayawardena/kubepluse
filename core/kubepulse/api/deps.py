"""Shared FastAPI dependencies: the service object, pagination parameters and store calls."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Final

from fastapi import Depends, Query, Request

from kubepulse.api.auth import require_read
from kubepulse.api.problems import ProblemError
from kubepulse.service.core import CoreService
from kubepulse.store.repo import CursorError

DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 500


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

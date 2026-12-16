"""`GET /api/v1/audit`: provider calls (redacted, data-formats §6) and audited API actions (api.md).

Newest first, ordered by (ts desc, type, ref); the cursor is that triple. `from` and `to` are
inclusive and optional. Provider calls hold only redacted prompts: the reverse redaction map is never
stored, and API keys never reach the store.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from kubepulse.api.deps import (
    DEFAULT_LIMIT,
    Core,
    Cursor,
    Limit,
    Reader,
    invalid,
    parse_choices,
    parse_time,
    store_call,
)
from kubepulse.api.models import AuditList
from kubepulse.api.problems import responses
from kubepulse.api.routes.changes import FromQuery, ToQuery
from kubepulse.store.repo import AUDIT_TYPES

router = APIRouter(prefix="/api/v1", tags=["audit"])


@router.get("/audit", response_model=AuditList, responses=responses(400, 401, 422, 501))
async def list_audit(
    core: Core,
    _: Reader,
    from_: FromQuery = None,
    to: ToQuery = None,
    type_: Annotated[
        str | None,
        Query(
            alias="type", max_length=64, description="provider_call, action; comma-separated. Default both."
        ),
    ] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    from_ts = parse_time(from_, "from")
    to_ts = parse_time(to, "to")
    if from_ts and to_ts and from_ts > to_ts:
        raise invalid("from is after to")
    types = parse_choices(type_, AUDIT_TYPES, "type")
    page = await store_call(
        lambda: core.store.audit_page(from_ts=from_ts, to_ts=to_ts, types=types, limit=limit, cursor=cursor)
    )
    return {"items": page.items, "next_cursor": page.next_cursor}

"""`GET /api/v1/timeline`: changes, findings (and later events, detections, steps, remediations and
incidents) on one time axis, newest first (docs/specs/api.md).

The window defaults to the 24 hours before `to` (default: now). Types that have no store yet are
accepted and contribute nothing (the phasing is in api.md).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Query

from kubepulse.api.deps import (
    DEFAULT_LIMIT,
    Core,
    Cursor,
    Limit,
    Reader,
    format_time,
    invalid,
    parse_choices,
    parse_time,
    store_call,
)
from kubepulse.api.models import Timeline
from kubepulse.api.problems import responses
from kubepulse.api.routes.changes import DEFAULT_ACTORS, ActorQuery, FromQuery, ToQuery
from kubepulse.changes.record import ACTORS
from kubepulse.service.timeline import TYPES, TimelineQuery, timeline
from kubepulse.store.repo import CursorError, decode_cursor

router = APIRouter(prefix="/api/v1", tags=["timeline"])
DEFAULT_WINDOW: Final = timedelta(hours=24)


@router.get("/timeline", response_model=Timeline, responses=responses(400, 401, 422, 501))
async def get_timeline(
    core: Core,
    _: Reader,
    from_: FromQuery = None,
    to: ToQuery = None,
    types: Annotated[
        str | None, Query(max_length=128, description=f"{', '.join(TYPES)}; comma-separated. Default all.")
    ] = None,
    actor: ActorQuery = DEFAULT_ACTORS,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    to_ts = parse_time(to, "to") or format_time(datetime.now(UTC))
    from_ts = parse_time(from_, "from") or format_time(datetime.fromisoformat(to_ts) - DEFAULT_WINDOW)
    if from_ts > to_ts:
        raise invalid("from is after to")
    after: tuple[str, str, str] | None = None
    if cursor:
        try:
            ts, item_type, ref = decode_cursor(cursor, 3)
        except CursorError:
            raise invalid("invalid cursor") from None
        if item_type not in TYPES:
            raise invalid("invalid cursor")
        after = (str(ts), str(item_type), str(ref))
    query = TimelineQuery(
        from_ts=from_ts,
        to_ts=to_ts,
        types=parse_choices(types, TYPES, "type") or TYPES,
        actors=parse_choices(actor, ACTORS, "actor"),
        limit=limit,
        after=after,
        detection_gap_seconds=2.0 * core.settings.intelligence.runtime.window_seconds,
    )
    page = await store_call(lambda: timeline(core.store, query))
    return {"items": page.items, "next_cursor": page.next_cursor}

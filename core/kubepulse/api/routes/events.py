"""`GET /api/v1/events` and `GET /api/v1/events/{id}`: stored Kubernetes Events (data-formats §10;
api.md "Events").

Every replica serves them from the store. Rows are episodes of (regarding, reason, reporting
controller), latest occurrence first. Notes were scrubbed of credentials before they were stored.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from kubepulse.api.deps import (
    DEFAULT_LIMIT,
    Core,
    Cursor,
    Limit,
    Reader,
    invalid,
    not_found,
    parse_choices,
    parse_time,
    store_call,
)
from kubepulse.api.problems import responses
from kubepulse.api.routes.changes import FromQuery, ToQuery
from kubepulse.store.events import REASON_WIDTH, TYPES, EventFilter

router = APIRouter(prefix="/api/v1", tags=["events"])
MAX_REASONS: Final = 20


class _Out(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class KubeEvent(_Out):
    """A stored Kubernetes Event episode (data-formats §10, `kubepulse-event/v1`)."""

    id: str = Field(description="e_ plus 16 hex digits.")
    ts: str = Field(description="The latest occurrence.")
    first_seen: str = Field(description="The earliest occurrence of the episode.")
    type: str = Field(description="Normal or Warning.")
    reason: str
    regarding: str = Field(description="Object key group/kind/namespace/name of the Event's object.")
    note: str = Field(description="The newest message, scrubbed of credentials, at most 1,024 characters.")
    reporting_controller: str = Field(
        description='reportingController, else deprecatedSource.component, else "".'
    )
    count: int = Field(description="Occurrences in the episode.")


class KubeEventList(_Out):
    items: list[KubeEvent]
    next_cursor: str | None = None


@router.get("/events", response_model=KubeEventList, responses=responses(400, 401, 422, 501))
async def list_events(
    core: Core,
    _: Reader,
    from_: FromQuery = None,
    to: ToQuery = None,
    object_: Annotated[
        str | None,
        Query(
            alias="object", max_length=1024, description="Exact object key, e.g. /Pod/shop/web-7d9f8-abcde."
        ),
    ] = None,
    namespace: Annotated[
        str | None, Query(max_length=253, description='"" selects cluster-scoped objects.')
    ] = None,
    kind: Annotated[str | None, Query(max_length=253)] = None,
    reason: Annotated[
        str | None, Query(max_length=2600, description=f"Comma-separated, exact; at most {MAX_REASONS}.")
    ] = None,
    type_: Annotated[
        str | None, Query(alias="type", max_length=32, description="Normal, Warning or all; comma-separated.")
    ] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    from_ts, to_ts = parse_time(from_, "from"), parse_time(to, "to")
    if from_ts and to_ts and from_ts > to_ts:
        raise invalid("from is after to")
    reasons = tuple(dict.fromkeys(r.strip() for r in (reason or "").split(",") if r.strip()))
    if len(reasons) > MAX_REASONS or any(len(r) > REASON_WIDTH for r in reasons):
        raise invalid(f"reason takes at most {MAX_REASONS} reasons of at most {REASON_WIDTH} characters")
    flt = EventFilter(
        from_ts=from_ts,
        to_ts=to_ts,
        object_key=object_ or None,
        namespace=namespace,
        kind=kind or None,
        reasons=reasons,
        types=parse_choices(type_, TYPES, "type"),
    )
    page = await store_call(lambda: core.store.list_events(flt, limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get("/events/{event_id}", response_model=KubeEvent, responses=responses(401, 404, 422, 501))
async def get_event(
    core: Core, _: Reader, event_id: Annotated[str, Path(pattern=r"^e_[0-9a-f]{16}$")]
) -> Any:
    event = await store_call(lambda: core.store.get_event(event_id))
    if event is None:
        raise not_found("event")
    return event

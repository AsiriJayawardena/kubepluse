"""`GET /api/v1/changes` and `GET /api/v1/changes/{id}`: the change journal (data-formats §8).

Newest first. `actor` defaults to `user,unknown`: changes made through people's tools, plus deletes
(a delete names no manager, so its actor is `unknown`). Controller changes need `actor=controller`
or `actor=all`.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Path, Query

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
from kubepulse.api.models import Change, ChangeList
from kubepulse.api.problems import responses
from kubepulse.changes.record import ACTORS, CATEGORIES
from kubepulse.store.repo import ChangeFilter

router = APIRouter(prefix="/api/v1", tags=["changes"])
DEFAULT_ACTORS: Final = "user,unknown"
ActorQuery = Annotated[
    str,
    Query(
        max_length=64,
        description="user, controller, unknown or all; comma-separated. Default user,unknown.",
    ),
]
FromQuery = Annotated[str | None, Query(alias="from", max_length=40, description="RFC 3339; inclusive.")]
ToQuery = Annotated[str | None, Query(max_length=40, description="RFC 3339; inclusive.")]


@router.get(
    "/changes",
    response_model=ChangeList,
    response_model_exclude_unset=True,
    responses=responses(400, 401, 422, 501),
)
async def list_changes(
    core: Core,
    _: Reader,
    from_: FromQuery = None,
    to: ToQuery = None,
    namespace: Annotated[
        str | None, Query(max_length=253, description='"" selects cluster-scoped objects.')
    ] = None,
    kind: Annotated[str | None, Query(max_length=253)] = None,
    name: Annotated[str | None, Query(max_length=253)] = None,
    actor: ActorQuery = DEFAULT_ACTORS,
    category: Annotated[
        str | None, Query(max_length=128, description=f"{', '.join(CATEGORIES)}; comma-separated.")
    ] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    from_ts, to_ts = parse_time(from_, "from"), parse_time(to, "to")
    if from_ts and to_ts and from_ts > to_ts:
        raise invalid("from is after to")
    flt = ChangeFilter(
        from_ts=from_ts,
        to_ts=to_ts,
        namespace=namespace,
        kind=kind or None,
        name=name or None,
        actors=parse_choices(actor, ACTORS, "actor"),
        categories=parse_choices(category, CATEGORIES, "category"),
    )
    page = await store_call(lambda: core.store.list_changes(flt, limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get(
    "/changes/{change_id}",
    response_model=Change,
    response_model_exclude_unset=True,
    responses=responses(401, 404, 422, 501),
)
async def get_change(
    core: Core, _: Reader, change_id: Annotated[str, Path(pattern=r"^c_[0-9a-f]{16}$")]
) -> Any:
    change = await store_call(lambda: core.store.get_change(change_id))
    if change is None:
        raise not_found("change")
    return change

"""`GET /api/v1/map`, `/map/pods` and `/map/nodes` (api.md "Map").

The map is built on request from this replica's cluster cache and the store (`service/clustermap.py`), on a
thread of its own. Its body is ready bytes with a weak ETag, so asking again costs a 304 while nothing has
changed.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Query, Request, Response

from kubepulse.api.deps import DEFAULT_LIMIT, Core, Cursor, Limit, Reader, invalid
from kubepulse.api.models import ClusterMap, MapNodeList, MapPodList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.service.clustermap import Built, Row, group_nodes, node_place, part_pods, pod_place
from kubepulse.service.core import CoreService
from kubepulse.store.repo import CursorError, decode_cursor, encode_cursor

router = APIRouter(prefix="/api/v1", tags=["map"])

_GZIP: Final = re.compile(r"\bgzip\b(?!\s*;\s*q=0(\.0*)?\s*(,|$))")


async def _built(core: CoreService) -> Built:
    # Shielded: the build is shared, so a client that leaves must not end it for the others.
    return await asyncio.shield(asyncio.wrap_future(core.map.current()))


def _is_known(if_none_match: str, revision: str) -> bool:
    tags = [tag.strip().removeprefix("W/") for tag in if_none_match.split(",")]
    return "*" in tags or f'"{revision}"' in tags


@router.get(
    "/map",
    response_model=ClusterMap,
    responses={
        304: {"description": "The map still has the revision in If-None-Match."},
        **responses(401, 501),
    },
)
async def get_map(request: Request, core: Core, _: Reader) -> Response:
    answer = (await _built(core)).answer
    headers = {
        "ETag": f'W/"{answer.revision}"',
        "Cache-Control": "private, no-cache",
        "Vary": "Accept-Encoding",
    }
    if _is_known(request.headers.get("if-none-match", ""), answer.revision):
        return Response(status_code=304, headers=headers)
    body = answer.body
    if _GZIP.search(request.headers.get("accept-encoding", "").lower()):
        body = await asyncio.to_thread(lambda: answer.compressed)
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="application/json", headers=headers)


def _page(rows: list[Row], place: Callable[[Row], tuple[Any, ...]], limit: int, cursor: str | None) -> Any:
    """A page of rows that are sorted by `place`. The cursor is the place of the last row before it."""
    if cursor:
        try:
            after = tuple(decode_cursor(cursor, 3))
            rows = [row for row in rows if place(row) > after]
        except (CursorError, TypeError):
            raise ProblemError(400, "invalid cursor", problem_type="invalid-cursor") from None
    items = rows[:limit]
    more = len(rows) > limit
    return {"items": items, "next_cursor": encode_cursor(list(place(items[-1]))) if more else None}


@router.get("/map/pods", response_model=MapPodList, responses=responses(400, 401, 501))
async def list_map_pods(
    core: Core,
    _: Reader,
    node: Annotated[str | None, Query(max_length=253, description="The pods on this node.")] = None,
    app: Annotated[str | None, Query(max_length=1024, description="The pods of this app (its key).")] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    if bool(node) == bool(app):
        raise invalid("give either node or app")
    built, now = await _built(core), datetime.now(UTC)
    rows = await asyncio.to_thread(part_pods, core.cache, built, now=now, node=node or None, app=app or None)
    return _page(rows, pod_place, limit, cursor)


@router.get("/map/nodes", response_model=MapNodeList, responses=responses(400, 401, 501))
async def list_map_nodes(
    core: Core,
    _: Reader,
    group: Annotated[str, Query(max_length=600, description="<zone>/<pool>, a MapGroup's key.")],
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    if "/" not in group:
        raise invalid("group is <zone>/<pool>, as in a group's key")
    rows = await asyncio.to_thread(group_nodes, await _built(core), group)
    return _page(rows, node_place, limit, cursor)

"""`GET /api/v1/detections` and `GET /api/v1/detections/{id}`: runtime detections (api.md, "Runtime
detections"; data-formats §5).

Newest first, ordered by (ts desc, id asc). The window defaults to the 24 hours before `to`. Each
contributing signal carries `series_feature`, the series-catalogue feature that charts it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Path, Query

from kubepulse.api.deps import (
    DEFAULT_LIMIT,
    Core,
    Cursor,
    Limit,
    Reader,
    format_time,
    invalid,
    not_found,
    parse_time,
    store_call,
)
from kubepulse.api.models import Detection, DetectionList
from kubepulse.api.problems import responses
from kubepulse.api.routes.changes import FromQuery, ToQuery
from kubepulse.service.detections import api_detection, api_detections
from kubepulse.store.repo import DetectionFilter

router = APIRouter(prefix="/api/v1", tags=["detections"])
DEFAULT_WINDOW: Final = timedelta(hours=24)
ENTITY_KINDS: Final = ("node", "workload", "cluster")


@router.get("/detections", response_model=DetectionList, responses=responses(400, 401, 422, 501))
async def list_detections(
    core: Core,
    _: Reader,
    entity_kind: Annotated[str | None, Query(max_length=16, description="node, workload or cluster.")] = None,
    entity: Annotated[str | None, Query(max_length=512)] = None,
    feature: Annotated[
        str | None, Query(max_length=128, description="Matches when any contributing signal has it.")
    ] = None,
    detector: Annotated[str | None, Query(max_length=64)] = None,
    min_risk: Annotated[float | None, Query(ge=0, le=1, description="Inclusive.")] = None,
    from_: FromQuery = None,
    to: ToQuery = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    if entity_kind and entity_kind not in ENTITY_KINDS:
        raise invalid(f"unknown entity_kind; use {', '.join(ENTITY_KINDS)}")
    to_ts = parse_time(to, "to") or format_time(datetime.now(UTC))
    from_ts = parse_time(from_, "from") or format_time(datetime.fromisoformat(to_ts) - DEFAULT_WINDOW)
    if from_ts > to_ts:
        raise invalid("from is after to")
    flt = DetectionFilter(
        entity_kind=entity_kind or None,
        entity=entity,
        feature=feature or None,
        detector=detector or None,
        min_risk=min_risk,
        from_ts=from_ts,
        to_ts=to_ts,
    )
    page = await store_call(lambda: core.store.list_detections(flt, limit=limit, cursor=cursor))
    return {"items": api_detections(page.items), "next_cursor": page.next_cursor}


@router.get("/detections/{detection_id}", response_model=Detection, responses=responses(401, 404, 422, 501))
async def get_detection(
    core: Core, _: Reader, detection_id: Annotated[str, Path(pattern=r"^d_[0-9a-f]{16}$")]
) -> Any:
    doc = await store_call(lambda: core.store.get_detection(detection_id))
    if doc is None:
        raise not_found("detection")
    return api_detection(doc)

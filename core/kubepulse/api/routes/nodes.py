"""`GET /api/v1/nodes` and `GET /api/v1/nodes/{name}`: Node, NodeFacts, NodeReport and agent heartbeat."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Path

from kubepulse.api.deps import DEFAULT_LIMIT, Core, Cursor, Limit, Reader, format_time, not_found, store_call
from kubepulse.api.models import NodeDetail, NodeList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.api.views import node_view
from kubepulse.service.detections import api_detections
from kubepulse.store.repo import CursorError, FindingFilter, decode_cursor, encode_cursor

router = APIRouter(prefix="/api/v1", tags=["nodes"])
DETECTION_WINDOW = timedelta(hours=24)
NODE_DETECTIONS = 20


@router.get("/nodes", response_model=NodeList, responses=responses(400, 401, 501))
async def list_nodes(core: Core, _: Reader, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None) -> Any:
    after = ""
    if cursor:
        try:
            after = str(decode_cursor(cursor, 1)[0])
        except CursorError:
            raise ProblemError(400, "invalid cursor", problem_type="invalid-cursor") from None
    nodes = sorted(
        (
            n
            for n in core.cache.list_objects("nodes")
            if str((n.get("metadata") or {}).get("name", "")) > after
        ),
        key=lambda n: str((n.get("metadata") or {}).get("name", "")),
    )
    page = nodes[:limit]
    counts = await store_call(core.store.open_finding_counts_by_node)
    since = format_time(datetime.now(UTC) - DETECTION_WINDOW)
    stats = await store_call(lambda: core.store.detection_stats_by_node(since_ts=since))
    items = [
        node_view(
            n,
            core.cache,
            core.heartbeats,
            counts.get(str(n["metadata"]["name"]), 0),
            stats.get(str(n["metadata"]["name"])),
        )
        for n in page
    ]
    next_cursor = encode_cursor([items[-1]["name"]]) if len(nodes) > limit else None
    return {"items": items, "next_cursor": next_cursor}


@router.get("/nodes/{name}", response_model=NodeDetail, responses=responses(401, 404, 501))
async def get_node(core: Core, _: Reader, name: Annotated[str, Path(max_length=253)]) -> Any:
    node = core.cache.get("nodes", f"/Node//{name}")
    if node is None:
        raise not_found("node")
    findings = await store_call(lambda: core.store.list_findings(FindingFilter(node=name), limit=500))
    since = format_time(datetime.now(UTC) - DETECTION_WINDOW)
    detections = await store_call(
        lambda: core.store.node_detections(name, since_ts=since, limit=NODE_DETECTIONS)
    )
    stats = await store_call(lambda: core.store.detection_stats_by_node(since_ts=since))
    return {
        **node_view(node, core.cache, core.heartbeats, len(findings.items), stats.get(name)),
        "findings": findings.items,
        "detections": api_detections(detections),
    }

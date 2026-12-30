"""`GET /api/v1/overview`: the cluster overview view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter

from kubepulse.api.deps import Core, Reader, format_time, store_call
from kubepulse.api.models import Overview
from kubepulse.api.problems import responses
from kubepulse.api.views import node_ready

router = APIRouter(prefix="/api/v1", tags=["overview"])


@router.get("/overview", response_model=Overview, responses=responses(401, 501))
async def overview(core: Core, _: Reader) -> dict[str, Any]:
    nodes = core.cache.list_objects("nodes")
    names = core.node_names()
    agents = core.heartbeats.summary(names)
    findings = await store_call(core.store.severity_counts)
    last = await store_call(core.store.latest_assessment)
    since = format_time(datetime.now(UTC) - timedelta(hours=24))
    thresholds = core.settings.intelligence.runtime.thresholds
    detections = await store_call(
        lambda: core.store.detection_counts(
            since_ts=since, investigate=thresholds.investigate, pause=thresholds.pause
        )
    )
    rollouts = await store_call(lambda: core.store.count_rollouts("Watching"))
    incidents = await store_call(core.store.incident_counts)
    fixes = await store_call(core.fixes.counts)
    behind = core.behind()
    return {
        "cluster": {
            "version": core.cache.server_version,
            "nodes": len(nodes),
            "nodes_ready": sum(1 for n in nodes if node_ready(n)),
        },
        "findings": findings,
        "incidents": incidents,
        "rollouts": {"active": rollouts},
        "agents": agents,
        "detections": detections,
        "last_assessment": (
            {
                "id": last["id"],
                "target_version": last["target_version"],
                "phase": last["phase"],
                "completed_at": last["completed_at"],
                "summary": last["summary"],
            }
            if last
            else None
        ),
        "fixes": fixes,
        "behind": behind.row() if behind is not None else None,
    }

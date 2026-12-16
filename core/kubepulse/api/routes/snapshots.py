"""`GET /api/v1/snapshots`, `/snapshots/diff?a=&b=`, `/snapshots/{id}` (data-formats §1)."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query

from kubepulse.api.deps import DEFAULT_LIMIT, Core, Cursor, Limit, Reader, not_found, store_call
from kubepulse.api.models import SnapshotDiff, SnapshotInfo, SnapshotList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.changes.diff import hidden_snapshot_diff
from kubepulse.service.snapshots import SnapshotNotFoundError
from kubepulse.snapshot.formats import SnapshotError

router = APIRouter(prefix="/api/v1", tags=["snapshots"])
SnapshotId = Annotated[str, Path(pattern=r"^[0-9a-f]{16}$")]


@router.get("/snapshots", response_model=SnapshotList, responses=responses(400, 401, 501))
async def list_snapshots(core: Core, _: Reader, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None) -> Any:
    page = await store_call(lambda: core.store.list_snapshots(limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get("/snapshots/diff", response_model=SnapshotDiff, responses=responses(401, 404, 422, 501))
async def diff(
    core: Core,
    _: Reader,
    a: Annotated[str, Query(pattern=r"^[0-9a-f]{16}$")],
    b: Annotated[str, Query(pattern=r"^[0-9a-f]{16}$")],
    include_status: bool = False,
) -> Any:
    try:
        first, second = await asyncio.gather(
            asyncio.to_thread(core.snapshotter.load, a), asyncio.to_thread(core.snapshotter.load, b)
        )
    except SnapshotNotFoundError:
        raise not_found("snapshot") from None
    except SnapshotError:
        raise ProblemError(
            500, "a stored snapshot failed verification", problem_type="snapshot-corrupt"
        ) from None
    # Diffing two whole snapshots is CPU work over every object: never on the event loop.
    return await asyncio.to_thread(hidden_snapshot_diff, first, second, include_status=include_status)


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotInfo, responses=responses(401, 404, 501))
async def get_snapshot(core: Core, _: Reader, snapshot_id: SnapshotId) -> Any:
    found = await store_call(lambda: core.store.get_snapshot(snapshot_id))
    if found is None:
        raise not_found("snapshot")
    return found[0]

"""`GET /api/v1/workloads` and `GET /api/v1/workloads/{ns}/{kind}/{name}` (api.md "Workloads").

Read from this replica's cluster cache (`service/workloads.py`, on a worker thread: it walks every
pod) plus the store's open findings and incidents counts. Risk and log-template trends are not
served yet (api.md).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query

from kubepulse.api.deps import (
    DEFAULT_LIMIT,
    Core,
    Cursor,
    Limit,
    Reader,
    not_found,
    parse_choices,
    store_call,
)
from kubepulse.api.models import WorkloadDetail, WorkloadKind, WorkloadList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.service.workloads import KINDS, WorkloadReader
from kubepulse.store.repo import CursorError, decode_cursor, encode_cursor

router = APIRouter(prefix="/api/v1", tags=["workloads"])
Name = Annotated[str, Path(min_length=1, max_length=253)]


async def _with_counts(core: Core, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = [str(d["key"]) for d in docs]
    findings = await store_call(lambda: core.store.open_finding_counts_by_object(keys))
    incidents = await store_call(lambda: core.store.open_incident_counts_by_entity(keys))
    return [
        {
            **d,
            "open_findings": findings.get(str(d["key"]), 0),
            "open_incidents": incidents.get(str(d["key"]), 0),
        }
        for d in docs
    ]


@router.get("/workloads", response_model=WorkloadList, responses=responses(400, 401, 501))
async def list_workloads(
    core: Core,
    _: Reader,
    namespace: Annotated[str | None, Query(max_length=253, description="Exact namespace.")] = None,
    kind: Annotated[str | None, Query(max_length=200, description="Comma-separated workload kinds.")] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    kinds = parse_choices(kind, KINDS, "kind") or KINDS
    after: tuple[str, str, str] | None = None
    if cursor:
        try:
            ns, k, name = (str(v) for v in decode_cursor(cursor, 3))
        except (CursorError, ValueError):
            raise ProblemError(400, "invalid cursor", problem_type="invalid-cursor") from None
        after = (ns, k, name)
    reader = WorkloadReader(core.cache)
    docs, more = await asyncio.to_thread(
        lambda: reader.page(namespace=namespace or None, kinds=kinds, after=after, limit=limit)
    )
    items = await _with_counts(core, docs)
    next_cursor = (
        encode_cursor([items[-1]["namespace"], items[-1]["kind"], items[-1]["name"]])
        if more and items
        else None
    )
    return {"items": items, "next_cursor": next_cursor}


@router.get(
    "/workloads/{namespace}/{kind}/{name}",
    response_model=WorkloadDetail,
    responses=responses(401, 404, 422, 501),
)
async def get_workload(core: Core, _: Reader, namespace: Name, kind: WorkloadKind, name: Name) -> Any:
    reader = WorkloadReader(core.cache)
    doc = await asyncio.to_thread(reader.detail, namespace, kind, name)
    if doc is None:
        raise not_found("workload")
    [item] = await _with_counts(core, [doc])
    return item

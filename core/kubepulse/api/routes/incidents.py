"""`GET /api/v1/incidents` and `GET /api/v1/incidents/{id}`: incidents (api.md "Incidents";
data-formats §9).

Every replica serves these from the store; only the leader writes them (`service/incidents.py`).
The detail adds the linked change records, each with a rollback computed from the record and the
object in this replica's cluster cache. Rollbacks are proposals: nothing here writes to a cluster.
"""

from __future__ import annotations

import asyncio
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
    store_call,
)
from kubepulse.api.models import IncidentDetail, IncidentList
from kubepulse.api.problems import responses
from kubepulse.incidents.model import ENTITY_KINDS, SEVERITIES, STATES, TYPES
from kubepulse.service.incidents import incident_detail
from kubepulse.store.repo import IncidentFilter

router = APIRouter(prefix="/api/v1", tags=["incidents"])
INCIDENT_ID: Final = r"^i_[0-9a-f]{16}$"
MAINTENANCE: Final = {"true": True, "false": False}  # `maintenance=`: during_maintenance or not
IncidentId = Annotated[str, Path(pattern=INCIDENT_ID, description="The incident id (i_ plus 16 hex digits).")]


@router.get("/incidents", response_model=IncidentList, responses=responses(400, 401, 422, 501))
async def list_incidents(
    core: Core,
    _: Reader,
    state: Annotated[
        str | None, Query(max_length=32, description="open, resolved or all; comma-separated. Default all.")
    ] = None,
    type_: Annotated[
        str | None,
        Query(alias="type", max_length=256, description="Incident types (data-formats §9); comma-separated."),
    ] = None,
    severity: Annotated[
        str | None, Query(max_length=64, description="low, medium, high or critical; comma-separated.")
    ] = None,
    namespace: Annotated[
        str | None,
        Query(max_length=253, description='Exact. "" selects the entities without one (nodes, the cluster).'),
    ] = None,
    entity_kind: Annotated[str | None, Query(max_length=16, description="workload, node or cluster.")] = None,
    entity: Annotated[
        str | None, Query(max_length=1024, description="An exact entity key, such as /Node//worker-2.")
    ] = None,
    maintenance: Annotated[
        str | None,
        Query(
            max_length=8,
            description="true: only incidents during planned maintenance (during_maintenance); false: "
            "only those without. Default both.",
        ),
    ] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    if entity_kind and entity_kind not in ENTITY_KINDS:
        raise invalid(f"unknown entity_kind; use {', '.join(ENTITY_KINDS)}")
    if maintenance and maintenance not in MAINTENANCE:
        raise invalid("maintenance must be true or false")
    flt = IncidentFilter(
        states=parse_choices(state, STATES, "state"),
        types=parse_choices(type_, TYPES, "type"),
        severities=parse_choices(severity, SEVERITIES, "severity"),
        namespace=namespace,
        entity_kind=entity_kind or None,
        entity=entity or None,
        maintenance=MAINTENANCE[maintenance] if maintenance else None,
    )
    page = await store_call(lambda: core.store.list_incidents(flt, limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get(
    "/incidents/{incident_id}",
    response_model=IncidentDetail,
    response_model_exclude_unset=True,
    responses=responses(401, 404, 422, 501),
)
async def get_incident(core: Core, _: Reader, incident_id: IncidentId) -> Any:
    # The store reads and the rollback computation run off the event loop.
    detail = await asyncio.to_thread(incident_detail, core.store, core.cache, incident_id)
    if detail is None:
        raise not_found("incident")
    return detail

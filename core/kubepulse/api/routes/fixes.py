"""The approved fixes (api.md, "Fixes"; data-formats §11; ADR-0011).

Every POST needs write permission (403 in auth mode `none`) and stores a person's request or decision with
its audit entry in one transaction. Nothing here writes to the cluster: the leader's rounds follow what is
stored, and another program, the fixer, makes the change. `approve_fix` is the only caller of
`FixController.approve`, so there is no other way to a change (a test in tests/fixes looks for one).
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse

from kubepulse.api.auth import require_write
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
from kubepulse.api.fix_models import (
    Fix,
    FixAcknowledge,
    FixApprove,
    FixCreate,
    FixCreated,
    FixList,
    FixPolicy,
    FixReject,
)
from kubepulse.api.problems import ProblemError, responses
from kubepulse.api.routes.incidents import IncidentId
from kubepulse.fixes.refusals import Approval
from kubepulse.remediation.jobs import JobRefused
from kubepulse.store.fixes import STATES, FixFilter, Trigger

router = APIRouter(prefix="/api/v1", tags=["fixes"])
Writer = Annotated[str, Depends(require_write)]
FIX_ID: Final = r"^fx_[0-9a-f]{16}$"
FindingId = Annotated[str, Path(max_length=64)]
FixId = Annotated[str, Path(pattern=FIX_ID, description="The fix id (fx_ plus 16 hex digits).")]

_FORBIDDEN: Final = "writes-disabled, or fix-disabled (remediation.fix.enabled is false)"
_PLANNING: Final = responses(
    401,
    403,
    404,
    409,
    422,
    429,
    501,
    503,
    descriptions={
        403: _FORBIDDEN,
        409: "fix-paused, or fix-in-progress: this finding or incident has a fix that has not ended",
        429: "too-many-jobs: remediation.limits.concurrentJobs reached",
        503: "cache-not-synced",
    },
)
_DECIDING: Final = responses(
    401, 403, 404, 409, 422, 501, descriptions={403: _FORBIDDEN, 409: "wrong-state, with state"}
)


async def _decided[T](asked: Awaitable[T]) -> T:
    """What the controller answers, or its refusal as a problem document."""
    try:
        return await asked
    except JobRefused as exc:
        raise ProblemError(
            exc.status, exc.detail, problem_type=exc.problem_type, headers=exc.headers, extra=exc.extra
        ) from None


def _request_id(request: Request) -> str | None:
    found: str | None = getattr(request.state, "request_id", None)
    return found


@router.get("/fix-policy", response_model=FixPolicy, responses=responses(401, 501))
async def fix_policy(core: Core, _: Reader) -> Any:
    return await store_call(core.fixes.policy_document)


async def _plan(core: Core, actor: str, request: Request, trigger: Trigger, body: FixCreate | None) -> Any:
    model = (body or FixCreate()).model
    fix = await _decided(
        core.fixes.submit(trigger, model=model, actor=actor, request_id=_request_id(request))
    )
    return JSONResponse(
        {"id": fix["id"]}, status_code=202, headers={"Location": f"/api/v1/fixes/{fix['id']}"}
    )


@router.post("/findings/{finding_id}/fixes", status_code=202, response_model=FixCreated, responses=_PLANNING)
async def fix_finding(
    core: Core, actor: Writer, request: Request, finding_id: FindingId, body: FixCreate | None = None
) -> Any:
    return await _plan(core, actor, request, ("finding", finding_id), body)


@router.post(
    "/incidents/{incident_id}/fixes", status_code=202, response_model=FixCreated, responses=_PLANNING
)
async def fix_incident(
    core: Core, actor: Writer, request: Request, incident_id: IncidentId, body: FixCreate | None = None
) -> Any:
    return await _plan(core, actor, request, ("incident", incident_id), body)


@router.get("/fixes", response_model=FixList, responses=responses(400, 401, 422, 501))
async def list_fixes(
    core: Core,
    _: Reader,
    state: Annotated[
        str | None, Query(max_length=256, description=f"{', '.join(STATES)}; comma-separated. Default all.")
    ] = None,
    finding: Annotated[str | None, Query(max_length=64, description="The fixes of this finding.")] = None,
    incident: Annotated[str | None, Query(max_length=64, description="The fixes of this incident.")] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    wanted = FixFilter(parse_choices(state, STATES, "state"), finding or None, incident or None)
    page = await store_call(lambda: core.store.list_fixes(wanted, limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get("/fixes/{fix_id}", response_model=Fix, responses=responses(401, 404, 422, 501))
async def get_fix(core: Core, _: Reader, fix_id: FixId) -> Any:
    fix = await store_call(lambda: core.store.get_fix(fix_id))
    if fix is None:
        raise not_found("fix")
    return fix


@router.post(
    "/fixes/{fix_id}/approve",
    response_model=Fix,
    responses=responses(
        401,
        403,
        404,
        409,
        410,
        422,
        429,
        501,
        503,
        descriptions={
            403: _FORBIDDEN,
            409: "fix-paused, wrong-state, plan-changed, fix-in-progress or not-approvable",
            410: "expired: nobody decided in time",
            429: "too-many-fixes: remediation.fix.maxPerHour reached",
            503: "cache-not-synced",
        },
    ),
)
async def approve_fix(core: Core, actor: Writer, request: Request, fix_id: FixId, body: FixApprove) -> Any:
    """A person approves one candidate of the plan that `plan_hash` names. Nothing else can."""
    wanted = Approval(body.plan_hash, body.candidate_id, body.stated_name, actor, _request_id(request))
    return await _decided(core.fixes.approve(fix_id, wanted))


@router.post("/fixes/{fix_id}/reject", response_model=Fix, responses=_DECIDING)
async def reject_fix(
    core: Core, actor: Writer, request: Request, fix_id: FixId, body: FixReject | None = None
) -> Any:
    reason = (body or FixReject()).reason
    return await _decided(core.fixes.reject(fix_id, by=actor, reason=reason, request_id=_request_id(request)))


@router.post("/fixes/{fix_id}/undo", status_code=202, response_model=Fix, responses=_DECIDING)
async def undo_fix(core: Core, actor: Writer, request: Request, fix_id: FixId) -> Any:
    return await _decided(core.fixes.undo(fix_id, by=actor, request_id=_request_id(request)))


@router.post("/fixes/{fix_id}/keep", response_model=Fix, responses=_DECIDING)
async def keep_fix(core: Core, actor: Writer, request: Request, fix_id: FixId) -> Any:
    return await _decided(core.fixes.keep(fix_id, by=actor, request_id=_request_id(request)))


@router.post(
    "/fixes/{fix_id}/acknowledge",
    response_model=Fix,
    responses=responses(
        401, 403, 404, 409, 422, 501, descriptions={403: "writes-disabled", 409: "wrong-state, with state"}
    ),
)
async def acknowledge_fix(
    core: Core, actor: Writer, request: Request, fix_id: FixId, body: FixAcknowledge
) -> Any:
    """A person has seen that an undo failed. It works while the feature is switched off, too."""
    return await _decided(
        core.fixes.acknowledge(
            fix_id, by=actor, stated_name=body.stated_name, request_id=_request_id(request)
        )
    )

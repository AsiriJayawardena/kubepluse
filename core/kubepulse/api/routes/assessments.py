"""`POST /api/v1/assessments`, `GET /api/v1/assessments[/{id}]`.

POST creates an `UpgradeAssessment` object through the API server (any replica can) or, when one
with the same target version, scope, namespaces and `includeReadiness` exists, reruns it by setting
its rerun annotation; the leader's controller runs it. The id is the object's name. Every POST is
written to the audit table.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse

from kubepulse.api.auth import require_write
from kubepulse.api.deps import DEFAULT_LIMIT, Core, Cursor, Limit, Reader, not_found, store_call
from kubepulse.api.models import AssessmentCreate, AssessmentCreated, AssessmentDetail, AssessmentList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.service.core import NotInstalledError
from kubepulse.service.kube import KubeApiError
from kubepulse.store.repo import FindingFilter

router = APIRouter(prefix="/api/v1", tags=["assessments"])
Writer = Annotated[str, Depends(require_write)]


@router.post(
    "/assessments",
    status_code=202,
    response_model=AssessmentCreated,
    responses=responses(401, 403, 422, 501, 502, 503),
)
async def create_assessment(
    core: Core, actor: Writer, request: Request, body: AssessmentCreate
) -> JSONResponse:
    if body.scope == "namespaces" and not body.namespaces:
        raise ProblemError(422, "namespaces is required when scope is namespaces", problem_type="validation")
    include = (
        body.include_readiness
        if body.include_readiness is not None
        else core.settings.intelligence.pre_change.include_readiness
    )
    try:
        request_result = await core.create_assessment(
            target_version=body.target_version,
            scope=body.scope,
            namespaces=body.namespaces,
            include_readiness=include,
        )
    except NotInstalledError as exc:
        raise ProblemError(503, str(exc), problem_type="crd-not-installed") from None
    except KubeApiError as exc:
        raise ProblemError(
            502,
            f"the API server refused the UpgradeAssessment ({exc.status} {exc.reason})",
            problem_type="kube-api",
        ) from None
    name = request_result.id
    await store_call(
        lambda: core.store.add_audit(
            actor=actor,
            action="assessment.rerun" if request_result.rerun else "assessment.create",
            target=f"UpgradeAssessment/{name}",
            request_id=getattr(request.state, "request_id", None),
            detail={"target_version": body.target_version, "scope": body.scope, "include_readiness": include},
        )
    )
    return JSONResponse({"id": name}, status_code=202, headers={"Location": f"/api/v1/assessments/{name}"})


@router.get("/assessments", response_model=AssessmentList, responses=responses(400, 401, 501))
async def list_assessments(core: Core, _: Reader, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None) -> Any:
    page = await store_call(lambda: core.store.list_assessments(limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get(
    "/assessments/{assessment_id}", response_model=AssessmentDetail, responses=responses(401, 404, 501)
)
async def get_assessment(core: Core, _: Reader, assessment_id: Annotated[str, Path(max_length=253)]) -> Any:
    row = await store_call(lambda: core.store.get_assessment_row(assessment_id))
    if row is None:
        raise not_found("assessment")
    findings = await store_call(
        lambda: core.store.list_findings(FindingFilter(status=None, assessment_id=assessment_id), limit=500)
    )
    return {**row, "findings": findings.items}

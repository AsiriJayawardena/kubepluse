"""`POST /api/v1/incidents/{id}/analysis` and `GET /api/v1/analyses/{id}` (api.md, "Incident
analyses"; data-formats §9).

POST needs write permission (403 in auth mode `none`, like every write) and starts an advise-only
analysis job in the background: 202 with the id, or 200 with the id of the incident's earlier
analysis of the same evidence. Every accepted POST is written to the audit table. Nothing here, or
in the job, applies anything to a cluster (ADR-0005, ADR-0009).
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse

from kubepulse.api.auth import require_write
from kubepulse.api.deps import Core, Reader, not_found, store_call
from kubepulse.api.models import AnalysisCreate, AnalysisCreated, AnalysisJob
from kubepulse.api.problems import ProblemError, responses
from kubepulse.api.routes.incidents import IncidentId
from kubepulse.remediation.analysis_jobs import AUDIT_ACTION
from kubepulse.remediation.jobs import JobRefused

router = APIRouter(prefix="/api/v1", tags=["incidents"])
Writer = Annotated[str, Depends(require_write)]
ANALYSIS_ID: Final = r"^a_[0-9a-f]{16}$"
AnalysisId = Annotated[str, Path(pattern=ANALYSIS_ID, description="The analysis id (a_ plus 16 hex digits).")]


@router.post(
    "/incidents/{incident_id}/analysis",
    status_code=202,
    response_model=AnalysisCreated,
    responses={
        200: {"model": AnalysisCreated, "description": "An earlier analysis of the same evidence (reused)."},
        **responses(
            400,
            401,
            403,
            404,
            409,
            422,
            429,
            500,
            501,
            503,
            descriptions={
                403: "writes-disabled, analysis-disabled (incidents.explain off) or remediation-disabled",
                409: "analysis-in-progress: another analysis of this incident is queued or running",
                429: "too-many-jobs: remediation.limits.concurrentJobs reached",
                500: "pack-failed: the evidence pack could not be built",
                503: "cache-not-synced",
            },
        ),
    },
)
async def create_analysis(
    core: Core,
    actor: Writer,
    request: Request,
    incident_id: IncidentId,
    body: AnalysisCreate | None = None,
) -> JSONResponse:
    params = body or AnalysisCreate()
    request_id = getattr(request.state, "request_id", None)
    try:
        job, reused = await core.analyses.submit(
            incident_id, provider=params.provider, actor=actor, request_id=request_id
        )
    except JobRefused as exc:
        raise ProblemError(
            exc.status, exc.detail, problem_type=exc.problem_type, headers=exc.headers, extra=exc.extra
        ) from None
    await store_call(
        lambda: core.store.add_audit(
            actor=actor,
            action=AUDIT_ACTION,
            target=f"Incident/{incident_id}",
            request_id=request_id,
            detail={"analysis_id": job["id"], "reused": reused, "provider": job["provider"]},
        )
    )
    return JSONResponse(
        {"id": job["id"], "reused": reused},
        status_code=200 if reused else 202,
        headers={"Location": f"/api/v1/analyses/{job['id']}"},
    )


@router.get("/analyses/{analysis_id}", response_model=AnalysisJob, responses=responses(401, 404, 422, 501))
async def get_analysis(core: Core, _: Reader, analysis_id: AnalysisId) -> Any:
    job = await store_call(lambda: core.store.get_analysis(analysis_id))
    if job is None:
        raise not_found("analysis")
    return job

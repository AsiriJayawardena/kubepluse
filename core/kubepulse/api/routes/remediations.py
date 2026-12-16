"""`POST /api/v1/findings/{id}/remediations` and `GET /api/v1/remediations/{id}` (api.md,
"Remediation jobs").

POST needs write permission (403 in auth mode `none`, like every write) and starts an advise-only
job in the background: 202 with the id. Every accepted POST is written to the audit table. Nothing
here, or in the job, applies anything to a cluster (ADR-0005).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse

from kubepulse.api.auth import require_write
from kubepulse.api.deps import Core, Reader, not_found, store_call
from kubepulse.api.models import Remediation, RemediationCreate, RemediationCreated
from kubepulse.api.problems import ProblemError, responses
from kubepulse.remediation.jobs import JobRefused

router = APIRouter(prefix="/api/v1", tags=["remediations"])
Writer = Annotated[str, Depends(require_write)]


@router.post(
    "/findings/{finding_id}/remediations",
    status_code=202,
    response_model=RemediationCreated,
    responses=responses(400, 401, 403, 404, 409, 422, 429, 501, 503),
)
async def create_remediation(
    core: Core,
    actor: Writer,
    request: Request,
    finding_id: Annotated[str, Path(max_length=64)],
    body: RemediationCreate | None = None,
) -> JSONResponse:
    params = body or RemediationCreate()
    request_id = getattr(request.state, "request_id", None)
    try:
        job = await core.remediations.submit(
            finding_id,
            grounded=params.grounded,
            provider=params.provider,
            actor=actor,
            request_id=request_id,
        )
    except JobRefused as exc:
        raise ProblemError(
            exc.status, exc.detail, problem_type=exc.problem_type, headers=exc.headers, extra=exc.extra
        ) from None
    await store_call(
        lambda: core.store.add_audit(
            actor=actor,
            action="remediation.request",
            target=f"Finding/{finding_id}",
            request_id=request_id,
            detail={"remediation_id": job["id"], "grounded": job["grounded"], "provider": job["provider"]},
        )
    )
    return JSONResponse(
        {"id": job["id"]}, status_code=202, headers={"Location": f"/api/v1/remediations/{job['id']}"}
    )


@router.get(
    "/remediations/{remediation_id}", response_model=Remediation, responses=responses(401, 404, 422, 501)
)
async def get_remediation(core: Core, _: Reader, remediation_id: Annotated[str, Path(max_length=64)]) -> Any:
    job = await store_call(lambda: core.store.get_remediation(remediation_id))
    if job is None:
        raise not_found("remediation")
    return job

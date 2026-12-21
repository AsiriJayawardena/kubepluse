"""`POST /api/v1/findings/{id}/remediations`, `GET /api/v1/remediations/{id}` (api.md,
"Remediation jobs") and `POST`/`GET /api/v1/remediations/{id}/pull-request` (api.md, "Pull requests").

POST needs write permission (403 in auth mode `none`, like every write) and starts an advise-only
job in the background: 202 with the id. Every accepted POST is written to the audit table. The
pull-request POST opens a pull (merge) request in the configured Git repository; it and every Git
host request are audited. Nothing here, in the job or in pull-request mode applies anything to a
cluster (ADR-0005).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse

from kubepulse.api.auth import require_write
from kubepulse.api.deps import Core, Reader, not_found, store_call
from kubepulse.api.models import (
    PullRequest,
    PullRequestCreate,
    Remediation,
    RemediationCreate,
    RemediationCreated,
)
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


# ---------------------------------------------------------------- pull requests (api.md "Pull requests")

RemediationId = Annotated[str, Path(pattern=r"^s_[0-9a-f]{16}$", description="s_ plus 16 hex digits.")]
PR_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "model": PullRequest,
        "description": "Adopted: opened by an earlier attempt that did not store it.",
    },
    **responses(401, 403, 404, 409, 422, 500, 501, 502, 503),
}


def _problem(exc: JobRefused) -> ProblemError:
    return ProblemError(
        exc.status, exc.detail, problem_type=exc.problem_type, headers=exc.headers, extra=exc.extra
    )


@router.post(
    "/remediations/{remediation_id}/pull-request",
    status_code=201,
    response_model=PullRequest,
    responses=PR_RESPONSES,
)
async def create_pull_request(
    core: Core,
    actor: Writer,
    request: Request,
    remediation_id: RemediationId,
    body: PullRequestCreate | None = None,
) -> JSONResponse:
    """Open a pull (merge) request with the suggestion's patch applied to the mapped manifest file.
    Nothing is applied to any cluster, pushed to the base branch or merged."""
    request_id = getattr(request.state, "request_id", None)
    try:
        record, status = await core.pull_requests.create(remediation_id, actor=actor, request_id=request_id)
    except JobRefused as exc:
        raise _problem(exc) from None
    return JSONResponse(
        record,
        status_code=status,
        headers={"Location": f"/api/v1/remediations/{remediation_id}/pull-request"},
    )


@router.get(
    "/remediations/{remediation_id}/pull-request",
    response_model=PullRequest,
    responses=responses(401, 404, 422, 501),
)
async def get_pull_request(core: Core, actor: Reader, request: Request, remediation_id: RemediationId) -> Any:
    """The remediation's pull request; while open, its state is re-read from the Git host at most
    once a minute."""
    try:
        return await core.pull_requests.status(
            remediation_id, actor=actor, request_id=getattr(request.state, "request_id", None)
        )
    except JobRefused as exc:
        raise _problem(exc) from None

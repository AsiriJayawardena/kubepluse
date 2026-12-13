"""`/healthz` (liveness) and `/readyz` (informers synced, store reachable)."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from kubepulse.api.deps import Core
from kubepulse.api.models import Health, Readiness

router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=Health)
async def healthz() -> Health:
    return Health()


@router.get("/readyz", response_model=Readiness, responses={503: {"model": Readiness}})
async def readyz(core: Core) -> JSONResponse:
    readiness = await core.readiness()
    body = Readiness(ready=readiness.ready, checks=readiness.checks).model_dump()
    return JSONResponse(body, status_code=200 if readiness.ready else 503)

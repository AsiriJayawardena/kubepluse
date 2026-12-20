"""`/healthz` (liveness) and `/readyz` (informers synced, store reachable).

`/readyz` declares the `Readiness` model (one schema per check, api.md "Readiness") for the OpenAPI
document only: the body is served as core builds it, so a check that gains a field can never make a
readiness probe fail validation. `tests/api/test_api_readiness.py` keeps the schemas in step.
"""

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
    body = {"ready": readiness.ready, "checks": readiness.checks}
    return JSONResponse(body, status_code=200 if readiness.ready else 503)

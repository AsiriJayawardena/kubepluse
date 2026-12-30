"""The FastAPI application of kubepulse-core (docs/specs/api.md).

`create_app` wires the routers, problem+json handlers, auth and a request-id middleware around a
`CoreService`. With `manage_lifecycle=True` (the default; `kubepulse serve`), the app's lifespan
starts and stops the service, so uvicorn's SIGTERM handling gives a graceful shutdown.

Endpoints of later phases (pull requests) are not registered at all, so they are absent from the
OpenAPI document. The Phase 4 API track registers `/about`, `/settings` (GET and PUT) and
`/workloads`, the cluster map `/map`. The change journal (`/changes`), the timeline
(`/timeline`, with the types that have a store), remediation jobs (`/findings/{id}/remediations`,
`/remediations/{id}`), the audit log (`/audit`), rollouts (`/rollouts`), incidents (`/incidents`,
`/incidents/{id}`), incident analyses (`/incidents/{id}/analysis`, `/analyses/{id}`) and stored
Kubernetes Events (`/events`, `/events/{id}`) are registered, and the approved fixes (`/fix-policy`,
`/fixes`, `/findings/{id}/fixes`, `/incidents/{id}/fixes`).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final, cast

from fastapi import FastAPI, Request, Response

from kubepulse import __version__
from kubepulse.api import problems, ui
from kubepulse.api.auth import Authenticator
from kubepulse.api.routes import (
    about,
    analyses,
    assessments,
    audit,
    changes,
    clustermap,
    detections,
    events,
    findings,
    fixes,
    health,
    incidents,
    kb,
    nodes,
    overview,
    remediations,
    rollouts,
    series,
    settings,
    snapshots,
    stream,
    timeline,
    workloads,
)
from kubepulse.service.core import CoreService

OPENAPI_URL: Final = "/api/openapi.json"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def create_app(
    core: CoreService,
    auth: Authenticator,
    *,
    manage_lifecycle: bool = True,
    sse_heartbeat: float = 15.0,
    ui_dir: Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if manage_lifecycle:
            await core.start()
        try:
            yield
        finally:
            if manage_lifecycle:
                await core.stop()

    app = FastAPI(
        title="KubePulse core API",
        version=__version__,
        openapi_url=OPENAPI_URL,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.core = core
    app.state.auth = auth
    app.state.sse_heartbeat = sse_heartbeat
    problems.install(app)

    @app.middleware("http")
    async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        presented = request.headers.get("x-request-id", "")
        rid = presented if _REQUEST_ID.match(presented) else uuid.uuid4().hex
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        return response

    for module in (
        health,
        about,
        overview,
        findings,
        assessments,
        kb,
        snapshots,
        nodes,
        workloads,
        clustermap,
        series,
        changes,
        events,
        detections,
        rollouts,
        incidents,
        analyses,
        fixes,
        timeline,
        remediations,
        audit,
        settings,
        stream,
    ):
        app.include_router(module.router)
    # Last: the catch-all UI route must never shadow an API route.
    ui.install(app, ui_dir)
    return app


def openapi_document() -> dict[str, Any]:
    """The OpenAPI document with no cluster, config or store (`kubepulse openapi`).

    Generating the schema only reads route signatures, so the service dependency is a stub that is
    never called.
    """
    app = create_app(cast(CoreService, None), Authenticator("none"), manage_lifecycle=False)
    return app.openapi()

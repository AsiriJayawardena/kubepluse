"""`GET /api/v1/about`: version and commit, auth mode, remediation mode, provider and model (api.md
"About"). No secret is ever returned: the API key is named by its Secret and file path only."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request

from kubepulse.api.auth import Authenticator
from kubepulse.api.deps import Core, Reader
from kubepulse.api.models import About
from kubepulse.api.problems import responses
from kubepulse.api.views import about_view

router = APIRouter(prefix="/api/v1", tags=["about"])


@router.get("/about", response_model=About, responses=responses(401, 501))
async def about(core: Core, _: Reader, request: Request) -> Any:
    auth: Authenticator = request.app.state.auth
    key_file = core.options.llm_api_key_file
    mounted = await asyncio.to_thread(core.api_key_file_present)  # a stat: never on the event loop
    return about_view(
        core.settings,
        auth_mode=auth.mode,
        leader=core.is_leader,
        started_at=core.started_at,
        api_key_file=str(key_file) if key_file is not None else None,
        api_key_mounted=mounted,
    )

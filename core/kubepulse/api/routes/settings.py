"""`GET` and `PUT /api/v1/settings` (api.md "Settings"; config.md "Runtime overrides").

GET follows the read auth mode; PUT needs write permission (403 in mode `none`). Core validates the
change, stores it together with its `settings.update` audit action, applies `live` keys and sends
SSE `settings.changed` (`CoreService.update_settings`); this module only maps the outcome to HTTP.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from kubepulse.api.auth import Authenticator, require_write
from kubepulse.api.deps import Core, Reader
from kubepulse.api.models import SettingsUpdate, SettingsView
from kubepulse.api.problems import ProblemError, responses
from kubepulse.service.overrides import NotWritableError, OverrideError

router = APIRouter(prefix="/api/v1", tags=["settings"])
Writer = Annotated[str, Depends(require_write)]


def _writes_enabled(request: Request) -> bool:
    auth: Authenticator = request.app.state.auth
    return auth.mode != "none"


@router.get("/settings", response_model=SettingsView, responses=responses(401, 501))
async def get_settings(core: Core, _: Reader, request: Request) -> Any:
    return await core.settings_view(writes_enabled=_writes_enabled(request))


@router.put(
    "/settings",
    response_model=SettingsView,
    responses=responses(
        400,
        401,
        403,
        422,
        501,
        descriptions={
            400: "setting-not-writable (keys names them)",
            422: "invalid-settings (errors: [{key, message}]), or a body that does not match the schema",
        },
    ),
)
async def put_settings(core: Core, actor: Writer, request: Request, body: SettingsUpdate) -> Any:
    try:
        return await core.update_settings(
            set_values=body.set_values,
            reset=list(body.reset),
            actor=actor,
            request_id=getattr(request.state, "request_id", None),
            writes_enabled=_writes_enabled(request),
        )
    except NotWritableError as exc:
        raise ProblemError(
            400,
            "these keys cannot be changed at run time; change them in the Helm values "
            "(GET /api/v1/settings lists the writable keys)",
            problem_type="setting-not-writable",
            extra={"keys": exc.keys},
        ) from None
    except OverrideError as exc:
        raise ProblemError(
            422,
            "the change would make the configuration invalid; nothing was stored",
            problem_type="invalid-settings",
            extra={"errors": [{"key": key, "message": message} for key, message in exc.problems]},
        ) from None

"""`GET /api/v1/kb` and `GET /api/v1/kb/{id}`: browse the KB loaded at start-up."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query

from kubepulse.api.deps import DEFAULT_LIMIT, Core, Cursor, Limit, Reader, not_found
from kubepulse.api.models import KbEntry, KbList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.api.views import kb_detail, kb_summary
from kubepulse.store.repo import CursorError, decode_cursor, encode_cursor

router = APIRouter(prefix="/api/v1", tags=["kb"])


@router.get("/kb", response_model=KbList, responses=responses(400, 401, 501))
async def list_kb(
    core: Core,
    _: Reader,
    component: str | None = None,
    severity: str | None = None,
    change_type: str | None = None,
    q: Annotated[str | None, Query(max_length=200, description="Substring of id or title.")] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    after = ""
    if cursor:
        try:
            after = str(decode_cursor(cursor, 1)[0])
        except CursorError:
            raise ProblemError(400, "invalid cursor", problem_type="invalid-cursor") from None
    needle = q.lower() if q else None
    entries = [
        e
        for e in core.kb.entries  # sorted by id
        if e.id > after
        and (component is None or e.component == component)
        and (severity is None or e.severity == severity)
        and (change_type is None or e.change_type == change_type)
        and (needle is None or needle in e.id.lower() or needle in e.title.lower())
    ]
    page = entries[:limit]
    next_cursor = encode_cursor([page[-1].id]) if len(entries) > limit else None
    return {"kb_version": core.kb.version, "items": [kb_summary(e) for e in page], "next_cursor": next_cursor}


@router.get("/kb/{entry_id}", response_model=KbEntry, responses=responses(401, 404, 501))
async def get_kb_entry(core: Core, _: Reader, entry_id: Annotated[str, Path(max_length=128)]) -> Any:
    entry = core.kb.by_id().get(entry_id)
    if entry is None:
        raise not_found("KB entry")
    return kb_detail(entry)

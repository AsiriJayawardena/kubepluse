"""`GET /api/v1/findings` and `GET /api/v1/findings/{id}`."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query

from kubepulse.api.deps import DEFAULT_LIMIT, Core, Cursor, Limit, Reader, not_found, store_call
from kubepulse.api.models import FindingDetail, FindingList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.api.views import kb_detail
from kubepulse.kb.model import SEVERITIES
from kubepulse.store.repo import FindingFilter

router = APIRouter(prefix="/api/v1", tags=["findings"])
REMEDIATIONS_SHOWN = 20  # api.md: the finding's 20 newest remediation jobs


@router.get("/findings", response_model=FindingList, responses=responses(400, 401, 422, 501))
async def list_findings(
    core: Core,
    _: Reader,
    severity: Annotated[
        list[str] | None, Query(description="critical, high, medium, low or info; repeat or comma-separate.")
    ] = None,
    phase: str | None = None,
    kb_id: str | None = None,
    namespace: Annotated[str | None, Query(description='"" selects cluster-scoped objects.')] = None,
    kind: str | None = None,
    q: Annotated[
        str | None, Query(max_length=200, description="Substring of message, object name or kb_id.")
    ] = None,
    status: Annotated[Literal["open", "resolved", "all"], Query(description="Default open.")] = "open",
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    severities = tuple(s.strip() for value in severity or () for s in value.split(",") if s.strip())
    unknown = sorted(set(severities) - set(SEVERITIES))
    if unknown:
        raise ProblemError(400, f"unknown severity {unknown[0]!r}", problem_type="invalid-parameter")
    flt = FindingFilter(
        severity=severities,
        phase=phase,
        kb_id=kb_id,
        namespace=namespace,
        kind=kind,
        q=q,
        status=None if status == "all" else status,
    )
    page = await store_call(lambda: core.store.list_findings(flt, limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get("/findings/{finding_id}", response_model=FindingDetail, responses=responses(401, 404, 501))
async def get_finding(core: Core, _: Reader, finding_id: Annotated[str, Path(max_length=64)]) -> Any:
    finding = await store_call(lambda: core.store.get_finding(finding_id))
    if finding is None:
        raise not_found("finding")
    entry = core.kb.by_id().get(finding["kb_id"])
    remediations = await store_call(
        lambda: core.store.list_remediations(finding_id, limit=REMEDIATIONS_SHOWN)
    )
    return {**finding, "kb_entry": kb_detail(entry) if entry else None, "remediations": remediations}

"""`/api/v1/rollouts`: tracked rollouts, their cohorts' series and their detections (api.md, "Rollouts").

Every replica serves these from the store; only the leader writes them (`service/rollouts.py`).
The cohort chart runs one cluster query of a series-catalogue feature and takes, per cohort, the
median over the cohort's nodes at each timestamp (`service/series.py`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Path, Query

from kubepulse.api.deps import (
    DEFAULT_LIMIT,
    Core,
    Cursor,
    Limit,
    Reader,
    invalid,
    not_found,
    parse_choices,
    parse_time,
    store_call,
)
from kubepulse.api.models import CohortSeries, DetectionList, RolloutDetail, RolloutList
from kubepulse.api.problems import ProblemError, responses
from kubepulse.api.routes.series import FeatureQuery, StepQuery
from kubepulse.service.core import CoreService
from kubepulse.service.detections import api_detections
from kubepulse.service.promql import PromqlError
from kubepulse.service.rollouts import reference_seconds, scoring_settings
from kubepulse.service.series import MAX_RANGE, InvalidSeriesRequest
from kubepulse.store.repo import DetectionFilter, rollout_summary

router = APIRouter(prefix="/api/v1", tags=["rollouts"])
PHASES: Final = ("Watching", "Completed", "Aborted")
MODES: Final = ("baseline", "cohort", "step")
TS_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
# When each route answers 501 (api.md, "Rollouts").
OIDC_ONLY: Final = {
    501: "Only when dashboard.auth.mode is oidc, which is not implemented yet (not-implemented)."
}
COHORTS_501: Final = {
    501: (
        "No metrics store is configured (metrics-store-not-configured), or dashboard.auth.mode is oidc, "
        "which is not implemented yet (not-implemented)."
    )
}
RolloutId = Annotated[str, Path(pattern=r"^r_[0-9a-f]{4,32}$", description="The rollout id (r_...).")]
CohortFrom = Annotated[
    str | None,
    Query(
        alias="from",
        max_length=40,
        description="RFC 3339; default preWindows x windowSeconds before the start.",
    ),
]
CohortTo = Annotated[str | None, Query(max_length=40, description="RFC 3339; default the end, or now.")]


def _moment(value: str) -> datetime:
    return datetime.strptime(value, TS_FORMAT).replace(tzinfo=UTC)


async def _row(core: CoreService, rollout_id: str) -> dict[str, Any]:
    row = await store_call(lambda: core.store.get_rollout_row(rollout_id))
    if row is None:
        raise not_found("rollout")
    return dict(row)


@router.get(
    "/rollouts", response_model=RolloutList, responses=responses(400, 401, 422, 501, descriptions=OIDC_ONLY)
)
async def list_rollouts(
    core: Core,
    _: Reader,
    phase: Annotated[
        str | None, Query(max_length=64, description="Watching, Completed, Aborted or all; comma-separated.")
    ] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    phases = parse_choices(phase, PHASES, "phase")
    page = await store_call(lambda: core.store.list_rollouts(phases=phases, limit=limit, cursor=cursor))
    return {"items": page.items, "next_cursor": page.next_cursor}


@router.get(
    "/rollouts/{rollout_id}",
    response_model=RolloutDetail,
    responses=responses(401, 404, 422, 501, descriptions=OIDC_ONLY),
)
async def get_rollout(core: Core, _: Reader, rollout_id: RolloutId) -> Any:
    row = await _row(core, rollout_id)
    steps = await store_call(lambda: core.store.rollout_steps(rollout_id))
    history = await store_call(lambda: core.store.rollout_history(rollout_id))
    cohorts = row.get("cohorts") or {}
    return {
        **rollout_summary(row),
        **scoring_settings(core.settings.intelligence.runtime),
        "context": {
            "rollout_id": row["id"],
            "kind": row["kind"],
            "from_version": row["from_version"] or "",
            "to_version": row["to_version"] or "",
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "steps": steps,
            "cohorts": {
                "upgraded": list(cohorts.get("upgraded") or []),
                "pending": list(cohorts.get("pending") or []),
            },
        },
        "history": history,
    }


def _series_problem(exc: PromqlError) -> ProblemError:
    if exc.kind in ("unavailable", "timeout"):
        return ProblemError(503, "the metrics store did not answer", problem_type="metrics-store-unavailable")
    return ProblemError(
        502, "the metrics store returned an unusable answer", problem_type="metrics-store-error"
    )


async def _query[T](call: Callable[[], T]) -> T:
    try:
        return await asyncio.to_thread(call)
    except PromqlError as exc:
        raise _series_problem(exc) from None


@router.get(
    "/rollouts/{rollout_id}/cohorts",
    response_model=CohortSeries,
    responses=responses(400, 401, 404, 422, 501, 502, 503, descriptions=COHORTS_501),
)
async def rollout_cohorts(
    core: Core,
    _: Reader,
    rollout_id: RolloutId,
    feature: FeatureQuery,
    from_: CohortFrom = None,
    to: CohortTo = None,
    step: StepQuery = None,
) -> Any:
    from_ts, to_ts = parse_time(from_, "from"), parse_time(to, "to")
    row = await _row(core, rollout_id)
    if not core.series.configured:
        raise ProblemError(
            501,
            "no metrics store is configured (collection.prometheusUrl)",
            problem_type="metrics-store-not-configured",
        )
    end = _moment(to_ts) if to_ts else (_moment(row["ended_at"]) if row["ended_at"] else datetime.now(UTC))
    if from_ts:
        start = _moment(from_ts)
    else:
        reference = timedelta(seconds=reference_seconds(core.settings.intelligence.runtime))
        start = max(_moment(row["started_at"]) - reference, end - MAX_RANGE)
    try:
        found = core.series.feature(feature)
        plan = core.series.plan(start, end, step)
    except InvalidSeriesRequest as exc:
        raise invalid(str(exc)) from None
    cohorts = row.get("cohorts") or {}
    groups = [(name, [str(n) for n in cohorts.get(name) or []]) for name in ("upgraded", "pending")]
    result, medians = await _query(lambda: core.series.cohorts(found, plan, groups))
    steps = await store_call(lambda: core.store.rollout_steps(rollout_id))
    members = dict(groups)
    return {
        "feature": result.feature,
        "unit": result.unit,
        "from": result.start.strftime(TS_FORMAT),
        "to": result.end.strftime(TS_FORMAT),
        "step": result.step,
        "series": [{"cohort": name, "nodes": members[name], "points": points} for name, points in medians],
        "steps": steps,
    }


@router.get(
    "/rollouts/{rollout_id}/detections",
    response_model=DetectionList,
    responses=responses(400, 401, 404, 422, 501, descriptions=OIDC_ONLY),
)
async def rollout_detections(
    core: Core,
    _: Reader,
    rollout_id: RolloutId,
    step_id: Annotated[str | None, Query(max_length=64, description="Detections tied to this step.")] = None,
    mode: Annotated[str | None, Query(max_length=16, description="baseline, cohort or step.")] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Any:
    if mode and mode not in MODES:
        raise invalid(f"unknown mode; use {', '.join(MODES)}")
    await _row(core, rollout_id)
    flt = DetectionFilter(rollout_id=rollout_id, step_id=step_id or None, mode=mode or None)
    page = await store_call(lambda: core.store.list_detections(flt, limit=limit, cursor=cursor))
    return {"items": api_detections(page.items), "next_cursor": page.next_cursor}

"""`GET /api/v1/nodes/{name}/series`, `GET /api/v1/series` and `GET /api/v1/series/features`.

The handlers parse parameters and call `SeriesService` (docs/specs/api.md, "Series catalogue").
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from kubepulse.api.deps import Core, Reader, invalid, not_found, parse_time
from kubepulse.api.problems import ProblemError, responses
from kubepulse.service.promql import PromqlError
from kubepulse.service.series import CATALOGUE, Feature, InvalidSeriesRequest, RangePlan, SeriesService

router = APIRouter(prefix="/api/v1", tags=["series"])

FeatureQuery = Annotated[
    str, Query(min_length=1, max_length=96, description="A catalogue feature, for example `node_cpu`.")
]
FromQuery = Annotated[
    str | None, Query(alias="from", max_length=40, description="RFC 3339; default `to` - 1 h.")
]
ToQuery = Annotated[str | None, Query(max_length=40, description="RFC 3339; default now.")]
StepQuery = Annotated[
    str | None,
    Query(max_length=16, description="Seconds or a duration (30s, 5m). Raised to keep at most 1,000 points."),
]
NodeName = Annotated[str, Path(max_length=253, pattern=r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class NodeSeriesOut(_Out):
    feature: str
    unit: str
    from_: str = Field(alias="from")
    to: str
    step: int
    points: list[tuple[str, float]]


class NodePointsOut(_Out):
    node: str
    points: list[tuple[str, float]]


class ClusterSeriesOut(_Out):
    feature: str
    unit: str
    from_: str = Field(alias="from")
    to: str
    step: int
    series: list[NodePointsOut]


class FeatureOut(_Out):
    feature: str
    unit: str
    description: str
    availability: str


class FeatureList(_Out):
    items: list[FeatureOut]
    checked_at: str | None = None


TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _stamp(value: datetime) -> str:
    return value.strftime(TS_FORMAT)


def _moment(value: str | None) -> datetime | None:
    """`parse_time` output (UTC, `...Z`) back to an aware datetime."""
    return datetime.strptime(value, TS_FORMAT).replace(tzinfo=UTC) if value else None


def _resolve(
    series: SeriesService, feature: str, from_: str | None, to: str | None, step: str | None
) -> tuple[Feature, RangePlan]:
    """Validate the request before any I/O; an unusable value is a 400 that never echoes input."""
    if not series.configured:
        raise ProblemError(
            501,
            "no metrics store is configured (collection.prometheusUrl)",
            problem_type="metrics-store-not-configured",
        )
    try:
        found = series.feature(feature)
        plan = series.plan(_moment(parse_time(from_, "from")), _moment(parse_time(to, "to")), step)
    except InvalidSeriesRequest as exc:
        raise invalid(str(exc)) from None
    return found, plan


def _store_problem(exc: PromqlError) -> ProblemError:
    if exc.kind in ("unavailable", "timeout"):
        return ProblemError(503, "the metrics store did not answer", problem_type="metrics-store-unavailable")
    return ProblemError(
        502, "the metrics store returned an unusable answer", problem_type="metrics-store-error"
    )


async def _run[T](call: Callable[[], T]) -> T:
    try:
        return await asyncio.to_thread(call)
    except PromqlError as exc:
        raise _store_problem(exc) from None


@router.get(
    "/nodes/{name}/series",
    response_model=NodeSeriesOut,
    responses=responses(400, 401, 404, 422, 501, 502, 503),
)
async def node_series(
    core: Core,
    _: Reader,
    name: NodeName,
    feature: FeatureQuery,
    from_: FromQuery = None,
    to: ToQuery = None,
    step: StepQuery = None,
) -> Any:
    found, plan = _resolve(core.series, feature, from_, to, step)
    if core.cache.get("nodes", f"/Node//{name}") is None:
        raise not_found("node")
    result = await _run(lambda: core.series.node(found, name, plan))
    return {
        "feature": result.feature,
        "unit": result.unit,
        "from": _stamp(result.start),
        "to": _stamp(result.end),
        "step": result.step,
        "points": result.points,
    }


@router.get("/series", response_model=ClusterSeriesOut, responses=responses(400, 401, 422, 501, 502, 503))
async def cluster_series(
    core: Core,
    _: Reader,
    feature: FeatureQuery,
    from_: FromQuery = None,
    to: ToQuery = None,
    step: StepQuery = None,
) -> Any:
    found, plan = _resolve(core.series, feature, from_, to, step)
    result = await _run(lambda: core.series.cluster(found, plan))
    return {
        "feature": result.feature,
        "unit": result.unit,
        "from": _stamp(result.start),
        "to": _stamp(result.end),
        "step": result.step,
        "series": [{"node": node, "points": points} for node, points in result.series],
    }


@router.get("/series/features", response_model=FeatureList, responses=responses(401))
async def list_features(core: Core, _: Reader) -> Any:
    availability = core.series.availability
    return {
        "items": [
            {
                "feature": f.name,
                "unit": f.unit,
                "description": f.description,
                "availability": availability.state.get(f.name, "unknown")
                if core.series.configured
                else "unknown",
            }
            for f in CATALOGUE.values()
        ],
        "checked_at": _stamp(availability.checked_at) if availability.checked_at else None,
    }

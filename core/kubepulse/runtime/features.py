"""The feature catalogue (features.yaml) and the extractor that turns it into FeatureFrames.

`load_catalogue` validates `features.yaml`. `build_query` fills a feature's PromQL template.
`FeatureExtractor.extract(start, end)` runs one range query per (feature, entity kind) for every
node at once, with step = `windowSeconds`, and adds the provider-backed features that core supplies
itself (`agent_silent` from the heartbeat tracker, `drain_state` from the cache). It never imputes:
a missing sample is a missing row (data-formats §5).

Everything here is blocking (it calls the PromQL client); the service runs it with
`asyncio.to_thread`. Parquet export for E2 is not built yet.
"""

from __future__ import annotations

import functools
import logging
import string
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Final, Literal, Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kubepulse.runtime.frame import Row, align_down, concat, empty_frame, from_rows
from kubepulse.runtime.types import EntityKind, FeatureFrame
from kubepulse.service.promql import PromqlError, Series

log = logging.getLogger(__name__)

CATALOGUE_PATH: Final = Path(__file__).with_name("features.yaml")
MAX_POINTS_PER_QUERY: Final = 10_000  # below Prometheus' 11,000-points-per-series limit
MIN_RATE_WINDOW_SECONDS: Final = 120
PROVIDER_RETENTION_SECONDS: Final = 2 * 3600
CLUSTER_ENTITY: Final = "cluster"

ProviderName = Literal["heartbeat", "drain_state"]


class CatalogueError(ValueError):
    """features.yaml does not match the catalogue format."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FeatureDef(_Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    description: str
    unit: str
    source: str
    queries: dict[EntityKind, str] = Field(default_factory=dict)
    provider: ProviderName | None = None
    role: Literal["signal", "mask"] = "signal"
    baseline: bool = False
    churn: bool = False
    rollout: bool = False
    worse: Literal["low", "high"] | None = None
    noise_floor: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> FeatureDef:
        if bool(self.queries) == (self.provider is not None):
            raise ValueError(f"{self.name}: give either queries or a provider")
        if (self.baseline or self.rollout) and self.noise_floor <= 0:
            raise ValueError(f"{self.name}: a baseline or rollout feature needs a noise_floor above 0")
        if self.rollout and self.worse is None:
            raise ValueError(f"{self.name}: a rollout feature needs worse: low or high")
        if self.role == "mask" and (self.baseline or self.churn or self.rollout):
            raise ValueError(f"{self.name}: a mask feature is never scored")
        for kind, template in self.queries.items():
            try:
                string.Template(template).substitute(node='node!=""', window="120s")
            except (KeyError, ValueError) as exc:
                raise ValueError(f"{self.name}/{kind}: bad template variable ({exc})") from None
        return self

    @property
    def entity_kinds(self) -> tuple[EntityKind, ...]:
        if self.provider is not None:
            return ("node",)
        return tuple(sorted(self.queries))


class UnavailableDef(_Strict):
    name: str
    entities: list[EntityKind]
    source: str
    reason: str


class Catalogue(_Strict):
    version: Literal[1]
    features: list[FeatureDef]
    unavailable: list[UnavailableDef] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> Catalogue:
        names = [f.name for f in self.features]
        if len(names) != len(set(names)):
            raise ValueError("feature names must be unique")
        return self

    def get(self, name: str) -> FeatureDef:
        for feature in self.features:
            if feature.name == name:
                return feature
        raise KeyError(name)

    def names(self, *, role: Literal["signal", "mask"] | None = None) -> list[str]:
        return [f.name for f in self.features if role is None or f.role == role]

    @property
    def baseline_features(self) -> frozenset[str]:
        return frozenset(f.name for f in self.features if f.baseline)

    @property
    def churn_features(self) -> frozenset[str]:
        return frozenset(f.name for f in self.features if f.churn)

    @property
    def mask_features(self) -> frozenset[str]:
        return frozenset(f.name for f in self.features if f.role == "mask")

    @property
    def rollout_features(self) -> frozenset[str]:
        """Features step and cohort modes score (and tie baseline detections to a rollout)."""
        return frozenset(f.name for f in self.features if f.rollout)

    def noise_floor(self, name: str) -> float:
        return self.get(name).noise_floor

    def worse_sign(self, name: str) -> float:
        """-1 when lower is worse, +1 when higher is worse, 0 when the feature has no direction."""
        worse = self.get(name).worse
        return -1.0 if worse == "low" else 1.0 if worse == "high" else 0.0


def parse_catalogue(data: Any) -> Catalogue:
    try:
        return Catalogue.model_validate(data)
    except ValidationError as exc:
        raise CatalogueError(f"invalid feature catalogue: {exc}") from None


@functools.cache
def _load(path: Path) -> Catalogue:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CatalogueError(f"cannot read the feature catalogue {path.name}: {exc}") from None
    return parse_catalogue(data)


def load_catalogue(path: Path | None = None) -> Catalogue:
    """The catalogue (cached per path). The default is the bundled features.yaml."""
    return _load((path or CATALOGUE_PATH).resolve())


# ---------------------------------------------------------------- query building


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def node_matcher(node: str | None) -> str:
    """`node!=""` for every node, else `node="<name>"` with the name quoted and escaped."""
    return 'node!=""' if node is None else f'node="{_quote(node)}"'


def rate_window_seconds(window_seconds: int) -> int:
    return max(2 * window_seconds, MIN_RATE_WINDOW_SECONDS)


def build_query(
    feature: FeatureDef, kind: EntityKind, *, window_seconds: int, node: str | None = None
) -> str:
    """The PromQL for one feature and entity kind, with `$node` and `$window` filled in."""
    template = feature.queries.get(kind)
    if template is None:
        raise KeyError(f"{feature.name} has no {kind} query")
    return string.Template(template).substitute(
        node=node_matcher(node), window=f"{rate_window_seconds(window_seconds)}s"
    )


def chunks(
    start: float, end: float, step: int, max_points: int = MAX_POINTS_PER_QUERY
) -> Iterator[tuple[float, float]]:
    """Split [start, end] (aligned to `step`) into ranges of at most `max_points` points."""
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + (max_points - 1) * step)
        yield cursor, chunk_end
        cursor = chunk_end + step


# ---------------------------------------------------------------- extraction


class RangeClient(Protocol):
    """What the extractor needs from `kubepulse.service.promql.PromqlClient`."""

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]: ...


# A provider returns, for one timestamp (POSIX seconds), a value per node. Nodes it knows
# nothing about are left out, never reported as 0.
Provider = Callable[[float], Mapping[str, float]]


class _HasState(Protocol):
    @property
    def state(self) -> str: ...


class HeartbeatSource(Protocol):
    """`kubepulse.service.heartbeats.HeartbeatTracker`, structurally."""

    def status(self, node: str, now: float | None = None) -> _HasState: ...


def heartbeat_provider(tracker: HeartbeatSource, nodes: Callable[[], Iterable[str]]) -> Provider:
    """`agent_silent` from the heartbeat tracker: 1 silent, 0 reporting, no value when missing."""

    def provide(ts: float) -> dict[str, float]:
        values: dict[str, float] = {}
        for node in sorted(set(nodes())):
            state = tracker.status(node, ts).state
            if state != "missing":
                values[node] = 1.0 if state == "silent" else 0.0
        return values

    return provide


def drain_state_provider(states: Callable[[], Mapping[str, tuple[bool, bool]]]) -> Provider:
    """`drain_state` from core's cache: `states()` maps node -> (cordoned, upgrade window active)."""

    def provide(ts: float) -> dict[str, float]:
        return {
            node: 1.0 if (cordoned or window) else 0.0
            for node, (cordoned, window) in sorted(states().items())
        }

    return provide


class FeatureExtractor:
    """Builds FeatureFrames from the metrics store plus core's providers. Not thread-safe."""

    def __init__(
        self,
        client: RangeClient | None,
        *,
        window_seconds: int,
        catalogue: Catalogue | None = None,
        providers: Mapping[str, Provider] | None = None,
        max_points_per_query: int = MAX_POINTS_PER_QUERY,
        provider_retention_seconds: int = PROVIDER_RETENTION_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if window_seconds < 1:
            raise ValueError("window_seconds must be at least 1")
        self.client = client
        self.step = window_seconds
        self.catalogue = catalogue or load_catalogue()
        self.providers = dict(providers or {})
        self.max_points = max_points_per_query
        self.retention = provider_retention_seconds
        self._clock = clock
        self._samples: dict[str, dict[float, dict[str, float]]] = {}
        self.errors: dict[str, str] = {}  # "<feature>/<kind>" -> PromqlError kind, from the last extract

    def queries(self) -> list[tuple[str, EntityKind, str]]:
        """(feature, entity kind, PromQL) for every query `extract` runs, in a stable order."""
        out: list[tuple[str, EntityKind, str]] = []
        for feature in self.catalogue.features:
            for kind in sorted(feature.queries):
                out.append((feature.name, kind, build_query(feature, kind, window_seconds=self.step)))
        return out

    def extract(self, start: float, end: float) -> FeatureFrame:
        """Features for [start, end] (POSIX seconds, aligned down to the step).

        A failing query leaves its feature out (recorded in `errors`). When every query fails
        because the store is unreachable or timing out, the last error is raised.
        """
        start, end = align_down(start, self.step), align_down(end, self.step)
        if end < start:
            raise ValueError("end is before start")
        self.errors = {}
        frames: list[FeatureFrame] = []
        store_failures = attempts = 0
        last_error: PromqlError | None = None
        if self.client is not None:
            for name, kind, expr in self.queries():
                attempts += 1
                try:
                    rows = self._query(name, kind, expr, start, end)
                except PromqlError as exc:
                    self.errors[f"{name}/{kind}"] = exc.kind
                    log.warning("feature %s/%s: query failed (%s)", name, kind, exc.kind)
                    if exc.kind in ("unavailable", "timeout"):
                        store_failures += 1
                        last_error = exc
                    continue
                frames.append(from_rows(rows))
        if attempts and store_failures == attempts and last_error is not None:
            raise last_error
        frames.append(self._provided(start, end))
        return concat(frames) if frames else empty_frame()

    def _query(self, name: str, kind: EntityKind, expr: str, start: float, end: float) -> list[Row]:
        assert self.client is not None  # noqa: S101 - checked by the caller
        rows: list[Row] = []
        for chunk_start, chunk_end in chunks(start, end, self.step, self.max_points):
            found = self.client.query_range(expr, chunk_start, chunk_end, self.step)
            for element in sorted(found, key=lambda s: sorted(s.labels.items())):
                if kind == "cluster":
                    entity = CLUSTER_ENTITY
                else:
                    entity = element.labels.get("node", "")
                    if not entity:
                        continue
                rows.extend((ts, kind, entity, name, value) for ts, value in element.points)
        return rows

    def _provided(self, start: float, end: float) -> FeatureFrame:
        """Provider samples in [start, end]; a new sample is taken when `end` is the present window."""
        now = self._clock()
        fresh = abs(now - end) <= 2 * self.step
        rows: list[Row] = []
        for feature in self.catalogue.features:
            if feature.provider is None:
                continue
            provider = self.providers.get(feature.provider)
            if provider is None:
                continue
            kept = self._samples.setdefault(feature.name, {})
            if fresh:
                kept[end] = dict(provider(now))
            for ts in [t for t in kept if t < now - self.retention]:
                del kept[ts]
            for ts in sorted(kept):
                if start <= ts <= end:
                    rows.extend(
                        (ts, "node", node, feature.name, value) for node, value in sorted(kept[ts].items())
                    )
        return from_rows(rows)

"""The feature catalogue (features.yaml) and the extractor that turns it into FeatureFrames.

`load_catalogue` validates `features.yaml`: every signal feature has a `bad_direction` (data-formats
§5, "Bad direction") and a definition `fingerprint` ("Definition fingerprints"), which the detectors
use to score only bad-direction moves and to drop models fitted under another definition.
`build_query` fills a feature's PromQL template.
`FeatureExtractor.extract(start, end)` runs one range query per (feature, entity kind), with step =
`windowSeconds` (or a coarser fit step for refits), and adds the provider-backed features that core
supplies itself (`agent_silent` from the heartbeat tracker, `drain_state` from the cache). It never
imputes: a missing sample is a missing row (data-formats §5).

Answers stay bounded (data-formats §5, "Node batches"): a node query covers every node while its
estimated answer fits `body_budget_bytes`; otherwise the known nodes are queried in batches with a
`node=~"..."` matcher, and long ranges are split further. Each series becomes a pair of numpy arrays
(`frame.Block`) at once, so the history a refit reads costs about 40 bytes per point in the frame
instead of several Python objects per point.

Everything here is blocking (it calls the PromQL client); the service runs it on its worker
thread. Parquet export for E2 is not built yet.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import string
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Final, Literal, Protocol, runtime_checkable

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kubepulse.runtime.frame import Block, align_down, from_blocks
from kubepulse.runtime.types import EntityKind, FeatureFrame, Interrupted, StopFlag
from kubepulse.service.promql import PromqlError, Series

log = logging.getLogger(__name__)

CATALOGUE_PATH: Final = Path(__file__).with_name("features.yaml")
MAX_POINTS_PER_QUERY: Final = 10_000  # below Prometheus' 11,000-points-per-series limit
MIN_RATE_WINDOW_SECONDS: Final = 120
MIN_SPAN_SECONDS: Final = 30  # two of otelcol's 15 s scrapes of the agent (agent-otelcol-config.yaml)
PROVIDER_RETENTION_SECONDS: Final = 2 * 3600
CLUSTER_ENTITY: Final = "cluster"
# Answers are kept to a quarter of the PromQL client's 16 MiB cap (service/promql.py). A point is
# `[1765792800.123,"0.12345678901234568"],` (about 40 bytes); 48 leaves room for longer values.
BODY_BUDGET_BYTES: Final = 4 * 1024 * 1024
BYTES_PER_POINT: Final = 48
BYTES_PER_SERIES: Final = 256  # labels and brackets
MAX_NODES_PER_BATCH: Final = 64  # keeps the query URL short (node names are up to 253 bytes)
_REGEX_SPECIAL: Final = frozenset("\\.^$*+?()[]{}|")
# The windowSeconds values at which a fingerprint samples each template variable's range, so a
# change to rate_window_seconds or span_seconds changes the fingerprint of every feature using it.
FINGERPRINT_WINDOWS: Final = (1, 15, 30, 60, 120, 300, 600, 3600)
FINGERPRINT_FORMAT: Final = 1

ProviderName = Literal["heartbeat", "drain_state"]
BadDirection = Literal["low", "high", "both"]
BAD_NOTES: Final[dict[str, str]] = {
    "low": "falling is bad",
    "high": "rising is bad",
    "both": "a change either way is bad",
}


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
    bad_direction: BadDirection | None = None
    noise_floor: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> FeatureDef:
        if bool(self.queries) == (self.provider is not None):
            raise ValueError(f"{self.name}: give either queries or a provider")
        if (self.baseline or self.rollout) and self.noise_floor <= 0:
            raise ValueError(f"{self.name}: a baseline or rollout feature needs a noise_floor above 0")
        if self.role == "mask" and (self.baseline or self.churn or self.rollout):
            raise ValueError(f"{self.name}: a mask feature is never scored")
        if self.role == "mask" and self.bad_direction is not None:
            raise ValueError(f"{self.name}: a mask feature is never scored, so it has no bad_direction")
        if self.role == "signal" and self.bad_direction is None:
            raise ValueError(f"{self.name}: a signal feature needs bad_direction: low, high or both")
        if self.rollout and self.bad_direction == "both":
            raise ValueError(f"{self.name}: a rollout feature needs bad_direction low or high (one-sided)")
        for kind, template in self.queries.items():
            try:
                string.Template(template).substitute(node='node!=""', window="120s", span="60s")
            except (KeyError, ValueError) as exc:
                raise ValueError(f"{self.name}/{kind}: bad template variable ({exc})") from None
        return self

    @property
    def entity_kinds(self) -> tuple[EntityKind, ...]:
        if self.provider is not None:
            return ("node",)
        return tuple(sorted(self.queries))

    @functools.cached_property
    def fingerprint(self) -> str:
        """`f_` + 16 hex digits of a sha256 over what determines the feature's values: name, unit,
        queries (or provider), and the window semantics of the template variables the queries use
        (data-formats §5, "Definition fingerprints")."""
        used: set[str] = set()
        for template in self.queries.values():
            used.update(string.Template(template).get_identifiers())
        ranges: dict[str, list[int]] = {}
        if "window" in used:
            ranges["window"] = [rate_window_seconds(w) for w in FINGERPRINT_WINDOWS]
        if "span" in used:
            ranges["span"] = [span_seconds(w) for w in FINGERPRINT_WINDOWS]
        document = {
            "format": FINGERPRINT_FORMAT,
            "name": self.name,
            "unit": self.unit,
            "queries": dict(sorted(self.queries.items())),
            "provider": self.provider,
            "ranges": ranges,
        }
        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
        return "f_" + hashlib.sha256(canonical.encode()).hexdigest()[:16]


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

    def bad_direction(self, name: str) -> BadDirection:
        """The direction in which a change of the feature is bad (data-formats §5). Masks have none."""
        direction = self.get(name).bad_direction
        if direction is None:
            raise ValueError(f"{name} is a mask feature: it has no bad_direction and is never scored")
        return direction

    def bad_sign(self, name: str) -> float:
        """-1 when a fall is bad, +1 when a rise is bad, 0 when either is (`both`). For one-sided
        tests (step and cohort modes), whose features are `low` or `high` by validation."""
        direction = self.bad_direction(name)
        return -1.0 if direction == "low" else 1.0 if direction == "high" else 0.0

    def is_bad(self, name: str, delta: float) -> bool:
        """Whether a move of `delta` (observed minus expected) is in the feature's bad direction."""
        direction = self.bad_direction(name)
        if direction == "low":
            return delta < 0
        if direction == "high":
            return delta > 0
        return delta != 0

    def bad_note(self, name: str) -> str:
        """The explanation's words for the feature's bad direction: `falling is bad` and so on."""
        return BAD_NOTES[self.bad_direction(name)]

    def fingerprint(self, name: str) -> str | None:
        """The feature's definition fingerprint, or None when the catalogue has no such feature."""
        for feature in self.features:
            if feature.name == name:
                return feature.fingerprint
        return None

    def fingerprints(self, names: Iterable[str] | None = None) -> dict[str, str]:
        """Fingerprint by feature name: every feature, or those of `names` that exist."""
        wanted = None if names is None else set(names)
        return {f.name: f.fingerprint for f in self.features if wanted is None or f.name in wanted}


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


def _regex_escape(name: str) -> str:
    return "".join(f"\\{c}" if c in _REGEX_SPECIAL else c for c in name)


def nodes_matcher(nodes: Collection[str]) -> str:
    """`node=~"a|b"` matching exactly these nodes (regex-escaped, then quoted for PromQL)."""
    if not nodes:
        raise ValueError("a node batch needs at least one node")
    return f'node=~"{_quote("|".join(_regex_escape(n) for n in nodes))}"'


def rate_window_seconds(window_seconds: int) -> int:
    return max(2 * window_seconds, MIN_RATE_WINDOW_SECONDS)


def span_seconds(window_seconds: int) -> int:
    """`$span`: the window's own range for `*_over_time()` of a gauge (data-formats §5,
    `probe_*_success`). At 30 s or more it equals the window, so consecutive windows share no sample."""
    return max(window_seconds, MIN_SPAN_SECONDS)


def build_query(
    feature: FeatureDef,
    kind: EntityKind,
    *,
    window_seconds: int,
    node: str | None = None,
    matcher: str | None = None,
) -> str:
    """The PromQL for one feature and entity kind, with `$node`, `$window` and `$span` filled in.

    `matcher` (from `nodes_matcher`) replaces the node matcher; `node` names a single node.
    `window_seconds` is always `windowSeconds`, also for a refit at a coarser step, so a fit reads
    the same feature that is scored.
    """
    template = feature.queries.get(kind)
    if template is None:
        raise KeyError(f"{feature.name} has no {kind} query")
    return string.Template(template).substitute(
        node=matcher if matcher is not None else node_matcher(node),
        window=f"{rate_window_seconds(window_seconds)}s",
        span=f"{span_seconds(window_seconds)}s",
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


@runtime_checkable
class FrameSource(Protocol):
    """What the detection loop needs from an extractor: `FeatureExtractor`, and every test fake.

    `service/detections.py` types its extractor with this, so mypy checks the loop's calls and
    `FeatureExtractor` against it; `tests/service/test_service_detections.py` checks each fake's signature.
    """

    errors: dict[str, str]  # "<feature>/<kind>" -> PromqlError kind, from the last extract

    def extract(
        self,
        start: float,
        end: float,
        *,
        step: int | None = None,
        features: Collection[str] | None = None,
        stop: StopFlag | None = None,
    ) -> FeatureFrame: ...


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
        nodes: Callable[[], Iterable[str]] | None = None,
        body_budget_bytes: int = BODY_BUDGET_BYTES,
    ) -> None:
        if window_seconds < 1:
            raise ValueError("window_seconds must be at least 1")
        if body_budget_bytes < BYTES_PER_POINT + BYTES_PER_SERIES:
            raise ValueError("body_budget_bytes is too small for one point")
        self.client = client
        self.step = window_seconds
        self.catalogue = catalogue or load_catalogue()
        self.providers = dict(providers or {})
        self.max_points = max_points_per_query
        self.retention = provider_retention_seconds
        self.body_budget = body_budget_bytes
        self._clock = clock
        self._nodes = nodes
        self._samples: dict[str, dict[float, dict[str, float]]] = {}
        self.errors: dict[str, str] = {}  # "<feature>/<kind>" -> PromqlError kind, from the last extract

    def queries(self, features: Collection[str] | None = None) -> list[tuple[str, EntityKind, str]]:
        """(feature, entity kind, PromQL for every node) per query `extract` runs, in a stable order.

        `features` limits them to those features. Batched queries use `nodes_matcher` instead.
        """
        out: list[tuple[str, EntityKind, str]] = []
        for feature in self.catalogue.features:
            if features is not None and feature.name not in features:
                continue
            for kind in sorted(feature.queries):
                out.append((feature.name, kind, build_query(feature, kind, window_seconds=self.step)))
        return out

    def extract(
        self,
        start: float,
        end: float,
        *,
        step: int | None = None,
        features: Collection[str] | None = None,
        stop: StopFlag | None = None,
    ) -> FeatureFrame:
        """Features for [start, end] (POSIX seconds, aligned down to the step).

        `step` is the query step: `windowSeconds` by default, a coarser fit step for refits (the
        rate window stays the one `windowSeconds` gives). `features` limits the frame to those
        features. `stop` is checked before every query and raises `Interrupted`.

        A failing query (any of its batches) leaves its feature out (recorded in `errors`). When
        every query fails because the store is unreachable or timing out, the last error is raised
        (the providers are sampled first, so a late score of this window has their samples).
        """
        step = int(step or self.step)
        if step < 1:
            raise ValueError("step must be at least 1")
        start, end = align_down(start, step), align_down(end, step)
        if end < start:
            raise ValueError("end is before start")
        self.errors = {}
        blocks: list[Block] = []
        store_failures = attempts = 0
        last_error: PromqlError | None = None
        if self.client is not None:
            for name, kind, _ in self.queries(features):
                attempts += 1
                try:
                    blocks.extend(self._query(name, kind, start, end, step, stop))
                except PromqlError as exc:
                    self.errors[f"{name}/{kind}"] = exc.kind
                    log.warning("feature %s/%s: query failed (%s)", name, kind, exc.kind)
                    if exc.kind in ("unavailable", "timeout"):
                        store_failures += 1
                        last_error = exc
                    continue
        # Provider samples are taken before an unreachable store fails the extraction, so a window
        # scored late once the store is back has them (data-formats §5, "Late windows").
        provided = self._provided(start, end, step, features)
        if attempts and store_failures == attempts and last_error is not None:
            raise last_error
        blocks.extend(provided)
        return from_blocks(blocks)

    def _batches(self, kind: EntityKind, points: int) -> list[tuple[str | None, int]]:
        """(node matcher or None for every node, expected series) per request group of one query.

        One group for every node while the answer fits the body budget (or core knows no nodes),
        else sorted batches of the nodes core knows.
        """
        if kind == "cluster":
            return [(None, 1)]
        names = sorted(set(self._nodes())) if self._nodes is not None else []
        per_series = BYTES_PER_SERIES + BYTES_PER_POINT * min(points, self.max_points)
        if len(names) * per_series <= self.body_budget:
            return [(None, max(1, len(names)))]
        size = max(1, min(MAX_NODES_PER_BATCH, self.body_budget // per_series))
        return [
            (nodes_matcher(names[i : i + size]), len(names[i : i + size])) for i in range(0, len(names), size)
        ]

    def _query(
        self, name: str, kind: EntityKind, start: float, end: float, step: int, stop: StopFlag | None
    ) -> list[Block]:
        """Every series of one (feature, kind) as blocks; any failing request fails it whole."""
        assert self.client is not None  # noqa: S101 - checked by the caller
        feature = self.catalogue.get(name)
        points = int((end - start) // step) + 1
        blocks: list[Block] = []
        for matcher, series_count in self._batches(kind, points):
            expr = build_query(feature, kind, window_seconds=self.step, matcher=matcher)
            room = (self.body_budget - BYTES_PER_SERIES * series_count) // (BYTES_PER_POINT * series_count)
            chunk_points = max(1, min(self.max_points, room))
            for chunk_start, chunk_end in chunks(start, end, step, chunk_points):
                if stop is not None and stop():
                    raise Interrupted(f"extraction of {name}/{kind} stopped")
                found = self.client.query_range(expr, chunk_start, chunk_end, step)
                for element in sorted(found, key=lambda s: sorted(s.labels.items())):
                    blocks.extend(self._block(element, kind, name))
        return blocks

    @staticmethod
    def _block(element: Series, kind: EntityKind, name: str) -> list[Block]:
        if kind == "cluster":
            entity = CLUSTER_ENTITY
        else:
            entity = element.labels.get("node", "")
            if not entity:
                return []
        count = len(element.points)
        ts = np.fromiter((p[0] for p in element.points), dtype=np.float64, count=count)
        values = np.fromiter((p[1] for p in element.points), dtype=np.float64, count=count)
        return [Block(kind, entity, name, ts, values)]

    def _provided(self, start: float, end: float, step: int, features: Collection[str] | None) -> list[Block]:
        """Provider samples in [start, end]. A new sample is taken when the extraction is at the
        window step and `end` is the present window (a coarse refit extraction never samples)."""
        now = self._clock()
        fresh = step == self.step and abs(now - end) <= 2 * self.step
        blocks: list[Block] = []
        for feature in self.catalogue.features:
            if feature.provider is None or (features is not None and feature.name not in features):
                continue
            provider = self.providers.get(feature.provider)
            if provider is None:
                continue
            kept = self._samples.setdefault(feature.name, {})
            if fresh:
                kept[end] = dict(provider(now))
            for ts in [t for t in kept if t < now - self.retention]:
                del kept[ts]
            per_node: dict[str, tuple[list[float], list[float]]] = {}
            for ts in sorted(kept):
                if start <= ts <= end:
                    for node, value in kept[ts].items():
                        times, values = per_node.setdefault(node, ([], []))
                        times.append(ts)
                        values.append(value)
            for node, (times, values) in sorted(per_node.items()):
                blocks.append(
                    Block(
                        "node",
                        node,
                        feature.name,
                        np.asarray(times, np.float64),
                        np.asarray(values, np.float64),
                    )
                )
        return blocks

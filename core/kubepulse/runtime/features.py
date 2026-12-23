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

**Fallback** (data-formats §5, "NodeReport fallback"): with a `FallbackSource`, a window-step
extraction that reaches the present asks it for the window's values of its features and keeps those
of the nodes the store has no sample of at the window's end (all of them when the feature's query
failed or the store did not answer). Kept values (2 hours, like the providers') are added to every
window-step frame whose range holds them, only where the store has no row, and listed in the frame's
`attrs` (`frame.FilledRows`). Refit frames at a coarser step never get them.

**Large-cluster mode** (data-formats §5, "Large-cluster mode"; `large` true when asked):
- a node query that joins through `kube_pod_info` (`group_left`) covers every node in one request
  per time chunk instead of one per node batch, because each request selects every pod's series
  whatever the node matcher;
- `extract_sample(start, end, nodes=..., features=...)` reads the sample frame of a watched
  rollout: node queries for the sampled nodes only (node batches), cluster queries as usual, each
  mask input once for the whole cluster (`max(...)` over every node; `drain_state` the maximum of the
  kept per-node samples) with entity kind `cluster`, the kept provider samples of the sampled
  nodes and their kept fallback values. It takes no new provider or fallback samples: call it after
  `extract` for the same window.

Everything here is blocking (it calls the PromQL client); the service runs it on its worker
thread. Parquet export for E2 is not built yet.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import math
import string
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Final, Literal, Protocol, runtime_checkable

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kubepulse.runtime.frame import SOURCES, Block, FilledRows, SeriesKey, align_down, from_blocks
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


@runtime_checkable
class SampleSource(Protocol):
    """An extractor that can read a large-cluster sample frame (`FeatureExtractor`). The detection
    loop uses the sample path only with one; any other extractor gets the full frame."""

    def extract_sample(
        self,
        start: float,
        end: float,
        *,
        nodes: Collection[str],
        features: Collection[str],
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


class FallbackSource(Protocol):
    """Values of queried node features from another channel than the metrics store, for windows the
    store has no sample of (data-formats §5, "NodeReport fallback"):
    `kubepulse.service.probereports.ProbeReports`, structurally."""

    @property
    def source(self) -> str:
        """The `source` name filled rows and detection signals carry (`nodereport`)."""
        ...

    @property
    def features(self) -> frozenset[str]: ...

    def window_values(self, end: float, span: float) -> Mapping[str, Mapping[str, float]]:
        """feature -> node -> the value for the window (end - span, end]; nodes without one left out."""
        ...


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
        fallback: FallbackSource | None = None,
        large: Callable[[], bool] | None = None,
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
        self.fallback = fallback
        self._clock = clock
        self._nodes = nodes
        self._large = large
        self._samples: dict[str, dict[float, dict[str, float]]] = {}
        # Fallback values kept for windows the store had no sample of: feature -> end -> node -> value.
        self._fills: dict[str, dict[float, dict[str, float]]] = {}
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
        (the providers and the fallback are sampled first, so a late score of this window has their
        samples). Rows filled from the fallback are listed in the frame's `attrs[SOURCES]`.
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
        # Provider and fallback samples are taken before an unreachable store fails the extraction,
        # so a window scored late once the store is back has them (data-formats §5, "Late windows").
        provided = self._provided(start, end, step, features)
        store_down = bool(attempts and store_failures == attempts)
        self._sample_fallback(end, step, features, blocks, store_down=store_down)
        if store_down and last_error is not None:
            raise last_error
        blocks.extend(provided)
        fills, filled = self._fallback_blocks(start, end, step, features, blocks)
        blocks.extend(fills)
        frame = from_blocks(blocks)
        if filled is not None:
            frame.attrs[SOURCES] = filled
        return frame

    def _batches(
        self,
        kind: EntityKind,
        points: int,
        *,
        joined: bool = False,
        nodes: Collection[str] | None = None,
    ) -> list[tuple[str | None, int]]:
        """(node matcher or None for every node, expected series) per request group of one query.

        One group for every node while the answer fits the body budget (or core knows no nodes),
        else sorted batches of the nodes core knows. `joined` (large-cluster mode, a query joining
        through `kube_pod_info`): one group for every node, whatever the size; the caller splits it
        in time. `nodes` (a sample frame): batches of those nodes only.
        """
        if kind == "cluster":
            return [(None, 1)]
        if nodes is not None:
            names = sorted(set(nodes))
        else:
            names = sorted(set(self._nodes())) if self._nodes is not None else []
        if joined and nodes is None:
            return [(None, max(1, len(names)))]
        per_series = BYTES_PER_SERIES + BYTES_PER_POINT * min(points, self.max_points)
        if nodes is None and len(names) * per_series <= self.body_budget:
            return [(None, max(1, len(names)))]
        size = max(1, min(MAX_NODES_PER_BATCH, self.body_budget // per_series))
        return [
            (nodes_matcher(names[i : i + size]), len(names[i : i + size])) for i in range(0, len(names), size)
        ]

    def large_active(self) -> bool:
        """Whether large-cluster mode is on for this extraction."""
        return self._large is not None and self._large()

    def _query(
        self,
        name: str,
        kind: EntityKind,
        start: float,
        end: float,
        step: int,
        stop: StopFlag | None,
        *,
        nodes: Collection[str] | None = None,
    ) -> list[Block]:
        """Every series of one (feature, kind) as blocks; any failing request fails it whole.
        `nodes` limits a node query to those nodes (a sample frame)."""
        assert self.client is not None  # noqa: S101 - checked by the caller
        feature = self.catalogue.get(name)
        points = int((end - start) // step) + 1
        blocks: list[Block] = []
        joined = kind == "node" and "group_left" in feature.queries.get(kind, "") and self.large_active()
        if nodes is not None and not nodes:
            return blocks
        for matcher, series_count in self._batches(kind, points, joined=joined, nodes=nodes):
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

    # ------------------------------------------------------------ large-cluster sample frames

    def extract_sample(
        self,
        start: float,
        end: float,
        *,
        nodes: Collection[str],
        features: Collection[str],
        stop: StopFlag | None = None,
    ) -> FeatureFrame:
        """A watched rollout's sample frame in large-cluster mode (module docstring), at the window
        step. Records failed queries in `errors`; raises the last error when the store did not
        answer any of them. Takes no provider or fallback samples."""
        step = self.step
        start, end = align_down(start, step), align_down(end, step)
        if end < start:
            raise ValueError("end is before start")
        self.errors = {}
        wanted = set(features)
        blocks: list[Block] = []
        store_failures = attempts = 0
        last_error: PromqlError | None = None
        if self.client is not None:
            for feature in self.catalogue.features:
                if feature.name not in wanted or feature.provider is not None:
                    continue
                for kind in sorted(feature.queries):
                    attempts += 1
                    try:
                        if feature.role == "mask":
                            blocks.extend(self._any_node(feature, kind, start, end, step, stop))
                        else:
                            blocks.extend(
                                self._query(feature.name, kind, start, end, step, stop, nodes=nodes)
                            )
                    except PromqlError as exc:
                        self.errors[f"{feature.name}/{kind}"] = exc.kind
                        log.warning("feature %s/%s: sample query failed (%s)", feature.name, kind, exc.kind)
                        if exc.kind in ("unavailable", "timeout"):
                            store_failures += 1
                            last_error = exc
        if attempts and store_failures == attempts and last_error is not None:
            raise last_error
        sampled = set(nodes)
        blocks.extend(self._kept_provided(start, end, wanted, sampled))
        fills, filled = self._fallback_blocks(start, end, step, wanted, blocks)
        kept_fills = [b for b in fills if b.entity in sampled]
        blocks.extend(kept_fills)
        frame = from_blocks(blocks)
        if filled is not None and kept_fills:
            frame.attrs[SOURCES] = FilledRows(
                {key: stamps for key, stamps in filled.points.items() if key[1] in sampled}
            )
        return frame

    def _any_node(
        self,
        feature: FeatureDef,
        kind: EntityKind,
        start: float,
        end: float,
        step: int,
        stop: StopFlag | None,
    ) -> list[Block]:
        """A mask input once for the whole cluster: `max(...)` of its query over every node, as a
        `cluster` row (1 while any node's is 1)."""
        assert self.client is not None  # noqa: S101 - checked by the caller
        expr = f"max({build_query(feature, kind, window_seconds=self.step)})"
        blocks: list[Block] = []
        for chunk_start, chunk_end in chunks(start, end, step, self.max_points):
            if stop is not None and stop():
                raise Interrupted(f"extraction of {feature.name}/{kind} stopped")
            for element in self.client.query_range(expr, chunk_start, chunk_end, step):
                blocks.extend(self._block(element, "cluster", feature.name))
        return blocks

    def _kept_provided(
        self, start: float, end: float, features: Collection[str], nodes: Collection[str]
    ) -> list[Block]:
        """Kept provider samples in [start, end], never a new one: per sampled node for a signal
        feature, and for a mask input the maximum over every node as a `cluster` row."""
        blocks: list[Block] = []
        for feature in self.catalogue.features:
            if feature.provider is None or feature.name not in features:
                continue
            kept = self._samples.get(feature.name, {})
            stamps = sorted(ts for ts in kept if start <= ts <= end)
            if feature.role == "mask":
                times = [ts for ts in stamps if kept[ts]]
                if times:
                    values = [max(kept[ts].values()) for ts in times]
                    blocks.append(
                        Block(
                            "cluster",
                            CLUSTER_ENTITY,
                            feature.name,
                            np.asarray(times, np.float64),
                            np.asarray(values, np.float64),
                        )
                    )
                continue
            per_node: dict[str, tuple[list[float], list[float]]] = {}
            for ts in stamps:
                for node, value in kept[ts].items():
                    if node in nodes:
                        times_, values_ = per_node.setdefault(node, ([], []))
                        times_.append(ts)
                        values_.append(value)
            for node, (times_, values_) in sorted(per_node.items()):
                blocks.append(
                    Block(
                        "node",
                        node,
                        feature.name,
                        np.asarray(times_, np.float64),
                        np.asarray(values_, np.float64),
                    )
                )
        return blocks

    # ------------------------------------------------------------ fallback (NodeReport) values

    def _fallback_features(self, features: Collection[str] | None) -> tuple[str, ...]:
        """The queried node features the fallback can fill, limited to `features`."""
        if self.fallback is None:
            return ()
        offered = self.fallback.features
        return tuple(
            f.name
            for f in self.catalogue.features
            if f.name in offered and "node" in f.queries and (features is None or f.name in features)
        )

    @staticmethod
    def _present(
        blocks: Iterable[Block], names: Collection[str], times: Collection[float]
    ) -> dict[str, set[tuple[str, float]]]:
        """feature -> the (node, ts) points among `times` that the store's blocks hold a value for."""
        wanted = np.asarray(sorted(times), dtype=np.float64)
        out: dict[str, set[tuple[str, float]]] = {}
        for block in blocks:
            if block.entity_kind != "node" or block.feature not in names:
                continue
            hits = block.ts[np.isfinite(block.values) & np.isin(block.ts, wanted)]
            if hits.size:
                out.setdefault(block.feature, set()).update((block.entity, float(t)) for t in hits.tolist())
        return out

    def _sample_fallback(
        self,
        end: float,
        step: int,
        features: Collection[str] | None,
        blocks: list[Block],
        *,
        store_down: bool,
    ) -> None:
        """Ask the fallback for the present window's values and keep those the store lacks at `end`
        (every node's when the store did not answer or the feature's query failed). Only at the
        window step and for the present window, like the providers' samples."""
        if self.fallback is None or step != self.step:
            return
        now = self._clock()
        if abs(now - end) > 2 * self.step:
            return
        names = self._fallback_features(features)
        if not names:
            return
        values = self.fallback.window_values(end, float(span_seconds(self.step)))
        present = {} if store_down else self._present(blocks, names, (end,))
        for name in names:
            failed = store_down or f"{name}/node" in self.errors
            have = present.get(name, set())
            kept = self._fills.setdefault(name, {})
            kept[end] = {
                node: float(value)
                for node, value in sorted((values.get(name) or {}).items())
                if math.isfinite(value) and (failed or (node, end) not in have)
            }
            for ts in [t for t in kept if t < now - self.retention]:
                del kept[ts]

    def _fallback_blocks(
        self, start: float, end: float, step: int, features: Collection[str] | None, blocks: list[Block]
    ) -> tuple[list[Block], FilledRows | None]:
        """Kept fallback values in [start, end] where the store's blocks have no value, as blocks
        and the frame's `FilledRows`. Window-step frames only."""
        if self.fallback is None or step != self.step or not self._fills:
            return [], None
        kept: dict[str, dict[float, dict[str, float]]] = {}
        times: set[float] = set()
        for name in self._fallback_features(features):
            for ts, per_node in self._fills.get(name, {}).items():
                if per_node and start <= ts <= end:
                    kept.setdefault(name, {})[ts] = per_node
                    times.add(ts)
        if not kept:
            return [], None
        present = self._present(blocks, kept, times)
        source = self.fallback.source
        out: list[Block] = []
        points: dict[SeriesKey, dict[float, str]] = {}
        for name, by_ts in sorted(kept.items()):
            have = present.get(name, set())
            series: dict[str, tuple[list[float], list[float]]] = {}
            for ts in sorted(by_ts):
                for node, value in by_ts[ts].items():
                    if (node, ts) in have:
                        continue  # the store has it now (queued samples arrived): the store wins
                    stamps, values = series.setdefault(node, ([], []))
                    stamps.append(ts)
                    values.append(value)
            for node, (stamps, values) in sorted(series.items()):
                out.append(
                    Block("node", node, name, np.asarray(stamps, np.float64), np.asarray(values, np.float64))
                )
                points[("node", node, name)] = dict.fromkeys(stamps, source)
        return out, FilledRows(points) if points else None

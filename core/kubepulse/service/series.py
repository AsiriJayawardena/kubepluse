"""The series catalogue and the queries behind `/series` and `/nodes/{name}/series`.

A client names a feature; core owns the PromQL (docs/specs/api.md, "Series catalogue"). The
catalogue is plain data. The detector slice adds its features (data-formats §5) by appending to
`CATALOGUE`; names stay stable. Node names are interpolated only into a quoted, escaped matcher.

Everything here is blocking (it calls `PromqlClient`); callers use `asyncio.to_thread`.
"""

from __future__ import annotations

import logging
import math
import re
import statistics
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, Literal

from kubepulse.service.metrics import FEATURE_AVAILABLE, METRICS_STORE_UP
from kubepulse.service.promql import PromqlClient, PromqlError

log = logging.getLogger(__name__)

MAX_RANGE: Final = timedelta(days=7)
DEFAULT_RANGE: Final = timedelta(hours=1)
MAX_POINTS: Final = 1000
MIN_DEFAULT_STEP: Final = 15
TARGET_DEFAULT_POINTS: Final = 300
MIN_WINDOW_SECONDS: Final = 300
# `{s}`, the span of avg_over_time() for a per-round gauge: the step, at least two otelcol scrapes.
MIN_SPAN_SECONDS: Final = 30
AVAILABILITY_INTERVAL: Final = 3600.0
# A new install starts core before its store, and the first samples take a few minutes.
AVAILABILITY_RETRY: Final = 60.0
AVAILABILITY_SETTLED: Final = 900.0
# The readiness ping (`/readyz` `checks.metrics_store`): sent by a background loop every
# PING_INTERVAL, each bounded by PING_TIMEOUT; a result older than PING_STALE_AFTER reads as not ok.
PING_INTERVAL: Final = 10.0
PING_TIMEOUT: Final = 1.0
PING_STALE_AFTER: Final = timedelta(seconds=3 * PING_INTERVAL + PING_TIMEOUT)

PROBES: Final = ("cross_node_host", "cross_node_pod", "dns", "large_payload")
# The `reason` label of kubepulse_probe_failures_total (agent-protocol.md, "Probe failures").
FAILURE_REASONS: Final = ("timeout", "dns", "refused", "http_status", "other")

Availability = Literal["available", "missing", "unknown"]
_STEP = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h)?$")
_UNIT_SECONDS = {None: 1, "s": 1, "m": 60, "h": 3600}


class InvalidSeriesRequest(ValueError):
    """A parameter core cannot use. The message is safe to return (it never echoes input)."""


# ---------------------------------------------------------------- the catalogue


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def selector(metric: str, node: str | None = None, **fixed: str) -> str:
    """`metric{k="v",node="n"}` with every value quoted and escaped."""
    matchers = [f'{key}="{_quote(value)}"' for key, value in fixed.items()]
    if node is not None:
        matchers.append(f'node="{_quote(node)}"')
    return metric + ("{" + ",".join(matchers) + "}" if matchers else "")


# (node or None, rate window `{w}` such as "300s", span `{s}` such as "30s") -> PromQL
Builder = Callable[[str | None, str, str], str]


@dataclass(frozen=True)
class Feature:
    name: str
    unit: str
    description: str
    build: Builder
    presence: str  # a selector whose samples show the feature has data


def _success(probe: str) -> Feature:
    # The mean of the step's probe rounds (avg_over_time over {s}), never the last round alone: a
    # bare selector reads the latest 15 s round, and dns and large_payload are 0 or 1 per round
    # (api.md "Series catalogue"; data-formats §5 probe_*_success).
    return Feature(
        f"probe_success:{probe}",
        "ratio",
        f"Mean success ratio of the node's {probe} probe rounds in each step.",
        lambda node, w, s: (
            "avg by (node) "
            f"(avg_over_time({selector('kubepulse_probe_success_ratio', node, probe=probe)}[{s}]))"
        ),
        selector("kubepulse_probe_success_ratio", probe=probe),
    )


def _failure_rate(probe: str, reason: str | None) -> Feature:
    """Failed probes / probes started in `{w}`, per node, optionally for one failure reason (the
    counters of agent-protocol.md "Probe failures"). 0 / 0 (nothing started) is NaN: no point."""
    reasons = {"reason": reason} if reason else {}
    return Feature(
        f"probe_failure_rate:{probe}:{reason}" if reason else f"probe_failure_rate:{probe}",
        "ratio",
        (
            f"Share of the node's {probe} probes that failed with reason {reason}, per rate window."
            if reason
            else f"Share of the node's {probe} probes that failed, per rate window."
        ),
        lambda node, w, s: (
            "sum by (node) "
            f"(increase({selector('kubepulse_probe_failures_total', node, probe=probe, **reasons)}[{w}])) "
            "/ sum by (node) "
            f"(increase({selector('kubepulse_probe_attempts_total', node, probe=probe)}[{w}]))"
        ),
        selector("kubepulse_probe_attempts_total", probe=probe),
    )


def _latency(probe: str | None) -> Feature:
    fixed = {"probe": probe} if probe else {}
    return Feature(
        f"probe_latency_p95:{probe}" if probe else "probe_latency_p95",
        "seconds",
        f"95th percentile {probe or 'probe'} latency, per node.",
        lambda node, w, s: (
            "histogram_quantile(0.95, sum by (node, le) "
            f"(rate({selector('kubepulse_probe_latency_seconds_bucket', node, **fixed)}[{w}])))"
        ),
        selector("kubepulse_probe_latency_seconds_bucket", **fixed),
    )


def _restarts(node: str | None, w: str, s: str) -> str:
    return (
        f"sum by (node) (increase(kube_pod_container_status_restarts_total[{w}]) "
        "* on (namespace, pod) group_left(node) "
        f"max by (namespace, pod, node) ({selector('kube_pod_info', node)}))"
    )


CATALOGUE: Final[dict[str, Feature]] = {
    f.name: f
    for f in (
        *(_success(p) for p in PROBES),
        _latency(None),
        *(_latency(p) for p in PROBES),
        *(_failure_rate(p, None) for p in PROBES),
        *(_failure_rate(p, r) for p in PROBES for r in FAILURE_REASONS),
        Feature(
            "node_cpu",
            "cores",
            "CPU used by the node (kubeletstats).",
            lambda node, w, s: f"max by (node) ({selector('k8s_node_cpu_usage', node)})",
            selector("k8s_node_cpu_usage"),
        ),
        Feature(
            "node_memory",
            "bytes",
            "Working-set memory of the node (kubeletstats).",
            lambda node, w, s: f"max by (node) ({selector('k8s_node_memory_working_set', node)})",
            selector("k8s_node_memory_working_set"),
        ),
        Feature(
            "pod_restarts",
            "restarts",
            "Container restarts on the node per rate window (kube-state-metrics).",
            _restarts,
            selector("kube_pod_container_status_restarts_total"),
        ),
        Feature(
            "upgrade_window",
            "bool",
            "1 while the agent sees an upgrade window open on the node.",
            lambda node, w, s: f"max by (node) ({selector('kubepulse_upgrade_window', node)})",
            selector("kubepulse_upgrade_window"),
        ),
    )
}


# ---------------------------------------------------------------- planning a range


@dataclass(frozen=True)
class RangePlan:
    start: datetime
    end: datetime
    step: int  # seconds, already bounded
    window: str  # `{w}`: PromQL range for rate() and increase(), for example "300s"
    span: str = "30s"  # `{s}`: the step's own range for avg_over_time(), max(step, 30s)


def parse_step(raw: str | None) -> float | None:
    """Seconds from `30`, `30s`, `5m` or `1h`; None when absent."""
    if raw is None or raw == "":
        return None
    match = _STEP.match(raw.strip())
    if match is None:
        raise InvalidSeriesRequest("step must be seconds or a duration such as 30s, 5m or 1h")
    seconds = float(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    if not math.isfinite(seconds):
        raise InvalidSeriesRequest("step must be seconds or a duration such as 30s, 5m or 1h")
    if seconds <= 0:
        raise InvalidSeriesRequest("step must be greater than zero")
    return seconds


def plan_range(
    start: datetime | None, end: datetime | None, step: float | None, now: datetime | None = None
) -> RangePlan:
    """Resolve the window and bound `step`: at least what keeps the range under `MAX_POINTS`
    points, at most the window's span (one point). The rate window `max(step, 5m)` and the span
    `max(step, 30s)` are therefore never longer than the 7-day maximum window, whatever `step` a
    client sends."""
    end = end or now or datetime.now(UTC)
    start = start or end - DEFAULT_RANGE
    if start > end:
        raise InvalidSeriesRequest("from is after to")
    span = (end - start).total_seconds()
    if span > MAX_RANGE.total_seconds():
        raise InvalidSeriesRequest("the window is longer than 7 days")
    lowest = max(1, math.ceil(span / (MAX_POINTS - 1)))
    highest = max(1, math.ceil(span))
    wanted = (
        math.ceil(step)
        if step is not None
        else max(MIN_DEFAULT_STEP, math.ceil(span / TARGET_DEFAULT_POINTS))
    )
    bounded = min(max(wanted, lowest), highest)
    return RangePlan(
        start, end, bounded, f"{max(MIN_WINDOW_SECONDS, bounded)}s", f"{max(MIN_SPAN_SECONDS, bounded)}s"
    )


# ---------------------------------------------------------------- feature availability


@dataclass
class FeatureAvailability:
    """Result of the last check (`next_availability_check`)."""

    state: dict[str, Availability] = field(default_factory=lambda: dict.fromkeys(CATALOGUE, "unknown"))
    checked_at: datetime | None = None
    reachable: bool | None = None

    def missing(self) -> list[str]:
        return sorted(n for n, s in self.state.items() if s == "missing")


def check_availability(client: PromqlClient) -> FeatureAvailability:
    """One instant `count(...)` per distinct presence selector (blocking)."""
    result = FeatureAvailability(checked_at=datetime.now(UTC))
    by_selector: dict[str, Availability] = {}
    for name, feature in CATALOGUE.items():
        if feature.presence not in by_selector:
            try:
                samples = client.query(f"count({feature.presence})", attempts=2)
            except PromqlError as exc:
                if exc.kind in ("unavailable", "timeout"):
                    result.reachable = False
                    METRICS_STORE_UP.set(0)
                    return result  # everything stays unknown
                by_selector[feature.presence] = "unknown"
            else:
                by_selector[feature.presence] = "available" if samples else "missing"
                result.reachable = True
        result.state[name] = by_selector[feature.presence]
    METRICS_STORE_UP.set(1)
    for name, state in result.state.items():
        if state != "unknown":
            FEATURE_AVAILABLE.labels(feature=name).set(1 if state == "available" else 0)
    return result


def next_availability_check(last: FeatureAvailability, uptime: float) -> float:
    """Seconds until the next check: soon while the store does not answer, and while a new install still
    waits for its first samples; else hourly (a series missing after that is not collected here)."""
    if not last.reachable or (last.missing() and uptime < AVAILABILITY_SETTLED):
        return AVAILABILITY_RETRY
    return AVAILABILITY_INTERVAL


# ---------------------------------------------------------------- the service


Point = tuple[str, float]


def _ts(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class NodeSeries:
    feature: str
    unit: str
    start: datetime
    end: datetime
    step: int
    points: list[Point]


@dataclass(frozen=True)
class ClusterSeries:
    feature: str
    unit: str
    start: datetime
    end: datetime
    step: int
    series: list[tuple[str, list[Point]]]


def cohort_medians(
    series: Sequence[tuple[str, Sequence[Point]]], groups: Sequence[tuple[str, Sequence[str]]]
) -> list[tuple[str, list[Point]]]:
    """Per group, the median at each timestamp over the group's nodes that have a sample then."""
    by_node = dict(series)
    out: list[tuple[str, list[Point]]] = []
    for group, members in groups:
        values: dict[str, list[float]] = {}
        for node in members:
            for ts, value in by_node.get(node, ()):
                values.setdefault(ts, []).append(value)
        out.append((group, [(ts, float(statistics.median(v))) for ts, v in sorted(values.items())]))
    return out


@dataclass(frozen=True)
class PingState:
    """The last readiness ping: `at` is when it finished (None before the first)."""

    ok: bool = False
    at: datetime | None = None

    def fresh_ok(self, now: datetime | None = None) -> bool:
        """ok, and recent enough: a ping stuck past PING_STALE_AFTER reads as not ok."""
        if not self.ok or self.at is None:
            return False
        return (now or datetime.now(UTC)) - self.at <= PING_STALE_AFTER


class SeriesService:
    """Runs catalogue queries. `client` is None when no metrics store is configured."""

    def __init__(self, client: PromqlClient | None, clock: Callable[[], datetime] | None = None) -> None:
        self.client = client
        self.availability = FeatureAvailability()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ping = PingState()
        self._ping_lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return self.client is not None

    @staticmethod
    def feature(name: str) -> Feature:
        found = CATALOGUE.get(name)
        if found is None:
            raise InvalidSeriesRequest("unknown feature; see GET /api/v1/series/features")
        return found

    def plan(self, start: datetime | None, end: datetime | None, step_raw: str | None) -> RangePlan:
        return plan_range(start, end, parse_step(step_raw), self._clock())

    def node(self, feature: Feature, node: str, plan: RangePlan) -> NodeSeries:
        assert self.client is not None  # noqa: S101 - callers check `configured`
        found = self.client.query_range(
            feature.build(node, plan.window, plan.span),
            plan.start.timestamp(),
            plan.end.timestamp(),
            plan.step,
        )
        best = max(found, key=lambda s: len(s.points), default=None)
        points = [(_ts(ts), value) for ts, value in best.points] if best else []
        return NodeSeries(feature.name, feature.unit, plan.start, plan.end, plan.step, points)

    def cluster(self, feature: Feature, plan: RangePlan) -> ClusterSeries:
        assert self.client is not None  # noqa: S101 - callers check `configured`
        found = self.client.query_range(
            feature.build(None, plan.window, plan.span),
            plan.start.timestamp(),
            plan.end.timestamp(),
            plan.step,
        )
        per_node: dict[str, list[Point]] = {}
        for element in found:
            node = element.labels.get("node")
            if node:
                per_node[node] = [(_ts(ts), value) for ts, value in element.points]
        series = sorted(per_node.items())
        return ClusterSeries(feature.name, feature.unit, plan.start, plan.end, plan.step, series)

    def cohorts(
        self, feature: Feature, plan: RangePlan, groups: Sequence[tuple[str, Sequence[str]]]
    ) -> tuple[ClusterSeries, list[tuple[str, list[Point]]]]:
        """The cluster query, then per group the median over its nodes that have a sample at each
        timestamp (api.md, "Rollouts": `/rollouts/{id}/cohorts`)."""
        result = self.cluster(feature, plan)
        return result, cohort_medians(result.series, groups)

    def refresh_availability(self) -> FeatureAvailability:
        if self.client is not None:
            self.availability = check_availability(self.client)
        return self.availability

    def ping(self) -> PingState:
        """Ask the store for a live answer (blocking, at most `PING_TIMEOUT`) and keep the result.

        Single-flight: a call while another ping is in flight returns the last result at once.
        Only core's background ping loop calls this; `/readyz` reads `last_ping()`.
        """
        assert self.client is not None  # noqa: S101 - callers check `configured`
        if not self._ping_lock.acquire(blocking=False):
            return self._ping
        try:
            ok = self.client.ping(timeout=PING_TIMEOUT)
            self._ping = PingState(ok, self._clock())
            METRICS_STORE_UP.set(1 if ok else 0)
            return self._ping
        finally:
            self._ping_lock.release()

    def last_ping(self) -> PingState:
        """The last ping's result. Never blocks and never touches the store."""
        return self._ping

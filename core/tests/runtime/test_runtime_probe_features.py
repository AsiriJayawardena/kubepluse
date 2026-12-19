"""Probe-success features over raw probe samples (data-formats §5, `probe_*_success`).

The canary exports one ratio per probe round: successes ÷ probes started, and no sample at all when
nothing was started (agent-protocol.md, "Probe rounds"; `Round.Ratio` in agent/internal/probes). The
agent re-exports it and otelcol scrapes the agent every 15 s, so the store holds about one round per
15 s, four per 60 s window. `dns` (one name by default) and `large_payload` (one random peer) read 0
or 1 per round.

`RawStore` evaluates the catalogue's probe queries over such raw samples with each store's documented
semantics, and the windows are judged by the real extractor and the rules detector (E2's static-alert
baseline):

- VictoriaMetrics wraps a bare selector in `default_rollup(...[max(step, scrape_interval)])`, "the
  last raw sample value on the given lookbehind window", which accounts for staleness markers
  (https://docs.victoriametrics.com/victoriametrics/metricsql/#default_rollup).
- Prometheus takes "the newest sample that is less than the lookback period ago" (5 minutes by
  default); a series marked stale has no value
  (https://prometheus.io/docs/prometheus/latest/querying/basics/#staleness).
- `avg_over_time(x[d])` is the mean of the raw samples in (t - d, t] in both stores
  (https://docs.victoriametrics.com/victoriametrics/metricsql/#avg_over_time). Staleness markers are
  skipped; a store that kept one would make the mean NaN, which core drops: still no row, never 0.

Why (2026-12-19, a quiet kind cluster, a control observation): the rules detector raised 14
"probe_dns_success / probe_large_payload_success is 0" detections, and none on the multi-peer
`probe_cross_node_success`. A gap never read as 0 anywhere on the path (the agent exports no sample
without data, core drops NaN and never imputes). The bare selector made each point the last round
only, so one timed-out lookup or fetch on a loaded host read as a whole window of 0 and broke
`< 0.5` at risk 1.0; on Prometheus it also carried that round across a collector gap for up to 5
minutes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Final, Literal

import pytest

from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.features import FeatureExtractor
from kubepulse.runtime.frame import epoch_seconds
from kubepulse.runtime.types import FeatureFrame
from kubepulse.service.promql import Series
from runtimesignals import T0

METRIC: Final = "kubepulse_probe_success_ratio"
SCRAPE: Final = 15.0  # otelcol scrapes the agent every 15 s (charts/.../agent-otelcol-config.yaml)
PHASE: Final = 7.0  # scrapes at T0 + 7 + 15k: the window ending at T0 holds T0 - 53, -38, -23 and -8
LOOKBACK_DELTA: Final = 300.0  # Prometheus' default --query.lookback-delta
PROBES: Final = {  # feature -> the canary probe it reads
    "probe_cross_node_success": "cross_node_pod",
    "probe_dns_success": "dns",
    "probe_large_payload_success": "large_payload",
}
STORES: Final = ("victoriametrics", "prometheus")
STALE: Final = "stale"  # a staleness marker at this scrape
GAP: Final = "gap"  # no sample at this scrape
TIMES: Final = tuple(T0 + PHASE + SCRAPE * k for k in range(-40, 41))  # T0 - 593 to T0 + 607

Store = Literal["victoriametrics", "prometheus"]
Value = float | str  # a ratio, STALE or GAP
Sample = tuple[float, float | None]  # (POSIX seconds, value); None is a staleness marker
RawSeries = tuple[dict[str, str], list[Sample]]

_QUERY = re.compile(
    r"avg by \(node\) \("
    r"(?:(?P<fn>avg_over_time)\()?"
    r"(?P<metric>[a-z_]+)\{(?P<matchers>[^}]*)\}"
    r"(?:\[(?P<range>\d+)s\]\))?"
    r"\)"
)
_MATCHER = re.compile(r'(\w+)(!=|=~|=)"((?:[^"\\]|\\.)*)"')


def _matches(labels: dict[str, str], name: str, op: str, quoted: str) -> bool:
    value = re.sub(r"\\(.)", r"\1", quoted)
    have = labels.get(name, "")
    if op == "=":
        return have == value
    if op == "!=":
        return have != value
    return re.fullmatch(value, have) is not None


@dataclass
class RawStore:
    """A `features.RangeClient` over raw samples. It answers the catalogue's probe query shapes:
    `avg by (node) (<selector>)` and `avg by (node) (avg_over_time(<selector>[Ns]))`."""

    store: Store
    series: list[RawSeries]
    queries: list[str] = field(default_factory=list)

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        self.queries.append(expr)
        match = _QUERY.fullmatch(expr)
        assert match is not None, f"not a probe query this store understands: {expr}"
        assert (match["fn"] is None) == (match["range"] is None), expr
        matchers = [("__name__", "=", match["metric"]), *_MATCHER.findall(match["matchers"])]
        chosen = [
            (labels, samples)
            for labels, samples in self.series
            if all(_matches(labels, *m) for m in matchers)
        ]
        points: dict[str, list[tuple[float, float]]] = defaultdict(list)
        t = start
        while t <= end:
            per_node: dict[str, list[float]] = defaultdict(list)
            for labels, samples in chosen:
                value = self._rollup(samples, t, step, match["range"])
                if value is not None:
                    per_node[labels["node"]].append(value)
            for node, values in per_node.items():
                points[node].append((t, sum(values) / len(values)))
            t += step
        return [Series(labels={"node": node}, points=p) for node, p in sorted(points.items())]

    def _rollup(self, samples: list[Sample], t: float, step: float, span: str | None) -> float | None:
        if span is not None:  # avg_over_time: the mean of the raw samples in (t - span, t]
            inside = [v for ts, v in samples if t - float(span) < ts <= t and v is not None]
            return sum(inside) / len(inside) if inside else None
        # A bare selector: the newest sample in the lookbehind window; a staleness marker ends it.
        lookbehind = max(step, SCRAPE) if self.store == "victoriametrics" else LOOKBACK_DELTA
        recent = [v for ts, v in samples if t - lookbehind < ts <= t]
        return recent[-1] if recent else None


def raw(feature: str, value: Callable[[float], Value], *, node: str = "w1") -> RawSeries:
    """`node`'s re-exported canary series for `feature`'s probe, one scrape every 15 s; `value` maps
    seconds after T0 to the scraped ratio, STALE or GAP."""
    samples: list[Sample] = []
    for t in TIMES:
        v = value(t - T0)
        if v == GAP:
            continue
        samples.append((t, None if v == STALE else float(v)))
    return {"__name__": METRIC, "node": node, "probe": PROBES[feature], "source": "canary"}, samples


def host_series(node: str = "w1") -> RawSeries:
    """The agent's own host-network probe, failing throughout: no canary feature may read it."""
    labels = {"__name__": METRIC, "node": node, "probe": "cross_node_host", "source": "agent"}
    return labels, [(t, 0.0) for t in TIMES]


def store_of(store: Store, value: Callable[[float], Value], features: Iterable[str] = PROBES) -> RawStore:
    return RawStore(store, [*(raw(f, value) for f in features), host_series()])


def healthy(dt: float) -> Value:
    return 1.0


def extract(store: RawStore) -> FeatureFrame:
    extractor = FeatureExtractor(store, window_seconds=60, clock=lambda: 0.0)
    return extractor.extract(T0 - 300, T0 + 300, features=list(PROBES))


def values(frame: FeatureFrame, feature: str, node: str = "w1") -> dict[float, float]:
    rows = frame[(frame["feature"] == feature) & (frame["entity"] == node)]
    return dict(zip(epoch_seconds(rows).tolist(), rows["value"].tolist(), strict=True))


def rule_hits(frame: FeatureFrame) -> dict[float, tuple[float, list[str]]]:
    """Per window end, the rules detector's (risk, features) on w1. It judges the latest window
    only, so each window is scored on the frame up to its end, as the leader loop does."""
    detector = RulesDetector()
    seconds = epoch_seconds(frame)
    out: dict[float, tuple[float, list[str]]] = {}
    for t in sorted(set(seconds.tolist())):
        for detection in detector.score(frame[seconds <= t], None, "baseline"):
            out[t] = (detection.risk, sorted(s.feature for s in detection.contributing_signals))
    return out


# ---------------------------------------------------------------- no false alarms


@pytest.mark.parametrize("store", STORES)
@pytest.mark.parametrize("failed", [1, 2], ids=["a probe timed out", "a deleted peer until the next PUT"])
def test_failed_rounds_do_not_decide_their_window(store: Store, failed: int) -> None:
    """The last rounds of the window ending at T0 failed: a lookup timing out on a loaded node, or the
    large-payload peer deleted but still in the canary's list until the agent's next PUT /peers
    (at most 30 s). The window reads the mean of its four rounds, so nothing breaks `< 0.5`."""
    failing = (-8.0, -23.0)[:failed]
    frame = extract(store_of(store, lambda dt: 0.0 if dt in failing else 1.0))
    for feature in PROBES:
        got = values(frame, feature)
        assert got[T0] == pytest.approx(1 - failed / 4), feature
        assert {v for t, v in got.items() if t != T0} == {1.0}, feature
    assert rule_hits(frame) == {}


@pytest.mark.parametrize("store", STORES)
def test_a_failed_round_before_a_collector_gap_is_not_held_through_it(store: Store) -> None:
    """otelcol is killed at T0 - 5 (a killed collector writes no staleness markers) and scrapes again
    from T0 + 127; the round just before it failed, because the load that restarted the collector
    also timed out the probe (worker2, 11:11Z). Windows without a sample have no row."""

    def value(dt: float) -> Value:
        if -5 < dt < 120:
            return GAP
        return 0.0 if dt == -8 else 1.0

    frame = extract(store_of(store, value))
    for feature in PROBES:
        got = values(frame, feature)
        assert got[T0] == 0.75, feature
        assert T0 + 60 not in got, feature  # no sample in the window: no row
        assert T0 + 120 not in got, feature
        assert got[T0 + 180] == 1.0, feature
        assert 0.0 not in got.values(), feature
    assert rule_hits(frame) == {}


@pytest.mark.parametrize("store", STORES)
def test_a_canary_restart_and_probes_with_nothing_to_start_give_no_rows(store: Store) -> None:
    """The local canary restarts at T0 - 20. The agent's scrape of it fails, so the agent exports no
    canary series and otelcol marks them stale at its next scrape (T0 - 8). The new canary's first
    round runs only the DNS probe: before the agent's first PUT /peers, cross_node_pod and
    large_payload have nothing to start and so no ratio (a zero denominator is no sample), until
    T0 + 67."""

    def value_for(feature: str) -> Callable[[float], Value]:
        resume = 37 if feature == "probe_dns_success" else 67

        def value(dt: float) -> Value:
            if dt == -8:
                return STALE
            if -8 < dt < resume:
                return GAP
            return 1.0

        return value

    frame = extract(RawStore(store, [*(raw(f, value_for(f)) for f in PROBES), host_series()]))
    for feature in PROBES:
        assert set(values(frame, feature).values()) == {1.0}, feature  # never 0
    assert T0 + 60 in values(frame, "probe_dns_success")
    assert T0 + 60 not in values(frame, "probe_large_payload_success")
    assert T0 + 60 not in values(frame, "probe_cross_node_success")
    assert rule_hits(frame) == {}


# ---------------------------------------------------------------- real failures still fire


@pytest.mark.parametrize("store", STORES)
@pytest.mark.parametrize("feature", list(PROBES))
@pytest.mark.parametrize(("onset", "first"), [(5, 60), (30, 120), (50, 120)])
def test_a_real_failure_breaks_the_rule_within_two_windows(
    store: Store, feature: str, onset: int, first: int
) -> None:
    """Every round fails from T0 + onset (DNS down, the pod network or the MTU broken). The window
    ending at T0 + 60 holds 4, 2 or 1 failed rounds; from the next window on it reads 0 and breaks
    `< 0.5` at full risk. Nothing fires before the failure."""

    def failing(dt: float) -> Value:
        return 0.0 if dt >= onset else 1.0

    frame = extract(RawStore(store, [raw(f, failing if f == feature else healthy) for f in PROBES]))
    hits = rule_hits(frame)
    assert min(hits) == T0 + first
    got = values(frame, feature)
    for t in range(int(T0) + 120, int(T0) + 301, 60):
        assert got[t] == 0.0
        assert hits[t] == (1.0, [feature])


@pytest.mark.parametrize("store", STORES)
def test_a_flapping_failure_reads_low_and_breaks_the_rule(store: Store) -> None:
    """Three rounds in four fail from T0 on (an MTU break towards most peers, met by the
    large-payload probe's random peer): every window reads 0.25 and breaks `< 0.5` at risk 0.8."""

    def flapping(dt: float) -> Value:
        if dt < 0:
            return 1.0
        return 1.0 if round((dt - PHASE) / SCRAPE) % 4 == 0 else 0.0

    feature = "probe_large_payload_success"
    frame = extract(RawStore(store, [raw(f, flapping if f == feature else healthy) for f in PROBES]))
    got = values(frame, feature)
    hits = rule_hits(frame)
    assert min(hits) == T0 + 60
    for t in range(int(T0) + 60, int(T0) + 301, 60):
        assert got[t] == 0.25
        risk, features = hits[t]
        assert risk == pytest.approx(0.8)
        assert features == [feature]


def test_every_probe_query_reads_only_the_canary_series_of_its_probe() -> None:
    store = store_of("victoriametrics", healthy)
    frame = extract(store)
    assert sorted(re.findall(r'probe="(\w+)"', " ".join(store.queries))) == sorted(PROBES.values())
    for feature in PROBES:
        assert set(values(frame, feature).values()) == {1.0}  # the failing host series stays out

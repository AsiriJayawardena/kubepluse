"""Gaps are no rows for the state and level features (data-formats §5, "No bare selectors").

A bare selector reads the last raw sample: VictoriaMetrics' `default_rollup` (the last raw sample in
`max(step, scrape_interval)`) and Prometheus' newest sample in its 5-minute lookback. A collector that
is killed writes no staleness markers, so on Prometheus a node kept looking Ready, or not saturated,
for up to 5 minutes with no data arriving. Each catalogue query now wraps its selectors in a range
function over `$span`; `pod_restart_rate` keeps `rate()` over `$window` and wraps its `kube_pod_info`
join.

`Evaluator` is a small PromQL subset interpreter over raw samples with each store's documented
semantics: it understands exactly the shapes of `features.yaml` (selectors, `last_over_time`,
`avg_over_time`, `rate`, `increase`, `max/sum by`, `sum`, the `on`/`group_left` joins and
`or on (...)`). `rate` and `increase` take the first and last sample in their range, without
Prometheus' extrapolation or VictoriaMetrics' previous sample: what is tested here is which windows
have a row, and which containers count. The windows are extracted by the real `FeatureExtractor`.

The restart features (`container_restarts_max`, `oom_kills_rate`) read 0 on a node whose containers
did not restart or were not OOM-killed, and have no row only in a collector gap.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Final, Literal

import pytest

from kubepulse.runtime.features import FeatureExtractor, load_catalogue
from kubepulse.runtime.frame import epoch_seconds
from kubepulse.runtime.types import FeatureFrame
from kubepulse.service.promql import Series
from runtimesignals import T0

SCRAPE: Final = 15.0
PHASE: Final = 7.0  # scrapes at T0 + 7 + 15k
LOOKBACK_DELTA: Final = 300.0  # Prometheus' default --query.lookback-delta
STORES: Final = ("victoriametrics", "prometheus")
TIMES: Final = tuple(T0 + PHASE + SCRAPE * k for k in range(-40, 41))
FEATURES: Final = (
    "node_ready",
    "pod_restart_rate",
    "pending_pods",
    "cpu_saturation",
    "memory_pressure",
    "upgrade_window",
)

Store = Literal["victoriametrics", "prometheus"]
Labels = frozenset[tuple[str, str]]
Raw = tuple[dict[str, str], list[tuple[float, float]]]  # labels (with __name__), samples


class Vec(dict[Labels, float]):
    """An instant vector: labels -> value, with the binary operators the catalogue uses."""

    def _join(self, other: Vec | float, op: Callable[[float, float], float]) -> Vec:
        if isinstance(other, (int, float)):
            return Vec({k: op(v, other) for k, v in self.items()})
        if not self or not other:
            return Vec()
        names = _names(self) & _names(other)  # `on (...)`: the labels both sides carry
        index = {_restrict(k, names): (k, v) for k, v in other.items()}
        out = Vec()
        for k, v in self.items():
            hit = index.get(_restrict(k, names))
            if hit is not None:
                out[k | hit[0]] = op(v, hit[1])  # group_left(node): the right side's labels join in
        return out

    def __mul__(self, other: Vec | float) -> Vec:
        return self._join(other, lambda a, b: a * b)

    __rmul__ = __mul__

    def __truediv__(self, other: Vec | float) -> Vec:
        return self._join(other, lambda a, b: a / b)

    def __or__(self, other: Vec) -> Vec:
        """`or on (...)`: every series of the left side, plus the right side's series that match none
        of them on the labels both sides carry."""
        if not self or not other:
            return Vec(self or other)
        names = _names(self) & _names(other)
        seen = {_restrict(k, names) for k in self}
        out = Vec(self)
        for k, v in other.items():
            if _restrict(k, names) not in seen:
                out[k] = v
        return out


def _names(vec: Vec) -> set[str]:
    return {name for name, _ in next(iter(vec))}


def _restrict(labels: Labels, names: set[str]) -> Labels:
    return frozenset((n, v) for n, v in labels if n in names)


_MATCHER = re.compile(r'(\w+)(!=|=~|=)"((?:[^"\\]|\\.)*)"')


def _matches(labels: dict[str, str], name: str, op: str, quoted: str) -> bool:
    value = re.sub(r"\\(.)", r"\1", quoted)
    have = labels.get(name, "")
    if op == "=":
        return have == value
    if op == "!=":
        return have != value
    return re.fullmatch(value, have) is not None


class Evaluator:
    """A `features.RangeClient` over raw samples."""

    def __init__(self, store: Store, series: list[Raw]) -> None:
        self.store = store
        self.series = series
        self.step = 60.0

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        self.step = step
        code = self._compile(expr)
        points: dict[Labels, list[tuple[float, float]]] = defaultdict(list)
        t = start
        while t <= end:
            self.t = t
            result = eval(code, {"S": self._select, "AGG": _agg})  # noqa: S307 - our own catalogue text
            for labels, value in result.items():
                points[labels].append((t, value))
            t += step
        return [Series(labels=dict(labels), points=p) for labels, p in points.items()]

    @staticmethod
    def _compile(expr: str) -> Any:
        def select(m: re.Match[str]) -> str:
            return f"S({(m[1] or '')!r},{m[2]!r},{m[3]!r},{m[4] or 0})"

        expr = re.sub(
            r"\b(rate|increase)\(([a-z_]+)\[(\d+)s\]\)", lambda m: f"S({m[1]!r},{m[2]!r},'',{m[3]})", expr
        )
        expr = re.sub(
            r"(?:(last_over_time|avg_over_time)\()?([a-z_0-9]+)\{([^}]*)\}(?:\[(\d+)s\]\))?", select, expr
        )
        expr = re.sub(
            r"\b(max|sum) by \(([^)]*)\) \(",
            lambda m: f"AGG({m[1]!r},{[x.strip() for x in m[2].split(',')]!r}) (",
            expr,
        )
        expr = re.sub(r"\bsum\(", "AGG('sum',[]) (", expr)
        expr = re.sub(r"/ on \([^)]*\)", "/", expr)
        expr = re.sub(r"\* on \([^)]*\) group_left\([^)]*\)", "*", expr)
        expr = re.sub(r"\bor on \([^)]*\)", "|", expr)  # Python's | binds looser than *, as PromQL's or
        return compile(expr, "<promql>", "eval")

    def _select(self, fn: str, metric: str, matchers: str, span: int) -> Vec:
        wanted = [("__name__", "=", metric), *_MATCHER.findall(matchers)]
        out = Vec()
        for labels, samples in self.series:
            if not all(_matches(labels, *m) for m in wanted):
                continue
            value = self._rollup(fn, samples, span)
            if value is not None:
                out[frozenset((k, v) for k, v in labels.items() if k != "__name__")] = value
        return out

    def _rollup(self, fn: str, samples: list[tuple[float, float]], span: int) -> float | None:
        t = self.t
        if not fn:  # a bare selector: the newest sample in the store's lookbehind
            lookbehind = max(self.step, SCRAPE) if self.store == "victoriametrics" else LOOKBACK_DELTA
            recent = [v for ts, v in samples if t - lookbehind < ts <= t]
            return recent[-1] if recent else None
        inside = [(ts, v) for ts, v in samples if t - span < ts <= t]
        if not inside:
            return None
        if fn == "last_over_time":
            return inside[-1][1]
        if fn == "avg_over_time":
            return sum(v for _, v in inside) / len(inside)
        if len(inside) < 2:  # rate and increase need two samples in their range
            return None
        if fn == "increase":
            return inside[-1][1] - inside[0][1]
        return (inside[-1][1] - inside[0][1]) / (inside[-1][0] - inside[0][0])


def _agg(fn: str, by: list[str]) -> Callable[[Vec], Vec]:
    def run(vec: Vec) -> Vec:
        groups: dict[Labels, list[float]] = defaultdict(list)
        for labels, value in vec.items():
            groups[_restrict(labels, set(by))].append(value)
        return Vec({k: (max(v) if fn == "max" else sum(v)) for k, v in groups.items()})

    return run


def raw(
    metric: str, labels: dict[str, str], value: Callable[[float], float], gap: Callable[[float], bool]
) -> Raw:
    samples = [(t, value(t - T0)) for t in TIMES if not gap(t - T0)]
    return {"__name__": metric, **labels}, samples


def cluster(gap: Callable[[float], bool]) -> list[Raw]:
    """One node, one Pending pod on it, one container restarting every 60 s."""
    node = {"node": "w1"}
    pod = {"namespace": "d", "pod": "p1"}
    return [
        raw(
            "kube_node_status_condition",
            {**node, "condition": "Ready", "status": "true"},
            lambda dt: 1.0,
            gap,
        ),
        raw("kube_pod_info", {**pod, **node}, lambda dt: 1.0, gap),
        raw("kube_pod_status_phase", {**pod, "phase": "Pending"}, lambda dt: 1.0, gap),
        raw("kube_pod_container_status_restarts_total", {**pod, "container": "c"}, lambda dt: dt / 60, gap),
        raw("k8s_node_cpu_usage", node, lambda dt: 2.0, gap),
        raw("k8s_node_memory_working_set", node, lambda dt: 2e9, gap),
        raw("kube_node_status_allocatable", {**node, "resource": "cpu"}, lambda dt: 4.0, gap),
        raw("kube_node_status_allocatable", {**node, "resource": "memory"}, lambda dt: 4e9, gap),
        raw("kubepulse_upgrade_window", node, lambda dt: 1.0, gap),
    ]


def killed_collector(dt: float) -> bool:
    """No sample from T0 - 5 until T0 + 120, and no staleness markers (a killed collector)."""
    return -5 < dt < 120


def extract(store: Evaluator, features: list[str] | None = None) -> FeatureFrame:
    extractor = FeatureExtractor(store, window_seconds=60, clock=lambda: 0.0)
    return extractor.extract(T0 - 300, T0 + 300, features=features or list(FEATURES))


def values(frame: FeatureFrame, feature: str, entity: str = "w1") -> dict[float, float]:
    rows = frame[(frame["feature"] == feature) & (frame["entity"] == entity)]
    return dict(zip(epoch_seconds(rows).tolist(), rows["value"].tolist(), strict=True))


# (feature, entity) -> the value just before the gap and after it
EXPECTED: Final = {
    ("node_ready", "w1"): 1.0,
    ("pending_pods", "w1"): 1.0,
    ("pending_pods", "cluster"): 1.0,
    ("cpu_saturation", "w1"): 0.5,
    ("memory_pressure", "w1"): 0.5,
    ("upgrade_window", "w1"): 1.0,
}


@pytest.mark.parametrize("store", STORES)
def test_the_state_and_level_features_have_no_row_in_a_collector_gap(store: Store) -> None:
    """Windows ending at T0 + 60 and T0 + 120 hold no sample: no row, and the value is back at once in
    the window ending T0 + 180, which holds the first samples after the gap."""
    frame = extract(Evaluator(store, cluster(killed_collector)))
    for (feature, entity), expected in EXPECTED.items():
        got = values(frame, feature, entity)
        assert got[T0] == pytest.approx(expected), feature  # the last window before the gap
        assert T0 + 60 not in got, (feature, entity)
        assert T0 + 120 not in got, (feature, entity)
        assert got[T0 + 180] == pytest.approx(expected), feature
        assert got[T0 + 300] == pytest.approx(expected), feature


@pytest.mark.parametrize("store", STORES)
def test_pod_restart_rate_has_no_row_in_the_gap_either(store: Store) -> None:
    """`rate()` over its 120 s range was never carried by the lookback, and its `kube_pod_info` join
    is now windowed too: no row while the join has no sample, and rows again once the range holds two."""
    frame = extract(Evaluator(store, cluster(killed_collector)), ["pod_restart_rate"])
    got = values(frame, "pod_restart_rate")
    assert got[T0] == pytest.approx(1.0)  # 1 restart per 60 s, as restarts per minute
    assert T0 + 60 not in got
    assert T0 + 120 not in got
    assert got[T0 + 180] == pytest.approx(1.0)


def test_the_old_bare_selectors_carried_the_last_value_through_the_gap_on_prometheus() -> None:
    """The harness sees the bug it guards against: the bare queries kept rows through the gap."""
    old = {
        "node_ready": 'max by (node) (kube_node_status_condition{condition="Ready",status="true",node!=""})',
        "upgrade_window": 'max by (node) (kubepulse_upgrade_window{node!=""})',
        "pending_pods": 'sum(kube_pod_status_phase{phase="Pending"})',
    }
    series = cluster(killed_collector)
    for expr in old.values():
        points = {
            t
            for s in Evaluator("prometheus", series).query_range(expr, T0 - 300, T0 + 300, 60)
            for t, _ in s.points
        }
        assert {T0 + 60, T0 + 120} <= points  # carried: the 5-minute lookback


RESTART_FEATURES: Final = ["container_restarts_max", "oom_kills_rate"]


def restarting(gap: Callable[[float], bool]) -> list[Raw]:
    """Three nodes, one pod each, as kube-state-metrics exports them (no node label on the container
    series; a reason series only for a container that has a last termination):
    - w1: container `oom` restarts every 60 s and was last terminated by an OOM kill; container `err`
      restarts every 30 s, last terminated with `Error`;
    - w2: container `old` was OOM-killed long ago (its reason series is still 1) and has not
      restarted since;
    - w3: container `fresh` never terminated, so it has no reason series at all."""
    pods = {name: {"namespace": "d", "pod": f"p-{name}", "uid": f"u-{name}"} for name in ("w1", "w2", "w3")}

    def one(dt: float) -> float:
        return 1.0

    def container(node: str, name: str, restarts: Callable[[float], float], reason: str | None) -> list[Raw]:
        labels = {**pods[node], "container": name}
        out = [raw("kube_pod_container_status_restarts_total", labels, restarts, gap)]
        if reason is not None:
            out.append(
                raw(
                    "kube_pod_container_status_last_terminated_reason", {**labels, "reason": reason}, one, gap
                )
            )
        return out

    return [
        *(raw("kube_pod_info", {**pod, "node": node}, one, gap) for node, pod in pods.items()),
        *container("w1", "oom", lambda dt: 100 + dt / 60, "OOMKilled"),
        *container("w1", "err", lambda dt: 100 + dt / 30, "Error"),
        *container("w2", "old", lambda dt: 3.0, "OOMKilled"),
        *container("w3", "fresh", lambda dt: 0.0, None),
    ]


@pytest.mark.parametrize("store", STORES)
def test_oom_kills_count_only_restarts_of_oom_killed_containers_and_no_kill_reads_0(store: Store) -> None:
    frame = extract(Evaluator(store, restarting(lambda dt: False)), RESTART_FEATURES)
    for t in (T0 - 240, T0, T0 + 300):
        # w1: the `oom` container's 1 restart a minute; the `err` container's 2 do not count.
        assert values(frame, "oom_kills_rate", "w1")[t] == pytest.approx(1.0)
        # w2: an OOM kill long ago is a state, not a kill in this window; w3: no reason series.
        assert values(frame, "oom_kills_rate", "w2")[t] == 0.0
        assert values(frame, "oom_kills_rate", "w3")[t] == 0.0


@pytest.mark.parametrize("store", STORES)
def test_container_restarts_max_is_the_worst_container_not_the_node_sum(store: Store) -> None:
    frame = extract(Evaluator(store, restarting(lambda dt: False)), RESTART_FEATURES)
    # The 120 s range holds 8 scrapes 105 s apart: `err` gained 3.5, `oom` 1.75 (the sum, 5.25, is
    # pod_restart_rate's business).
    assert values(frame, "container_restarts_max", "w1")[T0] == pytest.approx(3.5)
    assert values(frame, "container_restarts_max", "w2")[T0] == 0.0
    assert values(frame, "container_restarts_max", "w3")[T0] == 0.0


@pytest.mark.parametrize("store", STORES)
def test_the_restart_features_have_no_row_in_a_collector_gap(store: Store) -> None:
    """Gaps are no rows: `rate()` and `increase()` over $window are range functions, and both joins
    read $span windows, so a node has no row while the collector is gone (never a 0, which would read
    as healthy) and is back with the first window whose span holds samples again."""
    frame = extract(Evaluator(store, restarting(killed_collector)), RESTART_FEATURES)
    for feature in RESTART_FEATURES:
        for entity in ("w1", "w2", "w3"):
            got = values(frame, feature, entity)
            assert T0 in got, (feature, entity)
            assert T0 + 60 not in got, (feature, entity)
            assert T0 + 120 not in got, (feature, entity)
            assert T0 + 180 in got, (feature, entity)
    assert values(frame, "oom_kills_rate", "w1")[T0 + 180] == pytest.approx(1.0)
    assert values(frame, "oom_kills_rate", "w3")[T0 + 180] == 0.0
    assert values(frame, "container_restarts_max", "w1")[T0 + 300] == pytest.approx(3.5)


def test_no_catalogue_query_reads_a_bare_selector() -> None:
    """Every selector is the operand of a range function over `$span` or `$window`."""
    catalogue = load_catalogue()
    queried = {f.name for f in catalogue.features if f.queries}
    assert queried >= set(FEATURES)
    seen = set()
    for name, kind, expr in FeatureExtractor(None, window_seconds=60).queries():
        for match in re.finditer(r"([a-z_0-9]+)\{[^}]*\}(\[\d+s\])?", expr):
            assert match[2], (name, kind, match[0])
            seen.add(name)
    assert seen == queried

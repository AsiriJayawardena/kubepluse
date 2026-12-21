"""Gaps are no rows for the state and level features (data-formats §5, "No bare selectors").

A bare selector reads the last raw sample: VictoriaMetrics' `default_rollup` (the last raw sample in
`max(step, scrape_interval)`) and Prometheus' newest sample in its 5-minute lookback. A collector that
is killed writes no staleness markers, so on Prometheus a node kept looking Ready, or not saturated,
for up to 5 minutes with no data arriving. Each catalogue query now wraps its selectors in a range
function over `$span`; `pod_restart_rate` keeps `rate()` over `$window` and wraps its `kube_pod_info`
join.

`Evaluator` is a small PromQL subset interpreter over raw samples with each store's documented
semantics: it understands exactly the shapes of `features.yaml` (selectors, `last_over_time`,
`avg_over_time`, `rate`, `max/sum by`, `sum`, and the `on`/`group_left` joins). The windows are
extracted by the real `FeatureExtractor`.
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

        expr = re.sub(r"rate\(([a-z_]+)\[(\d+)s\]\)", lambda m: f"S('rate',{m[1]!r},'',{m[2]})", expr)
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
        if len(inside) < 2:  # rate needs two samples in its range
            return None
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

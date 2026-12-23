"""The NodeReport fallback in the extractor and the engine (data-formats §5, "NodeReport fallback").

Synthetic, test-first, against a probe-only store fake (`probefallback.ProbeStore`) and a fixed
fallback source:

- a node the store answers for but holds no probe sample of is filled from its report, the row is
  listed in the frame's `attrs`, and `rules` fires with the signal's `source` and the explanation's
  second sentence, under the same detection id a store value would give;
- no fill when the source has no value (stale), when the store has a value (even a different one),
  or without a source;
- a failed feature query or an unreachable store fills every node (kept for the late score);
- a kept fill gives way as soon as the store has the point (queued samples arriving);
- coarse refit frames never get fills, and `engine.fit` leaves filled rows out of every fit.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping

import numpy as np
import pytest

from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import FeatureExtractor
from kubepulse.runtime.frame import SOURCES, FilledRows, epoch_seconds, filled_rows, iso, rows_at
from kubepulse.runtime.risk import detection_id, with_sources
from kubepulse.runtime.types import Detection, FeatureFrame, Signal
from kubepulse.service.promql import PromqlError
from probefallback import NODES, WINDOW, FitSpy, ProbeStore, at, fitted_points

DNS = "probe_dns_success"
LARGE = "probe_large_payload_success"


class Fixed:
    """A `features.FallbackSource` with fixed values per feature and node, and the calls it got."""

    source = "nodereport"
    features = frozenset({DNS, LARGE, "probe_cross_node_success"})

    def __init__(self, values: Mapping[str, Mapping[str, float]]) -> None:
        self.values = {k: dict(v) for k, v in values.items()}
        self.calls: list[tuple[float, float]] = []

    def window_values(self, end: float, span: float) -> dict[str, dict[str, float]]:
        self.calls.append((end, span))
        return {k: dict(v) for k, v in self.values.items()}


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def extractor(store: ProbeStore, source: Fixed | None, clock: Clock) -> FeatureExtractor:
    return FeatureExtractor(store, window_seconds=WINDOW, fallback=source, clock=clock, nodes=lambda: NODES)


def window(ex: FeatureExtractor, clock: Clock, i: int, *, lookback: int = 3) -> FeatureFrame:
    """The scoring extraction of window `i`, as the loop runs it 5 s after the window's end."""
    clock.now = at(i) + 5
    return ex.extract(clock.now - lookback * WINDOW, clock.now)


def value(frame: FeatureFrame, node: str, feature: str, ts: float) -> float | None:
    rows = frame[(frame["entity"] == node) & (frame["feature"] == feature) & (epoch_seconds(frame) == ts)]
    return float(rows["value"].iloc[0]) if len(rows) else None


def rules_engine() -> RuntimeEngine:
    return RuntimeEngine([RulesDetector()], window_seconds=WINDOW)


# ---------------------------------------------------------------- filling


def test_a_node_the_store_has_no_sample_of_is_filled_and_the_rule_fires_with_the_source() -> None:
    store = ProbeStore()
    store.put(DNS, NODES[1:], range(10), 1.0)  # worker-1's sidecar queues its samples
    clock = Clock(0)
    ex = extractor(store, Fixed({DNS: dict.fromkeys(NODES, 0.0)}), clock)
    frame = window(ex, clock, 5)
    assert value(frame, "worker-1", DNS, at(5)) == 0.0
    assert value(frame, "worker-2", DNS, at(5)) == 1.0  # the store's value wins over the report
    filled = filled_rows(frame)
    assert filled is not None
    assert dict(filled.points) == {("node", "worker-1", DNS): {at(5): "nodereport"}}
    assert filled.counts_at(at(5)) == {(DNS, "nodereport"): 1}

    [found] = rules_engine().evaluate(frame)
    assert (found.detector, found.entity, found.risk) == ("rules", "worker-1", 1.0)
    # The id is the one a store value would give: the source is not part of it (data-formats §5).
    assert found.id == detection_id("rules", "baseline", "node", "worker-1", iso(at(5)))
    assert found.contributing_signals[0].source == "nodereport"
    assert found.to_dict()["contributing_signals"] == [
        {"feature": DNS, "entity": "worker-1", "delta": -0.5, "weight": 1.0, "source": "nodereport"}
    ]
    assert found.explanation == (
        "Node worker-1 breaks static alert rules: probe_dns_success is 0 (rule < 0.5). "
        "probe_dns_success came from the node's NodeReport: the metrics store had no sample for this window."
    )


def test_a_source_without_a_value_fills_nothing() -> None:
    """A stale report gives no value (test_service_probereports.py), so nothing is filled."""
    store = ProbeStore()
    clock = Clock(0)
    frame = window(extractor(store, Fixed({DNS: {}}), clock), clock, 5)
    assert value(frame, "worker-1", DNS, at(5)) is None
    assert filled_rows(frame) is None
    assert rules_engine().evaluate(frame) == []


def test_a_store_value_is_never_replaced_even_when_the_report_differs() -> None:
    store = ProbeStore()
    store.put(DNS, NODES, range(10), 1.0)
    clock = Clock(0)
    frame = window(extractor(store, Fixed({DNS: dict.fromkeys(NODES, 0.0)}), clock), clock, 5)
    assert [value(frame, n, DNS, at(5)) for n in NODES] == [1.0, 1.0, 1.0]
    assert filled_rows(frame) is None
    assert SOURCES not in frame.attrs
    assert rules_engine().evaluate(frame) == []


def test_without_a_source_nothing_is_filled() -> None:
    clock = Clock(0)
    frame = window(extractor(ProbeStore(), None, clock), clock, 5)
    assert frame[frame["feature"] == DNS].empty
    assert filled_rows(frame) is None


def test_a_failed_query_fills_every_node_of_that_feature() -> None:
    store = ProbeStore()
    store.put(LARGE, NODES, range(10), 1.0)
    store.failing.add(DNS)
    clock = Clock(0)
    ex = extractor(store, Fixed({DNS: dict.fromkeys(NODES, 0.0), LARGE: dict.fromkeys(NODES, 0.0)}), clock)
    frame = window(ex, clock, 5)
    assert ex.errors == {f"{DNS}/node": "query"}
    assert [value(frame, n, DNS, at(5)) for n in NODES] == [0.0, 0.0, 0.0]
    assert [value(frame, n, LARGE, at(5)) for n in NODES] == [1.0, 1.0, 1.0]  # the store answered


def test_an_unreachable_store_keeps_the_fill_for_the_late_score() -> None:
    store = ProbeStore()
    store.down = True
    clock = Clock(0)
    ex = extractor(store, Fixed({DNS: dict.fromkeys(NODES, 0.0)}), clock)
    with pytest.raises(PromqlError):
        window(ex, clock, 5)
    store.down = False
    clock.now = at(8)  # the store answers again; window 5 is scored late, as of its own end
    late = ex.extract(at(5) + 5 - 3 * WINDOW, at(5) + 5)
    assert [value(late, n, DNS, at(5)) for n in NODES] == [0.0, 0.0, 0.0]
    assert filled_rows(late) is not None
    # A late extraction never asks the source again: its window is no longer the present one.
    assert [end for end, _ in ex.fallback.calls] == [at(5)]  # type: ignore[union-attr]


def test_queued_samples_replace_a_kept_fill_once_the_store_has_them() -> None:
    store = ProbeStore()
    clock = Clock(0)
    ex = extractor(store, Fixed({DNS: {"worker-1": 0.0}}), clock)
    window(ex, clock, 5)
    frame = window(ex, clock, 6)
    assert value(frame, "worker-1", DNS, at(5)) == 0.0  # kept from window 5
    assert value(frame, "worker-1", DNS, at(6)) == 0.0
    store.put(DNS, ["worker-1"], [5], 0.25)  # the sidecar's write-ahead log replays window 5
    frame = window(ex, clock, 7)
    assert value(frame, "worker-1", DNS, at(5)) == 0.25
    filled = filled_rows(frame)
    assert filled is not None
    assert sorted(filled.points[("node", "worker-1", DNS)]) == [at(6), at(7)]


def test_the_source_is_asked_for_the_window_span_once_per_window() -> None:
    clock = Clock(0)
    source = Fixed({DNS: {"worker-1": 0.0}})
    ex = extractor(ProbeStore(), source, clock)
    window(ex, clock, 5)
    window(ex, clock, 6)
    assert source.calls == [(at(5), 60.0), (at(6), 60.0)]


# ---------------------------------------------------------------- never fitted


def test_filled_rows_are_scored_but_never_fitted() -> None:
    """No detection flags anything here (holt-winters only, healthy values), so only the fill
    rule can keep the filled points out of the fit."""
    store = ProbeStore()
    store.put(LARGE, NODES, range(0, 4), 1.0)  # then the sidecars queue their samples
    clock = Clock(0)
    ex = extractor(store, Fixed({LARGE: dict.fromkeys(NODES, 1.0)}), clock)
    for i in range(4, 9):
        window(ex, clock, i)
    spy = FitSpy()
    engine = RuntimeEngine([spy], window_seconds=WINDOW)
    plan = engine.fit_plan(len(NODES))
    assert plan.step == WINDOW  # a small cluster refits at the window step, where fills are added
    history = ex.extract(
        clock.now - engine.history_seconds(), clock.now, step=plan.step, features=plan.features
    )
    filled = filled_rows(history)
    assert filled is not None
    assert len(filled) == 3 * 5
    engine.fit(history, now=clock.now, step=plan.step, force=True)
    [seen] = spy.seen
    fitted = fitted_points(seen, LARGE)
    # The store's points, but the newest kept window (3), which is scored before it is learned.
    assert fitted == {(n, at(i)) for n in NODES for i in range(0, 3)}
    assert not {(n, at(i)) for n in NODES for i in range(4, 9)} & fitted  # never a filled one
    assert engine.evaluate(window(ex, clock, 9)) == []  # filled rows still score (healthy here)


def test_a_coarse_refit_frame_never_gets_fills() -> None:
    clock = Clock(0)
    ex = extractor(ProbeStore(), Fixed({DNS: dict.fromkeys(NODES, 0.0)}), clock)
    window(ex, clock, 5)
    coarse = ex.extract(at(0), at(5) + 5, step=5 * WINDOW)
    assert coarse[coarse["feature"] == DNS].empty
    assert filled_rows(coarse) is None


# ---------------------------------------------------------------- the marker itself


def test_the_marker_survives_row_filters_and_is_never_deep_copied() -> None:
    clock = Clock(0)
    frame = window(extractor(ProbeStore(), Fixed({DNS: dict.fromkeys(NODES, 0.0)}), clock), clock, 5)
    filled = frame.attrs[SOURCES]
    assert isinstance(filled, FilledRows)
    subset = frame[frame["value"] > -1].reset_index(drop=True)
    assert subset.attrs[SOURCES] is filled
    assert copy.deepcopy(filled) is filled
    assert rows_at(frame, filled.points).tolist() == [True] * len(frame)
    assert not rows_at(frame, {("node", "worker-9", DNS): [at(5)]}).any()
    assert filled_rows(None) is None
    assert filled_rows(3.0) is None


def test_with_sources_names_every_filled_signal_and_keeps_the_rest() -> None:
    ts = iso(at(5))
    detection = Detection(
        id="d_0000000000000001",
        ts=ts,
        detector="holt-winters",
        mode="baseline",
        entity_kind="node",
        entity="worker-1",
        risk=0.7,
        contributing_signals=(
            Signal(DNS, "worker-1", -0.9, 0.5),
            Signal("cpu_saturation", "worker-1", 0.4, 0.3),
            Signal(LARGE, "worker-1", -0.9, 0.2),
        ),
        explanation="Node worker-1 is unlike its own history: ...",
    )
    filled = FilledRows(
        {("node", "worker-1", DNS): {at(5): "nodereport"}, ("node", "worker-1", LARGE): {at(5): "nodereport"}}
    )
    marked = with_sources(detection, filled)
    assert [s.source for s in marked.contributing_signals] == ["nodereport", None, "nodereport"]
    assert marked.explanation.endswith(
        " probe_dns_success and probe_large_payload_success came from the node's NodeReport: "
        "the metrics store had no sample for this window."
    )
    assert (marked.id, marked.risk) == (detection.id, detection.risk)
    other_window = FilledRows({("node", "worker-1", DNS): {at(4): "nodereport"}})
    assert with_sources(detection, other_window) is detection
    assert with_sources(detection, None) is detection
    assert "source" not in detection.to_dict()["contributing_signals"][1]
    assert np.isclose(marked.contributing_signals[0].delta, -0.9)

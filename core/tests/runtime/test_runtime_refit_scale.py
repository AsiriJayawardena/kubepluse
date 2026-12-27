"""Refits at scale (data-formats §5, "Fit history" and "Node batches"; review 2026-12-17, major 1).

- A 200-node cluster's hourly refit, against a synthetic metrics store over HTTP: no answer comes
  near the PromQL client's cap, and the memory it holds stays far below the old figure.
- A 3-node cluster refits and scores exactly as before the change (golden, recorded with the old
  code), with one query per feature and with forced node batches.
- The fit plan, coarse-step Holt-Winters models (converted for scoring every window), node batches
  in the extractor, the columnar frame, flagged points and the stop flag.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import textwrap
from typing import Any

import numpy as np
import pandas as pd
import pytest

from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import FIT_POINT_BUDGET, RuntimeEngine
from kubepulse.runtime.features import (
    BODY_BUDGET_BYTES,
    FeatureExtractor,
    build_query,
    load_catalogue,
    nodes_matcher,
)
from kubepulse.runtime.frame import Block, from_blocks, from_rows
from kubepulse.runtime.types import Interrupted
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.promql import MAX_BODY_BYTES, PromqlClient
from promqlstub import StubStore
from refitgolden import differences, load, record
from runtimesignals import STEP, T0, frame_of, node, probe, ts
from syntheticstore import SyntheticStore, node_names

from conftest import CORE_DIR

HOUR = 3600
END = T0 + 100 * HOUR  # a multiple of 480 s
BASELINE = load_catalogue().baseline_features
# The same refit measured with the code before this change (2026-12-17, HEAD 8d03f8e, Windows,
# the store in another process): with the body cap every node query failed `too_large`; with the
# cap lifted, 7,782,121 rows and the process's peak RSS rose by 1,481 MiB (82.6 to 1,563.8 MiB;
# tracemalloc peak 1,626.6 MiB). Core's memory limit is 1 GiB.
OLD_GROWTH_MIB = 1481.2

# One refit in a fresh interpreter, so its peak RSS is its own (a pytest process's high-water mark
# holds every earlier test). The statsmodels step is skipped: memory is what is measured, and 1,401
# fits would take minutes. Everything before it (extraction, masking, flags, series) is real.
REFIT = textwrap.dedent(
    """
    import gc, json, sys
    from kubepulse.runtime.cost import peak_rss_mb
    from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
    from kubepulse.runtime.detectors.rules import RulesDetector
    from kubepulse.runtime.engine import RuntimeEngine
    from kubepulse.runtime.features import FeatureExtractor
    from kubepulse.service.promql import PromqlClient

    url, end = sys.argv[1], float(sys.argv[2])
    nodes = json.loads(sys.stdin.read())
    points = []

    class StatsmodelsSkipped(HoltWintersDetector):
        def _fit_one(self, key, ts, values, fit_step=None):
            points.append(int(ts.size))
            return None, "insufficient_history"

    engine = RuntimeEngine([RulesDetector(), StatsmodelsSkipped(window_seconds=60)], window_seconds=60)
    extractor = FeatureExtractor(
        PromqlClient(url, timeout=60.0), window_seconds=60, nodes=lambda: nodes, clock=lambda: end
    )
    plan = engine.fit_plan(len(nodes))
    gc.collect()
    before = peak_rss_mb()
    history = extractor.extract(end - engine.history_seconds(), end, step=plan.step, features=plan.features)
    rows = len(history)
    fitted = engine.fit(history, now=end, step=plan.step)
    del history
    print(json.dumps({
        "step": plan.step, "rows": rows, "fitted": fitted, "errors": extractor.errors,
        "series": len(points), "points": sorted(set(points)),
        "growth_mib": peak_rss_mb() - before, "before_mib": before,
    }))
    """
)


# ---------------------------------------------------------------- 200 nodes


@pytest.mark.slow
def test_a_200_node_refit_stays_bounded_and_no_answer_nears_the_cap() -> None:
    nodes = node_names(200)
    engine = RuntimeEngine([RulesDetector(), HoltWintersDetector(window_seconds=STEP)], window_seconds=STEP)
    plan = engine.fit_plan(len(nodes))
    assert plan.step == 480  # the finest step that divides a day and keeps the history in budget
    assert plan.points <= FIT_POINT_BUDGET
    assert set(plan.features) == BASELINE | {"upgrade_window", "drain_state"}
    store = SyntheticStore(nodes, data_start=END - 80 * HOUR, seed=3)
    with StubStore(store.respond) as stub:
        result = subprocess.run(  # noqa: S603 - fixed argv, current interpreter
            [sys.executable, "-c", REFIT, stub.url, str(END)],
            input=json.dumps(nodes),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
            cwd=CORE_DIR,
        )
    assert result.returncode == 0, result.stderr[-2000:]
    got = json.loads(result.stdout.strip().splitlines()[-1])
    assert got["errors"] == {}
    # Every answer is within the extractor's budget, a quarter of the client's cap.
    assert max(store.sizes) <= BODY_BUDGET_BYTES < MAX_BODY_BYTES
    assert {step for _, _, _, step in store.queries} == {480.0}
    assert any("node=~" in expr for expr, *_ in store.queries)  # batched: one answer would be too large
    assert got["step"] == 480
    assert got["rows"] == 541 * (200 * 8 + 1)  # 72 h every 480 s; 8 node series per node, 1 cluster's
    assert got["fitted"] == ["holt-winters"]
    assert got["series"] == 200 * 7 + 1  # the baseline series
    assert got["points"] == [540]  # the newest point is scored before it is learned
    # Bounded: far below the old figure for the same refit (OOM at core's 1 GiB limit).
    assert got["growth_mib"] < 250, f"the refit grew the process by {got['growth_mib']:.0f} MiB"
    assert got["growth_mib"] < OLD_GROWTH_MIB / 6


# ---------------------------------------------------------------- small cluster: unchanged


def test_a_small_cluster_refits_and_scores_exactly_as_before() -> None:
    assert differences(json.loads(json.dumps(record())), load()) == []


def test_node_batches_give_the_same_refits_and_detections() -> None:
    golden = load()
    windows = range(180, 241)  # refits at 180 and 240, and the first fault
    got = json.loads(json.dumps(record(windows, body_budget_bytes=20_000)))
    want = {part: {k: v for k, v in golden[part].items() if int(k) in windows} for part in golden}
    assert differences(got, want) == []


def test_the_comparison_sees_a_real_change() -> None:
    want = {"alpha": 0.02, "detections": [{"id": "a", "risk": 0.8}]}
    assert differences({"alpha": 0.02004, "detections": [{"id": "a", "risk": 0.8}]}, want) == []
    assert len(differences({"alpha": 0.03, "detections": [{"id": "b", "risk": 0.7}]}, want)) == 3
    assert len(differences({"alpha": 0.02, "detections": []}, want)) == 1


# ---------------------------------------------------------------- the fit plan


@pytest.mark.parametrize(
    ("nodes", "step"),
    [(0, 60), (4, 60), (28, 60), (29, 120), (60, 180), (200, 480), (430, 900), (1000, 900)],
)
def test_the_fit_step_is_the_finest_that_keeps_the_history_in_budget(nodes: int, step: int) -> None:
    engine = RuntimeEngine([RulesDetector(), HoltWintersDetector(window_seconds=STEP)], window_seconds=STEP)
    plan = engine.fit_plan(nodes)
    assert plan.step == step
    assert plan.points == (nodes * 8 + 1) * (72 * HOUR // step + 1)
    assert plan.points <= FIT_POINT_BUDGET or step == 900


def test_fit_steps_divide_the_season_and_stop_at_15_minutes() -> None:
    assert HoltWintersDetector(window_seconds=60).fit_steps() == (
        60,
        120,
        180,
        240,
        300,
        360,
        480,
        540,
        600,
        720,
        900,
    )
    odd = HoltWintersDetector(window_seconds=60, params=HoltWintersParams(seasonal_periods=7))
    assert odd.fit_steps() == (60, 420)
    assert HoltWintersDetector(window_seconds=1800).fit_steps() == (1800,)
    rules_only = RuntimeEngine([RulesDetector()], window_seconds=STEP)
    assert rules_only.fit_plan(500).step == STEP
    assert rules_only.fit_features() == ("drain_state", "upgrade_window")


# ---------------------------------------------------------------- coarse-step models


def coarse_history(n: int, *, drop_at: int | None = None, seed: int = 1) -> dict[tuple[str, str, str], Any]:
    values = probe(n, seed=seed)
    if drop_at is not None:
        values[drop_at:] = 0.6
    return {node("w1", "probe_dns_success"): values}


def test_a_coarse_fit_still_finds_a_step_drop_within_two_windows() -> None:
    # 6 h of history fitted every 5 minutes, then scored every minute: the drop to 0.6 (which the
    # static rules cannot see) is found at the second window, as with a fit every minute.
    detector = HoltWintersDetector(window_seconds=STEP, params=HoltWintersParams(history_hours=6))
    full = frame_of(coarse_history(420, drop_at=400))
    fit_until = ts(360)
    detector.fit(full[full["ts"] < pd.Timestamp(fit_until, unit="s", tz="UTC")], seed=0, step=300)
    model = detector.models[node("w1", "probe_dns_success")]
    assert detector.fit_step == 300
    assert model.n_points == 72  # 6 h every 5 minutes; points between the grid are not used
    assert model.fit_end == ts(355)
    found = {
        i: detector.score(full[full["ts"] <= pd.Timestamp(ts(i), unit="s", tz="UTC")], None, "baseline")
        for i in range(395, 405)
    }
    assert [i for i, d in found.items() if d] == [401, 402, 403, 404]
    assert found[401][0].risk >= 0.6


def test_the_conversion_keeps_the_time_constants_and_the_metadata_the_fitted_values() -> None:
    detector = HoltWintersDetector(
        window_seconds=STEP, params=HoltWintersParams(seasonal_periods=60, history_hours=6)
    )
    n = 360
    t = np.arange(n)
    cpu = 0.3 + 0.05 * np.sin(2 * math.pi * t / 60) + np.random.default_rng(2).normal(0, 0.005, n)
    frame = frame_of({node("w1", "cpu_saturation"): cpu})
    detector.fit(frame, seed=0, step=300)
    model = detector.models[node("w1", "cpu_saturation")]
    assert model.seasonal
    assert model.fitted is not None
    alpha_fit, _, gamma_fit, periods_fit = model.fitted
    assert periods_fit == 12  # one hour every 5 minutes
    assert model.state.season.size == 60  # scored every minute
    assert 1 - model.alpha == pytest.approx((1 - alpha_fit) ** (1 / 5))  # the same decay per hour
    assert model.gamma == gamma_fit  # each phase is still updated once per season
    metadata = detector.metadata()
    assert metadata["fit_step_seconds"] == 300
    (series,) = metadata["series"]
    assert series["seasonal_periods"] == 12
    assert series["alpha"] == pytest.approx(alpha_fit, rel=1e-9)


def test_at_the_window_step_nothing_is_converted() -> None:
    detector = HoltWintersDetector(window_seconds=STEP)
    detector.fit(frame_of(coarse_history(200)), seed=0)
    model = detector.models[node("w1", "probe_dns_success")]
    assert model.fitted is None
    assert detector.metadata()["fit_step_seconds"] == STEP


def test_a_fit_step_must_be_a_multiple_of_the_window() -> None:
    with pytest.raises(ValueError, match="multiple"):
        HoltWintersDetector(window_seconds=STEP).fit(frame_of(coarse_history(10)), seed=0, step=90)


# ---------------------------------------------------------------- the extractor


FAST = RetryPolicy(attempts=2, base_seconds=0.001, max_seconds=0.002)


def test_node_batches_name_every_node_once_with_escaped_regexes() -> None:
    nodes = ["a.x", "b.x", "c-1.x", "d+e"]
    store = SyntheticStore(nodes, data_start=T0)
    extractor = FeatureExtractor(
        store,
        window_seconds=STEP,
        nodes=lambda: nodes,
        body_budget_bytes=2 * (256 + 48 * 61),
        clock=lambda: 0.0,
    )
    frame = extractor.extract(T0, T0 + HOUR, features=["probe_dns_success"])
    exprs = [expr for expr, *_ in store.queries]
    assert exprs == [
        "avg by (node) (avg_over_time("
        'kubepulse_probe_success_ratio{probe="dns",node=~"a\\\\.x|b\\\\.x"}[60s]))',
        "avg by (node) (avg_over_time("
        'kubepulse_probe_success_ratio{probe="dns",node=~"c-1\\\\.x|d\\\\+e"}[60s]))',
    ]
    assert sorted(set(frame["entity"])) == sorted(nodes)
    assert len(frame) == 4 * 61
    assert nodes_matcher(["n.1"]) == 'node=~"n\\\\.1"'


def test_a_failing_batch_leaves_its_whole_feature_out() -> None:
    nodes = node_names(6)
    store = SyntheticStore(nodes, data_start=T0)
    dns_requests = {"n": 0}

    def second_dns_batch_fails(path: str, params: dict[str, str]) -> Any:
        if 'probe="dns"' in params["query"]:
            dns_requests["n"] += 1
            if dns_requests["n"] == 2:
                return 400, b'{"status":"error"}', 0.0
        return store.respond(path, params)

    with StubStore(second_dns_batch_fails) as stub:
        client = PromqlClient(stub.url, timeout=5.0, retry=FAST, sleep=lambda _: None)
        extractor = FeatureExtractor(
            client,
            window_seconds=STEP,
            nodes=lambda: nodes,
            body_budget_bytes=3 * (256 + 48 * 61),  # 3 nodes per batch
            clock=lambda: 0.0,
        )
        frame = extractor.extract(T0, T0 + HOUR, features=["probe_dns_success", "probe_cross_node_success"])
    assert dns_requests["n"] == 2
    assert extractor.errors == {"probe_dns_success/node": "query"}
    assert set(frame["feature"]) == {"probe_cross_node_success"}  # no half-feature
    assert set(frame["entity"]) == set(nodes)


def test_a_coarse_extraction_queries_at_its_step_and_takes_no_provider_sample() -> None:
    store = SyntheticStore(["w1"], data_start=T0)
    samples: list[float] = []

    def provider(now: float) -> dict[str, float]:
        samples.append(now)
        return {"w1": 0.0}

    extractor = FeatureExtractor(
        store, window_seconds=STEP, providers={"drain_state": provider}, clock=lambda: T0 + 2 * HOUR
    )
    frame = extractor.extract(T0, T0 + 2 * HOUR, step=600, features=["cpu_saturation", "drain_state"])
    assert {step for *_, step in store.queries} == {600.0}
    assert set(frame["feature"]) == {"cpu_saturation"}
    assert len(frame) == 13
    assert samples == []  # only an extraction at the window step samples the present
    extractor.extract(T0 + HOUR, T0 + 2 * HOUR, features=["drain_state"])
    assert samples == [T0 + 2 * HOUR]


def test_a_stop_flag_ends_an_extraction_between_queries() -> None:
    store = SyntheticStore(node_names(3), data_start=T0)
    extractor = FeatureExtractor(store, window_seconds=STEP, clock=lambda: 0.0)
    asked = {"n": 0}

    def stop() -> bool:
        asked["n"] += 1
        return asked["n"] > 2

    with pytest.raises(Interrupted):
        extractor.extract(T0, T0 + HOUR, stop=stop)
    assert len(store.queries) == 2


def test_blocks_build_the_same_frame_as_rows() -> None:
    rng = np.random.default_rng(5)
    blocks, rows = [], []
    for kind, entity, feature in [
        ("node", "b", "x"),
        ("node", "a", "y"),
        ("cluster", "cluster", "x"),
        ("node", "a", "y"),
    ]:
        times = T0 + 60.0 * rng.choice(20, size=8, replace=False)
        values = rng.normal(size=8)
        values[2] = np.nan
        blocks.append(Block(kind, entity, feature, times, values))
        rows.extend((float(t), kind, entity, feature, float(v)) for t, v in zip(times, values, strict=True))
    built = from_blocks(blocks)
    pd.testing.assert_frame_equal(built, from_rows(rows))
    assert built.attrs["kubepulse.normalized"] is True
    assert from_blocks([]).empty


def test_build_query_takes_a_batch_matcher() -> None:
    feature = load_catalogue().get("node_ready")
    assert build_query(feature, "node", window_seconds=60, matcher=nodes_matcher(["w1", "w2"])) == (
        "max by (node) (last_over_time("
        'kube_node_status_condition{condition="Ready",status="true",node=~"w1|w2"}[60s]))'
    )


# ---------------------------------------------------------------- flags and the stop flag in fits


def test_flagged_points_mark_the_next_point_on_a_coarse_grid() -> None:
    key = node("w1", "cpu_saturation")
    values = 0.3 + np.random.default_rng(4).normal(0, 0.005, 400)
    engine = RuntimeEngine([HoltWintersDetector(window_seconds=STEP)], window_seconds=STEP)
    engine._flag("node", "2025-12-15T13:02:00Z", [("w1", "cpu_saturation")])  # windows 182 and 181
    frame = frame_of({key: values})
    drop = engine._flag_drop(frame, ts(399), 300)
    dropped = sorted(int((t - T0) // 60) for t in frame["ts"][drop].map(pd.Timestamp.timestamp))
    assert dropped == [185]  # 13:05, the first 5-minute point at or after both
    at_window = engine._flag_drop(frame, ts(399), STEP)
    assert sorted(int((t - T0) // 60) for t in frame["ts"][at_window].map(pd.Timestamp.timestamp)) == [
        181,
        182,
    ]


def test_restored_flags_keep_a_restarted_engine_off_the_flagged_fault() -> None:
    from runtimesignals import engine as make_engine
    from runtimesignals import replay

    key = node("w1", "cpu_saturation")
    values = 0.3 + np.random.default_rng(4).normal(0, 0.005, 400)
    values[250:] = 0.9  # a lasting fault
    full = frame_of({key: values})
    first = make_engine(refit_minutes=60)
    found = replay(first, full, range(180, 300))
    stored = [d.to_dict() for window in found.values() for d in window]
    assert stored
    # A restart (or a new leader): a fresh engine, the stored detections, then its first fit.
    second = make_engine(refit_minutes=60)
    assert second.restore_flags(stored, ts(300)) == sum(1 for d in stored if d["risk"] >= 0.6)
    assert second.flagged_points() == first.flagged_points()
    second.fit(full[full["ts"] <= pd.Timestamp(ts(300), unit="s", tz="UTC")], now=ts(300))
    model = second.detectors[1].models[key]  # type: ignore[attr-defined]
    assert model.fit_end == ts(249)  # the flagged fault never reached the fit
    assert model.state.level == pytest.approx(0.3, abs=0.05)
    without = make_engine(refit_minutes=60)
    without.fit(full[full["ts"] <= pd.Timestamp(ts(300), unit="s", tz="UTC")], now=ts(300))
    assert without.detectors[1].models[key].fit_end == ts(299)  # type: ignore[attr-defined]
    assert second.restore_flags([{"risk": "x"}, {"ts": "bad"}], ts(300)) == 0  # malformed: skipped


def test_a_stop_flag_interrupts_a_fit_between_series_and_keeps_the_models() -> None:
    engine = RuntimeEngine([HoltWintersDetector(window_seconds=STEP)], window_seconds=STEP)
    frame = frame_of({node(f"w{i}", "probe_dns_success"): probe(200, seed=i) for i in range(4)})
    engine.fit(frame, now=ts(199))
    detector = engine.detectors[0]
    assert isinstance(detector, HoltWintersDetector)
    before = dict(detector.models)
    asked = {"n": 0}

    def stop() -> bool:
        asked["n"] += 1
        return asked["n"] > 3  # the engine's check, then two series

    with pytest.raises(Interrupted):
        engine.fit(frame, now=ts(199 + 60), stop=stop)
    assert asked["n"] == 4
    assert detector.models.keys() == before.keys()
    assert all(detector.models[k] is before[k] for k in before)  # the previous models stay
    assert engine.refit_due(ts(199 + 60))  # still due: the next term refits
    assert engine.fit(frame, now=ts(199 + 60)) == ["holt-winters"]
    assert all(detector.models[k] is not before[k] for k in before)


def test_coarse_fits_widen_the_drain_grace_by_the_step() -> None:
    # A drain from window 300 to just before 310, its mask input sampled every 5 minutes (as a
    # coarse refit reads it: 1 at 300 and 305, 0 at 310), and restarts whose rate rows spill the
    # usual 2 minutes past the drain's real end (through 311).
    n = 360
    window = np.full(n, np.nan)
    window[::5] = 0.0
    window[300] = window[305] = 1.0
    churn = np.zeros(n)
    churn[300:312] = 4.0
    frame = frame_of({node("w2", "pod_restart_rate"): churn, node("w2", "upgrade_window"): window})

    def churn_left(step: int) -> list[int]:
        seen: list[Any] = []

        class Spy(HoltWintersDetector):
            def fit(self, history: Any, **kwargs: Any) -> None:
                seen.append(history)

        RuntimeEngine([Spy(window_seconds=STEP)], window_seconds=STEP).fit(frame, now=ts(n - 1), step=step)
        kept = seen[0]
        rows = kept[(kept["feature"] == "pod_restart_rate") & (kept["value"] > 0)]
        return sorted(int((t - T0) // STEP) for t in rows["ts"].map(pd.Timestamp.timestamp))

    # At the 5-minute step the grace is 120 s + (300 - 60) s: the grid point at 310 is masked.
    assert [i for i in churn_left(300) if i % 5 == 0] == []
    # The window-step grace alone (120 s after the sample at 305) would have let it in.
    assert 310 in churn_left(STEP)

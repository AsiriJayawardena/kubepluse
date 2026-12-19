"""The `isolation-forest` detector on synthetic signals (detector-plugin skill, "Tests").

Every node carries the seven `baseline: true` features with seeded noise around its own level (0.7
noise floors), so each feature leaves its dead zone now and then in clean history, as busy nodes do.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import numpy as np
import pytest

from kubepulse.runtime.detectors.isolation_forest import (
    IsolationForestDetector,
    IsolationForestParams,
)
from kubepulse.runtime.detectors.params import ParamError
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import load_catalogue
from kubepulse.runtime.types import Detection, RolloutContext
from rolloutsignals import context, upgrade
from runtimesignals import STEP, Array, Key, between, frame_of, node, noise, ts

CATALOGUE = load_catalogue()
LEVELS: Mapping[str, float] = {
    "pod_restart_rate": 0.5,
    "pending_pods": 2.0,
    "probe_cross_node_success": 0.9,
    "probe_dns_success": 0.9,
    "probe_large_payload_success": 0.9,
    "cpu_saturation": 0.3,
    "memory_pressure": 0.5,
}
NODES = ("n1", "n2", "n3")
FAST = IsolationForestParams(history_hours=6, min_history_minutes=120)


def floor(feature: str) -> float:
    return CATALOGUE.noise_floor(feature)


def busy_cluster(n: int, *, nodes: Sequence[str] = NODES, seed: int = 0) -> dict[Key, Array]:
    series: dict[Key, Array] = {}
    for i, name in enumerate(nodes):
        for j, (feature, level) in enumerate(LEVELS.items()):
            series[node(name, feature)] = level + noise(n, 0.7 * floor(feature), seed + 100 * i + j)
    return series


def engine(
    *, params: IsolationForestParams = FAST, seed: int = 0
) -> tuple[RuntimeEngine, IsolationForestDetector]:
    detector = IsolationForestDetector(window_seconds=STEP, params=params)
    return RuntimeEngine([detector], window_seconds=STEP, seed=seed), detector


def drive(
    eng: RuntimeEngine,
    series: Mapping[Key, Array],
    indices: Iterable[int],
    ctx: RolloutContext | None = None,
) -> dict[int, list[Detection]]:
    """The leader loop: refit when due, then evaluate the lookback frame (with the context)."""
    full = frame_of(series)
    out = {}
    for i in indices:
        now = ts(i)
        if eng.refit_due(now):
            eng.fit(between(full, now - eng.history_seconds(), now), now=now, ctx=ctx)
        out[i] = eng.evaluate(between(full, now - eng.lookback_seconds(ctx, now), now), ctx)
    return out


def flat(found: Mapping[int, list[Detection]]) -> list[Detection]:
    return [d for ds in found.values() for d in ds]


def first(found: Mapping[int, list[Detection]], *, min_risk: float = 0.0) -> int | None:
    hits = [i for i, ds in found.items() if any(d.risk >= min_risk for d in ds)]
    return min(hits) if hits else None


# ---------------------------------------------------------------- baseline mode


def test_two_features_moving_together_are_detected_within_two_windows() -> None:
    """Restarts and pending pods jump together on n2. The forest reports it two windows after the
    jump (risk 0.49 here). Two features rarely reach `investigate` on their own: the isolation score
    saturates near the most unusual clean vector (0.2 to 0.75 over five seeds while building this)."""
    series = busy_cluster(480)
    series[node("n2", "pod_restart_rate")][400:] += 5 * floor("pod_restart_rate")
    series[node("n2", "pending_pods")][400:] += 5 * floor("pending_pods")
    eng, _ = engine()
    found = drive(eng, series, range(390, 420))
    assert first(found) == 401  # the two windows of a sustained score: 400 and 401
    for i in range(401, 420):
        (detection,) = found[i]
        assert (detection.detector, detection.mode, detection.entity_kind, detection.entity) == (
            "isolation-forest",
            "baseline",
            "node",
            "n2",
        )
        assert detection.risk >= 0.3
        top = {s.feature for s in detection.contributing_signals[:2]}
        assert top == {"pod_restart_rate", "pending_pods"}
        assert all(s.delta > 0 for s in detection.contributing_signals if s.feature in top)
        assert detection.rollout_id is None
    assert "is unlike its own history" in found[401][0].explanation
    assert "pending_pods rose to" in found[401][0].explanation


def test_three_features_moving_together_reach_investigate_within_two_windows() -> None:
    series = busy_cluster(480)
    series[node("n2", "pod_restart_rate")][400:] += 5 * floor("pod_restart_rate")
    series[node("n2", "pending_pods")][400:] += 5 * floor("pending_pods")
    series[node("n2", "probe_dns_success")][400:] -= 5 * floor("probe_dns_success")
    eng, _ = engine()
    found = drive(eng, series, range(390, 420))
    assert first(found) == first(found, min_risk=0.6) == 401
    detection = found[405][0]
    assert detection.risk >= 0.8
    assert {s.feature for s in detection.contributing_signals} == {
        "pod_restart_rate",
        "pending_pods",
        "probe_dns_success",
    }
    assert "more isolated than any clean-history vector" in detection.explanation


def test_a_one_window_spike_scores_nothing() -> None:
    series = busy_cluster(480)
    for feature in ("pod_restart_rate", "pending_pods"):
        series[node("n2", feature)][400] += 8 * floor(feature)
    eng, _ = engine()
    assert flat(drive(eng, series, range(395, 410))) == []


def test_seasonal_noise_stays_below_investigate() -> None:
    """A daily-like cycle (period 120 windows) on CPU and memory together, fitted on three seasons
    and scored through two more: never `investigate`."""
    n = 620
    series = busy_cluster(n, seed=11)
    cycle = np.sin(2 * math.pi * np.arange(n) / 120)
    for i, name in enumerate(NODES):
        series[node(name, "cpu_saturation")] += 3 * floor("cpu_saturation") * np.roll(cycle, 7 * i)
        series[node(name, "memory_pressure")] += 2 * floor("memory_pressure") * np.roll(cycle, 7 * i + 3)
        series[node(name, "pending_pods")] += np.clip(2 * np.roll(cycle, 5 * i), 0, None)
    eng, _ = engine()
    found = drive(eng, series, range(380, 620))
    assert max((d.risk for d in flat(found)), default=0.0) < 0.6


def test_churn_during_a_drain_is_masked() -> None:
    """n1 drains (drain_state 1) at windows 400-409; restarts and pending pods jump on every node
    while it does. The engine's drain mask drops the churn, the steady forest scores the rest."""
    n = 440
    series = busy_cluster(n, seed=3)
    drain = np.zeros(n)
    drain[400:410] = 1.0
    series[node("n1", "drain_state")] = drain
    for name in NODES:
        series[node(name, "pod_restart_rate")][400:412] += 6 * floor("pod_restart_rate")
        series[node(name, "pending_pods")][400:412] += 6 * floor("pending_pods")
    eng, detector = engine()
    assert flat(drive(eng, series, range(395, 430))) == []
    # The same frame without the mask: the churn is an anomaly on every node.
    unmasked = detector.score(between(frame_of(series), ts(403) - 30 * STEP, ts(403)), None, "baseline")
    assert {d.entity for d in unmasked} == set(NODES)


def test_the_steady_vector_still_scores_while_churn_is_masked() -> None:
    n = 440
    series = busy_cluster(n, seed=5)
    drain = np.zeros(n)
    drain[400:420] = 1.0
    series[node("n3", "drain_state")] = drain
    series[node("n1", "cpu_saturation")][405:] += 6 * floor("cpu_saturation")
    series[node("n1", "memory_pressure")][405:] += 6 * floor("memory_pressure")
    eng, _ = engine()
    found = drive(eng, series, range(400, 415))
    assert first(found) == 406
    assert "steady vector" in found[408][0].explanation
    assert {s.feature for s in found[408][0].contributing_signals[:2]} == {
        "cpu_saturation",
        "memory_pressure",
    }


def test_too_little_history_gives_no_score() -> None:
    series = busy_cluster(200)
    for feature in ("pod_restart_rate", "pending_pods"):
        series[node("n2", feature)][100:] += 8 * floor(feature)
    eng, detector = engine()
    found = drive(eng, series, range(60, 110))  # 60 windows of history < min_history_minutes 120
    assert detector.forests == {}
    assert flat(found) == []


def test_a_node_with_too_little_history_is_left_out() -> None:
    n = 480
    series = busy_cluster(n, nodes=(*NODES, "late"), seed=9)
    for feature in LEVELS:
        series[node("late", feature)][:360] = np.nan  # joined 40 windows before the fit
        series[node("late", feature)][420:] += 8 * floor(feature)
    eng, detector = engine()
    found = drive(eng, series, range(400, 430))
    assert detector.skipped == {"late": "insufficient_history"}
    assert all(d.entity != "late" for d in flat(found))


def test_scores_are_deterministic_with_a_seed() -> None:
    series = busy_cluster(480, seed=2)
    for feature in ("pod_restart_rate", "pending_pods"):
        series[node("n3", feature)][400:] += 5 * floor(feature)
    runs = []
    for _ in range(2):
        eng, detector = engine(seed=3)
        found = drive(eng, series, range(395, 410))
        runs.append(([d.to_dict() for d in flat(found)], detector.metadata()["forests"]))
    assert runs[0] == runs[1]
    assert runs[0][0]  # something was found
    _, other = engine(seed=4)
    other.fit(between(frame_of(series), ts(394) - other.history_seconds, ts(394)), seed=4)
    assert other.metadata()["forests"] != runs[0][1]  # the seed reaches the forest


def test_cost_and_metadata_are_reported(tmp_path: Path) -> None:
    series = busy_cluster(420)
    full = frame_of(series)
    detector = IsolationForestDetector(window_seconds=STEP, params=FAST, data_dir=tmp_path, cluster="kind")
    history = between(full, ts(399) - 6 * 3600, ts(399))
    history.attrs["run_ids"] = ["control-1", "control-2"]
    detector.fit(history, seed=7)
    for i in (400, 401, 402):
        detector.score(between(full, ts(i) - 10 * STEP, ts(i)), None, "baseline")
    cost = detector.cost()
    assert (cost.fits, cost.windows) == (1, 3)
    assert cost.latency_ms > 0
    assert cost.fit_latency_ms > 0
    assert cost.cpu_seconds >= 0
    assert cost.fit_cpu_seconds >= 0
    assert cost.peak_rss_mb is None or cost.peak_rss_mb > 0
    document = json.loads((tmp_path / "models" / "isolation-forest" / "kind" / "metadata.json").read_text())
    assert document["format"] == "kubepulse-isolation-forest-metadata/v1"
    assert document["seed"] == 7
    assert document["fit_runs"] == ["control-1", "control-2"]
    assert set(document["versions"]) == {"scikit-learn", "numpy"}
    assert [f["name"] for f in document["forests"]] == ["full", "steady"]
    full_forest = document["forests"][0]
    assert full_forest["status"] == "fitted"
    assert full_forest["nodes"] == list(NODES)
    assert full_forest["top"] > full_forest["threshold"] > full_forest["median_score"]
    assert "pod_restart_rate" not in document["forests"][1]["features"]  # steady: no churn features
    assert len(document["baselines"]) == len(NODES) * len(LEVELS)


def test_a_stale_model_scores_nothing() -> None:
    series = busy_cluster(420)
    full = frame_of(series)
    detector = IsolationForestDetector(window_seconds=STEP, params=FAST)
    detector.fit(between(full, ts(100) - 6 * 3600, ts(100)), seed=0)
    for feature in ("pod_restart_rate", "pending_pods"):
        series[node("n1", feature)][:] += 8 * floor(feature)
    later = frame_of(series)
    assert detector.score(between(later, ts(410) - 5 * STEP, ts(410)), None, "baseline") == []


def test_a_cluster_whose_vectors_never_leave_the_dead_zone_has_a_constant_forest() -> None:
    quiet = {node(name, f): np.full(300, level) for name in NODES for f, level in LEVELS.items()}
    detector = IsolationForestDetector(window_seconds=STEP, params=FAST)
    detector.fit(frame_of(quiet), seed=0)
    assert {name: f.status for name, f in detector.forests.items()} == {
        "full": "constant",
        "steady": "constant",
    }
    quiet[node("n1", "pod_restart_rate")][-2:] = 5.0
    quiet[node("n1", "pending_pods")][-2:] = 9.0
    assert detector.score(frame_of(quiet), None, "baseline") == []  # documented limit: rules and HW


# ---------------------------------------------------------------- cohort mode

ROLLOUT_NODES = ("cp-1", "w1", "w2", "w3")
PROBES = ("probe_large_payload_success", "probe_dns_success", "probe_cross_node_success")


def test_one_bad_node_in_the_upgraded_cohort_is_named() -> None:
    """S4 shape: w2's probes degrade after its upgrade; w1 (also upgraded) is fine."""
    series = busy_cluster(520, nodes=ROLLOUT_NODES, seed=21)
    for feature in PROBES:
        series[node("w2", feature)][425:] -= 6 * floor(feature)
    steps = upgrade("w1", 410) + upgrade("w2", 420)
    ctx = context(steps, upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=405)
    eng, _ = engine()
    found = drive(eng, series, range(400, 450), ctx)
    cohort = {
        i: [d for d in ds if d.mode == "cohort" and d.detector == "isolation-forest"]
        for i, ds in found.items()
    }
    assert {d.entity for d in flat(cohort)} == {"w2"}
    detection = cohort[445][0]
    assert detection.risk >= 0.6
    assert detection.rollout_id == "r_test"
    assert detection.step_id == "s_node_upgrade_w2_421"
    assert {s.feature for s in detection.contributing_signals} == set(PROBES)
    assert "pending cohort" in detection.explanation


def test_a_cluster_wide_break_at_step_one_is_not_a_cohort_story() -> None:
    """The S1 lesson: every node's probes break at step 1. Isolation Forest's cohort mode must not
    say the upgraded cohort is bad: the pending cohort is just as unusual."""
    series = busy_cluster(520, nodes=ROLLOUT_NODES, seed=22)
    for name in ROLLOUT_NODES:
        for feature in PROBES:
            series[node(name, feature)][411:] -= 6 * floor(feature)
    ctx = context(upgrade("w1", 410), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=410)
    eng, _ = engine()
    found = drive(eng, series, range(405, 450), ctx)
    assert [d for d in flat(found) if d.mode == "cohort" and d.detector == "isolation-forest"] == []
    baseline = [d for d in flat(found) if d.mode == "baseline"]
    assert {d.entity for d in baseline} == set(ROLLOUT_NODES)  # each node is still unlike its history


def test_a_cpu_shift_on_an_upgraded_node_is_not_a_rollout_risk() -> None:
    """Drains move pods between nodes: an upgraded node that runs hotter afterwards is not named."""
    series = busy_cluster(520, nodes=ROLLOUT_NODES, seed=23)
    series[node("w1", "cpu_saturation")][416:] += 6 * floor("cpu_saturation")
    series[node("w1", "memory_pressure")][416:] += 6 * floor("memory_pressure")
    ctx = context(upgrade("w1", 410), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=410)
    eng, _ = engine()
    found = drive(eng, series, range(405, 440), ctx)
    assert [d for d in flat(found) if d.mode == "cohort" and d.detector == "isolation-forest"] == []


def test_cohort_mode_needs_a_context() -> None:
    detector = IsolationForestDetector(window_seconds=STEP, params=FAST)
    assert detector.score(frame_of(busy_cluster(10)), None, "cohort") == []
    with pytest.raises(ValueError, match="does not support mode step"):
        detector.score(frame_of(busy_cluster(10)), None, "step")


# ---------------------------------------------------------------- params and schedule


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"contamination": 0}, "contamination must be above 0"),
        ({"contamination": 0.6}, "contamination must be at most 0.5"),
        ({"contamination": True}, "contamination must be a number"),
        ({"contamination": "0.01"}, "contamination must be a number"),
        ({"n_estimators": 5}, "n_estimators must be at least 10"),
        ({"max_samples": 2.5}, "max_samples must be an integer"),
        ({"deadzone_sigmas": -1}, "deadzone_sigmas must be at least 0"),
        ({"history_hours": 1, "min_history_minutes": 120}, "must cover min_history_minutes"),
        ({"trees": 10}, "has no param trees"),
    ],
)
def test_bad_params_are_refused(params: dict[str, object], message: str) -> None:
    with pytest.raises(ParamError, match=message):
        IsolationForestParams.from_mapping(params)


def test_params_from_the_configuration() -> None:
    built = IsolationForestParams.from_mapping(
        {"contamination": 0.02, "n_estimators": 50, "refit_minutes": 30}
    )
    assert (built.contamination, built.n_estimators, built.refit_minutes) == (0.02, 50, 30)
    assert IsolationForestParams.from_mapping({"contamination": 1 / 4}).contamination == 0.25


def test_schedule_and_fit_steps() -> None:
    detector = IsolationForestDetector(window_seconds=60)
    assert (detector.refit_seconds, detector.history_seconds) == (3600, 72 * 3600)
    assert detector.fit_features == CATALOGUE.baseline_features
    assert detector.fit_steps()[0] == 60
    assert detector.fit_steps()[-1] == 900
    assert all(s % 60 == 0 for s in detector.fit_steps())
    with pytest.raises(ValueError, match="multiple of the window"):
        detector.fit(frame_of(busy_cluster(10)), seed=0, step=90)


def test_a_coarse_fit_step_still_finds_the_anomaly() -> None:
    series = busy_cluster(1500, seed=13)
    for feature in ("pod_restart_rate", "pending_pods"):
        series[node("n1", feature)][1400:] += 5 * floor(feature)
    full = frame_of(series)
    detector = IsolationForestDetector(window_seconds=STEP, params=IsolationForestParams(history_hours=24))
    detector.fit(between(full, ts(1399) - 24 * 3600, ts(1399)), seed=0, step=300)
    assert detector.metadata()["fit_step_seconds"] == 300
    assert detector.forests["full"].rows <= 3 * (1400 // 5 + 1)
    found = detector.score(between(full, ts(1401) - 5 * STEP, ts(1401)), None, "baseline")
    assert [d.entity for d in found] == ["n1"]

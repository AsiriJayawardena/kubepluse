"""A deviation in a feature's good direction is never risk (data-formats §5, "Bad direction").

For every detector and mode that scores deviations: a rise in a success feature (probes) raises
nothing and a drop still detects within 2 windows; a rise in a saturation feature (CPU, memory,
restarts, pending pods) detects and a drop raises nothing. Also the live case from kind
(2026-12-20): a node's DNS success climbing from about 0.78 to 1.0 raised `holt-winters` at risk
0.64 and opened a node incident; replayed here through every detector, it raises nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

import numpy as np
import pytest

from kubepulse.runtime.detectors.did import DidDetector
from kubepulse.runtime.detectors.forecaster import ForecasterDetector, ForecasterParams
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
from kubepulse.runtime.detectors.isolation_forest import IsolationForestDetector, IsolationForestParams
from kubepulse.runtime.detectors.mean_shift import MeanShiftDetector
from kubepulse.runtime.detectors.rules import RULES, RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import load_catalogue
from kubepulse.runtime.risk import sustained_bad
from kubepulse.runtime.types import Detection, RolloutContext
from rolloutsignals import (
    CLUSTER_PENDING,
    NODES,
    context,
    healthy_cluster,
    of_mode,
    run,
    upgrade,
)
from runtimesignals import (
    STEP,
    Array,
    FakeForecaster,
    Key,
    between,
    engine,
    frame_of,
    node,
    noise,
    replay,
    ts,
)

CATALOGUE = load_catalogue()
DNS: Key = node("w2", "probe_dns_success")
CPU: Key = node("w2", "cpu_saturation")
PROBES = ("probe_cross_node_success", "probe_dns_success", "probe_large_payload_success")
IF_PARAMS = IsolationForestParams(history_hours=6, min_history_minutes=120)
FC_PARAMS = ForecasterParams(context_windows=64, min_history_minutes=30)


def flaky_dns(n: int, *, seed: int, change: int | None = None) -> Array:
    """The kind node's DNS probe before 2026-12-20: most windows have one failed round in four
    (0.75), some none (1.0), some two (0.5). The window mean averages about 0.78. The two windows
    before `change` are 0.75, so a chance pair of 0.5 windows cannot fire just before it."""
    values = np.random.default_rng(seed).choice([0.5, 0.75, 1.0], size=n, p=[0.1, 0.75, 0.15])
    if change is not None:
        values[change - 2 : change] = 0.75
    return values


def detections_of(found: Mapping[int, list[Detection]], detector: str) -> dict[int, list[Detection]]:
    return {i: [d for d in ds if d.detector == detector] for i, ds in found.items()}


def first(found: Mapping[int, list[Detection]], *, min_risk: float = 0.3) -> int | None:
    hits = [i for i, ds in found.items() if any(d.risk >= min_risk for d in ds)]
    return min(hits) if hits else None


def flat(found: Mapping[int, list[Detection]]) -> list[Detection]:
    return [d for ds in found.values() for d in ds]


# ---------------------------------------------------------------- the catalogue and the helper


def test_every_signal_feature_has_the_documented_bad_direction() -> None:
    """data-formats §5, "Bad direction" (the table)."""
    assert {f.name: f.bad_direction for f in CATALOGUE.features if f.role == "signal"} == {
        "node_ready": "low",
        "pod_restart_rate": "high",
        "container_restarts_max": "high",
        "oom_kills_rate": "high",
        "pending_pods": "high",
        "probe_cross_node_success": "low",
        "probe_dns_success": "low",
        "probe_large_payload_success": "low",
        "cpu_saturation": "high",
        "memory_pressure": "high",
        "agent_silent": "high",
    }
    assert all(f.bad_direction is None for f in CATALOGUE.features if f.role == "mask")
    assert {CATALOGUE.bad_direction(f) for f in CATALOGUE.rollout_features} <= {"low", "high"}
    with pytest.raises(ValueError, match="mask feature"):
        CATALOGUE.bad_direction("drain_state")


def test_bad_moves_and_their_words() -> None:
    assert CATALOGUE.is_bad("probe_dns_success", -0.2)
    assert not CATALOGUE.is_bad("probe_dns_success", 0.2)
    assert CATALOGUE.is_bad("cpu_saturation", 0.2)
    assert not CATALOGUE.is_bad("cpu_saturation", -0.2)
    assert not CATALOGUE.is_bad("cpu_saturation", 0.0)
    assert (CATALOGUE.bad_sign("node_ready"), CATALOGUE.bad_sign("agent_silent")) == (-1.0, 1.0)
    assert CATALOGUE.bad_note("probe_dns_success") == "falling is bad"
    assert CATALOGUE.bad_note("pending_pods") == "rising is bad"


@pytest.mark.parametrize(
    ("z_previous", "z_last", "direction", "expected"),
    [
        (-5.0, -6.0, "low", 5.0),
        (5.0, 6.0, "low", 0.0),  # a rise of a success feature: never risk
        (5.0, 6.0, "high", 5.0),
        (-5.0, -6.0, "high", 0.0),  # a fall of a saturation feature: never risk
        (-5.0, -6.0, "both", 5.0),
        (5.0, 6.0, "both", 5.0),
        (-5.0, 6.0, "both", 0.0),  # two windows on opposite sides are not sustained
        (-5.0, 6.0, "low", 0.0),
        (0.0, -6.0, "low", 0.0),
    ],
)
def test_sustained_deviation_counts_only_in_the_bad_direction(
    z_previous: float, z_last: float, direction: str, expected: float
) -> None:
    assert sustained_bad(z_previous, z_last, direction) == expected


def test_every_rule_fires_on_its_features_bad_side() -> None:
    for rule in RULES:
        assert CATALOGUE.bad_direction(rule.feature) == ("low" if rule.op == "<" else "high"), rule
        good = rule.threshold + (1.0 if rule.op == "<" else -1.0)
        assert rule.past(good) is None, rule  # a value on the good side never fires


# ---------------------------------------------------------------- holt-winters


def holt_winters_run(series: Mapping[Key, Array], indices: Iterable[int]) -> dict[int, list[Detection]]:
    found = replay(engine(), frame_of(series), indices)
    return detections_of(found, "holt-winters")


def test_holt_winters_a_success_feature_rising_raises_nothing_and_falling_detects() -> None:
    rise = flaky_dns(260, seed=1, change=200)
    rise[200:] = 1.0
    assert flat(holt_winters_run({DNS: rise}, range(200, 240))) == []
    drop = flaky_dns(260, seed=1, change=200)
    drop[200:] = 0.5  # at the static threshold, so the rules stay quiet: only the model sees it
    found = holt_winters_run({DNS: drop}, range(200, 240))
    assert first(found, min_risk=0.6) == 201  # the two windows of a sustained score: 200 and 201
    explanation = found[201][0].explanation
    assert "probe_dns_success fell to 0.5" in explanation
    assert "falling is bad" in explanation
    assert found[201][0].contributing_signals[0].delta < 0


def test_holt_winters_a_saturation_feature_rising_detects_and_falling_raises_nothing() -> None:
    rise = 0.3 + noise(260, 0.01, 2)
    rise[200:] += 0.3
    found = holt_winters_run({CPU: rise}, range(200, 240))
    assert first(found, min_risk=0.6) == 201
    explanation = found[201][0].explanation
    assert "cpu_saturation rose to" in explanation
    assert "rising is bad" in explanation
    drop = 0.3 + noise(260, 0.01, 2)
    drop[200:] -= 0.25
    assert flat(holt_winters_run({CPU: drop}, range(200, 240))) == []


# ---------------------------------------------------------------- chronos and toto (fake backend)


def forecaster_run(series: Mapping[Key, Array], indices: Iterable[int]) -> dict[int, list[Detection]]:
    det = ForecasterDetector("chronos", window_seconds=STEP, loader=FakeForecaster, params=FC_PARAMS)
    full = frame_of(series)
    return {
        i: det.score(between(full, ts(i) - det.context_seconds, ts(i)), None, "baseline") for i in indices
    }


def test_forecasters_a_success_feature_rising_raises_nothing_and_falling_detects() -> None:
    rise = flaky_dns(200, seed=3, change=150)
    rise[150:] = 1.0
    assert flat(forecaster_run({DNS: rise}, range(150, 170))) == []
    drop = flaky_dns(200, seed=3, change=150)
    drop[150:] = 0.4
    found = forecaster_run({DNS: drop}, range(150, 170))
    assert first(found, min_risk=0.6) == 151
    assert "fell to 0.4" in found[151][0].explanation
    assert "falling is bad" in found[151][0].explanation


def test_forecasters_a_saturation_feature_rising_detects_and_falling_raises_nothing() -> None:
    rise = 0.3 + noise(200, 0.01, 4)
    rise[150:] += 0.3
    found = forecaster_run({CPU: rise}, range(150, 170))
    assert first(found, min_risk=0.6) == 151
    assert "rising is bad" in found[151][0].explanation
    drop = 0.3 + noise(200, 0.01, 4)
    drop[150:] -= 0.25
    assert flat(forecaster_run({CPU: drop}, range(150, 170))) == []


# ---------------------------------------------------------------- isolation-forest

LEVELS: Mapping[str, float] = {
    "pod_restart_rate": 0.5,
    "pending_pods": 2.0,
    "probe_cross_node_success": 0.78,
    "probe_dns_success": 0.78,
    "probe_large_payload_success": 0.78,
    "cpu_saturation": 0.3,
    "memory_pressure": 0.5,
}
IF_NODES = ("n1", "n2", "n3")


def busy_cluster(n: int, *, seed: int) -> dict[Key, Array]:
    """Three busy nodes whose probes sit at 0.78, so a recovery to 1.0 is a real move."""
    series: dict[Key, Array] = {}
    for i, name in enumerate(IF_NODES):
        for j, (feature, level) in enumerate(LEVELS.items()):
            floor = CATALOGUE.noise_floor(feature)
            series[node(name, feature)] = level + noise(n, 0.7 * floor, seed + 100 * i + j)
    return series


def forest_run(series: Mapping[Key, Array], indices: Iterable[int]) -> dict[int, list[Detection]]:
    detector = IsolationForestDetector(window_seconds=STEP, params=IF_PARAMS)
    eng = RuntimeEngine([detector], window_seconds=STEP)
    full = frame_of(series)
    out = {}
    for i in indices:
        now = ts(i)
        if eng.refit_due(now):
            eng.fit(between(full, now - eng.history_seconds(), now), now=now)
        out[i] = eng.evaluate(between(full, now - eng.lookback_seconds(), now))
    return out


def move(series: dict[Key, Array], name: str, features: Sequence[str], to: Callable[[Array], Array]) -> None:
    for feature in features:
        series[node(name, feature)][400:] = to(series[node(name, feature)][400:])


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_isolation_forest_success_features_rising_raise_nothing_and_falling_detect(seed: int) -> None:
    rise = busy_cluster(480, seed=seed)
    move(rise, "n2", PROBES, lambda v: np.ones_like(v))
    assert flat(forest_run(rise, range(395, 420))) == []
    drop = busy_cluster(480, seed=seed)
    move(drop, "n2", PROBES, lambda v: np.full_like(v, 0.56))  # the same distance, the bad way
    found = forest_run(drop, range(395, 420))
    assert first(found, min_risk=0.6) == 401
    detection = found[401][0]
    assert detection.entity == "n2"
    assert {s.feature for s in detection.contributing_signals} == set(PROBES)
    assert all(s.delta < 0 for s in detection.contributing_signals)
    assert "falling is bad" in detection.explanation


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_isolation_forest_saturation_rising_detects_and_falling_raises_nothing(seed: int) -> None:
    resources = ("cpu_saturation", "memory_pressure")
    rise = busy_cluster(480, seed=seed)
    move(rise, "n2", resources, lambda v: v + 6 * 0.05)
    found = forest_run(rise, range(395, 420))
    assert first(found) == 401
    assert {s.feature for s in found[401][0].contributing_signals} == set(resources)
    assert "rising is bad" in found[401][0].explanation
    drop = busy_cluster(480, seed=seed)
    move(drop, "n2", resources, lambda v: v - 6 * 0.05)
    assert flat(forest_run(drop, range(395, 420))) == []


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_isolation_forest_an_improvement_does_not_put_a_bystander_in_the_dock(seed: int) -> None:
    """Why good-direction deviations are zeroed before the forest scores, not just left out of the
    explanation: with the scoring two-sided, the probes' recovery alone raised risk 0.82 to 1.0 on
    these seeds, each time blaming CPU, memory or pending pods noise just past its dead zone."""
    series = busy_cluster(480, seed=seed)
    move(series, "n2", PROBES, lambda v: np.ones_like(v))
    move(series, "n2", ("pending_pods",), lambda v: np.full_like(v, 2.0 + 2.6 * 0.5))  # 2.6 scales
    assert flat(forest_run(series, range(395, 420))) == []


# ---------------------------------------------------------------- step mode (mean-shift)

MODES = [MeanShiftDetector(), DidDetector()]


def rollout(
    series: Mapping[Key, Array], ctx: RolloutContext, indices: Iterable[int], mode: str
) -> dict[int, list[Detection]]:
    return of_mode(run(frame_of(series), ctx, indices, detectors=MODES), mode)


def degraded_dns(n: int, *, seed: int) -> dict[Key, Array]:
    """A cluster whose nodes' DNS success sits at 0.78 (an over-busy resolver)."""
    series = healthy_cluster(n, seed=seed)
    for i, name in enumerate(NODES):
        series[node(name, "probe_dns_success")] = 0.78 + noise(n, 0.01, seed + 20 + i)
    return series


def test_step_mode_a_cluster_wide_probe_rise_raises_nothing_and_a_fall_detects() -> None:
    ctx = context(upgrade("w1", 150), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=140)
    rise = degraded_dns(200, seed=11)
    for name in NODES:
        rise[node(name, "probe_dns_success")][151:] = 1.0  # +4.4 noise floors: the resolver is fixed
    assert flat(rollout(rise, ctx, range(140, 170), "step")) == []
    drop = degraded_dns(200, seed=11)
    for name in NODES:
        drop[node(name, "probe_dns_success")][151:] = 0.1
    found = rollout(drop, ctx, range(140, 170), "step")
    assert first(found) == 152
    assert "probe_dns_success fell to" in found[152][0].explanation
    assert "falling is bad" in found[152][0].explanation


def test_step_mode_pending_pods_rising_at_a_step_detect_and_falling_raise_nothing() -> None:
    ctx = context(upgrade("w1", 150), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=140)
    rise = healthy_cluster(260, seed=12)
    rise[CLUSTER_PENDING][151:] = 20.0
    found = rollout(rise, ctx, range(150, 200), "step")
    hits = [d for d in flat(found) if d.contributing_signals[0].feature == "pending_pods"]
    assert hits, "the pending pods rise was never detected"
    assert "rising is bad" in hits[0].explanation
    drop = healthy_cluster(260, seed=12)
    drop[CLUSTER_PENDING][:] = 20.0
    drop[CLUSTER_PENDING][151:] = 0.0
    assert flat(rollout(drop, ctx, range(150, 200), "step")) == []


# ---------------------------------------------------------------- cohort mode (did)


def test_cohort_mode_an_upgraded_node_whose_probe_recovers_is_not_named() -> None:
    """Every node's DNS success sits at 0.78; w2's reaches 1.0 after its upgrade: an improvement."""
    steps = upgrade("w1", 110) + upgrade("w2", 120)
    ctx = context(steps, upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=105)
    recovers = degraded_dns(200, seed=13)
    recovers[node("w2", "probe_dns_success")][121:] = 1.0
    assert flat(rollout(recovers, ctx, range(105, 150), "cohort")) == []
    breaks = degraded_dns(200, seed=13)
    breaks[node("w2", "probe_dns_success")][121:] = 0.3
    found = rollout(breaks, ctx, range(105, 150), "cohort")
    assert {d.entity for d in flat(found)} == {"w2"}
    explanation = found[140][0].explanation
    assert "probe_dns_success fell by" in explanation
    assert "falling is bad" in explanation


def test_cohort_mode_restarts_rising_on_an_upgraded_node_are_named_and_falling_are_not() -> None:
    steps = upgrade("w1", 110) + upgrade("w2", 120)
    ctx = context(steps, upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=105)
    rises = healthy_cluster(200, seed=14)
    rises[node("w2", "pod_restart_rate")][121:] += 5.0
    found = rollout(rises, ctx, range(105, 150), "cohort")
    assert {d.entity for d in flat(found)} == {"w2"}
    assert "pod_restart_rate rose by" in found[140][0].explanation
    falls = healthy_cluster(200, seed=14)
    falls[node("w2", "pod_restart_rate")][:121] += 5.0  # a crash-looping pod the upgrade cured
    assert flat(rollout(falls, ctx, range(105, 150), "cohort")) == []


# ---------------------------------------------------------------- the live case, replayed


def test_replay_dns_success_climbing_from_0_78_to_1_raises_nothing_in_any_detector() -> None:
    """kind, 2026-12-20: `holt-winters` raised `probe_dns_success rose to 1 (expected 0.779;
    +6.3 and +4.4 sigma in the last two windows)` on worker2 at risk 0.64. Here the same shape goes
    through rules, holt-winters, isolation-forest and a forecaster together, like the leader loop.
    The model really does expect about 0.77 with the noise floor as its scale, so a two-sided score
    would have reached `investigate`; nothing is raised."""
    n, rise = 480, 400
    series = busy_cluster(n, seed=5)
    worker2 = node("n2", "probe_dns_success")
    series[worker2] = flaky_dns(n, seed=7, change=rise)
    series[worker2][rise:] = 1.0
    holt_winters = HoltWintersDetector(window_seconds=STEP)
    forest = IsolationForestDetector(window_seconds=STEP, params=IF_PARAMS)
    forecaster = ForecasterDetector("chronos", window_seconds=STEP, loader=FakeForecaster, params=FC_PARAMS)
    eng = RuntimeEngine([RulesDetector(), holt_winters, forest, forecaster], window_seconds=STEP)
    found = replay(eng, frame_of(series), range(rise, rise + 40))
    assert flat(found) == []
    assert forest.forests  # every detector really scored
    assert forecaster.unavailable is None
    model = holt_winters.models[worker2]
    expected, scale = model.state.level, model.scale
    assert 0.7 < expected < 0.8
    assert scale == 0.05  # the noise floor: the history's residual spread is smaller
    assert (1.0 - expected) / scale > 4  # what a two-sided score would have seen: investigate

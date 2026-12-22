"""The rules detector (static thresholds; E2's static-alert baseline) on synthetic windows."""

from __future__ import annotations

import math

import numpy as np
import pytest

from kubepulse.runtime.detectors.rules import RULES, RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import load_catalogue, rate_window_seconds
from kubepulse.runtime.masking import drain_grace_seconds
from kubepulse.runtime.risk import detection_id, rule_risk
from kubepulse.runtime.types import Detection
from runtimesignals import STEP, Array, Key, frame_of, node, probe, replay, ts

CROSS = node("w1", "probe_cross_node_success")
OOM = node("w1", "oom_kills_rate")
WORST = node("w1", "container_restarts_max")
RATE_WINDOW = rate_window_seconds(STEP)  # 120 s


def test_thresholds_are_the_documented_ones() -> None:
    assert {(r.feature, r.op, r.threshold) for r in RULES} == {
        ("probe_cross_node_success", "<", 0.5),
        ("probe_dns_success", "<", 0.5),
        ("probe_large_payload_success", "<", 0.5),
        ("node_ready", "<", 0.5),
        ("agent_silent", ">", 0.5),
        ("oom_kills_rate", ">", 0.0),  # any OOM kill
        ("container_restarts_max", ">=", 3.0),  # 3 restarts of one container in the rate window
    }
    catalogue = load_catalogue()
    for rule in RULES:
        assert rule.feature in catalogue.names(role="signal"), rule  # every rule's feature exists


def test_step_drop_on_a_probe_fires_in_the_window_it_happens() -> None:
    values = probe(20, seed=1)
    values[10:] = 0.1
    detector = RulesDetector()
    fired = [t for t in range(20) if detector.score(frame_of({CROSS: values[: t + 1]}), None, "baseline")]
    assert fired[0] == 10


@pytest.mark.parametrize(
    ("value", "risk"),
    [(0.5, None), (0.49, 0.608), (0.25, 0.8), (0.0, 1.0)],
)
def test_risk_follows_how_far_past_the_threshold(value: float, risk: float | None) -> None:
    found = RulesDetector().score(frame_of({CROSS: [0.99, value]}), None, "baseline")
    if risk is None:
        assert found == []
    else:
        (detection,) = found
        assert detection.risk == pytest.approx(risk)
        assert detection.contributing_signals[0].delta == pytest.approx(value - 0.5)


def test_binary_rules_fire_at_full_risk() -> None:
    frame = frame_of(
        {
            node("w1", "node_ready"): [1.0, 0.0],
            node("w2", "agent_silent"): [0.0, 1.0],
            node("w3", "node_ready"): [1.0, 1.0],
            node("w3", "agent_silent"): [0.0, 0.0],
        }
    )
    found = {d.entity: d for d in RulesDetector().score(frame, None, "baseline")}
    assert set(found) == {"w1", "w2"}
    assert found["w1"].risk == 1.0
    assert "node_ready is 0 (rule == 0)" in found["w1"].explanation
    assert found["w2"].risk == 1.0
    assert "agent_silent is 1 (rule == 1)" in found["w2"].explanation


def test_only_the_latest_window_is_judged_and_missing_is_not_a_failure() -> None:
    detector = RulesDetector()
    # w1 failed earlier but recovered; w2 has no sample in the latest window.
    frame = frame_of({CROSS: [0.0, 0.99], node("w3", "node_ready"): [1.0, 1.0]})
    assert detector.score(frame, None, "baseline") == []
    stale = frame_of(
        {node("w2", "probe_dns_success"): [0.0, float("nan")], node("w3", "node_ready"): [1.0, 1.0]}
    )
    assert detector.score(stale, None, "baseline") == []


def test_one_detection_per_entity_with_the_top_three_signals() -> None:
    frame = frame_of(
        {
            node("w1", "probe_cross_node_success"): [0.3],
            node("w1", "probe_dns_success"): [0.1],
            node("w1", "probe_large_payload_success"): [0.0],
            node("w1", "node_ready"): [0.0],
            node("w1", "agent_silent"): [1.0],
        }
    )
    (detection,) = RulesDetector().score(frame, None, "baseline")
    assert detection.risk == 1.0
    features = [s.feature for s in detection.contributing_signals]
    assert features == ["agent_silent", "node_ready", "probe_large_payload_success"]  # risk, then name
    assert sum(s.weight for s in detection.contributing_signals) <= 1.0
    assert detection.explanation.startswith("Node w1 breaks static alert rules: agent_silent is 1")
    assert detection.explanation.endswith("(and 2 more).")
    assert detection.id == detection_id("rules", "baseline", "node", "w1", detection.ts)
    assert detection.ts == "2025-12-15T10:00:00Z"
    assert ts(0) == 1_765_792_800.0


def test_rule_risk_is_bounded() -> None:
    assert rule_risk(-1) == 0.6
    assert rule_risk(2) == 1.0


def test_rules_have_nothing_to_fit_and_report_cost() -> None:
    detector = RulesDetector()
    detector.fit(frame_of({CROSS: [1.0]}), seed=0)
    detector.score(frame_of({CROSS: [1.0]}), None, "baseline")
    cost = detector.cost()
    assert cost.windows == 1
    assert cost.fits == 0
    assert cost.latency_ms > 0


# ---------------------------------------------------------------- OOM kills and restarts


def crash_loop(first: float, *, run: float, count: int) -> list[float]:
    """Restart times (POSIX seconds) of one container killed `run` seconds after every start, under
    the kubelet's back-off ("an exponential backoff delay (10s, 20s, 40s, ...), that is capped at 300
    seconds", Kubernetes docs, Pod lifecycle): the first kill is restarted at once, each later one
    after the next back-off."""
    restarts, delay = [first], 10.0
    while len(restarts) < count:
        restarts.append(restarts[-1] + run + delay)
        delay = min(2 * delay, 300.0)
    return restarts


def restart_features(restarts: list[float], n: int, *, oom: bool) -> tuple[Array, Array]:
    """Per window 0..n-1, the two features as the catalogue defines them for one container on its
    node: `container_restarts_max` = restarts in the rate window (t - 120 s, t], `oom_kills_rate` =
    that count per minute when every restart followed an OOM kill, else 0."""
    times = np.asarray(restarts, dtype=np.float64)
    counts = np.array(
        [np.sum((times > ts(i) - RATE_WINDOW) & (times <= ts(i))) for i in range(n)], np.float64
    )
    return counts, (counts * 60.0 / RATE_WINDOW if oom else np.zeros(n))


def rules_engine() -> RuntimeEngine:
    return RuntimeEngine([RulesDetector()], window_seconds=STEP)


def fired(found: dict[int, list[Detection]], feature: str) -> list[int]:
    """Windows with a detection that names `feature`."""
    return [
        i
        for i, ds in sorted(found.items())
        if any(s.feature == feature for d in ds for s in d.contributing_signals)
    ]


def test_a_container_oom_killed_then_crash_looping_raises_a_rules_detection_within_two_windows() -> None:
    """S7's shape (results/scenarios/S7-memory-oom/token-fault-1: 6 restarts within about 342 s of the
    first OOM kill, so about 6 s per run). The kill lands 15 s into window 11: the OOM rule fires in
    that window, and the restart rule as soon as the third restart is in the rate window."""
    n, kill = 40, ts(10) + 15
    worst, oom = restart_features(crash_loop(kill, run=6.0, count=8), n, oom=True)
    found = replay(
        rules_engine(),
        frame_of({WORST: worst, OOM: oom, node("w2", "oom_kills_rate"): np.zeros(n)}),
        range(n),
    )
    assert all(found[i] == [] for i in range(11))  # nothing before the kill
    first = min(i for i, ds in found.items() if ds)
    # The window of the kill. Live, kube-state-metrics' 15 s scrape can push it to the next one:
    # still within 2 windows.
    assert first == 11
    (detection,) = found[first]
    assert detection.entity == "w1"
    assert detection.risk >= 0.6  # investigate: the incident controller takes it
    # Restarts at +15, +31 and +57 s: 3 in the rate window, 1.5 OOM kills a minute.
    assert detection.explanation == (
        "Node w1 breaks static alert rules: oom_kills_rate is 1.5 (rule > 0, any OOM kill); "
        "container_restarts_max is 3 (rule >= 3 restarts of one container)."
    )
    assert detection.risk == pytest.approx(0.72)
    assert [s.feature for s in detection.contributing_signals] == ["oom_kills_rate", "container_restarts_max"]
    # The OOM rule holds while kills stay in the rate window; the restart rule only in the burst.
    assert fired(found, "oom_kills_rate")[:4] == [11, 12, 13, 14]
    assert fired(found, "container_restarts_max") == [11, 12]
    assert all(d.entity == "w1" for ds in found.values() for d in ds)  # w2 reads 0: no OOM kill


def test_steady_restarts_below_the_rule_raise_nothing() -> None:
    n = 60
    # A crash loop long past its burst: one restart per back-off cap (300 s), not after an OOM kill.
    steady = [ts(0) + 7 + 305.0 * k for k in range(12)]
    worst, oom = restart_features(steady, n, oom=False)
    assert worst.max() == 1.0
    # Two restarts in one window, also read through Prometheus' extrapolation (about 2.2).
    twice = np.zeros(n)
    twice[20], twice[21] = 2.0, 2.2
    # A node reboot: 12 containers restart once each. The node's sum (pod_restart_rate, 6 a minute)
    # has no rule; the worst container restarted once.
    reboot = np.zeros(n)
    reboot[30:32] = 1.0
    frame = frame_of(
        {
            WORST: worst,
            OOM: oom,
            node("w2", "container_restarts_max"): twice,
            node("w3", "container_restarts_max"): reboot,
            node("w3", "pod_restart_rate"): np.where(reboot > 0, 12 * 60.0 / RATE_WINDOW, 0.0),
        }
    )
    found = replay(rules_engine(), frame, range(n))
    assert [d for ds in found.values() for d in ds] == []


def test_drain_churn_hides_container_restarts_but_never_oom_kills() -> None:
    """container_restarts_max is a churn feature (drains and reboots restart containers by design):
    masked on every node while any node drains and for the churn grace after, which covers its rate
    window. oom_kills_rate is not: a drain does not OOM-kill containers."""
    n = 40
    drain = np.zeros(n)
    drain[10:15] = 1.0  # w2 cordoned and drained in windows 10 to 14
    # The grace covers the feature's whole rate window, so a restart counted while the mask held
    # cannot reappear once it ends.
    assert drain_grace_seconds(STEP) >= RATE_WINDOW
    after = 14 + math.ceil(drain_grace_seconds(STEP) / STEP) + 1
    worst = np.zeros(n)
    worst[11:14] = 4.0  # w1, inside the drain: masked
    worst[after] = 4.0  # after the grace: fires
    oom = np.zeros(n)
    oom[12] = 0.5  # w1, inside the drain: an OOM kill still fires
    frame = frame_of({WORST: worst, OOM: oom, node("w2", "drain_state"): drain})
    found = replay(rules_engine(), frame, range(n))
    assert fired(found, "container_restarts_max") == [after]
    assert fired(found, "oom_kills_rate") == [12]
    # Without the drain the same restarts fire.
    bare = replay(rules_engine(), frame_of({WORST: worst, OOM: oom}), range(n))
    assert fired(bare, "container_restarts_max") == [11, 12, 13, after]


@pytest.mark.parametrize("feature", ["oom_kills_rate", "container_restarts_max"])
def test_a_missing_restart_sample_is_never_a_failure(feature: str) -> None:
    """Gaps are no rows (data-formats §5): an OOM kill or a crash loop in an earlier window, then no
    sample in the latest (a collector gap), judges nothing."""
    key: Key = node("w1", feature)
    frame = frame_of({key: [5.0, 5.0, float("nan")], node("w1", "node_ready"): [1.0, 1.0, 1.0]})
    assert RulesDetector().score(frame, None, "baseline") == []
    assert RulesDetector().score(frame_of({key: [5.0, 5.0]}), None, "baseline") != []


@pytest.mark.parametrize(
    ("feature", "value", "risk"),
    [
        ("oom_kills_rate", 0.0, None),
        ("oom_kills_rate", 0.5, 0.64),  # one kill in the 2-minute rate window
        ("oom_kills_rate", 2.0, 0.76),  # one container at its fastest: 4 kills in the window
        ("oom_kills_rate", 5.0, 1.0),  # an OOM storm on the node
        ("oom_kills_rate", 9.0, 1.0),
        ("container_restarts_max", 2.0, None),
        ("container_restarts_max", 2.2, None),  # two restarts through Prometheus' extrapolation
        ("container_restarts_max", 3.0, 0.6),
        ("container_restarts_max", 4.0, 0.7333),
        ("container_restarts_max", 6.0, 1.0),
    ],
)
def test_restart_and_oom_risk_follows_how_far_past_the_threshold(
    feature: str, value: float, risk: float | None
) -> None:
    found = RulesDetector().score(frame_of({node("w1", feature): [0.0, value]}), None, "baseline")
    if risk is None:
        assert found == []
        return
    (detection,) = found
    assert detection.risk == pytest.approx(risk)
    (signal,) = detection.contributing_signals
    threshold = {"oom_kills_rate": 0.0, "container_restarts_max": 3.0}[feature]
    assert (signal.feature, signal.delta, signal.weight) == (feature, pytest.approx(value - threshold), 1.0)
    assert detection.explanation.startswith("Node w1 breaks static alert rules: ")

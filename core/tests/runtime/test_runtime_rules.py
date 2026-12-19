"""The rules detector (static thresholds; E2's static-alert baseline) on synthetic windows."""

from __future__ import annotations

import pytest

from kubepulse.runtime.detectors.rules import RULES, RulesDetector
from kubepulse.runtime.risk import detection_id, rule_risk
from runtimesignals import frame_of, node, probe, ts

CROSS = node("w1", "probe_cross_node_success")


def test_thresholds_are_the_documented_ones() -> None:
    assert {(r.feature, r.op, r.threshold) for r in RULES} == {
        ("probe_cross_node_success", "<", 0.5),
        ("probe_dns_success", "<", 0.5),
        ("probe_large_payload_success", "<", 0.5),
        ("node_ready", "<", 0.5),
        ("agent_silent", ">", 0.5),
    }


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

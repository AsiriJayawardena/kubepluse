"""Recommendations (data-formats §5): weighted cluster risk over tied detections, thresholds,
hysteresis (raise after raiseWindows, clear after clearWindows), and the S8 attribution rule."""

from __future__ import annotations

import json
from dataclasses import replace

from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.recommend import HysteresisState, Recommender, advance, attribute, rollout_risk
from kubepulse.runtime.rollout import RolloutParams
from kubepulse.runtime.types import Detection, Signal
from rolloutsignals import NODES, context, healthy_cluster, run, step, upgrade
from runtimesignals import frame_of, node

ROLLOUT = "r_test"


def detection(
    risk: float,
    *,
    mode: str = "step",
    tied: bool = True,
    entity: str = "cluster",
    ident: str | None = None,
    feature: str = "probe_dns_success",
    delta: float = -0.5,
) -> Detection:
    kind = "cluster" if entity == "cluster" else "node"
    return Detection(
        id=ident or f"d_{mode}_{entity}_{risk}",
        ts="2025-12-15T10:00:00Z",
        detector={"step": "mean-shift", "cohort": "did", "baseline": "rules"}[mode],
        mode=mode,  # type: ignore[arg-type]
        entity_kind=kind,  # type: ignore[arg-type]
        entity=entity,
        risk=risk,
        contributing_signals=(Signal(feature, entity, delta, 1.0),),
        explanation="x",
        rollout_id=ROLLOUT if tied else None,
        step_id="s_1" if tied else None,
    )


def recommender() -> Recommender:
    return Recommender(investigate=0.6, pause=0.8, raise_windows=2, clear_windows=5)


def actions(risks: list[float]) -> list[str]:
    rec = recommender()
    ctx = context([], upgraded=(), pending=NODES, started=0)
    out = []
    for i, risk in enumerate(risks):
        found = [detection(risk)] if risk > 0 else []
        out.append(rec.update(ctx, found, ts=f"2025-12-15T10:{i:02d}:00Z").action)
    return out


# ---------------------------------------------------------------- hysteresis


def test_pause_is_raised_after_two_windows_and_cleared_after_five() -> None:
    risks = [0.0, 0.9, 0.9, 0.9, 0.5, 0.5, 0.5, 0.5, 0.5, 0.0]
    assert actions(risks) == ["continue", "continue", "pause", "pause"] + ["pause"] * 4 + ["continue"] * 2


def test_a_single_window_spike_raises_nothing() -> None:
    assert actions([0.0, 1.0, 0.0, 1.0, 0.0, 0.0]) == ["continue"] * 6


def test_raising_goes_to_the_level_held_by_every_recent_window() -> None:
    assert actions([0.7, 0.9, 0.9, 0.9]) == ["continue", "investigate", "pause", "pause"]


def test_clearing_steps_down_to_the_highest_recent_level() -> None:
    risks = [0.9, 0.9] + [0.7] * 5 + [0.0] * 5
    assert actions(risks) == ["continue", "pause"] + ["pause"] * 4 + ["investigate"] + ["investigate"] * 4 + [
        "continue"
    ]


def test_advance_is_a_pure_step_function() -> None:
    state = HysteresisState()
    state = advance(state, "pause", ("d_1",), "t1", raise_windows=2, clear_windows=5)
    assert state.action == "continue"
    state = advance(state, "pause", ("d_2",), "t2", raise_windows=2, clear_windows=5)
    assert (state.action, state.since, state.reasons) == ("pause", "t2", ("d_2",))
    held = advance(state, "continue", (), "t3", raise_windows=2, clear_windows=5)
    assert (held.action, held.since, held.reasons) == ("pause", "t2", ("d_2",))  # reasons kept while clearing
    assert advance(state, "continue", (), "t3", raise_windows=2, clear_windows=5) == held


# ---------------------------------------------------------------- weighting and attribution


def test_cluster_risk_is_the_weighted_max_over_tied_detections() -> None:
    weights = RolloutParams().weights
    found = [
        detection(0.85, mode="step", ident="d_step"),
        detection(1.0, mode="baseline", entity="w1", ident="d_base"),
        detection(1.0, mode="baseline", entity="w3", tied=False, ident="d_free"),
    ]
    risk, ranked = rollout_risk(found, ROLLOUT, weights)
    assert risk == 0.85
    assert [d.id for _, d in ranked] == ["d_step", "d_base"]
    assert {d.id: w for w, d in ranked} == {"d_step": 0.85, "d_base": 0.75}


def test_a_tied_baseline_detection_alone_counts_as_investigate() -> None:
    rec = recommender()
    ctx = context([], upgraded=(), pending=NODES, started=0)
    found = [detection(1.0, mode="baseline", entity="w2", ident="d_w2")]
    rec.update(ctx, found, ts="2025-12-15T10:00:00Z")
    result = rec.update(ctx, found, ts="2025-12-15T10:01:00Z")
    assert (result.action, result.risk, result.reasons) == ("investigate", 0.75, ("d_w2",))


def test_s8_an_unrelated_always_on_detection_does_not_change_the_recommendation() -> None:
    rec = recommender()
    ctx = context(upgrade("w1", 100), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=100)
    app = detection(1.0, mode="baseline", entity="w3", tied=False, ident="d_app")
    for i in range(10):
        result = rec.update(ctx, [app], ts=f"2025-12-15T11:{i:02d}:00Z")
        assert (result.action, result.risk, result.reasons) == ("continue", 0.0, ())


def test_baseline_detections_are_tied_only_to_a_nodes_own_upgrade_step_and_on_rollout_features() -> None:
    ctx = context(upgrade("w1", 100, down=3), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=100)
    params = RolloutParams()

    def at(window: int, entity: str, feature: str, delta: float) -> Detection:
        base = detection(1.0, mode="baseline", entity=entity, tied=False, feature=feature, delta=delta)
        stamp = f"2025-12-15T{10 + window // 60:02d}:{window % 60:02d}:00Z"
        return Detection(**{**base.__dict__, "ts": stamp, "id": f"d_{entity}_{feature}_{window}"})

    found = attribute(
        [
            at(103, "w1", "node_ready", -0.5),  # during its upgrade: tied
            at(110, "w1", "probe_dns_success", -0.4),  # within the horizon after it: tied
            at(130, "w1", "probe_dns_success", -0.4),  # long after: not tied
            at(103, "w1", "cpu_saturation", -0.3),  # a drained node's CPU falls by design: not tied
            at(103, "w1", "probe_dns_success", 0.2),  # better is not a risk
            at(103, "w3", "node_ready", -0.5),  # another node: not tied (S8, S15)
        ],
        ctx,
        params=params,
    )
    tied = {d.id: d.step_id for d in found if d.rollout_id == ROLLOUT}
    assert tied == {
        "d_w1_node_ready_103": "s_node_upgrade_w1_101",
        "d_w1_probe_dns_success_110": "s_node_upgrade_w1_101",
    }


def test_through_evaluate_an_outage_outside_the_steps_is_not_tied() -> None:
    series = healthy_cluster(200, seed=21)
    series[node("w3", "node_ready")][120:] = 0.0
    ctx = context(upgrade("w1", 110), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=110)
    found = run(frame_of(series), ctx, range(120, 125), detectors=[RulesDetector()])
    assert all(d.rollout_id is None and d.step_id is None for ds in found.values() for d in ds)
    rec = recommender()
    assert {rec.update(ctx, ds).action for ds in found.values()} == {"continue"}
    assert any(found.values())


# ---------------------------------------------------------------- format and state


def test_recommendation_matches_the_spec_shape() -> None:
    rec = recommender()
    ctx = context([step("node_upgrade", "w1", 100, 101)], upgraded=("w1",), pending=("w2",), started=100)
    rec.update(ctx, [detection(0.9, ident="d_a")], ts="2025-12-15T10:00:00Z")
    result = rec.update(ctx, [detection(0.9, ident="d_b")], ts="2025-12-15T10:01:00Z")
    document = result.to_dict()
    assert list(document) == ["rollout_id", "ts", "action", "risk", "reasons", "hysteresis"]
    assert document == {
        "rollout_id": ROLLOUT,
        "ts": "2025-12-15T10:01:00Z",
        "action": "pause",
        "risk": 0.9,
        "reasons": ["d_b"],
        "hysteresis": {"state": "pause", "since": "2025-12-15T10:01:00Z"},
    }
    json.dumps(document)


def test_the_window_time_defaults_to_the_newest_detection_and_state_is_per_rollout() -> None:
    rec = recommender()
    first = context([], upgraded=(), pending=NODES, started=0, rollout_id="r_a")
    second = context([], upgraded=(), pending=NODES, started=0, rollout_id="r_b")
    tied = replace(detection(0.9), rollout_id="r_a")
    for _ in range(2):
        result = rec.update(first, [tied])
    assert result.ts == tied.ts
    assert rec.state("r_a").action == "pause"
    result = rec.update(second, [])
    assert result.ts is None
    assert result.action == "continue"
    assert rec.state("r_b").action == "continue"
    restored = recommender()
    restored.restore("r_a", rec.state("r_a"))
    assert restored.update(first, []).action == "pause"


def test_risks_are_rounded() -> None:
    risk, _ = rollout_risk([detection(0.123456789)], ROLLOUT, RolloutParams().weights)
    assert risk == 0.1235

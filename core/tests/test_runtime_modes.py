"""Step and cohort modes, and masking during rollouts, on synthetic signals (detector-plugin skill, Tests).

- step: a cluster-wide drop at a known step is found within 2 windows; quiet for one bad node.
- cohort: one bad node in the upgraded cohort is found and named; no cohort story for a
  cluster-wide break (the S1 lesson).
- masking: churn during a drain, and a node reboot inside its own upgrade step, raise nothing.
- seasonal noise through a whole rollout stays below `investigate`; everything is deterministic.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from kubepulse.runtime.detectors.did import DidDetector
from kubepulse.runtime.detectors.mean_shift import MeanShiftDetector
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine, evaluate
from kubepulse.runtime.frame import iso
from kubepulse.runtime.masking import apply_rollout_mask
from kubepulse.runtime.rollout import RolloutParams
from kubepulse.runtime.types import Detection, RolloutContext
from rolloutsignals import (
    CLUSTER_PENDING,
    LOOKBACK,
    NODES,
    context,
    healthy_cluster,
    of_mode,
    replay_rollout,
    run,
    step,
    upgrade,
)
from runtimesignals import STEP, between, frame_of, hw, node, noise, probe, seasonal, ts

MODES = [MeanShiftDetector(), DidDetector()]


def flat(found: dict[int, list[Detection]], *, at_least: float = 0.0) -> list[Detection]:
    return [d for ds in found.values() for d in ds if d.risk >= at_least]


# ---------------------------------------------------------------- step mode


@pytest.mark.parametrize("feature", ["probe_cross_node_success", "probe_dns_success"])
def test_a_cluster_wide_drop_at_a_known_step_is_detected_within_two_windows(feature: str) -> None:
    """S1/S5 shape: every node's probe falls right after w1's drain begins at window 150."""
    series = healthy_cluster(200, seed=1)
    for i, name in enumerate(NODES):
        series[node(name, feature)][151:] = np.clip(0.1 + noise(49, 0.02, 50 + i), 0, 1)
    ctx = context(upgrade("w1", 150), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=140)
    found = of_mode(run(frame_of(series), ctx, range(140, 160), detectors=MODES), "step")
    assert flat({i: found[i] for i in range(140, 152)}) == []  # nothing before 2 post-step windows
    (detection,) = found[152]
    assert detection.detector == "mean-shift"
    assert (detection.entity_kind, detection.entity) == ("cluster", "cluster")
    assert detection.risk >= 0.8
    assert detection.step_id == "s_node_drain_w1_150"  # the drain acts; the cordon shares its start
    assert detection.rollout_id == "r_test"
    assert detection.contributing_signals[0].feature == feature
    assert detection.contributing_signals[0].delta < 0
    assert "s_node_drain_w1_150" in detection.explanation


def test_a_break_that_began_before_a_step_is_not_blamed_on_it() -> None:
    series = healthy_cluster(200, seed=2)
    for name in NODES:
        series[node(name, "probe_dns_success")][148:] = 0.1
    ctx = context(upgrade("w1", 150), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=140)
    found = of_mode(run(frame_of(series), ctx, range(150, 170), detectors=MODES), "step")
    assert flat(found) == []


def test_a_one_window_dip_after_a_step_is_not_a_step_detection() -> None:
    """A rebooting node's canary drops out of its peers' lists about a window late (agent-protocol)."""
    series = healthy_cluster(200, seed=3)
    for name in ("cp-1", "w2", "w3"):
        series[node(name, "probe_cross_node_success")][152] = 0.66
    ctx = context(upgrade("w1", 150), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=140)
    found = of_mode(run(frame_of(series), ctx, range(150, 170), detectors=MODES), "step")
    assert flat(found) == []


# ---------------------------------------------------------------- cohort mode


def test_one_bad_node_in_the_upgraded_cohort_is_named_and_step_stays_quiet() -> None:
    """S4 shape: w2's large payloads fail after its upgrade; w1 (also upgraded) is fine."""
    series = healthy_cluster(200, seed=4)
    series[node("w2", "probe_large_payload_success")][121:] = 0.0
    steps = upgrade("w1", 110) + upgrade("w2", 120)
    ctx = context(steps, upgraded=("w1", "w2"), pending=("cp-1", "w3"), started=105)
    found = run(frame_of(series), ctx, range(105, 150), detectors=MODES)
    assert flat(of_mode(found, "step")) == []
    cohort = of_mode(found, "cohort")
    named = {d.entity for d in flat(cohort)}
    assert named == {"w2"}
    first = min(i for i, ds in cohort.items() if ds)
    assert first <= 130  # settled 3 windows after its uncordon at 122, then a majority of 5 windows
    detection = cohort[140][0]
    assert detection.detector == "did"
    assert detection.entity_kind == "node"
    assert detection.risk >= 0.8
    assert detection.step_id == "s_node_upgrade_w2_121"
    assert detection.contributing_signals[0].feature == "probe_large_payload_success"
    assert detection.contributing_signals[0].entity == "w2"
    assert "pending" in detection.explanation


def test_a_cluster_wide_break_at_step_one_is_a_step_detection_not_a_cohort_story() -> None:
    """The S1 lesson: both cohorts break at step 1. Step mode must catch it; cohort mode must not
    say the upgraded cohort is bad, even though the upgraded node is hit hardest."""
    series = healthy_cluster(200, seed=5)
    levels = {"cp-1": 0.05, "w1": 0.0, "w2": 0.2, "w3": 0.1}
    for i, name in enumerate(NODES):
        values = np.clip(levels[name] + noise(99, 0.02, 60 + i), 0, 1)
        series[node(name, "probe_cross_node_success")][101:] = values
    ctx = context(upgrade("w1", 100), upgraded=("w1",), pending=("cp-1", "w2", "w3"), started=100)
    found = run(frame_of(series), ctx, range(95, 160), detectors=MODES)
    step_mode = of_mode(found, "step")
    assert not any(step_mode[i] for i in range(95, 102))
    for i in range(102, 160):  # found within 2 windows, and held while the cluster stays broken
        (detection,) = step_mode[i]
        assert detection.risk >= 0.8
        assert detection.step_id == "s_node_drain_w1_100"
    assert flat(of_mode(found, "cohort")) == []


def test_a_node_that_joined_during_the_rollout_is_compared_with_the_pre_rollout_level() -> None:
    series = healthy_cluster(200, nodes=("n1", "n2", "n3"), seed=6)
    surge = probe(200, seed=99)
    surge[:110] = np.nan  # n4 joins at 110
    surge[130:] = 0.2
    series[node("n4", "probe_cross_node_success")] = surge
    ctx = context(
        [step("node_replace", "n4", 110, 111)], upgraded=("n4",), pending=("n1", "n2", "n3"), started=110
    )
    found = of_mode(run(frame_of(series), ctx, range(111, 150), detectors=MODES), "cohort")
    assert not any(found[i] for i in range(111, 130))
    assert {d.entity for d in flat(found)} == {"n4"}


def test_nodes_still_in_their_upgrade_are_left_out_of_the_comparison() -> None:
    series = healthy_cluster(200, seed=7)
    series[node("w2", "probe_large_payload_success")][121:] = 0.0
    ctx = context(
        [step("node_cordon", "w2", 120), step("node_upgrade", "w2", 121)],  # still open
        upgraded=("w2",),
        pending=("cp-1", "w1", "w3"),
        started=115,
    )
    found = of_mode(run(frame_of(series), ctx, range(121, 160), detectors=MODES), "cohort")
    assert flat(found) == []


def test_a_cohort_wide_regression_needs_a_small_permutation_p_value_in_a_large_cluster() -> None:
    names = [f"n{i:02d}" for i in range(30)]
    upgraded, pending = names[:10], names[10:]
    steps = [s for k, name in enumerate(upgraded) for s in upgrade(name, 60 + 2 * k)]
    series = healthy_cluster(150, nodes=names, seed=8)
    quiet = run(
        frame_of(series),
        context(steps, upgraded=upgraded, pending=pending, started=55),
        [140],
        detectors=MODES,
    )
    assert flat(quiet) == []
    for k, name in enumerate(upgraded):
        series[node(name, "probe_dns_success")][100:] = 0.75 + noise(50, 0.01, 200 + k)
    found = run(
        frame_of(series),
        context(steps, upgraded=upgraded, pending=pending, started=55),
        [140],
        detectors=MODES,
    )
    cohort = of_mode(found, "cohort")[140]
    assert {d.entity for d in cohort} == set(upgraded)
    assert all(d.risk >= 0.8 for d in cohort)
    assert all("p=0.001" in d.explanation for d in cohort)  # 1000 sampled arrangements, none as extreme


def test_cohort_scores_are_deterministic_with_a_seed() -> None:
    names = [f"n{i:02d}" for i in range(30)]
    upgraded, pending = names[:10], names[10:]
    steps = [s for k, name in enumerate(upgraded) for s in upgrade(name, 60 + 2 * k)]
    series = healthy_cluster(150, nodes=names, seed=9)
    for k, name in enumerate(upgraded[:4]):  # a partial regression: the sampled p is not minimal
        series[node(name, "probe_dns_success")][100:] = 0.75 + noise(50, 0.03, 300 + k)
    frame = frame_of(series)
    ctx = context(steps, upgraded=upgraded, pending=pending, started=55)
    window = between(frame, ts(140) - LOOKBACK, ts(140))

    def score(seed: int) -> list[dict[str, object]]:
        return [d.to_dict() for d in evaluate(window, ctx, detectors=[DidDetector(seed=seed)])]

    first, second = score(7), score(7)
    assert {d["entity"] for d in first} == set(upgraded[:4])
    assert "p=0.001" not in str(first[0]["explanation"])  # sampling decided p, not the floor
    assert first == second


# ---------------------------------------------------------------- masking during rollouts


def drain_series() -> dict[tuple[str, str, str], np.ndarray]:
    """w2 is drained at 150 and uncordoned at 160: restarts and pending pods, no mask inputs."""
    series = healthy_cluster(200, seed=10)
    series[node("w2", "pod_restart_rate")][151:160] = 6.0
    series[node("w2", "pending_pods")][151:160] = 5.0
    series[CLUSTER_PENDING][151:161] = 8.0
    return series


def test_churn_during_a_drain_step_is_masked_without_mask_inputs_in_the_frame() -> None:
    """Replays (Parquet, events.jsonl) carry the steps but no upgrade_window or drain_state."""
    steps = [step("node_cordon", "w2", 150, 160), step("node_drain", "w2", 150, 160)]
    steps.append(step("node_uncordon", "w2", 160, 160))
    ctx = context(steps, upgraded=(), pending=NODES, started=145)
    full = frame_of(drain_series())
    eng = RuntimeEngine([RulesDetector(), hw()], window_seconds=STEP)
    results = replay_rollout(eng, full, range(140, 180), lambda i: ctx)
    assert [d for found, _ in results.values() for d in found] == []
    plain = RuntimeEngine([RulesDetector(), hw()], window_seconds=STEP)
    unmasked = replay_rollout(plain, full, range(140, 180), lambda i: None)
    assert any(d.detector == "holt-winters" for found, _ in unmasked.values() for d in found)


def reboot_series() -> dict[tuple[str, str, str], np.ndarray]:
    series = healthy_cluster(200, seed=11)
    series[node("w2", "node_ready")][150:154] = 0.0
    series[node("w2", "agent_silent")][150:154] = 1.0
    for feature in ("probe_cross_node_success", "probe_dns_success", "probe_large_payload_success"):
        series[node("w2", feature)][150:154] = np.nan  # its canary is down too
    series[node("w3", "node_ready")][170:172] = 0.0  # an outage on a node outside any step
    return series


def test_a_node_reboot_inside_its_upgrade_step_is_masked() -> None:
    ctx = context(upgrade("w2", 149, down=4), upgraded=("w2",), pending=("cp-1", "w1", "w3"), started=140)
    frame = frame_of(reboot_series())
    with_ctx = run(frame, ctx, range(145, 180), detectors=[RulesDetector()])
    assert [d for d in flat(with_ctx) if d.entity == "w2"] == []
    w3 = sorted(i for i, ds in with_ctx.items() for d in ds if d.entity == "w3")
    assert w3 == [170, 171]  # an outage outside the rollout's steps still fires
    without = run(frame, None, range(145, 180), detectors=[RulesDetector()])
    rebooting = sorted(i for i, ds in without.items() for d in ds if d.entity == "w2")
    assert rebooting == [150, 151, 152, 153]
    assert all(d.risk == 1.0 for d in flat(without) if d.entity == "w2")


def test_an_upgrade_step_that_never_ends_is_masked_at_most_the_cap() -> None:
    """S9 shape: the kubelet never comes back. The mask ends maxUpgradeMask after the step began, and
    the rules detection is then tied to the open step."""
    series = healthy_cluster(200, seed=12)
    series[node("w2", "node_ready")][150:] = 0.0
    ctx = context(
        [step("node_cordon", "w2", 149), step("node_upgrade", "w2", 150)],
        upgraded=(),
        pending=NODES,
        started=140,
    )
    found = run(frame_of(series), ctx, range(145, 175), detectors=[RulesDetector()])
    cap = int(RolloutParams().max_upgrade_mask_seconds // STEP)
    fired = sorted(i for i, ds in found.items() if ds)
    assert fired[0] == 150 + cap + 1
    detection = found[fired[0]][0]
    assert (detection.entity, detection.risk) == ("w2", 1.0)
    assert (detection.rollout_id, detection.step_id) == ("r_test", "s_node_upgrade_w2_150")


def test_a_control_plane_upgrade_masks_agent_silence_on_every_node() -> None:
    """A single API server restarts during kubeadm upgrade apply: every Lease ages briefly."""
    series = healthy_cluster(200, seed=13)
    for name in NODES:
        series[node(name, "agent_silent")][150:153] = 1.0
    series[node("w3", "agent_silent")][170:172] = 1.0
    ctx = context([step("cp_upgrade", "cp-1", 150, 151)], upgraded=(), pending=NODES, started=150)
    found = run(frame_of(series), ctx, range(145, 180), detectors=[RulesDetector()])
    fired = sorted((i, d.entity) for i, ds in found.items() for d in ds)
    assert fired == [(170, "w3"), (171, "w3")]


def test_the_rollout_mask_drops_only_what_the_steps_explain() -> None:
    frame = frame_of(reboot_series())
    ctx = context(upgrade("w2", 149, down=4), upgraded=("w2",), pending=("cp-1", "w1", "w3"), started=140)
    masked = apply_rollout_mask(between(frame, ts(140), ts(180)), ctx)
    kept = {(r.entity, r.feature) for r in masked.itertuples() if ts(150) <= r.ts.timestamp() <= ts(153)}
    assert ("w2", "node_ready") not in kept
    assert ("w2", "agent_silent") not in kept
    assert ("w2", "pod_restart_rate") not in kept  # churn while drained
    assert ("w1", "node_ready") in kept
    # Another node's churn too: w2's evicted pods land there (data-formats §5, rollout masking).
    assert ("w1", "pod_restart_rate") not in kept
    assert ("w1", "probe_cross_node_success") in kept  # not churn
    assert ("cluster", "pending_pods") not in kept  # a node is draining
    later = {(r.entity, r.feature) for r in masked.itertuples() if r.ts.timestamp() >= ts(175)}
    assert ("w1", "pod_restart_rate") in later  # back once the steps and their grace are over


# ---------------------------------------------------------------- no false alarms through a rollout


def test_seasonal_noise_through_a_clean_rollout_stays_below_investigate() -> None:
    """S10 shape: 10 h with a 2 h season; a rolling upgrade of all 4 nodes (drains with churn, one
    real reboot) in windows 420-470. Nothing reaches `investigate` and the recommendation stays
    `continue`."""
    period, n = 120, 600
    series = healthy_cluster(n, seed=14)
    for i, name in enumerate(NODES):
        series[node(name, "cpu_saturation")] = seasonal(
            n, base=0.35, amplitude=0.15, period=period, sd=0.01, seed=10 + i, phase=i
        )
        flaky = series[node(name, "probe_cross_node_success")]
        flaky[np.random.default_rng(40 + i).choice(n, 6, replace=False)] = 0.75  # lone failed rounds
    pending = seasonal(n, base=2.0, amplitude=1.0, period=period, sd=0.2, seed=20)
    series[CLUSTER_PENDING] = np.clip(np.round(pending), 0, None)
    steps = []
    for k, name in enumerate(NODES):
        at = 420 + 12 * k
        down = 3 if name == "w2" else 0
        steps += upgrade(name, at, down=down)
        series[node(name, "pod_restart_rate")][at + 1 : at + 3 + down] = 4.0
        series[node(name, "pending_pods")][at + 1 : at + 3 + down] = 3.0
        series[CLUSTER_PENDING][at + 1 : at + 3 + down] += 4.0
    series[node("w2", "node_ready")][445:448] = 0.0
    series[node("w2", "agent_silent")][445:448] = 1.0
    for feature in ("probe_cross_node_success", "probe_dns_success", "probe_large_payload_success"):
        series[node("w2", feature)][445:448] = np.nan
    for name in ("cp-1", "w1", "w3"):
        series[node(name, "probe_cross_node_success")][445] = 0.66  # peers drop w2's canary a window late
    full = frame_of(series)

    def ctx_at(i: int) -> RolloutContext | None:
        """What the builder would know at window i: started steps, ends only once they happened."""
        if i < 420:
            return None
        now = iso(ts(i))
        known = [
            s if s.ts_end is None or s.ts_end <= now else replace(s, ts_end=None)
            for s in steps
            if s.ts_start <= now
        ]
        upgraded = tuple(
            name for k, name in enumerate(NODES) if i > 420 + 12 * k + 2 + (3 if name == "w2" else 0)
        )
        pending = tuple(x for x in NODES if x not in upgraded)
        return context(known, upgraded=upgraded, pending=pending, started=420)

    eng = RuntimeEngine(
        [RulesDetector(), hw(seasonal_periods=period, min_history_minutes=120, history_hours=6)],
        window_seconds=STEP,
    )
    results = replay_rollout(eng, full, range(300, 520), ctx_at)
    detections = [d for found, _ in results.values() for d in found]
    assert [d for d in detections if d.risk >= 0.6] == []
    assert {action for _, action in results.values() if action is not None} == {"continue"}

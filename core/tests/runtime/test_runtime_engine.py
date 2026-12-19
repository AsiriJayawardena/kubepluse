"""Always-on evaluation: drain masking, the Detection shape (§5), the refit schedule, clean-history
fits, rollout context handling and per-detector cost."""

from __future__ import annotations

import json
import logging

import numpy as np
import pandas as pd
import pytest

from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine, evaluate
from kubepulse.runtime.frame import from_rows, normalize
from kubepulse.runtime.masking import DRAIN_GRACE_SECONDS, apply_drain_mask, drain_grace_seconds
from kubepulse.runtime.types import Detection, DetectorCost, RolloutContext
from kubepulse.service.settings import Settings
from runtimesignals import STEP, between, engine, frame_of, node, noise, probe, replay, ts

W2 = "w2"
RESTARTS = node(W2, "pod_restart_rate")
PENDING = node(W2, "pending_pods")
CLUSTER_PENDING = ("cluster", "cluster", "pending_pods")
WINDOW = node(W2, "upgrade_window")
CROSS = node("w1", "probe_cross_node_success")


def drain_scenario(*, masked: bool) -> dict[tuple[str, str, str], np.ndarray]:
    """3 h of quiet churn, then a drain of w2 in windows 190-199 with restarts and pending pods."""
    n = 230
    restarts, pending, cluster = np.zeros(n), np.zeros(n), np.zeros(n)
    restarts[191:200] = 6.0
    pending[191:200] = 5.0
    cluster[191:201] = 8.0
    window = np.zeros(n)
    window[190:200] = 1.0  # cordoned at 190, uncordoned at 200
    series = {RESTARTS: restarts, PENDING: pending, CLUSTER_PENDING: cluster}
    if masked:
        series[WINDOW] = window
    return series


# ---------------------------------------------------------------- drain masking


def test_churn_during_a_drain_window_is_masked() -> None:
    eng = engine()
    results = replay(eng, frame_of(drain_scenario(masked=True)), range(180, 230))
    assert [d for found in results.values() for d in found] == []


def test_the_same_churn_without_a_drain_window_is_detected() -> None:
    eng = engine()
    results = replay(eng, frame_of(drain_scenario(masked=False)), range(180, 230))
    entities = {(d.detector, d.entity) for found in results.values() for d in found if d.risk >= 0.6}
    assert ("holt-winters", W2) in entities
    assert ("holt-winters", "cluster") in entities


def test_mask_covers_the_grace_period_after_uncordon_and_only_churn() -> None:
    frame = frame_of(
        {
            WINDOW: [1.0, 1.0, 0.0, 0.0, 0.0, 0.0],
            RESTARTS: [5.0] * 6,
            node(W2, "probe_dns_success"): [1.0] * 6,
            node("w3", "pending_pods"): [2.0] * 6,
            CLUSTER_PENDING: [9.0] * 6,
        }
    )
    masked = apply_drain_mask(frame)
    kept = {(r.entity, r.feature, int((r.ts.timestamp() - ts(0)) // STEP)) for r in masked.itertuples()}
    grace = DRAIN_GRACE_SECONDS // STEP  # 2 windows
    # w2 churn: masked at 0-1 (window open) and for 2 windows after (2, 3); back at 4.
    assert {i for e, f, i in kept if (e, f) == (W2, "pod_restart_rate")} == set(range(2 + grace, 6))
    assert {i for e, f, i in kept if f == "probe_dns_success"} == set(range(6))  # not churn
    # Another node's churn too: w2's evicted pods land there (data-formats §5).
    assert {i for e, f, i in kept if e == "w3"} == set(range(2 + grace, 6))
    assert {i for e, f, i in kept if e == "cluster"} == set(range(2 + grace, 6))  # any node draining
    assert "upgrade_window" not in set(masked["feature"])


def evicted_churn(start: int) -> dict[tuple[str, str, str], np.ndarray]:
    """w2 drains in windows 190-199 (only w2 has a mask input); w3, which is not drained, shows
    restarts and pending pods from window `start` for 10 windows."""
    n = 240
    window = np.zeros(n)
    window[190:200] = 1.0
    restarts, pending = np.zeros(n), np.zeros(n)
    restarts[start : start + 10] = 6.0
    pending[start : start + 10] = 5.0
    return {
        WINDOW: window,
        RESTARTS: np.zeros(n),
        node("w3", "pod_restart_rate"): restarts,
        node("w3", "pending_pods"): pending,
    }


def test_churn_on_another_node_during_a_drain_raises_nothing() -> None:
    # The drained node's pods are evicted and land on w3 (data-formats §5, "Drain masking inputs").
    results = replay(engine(), frame_of(evicted_churn(191)), range(180, 240))
    assert [d for found in results.values() for d in found] == []


def test_churn_after_the_grace_and_the_rate_window_is_detected() -> None:
    # The mask ends at 199; grace (2 windows) plus the rate window (2 windows) is over by 203.
    results = replay(engine(), frame_of(evicted_churn(205)), range(180, 240))
    found = {(i, d.entity) for i, ds in results.items() for d in ds if d.risk >= 0.6}
    assert {i for i, entity in found if entity == "w3"} == set(range(206, 215))
    assert {entity for _, entity in found} == {"w3"}


def test_the_churn_grace_is_at_least_the_rate_window() -> None:
    assert drain_grace_seconds(15) == DRAIN_GRACE_SECONDS == 120
    assert drain_grace_seconds(60) == 120
    assert drain_grace_seconds(300) == 600  # rate() over 600 s: a row 300 s after the drain still holds it
    mask = [1.0] + [0.0] * 11
    frame = frame_of({WINDOW: mask, node("w3", "pending_pods"): [4.0] * 12})  # a 60 s grid
    kept = apply_drain_mask(frame, grace_seconds=drain_grace_seconds(300))
    assert [int((r.ts.timestamp() - ts(0)) // STEP) for r in kept.itertuples()] == [11]


def test_core_drain_state_masks_like_the_agent_window() -> None:
    frame = frame_of({node(W2, "drain_state"): [1.0], RESTARTS: [5.0]})
    assert apply_drain_mask(frame).empty


# ---------------------------------------------------------------- Detection shape


def test_detection_matches_the_spec_shape() -> None:
    values = probe(200, seed=1)
    values[190:] = 0.2
    eng = engine()
    results = replay(eng, frame_of({CROSS: values}), range(180, 192))
    detections = results[191]
    assert {d.detector for d in detections} == {"rules", "holt-winters"}
    for detection in detections:
        document = detection.to_dict()
        assert list(document) == [
            "id",
            "ts",
            "detector",
            "mode",
            "entity_kind",
            "entity",
            "risk",
            "contributing_signals",
            "explanation",
            "rollout_id",
            "step_id",
        ]
        assert document["id"].startswith("d_")
        assert len(document["id"]) == 18
        assert document["ts"] == "2025-12-15T13:11:00Z"
        assert document["mode"] == "baseline"
        assert (document["entity_kind"], document["entity"]) == ("node", "w1")
        assert 0.6 <= document["risk"] <= 1.0
        assert document["rollout_id"] is None
        assert document["step_id"] is None
        (signal,) = document["contributing_signals"]
        assert set(signal) == {"feature", "entity", "delta", "weight"}
        assert signal["feature"] == "probe_cross_node_success"
        assert signal["entity"] == "w1"
        assert signal["delta"] < 0
        json.dumps(document)
    # Most severe first.
    assert [d.risk for d in detections] == sorted((d.risk for d in detections), reverse=True)


def test_low_risk_scores_are_not_reported() -> None:
    class Weak:
        name = "weak"
        modes = frozenset({"baseline"})

        def fit(self, history: pd.DataFrame, *, seed: int) -> None:
            return None

        def score(self, window: pd.DataFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
            return [
                Detection("d_1", "t", "weak", "baseline", "node", "w1", 0.29, (), "x"),
                Detection("d_2", "t", "weak", "baseline", "node", "w2", 0.3, (), "y"),
            ]

        def cost(self) -> DetectorCost:
            return DetectorCost()

    found = evaluate(frame_of({CROSS: [1.0]}), detectors=[Weak()])
    assert [d.entity for d in found] == ["w2"]


def test_evaluate_is_pure() -> None:
    values = probe(200, seed=2)
    values[190:] = 0.3
    eng = engine()
    eng.fit(frame_of({CROSS: values[:180]}), now=ts(179))
    window = frame_of({CROSS: values[180:195]}, start=180)
    first = [d.to_dict() for d in evaluate(window, detectors=eng.detectors)]
    second = [d.to_dict() for d in evaluate(window, detectors=eng.detectors)]
    assert first
    assert first == second


def test_with_a_rollout_context_always_on_detections_outside_its_steps_stay_untied(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ctx = RolloutContext("r_1", "kubeadm", "1.33", "1.34", "2025-12-15T10:00:00Z")
    frame = frame_of({CROSS: [0.0]})
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.engine"):
        found = evaluate(frame, ctx, detectors=[RulesDetector()])
    assert [(d.rollout_id, d.step_id) for d in found] == [(None, None)]
    assert caplog.records == []
    assert evaluate(frame, None, detectors=[RulesDetector()]) == found


def test_without_baseline_mode_always_on_evaluation_is_empty() -> None:
    assert evaluate(frame_of({CROSS: [0.0]}), detectors=[RulesDetector()], modes=["step", "cohort"]) == []


def test_a_failing_detector_does_not_stop_the_others() -> None:
    class Broken(RulesDetector):
        name = "broken"

        def score(self, window: pd.DataFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
            raise RuntimeError("boom")

    eng = RuntimeEngine([Broken(), RulesDetector()], window_seconds=STEP)
    found = eng.evaluate(frame_of({CROSS: [0.0]}))
    assert [d.detector for d in found] == ["rules"]
    assert eng.errors == {"broken": "RuntimeError"}
    with pytest.raises(RuntimeError):
        evaluate(frame_of({CROSS: [0.0]}), detectors=[Broken()])


# ---------------------------------------------------------------- schedule and clean history


def test_refit_schedule_and_spans_follow_the_params() -> None:
    eng = engine(refit_minutes=30, history_hours=24)
    assert eng.refit_due(ts(0))
    assert eng.history_seconds() == 24 * 3600
    assert eng.lookback_seconds() == 30 * 60 + 2 * STEP
    assert eng.fit(frame_of({CROSS: probe(180, seed=3)}), now=ts(179)) == ["holt-winters"]
    assert not eng.refit_due(ts(179 + 29))
    assert eng.refit_due(ts(179 + 30))
    assert eng.fit(frame_of({CROSS: probe(180, seed=3)}), now=ts(180)) == []
    rules_only = RuntimeEngine([RulesDetector()], window_seconds=STEP)
    assert not rules_only.refit_due(ts(0))
    assert rules_only.lookback_seconds() == 2 * STEP


def test_flagged_points_are_kept_out_of_the_next_fit() -> None:
    values = 0.3 + noise(400, 0.005, 4)
    values[250:] = 0.9  # a lasting fault
    key = node("w1", "cpu_saturation")
    eng = engine(refit_minutes=60)
    full = frame_of({key: values})
    replay(eng, full, range(180, 330))
    detector = eng.detectors[1]
    assert isinstance(detector, HoltWintersDetector)
    model = detector.models[key]
    # The refit at 300 left out the flagged windows (250 on) and the newest one, so the model
    # still expects ~0.3 and keeps detecting the fault.
    assert model.fit_end == ts(249)
    assert model.state.level == pytest.approx(0.3, abs=0.05)
    later = replay(eng, full, range(330, 335))
    assert all(any(d.detector == "holt-winters" for d in found) for found in later.values())


def test_fit_masks_drains_and_passes_run_ids_to_the_metadata(tmp_path: object) -> None:
    detector = HoltWintersDetector(window_seconds=STEP)
    eng = RuntimeEngine([detector], window_seconds=STEP)
    history = frame_of(drain_scenario(masked=True))
    history.attrs["run_ids"] = ["control-1"]
    eng.fit(history, now=ts(229))
    restarts = detector.models[RESTARTS]
    assert restarts.status == "constant"  # the drain spike never reached the fit
    assert detector.metadata(history)["fit_runs"] == ["control-1"]


def test_from_settings_builds_the_default_detectors(tmp_path: object) -> None:
    eng = RuntimeEngine.from_settings(Settings().intelligence.runtime, cluster="kind")
    assert [d.name for d in eng.detectors] == ["rules", "holt-winters", "isolation-forest"]
    assert [d.name for d in eng.mode_detectors] == ["mean-shift", "did"]
    assert eng.window_seconds == 60
    assert eng.investigate == 0.6
    assert (eng.recommender.pause, eng.recommender.raise_windows, eng.recommender.clear_windows) == (
        0.8,
        2,
        5,
    )
    assert eng.rollout.end_grace_seconds == 600
    assert eng.rollout.weights == {"step": 1.0, "cohort": 1.0, "baseline": 0.75}
    assert eng.history_seconds() == 72 * 3600
    assert set(eng.costs()) == {"rules", "holt-winters", "isolation-forest"}  # mode methods: once they score
    assert eng.fit_steps() == eng.detectors[1].fit_steps()  # type: ignore[attr-defined]  # holt-winters' grid


def test_lookback_with_a_rollout_reaches_the_reference_before_its_start() -> None:
    eng = engine(refit_minutes=60)
    ctx = RolloutContext("r_1", "kubeadm", "1.33", "1.34", "2025-12-15T10:00:00Z")
    assert eng.lookback_seconds(ctx, ts(20)) == 60 * 60 + 2 * STEP  # the refit span is longer
    assert eng.lookback_seconds(ctx, ts(300)) == 300 * STEP + 31 * STEP
    assert eng.lookback_seconds(ctx, ts(10_000)) == 24 * 3600
    assert eng.lookback_seconds() == 60 * 60 + 2 * STEP


def test_frames_are_normalised_once_and_reused() -> None:
    frame = from_rows([(ts(0), "node", "w1", "probe_dns_success", 1.0)])
    assert frame.attrs["kubepulse.normalized"] is True
    raw = pd.DataFrame(
        {
            "ts": pd.to_datetime([ts(1), ts(0), ts(0)], unit="s", utc=True),
            "entity_kind": ["node"] * 3,
            "entity": ["w1"] * 3,
            "feature": ["probe_dns_success"] * 3,
            "value": [1.0, np.nan, 0.5],
        }
    )
    clean = normalize(raw)
    assert clean["value"].tolist() == [0.5, 1.0]
    assert between(clean, ts(0) - 1, ts(1)).attrs["kubepulse.normalized"] is True
    with pytest.raises(ValueError, match="missing value"):
        normalize(raw.drop(columns=["value"]))

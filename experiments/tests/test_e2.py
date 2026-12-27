"""E2 scoring on synthetic run directories, the schedule, the replacement rule and the detectors gate."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from experiments.common import gates
from experiments.e2 import analyze, run

REPO = Path(__file__).resolve().parents[2]
CONFIG = run.load_config()
T0 = datetime(2027, 1, 5, 12, 0, tzinfo=UTC).timestamp()  # the action
NODE = "kubepulse-default-worker2"
STEPS = [
    {"id": "s_cp", "kind": "cp_upgrade", "node": "cp", "ts_start": "2027-01-05T11:58:00Z"},
    {"id": "s_late", "kind": "cp_upgrade", "node": "cp", "ts_start": "2027-01-05T12:05:00Z"},
    {"id": "s_node", "kind": "node_upgrade", "node": NODE, "ts_start": "2027-01-05T11:40:00Z"},
]


def iso(offset: float) -> str:
    return datetime.fromtimestamp(T0 + offset, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def det(offset: float, detector: str = "rules", mode: str = "baseline", **kw: Any) -> dict[str, Any]:
    feature = kw.pop("feature", "probe_large_payload_success")
    base = {
        "id": f"d_{detector}_{mode}_{offset}",
        "ts": iso(offset),
        "evaluated_at": iso(offset + 30),
        "detector": detector,
        "mode": mode,
        "entity_kind": "node",
        "entity": NODE,
        "risk": 1.0,
        "contributing_signals": [{"feature": feature}],
        "rollout_id": "r_1" if mode in ("cohort", "step") else None,
    }
    return {**base, **kw}


def write_run(
    repo: Path,
    scenario: str,
    run_id: str,
    mode: str,
    *,
    dets: list[dict[str, Any]] | None = None,
    history: list[dict[str, Any]] | None = None,
    incidents: list[dict[str, Any]] | None = None,
    result: dict[str, Any] | None = None,
    models: bool = True,
    steps: list[dict[str, Any]] | None = None,
) -> Path:
    d = run.run_dir(CONFIG, scenario, run_id, repo)
    export = d / "artifacts" / "runtime-export"
    (d / "artifacts" / "warmup").mkdir(parents=True)
    export.mkdir(parents=True)
    fault = mode == "fault"
    ok = {"reportable": True, "impact_observed": fault, "impact_expected": fault}
    (d / "result.json").write_text(json.dumps({**ok, **(result or {})}), encoding="utf-8")
    events = [("warmup_start", -4 * 3600), ("warmup_done", -600), ("inject", 0)]
    events += [("impact", 20)] if fault else []
    (d / "events.jsonl").write_text(
        "".join(json.dumps({"event": e, "ts": iso(o)}) + "\n" for e, o in events), encoding="utf-8"
    )
    gt = {"window_s": 900, "status": "pass", "evidence": {"pod_nodes": [NODE]}}
    (d / "ground-truth.json").write_text(json.dumps(gt), encoding="utf-8")
    if scenario == "S4":
        (d / "artifacts" / "s4-setup.json").write_text(json.dumps({"node": NODE}), encoding="utf-8")
    line = {n: {"can_score": models} for n in analyze.MODEL_DETECTORS}
    (d / "artifacts" / "warmup" / "models.jsonl").write_text(
        json.dumps({"ts": iso(-3 * 3600), **{n: {"can_score": False} for n in line}})
        + "\n"
        + json.dumps({"ts": iso(-3600), **line})
        + "\n",
        encoding="utf-8",
    )
    (export / "detections.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in dets or []), encoding="utf-8"
    )
    (export / "incidents.json").write_text(json.dumps(incidents or []), encoding="utf-8")
    rollouts = (
        [
            {
                "id": "r_1",
                "context": {"started_at": iso(-1200), "steps": STEPS if steps is None else steps},
                "history": history or [],
            }
        ]
        if scenario in ("S1", "S4")
        else []
    )
    (export / "rollouts.json").write_text(json.dumps(rollouts), encoding="utf-8")
    return d


def scored(repo: Path, scenario: str, run_id: str, mode: str) -> dict[str, Any]:
    directory = run.run_dir(CONFIG, scenario, run_id, repo)
    planned = {"id": run_id, "scenario": scenario, "mode": mode}
    return analyze.score_run(analyze.load_run(directory), planned, CONFIG)


# ---------------------------------------------------------------- schedule and replacement


def test_incidents_opened_in_healthy_time_are_listed(tmp_path: Path) -> None:
    def incident(offset: float) -> dict[str, Any]:
        entity = {"kind": "workload", "key": f"apps/Deployment/x/w{offset:.0f}"}
        return {"opened_at": iso(offset), "entity": entity, "type": "crash_loop", "severity": "medium"}

    incidents = [incident(o) for o in (60, -3600, -5 * 3600)]
    # Never the one before the warm-up; the one after the action only in a control run.
    for mode, keys in (
        ("fault", ["apps/Deployment/x/w-3600"]),
        ("control", ["apps/Deployment/x/w-3600", "apps/Deployment/x/w60"]),
    ):
        write_run(tmp_path, "S7", f"e2-s7-{mode}-1", mode, incidents=incidents)
        got = scored(tmp_path, "S7", f"e2-s7-{mode}-1", mode)["healthy_incidents"]
        assert [i["entity"] for i in got["incidents"]] == keys
        assert got["exposure_h"] == pytest.approx(4 if mode == "fault" else 4.25)


def test_every_run_gets_the_warm_up_and_the_background_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    def fake(command: list[str], **kw: Any) -> Any:
        seen.update(kw["env"])
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr(run.subprocess, "run", fake)
    monkeypatch.setattr(run, "REPO", tmp_path)
    monkeypatch.setattr(run, "run_dir", lambda *a, **kw: tmp_path / "out")
    planned = {"id": "e2-s7-fault-1", "scenario": "S7", "mode": "fault"}
    for wanted, value in ((True, "1"), (False, "0")):
        run.execute({**CONFIG, "background_load": wanted}, planned, warmup_s=14400)
        assert (seen["KP_BACKGROUND_LOAD"], seen["KP_WARMUP_S"]) == (value, "14400")
    assert CONFIG["background_load"] is True


def test_schedule_is_three_by_two_by_five_and_balanced() -> None:
    runs = [(s["slot"], i, r) for s in CONFIG["schedule"] for i, r in enumerate(s["runs"])]
    ids = [r["id"] for _, _, r in runs]
    assert len(ids) == len(set(ids)) == 30
    assert all(len({r["scenario"] for r in s["runs"]}) == 3 for s in CONFIG["schedule"])
    conditions: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for slot, position, r in runs:
        assert r["id"].startswith(f"e2-{r['scenario'].lower()}-{r['mode']}-")
        conditions.setdefault((r["scenario"], r["mode"]), []).append((slot, position))
    assert set(conditions) == {(s, m) for s in ("S1", "S4", "S5", "S7", "S8") for m in ("fault", "control")}
    for places in conditions.values():
        assert sorted(p for _, p in places) == [0, 1, 2]  # once in each position
        assert len({s for s, _ in places}) == 3  # on three machines


def test_s1_runs_live_on_its_own_sandbox_cluster() -> None:
    assert CONFIG["scenarios"]["S1"]["env"] == {"S1_LIVE": "1"}
    both = run.contexts(CONFIG, [{"scenario": "S1"}, {"scenario": "S7"}])
    assert both == ["kind-kubepulse-calico-rr", "kind-kubepulse-default"]
    patterns = gates.load_sandbox_patterns(REPO)
    assert all(gates.gate_sandbox_context(REPO, mutating=True, context=c).passed for c in both), patterns


def test_replacement_rule_never_reads_a_detection() -> None:
    good = {"reportable": True, "impact_observed": True, "impact_expected": True}
    assert run.needs_replacement({**good, "ground_truth": {"status": "fail"}}) is None
    assert "not reportable" in str(run.needs_replacement({**good, "reportable": False}))
    assert "expected effect" in str(run.needs_replacement({**good, "impact_observed": False}))
    assert run.needs_replacement(None)


def test_leaked_files_finds_the_token(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "log").write_text("Bearer tok-123\n", encoding="utf-8")
    (tmp_path / "clean").write_text("nothing\n", encoding="utf-8")
    assert run.leaked_files(tmp_path, "tok-123") == ["a/log"]


# ---------------------------------------------------------------- matching and time to detect


def test_s4_scores_both_detectors_from_when_core_knew(tmp_path: Path) -> None:
    history = [
        {"ts": iso(-60), "action": "continue", "reasons": []},
        {"ts": iso(300), "action": "pause", "reasons": ["d_did_cohort_240"]},
    ]
    write_run(tmp_path, "S4", "r", "fault", dets=[det(60), det(240, "did", "cohort")], history=history)
    s = scored(tmp_path, "S4", "r", "fault")
    rules, did = s["pairs"]["rules/baseline"], s["pairs"]["did/cohort"]
    assert (rules["ttd_s"], rules["ttd_window_s"], rules["lead_s"]) == (90, 60, -70)
    assert did["ttd_s"] == 270
    assert s["first_raise_s"] == 300
    v = analyze.verdicts([s], CONFIG)
    assert v["H2a"]["holds"] is False  # the static rule was faster
    assert v["H2b"]["holds"] is True
    assert v["H2c"]["holds"] is True


@pytest.mark.parametrize(
    "bad",
    [
        det(60, entity="kubepulse-default-worker"),  # another node
        det(60, feature="cpu_saturation"),  # another feature
        det(60, risk=0.55),  # below investigate
        det(-60),  # the window ended before the action
        det(890),  # known 20 s after the matching window closed
    ],
)
def test_s4_non_matches(tmp_path: Path, bad: dict[str, Any]) -> None:
    write_run(tmp_path, "S4", "r", "fault", dets=[bad])
    assert scored(tmp_path, "S4", "r", "fault")["pairs"]["rules/baseline"]["detected"] is False


def step(offset: float, step_id: str = "s_cp") -> dict[str, Any]:
    on = {"entity": "cluster", "entity_kind": "cluster", "feature": "probe_cross_node_success"}
    return det(offset, "mean-shift", "step", step_id=step_id, **on)


def test_s1_step_mode_must_name_the_control_plane_step(tmp_path: Path) -> None:
    raised = [{"ts": iso(180), "action": "pause", "reasons": ["d_mean-shift_step_120"]}]
    base = det(60, feature="probe_cross_node_success", entity="any")
    write_run(tmp_path, "S1", "ok", "fault", dets=[base, step(120)], history=raised)
    s = scored(tmp_path, "S1", "ok", "fault")
    assert s["expected_steps"] == ["s_cp"]  # not the later step, not the kubelet's
    assert s["pairs"]["rules/baseline"]["ttd_s"] == 90
    found = s["pairs"]["mean-shift/step"]
    assert (found["ttd_s"], found["step_correct"]) == (150, True)
    v = analyze.verdicts([s], CONFIG)
    assert v["H2a"]["holds"] is None  # H2a is about cohorts: S4 only
    assert v["H2b"]["holds"] is True
    write_run(tmp_path, "S1", "wrong", "fault", dets=[step(120, "s_node")], history=raised)
    wrong = scored(tmp_path, "S1", "wrong", "fault")
    assert wrong["pairs"]["mean-shift/step"]["step_correct"] is False
    assert analyze.verdicts([wrong], CONFIG)["H2b"]["holds"] is False
    alarm = [{"ts": iso(60), "action": "investigate", "reasons": []}]
    write_run(tmp_path, "S1", "c", "control", history=alarm)
    assert analyze.verdicts([scored(tmp_path, "S1", "c", "control")], CONFIG)["H2c"]["holds"] is False


@pytest.mark.parametrize(("late_s", "right"), [(3, True), (45, True), (60, True), (61, False)])
def test_s1_an_upgrade_recorded_just_after_the_action_is_still_the_upgrade(
    tmp_path: Path, late_s: int, right: bool
) -> None:
    """The upgrade restarts the only API server, so core can record its step after the action."""
    raised = [{"ts": iso(180), "action": "pause", "reasons": ["d_mean-shift_step_120"]}]
    steps = [{"id": "s_cp", "kind": "cp_upgrade", "node": "cp", "ts_start": iso(late_s)}]
    write_run(tmp_path, "S1", "late", "fault", dets=[step(120)], history=raised, steps=steps)
    s = scored(tmp_path, "S1", "late", "fault")
    assert s["pairs"]["mean-shift/step"]["step_correct"] is right
    assert analyze.verdicts([s], CONFIG)["H2b"]["holds"] is right


def test_a_cluster_detection_matches_s1_only(tmp_path: Path) -> None:
    write_run(tmp_path, "S5", "r", "fault", dets=[{**step(60), "detector": "rules", "mode": "baseline"}])
    assert scored(tmp_path, "S5", "r", "fault")["pairs"]["rules/baseline"]["detected"] is False


def test_rollout_pairs_apply_to_upgrade_scenarios_only(tmp_path: Path) -> None:
    write_run(tmp_path, "S5", "r", "fault", dets=[det(60, feature="probe_dns_success", entity="any")])
    pairs = scored(tmp_path, "S5", "r", "fault")["pairs"]
    assert pairs["rules/baseline"]["detected"] is True
    assert "detected" not in pairs["did/cohort"]
    assert pairs["did/cohort"]["could_score"] is False


def test_s8_is_scored_by_its_incident_and_a_tied_detection_breaks_h2d(tmp_path: Path) -> None:
    inc = {"entity": {"key": "apps/Deployment/s8/s8-web"}, "type": "probe_failure", "opened_at": iso(125)}
    write_run(tmp_path, "S8", "ok", "fault", incidents=[{**inc, "cause": {"change_id": "c_1"}}])
    s = scored(tmp_path, "S8", "ok", "fault")
    assert all("detected" not in p for p in s["pairs"].values())
    assert s["incident"]["opened_after_s"] == 125
    assert s["incident"]["type_correct"]
    assert analyze.verdicts([s], CONFIG)["H2d"]["holds"] is True
    write_run(tmp_path, "S8", "tied", "fault", dets=[det(60, rollout_id="r_9")])
    assert analyze.verdicts([scored(tmp_path, "S8", "tied", "fault")], CONFIG)["H2d"]["holds"] is False


# ---------------------------------------------------------------- false alarms


def test_false_alarms_count_episodes_in_healthy_time_only(tmp_path: Path) -> None:
    dets = [det(-7200), det(-7140), det(-6000), det(-3000, "holt-winters"), det(60)]
    write_run(tmp_path, "S4", "f", "fault", dets=dets)
    write_run(tmp_path, "S4", "c", "control", dets=[det(60), det(5000)])
    f = scored(tmp_path, "S4", "f", "fault")["pairs"]
    assert len(f["rules/baseline"]["false_alarms"]["episodes"]) == 2  # two windows, one episode; one more
    assert f["rules/baseline"]["false_alarms"]["exposure_h"] == 4
    # holt-winters could score from the first poll that saw its models, an hour before the action
    assert f["holt-winters/baseline"]["false_alarms"]["exposure_h"] == 1
    c = scored(tmp_path, "S4", "c", "control")["pairs"]["rules/baseline"]
    assert c["false_alarms"]["exposure_h"] == 4.25
    assert len(c["false_alarms"]["episodes"]) == 1


def test_a_detector_without_models_has_no_exposure(tmp_path: Path) -> None:
    write_run(tmp_path, "S7", "r", "fault", models=False)
    row = scored(tmp_path, "S7", "r", "fault")["pairs"]["isolation-forest/baseline"]
    assert row["could_score"] is False
    assert row["false_alarms"]["exposure_h"] == 0


def test_a_raised_recommendation_in_a_healthy_rollout_breaks_h2c(tmp_path: Path) -> None:
    history = [{"ts": iso(-600), "action": "investigate", "reasons": []}]
    write_run(tmp_path, "S4", "r", "control", history=history)
    assert analyze.verdicts([scored(tmp_path, "S4", "r", "control")], CONFIG)["H2c"]["holds"] is False


# ---------------------------------------------------------------- every run


def test_analyze_uses_the_replacement_and_lists_the_excluded_run(tmp_path: Path) -> None:
    write_run(tmp_path, "S7", "e2-s7-fault-1", "fault", result={"reportable": False})
    dets = [det(120, feature="oom_kills_rate")]
    write_run(tmp_path, "S7", "e2-s7-fault-1-r1", "fault", dets=dets)
    m = analyze.analyze(CONFIG, tmp_path)
    assert [r["id"] for r in m["runs"]] == ["e2-s7-fault-1-r1"]
    reasons = {e["id"]: e["reason"] for e in m["excluded"]}
    assert "not reportable" in reasons["e2-s7-fault-1"]
    assert reasons["e2-s4-fault-1"] == "not run"
    row = next(r for r in m["recall"] if r["scenario"] == "S7" and r["pair"] == "rules/baseline")
    assert (row["detected"], row["runs"], row["ttd_s"]["median"]) == (1, 1, 150)


def test_prom_value_matches_labels_exactly() -> None:
    text = 'a_sum 3.0\nb_total{result="ok"} 7\nb_total{result="late"} 2\n'
    assert analyze.prom_value(text, "a_sum") == 3
    assert analyze.prom_value(text, "b_total", result="late") == 2
    assert analyze.prom_value(text, "b_total") is None


# ---------------------------------------------------------------- the detectors gate


def test_frozen_detectors_equal_the_chart_defaults() -> None:
    frozen = yaml.safe_load((REPO / gates.E2_DETECTORS_REL).read_text(encoding="utf-8"))
    chart = yaml.safe_load((REPO / gates.E2_CHART_VALUES_REL).read_text(encoding="utf-8"))
    assert frozen["runtime"] == chart["intelligence"]["runtime"]
    assert frozen["runtime"]["thresholds"] == CONFIG["thresholds"]


def test_frozen_detectors_gate(git_repo) -> None:  # type: ignore[no-untyped-def]
    detectors = "fit_run_ids: []\nruntime: {windowSeconds: 60}\n"
    digest = gates._sha256_text(detectors)
    files = {
        gates.E2_DETECTORS_REL: detectors,
        gates.E2_CHART_VALUES_REL: "intelligence: {runtime: {windowSeconds: 60}}\n",
        gates.E2_CONFIG_REL: "schedule: [{slot: 1, runs: [{id: e2-a}]}]\n",
        gates.PREREG_REL: f"## E2: runtime\n\nsha256 `{digest}`\n",
    }
    repo = git_repo(files, "frozen")
    assert gates.gate_frozen_detectors(repo).passed
    (repo / gates.E2_CHART_VALUES_REL).write_text("intelligence: {runtime: {windowSeconds: 30}}\n")
    assert "differs" in gates.gate_frozen_detectors(repo).detail
    (repo / gates.E2_CHART_VALUES_REL).write_text(files[gates.E2_CHART_VALUES_REL])
    (repo / gates.E2_DETECTORS_REL).write_text("fit_run_ids: [e2-a]\nruntime: {windowSeconds: 60}\n")
    assert "does not name" in gates.gate_frozen_detectors(repo).detail
    overlap = (repo / gates.E2_DETECTORS_REL).read_text()
    git_repo({gates.PREREG_REL: f"## E2: runtime\n\n{gates._sha256_text(overlap)}\n"}, "names it")
    assert "evaluation runs" in gates.gate_frozen_detectors(repo).detail


def test_summary_tables_from_final_slots(tmp_path: Path) -> None:
    from experiments import summarize
    from experiments.e2 import tables

    history = [{"ts": iso(300), "action": "pause", "reasons": ["d_did_cohort_240"]}]
    dets = [det(60), det(240, "did", "cohort"), det(-7200)]
    write_run(tmp_path, "S4", "e2-s4-fault-1", "fault", dets=dets, history=history)
    slot = tmp_path / "results" / "e2" / "final" / "slot-7"
    slot.mkdir(parents=True)
    (slot / "manifest.json").write_text(json.dumps({"mode": "final", "slot": 7}), encoding="utf-8")
    row = {"id": "e2-s4-fault-1", "duration_s": 16200}
    (slot / "runs.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    root = slot.parent
    assert summarize.run_mode("e2", root) == "final"
    out = tmp_path / "s"
    tables.summarize_e2(root, out, adjudication=None, command="test")
    paired = (out / "e2-ttd-paired.csv").read_text(encoding="utf-8")
    assert "e2-s4-fault-1,did/cohort,+180" in paired
    assert "rules/baseline" in (out / "e2-alarm-episodes.csv").read_text(encoding="utf-8")
    assert (out / "e2-runs.csv").read_text(encoding="utf-8").endswith(",270\n")  # minutes
    assert (out / "e2-excluded.csv").read_text(encoding="utf-8").count("not run") == 29
    provenance = json.loads((out / "e2-recall.provenance.json").read_text(encoding="utf-8"))
    assert provenance["run_ids"] == ["e2-s4-fault-1"]

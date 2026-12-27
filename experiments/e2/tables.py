"""E2's tables for `results/summary/e2/`, from the final slots and their runs (PREREG E2.5 to E2.9)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from experiments.common.gates import PREREG_REL, git
from experiments.common.manifest import read_jsonl, sha256_file
from experiments.common.tables import Table, fmt_ci, fmt_float
from experiments.e2.analyze import analyze, read_json
from experiments.e2.run import CONFIG, load_config

STATEMENTS = {
    "H2a": "S4 fault: cohort mode matches sooner than the static rules",
    "H2b": "S1 and S4 fault: the recommendation rises within 900 s for the right node or step",
    "H2c": "S1 and S4: no raised recommendation while the upgrade is healthy",
    "H2d": "S5, S7 and S8: nothing is attributed to an upgrade",
}


def final_slots(root: Path) -> list[Path]:
    """The slot directories of a final evaluation, in slot order."""
    slots = [p for p in root.glob("slot-*") if (p / "manifest.json").is_file()]
    return sorted(slots, key=lambda p: int(p.name.removeprefix("slot-")))


def _s(value: float | None) -> str:
    return "" if value is None else f"{value:.0f}"


def _range(s: dict[str, Any]) -> str:
    """Median and range, in seconds (three runs carry no useful quartiles)."""
    return "" if not s["n"] else f"{s['median']:.0f} ({s['min']:.0f} to {s['max']:.0f})"


def _utc(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build(m: dict[str, Any], rows_by_id: dict[str, dict[str, Any]]) -> list[Table]:
    """Every table, from `analyze()`'s output and the slots' runs.jsonl rows."""
    runs, tables = m["runs"], []
    tables.append(
        Table(
            "e2-hypotheses",
            "E2: pre-registered hypotheses",
            ["Hypothesis", "Statement", "Holds", "Runs that meet it", "Runs that do not"],
            [
                [
                    name,
                    STATEMENTS[name],
                    {None: "not judged", True: "yes", False: "no"}[v["holds"]],
                    len(v["met"]),
                    ", ".join(v["not_met"]) or "none",
                ]
                for name, v in m["hypotheses"].items()
            ],
            align="llllp{5cm}",
        )
    )
    tables.append(
        Table(
            "e2-recall",
            "E2: detection per scenario, detector and mode (fault runs)",
            [
                "Scenario",
                "Detector/mode",
                "Detected",
                "Recall [95% CI]",
                "Time to detect, s: median (range)",
                "Lead time, s: median (range)",
                "Names the right step",
            ],
            [
                [
                    r["scenario"],
                    r["pair"],
                    f"{r['detected']}/{r['runs']}",
                    fmt_ci(r["recall"], r["recall_ci"]),
                    _range(r["ttd_s"]),
                    _range(r["lead_s"]),
                    "" if r["step_correct"] is None else f"{r['step_correct']}/{r['detected']}",
                ]
                for r in m["recall"]
            ],
            notes=[
                "Time to detect counts from the injected fault to the moment core had scored the window.",
                "A negative lead time means KubePulse was later than the scenario's own probe.",
            ],
            align="llrrrrr",
        )
    )
    tables.append(
        Table(
            "e2-ttd-paired",
            "E2: time to detect against the static rules in the same run",
            ["Run", "Detector/mode", "Minus rules, s"],
            [[p["run"], p["pair"], f"{p['minus_rules_s']:+.0f}"] for p in m["paired_ttd"]],
            notes=["Positive: slower than the rules. Only runs in which both detected (PREREG E2.8)."],
            align="llr",
        )
    )
    tables.append(
        Table(
            "e2-false-alarms",
            "E2: false alarms in healthy time",
            ["Detector/mode", "Healthy hours", "Alarm episodes", "Per hour", "Runs with an alarm"],
            [
                [
                    a["pair"],
                    fmt_float(a["exposure_h"], 1),
                    a["episodes"],
                    fmt_float(a["per_hour"], 3),
                    f"{a['runs_with_alarm']}/{a['runs']}",
                ]
                for a in m["false_alarms"]
            ],
        )
    )
    tables.append(
        Table(
            "e2-alarm-episodes",
            "E2: every false-alarm episode",
            ["Run", "Detector/mode", "Entity", "Start", "Windows", "Highest risk", "Features"],
            [
                [
                    r["id"],
                    name,
                    e["entity"],
                    _utc(e["start"]),
                    e["windows"],
                    fmt_float(e["max_risk"]),
                    ", ".join(e["features"]),
                ]
                for r in runs
                for name, pair in r["pairs"].items()
                for e in pair["false_alarms"]["episodes"]
            ],
            align="llllrrl",
        )
    )
    tables.append(
        Table(
            "e2-recommendation",
            "E2: recommendation in the upgrade runs",
            [
                "Run",
                "Highest while healthy",
                "Highest after the fault",
                "First raised after, s",
                "Carried by",
                "Entities named",
            ],
            [
                [
                    r["id"],
                    r["recommendation_healthy"]["max_action"],
                    (r["recommendation_after"] or {}).get("max_action"),
                    _s(r["first_raise_s"]),
                    ", ".join((r["recommendation_after"] or {}).get("pairs_behind") or []),
                    ", ".join((r["recommendation_after"] or {}).get("entities_behind") or []),
                ]
                for r in runs
                if r["rollouts"]
            ],
            align="lllrll",
        )
    )
    tables.append(
        Table(
            "e2-incidents",
            "E2: application-level incidents (product check, outside the recall table)",
            ["Run", "Opened after, s", "Type", "Right type", "Links the change", "Blames an upgrade"],
            [
                [
                    r["id"],
                    _s(r["incident"]["opened_after_s"]) or "not opened",
                    r["incident"].get("type"),
                    r["incident"].get("type_correct"),
                    r["incident"].get("linked_change"),
                    bool(r["incident"].get("during_rollout")),
                ]
                for r in runs
                if r["incident"]
            ],
            align="lrllll",
        )
    )
    healthy = [r["healthy_incidents"] for r in runs]
    tables.append(
        Table(
            "e2-healthy-incidents",
            "E2: every incident opened in healthy time (product check)",
            ["Run", "Opened", "Type", "Severity", "Entity"],
            [
                [r["id"], _utc(i["opened"]), i["type"], i["severity"], i["entity"]]
                for r in runs
                for i in r["healthy_incidents"]["incidents"]
            ],
            notes=[
                f"Healthy time watched: {fmt_float(sum(h['exposure_h'] for h in healthy), 1)} hours.",
                "Not in the false-alarm table, which counts detections.",
            ],
            align="lllll",
        )
    )
    tables.append(
        Table(
            "e2-runs",
            "E2: scored runs",
            [
                "Run",
                "Slot",
                "Impact after, s",
                "Ground-truth check",
                "Feature coverage",
                "Evaluation, s per window",
                "Model fits",
                "Windows scored",
                "Windows skipped",
                "Duration, min",
            ],
            [
                [
                    r["id"],
                    r["slot"],
                    _s(r["t_impact_s"]),
                    r["ground_truth_status"],
                    fmt_float(min((v for v in r["coverage"].values() if v is not None), default=None)),
                    fmt_float(r["cost"]["eval_s_mean"], 3),
                    _s(r["cost"]["fits"]),
                    _s(r["cost"]["windows_ok"]),
                    _s(r["cost"]["windows_skipped_metrics_store"]),
                    _s((rows_by_id.get(r["id"], {}).get("duration_s") or 0) / 60),
                ]
                for r in runs
            ],
            notes=[
                "Feature coverage: the lowest share of expected minutes with a value, over the probes.",
                "The scenario's own check can fail on a known miss that E2 does not score (S5, E2.10).",
            ],
            align="lrrlrrrrrr",
        )
    )
    tables.append(
        Table(
            "e2-excluded",
            "E2: runs that are not scored",
            ["Run", "Slot", "Reason"],
            [[e["id"], e["slot"], e["reason"]] for e in m["excluded"]],
            align="lrl",
        )
    )
    return tables


def summarize_e2(root: Path, out_dir: Path, *, adjudication: Path | None, command: str) -> list[Path]:
    """`root` is `results/e2/final`; the runs themselves are under `results/scenarios/`."""
    del adjudication  # E2 has none
    repo = root.resolve().parents[2]
    slots = final_slots(root)
    manifests = [read_json(p / "manifest.json") for p in slots]
    m = analyze(load_config(), repo)
    rows_by_id = {row["id"]: row for p in slots for row in read_jsonl(p / "runs.jsonl")}
    provenance = {
        "experiment": "E2",
        "run_ids": [r["id"] for r in m["runs"]],
        "excluded": m["excluded"],
        "slots": [{k: d.get(k) for k in ("slot", "machine", "git_sha", "git_dirty")} for d in manifests],
        "git_shas": m["git_shas"],
        "summary_git_sha": git(repo, "rev-parse", "HEAD", check=False).stdout.strip() or None,
        "tool_versions": [d.get("tool_versions") for d in manifests],
        "config_sha256": sha256_file(CONFIG),
        "detectors_sha256": sorted({str(d.get("detectors_sha256")) for d in manifests}),
        "prereg_sha256": sha256_file(repo / PREREG_REL) if (repo / PREREG_REL).is_file() else None,
        "kb_tag": None,
        "prompt_version": None,
        "models": {},
        "generated_by": command,
    }
    paths: list[Path] = []
    for table in build(m, rows_by_id):
        paths += table.write(out_dir, provenance)
    metrics = out_dir / "e2-metrics.json"
    metrics.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return [*paths, metrics]

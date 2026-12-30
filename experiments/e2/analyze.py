"""E2 scoring: from run directories to metrics (experiments/PREREG.md, E2.5 to E2.8).

Everything here is a pure function of the files a run left behind:

- `result.json` (is the run reportable, did the action have its effect), `events.jsonl` (the warm-up,
  `inject`, `impact`), `ground-truth.json` (S7: the pod's node), `artifacts/s4-setup.json` (S4: the
  upgraded node);
- `artifacts/warmup/models.jsonl`: from when holt-winters and isolation-forest could score;
- `artifacts/runtime-export/`: every detection, incident and rollout that core stored.

**Time to detect** counts from `inject` to `evaluated_at`, when core scored the window and could tell
anyone, not to the window's own end. All detectors are read the same way.

**False alarms** are detections at or above `investigate` in healthy time: from the start of the warm-up
(or from when the detector could score at all) to `inject` in every run, and on to the end of the check
window in control runs. Detections of one (pair, entity) at most `episode_gap_s` apart are one episode.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from experiments.common.manifest import read_jsonl
from experiments.common.stats import median_iqr, wilson
from experiments.e2.run import needs_replacement, run_dir

ACTIONS = {"continue": 0, "investigate": 1, "pause": 2}
MODEL_DETECTORS = ("holt-winters", "isolation-forest")  # they score only once a model exists
COVERAGE_SERIES = ("probe_success:cross_node_pod", "probe_success:dns", "probe_success:large_payload")


def ts(value: Any) -> float | None:
    """RFC 3339 to POSIX seconds, None for anything else."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def pair_name(detector: str, mode: str) -> str:
    return f"{detector}/{mode}"


def known_at(det: dict[str, Any]) -> float | None:
    return ts(det.get("evaluated_at")) or ts(det.get("ts"))


def features_of(det: dict[str, Any]) -> set[str]:
    return {str(s.get("feature")) for s in det.get("contributing_signals") or []}


# ---------------------------------------------------------------- one run


def load_run(directory: Path) -> dict[str, Any]:
    export = directory / "artifacts" / "runtime-export"
    prom = export / "core-metrics.prom"
    return {
        "id": directory.name,
        "result": read_json(directory / "result.json"),
        "manifest": read_json(directory / "manifest.json") or {},
        "events": read_jsonl(directory / "events.jsonl"),
        "ground_truth": read_json(directory / "ground-truth.json") or {},
        "s4_setup": read_json(directory / "artifacts" / "s4-setup.json") or {},
        "models": read_jsonl(directory / "artifacts" / "warmup" / "models.jsonl"),
        "detections": read_jsonl(export / "detections.jsonl"),
        "incidents": read_json(export / "incidents.json") or [],
        "rollouts": read_json(export / "rollouts.json") or [],
        "runtime_config": read_json(export / "runtime-config.json") or {},
        "series": read_jsonl(export / "series.jsonl"),
        "prom": prom.read_text(encoding="utf-8") if prom.is_file() else "",
    }


def event_ts(run: dict[str, Any], name: str) -> float | None:
    return next((ts(e.get("ts")) for e in run["events"] if e.get("event") == name), None)


def expected_entities(run: dict[str, Any], rule: dict[str, Any]) -> set[str] | None:
    """The entities a matching detection may name; None = any of the rule's kind; empty = none known."""
    kind = rule["entity"]
    if kind in ("any_node", "any_node_or_cluster"):
        return None
    if kind == "upgraded_node":
        node = run["s4_setup"].get("node")
        return {str(node)} if node else set()
    if kind == "pod_node":
        return {str(n) for n in (run["ground_truth"].get("evidence") or {}).get("pod_nodes") or []}
    return set()


def matching(
    run: dict[str, Any], rule: dict[str, Any], pair: dict[str, Any], investigate: float
) -> list[dict[str, Any]]:
    """The detections of `pair` that count as detecting this fault, earliest known first."""
    t0 = event_ts(run, "inject")
    if t0 is None:
        return []
    entities = expected_entities(run, rule)
    kinds = {"node", "cluster"} if rule["entity"] == "any_node_or_cluster" else {"node"}
    found = []
    for det in run["detections"]:
        at, window = known_at(det), ts(det.get("ts"))
        if (
            det.get("detector") == pair["detector"]
            and det.get("mode") == pair["mode"]
            and float(det.get("risk") or 0) >= investigate
            and at is not None
            and window is not None
            and window >= t0  # a window that ended before the action cannot have seen it
            and at <= t0 + rule["detect_within_s"]
            and (det.get("entity_kind") in kinds if entities is None else det.get("entity") in entities)
            and features_of(det) & set(rule["features"])
        ):
            found.append(det)
    return sorted(found, key=lambda d: (known_at(d) or 0.0, str(d.get("id"))))


def recommendation(run: dict[str, Any], start: float | None, end: float | None) -> dict[str, Any]:
    """What the watched rollouts recommended for windows ending in [start, end]."""
    rows = []
    for rollout in run["rollouts"]:
        for h in rollout.get("history") or []:
            t = ts(h.get("ts"))
            if t is None or (start is not None and t < start) or (end is not None and t > end):
                continue
            rows.append((t, str(h.get("action") or "continue"), [str(r) for r in h.get("reasons") or []]))
    rows.sort()
    raised = [r for r in rows if ACTIONS.get(r[1], 0) > 0]
    by_id = {str(d.get("id")): d for d in run["detections"]}
    behind = [by_id[i] for r in raised for i in r[2] if i in by_id]
    return {
        "windows": len(rows),
        "raised_windows": len(raised),
        "pause_windows": sum(r[1] == "pause" for r in rows),
        "max_action": max((r[1] for r in rows), key=lambda x: ACTIONS.get(x, 0), default=None),
        "first_raised_at": raised[0][0] if raised else None,
        "entities_behind": sorted({str(d.get("entity")) for d in behind}),
        "pairs_behind": sorted({pair_name(d["detector"], d["mode"]) for d in behind}),
        "steps_behind": sorted({str(d["step_id"]) for d in behind if d["mode"] == "step"}),
    }


def expected_steps(run: dict[str, Any], rule: dict[str, Any]) -> list[str]:
    """The ids of the rollout steps that this fault belongs to (S1: the control-plane upgrade).

    The step is the upgrade's own when core recorded it at most `step_recorded_within_s` after the
    action: core can write it down only when it reads the restarted API server again."""
    t0 = event_ts(run, "inject")
    latest = None if t0 is None else t0 + float(rule.get("step_recorded_within_s") or 0)
    steps = [s for r in run["rollouts"] for s in (r.get("context") or {}).get("steps") or []]
    return sorted(
        str(s.get("id"))
        for s in steps
        if s.get("kind") == rule.get("step")
        and latest is not None
        and (start := ts(s.get("ts_start"))) is not None
        and start <= latest
    )


def episodes(dets: Iterable[dict[str, Any]], gap_s: float) -> list[dict[str, Any]]:
    """Alarm episodes per entity: windows at most `gap_s` apart belong together."""
    out: list[dict[str, Any]] = []
    last: dict[str, dict[str, Any]] = {}
    for det in sorted(dets, key=lambda d: (ts(d.get("ts")) or 0.0, str(d.get("id")))):
        t, entity = ts(det.get("ts")) or 0.0, str(det.get("entity"))
        current = last.get(entity)
        if current is not None and t - current["end"] <= gap_s:
            current["end"] = t
            current["windows"] += 1
            current["max_risk"] = max(current["max_risk"], float(det["risk"]))
            current["features"] = sorted({*current["features"], *features_of(det)})
            continue
        last[entity] = {
            "entity": entity,
            "start": t,
            "end": t,
            "windows": 1,
            "max_risk": float(det["risk"]),
            "features": sorted(features_of(det)),
        }
        out.append(last[entity])
    return out


def scoring_since(run: dict[str, Any], pair: dict[str, Any]) -> float | None:
    """From when this pair could score in this run; None when it never could before the action."""
    start = event_ts(run, "warmup_start")
    if start is None:
        start = event_ts(run, "setup_done")
    if pair["needs_rollout"]:
        begins = [
            ts((r.get("context") or {}).get("started_at") or r.get("started_at")) for r in run["rollouts"]
        ]
        known = [b for b in begins if b is not None]
        start = min(known) if known else None
    if start is None or pair["detector"] not in MODEL_DETECTORS:
        return start
    armed = [ts(m.get("ts")) for m in run["models"] if (m.get(pair["detector"]) or {}).get("can_score")]
    first = min((a for a in armed if a is not None), default=None)
    return None if first is None else max(start, first)


def healthy_end(run: dict[str, Any], mode: str) -> float | None:
    """The end of the healthy time: `inject`, or the end of the check window in a control run."""
    t0 = event_ts(run, "inject")
    if t0 is None or mode == "fault":
        return t0
    return t0 + float(run["ground_truth"].get("window_s") or 0)


def false_alarms(
    run: dict[str, Any], mode: str, pair: dict[str, Any], investigate: float, gap_s: float
) -> dict[str, Any]:
    start, end = scoring_since(run, pair), healthy_end(run, mode)
    if start is None or end is None or end <= start:
        return {"exposure_h": 0.0, "episodes": []}
    dets = [
        d
        for d in run["detections"]
        if d.get("detector") == pair["detector"]
        and d.get("mode") == pair["mode"]
        and float(d.get("risk") or 0) >= investigate
        and start <= (ts(d.get("ts")) or 0.0) <= end
    ]
    return {"exposure_h": (end - start) / 3600, "episodes": episodes(dets, gap_s)}


def coverage(run: dict[str, Any], step_s: float) -> dict[str, float | None]:
    """Share of the expected minutes before the action with a value, per probe series, over the nodes."""
    start, end = event_ts(run, "warmup_start"), event_ts(run, "inject")
    if start is None or end is None or end <= start:
        return dict.fromkeys(COVERAGE_SERIES)
    expected = (end - start) / step_s
    out: dict[str, float | None] = {}
    for name in COVERAGE_SERIES:
        nodes: dict[str, set[float]] = {}
        for row in run["series"]:
            if row.get("feature") == name:
                points = {ts(p[0]) for p in row.get("points") or []}
                nodes.setdefault(str(row.get("node")), set()).update(
                    p for p in points if p is not None and start <= p <= end
                )
        shares = [min(1.0, len(points) / expected) for points in nodes.values()]
        out[name] = sum(shares) / len(shares) if shares else None
    return out


def prom_value(text: str, name: str, **labels: str) -> float | None:
    """One sample of the exported /metrics text."""
    for line in text.splitlines():
        m = re.fullmatch(re.escape(name) + r"(?:\{(.*)\})?\s+(\S+)", line.strip())
        if m and dict(re.findall(r'(\w+)="([^"]*)"', m.group(1) or "")) == labels:
            return float(m.group(2))
    return None


def cost(run: dict[str, Any]) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for kind in ("eval", "fit"):
        total = prom_value(run["prom"], f"kubepulse_core_detector_{kind}_seconds_sum")
        count = prom_value(run["prom"], f"kubepulse_core_detector_{kind}_seconds_count")
        out[f"{kind}_s_mean"] = total / count if total is not None and count else None
        out[f"{kind}s"] = count
    for result in ("ok", "late", "skipped_metrics_store", "error"):
        out[f"windows_{result}"] = prom_value(
            run["prom"], "kubepulse_core_detector_windows_total", result=result
        )
    return out


def score_incident(run: dict[str, Any], rule: dict[str, Any]) -> dict[str, Any] | None:
    """The scenario's application-level incident (reported apart from the detectors)."""
    want, t0 = rule.get("incident"), event_ts(run, "inject")
    if not want or t0 is None:
        return None
    for inc in sorted(run["incidents"], key=lambda i: str(i.get("reopened_at") or i.get("opened_at"))):
        opened = ts(inc.get("reopened_at")) or ts(inc.get("opened_at"))
        if (
            opened is not None
            and t0 <= opened <= t0 + want["within_s"]
            and (inc.get("entity") or {}).get("key") == want["entity"]
        ):
            return {
                "opened_after_s": opened - t0,
                "type": inc.get("type"),
                "type_correct": inc.get("type") == want["type"],
                "linked_change": bool((inc.get("cause") or {}).get("change_id")),
                "during_rollout": inc.get("during_rollout"),
            }
    return {"opened_after_s": None}


def healthy_incidents(run: dict[str, Any], mode: str) -> dict[str, Any]:
    """Every incident opened in healthy time, as the false alarms are counted, and that time in hours."""
    start, end = event_ts(run, "warmup_start") or event_ts(run, "setup_done"), healthy_end(run, mode)
    if start is None or end is None or end <= start:
        return {"exposure_h": 0.0, "incidents": []}
    found = [
        {
            "opened": opened,
            "entity": (inc.get("entity") or {}).get("key"),
            "type": inc.get("type"),
            "severity": inc.get("severity"),
        }
        for inc in run["incidents"]
        if (opened := ts(inc.get("opened_at"))) is not None and start <= opened <= end
    ]
    return {
        "exposure_h": (end - start) / 3600,
        "incidents": sorted(found, key=lambda i: (i["opened"], str(i["entity"]))),
    }


def score_run(run: dict[str, Any], planned: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    rule, mode = config["scenarios"][planned["scenario"]], planned["mode"]
    investigate = float(config["thresholds"]["investigate"])
    t0, t_impact = event_ts(run, "inject"), event_ts(run, "impact")
    pairs: dict[str, Any] = {}
    for pair in config["pairs"]:
        since = scoring_since(run, pair)
        row: dict[str, Any] = {
            "could_score": since is not None and t0 is not None and since < t0,
            "false_alarms": false_alarms(run, mode, pair, investigate, float(config["episode_gap_s"])),
        }
        applies = bool(rule["features"]) and (rule["rollout"] or not pair["needs_rollout"])
        if mode == "fault" and applies:
            first = next(iter(matching(run, rule, pair, investigate)), None)
            at = known_at(first) if first else None
            row["detected"] = first is not None
            row["ttd_s"] = at - t0 if at is not None and t0 is not None else None
            window = ts(first.get("ts")) if first else None
            row["ttd_window_s"] = window - t0 if window is not None and t0 is not None else None
            row["lead_s"] = t_impact - at if at is not None and t_impact is not None else None
            if first and pair["mode"] == "step":
                row["step_correct"] = str(first.get("step_id")) in expected_steps(run, rule)
        pairs[pair_name(pair["detector"], pair["mode"])] = row
    end = healthy_end(run, mode)
    after_end = None if t0 is None else t0 + float(rule["detect_within_s"])
    tied = [d for d in run["detections"] if d.get("rollout_id")]
    after = recommendation(run, t0, after_end) if mode == "fault" else None
    raised = after["first_raised_at"] if after else None
    return {
        "id": run["id"],
        "scenario": planned["scenario"],
        "mode": mode,
        "t_impact_s": t_impact - t0 if t_impact is not None and t0 is not None else None,
        "pairs": pairs,
        "recommendation_healthy": recommendation(run, None, end),
        "recommendation_after": after,
        "first_raise_s": raised - t0 if raised is not None and t0 is not None else None,
        "expected_node": sorted(expected_entities(run, rule) or []),
        "expected_steps": expected_steps(run, rule),
        "tied_detections": len(tied),
        "rollouts": len(run["rollouts"]),
        "incident": score_incident(run, rule) if mode == "fault" else None,
        "healthy_incidents": healthy_incidents(run, mode),
        "coverage": coverage(run, float(config["expected_step_s"])),
        "cost": cost(run),
        "git_sha": run["manifest"].get("git_sha"),
        "ground_truth_status": run["ground_truth"].get("status"),
    }


# ---------------------------------------------------------------- every run


def _spread(values: Sequence[float]) -> dict[str, Any]:
    s = median_iqr(values)
    return {"n": s.n, "median": s.median, "q1": s.q1, "q3": s.q3, "min": s.minimum, "max": s.maximum}


def collect(config: dict[str, Any], repo: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(scored runs, excluded runs with their reason) for the frozen schedule (PREREG E2.9)."""
    scored, excluded = [], []
    for slot in config["schedule"]:
        for planned in slot["runs"]:
            for run_id in (planned["id"], f"{planned['id']}-r1"):
                directory = run_dir(config, planned["scenario"], run_id, repo)
                if not directory.is_dir():
                    if run_id == planned["id"]:
                        excluded.append({"id": run_id, "slot": slot["slot"], "reason": "not run"})
                    continue
                run = load_run(directory)
                reason = needs_replacement(run["result"])
                if reason:
                    excluded.append({"id": run_id, "slot": slot["slot"], "reason": reason})
                    continue
                scored.append({**score_run(run, planned, config), "slot": slot["slot"]})
                break
    return scored, excluded


def aggregate(scored: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    names = [pair_name(p["detector"], p["mode"]) for p in config["pairs"]]
    recall, alarms, paired = [], [], []
    for scenario in config["scenarios"]:
        faults = [r for r in scored if r["scenario"] == scenario and r["mode"] == "fault"]
        for name in names:
            rows = [r["pairs"][name] for r in faults if "detected" in r["pairs"][name]]
            if not rows:
                continue
            hits = [r for r in rows if r["detected"]]
            w = wilson(len(hits), len(rows))
            recall.append(
                {
                    "scenario": scenario,
                    "pair": name,
                    "detected": len(hits),
                    "runs": len(rows),
                    "could_score": sum(r["could_score"] for r in rows),
                    "recall": w.estimate,
                    "recall_ci": [w.low, w.high],
                    "ttd_s": _spread([r["ttd_s"] for r in hits]),
                    "lead_s": _spread([r["lead_s"] for r in hits if r["lead_s"] is not None]),
                    "step_correct": sum(r["step_correct"] for r in hits) if name.endswith("/step") else None,
                }
            )
        for r in faults:
            base = r["pairs"]["rules/baseline"].get("ttd_s")
            for name in names[1:]:
                other = r["pairs"][name].get("ttd_s")
                if base is not None and other is not None:
                    paired.append({"run": r["id"], "pair": name, "minus_rules_s": other - base})
    for name in names:
        rows = [r["pairs"][name]["false_alarms"] for r in scored]
        hours = sum(r["exposure_h"] for r in rows)
        eps = [e for r in rows for e in r["episodes"]]
        alarms.append(
            {
                "pair": name,
                "exposure_h": hours,
                "episodes": len(eps),
                "windows": sum(e["windows"] for e in eps),
                "per_hour": len(eps) / hours if hours else None,
                "runs_with_alarm": sum(bool(r["episodes"]) for r in rows),
                "runs": sum(r["exposure_h"] > 0 for r in rows),
            }
        )
    return {"recall": recall, "false_alarms": alarms, "paired_ttd": paired}


def verdicts(scored: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    """The pre-registered hypotheses (PREREG E2.2); None = no reportable run to judge it on."""
    during = [r for r in scored if config["scenarios"][r["scenario"]]["rollout"]]
    upgrade_fault = [r for r in during if r["mode"] == "fault"]
    s4_fault = [r for r in upgrade_fault if r["scenario"] == "S4"]
    healthy = [r for r in during if r["recommendation_healthy"]["windows"]]
    others = [r for r in scored if not config["scenarios"][r["scenario"]]["rollout"]]
    cohort = [pair_name(p["detector"], p["mode"]) for p in config["pairs"] if p["mode"] == "cohort"]

    def faster(run: dict[str, Any]) -> bool:
        rules = run["pairs"]["rules/baseline"]["ttd_s"]
        mine = [t for n in cohort if (t := run["pairs"][n]["ttd_s"]) is not None]
        return bool(mine) and (rules is None or min(mine) < rules)

    def warned(run: dict[str, Any]) -> bool:
        rec = run["recommendation_after"]
        if config["scenarios"][run["scenario"]].get("step"):  # S1: it names the step that broke the cluster
            right = bool(rec["steps_behind"]) and set(rec["steps_behind"]) <= set(run["expected_steps"])
        else:  # S4: it names the broken node and no other
            right = rec["entities_behind"] == run["expected_node"]
        return rec["raised_windows"] > 0 and right

    def judge(rows: list[dict[str, Any]], ok: Any) -> dict[str, Any]:
        good = [r["id"] for r in rows if ok(r)]
        bad = [r["id"] for r in rows if not ok(r)]
        return {"holds": None if not rows else not bad, "met": good, "not_met": bad}

    return {
        "H2a": judge(s4_fault, faster),
        "H2b": judge(upgrade_fault, warned),
        "H2c": judge(healthy, lambda r: r["recommendation_healthy"]["raised_windows"] == 0),
        "H2d": judge(
            others,
            lambda r: (
                r["tied_detections"] == 0
                and r["recommendation_healthy"]["raised_windows"] == 0
                and not (r["incident"] or {}).get("during_rollout")
            ),
        ),
    }


def analyze(config: dict[str, Any], repo: Path) -> dict[str, Any]:
    scored, excluded = collect(config, repo)
    return {
        "runs": scored,
        "excluded": excluded,
        "git_shas": sorted({str(r["git_sha"]) for r in scored}),
        "hypotheses": verdicts(scored, config),
        **aggregate(scored, config),
    }

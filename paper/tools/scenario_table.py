#!/usr/bin/env python
"""Build the paper's development-run scenario table from the scenario run directories.

Standard library only, Python 3.8+. Run from anywhere:

    python paper/tools/scenario_table.py [--root DIR]

Inputs (read-only):
- results/scenarios/<slug>/<run-id>/result.json and results/tier2/<slug>/<run-id>/result.json, plus ground-truth.json and manifest.json in the
  same directory where present;
- the catalogue table at the top of docs/specs/scenarios.md (IDs, categories, tiers), so that
  scenarios without a run directory are named as planned and not run.

It reads only each run's own outcome fields: `pass`, `errors`, `impact_*`, `fresh_cluster`,
`reportable`, the ground-truth status and check results, and the pre-change part's `status`. It
never opens findings.json, snapshots or the analyzer findings that result.json carries, because
the E1 inputs must not be analysed before the PREREG E1 section is frozen.

Outputs:
- paper/tables/scenario-runs.tex: the booktabs tabular (the section file adds table*, caption
  and label);
- paper/generated/scenario-macros.tex: counts and latencies the text may quote;
- paper/tables/runtime-runs.tex: the one-column table of the six runtime scenarios that the paper
  includes (S4, S5, S7, S8, S14, S15), with its note;
- paper/tables/scenario-runs.provenance.json: git SHA, every run directory used, the selection
  rule and the sha256 of every input file.

Selection rule (also written into the provenance file): per scenario and mode (fault or
control), the latest run by `written_at` that passes, meaning `pass` is true, no errors were
recorded and its ground truth passes. Ground truth is ground-truth.json's `status` when the run
has one; otherwise the pre-change part's own status (`matched` or `clean` pass). When no run of a
mode passes, the latest run whose `pass` is true and that recorded no errors is shown with its
failing status, else the latest run. Every other run of the scenario is counted, with how many
of them did not pass; none of their numbers enter the table.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

TABLE = "paper/tables/scenario-runs.tex"
RUNTIME_TABLE = "paper/tables/runtime-runs.tex"
MACROS = "paper/generated/scenario-macros.tex"
PROVENANCE = "paper/tables/scenario-runs.provenance.json"
CATALOGUE = "docs/specs/scenarios.md"
# Tier 1 (kind) scenario runs and Tier 2 (real kubeadm upgrades on VMs, testbed/vm/) runs share one
# result.json shape (data-formats section 7), so both feed the same table.
RUNS = ("results/scenarios", "results/tier2")

# Scenarios in the catalogue with no run directory: why they have not run. Status text only, no
# result. Source: docs/specs/scenarios.md (tiers) and ADR-0003 (Tier 2 is kubeadm VMs).
NOT_RUN_REASON = {
    "S9": "not run: Tier 2 only, needs kubeadm VMs",
    "S10": "not run: its real upgrade is Tier 2 (VMs); its Tier 1 part is every control run",
    "S13": "not run: Tier 2 only, needs kubeadm VMs",
}

# Ground-truth check ids that show which KubePulse part caught the fault.
DETECTION_CHECKS = {
    "cohort_detection": "cohort",
    "dns_baseline_detection": "baseline",
    "baseline_detection": "baseline",
    "rules_detection": "baseline",
    "agent_silent": "heartbeat",
}
# The scenarios whose fault KubePulse can only see at run time, with the text of the compact table.
RUNTIME_FAULTS = {
    "S4": "MTU mismatch on a node",
    "S5": "Broken cluster DNS",
    "S7": "OOM-killed container",
    "S8": "Bad application release",
    "S14": "Image that does not exist",
    "S15": "Node stopped",
}
INCIDENT_CHECKS = ("incident_opened", "incident_links_change", "incident_dns_trigger")
PRECHANGE_PASS = ("matched", "clean")

WORDS = {
    1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six", 7: "Seven", 8: "Eight",
    9: "Nine", 10: "Ten", 11: "Eleven", 12: "Twelve", 13: "Thirteen", 14: "Fourteen",
    15: "Fifteen",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def tex(text: str) -> str:
    """Escape LaTeX special characters in plain text."""
    out = []
    for ch in text:
        if ch in "&%$#_{}":
            out.append("\\" + ch)
        elif ch == "~":
            out.append("\\textasciitilde{}")
        elif ch == "^":
            out.append("\\textasciicircum{}")
        elif ch == "\\":
            out.append("\\textbackslash{}")
        else:
            out.append(ch)
    return "".join(out)


def scenario_number(sid: str) -> int:
    return int(re.sub(r"\D", "", sid) or 0)


def macro_id(sid: str) -> str:
    return "S" + WORDS.get(scenario_number(sid), "X")


def clean_tier(tier: str) -> str:
    tier = re.sub(r"\([^)]*\)", "", tier)
    tier = re.sub(r"\s+,", ",", tier)
    tier = re.sub(r"\s+", " ", tier).strip()
    return tier.replace(" to validate", " (val.)")


def read_catalogue(root: Path) -> list[dict]:
    rows = []
    in_cat = False
    for line in (root / CATALOGUE).read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_cat = line.strip() == "## Catalogue"
            continue
        if not in_cat or not line.startswith("| S"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not re.fullmatch(r"S\d+", cells[0]):
            continue
        rows.append({"id": cells[0], "name": cells[1], "category": cells[2],
                     "under_test": cells[3], "tier": cells[4]})
    return rows


def load_json(path: Path, inputs: list) -> dict | None:
    if not path.is_file():
        return None
    inputs.append(path)
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def gt_of(run: dict) -> dict | None:
    return run["ground_truth_file"] or (run["result"].get("ground_truth")
                                        if isinstance(run["result"].get("ground_truth"), dict) else None)


def gt_status(run: dict) -> str:
    gt = gt_of(run)
    if gt is not None:
        return str(gt.get("status"))
    pc = run["result"].get("prechange") or {}
    status = pc.get("status") if isinstance(pc, dict) else None
    if status in PRECHANGE_PASS:
        return "pass"
    return "fail"


def is_passing(run: dict) -> bool:
    r = run["result"]
    return r.get("pass") is True and not r.get("errors") and gt_status(run) == "pass"


def failed_required(run: dict) -> list[str]:
    gt = gt_of(run)
    if gt is None:
        pc = run["result"].get("prechange") or {}
        status = pc.get("status") if isinstance(pc, dict) else None
        return [] if status in PRECHANGE_PASS else ["pre-change status " + str(status)]
    return [c["id"] for c in gt.get("checks", [])
            if c.get("required") and c.get("status") != "pass"]


def caught_by(run: dict) -> str:
    parts = []
    pc = run["result"].get("prechange") or {}
    if isinstance(pc, dict) and pc.get("status") == "matched":
        parts.append("P")
    gt = gt_of(run)
    checks = {c["id"]: c.get("status") for c in (gt or {}).get("checks", [])}
    modes = []
    for cid, mode in DETECTION_CHECKS.items():
        if checks.get(cid) == "pass" and mode not in modes:
            modes.append(mode)
    if modes:
        parts.append("D (" + ", ".join(modes) + ")")
    if any(checks.get(cid) == "pass" for cid in INCIDENT_CHECKS):
        parts.append("I")
    return ", ".join(parts) if parts else "--"


def cluster_cell(run: dict) -> str:
    r = run["result"]
    if r.get("fresh_cluster"):
        return "fresh" if r.get("reportable") else "fresh*"
    return "reused"


def impact_cell(run: dict) -> str:
    r = run["result"]
    if r.get("impact_observed"):
        lat = r.get("impact_latency_s")
        return "yes" if lat is None else "yes, {} s".format(int(round(float(lat))))
    return "no"


def detect_latency(run: dict):
    gt = gt_of(run)
    if gt is None or gt.get("detect_latency_s") is None:
        return None
    return float(gt["detect_latency_s"])


def lead_time(run: dict):
    gt = gt_of(run)
    if gt is None or gt.get("lead_time_s") is None:
        return None
    return float(gt["lead_time_s"])


def number_word(n: int) -> str:
    return "zero" if n == 0 else WORDS.get(n, str(n)).lower()


def runtime_table(selected: list[dict], others: dict[str, str]) -> tuple[str, dict[str, str]]:
    """The one-column table of the runtime scenarios, and macros for the delay from impact to signal."""
    by = {(r["scenario"], r["mode"]): r for r in selected}
    lines = [
        "% Generated by paper/tools/scenario_table.py; do not edit. Provenance:",
        "% paper/tables/scenario-runs.provenance.json. Development runs, not the pre-registered",
        "% evaluation (E1-E4).",
        r"\begin{tabular}{@{}llrrlcr@{}}",
        r"\toprule",
        r" & Injected fault & Impact & Signal & By & Result & Other \\",
        r"\midrule",
    ]
    lags = []
    notes = []
    for sid, text in RUNTIME_FAULTS.items():
        fault = by[(sid, "fault")]
        impact = int(round(float(fault["impact_latency_s"])))
        signal = int(round(fault["detect_latency_s"]))
        lags.append(signal - impact)
        mark = ""
        if fault["failed_required"]:
            mark = r"$^{\dagger}$"
            notes.append(r"$^{\dagger}$Missed: " + tex(", ".join(fault["failed_required"])) + ".")
        by_text = fault["caught_by"].replace("D (", "").replace("), I", ", I").replace(")", "")
        lines.append(" & ".join([
            sid, tex(text), "{} s".format(impact), "{} s".format(signal), tex(by_text),
            tex(fault["ground_truth_status"]) + mark, others[sid],
        ]) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}", r"\par\smallskip"]
    note = (
        "Impact, Signal: time from the injection to the impact and to the first accepted signal. By: "
        "detection mode; I: incident. Other: further runs (not passed). "
    ) + " ".join(notes)
    failed = [sid for sid in RUNTIME_FAULTS if by[(sid, "control")]["ground_truth_status"] != "pass"]
    note += " Failed controls: " + (", ".join(failed) if failed else "none") + "."
    lines.append(r"\parbox{\columnwidth}{\raggedright %s}" % note.strip())
    later = [lag for lag in lags if lag > 1]
    return "\n".join(lines) + "\n", {
        "ScenRuntimeCount": number_word(len(lags)),
        "ScenRuntimeEarlyCount": number_word(sum(1 for lag in lags if lag < -1)),
        "ScenRuntimeTogetherCount": number_word(sum(1 for lag in lags if abs(lag) <= 1)),
        "ScenRuntimeLaterCount": number_word(len(later)),
        "ScenRuntimeLagLow": str(min(later)),
        "ScenRuntimeLagHigh": str(max(later)),
    }


def select(runs: list[dict]) -> tuple[dict | None, str]:
    ordered = sorted(runs, key=lambda r: str(r["result"].get("written_at") or ""))
    passing = [r for r in ordered if is_passing(r)]
    if passing:
        return passing[-1], "latest passing run"
    clean = [r for r in ordered if r["result"].get("pass") is True and not r["result"].get("errors")]
    if clean:
        return clean[-1], "no passing run: latest run with pass true and no recorded errors"
    if ordered:
        return ordered[-1], "no passing run: latest run"
    return None, "no run"


def git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True,
                              check=False).stdout.strip()
    except OSError:
        return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]),
                    help="repository root (default: two levels above this script)")
    args = ap.parse_args()
    root = Path(args.root).resolve()

    inputs: list[Path] = [root / CATALOGUE]
    catalogue = read_catalogue(root)
    if not catalogue:
        print("scenario_table: no catalogue rows in " + CATALOGUE, file=sys.stderr)
        return 1

    runs_by_id: dict[str, list[dict]] = {}
    result_paths = sorted(p for runs_root in RUNS for p in (root / runs_root).glob("*/*/result.json"))
    for result_path in result_paths:
        run_dir = result_path.parent
        if run_dir.name.startswith("e2-"):  # evaluation runs: results/summary/e2/, never this table
            continue
        sid = run_dir.parent.name.split("-", 1)[0]
        run = {
            "dir": run_dir.relative_to(root).as_posix(),
            "result": load_json(result_path, inputs) or {},
            "ground_truth_file": load_json(run_dir / "ground-truth.json", inputs),
            "manifest": load_json(run_dir / "manifest.json", inputs),
        }
        runs_by_id.setdefault(sid, []).append(run)

    known = {row["id"] for row in catalogue}
    unknown = sorted(set(runs_by_id) - known)
    if unknown:
        print("scenario_table: run directories for scenarios not in the catalogue: "
              + ", ".join(unknown), file=sys.stderr)
        return 1

    selected_rows = []
    other_rows = []
    table_rows = []
    not_run = []
    footnotes = []
    other_cells: dict[str, str] = {}
    macros: dict[str, str] = {}
    lead_measured = 0
    lead_negative = 0

    for row in sorted(catalogue, key=lambda r: scenario_number(r["id"])):
        sid = row["id"]
        runs = runs_by_id.get(sid, [])
        if not runs:
            not_run.append({"id": sid, "name": row["name"], "category": row["category"],
                            "tier": row["tier"], "reason": NOT_RUN_REASON.get(sid, "not run")})
            continue
        cells = {}
        other_total = 0
        other_failed = 0
        for mode in ("fault", "control"):
            mode_runs = [r for r in runs if r["result"].get("mode") == mode]
            chosen, why = select(mode_runs)
            others = [r for r in mode_runs if r is not chosen]
            failed_others = [r for r in others if not is_passing(r)]
            other_total += len(others)
            other_failed += len(failed_others)
            mid = macro_id(sid)
            macros["Scen{}{}Runs".format(mid, mode.capitalize())] = str(len(mode_runs))
            macros["Scen{}{}EarlierFailed".format(mid, mode.capitalize())] = str(len(failed_others))
            for r in others:
                other_rows.append({
                    "scenario": sid, "mode": mode, "run_dir": r["dir"],
                    "written_at": r["result"].get("written_at"), "passing": is_passing(r),
                    "result_pass": r["result"].get("pass"), "errors": len(r["result"].get("errors") or []),
                    "ground_truth_status": gt_status(r),
                })
            if chosen is None:
                cells[mode] = None
                continue
            status = gt_status(chosen)
            fails = failed_required(chosen)
            mark = ""
            if status != "pass" and fails:
                footnotes.append("{} {}: failed required item(s) {}".format(
                    sid, mode, ", ".join(fails)))
                mark = "$^{\\dagger}$"
            lat = detect_latency(chosen) if mode == "fault" else None
            lead = lead_time(chosen) if mode == "fault" else None
            if lead is not None:
                lead_measured += 1
                if lead < 0:
                    lead_negative += 1
            if lat is not None:
                macros["Scen{}DetectSeconds".format(mid)] = str(int(round(lat)))
            if lead is not None:
                macros["Scen{}LeadSeconds".format(mid)] = str(int(round(lead)))
            variant = (gt_of(chosen) or {}).get("variant")
            cells[mode] = {
                "impact": impact_cell(chosen),
                "detect": "--" if lat is None else "{} s".format(int(round(lat))),
                "gt": tex(status) + mark,
                "cluster": cluster_cell(chosen),
                "caught": caught_by(chosen) if mode == "fault" else "--",
                "variant": variant,
            }
            manifest = chosen["manifest"] or {}
            selected_rows.append({
                "scenario": sid, "mode": mode, "run_dir": chosen["dir"], "selection": why,
                "written_at": chosen["result"].get("written_at"),
                "ground_truth_status": status, "failed_required": fails,
                "result_pass": chosen["result"].get("pass"),
                "fresh_cluster": chosen["result"].get("fresh_cluster"),
                "reportable": chosen["result"].get("reportable"),
                "impact_latency_s": chosen["result"].get("impact_latency_s"),
                "detect_latency_s": lat, "lead_time_s": lead,
                "caught_by": caught_by(chosen) if mode == "fault" else None,
                "run_git_sha": manifest.get("git_sha"), "run_git_dirty": manifest.get("git_dirty"),
                "kb_tag": manifest.get("kb_tag"), "profile": manifest.get("profile"),
            })
        f = cells.get("fault")
        c = cells.get("control")
        dash = ["--"] * 5
        fcells = [f["impact"], f["detect"], f["gt"], f["cluster"], tex(f["caught"])] if f else dash
        if f and f.get("variant"):
            fcells[0] = fcells[0] + " ({})".format(tex(str(f["variant"])))
        ccells = [c["impact"], c["gt"], c["cluster"]] if c else ["--"] * 3
        other = "{} ({})".format(other_total, other_failed)
        other_cells[sid] = other
        table_rows.append(" & ".join([tex(sid), tex(row["category"]), tex(clean_tier(row["tier"]))]
                                     + fcells + ccells + [other]) + r" \\")

    all_runs = [r for rs in runs_by_id.values() for r in rs]
    sel = selected_rows
    macros.update({
        "ScenCatalogueCount": str(len(catalogue)),
        "ScenWithRunsCount": str(len(runs_by_id)),
        "ScenNotRunCount": str(len(not_run)),
        "ScenRunDirCount": str(len(all_runs)),
        "ScenFreshRunCount": str(sum(1 for r in all_runs if r["result"].get("fresh_cluster"))),
        "ScenReusedRunCount": str(sum(1 for r in all_runs if not r["result"].get("fresh_cluster"))),
        "ScenSelectedRunCount": str(len(sel)),
        "ScenSelectedFreshCount": str(sum(1 for r in sel if r["fresh_cluster"] and r["reportable"])),
        "ScenSelectedReusedCount": str(sum(1 for r in sel if not r["fresh_cluster"])),
        "ScenSelectedFaultPassCount": str(sum(1 for r in sel if r["mode"] == "fault"
                                              and r["ground_truth_status"] == "pass")),
        "ScenSelectedFaultCount": str(sum(1 for r in sel if r["mode"] == "fault")),
        "ScenLeadMeasuredCount": str(lead_measured),
        "ScenLeadNegativeCount": str(lead_negative),
    })
    names = [n["id"] for n in not_run]
    macros["ScenNotRunList"] = (", ".join(names[:-1]) + " and " + names[-1]) if len(names) > 1 \
        else (names[0] if names else "none")

    # ---------------------------------------------------------------- table
    ncols = 12
    lines = [
        "% Generated by paper/tools/scenario_table.py; do not edit. Provenance:",
        "% paper/tables/scenario-runs.provenance.json. Development runs, not the pre-registered",
        "% evaluation (E1-E4).",
        r"\setlength{\tabcolsep}{3.5pt}",
        r"\begin{tabular}{@{}lllllllllllr@{}}",
        r"\toprule",
        r" & & & \multicolumn{5}{c}{Fault run} & \multicolumn{3}{c}{Control run} & \\",
        r"\cmidrule(lr){4-8}\cmidrule(lr){9-11}",
        r"ID & Category & Tier & Impact & Detect & GT & Cluster & Caught by & Impact & GT & Cluster & Other \\",
        r"\midrule",
    ]
    lines += table_rows
    if not_run:
        lines.append(r"\midrule")
        lines.append(r"\multicolumn{%d}{@{}l}{\emph{Planned, not run}} \\" % ncols)
        for n in not_run:
            lines.append(r"{} & {} & {} & \multicolumn{{{}}}{{l}}{{{}}} \\".format(
                tex(n["id"]), tex(n["category"]), tex(clean_tier(n["tier"])), ncols - 3,
                tex(n["reason"])))
    lines.append(r"\bottomrule")
    no_gt = sorted({r["scenario"] for r in selected_rows
                    if gt_of(next(x for x in runs_by_id[r["scenario"]] if x["dir"] == r["run_dir"])) is None},
                   key=scenario_number)
    no_gt_text = (", ".join(no_gt[:-1]) + " and " + no_gt[-1]) if len(no_gt) > 1 else "".join(no_gt)
    legend = (
        "Impact: the scenario's verify script saw the expected impact (seconds from inject; "
        "variant in brackets). Detect: seconds from inject to the first KubePulse signal that the "
        "ground truth accepts. GT: ground-truth status"
        + (" (for " + no_gt_text + ", the pre-change part's own status)" if no_gt else "")
        + ". Cluster: fresh (reportable), fresh* (fresh but not reportable) or reused. Caught by: "
        "P pre-change finding, D runtime detection (mode), I incident. Other: further runs of the "
        "scenario, with how many did not pass in brackets. Shown: the latest passing run per "
        "scenario and mode."
    )
    note = tex(legend)
    if footnotes:
        note += r" $^{\dagger}$" + tex("; ".join(footnotes)) + "."
    lines.append(r"\end{tabular}")
    lines.append(r"\par\smallskip")
    lines.append(r"\parbox{\textwidth}{\raggedright %s}" % note)  # 8 pt, like the table text

    runtime_text, runtime_macros = runtime_table(selected_rows, other_cells)
    macros.update(runtime_macros)

    # ---------------------------------------------------------------- macros
    mlines = [
        "% Generated by paper/tools/scenario_table.py from results/scenarios and results/tier2; do not edit.",
        "% Provenance: paper/tables/scenario-runs.provenance.json. Development runs only.",
    ]
    for key in sorted(macros):
        mlines.append("\\newcommand{\\%s}{%s\\xspace}" % (key, tex(macros[key])))

    # ---------------------------------------------------------------- write
    (root / TABLE).parent.mkdir(parents=True, exist_ok=True)
    (root / MACROS).parent.mkdir(parents=True, exist_ok=True)
    (root / TABLE).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    (root / RUNTIME_TABLE).write_text(runtime_text, encoding="utf-8", newline="\n")
    (root / MACROS).write_text("\n".join(mlines) + "\n", encoding="utf-8", newline="\n")

    dirty = bool(git(root, "status", "--porcelain"))
    provenance = {
        "format": "kubepulse-paper-provenance/v1",
        "outputs": [TABLE, RUNTIME_TABLE, MACROS],
        "generator": "paper/tools/scenario_table.py",
        "generator_sha256": sha256(Path(__file__).resolve()),
        "git_sha": git(root, "rev-parse", "HEAD") or None,
        "git_dirty": dirty,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "development runs on kind; not the pre-registered evaluation (E1-E4)",
        "selection_rule": (
            "Per scenario and mode, the latest run by written_at with pass true, no recorded "
            "errors and a passing ground truth (ground-truth.json status, else the pre-change "
            "status matched or clean). If none passes: the latest run with pass true and no "
            "errors, shown with its failing status, else the latest run. Other runs are counted "
            "only (total and not passing); none of their values enter the table."
        ),
        "reads_only": ["result.json outcome fields (not prechange findings)", "ground-truth.json",
                       "manifest.json", CATALOGUE + " catalogue table"],
        "selected": selected_rows,
        "other_runs": other_rows,
        "not_run": not_run,
        "macros": macros,
        "inputs": [{"path": p.relative_to(root).as_posix(), "sha256": sha256(p)}
                   for p in sorted(set(inputs))],
    }
    (root / PROVENANCE).write_text(json.dumps(provenance, indent=2, sort_keys=False) + "\n",
                                   encoding="utf-8", newline="\n")
    print("scenario_table: {} scenarios with runs, {} run directories, {} not run".format(
        len(runs_by_id), len(all_runs), len(not_run)))
    print("scenario_table: wrote " + ", ".join((TABLE, RUNTIME_TABLE, MACROS, PROVENANCE)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

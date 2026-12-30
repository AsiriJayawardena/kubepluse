"""Rebuild `results/summary/<exp>/` from run directories only (experiment-run skill, "Tables and figures").

    VIRTUAL_ENV= uv run --project core python -m experiments.summarize          # latest --final runs
    VIRTUAL_ENV= uv run --project core python -m experiments.summarize e1 RUN_DIR  # one run
    VIRTUAL_ENV= uv run --project core python -m experiments.summarize e2          # results/e2/final/slot-*
    VIRTUAL_ENV= uv run --project core python -m experiments.summarize e3 RUN_DIR  # results/e3/final/<run-id>
    VIRTUAL_ENV= uv run --project core python -m experiments.summarize e1 RUN_DIR --allow-dev
                                                          # a dev run, into RUN_DIR/summary-dev/

A `--dev` run is synthetic and not reportable: summarising one needs `--allow-dev`, and its tables go to the
run directory, never to `results/summary/`. Each table is written as `.csv`, `.md`, booktabs `.tex` and
`.provenance.json` (run id, git SHA of the run and of the summary, KB tag, tool versions and checksums,
prompt version and models, the adjudication file). The analysis is recomputed from the run directory
(`experiments/e1/analyze.py`), so the tables never depend on a stale `analysis/`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from experiments.common.gates import git
from experiments.common.manifest import read_jsonl, sha256_file
from experiments.common.normalize import BASELINES, SCORED_CATEGORIES, TOOLS
from experiments.common.tables import Table, fmt_ci
from experiments.e2.tables import final_slots, summarize_e2
from experiments.e3.tables import summarize_e3

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "results"
SUMMARY = RESULTS / "summary"
TOOL_LABEL = {"kubepulse": "KubePulse", "pluto": "Pluto", "kubent": "kubent", "kubepug": "kubepug"}
SCOPE_NOTE = (
    "Pluto, kubent and kubepug scan API versions by design; their counts in other categories show what an "
    "API scanner leaves uncovered, not a defect of the tool."
)

KNOWN_NOTE = (
    "Real kubeadm upgrades (Tier 2) whose outcomes were known before the pre-registration was frozen; "
    "never pooled with the Tier 1 tables (PREREG E1.3)."
)


def latest_final(exp: str) -> Path | None:
    root = RESULTS / exp / "final"
    if exp == "e2":  # one evaluation spread over slots, not one directory per attempt
        return root if final_slots(root) else None
    runs = sorted(p for p in root.glob("*") if (p / "manifest.json").is_file()) if root.is_dir() else []
    return runs[-1] if runs else None


def _cell(c: dict[str, Any]) -> str:
    return f"{c['tp']}/{c['fp']}/{c['fn']}"


def summarize_e1(run_dir: Path, out_dir: Path, *, adjudication: Path | None, command: str) -> list[Path]:
    from experiments.e1.analyze import analyze_run, load_run

    data = load_run(run_dir)
    manifest = data["manifest"]
    if adjudication is None:
        default = REPO / "experiments" / "e1" / "adjudication" / f"{run_dir.name}.csv"
        adjudication = default if default.is_file() else None
    m = analyze_run(run_dir, adjudication=adjudication)
    prov: dict[str, Any] = {
        "experiment": "E1",
        "run_ids": [run_dir.name],
        "run_dir": run_dir.resolve().relative_to(REPO.resolve()).as_posix()
        if run_dir.resolve().is_relative_to(REPO.resolve())
        else str(run_dir),
        "mode": manifest.get("mode"),
        "git_sha": manifest.get("git_sha"),
        "git_dirty": manifest.get("git_dirty"),
        "summary_git_sha": git(REPO, "rev-parse", "HEAD", check=False).stdout.strip() or None,
        "kb_tag": manifest.get("kb_tag"),
        "kb_tag_commit": manifest.get("kb_tag_commit"),
        "kb_version_reported": m.get("kubepulse_kb_version"),
        "tool_versions": manifest.get("tool_versions"),
        "tool_sha256": manifest.get("tool_sha256"),
        "config_sha256": manifest.get("config_sha256"),
        "prereg_sha256": manifest.get("prereg_sha256"),
        "prompt_version": None,
        "models": manifest.get("models") or {},
        "adjudication": adjudication.resolve().relative_to(REPO.resolve()).as_posix()
        if adjudication
        else None,
        "adjudication_sha256": sha256_file(adjudication) if adjudication else None,
        "generated_by": command,
    }
    dev_note = ["DEV RUN: synthetic inputs, not reportable."] if manifest.get("mode") != "final" else []
    tables: list[Table] = []

    # ---------------------------------------------------------------- categories, one table per group
    groups = [("", "", m)] + [(f"-{name}", f" ({name} group)", g) for name, g in m["groups"].items()]
    for suffix, label, g in groups:
        group_note = [KNOWN_NOTE] if suffix else []
        expected_n = {
            cat: g["categories"]["kubepulse"][cat]["tp"] + g["categories"]["kubepulse"][cat]["fn"]
            for cat in SCORED_CATEGORIES
        }
        rows, csv_rows = [], []
        for cat in SCORED_CATEGORIES:
            row: list[Any] = [cat, expected_n[cat]]
            for tool in TOOLS:
                c = g["categories"][tool][cat]
                row += [
                    _cell(c),
                    fmt_ci(c["recall"], c["recall_ci"]),
                    fmt_ci(c["precision"], c["precision_ci"]),
                ]
                csv_rows.append(
                    [
                        cat,
                        tool,
                        expected_n[cat],
                        c["tp"],
                        c["fp"],
                        c["fn"],
                        c["precision"],
                        *c["precision_ci"],
                        c["recall"],
                        *c["recall_ci"],
                        "api" if tool in BASELINES else "all",
                    ]
                )
            rows.append(row)
        cols = ["Category", "Expected"]
        for tool in TOOLS:
            cols += [
                f"{TOOL_LABEL[tool]} TP/FP/FN",
                f"{TOOL_LABEL[tool]} recall",
                f"{TOOL_LABEL[tool]} precision",
            ]
        tables.append(
            Table(
                "e1-categories" + suffix,
                "E1: TP/FP/FN, recall and precision (Wilson 95% CI) per category and tool" + label,
                cols,
                rows,
                notes=[
                    *dev_note,
                    *group_note,
                    "Units are (object, category, target version) per condition; replicate runs of a "
                    "condition count once (PREREG E1 M2).",
                    "Strict scoring: every reported unit outside the scenario ground truth is a false "
                    "positive.",
                    SCOPE_NOTE,
                ],
                align="lr" + "rll" * len(TOOLS),
                csv_columns=[
                    "category",
                    "tool",
                    "expected",
                    "tp",
                    "fp",
                    "fn",
                    "precision",
                    "precision_low",
                    "precision_high",
                    "recall",
                    "recall_low",
                    "recall_high",
                    "tool_scope",
                ],
                csv_rows=csv_rows,
            )
        )
        if g["categories_adjudicated"]:
            rows = []
            for cat in SCORED_CATEGORIES:
                row = [cat]
                for tool in TOOLS:
                    c = g["categories_adjudicated"][tool][cat]
                    row += [_cell(c), c.get("unclear", 0), fmt_ci(c["precision"], c["precision_ci"])]
                rows.append(row)
            cols = ["Category"] + [
                f"{TOOL_LABEL[t]} {x}" for t in TOOLS for x in ("TP/FP/FN", "unclear", "precision")
            ]
            tables.append(
                Table(
                    "e1-categories-adjudicated" + suffix,
                    "E1: precision after the author's adjudication of unplanned units" + label,
                    cols,
                    rows,
                    notes=[
                        *dev_note,
                        *group_note,
                        "true_risk counts as TP, false_alarm as FP; unclear is left out of both "
                        "(PREREG E1 M5).",
                    ],
                )
            )

    # ---------------------------------------------------------------- conditions
    rows = []
    for cond, entry in m["conditions"].items():
        row = [
            entry["scenario"],
            entry["group"],
            cond.split("/", 1)[-1],
            len(entry["runs"]),
            "yes" if entry["negative"] else "no",
            entry["target"],
            len(entry["expected"]),
        ]
        row += [_cell(m["per_condition"][cond][t]) for t in TOOLS]
        rows.append(row)
    tables.append(
        Table(
            "e1-conditions",
            "E1: TP/FP/FN per scenario condition and tool (all scored categories)",
            [
                "Scenario",
                "Group",
                "Condition",
                "Runs",
                "Negative",
                "Target",
                "Expected",
                *[TOOL_LABEL[t] for t in TOOLS],
            ],
            rows,
            notes=[
                *dev_note,
                "A condition is one configuration state; its runs are replicates (PREREG E1 units).",
            ],
            align="lllrlrr" + "r" * len(TOOLS),
        )
    )

    # ---------------------------------------------------------------- parity
    parity = read_jsonl(run_dir / "analysis" / "parity.jsonl")
    dis = [p for p in parity if p["disagreement"]]
    rows = [
        [
            p["scenario"],
            p["condition"].split("/", 1)[-1],
            p["kind"],
            p["namespace"] or "-",
            p["name"],
            "yes" if p["expected"] else "no",
            ", ".join(TOOL_LABEL[t] for t in p["reported_by"]) or "-",
            ", ".join(TOOL_LABEL[t] for t in p["missed_by"]) or "-",
            ", ".join(TOOL_LABEL[t] for t in p["reported_in_some_runs"]) or "-",
            ", ".join(p["kubepulse_via"]) or "-",
        ]
        for p in dis
    ]
    csv_rows = [
        [
            p["scenario"],
            p["condition"],
            p["kind"],
            p["namespace"],
            p["name"],
            p["expected"],
            "|".join(p["reported_by"]),
            "|".join(p["missed_by"]),
            "|".join(p["reported_in_some_runs"]),
            "|".join(p["kubepulse_via"]),
            p["disagreement"],
        ]
        for p in parity
    ]
    tables.append(
        Table(
            "e1-api-parity",
            "E1: api_removed parity, every unit on which the four tools disagree",
            [
                "Scenario",
                "Condition",
                "Kind",
                "Namespace",
                "Name",
                "In ground truth",
                "Reported by",
                "Missed by",
                "Some runs only",
                "KubePulse evidence",
            ],
            rows,
            notes=[
                *dev_note,
                f"{len(parity)} api_removed units in total, {len(dis)} with a disagreement; "
                "the CSV lists all of them.",
            ],
            align="llllllllll",
            csv_columns=[
                "scenario",
                "condition",
                "kind",
                "namespace",
                "name",
                "expected",
                "reported_by",
                "missed_by",
                "some_runs_only",
                "kubepulse_via",
                "disagreement",
            ],
            csv_rows=csv_rows,
        )
    )

    # ---------------------------------------------------------------- negatives, one table per group
    for suffix, label, g in groups:
        neg = g["negatives_fp"]
        rows = [[cat, *[neg[t][cat] for t in TOOLS]] for cat in SCORED_CATEGORIES]
        tables.append(
            Table(
                "e1-negatives" + suffix,
                "E1: false positives on negative conditions (the scenario's risk is absent)" + label,
                ["Category", *[TOOL_LABEL[t] for t in TOOLS]],
                rows,
                notes=[
                    *dev_note,
                    *([KNOWN_NOTE] if suffix else []),
                    "Negative conditions: " + (", ".join(g["negative_conditions"]) or "none"),
                ],
            )
        )
    tables.append(
        Table(
            "e1-unplanned-high",
            "E1: KubePulse units outside the ground truth at severity high or above (H1c)",
            [
                "Group",
                "Condition",
                "Negative",
                "Category",
                "Kind",
                "Namespace",
                "Name",
                "Severity",
                "KB entry",
            ],
            [
                [
                    u["group"],
                    u["condition"],
                    "yes" if u["negative"] else "no",
                    u["unit"][0],
                    u["unit"][1],
                    u["unit"][2] or "-",
                    u["unit"][3],
                    ", ".join(u["severities"]),
                    ", ".join(u["kb_ids"]),
                ]
                for u in m["unplanned_high"]
            ],
            notes=[*dev_note, "Strict scoring, before adjudication. An empty table means none."],
        )
    )

    # ---------------------------------------------------------------- determinism
    rows = []
    for tool in TOOLS:
        checks = [d for d in m["determinism"] if d["tool"] == tool]
        bad = [d["input_id"] for d in checks if d["equal"] is not True]
        rows.append([TOOL_LABEL[tool], len(checks), len(checks) - len(bad), len(bad), ", ".join(bad) or "-"])
    cost_equal = [c for c in m["cost"] if c["findings_hash_equal"] is False]
    tables.append(
        Table(
            "e1-determinism",
            "E1: determinism, two fresh processes per input",
            ["Tool", "Inputs", "Equal", "Different", "Different on"],
            rows,
            notes=[
                *dev_note,
                "KubePulse: sha256 of the sorted findings without created_at, PYTHONHASHSEED 1 and 2 "
                "(PREREG E1 D1). Baselines: sha256 of the sorted unit keys.",
                f"Cost repetitions with differing findings hashes: {len(cost_equal)} of "
                f"{len(m['cost'])} groups.",
            ],
            align="lrrrl",
        )
    )

    # ---------------------------------------------------------------- cost
    rows, csv_rows = [], []
    for c in m["cost"]:

        def med(field: str, digits: int = 2, c: dict[str, Any] = c) -> str:
            s = c[field]
            return (
                "n/a"
                if s["median"] is None
                else f"{s['median']:.{digits}f} [{s['q1']:.{digits}f}, {s['q3']:.{digits}f}]"
            )

        rows.append(
            [
                c["series"],
                c["input_id"] if c["series"] == "real" else "-",
                c["objects"],
                c["target"],
                f"{c['ok']}/{c['runs']}",
                med("analyze_s"),
                med("process_wall_s"),
                med("peak_rss_mib", 0),
                "yes" if c["findings_hash_equal"] else "no",
            ]
        )
        csv_rows.append(
            [
                c["series"],
                c["input_id"],
                c["objects"],
                c["target"],
                c["runs"],
                c["ok"],
                *[
                    c[f][k]
                    for f in ("analyze_s", "total_s", "process_wall_s", "peak_rss_mib")
                    for k in ("median", "q1", "q3", "min", "max")
                ],
                c["findings_hash_equal"],
            ]
        )
    tables.append(
        Table(
            "e1-cost",
            "E1: analyzer cost, median [IQR] over repetitions",
            [
                "Series",
                "Input",
                "Objects",
                "Target",
                "OK runs",
                "Analyze s",
                "Process wall s",
                "Peak RSS MiB",
                "Same findings",
            ],
            rows,
            notes=[
                *dev_note,
                "Analyze s: kubepulse.cli.main in-process (load, analyse, write); process wall s adds "
                "interpreter start and uv run. Warm-up repetition 0 is excluded (PREREG E1 C2).",
                f"Platform: {manifest.get('platform')}",
            ],
            align="llrrrrrrl",
            csv_columns=[
                "series",
                "input_id",
                "objects",
                "target",
                "runs",
                "ok",
                *[
                    f"{f}_{k}"
                    for f in ("analyze_s", "total_s", "process_wall_s", "peak_rss_mib")
                    for k in ("median", "q1", "q3", "min", "max")
                ],
                "findings_hash_equal",
            ],
            csv_rows=csv_rows,
        )
    )

    # ---------------------------------------------------------------- KB coverage
    cov = m["kb_coverage"]
    rows = [
        [
            cat,
            cov.get(cat, {}).get("entries", 0),
            cov.get(cat, {}).get("checkable", 0),
            cov.get(cat, {}).get("manual", 0),
        ]
        for cat in [*SCORED_CATEGORIES, "deprecation", "other"]
    ]
    tables.append(
        Table(
            "e1-kb-coverage",
            f"E1: KB coverage at {manifest.get('kb_tag')} (checkable entries vs manual)",
            ["Category", "Entries", "Checkable", "Manual"],
            rows,
            notes=[
                "deprecation: entries that warn about an API, field or flag still served at their "
                "version; never scored.",
                "other: entries outside the scored categories (all manual at this tag).",
            ],
        )
    )

    # ---------------------------------------------------------------- unscored and unmapped
    rows = []
    for tool in TOOLS:
        u = m["unscored"].get(tool, {})
        un = m["unmapped"].get(tool, {})
        rows.append(
            [
                TOOL_LABEL[tool],
                u.get("deprecation", 0),
                u.get("addon_api", 0),
                u.get("other", 0),
                sum(un.values()),
                "; ".join(f"{k}: {v}" for k, v in sorted(un.items())) or "-",
            ]
        )
    tables.append(
        Table(
            "e1-unscored",
            "E1: reported items that are not scored, and output that could not be mapped",
            ["Tool", "Deprecation only", "Add-on API", "Other", "Unmapped", "Unmapped reasons"],
            rows,
            notes=[*dev_note, "Unmapped records are kept in unmapped.jsonl of the run directory."],
            align="lrrrrl",
        )
    )

    # ---------------------------------------------------------------- inputs, exclusions, failures
    rows = [[i["id"], i.get("condition") or "-", i["status"], i.get("note") or ""] for i in m["inputs"]]
    tables.append(
        Table(
            "e1-inputs",
            "E1: every input with its status (excluded and failed inputs included)",
            ["Input", "Condition", "Status", "Note"],
            rows,
            notes=[*dev_note, "Exclusions follow PREREG E1 X1-X4 only."],
            align="llll",
        )
    )

    # ---------------------------------------------------------------- KubePulse severity and KB id
    sev = m["severity"]
    rows = [
        [
            s["condition"],
            s["input_id"],
            s["unit"][1],
            s["unit"][3],
            s["kb_id_expected"],
            "yes" if s["kb_id_match"] else "no",
            s["severity"],
            s["min_severity"],
            {True: "yes", False: "no", None: "n/a"}[s["severity_ok"]],
        ]
        for s in sev
    ]
    tables.append(
        Table(
            "e1-kubepulse-severity",
            "E1: KubePulse true positives, KB id and severity against the ground truth",
            [
                "Condition",
                "Input",
                "Kind",
                "Name",
                "Expected KB id",
                "Same KB id",
                "Severity",
                "Minimum",
                "Meets minimum",
            ],
            rows,
            notes=[*dev_note, "Reported only; severity does not change TP (PREREG E1 M4)."],
            align="lllllllll",
        )
    )

    paths: list[Path] = []
    for table in tables:
        paths += table.write(out_dir, prov)
    return paths


SUMMARIZERS = {"e1": summarize_e1, "e2": summarize_e2, "e3": summarize_e3}


def run_mode(exp: str, run_dir: Path) -> str | None:
    manifests = [p / "manifest.json" for p in (final_slots(run_dir) if exp == "e2" else [run_dir])]
    modes = {json.loads(m.read_text(encoding="utf-8")).get("mode") for m in manifests}
    return modes.pop() if len(modes) == 1 else None


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rebuild results/summary/ from run directories")
    p.add_argument("experiment", nargs="?", choices=sorted(SUMMARIZERS))
    p.add_argument("run_dir", nargs="?", type=Path)
    p.add_argument("--out", type=Path, help="output directory (default results/summary/<exp>/)")
    p.add_argument("--allow-dev", action="store_true", help="summarise a --dev run into RUN_DIR/summary-dev/")
    p.add_argument(
        "--adjudication", type=Path, help="default experiments/e1/adjudication/<run-id>.csv when present"
    )
    args = p.parse_args(argv)
    command = "uv run --project core python -m experiments.summarize " + " ".join(
        argv if argv is not None else sys.argv[1:]
    )

    experiments = [args.experiment] if args.experiment else sorted(SUMMARIZERS)
    status = 0
    for exp in experiments:
        run_dir = args.run_dir if args.run_dir is not None else latest_final(exp)
        if run_dir is None:
            print(f"{exp}: no --final run under results/{exp}/final/ yet; nothing written")  # noqa: T201
            continue
        mode = run_mode(exp, run_dir)
        if mode != "final" and not args.allow_dev:
            print(  # noqa: T201
                f"{exp}: {run_dir} is a {mode} run; pass --allow-dev to summarise it into the run directory"
            )
            status = 2
            continue
        out = args.out or (run_dir / "summary-dev" if mode != "final" else SUMMARY / exp)
        if mode != "final" and out.resolve().is_relative_to(SUMMARY.resolve()):
            print(f"{exp}: refusing to write a {mode} run into results/summary/")  # noqa: T201
            return 2
        paths = SUMMARIZERS[exp](run_dir, out, adjudication=args.adjudication, command=command)
        print(f"{exp}: {len(paths)} files from {run_dir.name} -> {out}")  # noqa: T201
    return status


if __name__ == "__main__":
    raise SystemExit(main())

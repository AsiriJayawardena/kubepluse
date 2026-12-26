"""E1 analysis of one run directory (pre-registered rules: experiments/PREREG.md, E1).

    VIRTUAL_ENV= uv run --project core python -m experiments.e1.analyze RUN_DIR [--adjudication FILE]

Reads only the run directory (`inputs.json`, `units.jsonl`, `ground-truth.jsonl`, `kb-entries.jsonl`,
`cost.jsonl`, `unmapped.jsonl`) and writes `RUN_DIR/analysis/`:

- `metrics.json`: per tool and scored category TP/FP/FN with precision and recall (Wilson 95% CIs); the same
  per scenario condition; false positives on negative conditions; KubePulse severity checks; unscored
  classes; unmapped counts; determinism; cost (median and IQR); KB coverage; exclusions and failures.
- `per-run.jsonl`: TP/FP/FN of every tool on every processed input (replicates kept apart).
- `parity.jsonl`: every `api_removed` unit any tool or the ground truth names, per condition, with the tools
  that report it; `disagreement` is true unless all four tools agree.
- `adjudication-todo.csv`: units outside the ground truth, without the tool that produced them, for the
  author to label `true_risk | false_alarm | unclear` (PREREG E1 "Unplanned findings").

Matching (PREREG E1 M1-M4): a unit is `(category, kind, namespace, name)`; inputs with
`namespace_wildcard` let a unit without a namespace match the one expected unit of the same category, kind
and name. Within a condition (one configuration state, replicate runs), a ground-truth unit is a TP for a
tool when the tool reports it in **every** processed run, and a reported unit outside the ground truth is a
FP when the tool reports it in **any** run. Inputs the harness could not process (`failed`) and excluded
inputs are listed, not scored; a tool that failed on a processed input simply reported nothing there.

Every condition belongs to one group (`tier1`, or `real-upgrade` for the Tier 2 runs whose outcomes were
known before the freeze). The top-level category, negative and adjudicated tallies cover `tier1` only;
`groups` holds the same tallies for each other group, and no tally pools two groups (PREREG E1.3).
`unplanned_high` lists KubePulse's units outside the ground truth at severity high or above (H1c).
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from experiments.common.manifest import read_jsonl, write_json, write_jsonl
from experiments.common.normalize import (
    BASELINES,
    SCORED_CATEGORIES,
    TOOLS,
    UNSCORED_CLASSES,
    Unit,
    severity_at_least,
)
from experiments.common.stats import Confusion, median_iqr

Key = tuple[str, str, str, str]  # (category, kind, namespace, name)
PRIMARY_GROUP = "tier1"
ADJUDICATION_LABELS = ("true_risk", "false_alarm", "unclear")


def _key(d: Mapping[str, Any]) -> Key:
    return (str(d["category"]), str(d["kind"]), str(d.get("namespace") or ""), str(d["name"]))


def wildcard_map(predicted: Iterable[Key], expected: Iterable[Key]) -> dict[Key, Key]:
    """M3: a predicted key with namespace "" maps to the single expected key with its category, kind, name."""
    by_name: dict[tuple[str, str, str], list[Key]] = defaultdict(list)
    for e in expected:
        by_name[(e[0], e[1], e[3])].append(e)
    out = {}
    for p in predicted:
        if p[2] == "":
            candidates = by_name.get((p[0], p[1], p[3]), [])
            if len(candidates) == 1:
                out[p] = candidates[0]
    return out


def load_run(run_dir: Path) -> dict[str, Any]:
    return {
        "inputs": json.loads((run_dir / "inputs.json").read_text(encoding="utf-8")),
        "units": [Unit.from_dict(u) for u in read_jsonl(run_dir / "units.jsonl")],
        "expected": read_jsonl(run_dir / "ground-truth.jsonl"),
        "kb": read_jsonl(run_dir / "kb-entries.jsonl"),
        "cost": read_jsonl(run_dir / "cost.jsonl"),
        "unmapped": read_jsonl(run_dir / "unmapped.jsonl"),
        "manifest": json.loads((run_dir / "manifest.json").read_text(encoding="utf-8")),
        "result": json.loads((run_dir / "result.json").read_text(encoding="utf-8")),
    }


def _conf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    c = Confusion(tp, fp, fn)
    p, r = c.precision, c.recall
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": p.estimate,
        "precision_ci": [p.low, p.high],
        "recall": r.estimate,
        "recall_ci": [r.low, r.high],
    }


def load_adjudication(path: Path | None) -> dict[tuple[str, Key], tuple[str, str]]:
    if path is None or not path.is_file():
        return {}
    out = {}
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            label = (row.get("label") or "").strip()
            if not label:
                continue
            if label not in ADJUDICATION_LABELS:
                raise ValueError(f"{path}: label {label!r} is not one of {ADJUDICATION_LABELS}")
            key = (row["category"], row["kind"], row.get("namespace") or "", row["name"])
            out[(row["condition"], key)] = (label, (row.get("reason") or "").strip())
    return out


def analyze_run(run_dir: Path, *, adjudication: Path | None = None) -> dict[str, Any]:
    data = load_run(run_dir)
    inputs = data["inputs"]
    processed = [r for r in inputs if r.get("status") in ("ok", "partial")]
    by_input: dict[str, dict[str, set[Key]]] = defaultdict(lambda: defaultdict(set))
    unscored: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    unit_info: dict[tuple[str, str, Key], Unit] = {}
    for u in data["units"]:
        if u.category in SCORED_CATEGORIES:
            by_input[u.input_id][u.tool].add(u.key)
            unit_info[(u.input_id, u.tool, u.key)] = u
        else:
            unscored[u.input_id][u.tool][u.category] += 1
    expected_by_input: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in data["expected"]:
        expected_by_input[e["input_id"]].append(e)

    # ---------------------------------------------------------------- per run
    per_run = []
    cond_runs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in processed:
        iid = rec["id"]
        exp_rows = expected_by_input.get(iid, [])
        expected = {_key(e) for e in exp_rows}
        mapped_pred: dict[str, set[Key]] = {}
        for tool in TOOLS:
            pred = set(by_input[iid].get(tool, set()))
            if rec.get("namespace_wildcard"):
                m = wildcard_map(pred, expected)
                pred = {m.get(k, k) for k in pred}
            mapped_pred[tool] = pred
            c = Confusion(len(pred & expected), len(pred - expected), len(expected - pred))
            per_run.append(
                {
                    "input_id": iid,
                    "condition": rec["condition"],
                    "scenario": rec["scenario"],
                    "role": rec["role"],
                    "tool": tool,
                    "tp": c.tp,
                    "fp": c.fp,
                    "fn": c.fn,
                }
            )
        cond_runs[rec["condition"]].append(
            {"record": rec, "expected": expected, "expected_rows": exp_rows, "pred": mapped_pred}
        )

    # ---------------------------------------------------------------- per condition
    conditions: dict[str, Any] = {}
    adj = load_adjudication(adjudication)
    todo: set[tuple[str, Key]] = set()
    for cond, runs in sorted(cond_runs.items()):
        expected_sets = [r["expected"] for r in runs]
        expected = set().union(*expected_sets)
        rec0 = runs[0]["record"]
        entry: dict[str, Any] = {
            "scenario": rec0["scenario"],
            "kind": rec0["kind"],
            "negative": bool(rec0.get("negative")),
            "group": str(rec0.get("group") or PRIMARY_GROUP),
            "namespace_wildcard": bool(rec0.get("namespace_wildcard")),
            "target": rec0["target"],
            "runs": [r["record"]["id"] for r in runs],
            "roles": sorted({r["record"]["role"] for r in runs}),
            "expected": sorted(map(list, expected)),
            "expected_consistent": all(s == expected for s in expected_sets),
            "tools": {},
        }
        for tool in TOOLS:
            preds = [r["pred"][tool] for r in runs]
            every = set.intersection(*preds) if preds else set()
            anyrun = set().union(*preds)
            tp = expected & every
            fn = expected - tp
            fp = anyrun - expected
            entry["tools"][tool] = {
                "tp": sorted(map(list, tp)),
                "fn": sorted(map(list, fn)),
                "fp": sorted(map(list, fp)),
                "inconsistent": sorted(map(list, anyrun - every)),
            }
            for k in fp:
                todo.add((cond, k))
        conditions[cond] = entry

    # ---------------------------------------------------------------- aggregates
    def tally(
        selected: Iterable[str], tool: str, category: str | None, *, adjudicated: bool = False
    ) -> dict[str, Any]:
        tp = fp = fn = unclear = 0
        for cond in selected:
            t = conditions[cond]["tools"][tool]

            def cat_ok(k: Sequence[str]) -> bool:
                return category is None or k[0] == category

            tp += sum(1 for k in t["tp"] if cat_ok(k))
            fn += sum(1 for k in t["fn"] if cat_ok(k))
            for k in t["fp"]:
                if not cat_ok(k):
                    continue
                label = adj.get((cond, (k[0], k[1], k[2], k[3])), ("", ""))[0] if adjudicated else ""
                if label == "true_risk":
                    tp += 1
                elif label == "unclear":
                    unclear += 1
                else:
                    fp += 1
        out = _conf(tp, fp, fn)
        if adjudicated:
            out["unclear"] = unclear
        return out

    # KubePulse units outside the ground truth at high or above, in any run of the condition (H1c).
    unplanned_high = []
    for cond, runs in sorted(cond_runs.items()):
        for fp_key in conditions[cond]["tools"]["kubepulse"]["fp"]:
            k = (fp_key[0], fp_key[1], fp_key[2], fp_key[3])
            found = [u for r in runs if (u := unit_info.get((r["record"]["id"], "kubepulse", k)))]
            high = [u for u in found if severity_at_least(u.severity, "high")]
            if high:
                unplanned_high.append(
                    {
                        "condition": cond,
                        "group": conditions[cond]["group"],
                        "negative": conditions[cond]["negative"],
                        "unit": list(k),
                        "severities": sorted({str(u.severity) for u in high}),
                        "kb_ids": sorted({kb_id for u in high for kb_id in u.kb_ids}),
                    }
                )

    def group_tallies(group: str) -> dict[str, Any]:
        conds = [c for c in conditions if conditions[c]["group"] == group]
        neg = [c for c in conds if conditions[c]["negative"]]
        return {
            "categories": {t: {cat: tally(conds, t, cat) for cat in SCORED_CATEGORIES} for t in TOOLS},
            "categories_adjudicated": {
                t: {cat: tally(conds, t, cat, adjudicated=True) for cat in SCORED_CATEGORIES} for t in TOOLS
            }
            if adj
            else None,
            "negatives_fp": {t: {cat: tally(neg, t, cat)["fp"] for cat in SCORED_CATEGORIES} for t in TOOLS},
            "negative_conditions": neg,
            "scenarios": sorted({conditions[c]["scenario"] for c in conds}),
        }

    all_conds = list(conditions)
    primary = group_tallies(PRIMARY_GROUP)
    other_groups = sorted({conditions[c]["group"] for c in all_conds} - {PRIMARY_GROUP})
    per_condition = {cond: {tool: tally([cond], tool, None) for tool in TOOLS} for cond in all_conds}

    # KubePulse severity on TPs (M4: reported, does not change TP).
    sev_rows = []
    for cond, runs in sorted(cond_runs.items()):
        for r in runs:
            iid = r["record"]["id"]
            for e in r["expected_rows"]:
                k = _key(e)
                if k not in r["pred"]["kubepulse"]:
                    continue
                unit = unit_info.get((iid, "kubepulse", k))
                if unit is None:  # matched through the namespace wildcard
                    unit = next(
                        (
                            u
                            for (i, t, kk), u in unit_info.items()
                            if i == iid and t == "kubepulse" and (kk[0], kk[1], kk[3]) == (k[0], k[1], k[3])
                        ),
                        None,
                    )
                sev = unit.severity if unit else None
                sev_rows.append(
                    {
                        "condition": cond,
                        "input_id": iid,
                        "unit": list(k),
                        "kb_id_expected": e.get("kb_id"),
                        "kb_ids_reported": unit.kb_ids if unit else [],
                        "kb_id_match": bool(unit and e.get("kb_id") in unit.kb_ids),
                        "severity": sev,
                        "min_severity": e.get("min_severity"),
                        "severity_ok": severity_at_least(sev, e.get("min_severity")),
                    }
                )

    # ---------------------------------------------------------------- parity (api_removed)
    parity = []
    for cond, entry in conditions.items():
        keys: set[tuple[str, ...]] = {tuple(k) for k in entry["expected"] if k[0] == "api_removed"}
        for tool in TOOLS:
            for bucket in ("tp", "fp", "inconsistent"):
                keys |= {tuple(k) for k in entry["tools"][tool][bucket] if k[0] == "api_removed"}
        for k in sorted(keys):
            all_runs = [
                t
                for t in TOOLS
                if list(k) in entry["tools"][t]["tp"]
                or (list(k) in entry["tools"][t]["fp"] and list(k) not in entry["tools"][t]["inconsistent"])
            ]
            some_runs = [t for t in TOOLS if list(k) in entry["tools"][t]["inconsistent"]]
            parity.append(
                {
                    "condition": cond,
                    "scenario": entry["scenario"],
                    "group": entry["group"],
                    "category": k[0],
                    "kind": k[1],
                    "namespace": k[2],
                    "name": k[3],
                    "expected": list(k) in entry["expected"],
                    "reported_by": all_runs,
                    "reported_in_some_runs": some_runs,
                    "missed_by": [t for t in TOOLS if t not in all_runs and t not in some_runs],
                    "disagreement": len(all_runs) != len(TOOLS),
                    "kubepulse_via": _via(
                        data["units"], entry["runs"], k, wildcard=entry["namespace_wildcard"]
                    ),
                    "baseline_views": {
                        t: _views(data["units"], entry["runs"], t, k, wildcard=entry["namespace_wildcard"])
                        for t in BASELINES
                    },
                }
            )

    # ------------------------------------------------------- unscored, unmapped, determinism, cost, KB
    unscored_tot: dict[str, dict[str, int]] = {t: dict.fromkeys(UNSCORED_CLASSES, 0) for t in TOOLS}
    for iid in (r["id"] for r in processed):
        for tool, classes in unscored.get(iid, {}).items():
            for cls, n in classes.items():
                unscored_tot[tool][cls] = unscored_tot[tool].get(cls, 0) + n
    unmapped_tot: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for row in data["unmapped"]:
        unmapped_tot[row["tool"]][row["reason"]] += 1

    determinism = []
    for rec in processed:
        for tool, d in sorted((rec.get("determinism") or {}).items()):
            determinism.append({"input_id": rec["id"], "tool": tool, "equal": d.get("equal")})
    cost_rows = [r for r in data["cost"] if not r.get("warmup")]
    cost_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for r in cost_rows:
        cost_groups[(r["series"], r["input_id"], r["objects"], r["target"])].append(r)
    cost = []
    for (series, iid, objects, target), rows in sorted(
        cost_groups.items(), key=lambda kv: (kv[0][0], kv[0][2], kv[0][1], kv[0][3])
    ):
        ok = [r for r in rows if r.get("status") == "ok" and r.get("analyze_s") is not None]
        hashes = {r.get("findings_hash") for r in ok}

        def spread(field: str, scale: float = 1.0, rows: list[dict[str, Any]] = ok) -> dict[str, Any]:
            s = median_iqr([r[field] / scale for r in rows if r.get(field) is not None])
            return {"n": s.n, "median": s.median, "q1": s.q1, "q3": s.q3, "min": s.minimum, "max": s.maximum}

        cost.append(
            {
                "series": series,
                "input_id": iid,
                "objects": objects,
                "target": target,
                "runs": len(rows),
                "ok": len(ok),
                "analyze_s": spread("analyze_s"),
                "total_s": spread("total_s"),
                "process_wall_s": spread("process_wall_s"),
                "peak_rss_mib": spread("peak_rss_bytes", 1024 * 1024),
                "findings_hash_equal": len(hashes) == 1 if ok else None,
                "n_findings": sorted({int(r["n_findings"]) for r in ok if r.get("n_findings") is not None}),
            }
        )

    kb_cov: dict[str, dict[str, int]] = defaultdict(lambda: {"entries": 0, "checkable": 0, "manual": 0})
    for e in data["kb"]:
        counts = kb_cov[e["category"]]
        counts["entries"] += 1
        counts["manual" if e["check_kind"] == "manual" else "checkable"] += 1

    metrics = {
        "format": "kubepulse-e1-metrics/v1",
        "run_id": data["manifest"].get("run_id"),
        "mode": data["manifest"].get("mode"),
        "git_sha": data["manifest"].get("git_sha"),
        "kb_tag": data["manifest"].get("kb_tag"),
        "tool_versions": data["manifest"].get("tool_versions"),
        "adjudication": str(adjudication) if adj else None,
        **primary,
        "groups": {g: group_tallies(g) for g in other_groups},
        "unplanned_high": unplanned_high,
        "per_condition": per_condition,
        "conditions": conditions,
        "severity": sev_rows,
        "unscored": unscored_tot,
        "unmapped": {t: dict(v) for t, v in sorted(unmapped_tot.items())},
        "determinism": determinism,
        "cost": cost,
        "kb_coverage": dict(sorted(kb_cov.items())),
        "inputs": [
            {
                "id": r["id"],
                "condition": r.get("condition"),
                "status": r.get("status"),
                "note": r.get("note", ""),
            }
            for r in inputs
        ],
        "kubepulse_errors": {r["id"]: (r.get("kubepulse") or {}).get("error_kinds") for r in processed},
        "kubepulse_kb_version": sorted(
            {str(v) for r in processed if (v := (r.get("kubepulse") or {}).get("kb_version")) is not None}
        ),
    }
    out = run_dir / "analysis"
    out.mkdir(exist_ok=True)
    write_json(out / "metrics.json", metrics)
    write_jsonl(out / "per-run.jsonl", per_run)
    write_jsonl(out / "parity.jsonl", parity)
    with (out / "adjudication-todo.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["condition", "category", "kind", "namespace", "name", "label", "reason"])
        for cond, k in sorted(todo):
            label, reason = adj.get((cond, k), ("", ""))
            w.writerow([cond, *k, label, reason])
    return metrics


def _same(u: Unit, k: Sequence[str], *, wildcard: bool) -> bool:
    if u.key == tuple(k):
        return True
    return wildcard and u.namespace == "" and (u.category, u.kind, u.name) == (k[0], k[1], k[3])


def _via(units: Sequence[Unit], runs: Sequence[str], k: Sequence[str], *, wildcard: bool) -> list[str]:
    vias: set[str] = set()
    for u in units:
        if u.tool == "kubepulse" and u.input_id in runs and _same(u, k, wildcard=wildcard):
            via = u.source.get("via")
            vias |= set(via) if isinstance(via, list) else set()
    return sorted(vias)


def _views(
    units: Sequence[Unit], runs: Sequence[str], tool: str, k: Sequence[str], *, wildcard: bool
) -> list[str]:
    found: set[str] = set()
    for u in units:
        if u.tool == tool and u.input_id in runs and _same(u, k, wildcard=wildcard):
            found |= set(u.view.split("+"))
    return sorted(found)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Analyse one E1 run directory")
    p.add_argument("run_dir", type=Path)
    p.add_argument(
        "--adjudication", type=Path, help="CSV with the author's labels (adjudication-todo.csv filled in)"
    )
    args = p.parse_args(argv)
    analyze_run(args.run_dir, adjudication=args.adjudication)
    print(args.run_dir / "analysis")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""E1 analysis rules on a hand-built run directory, and the summary tables written from it."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from experiments.common.manifest import write_json, write_jsonl
from experiments.e1.analyze import analyze_run, wildcard_map

CRON = ("api_removed", "CronJob", "s2", "nightly")
PSP = ("api_removed", "PodSecurityPolicy", "", "restricted")
PDB = ("readiness", "PodDisruptionBudget", "s6", "critical")
EXTRA = ("api_removed", "CronJob", "kube-system", "unplanned")


def _unit(input_id: str, tool: str, key: tuple[str, str, str, str], **kw: Any) -> dict[str, Any]:
    cat, kind, ns, name = key
    return {
        "input_id": input_id,
        "tool": tool,
        "view": kw.pop("view", "snapshot"),
        "category": cat,
        "target": "1.25",
        "kind": kind,
        "namespace": ns,
        "name": name,
        "api_version": None,
        "kb_ids": kw.pop("kb_ids", []),
        "severity": kw.pop("severity", None),
        "source": kw.pop("source", {}),
    }


def _expected(
    input_id: str, key: tuple[str, str, str, str], kb_id: str = "k", min_severity: str = "medium"
) -> dict[str, Any]:
    cat, kind, ns, name = key
    return {
        "input_id": input_id,
        "category": cat,
        "kind": kind,
        "namespace": ns,
        "name": name,
        "kb_id": kb_id,
        "min_severity": min_severity,
        "target": "1.25",
    }


def _input(
    iid: str, condition: str, role: str, *, negative: bool = False, wildcard: bool = False, status: str = "ok"
) -> dict[str, Any]:
    return {
        "id": iid,
        "scenario": condition.split("/")[0],
        "run": iid.split("/")[-1],
        "role": role,
        "kind": "snapshot",
        "condition": condition,
        "target": "1.25",
        "negative": negative,
        "namespace_wildcard": wildcard,
        "status": status,
        "note": "",
        "determinism": {"kubepulse": {"equal": True}, "pluto": {"equal": True}},
    }


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    rd = tmp_path / "run"
    rd.mkdir()
    inputs = [
        _input("S2/f1", "S2/pre", "fault"),
        _input("S2/f2", "S2/pre", "fault"),
        _input("S2/c1", "S2/neg", "control", negative=True),
        _input("S2/m", "S2/manifests", "fault", wildcard=True),
        _input("S6/f1", "S6/pre", "fault"),
        _input("S6/broken", "S6/pre", "fault", status="failed"),
        {"id": "S6/dev-1", "condition": "S6/excluded", "status": "excluded", "note": "development run"},
    ]
    units = [
        # KubePulse finds both API units in both runs, and the PDB.
        *[
            _unit(i, "kubepulse", k, kb_ids=["k"], severity="medium", source={"via": ["last-applied"]})
            for i in ("S2/f1", "S2/f2")
            for k in (CRON, PSP)
        ],
        _unit("S6/f1", "kubepulse", PDB, kb_ids=["readiness-pdb-blocks-drain"], severity="medium"),
        # Pluto finds CRON in both runs but PSP only in f1 (not every run: FN), plus an unplanned unit in f2.
        _unit("S2/f1", "pluto", CRON),
        _unit("S2/f2", "pluto", CRON),
        _unit("S2/f1", "pluto", PSP),
        _unit("S2/f2", "pluto", EXTRA),
        # kubent: both, both runs. kubepug: CRON only.
        *[_unit(i, "kubent", k) for i in ("S2/f1", "S2/f2") for k in (CRON, PSP)],
        *[_unit(i, "kubepug", CRON) for i in ("S2/f1", "S2/f2")],
        # A false positive on the negative condition, and an unscored deprecation.
        _unit("S2/c1", "kubepug", CRON),
        _unit("S2/c1", "pluto", ("deprecation", "HorizontalPodAutoscaler", "s2", "h")),
        # Manifests without a namespace: matches the expected unit through the wildcard.
        _unit(
            "S2/m", "kubepulse", ("api_removed", "CronJob", "", "nightly"), kb_ids=["k"], severity="medium"
        ),
        _unit("S2/m", "pluto", ("api_removed", "CronJob", "", "nightly")),
    ]
    expected = [
        _expected("S2/f1", CRON),
        _expected("S2/f1", PSP),
        _expected("S2/f2", CRON),
        _expected("S2/f2", PSP),
        _expected("S2/m", CRON),
        _expected("S6/f1", PDB, "readiness-pdb-blocks-drain"),
    ]
    write_json(rd / "inputs.json", inputs)
    write_jsonl(rd / "units.jsonl", units)
    write_jsonl(rd / "ground-truth.jsonl", expected)
    write_jsonl(
        rd / "kb-entries.jsonl",
        [
            {
                "kb_id": "k",
                "change_type": "api_removed",
                "check_kind": "api_removed",
                "category": "api_removed",
            },
            {"kb_id": "m", "change_type": "behavior_changed", "check_kind": "manual", "category": "other"},
        ],
    )
    write_jsonl(
        rd / "cost.jsonl",
        [
            {
                "series": "synthetic",
                "input_id": "synthetic-1000",
                "objects": 1000,
                "target": "1.25",
                "rep": r,
                "warmup": r == 0,
                "status": "ok",
                "analyze_s": 1.0 + r,
                "total_s": 1.5 + r,
                "process_wall_s": 2.0 + r,
                "peak_rss_bytes": 50 * 2**20,
                "findings_hash": "h",
                "n_findings": 3,
            }
            for r in range(4)
        ],
    )
    write_jsonl(
        rd / "unmapped.jsonl",
        [
            {
                "input_id": "S2/f1",
                "tool": "kubent",
                "view": "stored",
                "reason": "non-JSON output line",
                "raw": "x",
            }
        ],
    )
    write_json(
        rd / "manifest.json",
        {
            "run_id": "test-run",
            "mode": "final",
            "git_sha": "abc",
            "kb_tag": "kb-v1",
            "tool_versions": {},
            "platform": {},
        },
    )
    write_json(rd / "result.json", {"status": "complete"})
    return rd


def test_condition_rules(run_dir: Path) -> None:
    m = analyze_run(run_dir)
    pre = m["conditions"]["S2/pre"]["tools"]
    assert sorted(map(tuple, pre["kubepulse"]["tp"])) == sorted([CRON, PSP])
    # PSP reported by Pluto in one of two runs: not a TP (every run), listed as inconsistent.
    assert [tuple(k) for k in pre["pluto"]["tp"]] == [CRON]
    assert [tuple(k) for k in pre["pluto"]["fn"]] == [PSP]
    assert sorted(map(tuple, pre["pluto"]["inconsistent"])) == sorted([EXTRA, PSP])
    # An unplanned unit in any run is a FP.
    assert [tuple(k) for k in pre["pluto"]["fp"]] == [EXTRA]
    # The failed input is not scored; the excluded one is listed.
    assert m["conditions"]["S6/pre"]["runs"] == ["S6/f1"]
    assert {i["id"]: i["status"] for i in m["inputs"]}["S6/broken"] == "failed"


def test_category_totals_and_negatives(run_dir: Path) -> None:
    m = analyze_run(run_dir)
    api = m["categories"]["kubepulse"]["api_removed"]
    assert (api["tp"], api["fp"], api["fn"]) == (
        3,
        0,
        0,
    )  # CRON, PSP (pre) and CRON (manifests, via wildcard)
    assert api["recall"] == 1.0
    pl = m["categories"]["pluto"]["api_removed"]
    assert (pl["tp"], pl["fp"], pl["fn"]) == (2, 1, 1)
    pug = m["categories"]["kubepug"]["api_removed"]
    assert (pug["tp"], pug["fp"], pug["fn"]) == (1, 1, 2)
    assert m["categories"]["pluto"]["readiness"]["fn"] == 1
    assert m["negatives_fp"]["kubepug"]["api_removed"] == 1
    assert m["negatives_fp"]["kubepulse"]["api_removed"] == 0
    assert m["unscored"]["pluto"]["deprecation"] == 1
    assert m["unmapped"] == {"kubent": {"non-JSON output line": 1}}
    assert m["kb_coverage"]["other"] == {"entries": 1, "checkable": 0, "manual": 1}


def test_other_groups_are_never_pooled_with_tier1(run_dir: Path, tmp_path: Path) -> None:
    from experiments.summarize import summarize_e1

    before = analyze_run(run_dir)
    assert before["groups"] == {}
    flag = ("flag_removed", "Node", "", "w1")
    inputs = json.loads((run_dir / "inputs.json").read_text(encoding="utf-8"))
    inputs += [
        {**_input("S9/f", "S9/pre", "fault"), "group": "real-upgrade"},
        {**_input("S10/c", "S10/clean", "control", negative=True), "group": "real-upgrade"},
    ]
    write_json(run_dir / "inputs.json", inputs)
    with (run_dir / "units.jsonl").open("a", encoding="utf-8") as fh:
        for iid in ("S9/f", "S10/c"):
            fh.write(json.dumps(_unit(iid, "kubepulse", flag, kb_ids=["f"], severity="critical")) + "\n")
    with (run_dir / "ground-truth.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_expected("S9/f", flag, "f", "high")) + "\n")

    m = analyze_run(run_dir)
    for key in ("categories", "negatives_fp", "negative_conditions", "scenarios"):
        assert m[key] == before[key], key
    real = m["groups"]["real-upgrade"]
    cell = real["categories"]["kubepulse"]["flag_removed"]
    assert (cell["tp"], cell["fp"], cell["fn"]) == (1, 1, 0)
    assert real["categories"]["kubepulse"]["api_removed"]["tp"] == 0
    assert real["negatives_fp"]["kubepulse"]["flag_removed"] == 1
    assert real["negative_conditions"] == ["S10/clean"]
    summarize_e1(run_dir, tmp_path / "s", adjudication=None, command="test")
    real_md = (tmp_path / "s" / "e1-categories-real-upgrade.md").read_text(encoding="utf-8")
    assert "known before the pre-registration" in real_md
    assert "flag_removed | 1 | 1/1/0" in real_md
    tier1_md = (tmp_path / "s" / "e1-categories.md").read_text(encoding="utf-8")
    assert "flag_removed | 0 | 0/0/0" in tier1_md
    assert "known before the pre-registration" not in tier1_md


def test_unplanned_high_lists_only_high_kubepulse_units_outside_the_ground_truth(run_dir: Path) -> None:
    assert analyze_run(run_dir)["unplanned_high"] == []  # the fixture's units are planned, or a baseline's
    with (run_dir / "units.jsonl").open("a", encoding="utf-8") as fh:
        for iid, name, severity in (
            ("S2/f2", "one-run-only", "high"),
            ("S2/c1", "on-a-negative", "critical"),
            ("S2/f1", "too-low", "medium"),
        ):
            key = ("api_removed", "CronJob", "x", name)
            fh.write(json.dumps(_unit(iid, "kubepulse", key, kb_ids=["k"], severity=severity)) + "\n")
    rows = analyze_run(run_dir)["unplanned_high"]
    assert [(r["condition"], r["unit"][3], r["severities"], r["negative"]) for r in rows] == [
        ("S2/neg", "on-a-negative", ["critical"], True),
        ("S2/pre", "one-run-only", ["high"], False),
    ]


def test_parity_lists_every_disagreement(run_dir: Path) -> None:
    analyze_run(run_dir)
    rows = [
        json.loads(line)
        for line in (run_dir / "analysis" / "parity.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    pre = {(r["kind"], r["name"]): r for r in rows if r["condition"] == "S2/pre"}
    assert pre[("CronJob", "nightly")]["reported_by"] == ["kubepulse", "pluto", "kubent", "kubepug"]
    assert not pre[("CronJob", "nightly")]["disagreement"]
    psp = pre[("PodSecurityPolicy", "restricted")]
    assert psp["disagreement"]
    assert psp["missed_by"] == ["kubepug"]
    assert psp["reported_in_some_runs"] == ["pluto"]
    assert pre[("CronJob", "unplanned")]["expected"] is False
    manifest = next(r for r in rows if r["condition"] == "S2/manifests")
    assert manifest["namespace"] == "s2"
    assert manifest["missed_by"] == ["kubent", "kubepug"]


def test_adjudication_changes_only_the_adjudicated_table(run_dir: Path, tmp_path: Path) -> None:
    m = analyze_run(run_dir)
    assert m["categories_adjudicated"] is None
    todo = list(csv.DictReader((run_dir / "analysis" / "adjudication-todo.csv").open(encoding="utf-8")))
    assert {(r["condition"], r["name"]) for r in todo} == {("S2/pre", "unplanned"), ("S2/neg", "nightly")}
    assert "tool" not in todo[0]  # blinded: no tool column
    labels = tmp_path / "labels.csv"
    with labels.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(todo[0]))
        w.writeheader()
        for r in todo:
            w.writerow(
                {**r, "label": "true_risk" if r["name"] == "unplanned" else "unclear", "reason": "test"}
            )
    m = analyze_run(run_dir, adjudication=labels)
    assert m["categories"]["pluto"]["api_removed"]["fp"] == 1  # strict table unchanged
    adj = m["categories_adjudicated"]["pluto"]["api_removed"]
    assert (adj["tp"], adj["fp"], adj["unclear"]) == (3, 0, 0)
    assert m["categories_adjudicated"]["kubepug"]["api_removed"]["unclear"] == 1


def test_bad_adjudication_label_is_refused(run_dir: Path, tmp_path: Path) -> None:
    labels = tmp_path / "labels.csv"
    labels.write_text(
        "condition,category,kind,namespace,name,label,reason\nS2/pre,api_removed,CronJob,kube-system,unplanned,maybe,x\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="not one of"):
        analyze_run(run_dir, adjudication=labels)


def test_severity_and_cost(run_dir: Path) -> None:
    m = analyze_run(run_dir)
    assert all(s["severity_ok"] for s in m["severity"])
    assert any(s["unit"][3] == "nightly" and s["input_id"] == "S2/m" for s in m["severity"])
    (cost,) = m["cost"]
    assert cost["runs"] == 3  # warm-up excluded
    assert cost["analyze_s"]["median"] == 3.0
    assert cost["peak_rss_mib"]["median"] == 50.0
    assert cost["findings_hash_equal"] is True


def test_wildcard_needs_a_unique_match() -> None:
    expected = [("api_removed", "CronJob", "a", "x"), ("api_removed", "CronJob", "b", "x")]
    assert wildcard_map([("api_removed", "CronJob", "", "x")], expected) == {}
    assert wildcard_map([("api_removed", "CronJob", "", "x")], expected[:1]) == {
        ("api_removed", "CronJob", "", "x"): expected[0]
    }


def test_summary_tables(run_dir: Path, tmp_path: Path) -> None:
    from experiments.summarize import summarize_e1

    out = tmp_path / "summary"
    paths = summarize_e1(run_dir, out, adjudication=None, command="test")
    names = {p.name for p in paths}
    for table in (
        "e1-categories",
        "e1-conditions",
        "e1-api-parity",
        "e1-negatives",
        "e1-unplanned-high",
        "e1-determinism",
        "e1-cost",
        "e1-kb-coverage",
        "e1-unscored",
        "e1-inputs",
        "e1-kubepulse-severity",
    ):
        for ext in ("csv", "md", "tex", "provenance.json"):
            assert f"{table}.{ext}" in names
    tex = (out / "e1-categories.tex").read_text(encoding="utf-8")
    assert "\\toprule" in tex
    assert "api\\_removed" in tex
    prov = json.loads((out / "e1-categories.provenance.json").read_text(encoding="utf-8"))
    assert prov["run_ids"] == ["run"]
    assert prov["kb_tag"] == "kb-v1"
    assert prov["prompt_version"] is None
    again = tmp_path / "again"
    summarize_e1(run_dir, again, adjudication=None, command="test")
    for p in paths:
        assert p.read_bytes() == (again / p.name).read_bytes(), p.name  # deterministic outputs


def test_summarize_refuses_dev_runs_for_results_summary(run_dir: Path) -> None:
    from experiments import summarize

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    write_json(run_dir / "manifest.json", {**manifest, "mode": "dev"})
    assert summarize.main(["e1", str(run_dir)]) == 2
    assert summarize.main(["e1", str(run_dir), "--allow-dev", "--out", str(summarize.SUMMARY / "e1")]) == 2
    assert summarize.main(["e1", str(run_dir), "--allow-dev"]) == 0
    assert (run_dir / "summary-dev" / "e1-categories.md").read_text(encoding="utf-8").count("DEV RUN") == 1

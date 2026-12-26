"""End-to-end checks of experiments/e1/run.py on synthetic inputs (never on evaluation data)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from experiments.common import normalize as nz
from experiments.e1 import baselines as bl
from experiments.e1 import run as e1run

REPO = Path(__file__).resolve().parents[2]
EXE = ".exe" if sys.platform == "win32" else ""
CFG = yaml.safe_load((REPO / "experiments" / "e1" / "config.yaml").read_text(encoding="utf-8"))
HAVE_BASELINES = all((REPO / f"{CFG['baselines'][t]['binary']}{EXE}").is_file() for t in nz.BASELINES)
needs_baselines = pytest.mark.skipif(
    not HAVE_BASELINES, reason="pinned baselines not installed (bash hack/tools.sh baselines)"
)


def test_final_is_refused_by_the_gates_and_the_refusal_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from experiments.common import gates

    failing = [gates.GateResult("clean_tree", False, "dirty for the test")]
    monkeypatch.setattr(gates, "run_gates", lambda *a, **k: failing)
    code = e1run.main(["--final", "--out-root", str(tmp_path), "--run-id", "refused"])
    assert code == 2
    result = json.loads((tmp_path / "final" / "refused" / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "refused"
    assert result["pass"] is None
    assert "clean_tree" in result["note"]
    assert (
        json.loads((tmp_path / "final" / "refused" / "gates.json").read_text(encoding="utf-8"))["passed"]
        is False
    )
    assert not (tmp_path / "final" / "refused" / "inputs.json").exists()  # nothing was analysed


def test_final_inputs_keep_the_real_upgrades_in_their_own_group() -> None:
    """Only the input list is built here: no snapshot is read and no tool runs."""
    specs = e1run.final_inputs(CFG, nz.kb_categories(REPO / "kb"))
    real = [s for s in specs if s.group == "real-upgrade"]
    assert {s.scenario.split("-")[0] for s in real} == {"S9", "S10", "S13"}
    assert {s.group for s in specs} == {"tier1", "real-upgrade"}
    for s in specs:
        root = "tier2" if s.group == "real-upgrade" else "scenarios"
        if s.kind == "snapshot":
            assert s.path.is_relative_to(REPO / "results" / root)
        assert s.record()["group"] == s.group
    assert {(s.scenario.split("-")[0], s.run) for s in real if s.role == "excluded"} == {
        ("S9", "first-fault"),
        ("S9", "fault-1"),
        ("S13", "fault-1"),
    }
    assert {s.condition for s in real if s.negative} == {
        "S9-removed-kubelet-flag/pre-accepted-flag",
        "S10-clean-upgrade/pre-clean",
        "S13-cgroup-v1/pre-cgroup-v2",
    }


def test_dev_inputs_are_generated_inside_the_run_directory(tmp_path: Path) -> None:
    kb = nz.kb_categories(REPO / "kb")
    specs = e1run.dev_inputs(
        {
            "dev": {
                "inputs": [
                    {
                        "id": "synth/x",
                        "objects": 250,
                        "seed": 4,
                        "plants": ["api-1.25"],
                        "role": "fault",
                        "manifests": True,
                    }
                ]
            },
            "manifest_namespace_wildcard": True,
        },
        tmp_path,
        kb,
    )
    assert [s.kind for s in specs] == ["snapshot", "manifests"]
    for s in specs:
        assert s.path.resolve().is_relative_to(tmp_path.resolve())
        assert "results" not in s.path.relative_to(tmp_path).parts
        assert s.expected


@pytest.mark.analyzer
@needs_baselines
def test_dev_run_end_to_end(tmp_path: Path) -> None:
    cfg = dict(CFG)
    cfg["dev"] = {
        "inputs": [
            {
                "id": "synth/api",
                "objects": 250,
                "seed": 3,
                "plants": ["api-1.25", "readiness"],
                "role": "fault",
                "manifests": True,
            }
        ],
        "cost": {"sizes": [1000], "repetitions": 1, "targets": ["1.25"]},
    }
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    code = e1run.main(
        ["--dev", "--config", str(config), "--out-root", str(tmp_path / "out"), "--run-id", "t"]
    )
    run_dir = tmp_path / "out" / "dev" / "t"
    assert code == 0, (run_dir / "runner.log").read_text(encoding="utf-8")
    m = json.loads((run_dir / "analysis" / "metrics.json").read_text(encoding="utf-8"))
    kp = m["categories"]["kubepulse"]
    assert (kp["api_removed"]["tp"], kp["api_removed"]["fn"], kp["readiness"]["tp"]) == (8, 0, 2)
    assert m["categories"]["pluto"]["readiness"]["fn"] == 2
    assert all(d["equal"] for d in m["determinism"])
    assert [c["objects"] for c in m["cost"]] == [1000]
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "dev"
    assert manifest["kb_tag"] == "kb-v1"
    assert set(manifest["tool_sha256"]) == {"pluto", "kubent", "kubepug", "kubepug-database"}
    assert manifest["seeds"]["cost-1000"] == 1001
    assert (
        json.loads((run_dir / "gates.json").read_text(encoding="utf-8"))["passed"] is None
    )  # dev: recorded only
    assert not (run_dir / "cost-work").exists()  # synthetic cost snapshots are deleted


@pytest.mark.baselines
@needs_baselines
@pytest.mark.parametrize("tool", ["pluto", "kubent", "kubepug"])
def test_recorded_samples_match_the_pinned_binaries(tool: str, tmp_path: Path) -> None:
    """data/samples/outputs/ still describe what the pinned versions print (re-record if this fails)."""
    import shutil

    manifests = tmp_path / "m"
    shutil.copytree(Path(__file__).resolve().parent / "data" / "samples" / "manifests", manifests)
    binary = REPO / f"{CFG['baselines'][tool]['binary']}{EXE}"
    files = sorted(p.name for p in manifests.iterdir())
    argv = {
        "pluto": bl.pluto_cmd(binary, "1.25"),
        "kubent": bl.kubent_cmd(binary, files, "1.25"),
        "kubepug": bl.kubepug_cmd(binary, ".", "1.25", REPO / CFG["baselines"]["kubepug"]["database"]),
    }[tool]
    run = bl.run_tool(
        tool,
        "manifests",
        argv,
        cwd=manifests,
        env=bl.offline_env(tmp_path / "kc"),
        out_dir=tmp_path / "out",
        timeout_s=120,
    )
    live, _ = nz.baseline_units(
        tool,
        (tmp_path / "out" / run.stdout_file).read_text(encoding="utf-8"),
        input_id="i",
        view="v",
        target="1.25",
    )
    recorded, _ = nz.baseline_units(
        tool,
        (Path(__file__).resolve().parent / "data" / "samples" / "outputs" / f"{tool}.json").read_text(
            encoding="utf-8"
        ),
        input_id="i",
        view="v",
        target="1.25",
    )
    assert {u.key for u in live} == {u.key for u in recorded}

"""`kubepulse analyze`, `diff` and `kb validate`: contract, exit codes, golden S1 output."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse import cli
from kubepulse.cli import main
from kubepulse.snapshot.writer import write_snapshot

from conftest import (
    DATA_DIR,
    MASTER,
    REPO_ROOT,
    S1_ID,
    S1_NEGATIVE,
    S1_POSITIVE,
    SCHEMA_PATH,
    TEST_KB,
    bgppeer,
    cp_node,
    k8s_node,
)

KB_ARGS = ["--kb", str(TEST_KB), "--schema", str(SCHEMA_PATH)]
GOLDEN = DATA_DIR / "golden" / "s1-findings.json"


def analyze_json(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    code = main(["analyze", *argv, *KB_ARGS])
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


# ======================================================================= analyze


class TestAnalyze:
    def test_golden_s1(self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
        code, doc = analyze_json(
            capsys, "--snapshot", str(S1_POSITIVE), "--target", "1.24", "--format", "json"
        )
        assert code == 3
        assert doc == json.loads(GOLDEN.read_text(encoding="utf-8"))
        [finding] = doc["findings"]
        assert finding["kb_id"] == S1_ID
        assert finding["severity"] == "critical"
        assert finding["field"] == "spec.peerSelector"
        assert finding["object"]["apiVersion"] == "crd.projectcalico.org/v1"
        assert finding["evidence"]["before"] == ["cp-1"]
        assert finding["evidence"]["after"] == []

    def test_negative_exits_0(self, capsys: pytest.CaptureFixture[str]) -> None:
        code, doc = analyze_json(capsys, "--snapshot", str(S1_NEGATIVE), "--target", "1.24")
        assert code == 0
        assert doc["findings"] == []
        assert doc["coverage"]["applicable_entries"] == 1

    def test_markdown(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert (
            main(["analyze", "--snapshot", str(S1_POSITIVE), "--target", "1.24", "--format", "md", *KB_ARGS])
            == 3
        )
        out = capsys.readouterr().out
        assert out.startswith("# KubePulse pre-change analysis: 1.23 -> 1.24")
        assert (
            "| critical | `k8s-1.24-kubeadm-master-label-removed` | BGPPeer/peer-with-route-reflectors |"
            in out
        )

    def test_out_file(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        target = tmp_path / "findings.json"
        argv = ["analyze", "--snapshot", str(S1_POSITIVE), "--target", "1.24", "--out", str(target), *KB_ARGS]
        assert main(argv) == 3
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "1 findings (highest: critical)" in captured.err
        assert json.loads(target.read_text(encoding="utf-8"))["findings"][0]["severity"] == "critical"

    def test_target_not_crossing_version(self, capsys: pytest.CaptureFixture[str]) -> None:
        code, doc = analyze_json(capsys, "--snapshot", str(S1_POSITIVE), "--target", "1.23")
        assert code == 0
        assert doc["coverage"]["applicable_entries"] == 0

    def test_directory_snapshot_and_helm_releases(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        write_snapshot(
            tmp_path,
            [cp_node(), k8s_node("w-1"), bgppeer("rr", f"has({MASTER})")],
            source="kubectl",
            server_version="v1.23.17",
        )
        (tmp_path / "helm-releases.jsonl").write_text(
            json.dumps({"name": "r", "namespace": "n", "chart": "c", "manifests": []}) + "\n",
            encoding="utf-8",
        )
        code, doc = analyze_json(capsys, "--snapshot", str(tmp_path), "--target", "1.24")
        assert code == 3
        assert doc["snapshot"]["source"] == "kubectl"
        assert doc["current_version"] == "1.23"

    def test_from_manifests_with_nodes(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        nodes = tmp_path / "nodes"
        write_snapshot(nodes, [cp_node(), k8s_node("w-1")], source="kubectl", server_version="v1.23.17")
        manifests = tmp_path / "manifests"
        (manifests / "calico").mkdir(parents=True)
        (manifests / "calico" / "peer.yaml").write_text(
            yaml.safe_dump_all([bgppeer("rr", f"has({MASTER})"), {"just": "a value"}]), encoding="utf-8"
        )
        (manifests / "list.json").write_text(
            json.dumps({"apiVersion": "v1", "kind": "List", "items": [k8s_node("ignored-node")]}),
            encoding="utf-8",
        )
        (manifests / "README.md").write_text("not a manifest", encoding="utf-8")
        argv = ["--from-manifests", str(manifests), "--nodes-from", str(nodes), "--target", "1.24"]
        code, doc = analyze_json(capsys, *argv)
        assert code == 3
        assert doc["snapshot"]["source"] == "manifests"
        assert doc["findings"][0]["evidence"]["before"] == ["cp-1"]  # nodes come from --nodes-from only

    def test_from_manifests_needs_a_version(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        (tmp_path / "peer.yaml").write_text(yaml.safe_dump(bgppeer("rr", f"has({MASTER})")), encoding="utf-8")
        assert main(["analyze", "--from-manifests", str(tmp_path), "--target", "1.24", *KB_ARGS]) == 2
        assert "--current" in capsys.readouterr().err
        code, doc = analyze_json(
            capsys, "--from-manifests", str(tmp_path), "--target", "1.24", "--current", "1.23"
        )
        assert code == 0  # no nodes: nothing loses the label
        assert doc["current_version"] == "1.23"

    def test_invalid_manifest_yaml(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        (tmp_path / "bad.yaml").write_text("a: [", encoding="utf-8")
        assert (
            main(
                [
                    "analyze",
                    "--from-manifests",
                    str(tmp_path),
                    "--target",
                    "1.24",
                    "--current",
                    "1.23",
                    *KB_ARGS,
                ]
            )
            == 2
        )
        assert "bad.yaml" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "argv",
        [
            ["--snapshot", "MISSING", "--target", "1.24"],
            ["--snapshot", "POS", "--target", "latest"],
            ["--snapshot", "POS", "--target", "1.22"],
            ["--snapshot", "POS", "--nodes-from", "POS", "--target", "1.24"],
        ],
    )
    def test_usage_errors_exit_2(self, argv: list[str], tmp_path: Path) -> None:
        argv = [
            str(tmp_path / "missing") if a == "MISSING" else str(S1_POSITIVE) if a == "POS" else a
            for a in argv
        ]
        assert main(["analyze", *argv, *KB_ARGS]) == 2

    @pytest.mark.parametrize(
        "argv",
        [
            ["analyze", "--target", "1.24"],
            ["analyze", "--snapshot", "x"],
            ["analyze", "--snapshot", "x", "--from-manifests", "y", "--target", "1.24"],
            ["analyze", "--snapshot", "x", "--target", "1.24", "--format", "yaml"],
        ],
    )
    def test_argparse_errors_exit_2(self, argv: list[str]) -> None:
        with pytest.raises(SystemExit) as excinfo:
            main(argv)
        assert excinfo.value.code == 2

    def test_missing_kb_exits_2(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        argv = ["analyze", "--snapshot", str(S1_POSITIVE), "--target", "1.24", "--kb", str(tmp_path / "kb")]
        assert main(argv) == 2
        assert "does not exist" in capsys.readouterr().err

    def test_kb_problems_are_reported_and_skipped(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        (kb / "k8s" / "1.24" / "k8s-1.24-broken.yaml").write_text("id: k8s-1.24-broken\n", encoding="utf-8")
        argv = [
            "analyze",
            "--snapshot",
            str(S1_POSITIVE),
            "--target",
            "1.24",
            "--kb",
            str(kb),
            "--schema",
            str(SCHEMA_PATH),
        ]
        assert main(argv) == 3
        assert "1 KB entries have problems" in capsys.readouterr().err

    def test_default_kb_is_repo_kb(self) -> None:
        assert REPO_ROOT / "kb" == cli.DEFAULT_KB

    def test_scenario_runner_invocation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """scenarios/run.sh calls `analyze --snapshot DIR --target 1.24 --format json`, default KB."""
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        (kb / "schema").mkdir()
        shutil.copy(SCHEMA_PATH, kb / "schema" / "kb-entry.schema.json")
        monkeypatch.setattr(cli, "DEFAULT_KB", kb)
        code = main(["analyze", "--snapshot", str(S1_POSITIVE), "--target", "1.24", "--format", "json"])
        doc = json.loads(capsys.readouterr().out)
        assert code == 3
        assert isinstance(doc["findings"], list)
        assert doc["findings"][0]["object"]["name"] == "peer-with-route-reflectors"

    def test_invalid_source_date_epoch_falls_back(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "soon")
        code, doc = analyze_json(capsys, "--snapshot", str(S1_NEGATIVE), "--target", "1.24")
        assert code == 0
        assert doc["generated_at"] != "1970-01-01T00:00:00Z"


# ======================================================================= diff


class TestDiffCli:
    def _snapshots(self, tmp_path: Path) -> tuple[Path, Path]:
        a, b = tmp_path / "a", tmp_path / "b"
        write_snapshot(a, [cp_node(), k8s_node("w-1")], source="kubectl")
        after = cp_node()
        del after["metadata"]["labels"][MASTER]
        write_snapshot(b, [after, k8s_node("w-2")], source="kubectl")
        return a, b

    def test_json(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        a, b = self._snapshots(tmp_path)
        assert main(["diff", str(a), str(b)]) == 0
        doc = json.loads(capsys.readouterr().out)
        assert doc["added"] == ["/Node//w-2"]
        assert doc["removed"] == ["/Node//w-1"]
        assert doc["changed"][0]["patch"] == [
            {"op": "remove", "path": "/metadata/labels/node-role.kubernetes.io~1master"}
        ]

    def test_markdown(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        a, b = self._snapshots(tmp_path)
        assert main(["diff", str(a), str(b), "--format", "md"]) == 0
        out = capsys.readouterr().out
        assert "## Changed (1)" in out
        assert "- remove `/metadata/labels/node-role.kubernetes.io~1master`" in out

    def test_missing_snapshot(self, tmp_path: Path) -> None:
        assert main(["diff", str(tmp_path / "x"), str(tmp_path / "y")]) == 2


# ======================================================================= kb validate


class TestKbValidate:
    def test_ok(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert main(["kb", "validate", str(TEST_KB), "--schema", str(SCHEMA_PATH)]) == 0
        assert "KB OK: 1 valid entries, 0 problems; fixtures 2 passed, 0 failed\n" in capsys.readouterr().out

    def test_json(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert main(["kb", "validate", str(TEST_KB), "--schema", str(SCHEMA_PATH), "--output", "json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["ok"] is True
        assert report["kb_version"] == "kb-test-local"
        assert [f["status"] for f in report["fixtures"]] == ["pass", "pass"]

    def test_fixture_failure_exits_1(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        negative = kb / "fixtures" / S1_ID / "negative" / "objects.yaml"
        negative.write_text(
            negative.read_text(encoding="utf-8").replace(
                "has(node-role.kubernetes.io/master) || has(node-role.kubernetes.io/control-plane)",
                "has(node-role.kubernetes.io/master)",
            ),
            encoding="utf-8",
        )
        assert main(["kb", "validate", str(kb), "--schema", str(SCHEMA_PATH)]) == 1
        out = capsys.readouterr().out
        assert "[fixture_negative] unexpected finding: BGPPeer/peer-with-route-reflectors" in out

    def test_fixture_version_must_trigger(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        meta = kb / "fixtures" / S1_ID / "positive" / "meta.yaml"
        meta.write_text(
            meta.read_text(encoding="utf-8").replace('target_version: "1.24"', 'target_version: "1.23"'),
            encoding="utf-8",
        )
        assert main(["kb", "validate", str(kb), "--schema", str(SCHEMA_PATH)]) == 1
        assert "do not trigger" in capsys.readouterr().out

    def test_schema_problem_exits_1(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        (kb / "k8s" / "1.24" / "k8s-1.24-broken.yaml").write_text("id: k8s-1.24-broken\n", encoding="utf-8")
        assert main(["kb", "validate", str(kb), "--schema", str(SCHEMA_PATH)]) == 1
        assert "k8s/1.24/k8s-1.24-broken.yaml: [schema]" in capsys.readouterr().out

    def test_missing_schema_exits_2(self, tmp_path: Path) -> None:
        assert main(["kb", "validate", str(tmp_path)]) == 2
        assert main(["kb", "validate", str(tmp_path / "missing")]) == 2

    def test_every_kind_is_evaluated_never_skipped(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A component_version entry pointed at the S1 fixtures is evaluated: its positive fixture
        # expects a BGPPeer finding the check cannot produce, so it fails instead of being skipped.
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        entry = yaml.safe_load((kb / "k8s" / "1.24" / f"{S1_ID}.yaml").read_text(encoding="utf-8"))
        entry["id"] = "k8s-1.24-flag"
        entry["check"] = {
            "kind": "component_version",
            "params": {
                "component": "calico",
                "detect": {
                    "kind": "DaemonSet",
                    "container": "calico-node",
                    "image_regex": ":v(?P<version>.+)$",
                },
                "supported": [{"k8s": "1.24", "versions": ">=3.20"}],
            },
        }
        shutil.copytree(kb / "fixtures" / S1_ID, kb / "fixtures" / "k8s-1.24-flag")
        expect = kb / "fixtures" / "k8s-1.24-flag" / "positive" / "expect.yaml"
        expect.write_text(
            expect.read_text(encoding="utf-8").replace(S1_ID, "k8s-1.24-flag"), encoding="utf-8"
        )
        entry["fixtures"] = {
            "positive": "fixtures/k8s-1.24-flag/positive",
            "negative": "fixtures/k8s-1.24-flag/negative",
        }
        (kb / "k8s" / "1.24" / "k8s-1.24-flag.yaml").write_text(yaml.safe_dump(entry), encoding="utf-8")
        assert main(["kb", "validate", str(kb), "--schema", str(SCHEMA_PATH)]) == 1
        out = capsys.readouterr().out
        assert "fixtures 3 passed, 1 failed\n" in out
        assert "[fixture_positive] expected finding not produced" in out
        assert "skipped" not in out

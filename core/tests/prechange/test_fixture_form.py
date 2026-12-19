"""Fixture form (data-formats §1): optional manifests/, helm-releases.yaml, absent files, manual entries."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse.cli import main
from kubepulse.kb.expect import load_expect
from kubepulse.kb.loader import Fixture, load_kb
from kubepulse.prechange.analyzer import analyze
from kubepulse.prechange.fixtures import run_all, run_fixture
from kubepulse.prechange.inputs import load_analysis_input, load_manifests
from kubepulse.snapshot.formats import SnapshotFormatError

from conftest import SCHEMA_PATH, TEST_KB, bgppeer, cp_node, k8s_node, kb_entry_dict, make_entry, workload

T = "2026-12-12T00:00:00Z"
INGRESS = {
    "apiVersion": "networking.k8s.io/v1beta1",
    "kind": "Ingress",
    "metadata": {"name": "web", "namespace": "shop"},
    "spec": {"rules": []},
}


def api_removed_entry(**extra: Any) -> Any:
    return make_entry(
        "k8s-1.22-test-ingress",
        "api_removed",
        {"group": "networking.k8s.io", "version": "v1beta1", "kind": "Ingress", **extra},
        version="1.22",
    )


def write_fixture(
    root: Path,
    *,
    objects: list[dict[str, Any]] | None = None,
    manifests: dict[str, list[dict[str, Any]]] | None = None,
    helm: list[dict[str, Any]] | None = None,
    expect: dict[str, Any] | None = None,
) -> Path:
    root.mkdir(parents=True)
    meta = {"description": "test", "current_version": "1.21", "target_version": "1.22"}
    (root / "meta.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
    (root / "expect.yaml").write_text(yaml.safe_dump(expect or {"findings": []}), encoding="utf-8")
    if objects is not None:
        (root / "objects.yaml").write_text(yaml.safe_dump_all(objects), encoding="utf-8")
    for name, docs in (manifests or {}).items():
        path = root / "manifests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump_all(docs), encoding="utf-8")
    if helm is not None:
        (root / "helm-releases.yaml").write_text(yaml.safe_dump(helm), encoding="utf-8")
    return root


def expected_ingress() -> dict[str, Any]:
    return {
        "findings": [
            {
                "kb_id": "k8s-1.22-test-ingress",
                "object": {"kind": "Ingress", "namespace": "shop", "name": "web"},
                "min_severity": "high",
            }
        ]
    }


def fixture_of(path: Path, polarity: str = "positive") -> Fixture:
    return Fixture("k8s-1.22-test-ingress", polarity, path, tuple(load_expect(path)))


class TestAbsentFiles:
    def test_meta_and_expect_are_enough(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f")
        loaded = load_analysis_input(path)
        assert loaded.snapshot.objects == ()
        assert loaded.snapshot.nodefacts == ()
        assert loaded.helm_releases == ()
        result = run_fixture(api_removed_entry(), fixture_of(path, "negative"))
        assert (result.status, result.problems) == ("pass", [])

    def test_only_manifests(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f", manifests={"ing.yaml": [INGRESS]}, expect=expected_ingress())
        result = run_fixture(api_removed_entry(), fixture_of(path))
        assert (result.status, result.problems) == ("pass", [])

    def test_only_helm_releases(self, tmp_path: Path) -> None:
        release = {
            "name": "web",
            "namespace": "shop",
            "chart": "web-1.0.0",
            "manifest": yaml.safe_dump(INGRESS),
        }
        path = write_fixture(tmp_path / "f", helm=[release], expect=expected_ingress())
        result = run_fixture(api_removed_entry(), fixture_of(path))
        assert (result.status, result.problems) == ("pass", [])
        assert result.findings[0]["confidence"] == 0.95
        assert result.findings[0]["evidence"]["via"] == ["helm:shop/web"]


class TestManifests:
    def test_findings_name_the_manifest_object_and_carry_the_file(self, tmp_path: Path) -> None:
        path = write_fixture(
            tmp_path / "f",
            manifests={
                "apps/ingress.yaml": [
                    INGRESS,
                    {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "shop"}},
                ]
            },
        )
        loaded = load_analysis_input(path)
        doc = analyze(loaded.snapshot, [api_removed_entry()], target="1.22", generated_at=T).to_dict()
        [f] = doc["findings"]
        assert (f["object"]["kind"], f["object"]["namespace"], f["object"]["name"]) == (
            "Ingress",
            "shop",
            "web",
        )
        assert f["evidence"]["file"] == "apps/ingress.yaml"
        assert f["confidence"] == 0.95

    def test_manifests_and_objects_are_combined(self, tmp_path: Path) -> None:
        path = write_fixture(
            tmp_path / "f",
            objects=[cp_node(), k8s_node("w-1")],
            manifests={"peer.yaml": [bgppeer("rr", "has(node-role.kubernetes.io/master)")]},
        )
        snapshot = load_analysis_input(path).snapshot
        assert sorted(o["kind"] for o in snapshot.objects) == ["BGPPeer", "Node", "Node"]
        assert snapshot.object_files == {"crd.projectcalico.org/BGPPeer//rr": "peer.yaml"}

    def test_objects_from_objects_yaml_have_no_file(self, tmp_path: Path) -> None:
        path = write_fixture(
            tmp_path / "f", objects=[INGRESS], manifests={"other.yaml": [workload("Pod", "p", {})]}
        )
        doc = analyze(
            load_analysis_input(path).snapshot, [api_removed_entry()], target="1.22", generated_at=T
        )
        assert "file" not in doc.to_dict()["findings"][0]["evidence"]

    def test_nodes_in_manifests_are_ignored_when_the_fixture_has_nodes(self, tmp_path: Path) -> None:
        path = write_fixture(
            tmp_path / "f", objects=[k8s_node("w-1")], manifests={"n.yaml": [k8s_node("ghost")]}
        )
        names = [o["metadata"]["name"] for o in load_analysis_input(path).snapshot.objects]
        assert names == ["w-1"]

    def test_nodes_in_manifests_are_kept_when_the_fixture_has_none(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f", manifests={"n.yaml": [k8s_node("only")]})
        assert [o["metadata"]["name"] for o in load_analysis_input(path).snapshot.objects] == ["only"]

    def test_same_object_in_both_places_is_rejected(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f", objects=[INGRESS], manifests={"ing.yaml": [INGRESS]})
        with pytest.raises(SnapshotFormatError, match=r"both objects\.yaml and manifests/ing\.yaml"):
            load_analysis_input(path)

    def test_secrets_in_manifests_are_dropped(self, tmp_path: Path) -> None:
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "s"}, "data": {"k": "dg=="}}
        path = write_fixture(tmp_path / "f", manifests={"s.yaml": [secret]})
        assert load_analysis_input(path).snapshot.objects == ()

    def test_invalid_yaml_in_manifests_is_a_format_error(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f")
        (path / "manifests").mkdir()
        (path / "manifests" / "bad.yaml").write_text("a: [unclosed\n", encoding="utf-8")
        with pytest.raises(SnapshotFormatError, match=r"bad\.yaml"):
            load_analysis_input(path)

    def test_analyze_cli_on_a_fixture_directory(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = write_fixture(tmp_path / "f", manifests={"ing.yaml": [INGRESS]})
        shutil.copytree(TEST_KB, tmp_path / "kb")
        entry = kb_entry_dict(
            "k8s-1.22-test-ingress",
            "api_removed",
            {"group": "networking.k8s.io", "version": "v1beta1", "kind": "Ingress"},
            version="1.22",
        )
        (tmp_path / "kb" / "k8s" / "1.22").mkdir()
        (tmp_path / "kb" / "k8s" / "1.22" / "k8s-1.22-test-ingress.yaml").write_text(
            yaml.safe_dump(entry), encoding="utf-8"
        )
        argv = [
            "analyze",
            "--snapshot",
            str(path),
            "--target",
            "1.22",
            "--kb",
            str(tmp_path / "kb"),
            "--schema",
            str(SCHEMA_PATH),
        ]
        assert main(argv) == 3
        doc = json.loads(capsys.readouterr().out)
        assert doc["findings"][0]["evidence"]["file"] == "ing.yaml"

    def test_from_manifests_evidence_carries_the_file(self, tmp_path: Path) -> None:
        (tmp_path / "m" / "sub").mkdir(parents=True)
        (tmp_path / "m" / "sub" / "ing.yaml").write_text(yaml.safe_dump(INGRESS), encoding="utf-8")
        (tmp_path / "m" / "list.json").write_text(
            json.dumps({"apiVersion": "v1", "kind": "List", "items": [workload("Pod", "p", {})]}),
            encoding="utf-8",
        )
        snapshot = load_manifests(tmp_path / "m")
        assert snapshot.object_files == {
            "networking.k8s.io/Ingress/shop/web": "sub/ing.yaml",
            "/Pod/default/p": "list.json",
        }
        doc = analyze(
            snapshot, [api_removed_entry()], target="1.22", current="1.21", generated_at=T
        ).to_dict()
        assert doc["findings"][0]["evidence"]["file"] == "sub/ing.yaml"


class TestHelmReleasesYaml:
    def release(self, manifest: str, **extra: Any) -> dict[str, Any]:
        return {"name": "web", "namespace": "shop", "chart": "web-1.0.0", "manifest": manifest, **extra}

    def test_identities_come_from_the_rendered_manifest(self, tmp_path: Path) -> None:
        manifest = yaml.safe_dump_all(
            [INGRESS, {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "web"}}, {"just": "text"}]
        )
        path = write_fixture(tmp_path / "f", helm=[self.release(manifest)])
        [release] = load_analysis_input(path).helm_releases
        assert (release.name, release.namespace, release.chart) == ("web", "shop", "web-1.0.0")
        assert [(m.api_version, m.kind, m.namespace, m.name) for m in release.manifests] == [
            ("networking.k8s.io/v1beta1", "Ingress", "shop", "web"),
            ("v1", "Service", "", "web"),
        ]

    def test_helm_and_live_object_merge_into_one_finding(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f", objects=[INGRESS], helm=[self.release(yaml.safe_dump(INGRESS))])
        loaded = load_analysis_input(path)
        doc = analyze(
            loaded.snapshot,
            [api_removed_entry()],
            target="1.22",
            generated_at=T,
            helm_releases=loaded.helm_releases,
        ).to_dict()
        assert len(doc["findings"]) == 1
        assert doc["findings"][0]["evidence"]["via"] == ["apiVersion", "helm:shop/web"]

    @pytest.mark.parametrize(
        "helm",
        [
            {"not": "a list"},
            [{"name": "x", "namespace": "n", "chart": "c"}],
            [{"name": "x", "namespace": "n", "chart": "c", "manifest": {"already": "parsed"}}],
            [{"name": "x", "namespace": "n", "chart": "c", "manifest": "a: [unclosed"}],
        ],
    )
    def test_malformed_files_are_format_errors(self, tmp_path: Path, helm: Any) -> None:
        path = write_fixture(tmp_path / "f", helm=helm)
        with pytest.raises(SnapshotFormatError, match=r"helm-releases\.yaml"):
            load_analysis_input(path)

    def test_empty_file_means_no_releases(self, tmp_path: Path) -> None:
        path = write_fixture(tmp_path / "f")
        (path / "helm-releases.yaml").write_text("", encoding="utf-8")
        assert load_analysis_input(path).helm_releases == ()


class TestSnapshotDirectoryStillReadsJsonlHelm:
    def test_jsonl(self, tmp_path: Path) -> None:
        from kubepulse.snapshot.writer import write_snapshot

        write_snapshot(tmp_path, [INGRESS], source="kubectl", server_version="v1.21.5")
        (tmp_path / "helm-releases.jsonl").write_text(
            json.dumps(
                {
                    "name": "web",
                    "namespace": "shop",
                    "chart": "c",
                    "manifests": [
                        {"apiVersion": "v1", "kind": "Service", "namespace": "shop", "name": "web"}
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        [release] = load_analysis_input(tmp_path).helm_releases
        assert release.name == "web"


# ======================================================================= manual entries without fixtures


def manual_entry_file(
    entry_id: str = "k8s-1.24-test-manual", *, with_fixtures: bool = False
) -> dict[str, Any]:
    entry = kb_entry_dict(entry_id, "manual", {}, severity="low")
    entry["change_type"] = "behavior_changed"
    if not with_fixtures:
        del entry["fixtures"]
    return entry


class TestManualWithoutFixtures:
    def kb_with(self, tmp_path: Path, entry: dict[str, Any]) -> Path:
        kb = tmp_path / "kb"
        shutil.copytree(TEST_KB, kb)
        (kb / "k8s" / "1.24" / f"{entry['id']}.yaml").write_text(yaml.safe_dump(entry), encoding="utf-8")
        return kb

    def test_loader_accepts_it(self, tmp_path: Path) -> None:
        kb = load_kb(self.kb_with(tmp_path, manual_entry_file()), schema_path=SCHEMA_PATH)
        assert kb.problems == []
        entry = kb.by_id()["k8s-1.24-test-manual"]
        assert entry.fixtures == {}
        assert entry.check_kind == "manual"
        assert "k8s-1.24-test-manual" not in kb.fixtures or kb.fixtures["k8s-1.24-test-manual"] == {}

    def test_fixtures_are_not_required_for_other_kinds(self, tmp_path: Path) -> None:
        entry = manual_entry_file("k8s-1.24-test-other")
        entry["check"] = {"kind": "api_removed", "params": {"group": "x", "version": "v1", "kind": "K"}}
        kb = load_kb(self.kb_with(tmp_path, entry), schema_path=SCHEMA_PATH)
        assert any(p.code == "schema" and "fixtures" in p.message for p in kb.problems)

    def test_it_is_counted_in_coverage_and_never_fires(self, tmp_path: Path) -> None:
        kb = load_kb(self.kb_with(tmp_path, manual_entry_file()), schema_path=SCHEMA_PATH)
        from kubepulse.snapshot.reader import load_snapshot

        from conftest import S1_POSITIVE

        doc = analyze(
            load_snapshot(S1_POSITIVE), [kb.by_id()["k8s-1.24-test-manual"]], target="1.24", generated_at=T
        ).to_dict()
        assert doc["findings"] == []
        assert doc["coverage"]["manual_entries"] == 1
        assert doc["coverage"]["manual"] == ["k8s-1.24-test-manual"]
        assert doc["coverage"]["applicable_entries"] == 1

    def test_run_all_and_kb_validate_pass(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        kb_dir = self.kb_with(tmp_path, manual_entry_file())
        kb = load_kb(kb_dir, schema_path=SCHEMA_PATH)
        assert all(r.status == "pass" for r in run_all(kb))
        assert main(["kb", "validate", str(kb_dir), "--schema", str(SCHEMA_PATH)]) == 0
        assert "KB OK" in capsys.readouterr().out

    def test_a_manual_entry_that_has_fixtures_still_runs_them(self, tmp_path: Path) -> None:
        kb = load_kb(self.kb_with(tmp_path, manual_entry_file(with_fixtures=True)), schema_path=SCHEMA_PATH)
        # The S1 positive fixture expects a finding, which a manual entry never produces.
        assert [p.code for p in kb.problems] == ["expect_invalid"]

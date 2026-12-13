"""KB loading: JSON Schema, consistency checks, expect.yaml, version filtering, schema drift."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse.kb.expect import ExpectError, parse_expect
from kubepulse.kb.loader import KBError, KnowledgeBase, load_kb, select_entries
from kubepulse.kb.versions import VersionError, applies, minors_between, parse_minor
from kubepulse.prechange.fixtures import run_all

from conftest import REPO_ROOT, S1_ID, SCHEMA_PATH, TEST_KB, kb_entry_dict, make_entry

SPEC = REPO_ROOT / "docs" / "specs" / "data-formats.md"


# ======================================================================= helpers


def write_fixture(
    root: Path, entry_id: str, polarity: str, findings: list[dict[str, Any]] | None = None
) -> str:
    rel = f"fixtures/{entry_id}/{polarity}"
    directory = root / rel
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "meta.yaml").write_text(
        'current_version: "1.23"\ntarget_version: "1.24"\n', encoding="utf-8"
    )
    (directory / "objects.yaml").write_text("", encoding="utf-8")
    if findings is None:
        findings = (
            []
            if polarity == "negative"
            else [{"kb_id": entry_id, "object": {"kind": "BGPPeer", "name": "x"}, "min_severity": "high"}]
        )
    (directory / "expect.yaml").write_text(yaml.safe_dump({"findings": findings}), encoding="utf-8")
    return rel


def write_entry(root: Path, relpath: str, doc: Any, *, fixtures: bool = True) -> Path:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(doc, dict) and fixtures and isinstance(doc.get("id"), str):
        doc["fixtures"] = {
            "positive": write_fixture(root, doc["id"], "positive"),
            "negative": write_fixture(root, doc["id"], "negative"),
        }
    path.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def label_doc(entry_id: str = "k8s-1.24-x-label", **kwargs: Any) -> dict[str, Any]:
    return kb_entry_dict(
        entry_id,
        "selector_depends_on_label",
        {"label_key": "a", "nodes_losing_label": "a"},
        **kwargs,
    )


def load(root: Path) -> KnowledgeBase:
    return load_kb(root, schema_path=SCHEMA_PATH)


def codes(kb: KnowledgeBase) -> list[str]:
    return [p.code for p in kb.problems]


# ======================================================================= loading


def test_test_local_kb_loads_clean() -> None:
    kb = load(TEST_KB)
    assert kb.problems == []
    assert [e.id for e in kb.entries] == [S1_ID]
    assert kb.version == "kb-test-local"
    entry = kb.entries[0]
    assert entry.trigger == "upgrade_crosses_version"
    assert entry.sources[0].retrieved == "2026-12-12"  # YAML dates stay strings
    assert set(kb.fixtures[S1_ID]) == {"positive", "negative"}


def test_test_local_fixtures_pass() -> None:
    results = run_all(load(TEST_KB))
    assert [(r.polarity, r.status, r.problems) for r in results] == [
        ("positive", "pass", []),
        ("negative", "pass", []),
    ]


def test_valid_entry_in_each_layout(tmp_path: Path) -> None:
    write_entry(tmp_path, "k8s/1.24/k8s-1.24-x-label.yaml", label_doc())
    readiness = kb_entry_dict("readiness-x", "pdb_blocks_drain", {}, version=None, trigger="any_upgrade")
    write_entry(tmp_path, "readiness/readiness-x.yaml", readiness)
    addon = kb_entry_dict(
        "addon-calico-x",
        "component_version",
        {
            "component": "calico",
            "detect": {
                "kind": "DaemonSet",
                "container": "calico-node",
                "image_regex": r":v(?P<version>[0-9.]+)",
            },
            "supported": [{"k8s": "1.24", "versions": ">=3.23"}],
        },
        component="calico",
    )
    write_entry(tmp_path, "addons/calico/addon-calico-x.yaml", addon)
    kb = load(tmp_path)
    assert kb.problems == []
    assert [e.id for e in kb.entries] == ["addon-calico-x", "k8s-1.24-x-label", "readiness-x"]
    assert kb.version.startswith("unversioned+")


@pytest.mark.parametrize(
    ("relpath", "mutate", "code"),
    [
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d.pop("title"), "schema"),
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d["applies"].update(version=1.24), "schema"),
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d["sources"][0].pop("quote"), "schema"),
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d["check"]["params"].update(extra=1), "schema"),
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d["review"].update(status="verified"), "schema"),
        (
            "k8s/1.24/k8s-1.24-x-label.yaml",
            lambda d: d["sources"][0].update(retrieved="12/12/2026"),
            "schema",
        ),
        ("k8s/1.24/other-name.yaml", lambda d: None, "id_mismatch"),
        ("k8s/1.25/k8s-1.24-x-label.yaml", lambda d: None, "version_mismatch"),
        ("k8s/k8s-1.24-x-label.yaml", lambda d: None, "layout"),
        ("readiness/k8s-1.24-x-label.yaml", lambda d: None, "layout"),
        ("addons/cilium/k8s-1.24-x-label.yaml", lambda d: None, "component_mismatch"),
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d.pop("remediation_hint"), "remediation_hint"),
        ("k8s/1.24/k8s-1.24-x-label.yaml", lambda d: d.update(message="{object} on {cluster}"), "message"),
        (
            "k8s/1.24/k8s-1.24-x-label.yaml",
            lambda d: d["check"]["params"].update(nodes_losing_label="has(a)"),
            "params",
        ),
    ],
)
def test_problems(tmp_path: Path, relpath: str, mutate: Any, code: str) -> None:
    doc = label_doc()
    mutate(doc)
    write_entry(tmp_path, relpath, doc)
    kb = load(tmp_path)
    assert code in codes(kb), kb.problems
    assert kb.entries == ()


def test_fixture_problems(tmp_path: Path) -> None:
    doc = label_doc()
    write_entry(tmp_path, "k8s/1.24/k8s-1.24-x-label.yaml", doc)
    shutil.rmtree(tmp_path / "fixtures" / "k8s-1.24-x-label" / "negative")
    assert codes(load(tmp_path)) == ["fixture_missing"]

    write_fixture(
        tmp_path,
        "k8s-1.24-x-label",
        "negative",
        findings=[{"kb_id": "x", "object": {"kind": "A", "name": "b"}, "min_severity": "low"}],
    )
    assert codes(load(tmp_path)) == ["expect_invalid"]

    write_fixture(tmp_path, "k8s-1.24-x-label", "negative")
    write_fixture(
        tmp_path,
        "k8s-1.24-x-label",
        "positive",
        findings=[{"kb_id": "other", "object": {"kind": "A", "name": "b"}, "min_severity": "low"}],
    )
    assert codes(load(tmp_path)) == ["expect_invalid"]

    write_fixture(tmp_path, "k8s-1.24-x-label", "positive", findings=[])
    assert codes(load(tmp_path)) == ["expect_invalid"]

    (tmp_path / "fixtures" / "k8s-1.24-x-label" / "positive" / "meta.yaml").unlink()
    assert codes(load(tmp_path)) == ["fixture_invalid"]


def test_orphan_fixture(tmp_path: Path) -> None:
    write_entry(tmp_path, "k8s/1.24/k8s-1.24-x-label.yaml", label_doc())
    write_fixture(tmp_path, "k8s-1.24-forgotten", "positive")
    kb = load(tmp_path)
    assert [(p.code, p.path) for p in kb.problems] == [
        ("fixture_orphan", "fixtures/k8s-1.24-forgotten/positive")
    ]
    assert [e.id for e in kb.entries] == ["k8s-1.24-x-label"]


def test_duplicate_ids_and_bad_yaml(tmp_path: Path) -> None:
    write_entry(tmp_path, "k8s/1.24/k8s-1.24-x-label.yaml", label_doc())
    write_entry(tmp_path, "addons/kubernetes/k8s-1.24-x-label.yaml", label_doc())
    write_entry(tmp_path, "k8s/1.24/broken.yaml", "id: [unclosed\n")
    kb = load(tmp_path)
    assert sorted(codes(kb)) == ["duplicate_id", "yaml"]
    assert [e.id for e in kb.entries] == ["k8s-1.24-x-label"]


def test_check_fixtures_false_skips_fixture_checks(tmp_path: Path) -> None:
    doc = label_doc()
    write_entry(tmp_path, "k8s/1.24/k8s-1.24-x-label.yaml", doc, fixtures=False)
    assert codes(load(tmp_path)) == ["fixture_missing", "fixture_missing"]
    assert load_kb(tmp_path, schema_path=SCHEMA_PATH, check_fixtures=False).problems == []


def test_kb_errors(tmp_path: Path) -> None:
    with pytest.raises(KBError, match="does not exist"):
        load_kb(tmp_path / "missing")
    with pytest.raises(KBError, match="schema"):
        load_kb(tmp_path)
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(KBError, match="cannot read"):
        load_kb(tmp_path, schema_path=tmp_path / "bad.json")
    (tmp_path / "invalid.json").write_text('{"type": 5}', encoding="utf-8")
    with pytest.raises(KBError, match="not a valid"):
        load_kb(tmp_path, schema_path=tmp_path / "invalid.json")


# ======================================================================= expect.yaml


def test_parse_expect() -> None:
    expected = parse_expect(
        {
            "findings": [
                {
                    "kb_id": "a",
                    "object": {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "name": "rr"},
                    "field": "spec.peerSelector",
                    "min_severity": "high",
                    "selection_before": ["cp"],
                    "selection_after": [],
                }
            ]
        }
    )
    finding = {
        "kb_id": "a",
        "object": {
            "apiVersion": "crd.projectcalico.org/v3",
            "kind": "BGPPeer",
            "namespace": None,
            "name": "rr",
        },
        "field": "spec.peerSelector",
        "severity": "critical",
        "evidence": {"before": ["cp"], "after": []},
    }
    assert expected[0].matches(finding)  # the API group is compared, not the version
    assert not expected[0].matches({**finding, "severity": "medium"})
    assert not expected[0].matches({**finding, "field": "spec.nodeSelector"})
    assert not expected[0].matches({**finding, "evidence": {"before": ["cp"], "after": ["cp"]}})
    assert not expected[0].matches(
        {**finding, "object": {**finding["object"], "apiVersion": "projectcalico.org/v3"}}
    )
    assert parse_expect({"findings": None}) == []


@pytest.mark.parametrize(
    "doc",
    [
        [],
        {"findings": [], "extra": 1},
        {"findings": {}},
        {"findings": [{"kb_id": "a", "object": {"kind": "A", "name": "b"}}]},
        {"findings": [{"kb_id": "a", "object": {"kind": "A"}, "min_severity": "high"}]},
        {"findings": [{"kb_id": "a", "object": {"kind": "A", "name": "b"}, "min_severity": "huge"}]},
        {
            "findings": [
                {"kb_id": "a", "object": {"kind": "A", "name": "b"}, "min_severity": "low", "bogus": 1}
            ]
        },
        {
            "findings": [
                {"kb_id": "a", "object": {"kind": "A", "name": "b"}, "min_severity": "low", "nodes_lost": "x"}
            ]
        },
    ],
)
def test_parse_expect_rejects(doc: Any) -> None:
    with pytest.raises(ExpectError):
        parse_expect(doc)


# ======================================================================= versions


def test_versions() -> None:
    assert parse_minor("v1.23.17") == (1, 23)
    assert parse_minor("1.10") > parse_minor("1.9")
    assert minors_between("1.23", "1.26") == ["1.24", "1.25", "1.26"]
    assert minors_between("1.24", "1.24") == []
    with pytest.raises(VersionError):
        parse_minor("latest")
    with pytest.raises(VersionError):
        minors_between("1.30", "2.1")
    assert applies("upgrade_crosses_version", "1.24", "1.23", "1.24")
    assert applies("upgrade_crosses_version", "1.24", "1.22", "1.26")
    assert not applies("upgrade_crosses_version", "1.24", "1.24", "1.25")
    assert not applies("upgrade_crosses_version", "1.24", "1.22", "1.23")
    assert applies("target_at_least_version", "1.24", "1.25", "1.26")
    assert not applies("target_at_least_version", "1.24", "1.22", "1.23")
    assert applies("any_upgrade", None, "1.22", "1.23")
    with pytest.raises(VersionError):
        applies("upgrade_crosses_version", None, "1.22", "1.23")


def test_select_entries() -> None:
    params = {"label_key": "a", "nodes_losing_label": "a"}
    e24 = make_entry("k8s-1.24-a", "selector_depends_on_label", params)
    e26 = make_entry("k8s-1.26-a", "selector_depends_on_label", params, version="1.26")
    floor = make_entry(
        "k8s-1.25-a", "selector_depends_on_label", params, version="1.25", trigger="target_at_least_version"
    )
    ready = make_entry("readiness-a", "pdb_blocks_drain", {}, version=None, trigger="any_upgrade")
    retired_raw = kb_entry_dict("k8s-1.24-retired", "manual", {})
    retired_raw["review"] = {"status": "retired"}
    from kubepulse.kb.model import KBEntry

    retired = KBEntry.from_dict(retired_raw)
    entries = [e24, e26, floor, ready, retired]
    assert [e.id for e in select_entries(entries, "1.23", "1.24")] == ["k8s-1.24-a"]
    assert [e.id for e in select_entries(entries, "1.23", "1.26")] == [
        "k8s-1.24-a",
        "k8s-1.26-a",
        "k8s-1.25-a",
    ]
    assert [e.id for e in select_entries(entries, "1.26", "1.27", include_readiness=True)] == [
        "k8s-1.25-a",
        "readiness-a",
    ]


# ======================================================================= schema drift


def _spec_schema() -> Any:
    text = SPEC.read_text(encoding="utf-8")
    section = text.split("### 3.3", 1)[1].split("### 3.4", 1)[0]
    match = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert match is not None
    return json.loads(match.group(1))


@pytest.mark.skipif(not SPEC.is_file(), reason="docs/specs/data-formats.md not present")
def test_schema_copy_matches_spec() -> None:
    assert json.loads(SCHEMA_PATH.read_text(encoding="utf-8")) == _spec_schema()


@pytest.mark.skipif(
    not (REPO_ROOT / "kb" / "schema" / "kb-entry.schema.json").is_file(), reason="kb/schema not yet written"
)
def test_repo_schema_matches_spec() -> None:
    repo_schema = REPO_ROOT / "kb" / "schema" / "kb-entry.schema.json"
    assert json.loads(repo_schema.read_text(encoding="utf-8")) == _spec_schema()


def test_fixture_runner_fails_a_kind_without_evaluator() -> None:
    # Guard: every schema kind has an evaluator, so only an entry built in code can reach this.
    import dataclasses

    from kubepulse.prechange.fixtures import run_fixture

    kb = load(TEST_KB)
    entry = dataclasses.replace(kb.entries[0], check_kind="not_a_real_kind")
    result = run_fixture(entry, kb.fixtures[S1_ID]["negative"])
    assert (result.status, result.problems) == ("fail", ["check kind not_a_real_kind has no evaluator"])

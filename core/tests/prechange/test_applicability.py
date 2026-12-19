"""`applies.when_detected` / `applies.unless_detected` (data-formats §3.2, "Applicability conditions")."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from kbhelpers import write_entry
from kubepulse.kb.expect import load_expect
from kubepulse.kb.loader import Fixture, load_kb, load_schema
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.addons import ComponentParamsError, DetectSpec
from kubepulse.prechange.analyzer import AnalysisInputError, analyze
from kubepulse.prechange.fixtures import run_fixture
from kubepulse.prechange.report import findings_markdown

from conftest import SCHEMA_PATH, kb_entry_dict, snapshot_of, workload

T = "2026-12-12T00:00:00Z"
ID = "k8s-1.24-test-applies"
SERVICE = {
    "apiVersion": "v1",
    "kind": "Service",
    "metadata": {"name": "web", "namespace": "default"},
    "spec": {},
}


def entry(when: dict[str, Any] | None = None, unless: dict[str, Any] | None = None, **kw: Any) -> KBEntry:
    """A `default_changed` entry that fires on SERVICE, gated by the given detect blocks."""
    raw = kb_entry_dict(
        ID,
        "default_changed",
        {"kinds": ["Service"], "path": "spec.ipFamilyPolicy", "fires_when": "absent"},
        **kw,
    )
    if when is not None:
        raw["applies"]["when_detected"] = when
    if unless is not None:
        raw["applies"]["unless_detected"] = unless
    errors = [e.message for e in load_schema(SCHEMA_PATH).iter_errors(raw)]
    assert not errors, errors
    return KBEntry.from_dict(raw)


def proxy(
    *, name: str = "kube-proxy", namespace: str = "kube-system", kind: str = "DaemonSet", image: str = "x:1"
) -> dict[str, Any]:
    return workload(kind, name, {"containers": [{"name": "kube-proxy", "image": image}]}, namespace=namespace)


def run(objects: list[dict[str, Any]], kb_entry: KBEntry) -> dict[str, Any]:
    doc: dict[str, Any] = analyze(
        snapshot_of([SERVICE, *objects]), [kb_entry], target="1.24", generated_at=T
    ).to_dict()
    return doc


def fired(doc: dict[str, Any]) -> bool:
    return bool(doc["findings"])


class TestGating:
    def test_without_conditions_nothing_changes(self) -> None:
        doc = run([], entry())
        assert fired(doc)
        assert doc["coverage"]["not_applicable"] == []
        assert doc["coverage"]["applicable_entries"] == 1

    def test_when_detected_with_a_match_applies(self) -> None:
        doc = run([proxy()], entry(when={"kind": "DaemonSet", "name": "kube-proxy"}))
        assert fired(doc)
        assert doc["coverage"]["not_applicable"] == []

    def test_when_detected_without_a_match_is_not_applicable(self) -> None:
        doc = run([], entry(when={"kind": "DaemonSet", "name": "kube-proxy"}))
        assert doc["findings"] == []
        assert doc["errors"] == []
        cov = doc["coverage"]
        assert cov["not_applicable"] == [
            {
                "kb_id": ID,
                "reason": "when_detected: no workload matches DaemonSet name=kube-proxy",
            }
        ]
        assert (cov["applicable_entries"], cov["evaluated_entries"], cov["skipped_entries"]) == (0, 0, 0)
        assert doc["skipped_kinds"] == {}

    def test_unless_detected_with_a_match_is_not_applicable(self) -> None:
        doc = run([proxy()], entry(unless={"kind": "DaemonSet", "name": "kube-proxy"}))
        assert doc["findings"] == []
        assert doc["errors"] == []
        [item] = doc["coverage"]["not_applicable"]
        assert item["kb_id"] == ID
        assert item["reason"] == (
            "unless_detected: DaemonSet/kube-system/kube-proxy matches DaemonSet name=kube-proxy"
        )
        assert doc["coverage"]["applicable_entries"] == 0

    def test_unless_detected_without_a_match_applies(self) -> None:
        assert fired(run([], entry(unless={"kind": "DaemonSet", "name": "kube-proxy"})))

    @pytest.mark.parametrize(
        ("objects", "applies"),
        [
            ([proxy(name="a"), proxy(name="b")], False),  # when satisfied, unless matches b
            ([proxy(name="a")], True),  # when satisfied, unless matches nothing
            ([proxy(name="b")], False),  # when unsatisfied
            ([], False),
        ],
    )
    def test_both_must_allow(self, objects: list[dict[str, Any]], applies: bool) -> None:
        kb_entry = entry(when={"kind": "DaemonSet", "name": "a"}, unless={"kind": "DaemonSet", "name": "b"})
        doc = run(objects, kb_entry)
        assert fired(doc) is applies
        assert bool(doc["coverage"]["not_applicable"]) is not applies

    def test_the_first_match_is_named_in_key_order(self) -> None:
        kb_entry = entry(unless={"kind": "DaemonSet", "name_regex": "^kube-proxy"})
        objects = [proxy(name="kube-proxy-z"), proxy(name="kube-proxy-a")]
        [item] = run(objects, kb_entry)["coverage"]["not_applicable"]
        assert "DaemonSet/kube-system/kube-proxy-a" in item["reason"]

    def test_version_trigger_is_decided_first(self) -> None:
        # The entry's version (1.24) is not crossed by 1.23 -> 1.23, so it is neither applicable nor n/a.
        kb_entry = entry(when={"kind": "DaemonSet", "name": "kube-proxy"})
        doc = analyze(snapshot_of([SERVICE]), [kb_entry], target="1.23", generated_at=T).to_dict()
        assert doc["coverage"]["not_applicable"] == []
        assert doc["coverage"]["applicable_entries"] == 0

    def test_a_not_applicable_manual_entry_is_not_counted_as_manual(self) -> None:
        raw = kb_entry_dict(ID, "manual", {})
        raw["applies"]["when_detected"] = {"kind": "DaemonSet", "name": "nope"}
        doc = analyze(snapshot_of([]), [KBEntry.from_dict(raw)], target="1.24", generated_at=T).to_dict()
        assert doc["coverage"]["manual_entries"] == 0
        assert len(doc["coverage"]["not_applicable"]) == 1

    def test_output_is_deterministic(self) -> None:
        kb_entry = entry(unless={"kind": "DaemonSet", "name_regex": "kube-proxy"})
        objects = [proxy(name="kube-proxy-b"), proxy(name="kube-proxy-a")]
        snap = snapshot_of([SERVICE, *objects])
        digests = {analyze(snap, [kb_entry], target="1.24", generated_at=T).digest() for _ in range(3)}
        assert len(digests) == 1


class TestMatching:
    @pytest.mark.parametrize(
        ("block", "obj", "matches"),
        [
            ({"kind": "DaemonSet"}, proxy(), True),
            ({"kind": "Deployment"}, proxy(), False),
            ({"kind": "DaemonSet", "namespace": "kube-system"}, proxy(), True),
            ({"kind": "DaemonSet", "namespace": "other"}, proxy(), False),
            ({"kind": "DaemonSet", "name": "kube-proxy"}, proxy(), True),
            ({"kind": "DaemonSet", "name": "kube"}, proxy(), False),  # name is exact
            ({"kind": "DaemonSet", "name_regex": "proxy"}, proxy(), True),  # unanchored search
            ({"kind": "DaemonSet", "name_regex": "^proxy"}, proxy(), False),
            ({"kind": "DaemonSet", "container": "kube-proxy"}, proxy(), True),
            ({"kind": "DaemonSet", "container": "other"}, proxy(), False),
            ({"kind": "DaemonSet", "image_regex": r"x:\d"}, proxy(), True),  # any container, no version group
            ({"kind": "DaemonSet", "image_regex": r"y:\d"}, proxy(), False),
            ({"kind": "DaemonSet", "container": "kube-proxy", "image_regex": "x:1"}, proxy(), True),
            ({"kind": "DaemonSet", "container": "other", "image_regex": "x:1"}, proxy(), False),
            ({"kind": "DaemonSet", "container": "kube-proxy", "image_regex": "y"}, proxy(), False),
            # The regex is searched in the image as written, even a digest-only one.
            ({"kind": "DaemonSet", "image_regex": "sha256:abc"}, proxy(image="r/x@sha256:abc"), True),
            ({"kind": "Deployment", "name": "d"}, proxy(kind="Deployment", name="d"), True),
            ({"kind": "StatefulSet", "name": "d"}, proxy(kind="StatefulSet", name="d"), True),
        ],
    )
    def test_detect_block(self, block: dict[str, Any], obj: dict[str, Any], matches: bool) -> None:
        doc = run([obj], entry(when=block))
        assert fired(doc) is matches

    def test_image_regex_searches_every_container_when_no_container_is_named(self) -> None:
        obj = workload(
            "DaemonSet",
            "multi",
            {"containers": [{"name": "a", "image": "x:1"}, {"name": "b", "image": "calico/node:v3.1"}]},
        )
        assert fired(run([obj], entry(when={"kind": "DaemonSet", "image_regex": "calico/node"})))

    def test_pods_and_other_groups_are_not_workloads(self) -> None:
        pod = workload("Pod", "kube-proxy", {"containers": [{"name": "kube-proxy", "image": "x:1"}]})
        assert not fired(run([pod], entry(when={"kind": "Deployment", "name": "kube-proxy"})))


class TestDetectSpec:
    def test_from_block_accepts_an_image_regex_without_a_version_group(self) -> None:
        spec = DetectSpec.from_block({"kind": "DaemonSet", "image_regex": "calico"})
        assert spec.image_regex is not None
        assert spec.container is None

    def test_component_version_form_still_needs_the_group(self) -> None:
        with pytest.raises(ComponentParamsError, match="named group"):
            DetectSpec.from_block(
                {"kind": "DaemonSet", "container": "c", "image_regex": "calico"}, require_version_regex=True
            )

    @pytest.mark.parametrize(
        ("block", "needle"),
        [
            ({"kind": "DaemonSet", "image_regex": "("}, "invalid regex"),
            ({"kind": "DaemonSet", "name_regex": "("}, "invalid regex"),
            ({"kind": "DaemonSet", "image_regex": ""}, "non-empty"),
            ({"kind": "DaemonSet", "name": "a", "name_regex": "a"}, "not both"),
        ],
    )
    def test_bad_blocks(self, block: dict[str, Any], needle: str) -> None:
        with pytest.raises(ComponentParamsError, match=needle):
            DetectSpec.from_block(block, where="applies.when_detected")

    def test_an_invalid_entry_built_in_code_is_an_input_error(self) -> None:
        with pytest.raises(AnalysisInputError, match=ID):
            run([], entry(when={"kind": "DaemonSet", "image_regex": "("}))


class TestKbValidation:
    @pytest.mark.parametrize("key", ["when_detected", "unless_detected"])
    @pytest.mark.parametrize("field", ["image_regex", "name_regex"])
    def test_bad_regex_is_a_params_problem(self, tmp_path: Path, key: str, field: str) -> None:
        doc = kb_entry_dict(
            ID, "default_changed", {"kinds": ["Service"], "path": "spec.x", "fires_when": "absent"}
        )
        doc["applies"][key] = {"kind": "DaemonSet", field: "(["}
        write_entry(tmp_path, f"k8s/1.24/{ID}.yaml", doc)
        kb = load_kb(tmp_path, schema_path=SCHEMA_PATH)
        assert [(p.code, p.entry_id) for p in kb.problems] == [("params", ID)]
        assert f"applies.{key}.{field}" in kb.problems[0].message
        assert kb.entries == ()

    def test_a_good_block_loads_and_is_kept_on_the_entry(self, tmp_path: Path) -> None:
        doc = kb_entry_dict(
            ID, "default_changed", {"kinds": ["Service"], "path": "spec.x", "fires_when": "absent"}
        )
        doc["applies"]["unless_detected"] = {"kind": "DaemonSet", "image_regex": "cilium"}
        write_entry(tmp_path, f"k8s/1.24/{ID}.yaml", doc)
        kb = load_kb(tmp_path, schema_path=SCHEMA_PATH)
        assert kb.problems == []
        assert kb.entries[0].unless_detected == {"kind": "DaemonSet", "image_regex": "cilium"}
        assert kb.entries[0].when_detected is None


class TestReport:
    def test_markdown_lists_not_applicable_entries(self) -> None:
        doc = run([], entry(when={"kind": "DaemonSet", "name": "kube-proxy"}))
        text = findings_markdown(doc)
        assert "1 not applicable" in text
        assert "## Not applicable (1)" in text
        assert f"- `{ID}`: when_detected: no workload matches DaemonSet name=kube-proxy" in text

    def test_markdown_has_no_section_without_entries(self) -> None:
        assert "## Not applicable" not in findings_markdown(run([], entry()))


class TestFixtureRunner:
    @staticmethod
    def fixture(root: Path, polarity: str, objects: list[dict[str, Any]]) -> Fixture:
        root.mkdir(parents=True)
        meta = {"description": "t", "current_version": "1.23", "target_version": "1.24"}
        (root / "meta.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
        expect = (
            {"findings": []}
            if polarity == "negative"
            else {
                "findings": [
                    {"kb_id": ID, "object": {"kind": "Service", "name": "web"}, "min_severity": "high"}
                ]
            }
        )
        (root / "expect.yaml").write_text(yaml.safe_dump(expect), encoding="utf-8")
        (root / "objects.yaml").write_text(yaml.safe_dump_all([SERVICE, *objects]), encoding="utf-8")
        return Fixture(ID, polarity, root, tuple(load_expect(root)))

    def test_positive_and_negative_honour_the_conditions(self, tmp_path: Path) -> None:
        kb_entry = entry(unless={"kind": "DaemonSet", "name": "kube-proxy"})
        positive = run_fixture(kb_entry, self.fixture(tmp_path / "p", "positive", []))
        negative = run_fixture(kb_entry, self.fixture(tmp_path / "n", "negative", [proxy()]))
        assert (positive.status, positive.problems) == ("pass", [])
        assert (negative.status, negative.problems) == ("pass", [])

    def test_a_positive_that_fails_the_condition_says_why(self, tmp_path: Path) -> None:
        kb_entry = entry(unless={"kind": "DaemonSet", "name": "kube-proxy"})
        result = run_fixture(kb_entry, self.fixture(tmp_path / "p", "positive", [proxy()]))
        assert result.status == "fail"
        assert "applicability" in result.problems[0]
        assert "unless_detected" in result.problems[0]

    def test_a_negative_that_still_applies_fails(self, tmp_path: Path) -> None:
        kb_entry = entry(unless={"kind": "DaemonSet", "name": "kube-proxy"})
        result = run_fixture(kb_entry, self.fixture(tmp_path / "n", "negative", []))
        assert result.status == "fail"
        assert "unexpected finding" in result.problems[0]

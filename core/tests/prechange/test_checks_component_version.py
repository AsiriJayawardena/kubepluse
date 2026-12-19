"""`component_version` (data-formats §3.2, "`component_version` ranges") and its KB params validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kbhelpers import write_entry
from kubepulse.kb.loader import load_kb
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.addons import ComponentParamsError, ComponentSpec, is_digest_only
from kubepulse.prechange.analyzer import analyze

from conftest import SCHEMA_PATH, kb_entry_dict, make_entry, snapshot_of, workload

T = "2026-12-12T00:00:00Z"
FIELD = "spec.template.spec.containers[calico-node].image"
REGEX = r"calico/node:v?(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)"


def params(**detect: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "DaemonSet",
        "name": "calico-node",
        "container": "calico-node",
        "image_regex": REGEX,
    }
    base.update(detect)
    return {
        "component": "calico",
        "detect": {k: v for k, v in base.items() if v is not None},
        "supported": [
            {"k8s": "1.30", "versions": ">=3.27, <3.30"},
            {"k8s": "1.31", "versions": "3.28.* || 3.29.*"},
        ],
    }


def entry(**detect: Any) -> KBEntry:
    return make_entry(
        "addon-calico-test",
        "component_version",
        params(**detect),
        severity="high",
        version="1.30",
        trigger="target_at_least_version",
        component="calico",
        change_type="addon_compatibility",
        message="{object} runs Calico {value}, outside the range for Kubernetes {version} ({detail}).",
    )


def calico(
    image: str,
    *,
    name: str = "calico-node",
    namespace: str = "kube-system",
    kind: str = "DaemonSet",
    container: str = "calico-node",
) -> dict[str, Any]:
    return workload(kind, name, {"containers": [{"name": container, "image": image}]}, namespace=namespace)


def run(objects: list[dict[str, Any]], kb_entry: KBEntry, target: str = "1.31") -> dict[str, Any]:
    doc: dict[str, Any] = analyze(
        snapshot_of(objects, current="1.30"), [kb_entry], target=target, generated_at=T
    ).to_dict()
    return doc


class TestFiring:
    def test_out_of_range_names_the_workload(self) -> None:
        doc = run([calico("docker.io/calico/node:v3.27.3")], entry())
        [f] = doc["findings"]
        assert f["object"] == {
            "apiVersion": "apps/v1",
            "kind": "DaemonSet",
            "namespace": "kube-system",
            "name": "calico-node",
        }
        assert f["field"] == FIELD
        assert (f["severity"], f["confidence"]) == ("high", 0.85)
        assert f["evidence"]["value"] == "3.27.3"
        assert f["evidence"]["supported"] == "3.28.* || 3.29.*"
        assert f["evidence"]["image"] == "docker.io/calico/node:v3.27.3"
        assert f["message"] == (
            "DaemonSet/kube-system/calico-node runs Calico 3.27.3, outside the range for Kubernetes 1.31 "
            "(3.28.* || 3.29.*)."
        )
        assert doc["errors"] == []

    @pytest.mark.parametrize("image", ["calico/node:v3.28.0", "quay.io/calico/node:v3.29.4"])
    def test_in_range_is_silent(self, image: str) -> None:
        doc = run([calico(image)], entry())
        assert (doc["findings"], doc["errors"]) == ([], [])

    def test_prerelease_compares_by_precedence(self) -> None:
        # 3.30.0-0.dev sorts before 3.30.0, so it is inside `<3.30` for 1.30.
        assert run([calico("calico/node:v3.30.0-0.dev")], entry(), target="1.30")["findings"] == []
        assert len(run([calico("calico/node:v3.27.0-rc.1")], entry(), target="1.30")["findings"]) == 1

    def test_missing_target_row_is_info_unknown_compatibility(self) -> None:
        doc = run([calico("calico/node:v3.29.1")], entry(), target="1.32")
        [f] = doc["findings"]
        assert (f["severity"], f["confidence"]) == ("info", 0.5)
        assert f["evidence"]["supported"] == "unknown"
        assert "unknown compatibility" in f["evidence"]["detail"]
        assert f["message"].endswith("Kubernetes 1.32 (unknown).")

    def test_tag_plus_digest_reads_the_tag(self) -> None:
        image = "calico/node:v3.26.1@sha256:" + "a" * 64
        [f] = run([calico(image)], entry())["findings"]
        assert f["evidence"]["value"] == "3.26.1"


class TestDetection:
    def test_nothing_detected_is_silent(self) -> None:
        doc = run([calico("cilium/cilium:v1.15.0", name="cilium")], entry())
        assert (doc["findings"], doc["errors"]) == ([], [])

    def test_other_container_names_are_ignored(self) -> None:
        doc = run([calico("calico/node:v3.20.0", container="install-cni")], entry())
        assert (doc["findings"], doc["errors"]) == ([], [])

    def test_kind_must_match(self) -> None:
        assert run([calico("calico/node:v3.20.0", kind="Deployment")], entry())["findings"] == []

    def test_namespace_omitted_matches_any_namespace(self) -> None:
        objects = [calico("calico/node:v3.20.0", namespace="calico-system")]
        assert len(run(objects, entry())["findings"]) == 1
        assert run(objects, entry(namespace="kube-system"))["findings"] == []

    def test_name_regex_is_an_unanchored_search(self) -> None:
        objects = [
            calico("calico/node:v3.20.0", name="calico-node"),
            calico("calico/node:v3.20.0", name="my-calico-node-2"),
            calico("calico/node:v3.20.0", name="other"),
        ]
        out = run(objects, entry(name=None, name_regex="calico-node"))["findings"]
        assert sorted(f["object"]["name"] for f in out) == ["calico-node", "my-calico-node-2"]
        anchored = run(objects, entry(name=None, name_regex="^calico-node$"))["findings"]
        assert [f["object"]["name"] for f in anchored] == ["calico-node"]


class TestUnparsedValue:
    @pytest.mark.parametrize(
        ("image", "needle"),
        [
            ("calico/node@sha256:" + "0" * 64, "digest only"),
            ("calico/node:latest", "does not match"),
            ("registry.example.com/mirror/node:v3.28.0", "does not match"),
        ],
    )
    def test_unreadable_versions_are_errors(self, image: str, needle: str) -> None:
        doc = run([calico(image)], entry())
        assert doc["findings"] == []
        [error] = doc["errors"]
        assert (error["error"], error["field"], error["kb_id"]) == (
            "unparsed_value",
            FIELD,
            "addon-calico-test",
        )
        assert needle in error["detail"]

    def test_version_group_that_does_not_parse(self) -> None:
        kb_entry = entry(image_regex=r"calico/node:(?P<version>.+)$")
        doc = run([calico("calico/node:release-3.28")], kb_entry)
        [error] = doc["errors"]
        assert error["error"] == "unparsed_value"
        assert "not a semantic version" in error["detail"]

    def test_no_image(self) -> None:
        obj = workload(
            "DaemonSet", "calico-node", {"containers": [{"name": "calico-node"}]}, namespace="kube-system"
        )
        [error] = run([obj], entry())["errors"]
        assert error["error"] == "unparsed_value"


@pytest.mark.parametrize(
    ("image", "digest_only"),
    [
        ("calico/node@sha256:abc", True),
        ("registry:5000/calico/node@sha256:abc", True),
        ("calico/node:v3.28.0@sha256:abc", False),
        ("calico/node:v3.28.0", False),
        ("registry:5000/calico/node", False),
    ],
)
def test_is_digest_only(image: str, digest_only: bool) -> None:
    assert is_digest_only(image) is digest_only


# ======================================================================= params validation


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda p: p["detect"].update(name_regex="calico"), "not both"),
        (lambda p: p["detect"].update(image_regex=r":v(\d+\.\d+)"), "named group"),
        (lambda p: p["detect"].update(image_regex="(?P<version>["), "invalid regex"),
        (lambda p: p["detect"].pop("name") and p["detect"].update(name_regex="("), "invalid regex"),
        (lambda p: p["supported"].append({"k8s": "1.31", "versions": ">=3.28"}), "more than one row"),
        (lambda p: p["supported"][0].update(versions="~3.27"), "supported[0].versions"),
        (lambda p: p["supported"][1].update(versions="3.28.* ||"), "supported[1].versions"),
    ],
)
def test_params_problems(mutate: Any, needle: str) -> None:
    raw = params()
    mutate(raw)
    with pytest.raises(ComponentParamsError, match=needle.replace("[", r"\[").replace("]", r"\]")):
        ComponentSpec.from_params(raw)


def test_malformed_range_is_a_kb_params_problem(tmp_path: Path) -> None:
    raw = params()
    raw["supported"][0]["versions"] = ">=3.27 <"
    doc = kb_entry_dict(
        "addon-calico-x", "component_version", raw, component="calico", change_type="addon_compatibility"
    )
    write_entry(tmp_path, "addons/calico/addon-calico-x.yaml", doc)
    kb = load_kb(tmp_path, schema_path=SCHEMA_PATH)
    assert [(p.code, p.entry_id) for p in kb.problems] == [("params", "addon-calico-x")]
    assert "supported[0].versions" in kb.problems[0].message
    assert kb.entries == ()

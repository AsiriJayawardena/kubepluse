"""Normalisation of recorded tool outputs (synthetic inputs: data/samples/manifests, recorded by
data/record_samples.py) and of hand-made malformed outputs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from experiments.common import normalize as nz
from experiments.common.normalize import KBInfo, Unit

SAMPLES = Path(__file__).resolve().parent / "data" / "samples" / "outputs"
TARGET = "1.25"

# What the synthetic manifests contain (data/samples/manifests): removed at 1.25, deprecated only, add-on.
REMOVED = {
    ("api_removed", "CronJob", "plant-api", "legacy-report"),
    ("api_removed", "CronJob", "", "unscoped-report"),
    ("api_removed", "PodDisruptionBudget", "plant-api", "legacy-pdb"),
    ("api_removed", "PodSecurityPolicy", "", "legacy-psp"),
}
DEPRECATED = {("deprecation", "HorizontalPodAutoscaler", "plant-api", "legacy-hpa")}
ADDON = {("addon_api", "Certificate", "plant-api", "legacy-cert")}


def _sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


def _keys(units: list[Unit]) -> set[tuple[str, str, str, str]]:
    return {u.key for u in units}


def test_pluto_sample() -> None:
    units, unmapped = nz.baseline_units(
        "pluto", _sample("pluto.json"), input_id="i", view="manifests", target=TARGET
    )
    assert unmapped == []
    assert _keys(units) == REMOVED | DEPRECATED | ADDON
    cron = next(u for u in units if u.name == "legacy-report")
    assert cron.api_version == "batch/v1beta1"
    assert cron.source["removed_in"] == "v1.25.0"
    assert cron.source["file"] == "cronjob.yaml"


def test_kubent_sample_maps_undefined_namespace_and_rule_sets() -> None:
    units, unmapped = nz.baseline_units(
        "kubent", _sample("kubent.json"), input_id="i", view="manifests", target=TARGET
    )
    assert unmapped == []
    # kubent has no cert-manager rules; the HPA's rule set is "removed in 1.26", so deprecation at 1.25.
    assert _keys(units) == REMOVED | DEPRECATED
    psp = next(u for u in units if u.kind == "PodSecurityPolicy")
    assert psp.namespace == ""  # "<undefined>" in the raw output
    assert "<undefined>" in _sample("kubent.json").replace("\\u003c", "<").replace("\\u003e", ">")


def test_kubepug_sample_has_no_podsecuritypolicy_data() -> None:
    units, unmapped = nz.baseline_units(
        "kubepug", _sample("kubepug.json"), input_id="i", view="manifests", target=TARGET
    )
    assert unmapped == []
    # The pinned kubepug database has no PodSecurityPolicy entry, so the PSP is not reported at all.
    assert _keys(units) == (REMOVED - {("api_removed", "PodSecurityPolicy", "", "legacy-psp")}) | DEPRECATED
    assert next(u for u in units if u.name == "legacy-pdb").api_version == "policy/v1beta1"


@pytest.mark.parametrize("tool", ["pluto", "kubent", "kubepug"])
def test_empty_outputs_give_no_units(tool: str) -> None:
    units, unmapped = nz.baseline_units(
        tool, _sample(f"{tool}-empty.json"), input_id="i", view="v", target=TARGET
    )
    assert (units, unmapped) == ([], [])


def test_kubepulse_sample() -> None:
    doc = json.loads(_sample("kubepulse.json"))
    kb = {
        f["kb_id"]: KBInfo(f["kb_id"], "api_removed", "api_removed", "api_removed") for f in doc["findings"]
    }
    units, unmapped = nz.from_kubepulse(doc, input_id="i", view="manifests", target=TARGET, kb=kb)
    assert unmapped == []
    assert _keys(units) == REMOVED
    assert {u.severity for u in units} <= {"medium", "high"}
    assert all(u.kb_ids for u in units)


def test_kubepulse_unknown_kb_id_is_unmapped_not_dropped() -> None:
    doc = {"findings": [{"kb_id": "nope", "object": {"kind": "CronJob", "namespace": "a", "name": "x"}}]}
    units, unmapped = nz.from_kubepulse(doc, input_id="i", view="snapshot", target=TARGET, kb={})
    assert units == []
    assert len(unmapped) == 1
    assert "not in the KB" in unmapped[0].reason


def test_non_json_lines_become_unmapped() -> None:
    text = "some banner\nanother line\n" + _sample("pluto.json")
    units, unmapped = nz.baseline_units("pluto", text, input_id="i", view="v", target=TARGET)
    assert _keys(units) == REMOVED | DEPRECATED | ADDON
    assert [u.raw for u in unmapped] == ["some banner", "another line"]
    units, unmapped = nz.baseline_units("kubent", "not json at all\n", input_id="i", view="v", target=TARGET)
    assert units == []
    assert [u.reason for u in unmapped] == ["non-JSON output line"]


def test_malformed_items_are_unmapped() -> None:
    pluto = {
        "items": [{"name": "x", "api": {}}, {"api": {"kind": "CronJob", "component": "k8s"}, "removed": True}]
    }
    _, unmapped = nz.from_pluto(pluto, input_id="i", view="v", target=TARGET)
    assert len(unmapped) == 2
    kubent = [{"Name": "x", "Kind": "CronJob", "RuleSet": "Deprecated APIs"}, {"Kind": "CronJob"}]
    _, unmapped = nz.from_kubent(kubent, input_id="i", view="v", target=TARGET)
    assert [u.reason for u in unmapped] == ["RuleSet names no removal version", "item without Kind or Name"]
    kubepug = {
        "deleted_apis": [{"kind": "CronJob", "group": "batch", "version": "v1beta1", "deleted_items": []}],
        "deprecated_apis": None,
    }
    _, unmapped = nz.from_kubepug(kubepug, input_id="i", view="v", target=TARGET)
    assert "without objects" in unmapped[0].reason
    _, unmapped = nz.from_kubepug({"unexpected": 1}, input_id="i", view="v", target=TARGET)
    assert "not kubepug JSON" in unmapped[0].reason


def test_kubent_removal_version_against_target() -> None:
    item = {
        "Name": "h",
        "Namespace": "a",
        "Kind": "HorizontalPodAutoscaler",
        "ApiVersion": "autoscaling/v2beta2",
        "RuleSet": "Deprecated APIs removed in 1.26",
    }
    assert nz.from_kubent([item], input_id="i", view="v", target="1.25")[0][0].category == "deprecation"
    assert nz.from_kubent([item], input_id="i", view="v", target="1.26")[0][0].category == "api_removed"
    assert nz.from_kubent([item], input_id="i", view="v", target="1.30")[0][0].category == "api_removed"


@pytest.mark.parametrize(
    ("change_type", "check_kind", "category"),
    [
        ("api_removed", "api_removed", "api_removed"),
        ("deprecation_warning", "api_removed", "deprecation"),
        ("deprecation_warning", "flag_removed", "deprecation"),
        ("label_removed", "selector_depends_on_label", "label_removed"),
        ("label_renamed", "selector_depends_on_label", "label_removed"),
        ("taint_added", "toleration_missing_for_taint", "taint_added"),
        ("taint_removed", "manual", "other"),
        ("flag_removed", "flag_removed", "flag_removed"),
        ("field_removed", "field_removed", "field_removed"),
        ("field_removed", "node_requirement", "field_removed"),
        ("default_changed", "field_removed", "default_changed"),
        ("node_requirement", "node_requirement", "node_requirement"),
        ("behavior_changed", "config_value", "config_value"),
        ("behavior_changed", "node_requirement", "node_requirement"),
        ("behavior_changed", "manual", "other"),
        ("addon_compatibility", "component_version", "component_version"),
        ("readiness", "pdb_blocks_drain", "readiness"),
        ("readiness", "webhook_blocks_on_failure", "readiness"),
        ("something_new", "api_removed", "other"),
    ],
)
def test_e1_category_table(change_type: str, check_kind: str, category: str) -> None:
    assert nz.e1_category(change_type, check_kind) == category


@pytest.mark.parametrize(
    ("raw", "norm"), [(None, ""), ("", ""), ("<undefined>", ""), (" ns ", "ns"), ("default", "default")]
)
def test_namespace_normalisation(raw: object, norm: str) -> None:
    assert nz.norm_ns(raw) == norm


def test_merge_units_joins_views_and_kb_ids() -> None:
    a = Unit(
        "i",
        "pluto",
        "stored",
        "api_removed",
        TARGET,
        "PodSecurityPolicy",
        "",
        "p",
        api_version="policy/v1beta1",
    )
    b = Unit(
        "i",
        "pluto",
        "last-applied",
        "api_removed",
        TARGET,
        "PodSecurityPolicy",
        "",
        "p",
        api_version="policy/v1beta1",
    )
    c = Unit(
        "i",
        "kubepulse",
        "snapshot",
        "api_removed",
        TARGET,
        "CronJob",
        "a",
        "x",
        kb_ids=["k2"],
        severity="medium",
    )
    d = Unit(
        "i",
        "kubepulse",
        "snapshot",
        "api_removed",
        TARGET,
        "CronJob",
        "a",
        "x",
        kb_ids=["k1"],
        severity="high",
    )
    merged = nz.merge_units([a, b, c, d])
    assert len(merged) == 2
    psp = next(u for u in merged if u.tool == "pluto")
    assert psp.view == "last-applied+stored"
    kp = next(u for u in merged if u.tool == "kubepulse")
    assert kp.kb_ids == ["k1", "k2"]
    assert kp.severity == "high"
    assert nz.merge_units([d, c, b, a])[0].to_dict() == merged[0].to_dict()  # order independent


def test_kb_categories_cover_the_frozen_kb() -> None:
    kb = nz.kb_categories(Path(__file__).resolve().parents[2] / "kb")
    assert kb["k8s-1.24-kubeadm-master-label-removed"].category == "label_removed"
    assert kb["k8s-1.25-kube-apiserver-cronjob-batch-v1beta1-removed"].category == "api_removed"
    assert kb["readiness-pdb-blocks-drain"].category == "readiness"
    assert {i.category for i in kb.values()} <= {*nz.SCORED_CATEGORIES, *nz.UNSCORED_CLASSES}


def test_severity_at_least() -> None:
    assert nz.severity_at_least("critical", "high") is True
    assert nz.severity_at_least("medium", "high") is False
    assert nz.severity_at_least("medium", None) is True
    assert nz.severity_at_least(None, "high") is None

"""Field names the Kubernetes API defines need no evidence; everything else still does (data-formats §6)."""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.remediation.evidence import check_evidence
from kubepulse.remediation.kinds import api_fields, field_type, item_type, kind_type, value_type

BUDGET = {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "namespace": "shop", "name": "pay"}
DEPLOYMENT = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "orders"}


def patch(target: dict[str, Any], body: Any) -> dict[str, Any]:
    fmt = "json-patch" if isinstance(body, list) else "strategic-merge"
    return {"format": fmt, "target": dict(target), "body": body}


def check(target: dict[str, Any], body: Any, corpus: str) -> tuple[bool, str]:
    shown = f"apiVersion: {target['apiVersion']} kind: {target['kind']} name: {target['name']} "
    if target.get("namespace"):
        shown += f"namespace: {target['namespace']} "
    result = check_evidence(patch(target, body), ["F1"], ["F1"], shown + corpus)
    return result.ok, result.detail


# ---------------------------------------------------------------- the types


def test_types_of_built_in_kinds() -> None:
    assert kind_type("policy/v1", "PodDisruptionBudget") == "V1PodDisruptionBudget"
    assert kind_type("autoscaling/v2", "HorizontalPodAutoscaler") == "V2HorizontalPodAutoscaler"
    spec = field_type("V1PodDisruptionBudget", "spec")
    assert field_type(spec, "maxUnavailable") is not None
    assert field_type(spec, "max_unavailable") is None, "the JSON name counts, not the Python one"
    assert field_type(spec, "maxUnavailible") is None
    containers = field_type("V1PodSpec", "containers")
    assert item_type(containers) == "V1Container"
    assert value_type(field_type("V1ObjectMeta", "labels")) == "str"


def test_other_type_spellings_are_read_too() -> None:
    assert item_type("list[V1Container]") == "V1Container"
    assert item_type("List[List[str]]") == "List[str]"
    assert value_type("dict(str, List[str])") == "List[str]"
    assert value_type("Dict[str, V1Quota]") == "V1Quota"
    assert item_type("V1Container") is None
    assert value_type(None) is None


@pytest.mark.parametrize(
    ("api_version", "kind"),
    [
        ("crd.projectcalico.org/v1", "BGPPeer"),
        ("example.com/v1", "Deployment"),  # a custom resource that borrows a built-in name
        ("policy/v1beta1", "PodDisruptionBudget"),  # removed: the client has no model
        ("v1", "NoSuchKind"),
        ("", ""),
        ("v1; import os", "Pod"),
    ],
)
def test_no_model_means_nothing_is_known(api_version: str, kind: str) -> None:
    assert kind_type(api_version, kind) is None
    target = {"apiVersion": api_version, "kind": kind, "name": "x"}
    assert api_fields(patch(target, {"spec": {"maxUnavailable": 1}})) == frozenset()


# ---------------------------------------------------------------- the evidence step


def test_the_usual_budget_fix_is_not_an_invented_name() -> None:
    corpus = "spec: minAvailable: 1"
    ok, detail = check(BUDGET, {"spec": {"minAvailable": None, "maxUnavailable": 1}}, corpus)
    assert ok, detail
    assert "maxUnavailable" in detail
    assert "Kubernetes API" in detail
    ops = [
        {"op": "remove", "path": "/spec/minAvailable"},
        {"op": "add", "path": "/spec/maxUnavailable", "value": 1},
    ]
    assert check(BUDGET, ops, corpus)[0]


@pytest.mark.parametrize(
    "body",
    [
        {"spec": {"maxUnavailible": 1}},  # misspelt
        {"maxUnavailable": 1},  # not at this level
        {"spec": {"selector": {"maxUnavailable": 1}}},
        [{"op": "add", "path": "/spec/disruptions/maxUnavailable", "value": 1}],
        # Right in one place and wrong in another: the name stays unproven.
        {"maxUnavailable": 1, "spec": {"maxUnavailable": 1}},
    ],
)
def test_a_field_the_api_does_not_define_there_still_needs_evidence(body: Any) -> None:
    ok, detail = check(BUDGET, body, "spec: selector: minAvailable: 1")
    assert not ok
    assert detail.startswith("ungrounded_token: field")


def test_map_keys_labels_and_names_still_need_evidence() -> None:
    corpus = "spec: template: metadata: labels: containers: name: orders replicas: 1"
    for body, category in (
        ({"spec": {"template": {"metadata": {"labels": {"invented": "x"}}}}}, "label key 'invented'"),
        ({"spec": {"template": {"spec": {"nodeSelector": {"invented": "x"}}}}}, "label key 'invented'"),
        (
            {"spec": {"template": {"spec": {"containers": [{"resources": {"limits": {"gpu": 1}}}]}}}},
            "field 'gpu'",
        ),
        ({"metadata": {"namespace": "invented"}}, "namespace 'invented'"),
    ):
        ok, detail = check(DEPLOYMENT, body, corpus)
        assert not ok, body
        assert category in detail
    config = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "shop", "name": "settings"}
    ok, detail = check(config, {"data": {"INVENTED": "x"}}, "data: metadata:")
    assert not ok
    assert "field 'INVENTED'" in detail


def test_a_map_where_the_api_has_a_list_is_not_covered() -> None:
    """The 7B model's answer for `orders` (2026-12-26): `env` set to one object instead of a list."""
    path = "/spec/template/spec/containers/0/env"
    corpus = "spec: template: containers: env: name: orders"
    wrong = [{"op": "add", "path": path, "value": {"name": "MODE", "value": "prod"}}]
    ok, detail = check(DEPLOYMENT, wrong, corpus)
    assert not ok
    assert "field 'value'" in detail
    right = [{"op": "add", "path": path, "value": [{"name": "MODE", "value": "prod"}]}]
    assert check(DEPLOYMENT, right, corpus)[0]
    appended = [{"op": "add", "path": f"{path}/-", "value": {"name": "MODE", "value": "prod"}}]
    assert check(DEPLOYMENT, appended, corpus)[0]


def test_a_custom_resource_keeps_the_old_rule() -> None:
    peer = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "name": "peers"}
    ok, detail = check(peer, {"spec": {"peerIP": "192.0.2.1"}}, "spec: peerSelector: has(x)")
    assert not ok
    assert "field 'peerIP'" in detail

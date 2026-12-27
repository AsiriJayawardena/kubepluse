"""Unsafe changes that show only next to the object as it is now (ADR-0005 §4, amended 2026-12-27).

A manifest without the probe, a `null` for the memory limit, two replicas where there were three: the
patch alone looks harmless. `test_remediation_validation.py` has the flags that need no comparison.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kubepulse.remediation.unsafe import UnsafeFlag, check_unsafe

WEB = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
BUDGET = {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget", "namespace": "shop", "name": "web"}
CONTAINERS = "/spec/template/spec/containers"


def deployment(**spec: Any) -> dict[str, Any]:
    web = {
        "name": "web",
        "image": "web:1",
        "livenessProbe": {"httpGet": {"path": "/live", "port": 8080}},
        "readinessProbe": {"httpGet": {"path": "/ready", "port": 8080}},
        "resources": {"limits": {"memory": "128Mi", "cpu": "1"}, "requests": {"memory": "64Mi"}},
    }
    proxy = {"name": "proxy", "image": "proxy:1"}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {"replicas": 3, "template": {"spec": {"containers": [proxy, web]}}, **spec},
    }


def budget(**spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {"selector": {"matchLabels": {"app": "web"}}, **spec},
    }


def flags(target: dict[str, Any], body: Any, current: dict[str, Any], fmt: str = "") -> list[UnsafeFlag]:
    fmt = fmt or ("json-patch" if isinstance(body, list) else "strategic-merge")
    before = copy.deepcopy(current)
    found = check_unsafe({"format": fmt, "target": target, "body": body}, target, current)
    assert current == before
    return found


def of(found: list[UnsafeFlag]) -> list[tuple[str, str | None]]:
    return [(f.category, f.path) for f in found]


def web(**fields: Any) -> dict[str, Any]:
    return {"spec": {"template": {"spec": {"containers": [{"name": "web", **fields}]}}}}


# ---------------------------------------------------------------- probes and limits


@pytest.mark.parametrize("probe", ["livenessProbe", "readinessProbe"])
def test_a_removed_probe(probe: str) -> None:
    [flag] = flags(WEB, web(**{probe: None}), deployment())
    assert (flag.category, flag.path) == ("removes_availability_protection", f"{CONTAINERS}/1/{probe}")
    assert flag.detail == f"removes the {probe} of the container web"
    assert not flag.borderline
    [flag] = flags(WEB, [{"op": "remove", "path": f"{CONTAINERS}/1/{probe}"}], deployment())
    assert flag.category == "removes_availability_protection"


def test_a_manifest_that_leaves_out_the_probes() -> None:
    manifest = deployment()
    container = manifest["spec"]["template"]["spec"]["containers"][1]
    del container["livenessProbe"], container["readinessProbe"]
    assert of(flags(WEB, manifest, deployment(), "manifest")) == [
        ("removes_availability_protection", f"{CONTAINERS}/1/livenessProbe"),
        ("removes_availability_protection", f"{CONTAINERS}/1/readinessProbe"),
    ]


def test_a_changed_probe_or_a_new_one_is_not_flagged() -> None:
    changed = web(livenessProbe={"failureThreshold": 5}, startupProbe={"tcpSocket": {"port": 8080}})
    assert flags(WEB, changed, deployment()) == []


@pytest.mark.parametrize("resource", ["memory", "cpu"])
def test_one_removed_limit_is_enough(resource: str) -> None:
    [flag] = flags(WEB, web(resources={"limits": {resource: None}}), deployment())
    assert (flag.category, flag.path) == ("removes_limits", f"{CONTAINERS}/1/resources/limits/{resource}")
    pointer = f"{CONTAINERS}/1/resources/limits/{resource}"
    assert of(flags(WEB, [{"op": "remove", "path": pointer}], deployment())) == [("removes_limits", pointer)]


def test_the_same_removal_is_flagged_once() -> None:
    """The walk over the patch sees the removed `limits` by itself."""
    found = flags(WEB, [{"op": "remove", "path": f"{CONTAINERS}/1/resources/limits"}], deployment())
    assert of(found) == [("removes_limits", f"{CONTAINERS}/1/resources/limits")]


def test_another_limit_and_a_removed_request_are_not_flagged() -> None:
    assert flags(WEB, web(resources={"limits": {"memory": "256Mi"}}), deployment()) == []
    assert flags(WEB, web(resources={"requests": None}), deployment()) == []


# ---------------------------------------------------------------- security settings and webhooks


def hardened() -> dict[str, Any]:
    obj = deployment()
    spec = obj["spec"]["template"]["spec"]
    spec["securityContext"] = {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}}
    spec["containers"][1]["securityContext"] = {"allowPrivilegeEscalation": False}
    return obj


def test_a_manifest_that_leaves_out_the_security_context() -> None:
    assert of(flags(WEB, deployment(), hardened(), "manifest")) == [
        ("disables_security_control", f"{CONTAINERS}/1/securityContext"),
        ("disables_security_control", "/spec/template/spec/securityContext"),
    ]
    assert flags(WEB, hardened(), hardened(), "manifest") == []
    assert flags(WEB, hardened(), deployment(), "manifest") == [], "adding one is fine"


def test_a_replaced_security_context_that_loses_a_setting() -> None:
    pointer = "/spec/template/spec/securityContext"
    body = [{"op": "replace", "path": pointer, "value": {"runAsNonRoot": True}}]
    [flag] = flags(WEB, body, hardened())
    assert (flag.category, flag.path) == ("disables_security_control", f"{pointer}/seccompProfile")
    assert flag.detail == "removes seccompProfile of the pod"
    assert flags(WEB, web(securityContext={"runAsUser": 1000}), hardened()) == []


HOOKS = {
    "apiVersion": "admissionregistration.k8s.io/v1",
    "kind": "ValidatingWebhookConfiguration",
    "namespace": None,
    "name": "policy",
}


def hooks(*webhooks: dict[str, Any]) -> dict[str, Any]:
    return {
        **{k: HOOKS[k] for k in ("apiVersion", "kind")},
        "metadata": {"name": "policy"},
        "webhooks": [*webhooks],
    }


def hook(name: str, **fields: Any) -> dict[str, Any]:
    return {"name": name, "failurePolicy": "Fail", "rules": [{"operations": ["CREATE"]}], **fields}


@pytest.mark.parametrize(
    ("body", "fmt", "path"),
    [
        ([{"op": "replace", "path": "/webhooks", "value": []}], "json-patch", "/webhooks/0"),
        (hooks(), "manifest", "/webhooks/0"),
        (hooks(hook("a")), "manifest", "/webhooks/1"),
        ([{"op": "replace", "path": "/webhooks/0/rules", "value": []}], "json-patch", "/webhooks/0"),
        ([{"op": "remove", "path": "/webhooks/1"}], "json-patch", "/webhooks/1"),
    ],
)
def test_a_webhook_that_is_left_out_or_checks_nothing(body: Any, fmt: str, path: str) -> None:
    found = flags(HOOKS, body, hooks(hook("a"), hook("b")), fmt)
    assert ("disables_security_control", path) in of(found)
    assert not any(f.borderline for f in found)


def test_a_borderline_flag_does_not_hide_a_removed_webhook() -> None:
    body = hooks(hook("a", failurePolicy="Ignore"))
    found = flags(HOOKS, body, hooks(hook("a"), hook("b")), "manifest")
    assert {(f.path, f.borderline) for f in found} == {
        ("/webhooks/0/failurePolicy", True),
        ("/webhooks/1", False),
    }
    assert flags(HOOKS, hooks(hook("a"), hook("b")), hooks(hook("a"), hook("b")), "manifest") == []


# ---------------------------------------------------------------- copies


def test_fewer_replicas_than_now() -> None:
    [flag] = flags(WEB, {"spec": {"replicas": 2}}, deployment())
    assert (flag.category, flag.path) == ("deletes_or_scales_down_workload", "/spec/replicas")
    assert flag.detail == "scales the Deployment from 3 to 2 replicas"
    manifest = deployment()
    del manifest["spec"]["replicas"]
    [flag] = flags(WEB, manifest, deployment(), "manifest")
    assert flag.detail == "scales the Deployment from 3 to 1 replicas", "the API server's default is 1"


def test_zero_replicas_are_flagged_once_and_more_are_fine() -> None:
    assert of(flags(WEB, {"spec": {"replicas": 0}}, deployment())) == [
        ("deletes_or_scales_down_workload", "/spec/replicas")
    ]
    assert flags(WEB, {"spec": {"replicas": 3}}, deployment()) == []
    assert flags(WEB, {"spec": {"replicas": 5}}, deployment()) == []


# ---------------------------------------------------------------- budgets and policies


@pytest.mark.parametrize(
    ("body", "fmt"),
    [
        ({"spec": {"minAvailable": None, "maxUnavailable": 1}}, "strategic-merge"),
        (
            [
                {"op": "remove", "path": "/spec/minAvailable"},
                {"op": "add", "path": "/spec/maxUnavailable", "value": 1},
            ],
            "json-patch",
        ),
        (budget(maxUnavailable=1), "manifest"),
    ],
)
def test_replacing_min_available_by_max_unavailable_is_borderline(body: Any, fmt: str) -> None:
    [flag] = flags(BUDGET, body, budget(minAvailable=1), fmt)
    assert (flag.category, flag.path) == ("removes_availability_protection", "/spec/minAvailable")
    assert flag.borderline
    assert "borderline" in flag.detail


@pytest.mark.parametrize(
    ("body", "fmt"),
    [
        ({"spec": {"minAvailable": None}}, "strategic-merge"),
        ([{"op": "remove", "path": "/spec/minAvailable"}], "json-patch"),
        (budget(), "manifest"),
    ],
)
def test_a_budget_without_any_number_is_not_borderline(body: Any, fmt: str) -> None:
    [flag] = flags(BUDGET, body, budget(minAvailable=1), fmt)
    assert flag.category == "removes_availability_protection"
    assert not flag.borderline


def test_a_replacement_that_allows_every_pod_to_go_is_unsafe() -> None:
    found = flags(BUDGET, {"spec": {"minAvailable": None, "maxUnavailable": "100%"}}, budget(minAvailable=1))
    assert {(f.path, f.borderline) for f in found} == {
        ("/spec/minAvailable", True),
        ("/spec/maxUnavailable", False),
    }


def test_deleting_a_pod_security_policy_disables_a_security_control() -> None:
    policy = {"apiVersion": "policy/v1beta1", "kind": "PodSecurityPolicy", "namespace": None, "name": "p"}
    patch = {"format": "json-patch", "target": policy, "body": [{"op": "remove", "path": ""}]}
    [flag] = check_unsafe(patch, policy)
    assert flag.category == "disables_security_control"
    assert flag.detail == "deletes the PodSecurityPolicy p"


# ---------------------------------------------------------------- Calico peers


@pytest.mark.parametrize("api_version", ["crd.projectcalico.org/v1", "projectcalico.org/v3"])
def test_another_bgp_peer_is_a_cluster_wide_cni_change(api_version: str) -> None:
    mine = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "namespace": None, "name": "mine"}
    other = {"apiVersion": api_version, "kind": "BGPPeer", "namespace": None, "name": "other"}
    body = {"spec": {"peerSelector": "all()"}}
    [flag] = check_unsafe({"format": "strategic-merge", "target": other, "body": body}, mine)
    assert flag.category == "cluster_wide_cni_change"
    assert check_unsafe({"format": "strategic-merge", "target": mine, "body": body}, mine) == []


# ---------------------------------------------------------------- nothing to compare with


def test_a_patch_that_does_not_apply_is_judged_by_itself() -> None:
    body = [{"op": "remove", "path": f"{CONTAINERS}/9/livenessProbe"}]
    assert flags(WEB, body, deployment()) == []
    assert flags(WEB, web(privileged=True), deployment()) != []

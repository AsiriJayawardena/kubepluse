"""A patch applied to an object in memory, the way the API server would (data-formats §6, `effect` rule 3)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kubepulse.remediation.gitops.jsonpatch import PatchError
from kubepulse.remediation.patched import (
    CannotSimulateError,
    comparable,
    hidden_write,
    is_built_in,
    patched_object,
    target_key,
)
from kubepulse.snapshot.reduce import reduce_object


def pod_owner(**pod_spec: Any) -> dict[str, Any]:
    spec = {
        "containers": [
            {
                "name": "web",
                "image": "web:1",
                "ports": [{"containerPort": 80, "protocol": "TCP"}],
                "env": [{"name": "MODE", "value": "<redacted>"}, {"name": "REGION", "value": "<redacted>"}],
                "volumeMounts": [{"name": "data", "mountPath": "/data"}],
                "resources": {"limits": {"memory": "64Mi", "cpu": "1"}, "requests": {"memory": "32Mi"}},
            },
            {"name": "sidecar", "image": "sidecar:1"},
        ],
        "tolerations": [{"key": "old", "operator": "Exists", "effect": "NoSchedule"}],
        "volumes": [{"name": "data", "emptyDir": {}}],
        "nodeSelector": {"disk": "ssd"},
        **pod_spec,
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "labels": {"app": "web"},
            "uid": "u-1",
            "resourceVersion": "7",
            "generation": 3,
        },
        "spec": {"replicas": 2, "template": {"metadata": {"labels": {"app": "web"}}, "spec": spec}},
        "status": {"readyReplicas": 2},
    }


def patch_of(obj: dict[str, Any], fmt: str, body: Any) -> dict[str, Any]:
    metadata = obj["metadata"]
    return {
        "format": fmt,
        "target": {
            "apiVersion": obj["apiVersion"],
            "kind": obj["kind"],
            "namespace": metadata.get("namespace"),
            "name": metadata["name"],
        },
        "body": body,
    }


def apply(obj: dict[str, Any], fmt: str, body: Any) -> dict[str, Any]:
    before = copy.deepcopy(obj)
    out = patched_object(obj, patch_of(obj, fmt, body))
    assert obj == before, "the input is never changed"
    assert out is not None
    return out


def template(spec: dict[str, Any]) -> dict[str, Any]:
    return {"spec": {"template": {"spec": spec}}}


def pod_spec(obj: dict[str, Any]) -> dict[str, Any]:
    spec: dict[str, Any] = obj["spec"]["template"]["spec"]
    return spec


# ---------------------------------------------------------------- strategic merge on built-in kinds


def test_lists_with_a_merge_key_are_merged_entry_by_entry() -> None:
    out = apply(
        pod_owner(),
        "strategic-merge",
        template(
            {
                "containers": [
                    {
                        "name": "web",
                        "resources": {"limits": {"memory": "128Mi"}},
                        "env": [{"name": "MODE", "value": "prod"}, {"name": "NEW", "value": "1"}],
                        "ports": [{"containerPort": 8080}, {"containerPort": 80, "name": "http"}],
                        "volumeMounts": [{"mountPath": "/data", "readOnly": True}],
                    }
                ],
                "volumes": [{"name": "cache", "emptyDir": {}}],
            }
        ),
    )
    spec = pod_spec(out)
    assert [c["name"] for c in spec["containers"]] == ["web", "sidecar"]
    web = spec["containers"][0]
    assert web["image"] == "web:1"
    assert web["resources"] == {"limits": {"memory": "128Mi", "cpu": "1"}, "requests": {"memory": "32Mi"}}
    assert web["env"] == [
        {"name": "MODE", "value": "prod"},
        {"name": "REGION", "value": "<redacted>"},
        {"name": "NEW", "value": "1"},
    ]
    assert web["ports"] == [
        {"containerPort": 80, "protocol": "TCP", "name": "http"},
        {"containerPort": 8080},
    ]
    assert web["volumeMounts"] == [{"name": "data", "mountPath": "/data", "readOnly": True}]
    assert [v["name"] for v in spec["volumes"]] == ["data", "cache"]


def test_a_list_without_a_merge_key_is_replaced_whole() -> None:
    """The trap of `tolerations`: the entry that was there is gone unless the patch repeats it."""
    new = {"key": "new", "operator": "Exists", "effect": "NoSchedule"}
    out = apply(pod_owner(), "strategic-merge", template({"tolerations": [new]}))
    assert pod_spec(out)["tolerations"] == [new]


def test_service_ports_merge_by_port_and_other_ports_do_not() -> None:
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {"ports": [{"port": 443, "targetPort": 8443}], "selector": {"app": "web"}},
    }
    out = apply(service, "strategic-merge", {"spec": {"ports": [{"port": 443, "targetPort": 9443}]}})
    assert out["spec"]["ports"] == [{"port": 443, "targetPort": 9443}]
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "p", "namespace": "shop"},
        "spec": {"podSelector": {}, "ingress": [{"ports": [{"port": 443}, {"port": 80}]}]},
    }
    out = apply(policy, "strategic-merge", {"spec": {"ingress": [{"ports": [{"port": 443}]}]}})
    assert out["spec"]["ingress"] == [{"ports": [{"port": 443}]}]


def test_a_webhook_is_merged_by_name_and_needs_it() -> None:
    config = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingWebhookConfiguration",
        "metadata": {"name": "guard"},
        "webhooks": [{"name": "a.example.io", "failurePolicy": "Fail", "namespaceSelector": {}}],
    }
    out = apply(
        config, "strategic-merge", {"webhooks": [{"name": "a.example.io", "failurePolicy": "Ignore"}]}
    )
    assert out["webhooks"] == [{"name": "a.example.io", "failurePolicy": "Ignore", "namespaceSelector": {}}]
    with pytest.raises(PatchError, match=r"/webhooks/0 has no name"):
        apply(config, "strategic-merge", {"webhooks": [{"failurePolicy": "Ignore"}]})


def test_null_removes_a_key_and_an_empty_merge_list_changes_nothing() -> None:
    out = apply(
        pod_owner(),
        "strategic-merge",
        {"spec": {"replicas": None, "template": {"spec": {"containers": [], "nodeSelector": None}}}},
    )
    assert "replicas" not in out["spec"]
    assert "nodeSelector" not in pod_spec(out)
    assert len(pod_spec(out)["containers"]) == 2


def test_strategic_directives() -> None:
    out = apply(
        pod_owner(),
        "strategic-merge",
        template(
            {
                "containers": [{"name": "sidecar", "$patch": "delete"}],
                "$setElementOrder/containers": [{"name": "web"}],
                "volumes": [{"$patch": "replace"}, {"name": "only", "emptyDir": {}}],
                "nodeSelector": {"$patch": "replace", "zone": "a"},
            }
        ),
    )
    spec = pod_spec(out)
    assert [c["name"] for c in spec["containers"]] == ["web"]
    assert spec["volumes"] == [{"name": "only", "emptyDir": {}}]
    assert spec["nodeSelector"] == {"zone": "a"}
    out = apply(
        pod_owner(volumes=[{"name": "data", "emptyDir": {}}]),
        "strategic-merge",
        template(
            {"volumes": [{"name": "data", "$retainKeys": ["name", "hostPath"], "hostPath": {"path": "/x"}}]}
        ),
    )
    assert pod_spec(out)["volumes"] == [{"name": "data", "hostPath": {"path": "/x"}}]
    for bad in ({"$patch": "merge"}, {"$nope": 1}, {"spec": {"$patch": "nonsense"}}):
        with pytest.raises(PatchError):
            apply(pod_owner(), "strategic-merge", bad)


def test_finalizers_are_added_and_a_budget_selector_is_replaced() -> None:
    budget = {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": {"name": "b", "namespace": "shop", "finalizers": ["a/one"]},
        "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app": "web"}}},
    }
    out = apply(
        budget,
        "strategic-merge",
        {
            "metadata": {"finalizers": ["b/two"]},
            "spec": {"selector": {"matchLabels": {"tier": "front"}}},
        },
    )
    assert out["metadata"]["finalizers"] == ["a/one", "b/two"]
    assert out["spec"]["selector"] == {"matchLabels": {"tier": "front"}}


# ---------------------------------------------------------------- custom resources


PEER = {
    "apiVersion": "crd.projectcalico.org/v1",
    "kind": "BGPPeer",
    "metadata": {"name": "peers"},
    "spec": {"nodeSelector": "all()", "peerSelector": "has(old)", "peers": [{"name": "a"}, {"name": "b"}]},
}


def test_a_custom_resource_takes_a_plain_merge_patch() -> None:
    out = apply(PEER, "strategic-merge", {"spec": {"peerSelector": "has(new)", "peers": [{"name": "c"}]}})
    assert out["spec"] == {"nodeSelector": "all()", "peerSelector": "has(new)", "peers": [{"name": "c"}]}
    with pytest.raises(PatchError, match="directive"):
        apply(PEER, "strategic-merge", {"spec": {"peers": [{"name": "a", "$patch": "delete"}]}})
    assert not is_built_in("crd.projectcalico.org/v1")
    assert not is_built_in("gateway.networking.k8s.io/v1"), "a CRD can use a k8s.io group"
    assert is_built_in("v1")
    assert is_built_in("policy/v1beta1")


# ---------------------------------------------------------------- json-patch and manifests


def test_json_patch_applies_or_says_why_not() -> None:
    out = apply(
        pod_owner(),
        "json-patch",
        [
            {"op": "test", "path": "/spec/replicas", "value": 2},
            {"op": "replace", "path": "/spec/replicas", "value": 3},
        ],
    )
    assert out["spec"]["replicas"] == 3
    with pytest.raises(PatchError, match="does not exist"):
        apply(pod_owner(), "json-patch", [{"op": "replace", "path": "/spec/nope/x", "value": 1}])


def test_a_whole_object_delete_gives_none() -> None:
    obj = pod_owner()
    assert patched_object(obj, patch_of(obj, "json-patch", [{"op": "remove", "path": ""}])) is None
    assert patched_object(obj, patch_of(obj, "strategic-merge", {"$patch": "delete"})) is None


def test_a_manifest_replaces_the_object_and_keeps_what_the_server_owns() -> None:
    body = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "labels": {"tier": "front"}},
        "spec": {"replicas": 5, "paused": None},
    }
    out = apply(pod_owner(), "manifest", body)
    assert out["spec"] == {"replicas": 5}
    assert out["status"] == {"readyReplicas": 2}
    assert out["metadata"]["uid"] == "u-1"
    assert out["metadata"]["labels"] == {"tier": "front"}


def test_a_patch_cannot_turn_the_object_into_another_one() -> None:
    for fmt, body in (
        ("json-patch", [{"op": "replace", "path": "/metadata/name", "value": "other"}]),
        ("strategic-merge", {"metadata": {"namespace": "elsewhere"}}),
        ("strategic-merge", {"kind": "StatefulSet"}),
        ("json-patch", [{"op": "replace", "path": "", "value": {"apiVersion": "v1", "spec": {}}}]),
    ):
        with pytest.raises(PatchError, match="cannot change"):
            apply(pod_owner(), fmt, body)


# ---------------------------------------------------------------- values KubePulse hides


def config_map() -> dict[str, Any]:
    raw = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "settings", "namespace": "shop"},
        "data": {"REGION": "eu-north-1", "MODE": "prod"},
    }
    reduced = reduce_object(raw)
    assert reduced is not None
    assert "data" not in reduced
    return reduced


def test_a_hidden_configmap_key_can_be_changed_but_not_tested() -> None:
    """KubePulse keeps the key names of a ConfigMap, never the values, so a patch on one key applies."""
    for fmt, body in (
        ("strategic-merge", {"data": {"REGION": "eu-west-1"}}),
        ("json-patch", [{"op": "replace", "path": "/data/REGION", "value": "eu-west-1"}]),
    ):
        out = apply(config_map(), fmt, body)
        assert out["data"] == {"MODE": "<redacted>", "REGION": "eu-west-1"}
        assert comparable(out) != comparable(config_map())
    with pytest.raises(CannotSimulateError, match="hides"):
        apply(config_map(), "json-patch", [{"op": "test", "path": "/data/REGION", "value": "eu-north-1"}])
    with pytest.raises(PatchError):
        apply(config_map(), "json-patch", [{"op": "remove", "path": "/data/NOPE"}])


def test_writing_the_stand_in_text_is_found_in_every_format() -> None:
    env = [{"name": "MODE", "value": "<redacted>"}]
    assert hidden_write({"format": "strategic-merge", "body": template({"env": env})}) == (
        "/spec/template/spec/env/0/value"
    )
    ops = [{"op": "add", "path": "/spec/x", "value": ["--password=<redacted>"]}]
    assert hidden_write({"format": "json-patch", "body": ops}) == "/spec/x/0"
    ops = [{"op": "test", "path": "/spec/x", "value": "<redacted>"}]
    assert hidden_write({"format": "json-patch", "body": ops}) == "/spec/x"
    assert hidden_write({"format": "json-patch", "body": [{"op": "remove", "path": "/spec/x"}]}) is None


# ---------------------------------------------------------------- finding and comparing objects


def test_the_target_is_found_by_group_kind_namespace_and_name() -> None:
    objects = {"crd.projectcalico.org/BGPPeer//peers": PEER, "apps/Deployment/shop/web": pod_owner()}
    peer = {"apiVersion": "projectcalico.org/v3", "kind": "BGPPeer", "namespace": None, "name": "peers"}
    assert target_key(objects, peer) == "crd.projectcalico.org/BGPPeer//peers"
    web = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
    assert target_key(objects, web) == "apps/Deployment/shop/web"
    assert target_key(objects, {**web, "namespace": "other"}) is None
    assert target_key(objects, {**web, "apiVersion": "v1"}) is None


def test_bookkeeping_and_status_do_not_count_as_a_change() -> None:
    obj = pod_owner()
    other = copy.deepcopy(obj)
    other["status"] = {"readyReplicas": 0}
    other["metadata"].update(resourceVersion="9", generation=4, managedFields=[{"manager": "x"}])
    other["metadata"]["annotations"] = {"kubectl.kubernetes.io/last-applied-configuration": "{}"}
    assert comparable(obj) == comparable(other)
    other["metadata"]["annotations"]["team"] = "shop"
    assert comparable(obj) != comparable(other)

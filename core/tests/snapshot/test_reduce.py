"""Privacy tests: every reduction rule of data-formats §1 ("Privacy and reduction rules")."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from kubepulse.snapshot.formats import LAST_APPLIED_ANNOTATION, REDACTED, object_key
from kubepulse.snapshot.reduce import flatten, reduce_last_applied, reduce_object, reduce_objects

from conftest import CANARIES, b64


def by_key(objs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {object_key(o): o for o in objs}


def test_reduction_does_not_mutate_input(raw_objects: list[dict[str, Any]]) -> None:
    before = copy.deepcopy(raw_objects)
    reduce_objects(raw_objects)
    assert raw_objects == before


def test_reduction_is_idempotent(raw_objects: list[dict[str, Any]]) -> None:
    once = reduce_objects(raw_objects).objects
    twice = reduce_objects(once)
    assert twice.objects == once
    assert twice.dropped == {}


# ---------------------------------------------------------------- never collected


def test_excluded_kinds_are_dropped(raw_objects: list[dict[str, Any]]) -> None:
    result = reduce_objects(raw_objects)
    kinds = {(o["apiVersion"], o["kind"]) for o in result.objects}
    for forbidden in [
        ("v1", "Secret"),
        ("v1", "Event"),
        ("events.k8s.io/v1", "Event"),
        ("coordination.k8s.io/v1", "Lease"),
        ("v1", "Endpoints"),
        ("discovery.k8s.io/v1", "EndpointSlice"),
        ("apps/v1", "ControllerRevision"),
        ("v1", "ComponentStatus"),
        ("metrics.k8s.io/v1beta1", "PodMetrics"),
    ]:
        assert forbidden not in kinds
    assert result.dropped == {
        "/ComponentStatus": 1,
        "/Endpoints": 1,
        "/Event": 1,
        "/Secret": 3,
        "apps/ControllerRevision": 1,
        "coordination.k8s.io/Lease": 1,
        "discovery.k8s.io/EndpointSlice": 1,
        "events.k8s.io/Event": 1,
        "metrics.k8s.io/PodMetrics": 1,
    }
    assert all("dropped" in w for w in result.warnings())


def test_no_secret_survives_in_any_form(raw_objects: list[dict[str, Any]]) -> None:
    text = json.dumps(reduce_objects(raw_objects).objects)
    for canary in (CANARIES[0], CANARIES[1], CANARIES[15], CANARIES[16]):
        assert canary not in text
        assert b64(canary) not in text
    assert '"Secret"' not in text


def test_secret_nested_in_list_is_dropped_and_siblings_kept() -> None:
    nested = {
        "apiVersion": "v1",
        "kind": "List",
        "items": [
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "a", "namespace": "x"}},
            {
                "apiVersion": "v1",
                "kind": "List",
                "items": [
                    {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "s", "namespace": "x"}},
                    {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "x"}},
                ],
            },
        ],
    }
    result = reduce_objects([nested])
    assert sorted(object_key(o) for o in result.objects) == ["/ConfigMap/x/a", "/Namespace//x"]
    assert result.dropped == {"/Secret": 1}


def test_typed_list_items_inherit_kind_and_are_excluded() -> None:
    raw_secret_list = {
        "apiVersion": "v1",
        "kind": "SecretList",
        "items": [{"metadata": {"name": "s", "namespace": "x"}, "data": {"k": "dg=="}}],
    }
    raw_pod_list = {
        "apiVersion": "v1",
        "kind": "PodList",
        "items": [{"metadata": {"name": "p", "namespace": "x"}}],
    }
    flat = list(flatten([raw_secret_list, raw_pod_list]))
    assert [(o["apiVersion"], o["kind"]) for o in flat] == [("v1", "Secret"), ("v1", "Pod")]
    result = reduce_objects([raw_secret_list, raw_pod_list])
    assert [object_key(o) for o in result.objects] == ["/Pod/x/p"]


def test_items_of_generic_list_without_kind_are_dropped_as_unidentified() -> None:
    result = reduce_objects([{"apiVersion": "v1", "kind": "List", "items": [{"metadata": {"name": "?"}}]}])
    assert result.objects == []
    assert result.dropped == {"unidentified": 1}


@pytest.mark.parametrize(
    "junk", [None, "text", 3, ["a"], {"kind": "Pod"}, {"apiVersion": "v1", "kind": "Pod"}]
)
def test_unkeyable_input_is_dropped(junk: Any) -> None:
    result = reduce_objects([junk])
    assert result.objects == []
    assert result.dropped == {"unidentified": 1}


def test_crd_kind_ending_in_list_with_spec_is_not_flattened() -> None:
    obj = {
        "apiVersion": "example.io/v1",
        "kind": "AllowList",
        "metadata": {"name": "a"},
        "spec": {"x": 1},
        "items": ["not", "objects"],
    }
    assert reduce_objects([obj]).objects == [obj]


# ---------------------------------------------------------------- ConfigMaps


def test_private_configmap_keeps_metadata_and_sorted_key_names(raw_objects: list[dict[str, Any]]) -> None:
    cm = by_key(reduce_objects(raw_objects).objects)["/ConfigMap/shop/app-settings"]
    assert "data" not in cm
    assert "binaryData" not in cm
    assert cm["kubepulseRedactedKeys"] == ["a.json", "b.properties", "blob.bin"]
    assert cm["metadata"] == {"name": "app-settings", "namespace": "shop"}
    assert CANARIES[7] not in json.dumps(cm)
    assert b64(CANARIES[8]) not in json.dumps(cm)


def test_binary_data_only_configmap_is_redacted() -> None:
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "bin", "namespace": "x"},
        "binaryData": {"z.bin": b64("payload"), "a.bin": b64("payload")},
    }
    reduced = reduce_object(cm)
    assert reduced is not None
    assert reduced == {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "bin", "namespace": "x"},
        "kubepulseRedactedKeys": ["a.bin", "z.bin"],
    }


def test_empty_configmap_gets_empty_redacted_keys() -> None:
    reduced = reduce_object(
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "e", "namespace": "x"}}
    )
    assert reduced is not None
    assert reduced["kubepulseRedactedKeys"] == []


def test_configmap_immutable_flag_is_kept() -> None:
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "i", "namespace": "x"},
        "immutable": True,
    }
    reduced = reduce_object(cm)
    assert reduced is not None
    assert reduced["immutable"] is True


@pytest.mark.parametrize(
    "key",
    [
        "/ConfigMap/kube-system/kube-proxy",
        "/ConfigMap/kube-system/kubelet-config-1.23",
        "/ConfigMap/kube-system/calico-config",
    ],
)
def test_allowlisted_configmaps_keep_data(raw_objects: list[dict[str, Any]], key: str) -> None:
    cm = by_key(reduce_objects(raw_objects).objects)[key]
    assert cm["data"]
    assert "kubepulseRedactedKeys" not in cm


def test_cni_name_outside_cni_namespaces_is_redacted(raw_objects: list[dict[str, Any]]) -> None:
    cm = by_key(reduce_objects(raw_objects).objects)["/ConfigMap/shop/calico-config"]
    assert "data" not in cm
    assert cm["kubepulseRedactedKeys"] == ["veth_mtu"]


def test_configmap_in_a_crd_group_is_not_treated_as_core_configmap() -> None:
    obj = {"apiVersion": "example.io/v1", "kind": "ConfigMap", "metadata": {"name": "c"}, "data": {"k": "v"}}
    reduced = reduce_object(obj)
    assert reduced is not None
    assert reduced["data"] == {"k": "v"}


# ---------------------------------------------------------------- env values


def test_env_values_redacted_in_all_pod_container_lists(raw_objects: list[dict[str, Any]]) -> None:
    pod = by_key(reduce_objects(raw_objects).objects)["/Pod/shop/web-1"]
    spec = pod["spec"]
    assert spec["containers"][0]["env"] == [
        {"name": "PLAIN", "value": REDACTED},
        {"name": "FROM_SECRET", "valueFrom": {"secretKeyRef": {"name": "db", "key": "password"}}},
    ]
    assert spec["initContainers"][0]["env"] == [{"name": "I", "value": REDACTED}]
    assert spec["ephemeralContainers"][0]["env"] == [{"name": "E", "value": REDACTED}]


def test_env_values_redacted_in_cronjob_template(raw_objects: list[dict[str, Any]]) -> None:
    cronjob = by_key(reduce_objects(raw_objects).objects)["batch/CronJob/shop/report"]
    container = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    assert container["env"] == [{"name": "K", "value": REDACTED}]
    assert CANARIES[3] not in json.dumps(cronjob)


def test_env_values_redacted_in_crd_pod_template(raw_objects: list[dict[str, Any]]) -> None:
    rollout = by_key(reduce_objects(raw_objects).objects)["argoproj.io/Rollout/shop/canary"]
    assert rollout["spec"]["template"]["spec"]["containers"][0]["env"] == [{"name": "C", "value": REDACTED}]


def test_env_values_redacted_in_step_style_crd() -> None:
    task = {
        "apiVersion": "tekton.dev/v1",
        "kind": "Task",
        "metadata": {"name": "t", "namespace": "ci"},
        "spec": {"steps": [{"name": "s", "image": "x", "env": [{"name": "TOKEN", "value": "abc"}]}]},
    }
    reduced = reduce_object(task)
    assert reduced is not None
    assert reduced["spec"]["steps"][0]["env"] == [{"name": "TOKEN", "value": REDACTED}]


def test_empty_env_value_is_redacted_too() -> None:
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "p", "namespace": "x"},
        "spec": {"containers": [{"name": "c", "env": [{"name": "A", "value": ""}, {"name": "B"}]}]},
    }
    reduced = reduce_object(pod)
    assert reduced is not None
    assert reduced["spec"]["containers"][0]["env"] == [{"name": "A", "value": REDACTED}, {"name": "B"}]


def test_crd_openapi_schema_with_env_property_is_untouched() -> None:
    crd = {
        "apiVersion": "apiextensions.k8s.io/v1",
        "kind": "CustomResourceDefinition",
        "metadata": {"name": "things.example.io"},
        "spec": {
            "versions": [
                {
                    "name": "v1",
                    "schema": {
                        "openAPIV3Schema": {
                            "properties": {
                                "containers": {"type": "array"},
                                "env": {"type": "array", "items": {}},
                            }
                        }
                    },
                }
            ]
        },
    }
    assert reduce_object(crd) == crd


# ---------------------------------------------------------------- managedFields and last-applied


def test_managed_fields_reduced_to_four_keys(raw_objects: list[dict[str, Any]]) -> None:
    pod = by_key(reduce_objects(raw_objects).objects)["/Pod/shop/web-1"]
    assert pod["metadata"]["managedFields"] == [
        {
            "manager": "kubectl-client-side-apply",
            "operation": "Update",
            "apiVersion": "v1",
            "time": "2026-12-11T10:00:00Z",
        }
    ]
    assert CANARIES[10] not in json.dumps(pod)


def test_managed_fields_missing_keys_and_junk() -> None:
    obj = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "p",
            "namespace": "x",
            "managedFields": [{"manager": "m", "fieldsV1": {"f:x": {}}, "subresource": "status"}, "junk"],
        },
    }
    reduced = reduce_object(obj)
    assert reduced is not None
    assert reduced["metadata"]["managedFields"] == [{"manager": "m"}]

    obj["metadata"]["managedFields"] = "not-a-list"
    reduced = reduce_object(obj)
    assert reduced is not None
    assert "managedFields" not in reduced["metadata"]


def test_last_applied_reduced_to_api_version_and_kind(raw_objects: list[dict[str, Any]]) -> None:
    objs = by_key(reduce_objects(raw_objects).objects)
    pod_annotations = objs["/Pod/shop/web-1"]["metadata"]["annotations"]
    assert pod_annotations[LAST_APPLIED_ANNOTATION] == '{"apiVersion":"v1","kind":"Pod"}'
    assert pod_annotations["team"] == "shop"
    peer = objs["crd.projectcalico.org/BGPPeer//peer-with-route-reflectors"]
    assert json.loads(peer["metadata"]["annotations"][LAST_APPLIED_ANNOTATION]) == {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "BGPPeer",
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            '{"apiVersion":"extensions/v1beta1","kind":"Ingress","spec":{"x":1}}',
            ["extensions/v1beta1", "Ingress"],
        ),
        ("not json", [None, None]),
        ('["a"]', [None, None]),
        ('{"apiVersion": 3, "kind": "Pod"}', [None, "Pod"]),
        (None, [None, None]),
    ],
)
def test_reduce_last_applied_edge_cases(value: object, expected: list[str | None]) -> None:
    reduced = json.loads(reduce_last_applied(value))
    assert [reduced["apiVersion"], reduced["kind"]] == expected
    assert set(reduced) == {"apiVersion", "kind"}


def test_last_applied_on_configmap_cannot_leak_data() -> None:
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "c",
            "namespace": "x",
            "annotations": {
                LAST_APPLIED_ANNOTATION: json.dumps(
                    {"apiVersion": "v1", "kind": "ConfigMap", "data": {"password": "hunter2-CANARY"}}
                )
            },
        },
        "data": {"password": "hunter2-CANARY"},
    }
    reduced = reduce_object(cm)
    assert "hunter2-CANARY" not in json.dumps(reduced)

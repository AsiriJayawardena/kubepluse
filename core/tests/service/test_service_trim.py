"""Large-cluster trimming (data-formats §1, "Large-cluster mode (core's cache)"; `service/trim.py`).

- the trimmed fields go, everything else stays, the input is never changed, trimming is idempotent;
- managedFields of objects the journal never records keep one {manager, apiVersion} per pair;
- the CNI bookkeeping kinds become metadata, and a PartialObjectMetadata gets its resource's kind;
- no KB entry reads a trimmed field, and the analyzer sees no difference: `tests/kb/test_kb_large_cluster.py`
  (so that a KB change runs them).
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kubepulse.service.trim import (
    CONTAINER_STATUS_TRIMMED,
    METADATA_ONLY_KINDS,
    metadata_form,
    partial_to_resource,
    slim_managed_fields,
    trim_object,
)
from kubepulse.snapshot.reduce import reduce_object
from kubepulse.snapshot.synthetic import ClusterShape, node, pod, replicaset

SHAPE = ClusterShape(nodes=6, pods=40, namespaces=3, pods_per_deployment=4)


def reduced(obj: dict[str, Any]) -> dict[str, Any]:
    out = reduce_object(obj)
    assert out is not None
    return out


# ---------------------------------------------------------------- the rules


def test_a_node_loses_its_image_and_volume_lists_and_keeps_the_rest() -> None:
    original = reduced(node(3, SHAPE))
    before = copy.deepcopy(original)
    trimmed = trim_object(original)
    assert original == before  # pure
    status = trimmed["status"]
    for field in ("images", "volumesAttached", "volumesInUse"):
        assert field in original["status"]
        assert field not in status
    for field in ("conditions", "nodeInfo", "addresses", "allocatable", "capacity", "runtimeHandlers"):
        assert status[field] == original["status"][field]
    assert trimmed["metadata"] == original["metadata"]  # a Node is recorded by the journal
    assert trimmed["spec"] is original["spec"]  # unchanged parts are shared, not copied
    assert trim_object(trimmed) is trimmed  # idempotent


def test_a_pod_keeps_what_incidents_and_checks_read() -> None:
    original = reduced(pod(5, SHAPE))
    trimmed = trim_object(original)
    status = trimmed["status"]
    assert "hostIPs" not in status
    assert "podIPs" not in status
    assert status["hostIP"] == original["status"]["hostIP"]
    assert status["podIP"] == original["status"]["podIP"]
    for entry, full in zip(status["containerStatuses"], original["status"]["containerStatuses"], strict=True):
        for field in CONTAINER_STATUS_TRIMMED:
            assert field not in entry
        assert {"allocatedResources", "resources", "user", "volumeMounts", "imageID", "containerID"} <= set(
            full
        )
        for field in ("name", "image", "ready", "restartCount", "started", "state", "lastState"):
            assert entry[field] == full[field]
    assert status["conditions"] == original["status"]["conditions"]
    assert trimmed["spec"] is original["spec"]
    assert trim_object(trimmed) is trimmed


def test_managed_fields_of_objects_the_journal_skips_keep_one_entry_per_manager_and_version() -> None:
    obj = reduced(pod(1, SHAPE))  # controlled by its ReplicaSet
    obj["metadata"]["managedFields"] = [
        {"manager": "kube-controller-manager", "operation": "Update", "apiVersion": "v1", "time": "t1"},
        {"manager": "kubelet", "operation": "Update", "apiVersion": "v1", "time": "t2"},
        {"manager": "kube-controller-manager", "operation": "Update", "apiVersion": "v1", "time": "t3"},
        {"manager": "old-tool", "operation": "Apply", "apiVersion": "v1beta1", "time": "t0"},
    ]
    trimmed = trim_object(obj)
    assert trimmed["metadata"]["managedFields"] == [
        {"manager": "kube-controller-manager", "apiVersion": "v1"},
        {"manager": "kubelet", "apiVersion": "v1"},
        {"manager": "old-tool", "apiVersion": "v1beta1"},
    ]
    assert obj["metadata"]["managedFields"][0]["time"] == "t1"  # the input is unchanged
    bare = reduced(pod(2, SHAPE))
    del bare["metadata"]["ownerReferences"]  # a bare pod: the journal records it, keep everything
    assert trim_object(bare)["metadata"] == bare["metadata"]


def test_slim_managed_fields_keeps_present_keys_only_and_never_merges_unhashable_values() -> None:
    entries: list[Any] = [
        {"apiVersion": "v1"},
        {"apiVersion": "v1"},
        "junk",
        {"manager": ["x"], "apiVersion": "v1"},
    ]
    assert slim_managed_fields(entries) == [{"apiVersion": "v1"}, {"manager": ["x"], "apiVersion": "v1"}]


@pytest.mark.parametrize(("group", "kind"), sorted(METADATA_ONLY_KINDS))
def test_cni_bookkeeping_kinds_become_metadata(group: str, kind: str) -> None:
    obj = {
        "apiVersion": f"{group}/v1",
        "kind": kind,
        "metadata": {
            "name": "x",
            "managedFields": [
                {"manager": "calico", "operation": "Update", "apiVersion": f"{group}/v1", "time": "t"}
            ],
        },
        "spec": {"handleID": "k8s-pod-network.abc", "block": "10.0.0.0/26"},
        "status": {"allocations": [1, 2, 3]},
    }
    trimmed = trim_object(obj)
    assert trimmed == {
        "apiVersion": f"{group}/v1",
        "kind": kind,
        "metadata": {"name": "x", "managedFields": [{"manager": "calico", "apiVersion": f"{group}/v1"}]},
    }
    assert trim_object(trimmed) is trimmed
    assert metadata_form(trimmed) == trimmed


def test_a_partial_object_takes_its_resources_kind_and_a_full_object_is_left_alone() -> None:
    partial = {"kind": "PartialObjectMetadata", "apiVersion": "meta.k8s.io/v1", "metadata": {"name": "h"}}
    assert partial_to_resource(partial, "IPAMHandle", "crd.projectcalico.org/v1") == {
        "kind": "IPAMHandle",
        "apiVersion": "crd.projectcalico.org/v1",
        "metadata": {"name": "h"},
    }
    assert partial_to_resource({"metadata": {"name": "h"}}, "IPAMHandle", "crd.projectcalico.org/v1")[
        "kind"
    ] == ("IPAMHandle")
    full = {
        "kind": "IPAMHandle",
        "apiVersion": "crd.projectcalico.org/v1",
        "metadata": {"name": "h"},
        "spec": {},
    }
    assert partial_to_resource(full, "IPAMHandle", "crd.projectcalico.org/v1") is full


def test_other_kinds_are_not_trimmed() -> None:
    for obj in (reduced(replicaset(0, 1, SHAPE)),):
        trimmed = trim_object(obj)
        assert trimmed["spec"] is obj["spec"]
        assert trimmed["status"] is obj["status"]
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "s"},
        "spec": {"clusterIP": "1.2.3.4"},
    }
    assert trim_object(service) is service

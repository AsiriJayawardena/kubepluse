"""Rollbacks computed from change records (data-formats §9, "Rollback"), never written by a model."""

from __future__ import annotations

import copy
from typing import Any

from incidentfixtures import (
    CM_CANARY,
    REGISTRY,
    configmap,
    deployment,
    image_change,
    mf,
    node,
    record,
    reduced,
    ts,
)
from kubepulse.incidents import compute_rollback


def test_image_change_rolls_back_to_the_previous_image() -> None:
    change, _ = image_change("v2")
    rollback = compute_rollback(change)  # no current object: the group's stable version
    assert rollback.possible
    assert rollback.patch is not None
    assert rollback.patch["format"] == "json-patch"
    assert rollback.patch["target"]["apiVersion"] == "apps/v1"
    assert rollback.steps == (
        f"/spec/template/spec/containers/0/image: {REGISTRY}/s14-web:v2 -> {REGISTRY}/s14-web:v1",
    )
    assert rollback.description.startswith(f"Roll back Deployment s14/s14-web to before change {change.id}: ")
    assert (
        rollback.undo
        == f"Re-apply change {change.id} (image web: {REGISTRY}/s14-web:v1 → {REGISTRY}/s14-web:v2)"
    )
    # The same from a stored §8 document.
    assert compute_rollback(change.document()) == rollback


def test_no_rollback_once_the_object_moved_on() -> None:
    change, new = image_change("v2")
    moved = copy.deepcopy(new)
    moved["spec"]["template"]["spec"]["containers"][0]["image"] = f"{REGISTRY}/s14-web:v4"
    rollback = compute_rollback(change, current=reduced(moved))
    assert not rollback.possible
    assert rollback.reason == "/spec/template/spec/containers/0/image no longer holds the recorded value"
    newer = copy.deepcopy(new)
    newer["metadata"]["generation"] = 3
    rollback = compute_rollback(change, current=reduced(newer))
    assert not rollback.possible
    assert rollback.reason == "the object changed since (generation 2 -> 3)"
    assert compute_rollback(change, current=reduced(new)).possible


def test_creates_and_deletes_are_not_rolled_back() -> None:
    created = record("create", None, deployment())
    rollback = compute_rollback(created)
    assert (rollback.possible, rollback.reason) == (
        False,
        "the change created the object; undoing it would delete it",
    )
    deleted = record("delete", deployment(), None)
    rollback = compute_rollback(deleted)
    assert not rollback.possible
    assert rollback.reason == "the change deleted the object; re-creating it is not a patch"
    assert rollback.description.startswith("No rollback: ")


def test_a_hidden_configmap_value_cannot_be_rolled_back_and_says_which_key() -> None:
    old = configmap("app-config", {"app.yaml": f"token: {CM_CANARY}"})
    new = configmap("app-config", {"app.yaml": f"token: {CM_CANARY}-2"})
    new["metadata"]["resourceVersion"] = "11"
    change = record("update", old, new)
    assert change.redacted
    rollback = compute_rollback(change)
    assert not rollback.possible
    assert rollback.reason is not None
    assert "app.yaml" in rollback.reason
    assert CM_CANARY not in str(rollback.to_dict())


def test_annotation_values_stay_as_they_are() -> None:
    old = deployment()
    old["metadata"]["annotations"] = {"example.com/owner": "team-a"}
    only_annotation = copy.deepcopy(old)
    only_annotation["metadata"]["annotations"] = {"example.com/owner": "team-b"}
    only_annotation["metadata"]["resourceVersion"] = "105"
    change = record("update", old, only_annotation)
    assert not change.redacted
    rollback = compute_rollback(change)
    assert not rollback.possible
    assert rollback.reason is not None
    assert rollback.reason.startswith("nothing to roll back: annotation example.com/owner changed")
    both = copy.deepcopy(only_annotation)
    both["spec"]["template"]["spec"]["containers"][0]["image"] = f"{REGISTRY}/s14-web:v2"
    both["metadata"]["generation"] = 2
    rollback = compute_rollback(record("update", old, both))
    assert rollback.possible
    assert rollback.notes == (
        "annotation example.com/owner changed; annotation values are never kept, so it stays as it is",
    )
    assert rollback.patch is not None
    assert all("annotations" not in op["path"] for op in rollback.patch["body"])


def test_node_label_and_kubelet_version() -> None:
    before = node("worker-1", labels={"kubernetes.io/hostname": "worker-1"})
    after = node(
        "worker-1",
        rv="51",
        labels={"kubernetes.io/hostname": "worker-1", "node-role.kubernetes.io/worker": ""},
        managed=[mf("kubectl-label", ts(0), api_version="v1")],
    )
    rollback = compute_rollback(record("update", before, after), current=reduced(after))
    assert rollback.possible
    assert rollback.patch is not None
    assert rollback.patch["target"] == {
        "apiVersion": "v1",
        "kind": "Node",
        "namespace": None,
        "name": "worker-1",
    }
    assert rollback.patch["body"] == [
        {"op": "test", "path": "/metadata/labels/node-role.kubernetes.io~1worker", "value": ""},
        {"op": "remove", "path": "/metadata/labels/node-role.kubernetes.io~1worker"},
    ]
    upgraded = copy.deepcopy(before)
    upgraded["status"]["nodeInfo"]["kubeletVersion"] = "v1.32.0"
    upgraded["metadata"]["resourceVersion"] = "52"
    rollback = compute_rollback(record("update", before, upgraded))
    assert not rollback.possible
    assert rollback.reason is not None
    assert "no patch changes it" in rollback.reason


def test_an_unknown_group_needs_the_current_object_or_a_version() -> None:
    doc = {
        "id": "c_0000000000000001",
        "ts": ts(0),
        "object": "crd.projectcalico.org/BGPPeer//peer-rr",
        "op": "update",
        "generation": {"before": 1, "after": 2},
        "diff": {
            "format": "json-patch",
            "ops": [
                {
                    "op": "replace",
                    "path": "/spec/peerSelector",
                    "value": "route-reflector == 'true'",
                    "before": "has(node-role.kubernetes.io/master)",
                }
            ],
            "redacted": False,
        },
        "summary": ["changed: spec.peerSelector"],
    }
    rollback = compute_rollback(doc)
    assert not rollback.possible
    assert (
        rollback.reason
        == "the API version of group crd.projectcalico.org is unknown; pass the current object"
    )
    rollback = compute_rollback(doc, api_version="crd.projectcalico.org/v1")
    assert rollback.possible
    assert rollback.patch is not None
    assert rollback.patch["target"]["namespace"] is None
    assert rollback.patch["body"][1] == {
        "op": "replace",
        "path": "/spec/peerSelector",
        "value": "has(node-role.kubernetes.io/master)",
    }


def _cronjob(
    template_metadata: dict[str, Any] | None, *, generation: int = 1, rv: str = "10"
) -> dict[str, Any]:
    template: dict[str, Any] = {
        "spec": {
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [{"name": "job", "image": "registry.example/job:v1"}],
                }
            }
        }
    }
    if template_metadata is not None:
        template["metadata"] = template_metadata
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {
            "name": "nightly",
            "namespace": "ops",
            "uid": "uid-cronjob-nightly",
            "resourceVersion": rv,
            "generation": generation,
            "managedFields": [mf("kubectl-client-side-apply", ts(-3600), api_version="batch/v1")],
        },
        "spec": {"schedule": "0 2 * * *", "jobTemplate": template},
    }


def test_a_map_of_annotations_removed_whole_is_not_rolled_back_with_stand_ins() -> None:
    """Review m4: the journal renders the removed annotation values as "<redacted>" without marking
    the record redacted; reversing the `remove` would write the stand-in back, and dry-run passes."""
    old = _cronjob({"annotations": {"example.com/team": "payments-oncall"}})
    new = _cronjob(None, generation=2, rv="11")
    new["metadata"]["managedFields"] = [
        mf("kubectl-client-side-apply", ts(-3600), api_version="batch/v1"),
        mf("kubectl-edit", ts(0), api_version="batch/v1"),
    ]
    change = record("update", old, new)
    diff = change.document()["diff"]
    assert diff["redacted"] is False  # the shape the review found
    assert diff["ops"] == [
        {
            "op": "remove",
            "path": "/spec/jobTemplate/metadata",
            "before": {"annotations": {"example.com/team": "<redacted>"}},
        }
    ]
    assert "payments-oncall" not in str(diff)
    rollback = compute_rollback(change, current=reduced(new))
    assert not rollback.possible
    assert rollback.patch is None
    assert rollback.reason == (
        "the recorded value at /spec/jobTemplate/metadata holds hidden values (shown as <redacted>); "
        "KubePulse never keeps them, so it can't restore them"
    )


def test_any_op_holding_a_stand_in_deep_inside_is_refused() -> None:
    """A stand-in nested in a list inside `value` (or `before`) refuses the whole rollback."""
    doc: dict[str, Any] = {
        "id": "c_00000000000000a1",
        "object": "apps/Deployment/s14/s14-web",
        "op": "update",
        "generation": {"before": 1, "after": 2},
        "diff": {
            "format": "json-patch",
            "ops": [
                {"op": "replace", "path": "/spec/replicas", "value": 3, "before": 2},
                {
                    "op": "replace",
                    "path": "/spec/template/spec/containers/0/args",
                    "value": ["--mode", {"nested": ["<redacted>"]}],
                    "before": ["--mode", "fast"],
                },
            ],
            "redacted": False,
        },
    }
    rollback = compute_rollback(doc)
    assert not rollback.possible
    assert rollback.reason is not None
    assert "/spec/template/spec/containers/0/args" in rollback.reason
    # Without the stand-in, the same record rolls back.
    doc["diff"]["ops"][1]["value"] = ["--mode", "slow"]
    assert compute_rollback(doc).possible

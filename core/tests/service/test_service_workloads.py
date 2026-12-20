"""Workload fields from cached objects (`service/workloads.py`; api.md "Workloads").

Table tests for `status` (first match wins), replicas per kind, Job and CronJob counters, images,
the pods' controller chains (with and without the ReplicaSet cached), and condition messages
scrubbed like Event notes.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kubepulse.service.workloads import (
    conditions_of,
    images_of,
    is_top_level,
    job_of,
    pod_chain,
    replicas_of,
    status_of,
    tally_pods,
    workload_key,
)

PASSWORD_CANARY = "CANARY-condition-password-5e6f"  # noqa: S105 - a canary, not a credential


def deploy(**status: Any) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "generation": 2},
        "spec": {
            "replicas": 3,
            "template": {
                "spec": {
                    "containers": [
                        {"name": "web", "image": "reg/web:2"},
                        {"name": "proxy", "image": "reg/p:1"},
                    ],
                    "initContainers": [{"name": "migrate", "image": "reg/m:1"}],
                }
            },
        },
        "status": {
            "observedGeneration": 2,
            "replicas": 3,
            "readyReplicas": 3,
            "availableReplicas": 3,
            "updatedReplicas": 3,
            **status,
        },
    }
    return obj


def with_(obj: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    out = copy.deepcopy(obj)
    node = out
    parts = path.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    return out


DEADLINE = [{"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"}]


@pytest.mark.parametrize(
    ("obj", "expected"),
    [
        (deploy(), "available"),
        (with_(deploy(), "spec.paused", True), "suspended"),
        (deploy(conditions=DEADLINE), "failed"),
        (with_(deploy(), "spec.replicas", 0), "scaled_down"),
        (with_(deploy(), "status", {}), "unknown"),
        (deploy(observedGeneration=1), "progressing"),
        (deploy(updatedReplicas=1), "progressing"),
        (deploy(availableReplicas=2), "degraded"),
        ({"apiVersion": "batch/v1", "kind": "CronJob", "spec": {"schedule": "0 * * * *"}}, "scheduled"),
        ({"apiVersion": "batch/v1", "kind": "CronJob", "spec": {"suspend": True}}, "suspended"),
        (
            {
                "apiVersion": "batch/v1",
                "kind": "Job",
                "status": {"conditions": [{"type": "Complete", "status": "True"}]},
            },
            "complete",
        ),
        (
            {
                "apiVersion": "batch/v1",
                "kind": "Job",
                "status": {"conditions": [{"type": "Failed", "status": "True"}]},
            },
            "failed",
        ),
        ({"apiVersion": "batch/v1", "kind": "Job", "status": {"active": 2}}, "progressing"),
        ({"apiVersion": "batch/v1", "kind": "Job", "status": {}}, "unknown"),
        ({"apiVersion": "batch/v1", "kind": "Job", "spec": {"suspend": True}}, "suspended"),
        (
            {
                "apiVersion": "apps/v1",
                "kind": "DaemonSet",
                "status": {"desiredNumberScheduled": 3, "numberAvailable": 3, "updatedNumberScheduled": 2},
            },
            "progressing",
        ),
        (
            {
                "apiVersion": "apps/v1",
                "kind": "ReplicaSet",
                "spec": {"replicas": 2},
                "status": {"availableReplicas": 1},
            },
            "degraded",
        ),
    ],
)
def test_status_first_match_wins(obj: dict[str, Any], expected: str) -> None:
    assert status_of(obj) == expected


def test_replicas_per_kind() -> None:
    assert replicas_of(deploy()) == {"desired": 3, "ready": 3, "available": 3, "updated": 3}
    assert replicas_of({"kind": "ReplicaSet", "spec": {}, "status": {"readyReplicas": 1}}) == {
        "desired": 1,
        "ready": 1,
        "available": 0,
        "updated": None,
    }
    # A StatefulSet without availableReplicas reports its ready count there.
    assert replicas_of({"kind": "StatefulSet", "spec": {"replicas": 2}, "status": {"readyReplicas": 2}}) == {
        "desired": 2,
        "ready": 2,
        "available": 2,
        "updated": 0,
    }
    daemonset = {
        "kind": "DaemonSet",
        "status": {
            "desiredNumberScheduled": 4,
            "numberReady": 3,
            "numberAvailable": 3,
            "updatedNumberScheduled": 4,
        },
    }
    assert replicas_of(daemonset) == {"desired": 4, "ready": 3, "available": 3, "updated": 4}
    assert replicas_of({"kind": "Job"}) is None


def test_job_and_cronjob_counters() -> None:
    job = {"kind": "Job", "spec": {"completions": 5}, "status": {"active": 1, "succeeded": 3, "failed": 1}}
    assert job_of(job) == {
        "active": 1,
        "succeeded": 3,
        "failed": 1,
        "completions": 5,
        "schedule": None,
        "last_schedule_time": None,
        "last_successful_time": None,
    }
    cron = {
        "kind": "CronJob",
        "spec": {"schedule": "*/5 * * * *"},
        "status": {"active": [{"name": "a"}], "lastScheduleTime": "2026-12-20T10:00:00Z"},
    }
    assert job_of(cron) == {
        "active": 1,
        "succeeded": None,
        "failed": None,
        "completions": None,
        "schedule": "*/5 * * * *",
        "last_schedule_time": "2026-12-20T10:00:00Z",
        "last_successful_time": None,
    }
    assert job_of(deploy()) is None


def test_images_list_containers_then_init_containers() -> None:
    assert images_of(deploy()) == [
        {"container": "web", "image": "reg/web:2", "init": False},
        {"container": "proxy", "image": "reg/p:1", "init": False},
        {"container": "migrate", "image": "reg/m:1", "init": True},
    ]
    cron = {
        "kind": "CronJob",
        "spec": {
            "jobTemplate": {"spec": {"template": {"spec": {"containers": [{"name": "c", "image": "i"}]}}}}
        },
    }
    assert images_of(cron) == [{"container": "c", "image": "i", "init": False}]


def test_condition_messages_are_scrubbed_and_cut() -> None:
    obj = deploy(
        conditions=[
            {
                "type": "Available",
                "status": "False",
                "reason": "MinimumReplicasUnavailable",
                "message": f"pull failed: DB_PASSWORD={PASSWORD_CANARY} " + "x" * 2000,
                "lastTransitionTime": "2026-12-20T10:00:00Z",
            }
        ]
    )
    [condition] = conditions_of(obj)
    assert PASSWORD_CANARY not in str(condition)
    assert len(condition["message"]) <= 1024
    assert (condition["type"], condition["reason"]) == ("Available", "MinimumReplicasUnavailable")


def owned(kind: str, name: str, owner_kind: str, owner: str, api: str = "apps/v1") -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1" if kind != "Job" else "batch/v1",
        "kind": kind,
        "metadata": {
            "name": name,
            "namespace": "shop",
            "ownerReferences": [{"apiVersion": api, "kind": owner_kind, "name": owner, "controller": True}],
        },
    }


def pod(
    name: str, owner_kind: str, owner: str, *, ready: bool = True, restarts: int = 0, api: str = "apps/v1"
) -> dict[str, Any]:
    obj = owned("Pod", name, owner_kind, owner, api)
    obj["apiVersion"] = "v1"
    obj["metadata"]["labels"] = {"pod-template-hash": "6c8d9f7b5"}
    obj["spec"] = {"nodeName": "worker-1"}
    obj["status"] = {
        "phase": "Running",
        "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
        "containerStatuses": [{"name": "web", "restartCount": restarts, "state": {"running": {}}}],
        "initContainerStatuses": [{"name": "migrate", "restartCount": 1}],
    }
    return obj


def test_pods_count_for_every_controller_in_their_chain() -> None:
    rs = owned("ReplicaSet", "web-6c8d9f7b5", "Deployment", "web")
    cache = {"apps/ReplicaSet/shop/web-6c8d9f7b5": rs}
    pods = [
        pod("web-6c8d9f7b5-a", "ReplicaSet", "web-6c8d9f7b5", restarts=2),
        pod("web-6c8d9f7b5-b", "ReplicaSet", "web-6c8d9f7b5", ready=False, restarts=5),
        pod("loose", "ReplicaSet", "other-1", api="apps/v1"),
    ]
    assert pod_chain(pods[0], cache.get) == ["apps/ReplicaSet/shop/web-6c8d9f7b5", "apps/Deployment/shop/web"]
    tallies = tally_pods(pods, cache.get, details_for="apps/Deployment/shop/web")
    deployment = tallies["apps/Deployment/shop/web"]
    assert deployment.counts() == {"total": 2, "ready": 1, "restarts": 9}  # 2 + 5 + one init restart each
    assert tallies["apps/ReplicaSet/shop/web-6c8d9f7b5"].counts() == deployment.counts()
    assert [p["name"] for p in deployment.pods] == ["web-6c8d9f7b5-a", "web-6c8d9f7b5-b"]
    assert tallies["apps/ReplicaSet/shop/web-6c8d9f7b5"].pods == []  # details for one workload only


def test_without_the_replicaset_cached_the_hash_names_the_deployment() -> None:
    chain = pod_chain(pod("web-6c8d9f7b5-a", "ReplicaSet", "web-6c8d9f7b5"), lambda key: None)
    assert chain == ["apps/ReplicaSet/shop/web-6c8d9f7b5", "apps/Deployment/shop/web"]
    assert pod_chain({"metadata": {"name": "bare", "namespace": "shop"}}, lambda key: None) == []


def test_top_level_leaves_out_controlled_replicasets_and_jobs() -> None:
    assert is_top_level(deploy())
    assert not is_top_level(owned("ReplicaSet", "web-1", "Deployment", "web"))
    assert not is_top_level(owned("Job", "nightly-1", "CronJob", "nightly", api="batch/v1"))
    assert is_top_level(owned("ReplicaSet", "r-1", "Rollout", "r", api="argoproj.io/v1alpha1"))
    assert workload_key("shop", "CronJob", "nightly") == "batch/CronJob/shop/nightly"

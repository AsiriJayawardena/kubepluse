"""`GET /api/v1/workloads` and `/workloads/{ns}/{kind}/{name}` (api.md "Workloads").

The cache holds an S14-style Deployment with its ReplicaSet and pods (one crash-looping), a CronJob
with a Job and its pod, a degraded StatefulSet, a DaemonSet and a bare ReplicaSet; the store holds a
finding and an open incident about the Deployment. Covered: top-level listing, order, filters and
cursor paging, the Workload fields, the detail (selector, scrubbed conditions, pod list), owned
workloads by the detail route, 400/404/422, no env value ever served, and the OpenAPI document.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from incidentcore import Replica
from incidentfixtures import ENV_CANARY, deployment, pod, ts
from kubepulse.api.app import openapi_document
from kubepulse.service.discovery import ApiResource

LW = frozenset({"list", "watch"})
EXTRA = (
    ApiResource("apps", "v1", "statefulsets", "StatefulSet", True, LW),
    ApiResource("batch", "v1", "jobs", "Job", True, LW),
    ApiResource("batch", "v1", "cronjobs", "CronJob", True, LW),
)
DEPLOY = "apps/Deployment/s14/s14-web"
RS = "s14-web-6c8d9f7b5"
CONDITION_CANARY = "CANARY-workload-condition-token-8a8a"


def owned(
    api: str, kind: str, name: str, owner_api: str, owner_kind: str, owner: str, **extra: Any
) -> dict[str, Any]:
    return {
        "apiVersion": api,
        "kind": kind,
        "metadata": {
            "name": name,
            "namespace": "s14",
            "ownerReferences": [
                {"apiVersion": owner_api, "kind": owner_kind, "name": owner, "controller": True}
            ],
        },
        **extra,
    }


def cluster() -> dict[str, list[dict[str, Any]]]:
    web = deployment(replicas=3, available=3)
    web["status"]["updatedReplicas"] = 3
    web["status"]["conditions"] = [
        {
            "type": "Available",
            "status": "True",
            "reason": "MinimumReplicasAvailable",
            "message": f"Deployment has minimum availability. api_token={CONDITION_CANARY}",
            "lastTransitionTime": ts(-600),
        }
    ]
    replicaset = owned(
        "apps/v1",
        "ReplicaSet",
        RS,
        "apps/v1",
        "Deployment",
        "s14-web",
        spec={"replicas": 3},
        status={"readyReplicas": 2, "availableReplicas": 2},
    )
    bare = {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {"name": "bare", "namespace": "s14"},
        "spec": {"replicas": 0},
        "status": {},
    }
    database = {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": "db", "namespace": "data", "generation": 1},
        "spec": {
            "replicas": 2,
            "template": {"spec": {"containers": [{"name": "pg", "image": "postgres:16"}]}},
        },
        "status": {"observedGeneration": 1, "readyReplicas": 1, "availableReplicas": 1, "updatedReplicas": 2},
    }
    agent = {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "agent", "namespace": "kube-system"},
        "spec": {"template": {"spec": {"containers": [{"name": "a", "image": "agent:1"}]}}},
        "status": {
            "desiredNumberScheduled": 2,
            "numberReady": 2,
            "numberAvailable": 2,
            "updatedNumberScheduled": 2,
        },
    }
    cron = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "nightly", "namespace": "s14"},
        "spec": {
            "schedule": "0 2 * * *",
            "jobTemplate": {
                "spec": {"template": {"spec": {"containers": [{"name": "job", "image": "tool:3"}]}}}
            },
        },
        "status": {"active": [{"name": "nightly-29001"}]},
    }
    job = owned(
        "batch/v1",
        "Job",
        "nightly-29001",
        "batch/v1",
        "CronJob",
        "nightly",
        spec={"completions": 1},
        status={"active": 1},
    )
    pods = [
        pod(f"{RS}-a", restarts=2),
        pod(f"{RS}-b", ready=False, restarts=5, waiting=("CrashLoopBackOff", "back-off 5m0s")),
        pod("nightly-29001-x", owner="nightly-29001", owner_kind="Job"),
    ]
    return {
        "deployments.apps": [web],
        "replicasets.apps": [replicaset, bare],
        "statefulsets.apps": [database],
        "daemonsets.apps": [agent],
        "cronjobs.batch": [cron],
        "jobs.batch": [job],
        "pods": pods,
    }


def feed(replica: Replica, objects: Mapping[str, list[dict[str, Any]]]) -> None:
    cache = replica.core.cache
    for resource in EXTRA:
        cache.register(resource)
    for name, items in objects.items():
        cache.replace(name, copy.deepcopy(items))


def open_incident() -> dict[str, Any]:
    return {
        "id": "i_0000000000000001",
        "entity": {"kind": "workload", "key": DEPLOY},
        "state": "open",
        "opened_at": ts(0),
        "resolved_at": None,
        "reopened_at": None,
        "last_signal_at": ts(0),
        "type": "crash_loop",
        "severity": "high",
        "likely_cause": "The container keeps exiting",
        "cause": {"rule": "crash_loop.exit", "change_id": None, "confidence": 0.6},
        "affected": {
            "pods": 1,
            "nodes": ["worker-1"],
            "pod_keys": [f"/Pod/s14/{RS}-b"],
            "workloads": [DEPLOY],
        },
        "during_rollout": None,
        "triggers": [{"kind": "reason", "ref": f"/Pod/s14/{RS}-b#web:CrashLoopBackOff", "ts": ts(-120)}],
        "linked_changes": [],
        "linked_findings": [],
        "analyses": [],
    }


def finding() -> dict[str, Any]:
    return {
        "id": "f_0000000000000001",
        "kb_id": "k8s-1.24-example",
        "phase": "pre-change",
        "category": None,
        "severity": "high",
        "confidence": None,
        "object": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "s14", "name": "s14-web"},
        "field": None,
        "evidence": {},
        "message": "m",
        "remediation_hint": None,
        "sources": [],
        "snapshot_id": None,
        "current_version": None,
        "target_version": None,
        "kb_version": None,
        "created_at": ts(0),
    }


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path)
    feed(r, cluster())
    r.store.save_incidents([open_incident()])
    r.store.record_run("ua-1", [finding()])
    yield r
    r.close()


@pytest.fixture
def client(replica: Replica) -> Iterator[TestClient]:
    with replica.client() as c:
        yield c


def keys(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [i["key"] for i in response.json()["items"]]


# ---------------------------------------------------------------- list


def test_the_list_holds_top_level_workloads_in_order(client: TestClient) -> None:
    response = client.get("/api/v1/workloads")
    assert keys(response) == [
        "apps/StatefulSet/data/db",
        "apps/DaemonSet/kube-system/agent",
        "batch/CronJob/s14/nightly",
        "apps/Deployment/s14/s14-web",
        "apps/ReplicaSet/s14/bare",
    ]
    assert ENV_CANARY not in response.text
    assert response.json()["next_cursor"] is None


def test_a_workload_has_replicas_status_images_pods_and_counts(client: TestClient) -> None:
    items = {i["key"]: i for i in client.get("/api/v1/workloads").json()["items"]}
    web = items[DEPLOY]
    assert web == {
        "key": DEPLOY,
        "api_version": "apps/v1",
        "kind": "Deployment",
        "namespace": "s14",
        "name": "s14-web",
        "created_at": None,
        "owner": None,
        "status": "available",
        "replicas": {"desired": 3, "ready": 3, "available": 3, "updated": 3},
        "job": None,
        "images": [{"container": "web", "image": "kind-registry:5000/s14-web:v1", "init": False}],
        "pods": {"total": 2, "ready": 1, "restarts": 7},
        "open_findings": 1,
        "open_incidents": 1,
    }
    assert items["apps/StatefulSet/data/db"]["status"] == "degraded"
    assert items["apps/ReplicaSet/s14/bare"]["status"] == "scaled_down"
    cron = items["batch/CronJob/s14/nightly"]
    assert (cron["status"], cron["replicas"], cron["pods"]["total"]) == ("scheduled", None, 1)
    assert cron["job"]["schedule"] == "0 2 * * *"
    assert cron["job"]["active"] == 1


def test_filters_by_namespace_and_kind(client: TestClient) -> None:
    assert keys(client.get("/api/v1/workloads?namespace=s14&kind=Deployment,CronJob")) == [
        "batch/CronJob/s14/nightly",
        DEPLOY,
    ]
    assert keys(client.get("/api/v1/workloads?kind=StatefulSet")) == ["apps/StatefulSet/data/db"]
    assert keys(client.get("/api/v1/workloads?namespace=nowhere")) == []
    bad = client.get("/api/v1/workloads?kind=Pod")
    assert bad.status_code == 400
    assert bad.json()["type"].endswith("/invalid-parameter")


def test_cursor_paging_walks_every_workload_once(client: TestClient) -> None:
    seen: list[str] = []
    cursor = None
    while True:
        url = "/api/v1/workloads?limit=2" + (f"&cursor={cursor}" if cursor else "")
        response = client.get(url)
        seen += keys(response)
        cursor = response.json()["next_cursor"]
        if cursor is None:
            break
    assert seen == keys(client.get("/api/v1/workloads"))
    assert client.get("/api/v1/workloads?cursor=not-a-cursor").status_code == 400


# ---------------------------------------------------------------- detail


def test_the_detail_adds_selector_scrubbed_conditions_and_pods(client: TestClient) -> None:
    response = client.get("/api/v1/workloads/s14/Deployment/s14-web")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["selector"] == {"app": "s14-web"}
    [condition] = body["conditions"]
    assert condition["type"] == "Available"
    assert condition["reason"] == "MinimumReplicasAvailable"
    assert CONDITION_CANARY not in response.text
    assert ENV_CANARY not in response.text
    assert body["pod_list"] == [
        {
            "name": f"{RS}-a",
            "node": "worker-1",
            "phase": "Running",
            "ready": True,
            "restarts": 2,
            "waiting_reason": None,
        },
        {
            "name": f"{RS}-b",
            "node": "worker-1",
            "phase": "Running",
            "ready": False,
            "restarts": 5,
            "waiting_reason": "CrashLoopBackOff",
        },
    ]
    assert (body["open_findings"], body["open_incidents"]) == (1, 1)


def test_owned_workloads_are_served_by_the_detail_route(client: TestClient) -> None:
    rs = client.get(f"/api/v1/workloads/s14/ReplicaSet/{RS}").json()
    assert rs["owner"] == {"kind": "Deployment", "name": "s14-web"}
    assert rs["pods"] == {"total": 2, "ready": 1, "restarts": 7}
    assert rs["replicas"]["updated"] is None
    job = client.get("/api/v1/workloads/s14/Job/nightly-29001").json()
    assert (job["owner"], job["status"], job["pods"]["total"]) == (
        {"kind": "CronJob", "name": "nightly"},
        "progressing",
        1,
    )


def test_unknown_workloads_answer_404_and_unknown_kinds_422(client: TestClient) -> None:
    missing = client.get("/api/v1/workloads/s14/Deployment/nope")
    assert missing.status_code == 404
    assert missing.json()["type"].endswith("/not-found")
    assert client.get("/api/v1/workloads/s14/Pod/x").status_code == 422


def test_the_pods_still_count_when_the_replicaset_is_not_cached(replica: Replica, client: TestClient) -> None:
    objects = cluster()
    objects["replicasets.apps"] = []
    feed(replica, objects)
    web = client.get("/api/v1/workloads/s14/Deployment/s14-web").json()
    assert web["pods"]["total"] == 2


def test_the_workload_routes_are_in_the_openapi_document() -> None:
    doc = openapi_document()
    assert "/api/v1/workloads" in doc["paths"]
    assert "/api/v1/workloads/{namespace}/{kind}/{name}" in doc["paths"]
    schemas = doc["components"]["schemas"]
    assert {"replicas", "status", "images", "pods", "open_findings", "open_incidents"} <= set(
        schemas["Workload"]["properties"]
    )
    assert {"selector", "conditions", "pod_list"} <= set(schemas["WorkloadDetail"]["properties"])
    assert "risk" not in schemas["Workload"]["properties"]  # not served until the data exists

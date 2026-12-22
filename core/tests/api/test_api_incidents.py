"""`/api/v1/incidents` and `/incidents/{id}`, the overview's incident counts and the timeline's
incident items (api.md "Incidents").

The store is seeded directly (the controller is covered in test_service_incidents.py); the cluster
cache holds the objects the rollback proposals are checked against. Covered: filters, cursor
pagination, 400/404/422, the detail's changes with rollbacks (possible, refused for a hidden value,
refused for an object that is gone, unchecked before the cache synced), missing changes, the
incident timeline, the overview counts, the timeline items and the OpenAPI document.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from incidentcore import Replica
from incidentfixtures import (
    CM_CANARY,
    ENV_CANARY,
    ENV_CANARY_2,
    REGISTRY,
    configmap,
    deployment,
    image_change,
    mf,
    node,
    record,
    ts,
)
from kubepulse.api.app import openapi_document

DEPLOY = "apps/Deployment/s14/s14-web"


def incident(
    n: int,
    *,
    kind: str = "workload",
    key: str = DEPLOY,
    state: str = "open",
    type_: str = "image_pull",
    severity: str = "medium",
    opened: float = 0,
    resolved: float | None = None,
    changes: tuple[str, ...] = (),
    trigger_change: str | None = None,
) -> dict[str, Any]:
    return {
        "id": f"i_{n:016x}",
        "entity": {"kind": kind, "key": key},
        "state": state,
        "opened_at": ts(opened),
        "resolved_at": ts(resolved) if resolved is not None else None,
        "reopened_at": None,
        "last_signal_at": ts(opened),
        "type": type_,
        "severity": severity,
        "likely_cause": "The image or tag doesn't exist",
        "cause": {"rule": "image_pull.not_found", "change_id": trigger_change, "confidence": 0.9},
        "affected": {
            "pods": 1,
            "nodes": ["worker-1"],
            "pod_keys": ["/Pod/s14/s14-web-x"],
            "workloads": [key],
        },
        "during_rollout": None,
        "triggers": [
            {"kind": "reason", "ref": "/Pod/s14/s14-web-x#web:ErrImagePull", "ts": ts(opened - 120)},
            {"kind": "reason", "ref": "/Pod/s14/s14-web-x#web:ImagePullBackOff", "ts": ts(opened - 105)},
        ],
        "linked_changes": list(changes),
        "linked_findings": [],
        "analyses": [],
    }


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path)
    yield r
    r.close()


@pytest.fixture
def client(replica: Replica) -> Iterator[TestClient]:
    with replica.client() as c:
        yield c


def seed(replica: Replica) -> dict[str, Any]:
    """Incidents 1-5 (newest: 4 and 5), an image change with its object in the cache, an env change
    (a hidden value: no rollback) and a change id the store no longer holds."""
    image, new_deployment = image_change("v2", at_s=-60)
    env_old = deployment(env=[{"name": "MODE", "value": ENV_CANARY}], rv="200")
    env_new = deployment(env=[{"name": "MODE", "value": ENV_CANARY_2}], generation=2, rv="201")
    env_new["metadata"]["managedFields"] = [
        mf("kubectl-client-side-apply", ts(-3600)),
        mf("kubectl-edit", ts(-30)),
    ]
    env = record("update", env_old, env_new)
    replica.changes([image, env])
    replica.objects(new_deployment, node("worker-1"), configmap("s14-config", {"k": CM_CANARY}))
    gone = "c_00000000000000ff"
    replica.store.save_incidents(
        [
            incident(
                1, opened=0, severity="critical", changes=(env.id, image.id, gone), trigger_change=image.id
            ),
            incident(2, opened=60, kind="node", key="/Node//worker-2", type_="node_down", severity="high"),
            incident(
                3, opened=120, kind="cluster", key="cluster", type_="network", state="resolved", resolved=900
            ),
            incident(4, opened=180, key="apps/Deployment/other/api", type_="crash_loop"),
            incident(5, opened=180, key="/Pod/s14/debug", type_="oom", severity="low"),
        ]
    )
    return {"image": image, "env": env, "gone": gone}


def ids(response: Any) -> list[int]:
    assert response.status_code == 200, response.text
    return [int(i["id"][2:], 16) for i in response.json()["items"]]


# ---------------------------------------------------------------- list


def test_list_newest_first_with_summaries_and_a_cursor(replica: Replica, client: TestClient) -> None:
    seed(replica)
    first = client.get("/api/v1/incidents", params={"limit": 2})
    assert ids(first) == [4, 5]
    body = first.json()
    assert "triggers" not in body["items"][0]
    assert body["items"][0]["trigger_count"] == 2
    second = client.get("/api/v1/incidents", params={"limit": 2, "cursor": body["next_cursor"]})
    assert ids(second) == [3, 2]
    third = client.get("/api/v1/incidents", params={"limit": 2, "cursor": second.json()["next_cursor"]})
    assert ids(third) == [1]
    assert third.json()["next_cursor"] is None


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"state": "open"}, [4, 5, 2, 1]),
        ({"state": "resolved"}, [3]),
        ({"state": "open,resolved"}, [4, 5, 3, 2, 1]),
        ({"state": "all"}, [4, 5, 3, 2, 1]),
        ({"type": "node_down,network"}, [3, 2]),
        ({"severity": "critical,low"}, [5, 1]),
        ({"namespace": "s14"}, [5, 1]),
        ({"namespace": ""}, [3, 2]),
        ({"entity_kind": "node"}, [2]),
        ({"entity": "/Node//worker-2"}, [2]),
        ({"entity": DEPLOY, "state": "open"}, [1]),
    ],
)
def test_list_filters(
    replica: Replica, client: TestClient, params: dict[str, str], expected: list[int]
) -> None:
    seed(replica)
    assert ids(client.get("/api/v1/incidents", params=params)) == expected


@pytest.mark.parametrize(
    "params",
    [
        {"state": "closed"},
        {"type": "bad_image"},
        {"severity": "info"},
        {"entity_kind": "pod"},
        {"cursor": "not-a-cursor"},
    ],
)
def test_bad_filters_answer_400_without_echoing_the_input(client: TestClient, params: dict[str, str]) -> None:
    response = client.get("/api/v1/incidents", params=params)
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    assert all(value not in response.text for value in params.values())


@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "501"}])
def test_a_bad_limit_answers_422(client: TestClient, params: dict[str, str]) -> None:
    assert client.get("/api/v1/incidents", params=params).status_code == 422


def test_planned_maintenance_is_served_and_filtered(replica: Replica, client: TestClient) -> None:
    """data-formats §9 "Planned maintenance": `during_maintenance` and `maintenance` on every incident,
    and `maintenance=true|false` on the list (anything else is a 400 that does not echo the input)."""
    seed(replica)
    maintenance = {
        "node": "worker-2",
        "change_id": "c_00000000000000c1",
        "manager": "kubectl-cordon",
        "since": ts(-30),
        "until": None,
        "rollout_id": None,
    }
    drained = incident(6, opened=240, key="apps/StatefulSet/shop/db", type_="unschedulable", severity="high")
    replica.store.save_incidents([{**drained, "during_maintenance": True, "maintenance": maintenance}])
    assert ids(client.get("/api/v1/incidents", params={"maintenance": "true"})) == [6]
    assert ids(client.get("/api/v1/incidents", params={"maintenance": "false"})) == [4, 5, 3, 2, 1]
    assert ids(client.get("/api/v1/incidents", params={"maintenance": "true", "state": "resolved"})) == []
    served = {**maintenance, "nodes": ["worker-2"]}  # stored without `nodes`: reads as [node]
    items = client.get("/api/v1/incidents").json()["items"]
    assert [(i["during_maintenance"], i["maintenance"]) for i in items if i["id"].endswith("6")] == [
        (True, served)
    ]
    assert all(i["during_maintenance"] is False and i["maintenance"] is None for i in items[1:])
    detail = client.get("/api/v1/incidents/i_0000000000000006").json()
    assert (detail["during_maintenance"], detail["maintenance"]) == (True, served)
    bad = client.get("/api/v1/incidents", params={"maintenance": "planned"})
    assert bad.status_code == 400
    assert "planned" not in bad.text


# ---------------------------------------------------------------- detail


def test_detail_has_triggers_changes_with_rollbacks_and_a_timeline(
    replica: Replica, client: TestClient
) -> None:
    seeded = seed(replica)
    image, env = seeded["image"], seeded["env"]
    response = client.get("/api/v1/incidents/i_0000000000000001")
    assert response.status_code == 200
    body = response.json()
    assert [t["ref"] for t in body["triggers"]] == [
        "/Pod/s14/s14-web-x#web:ErrImagePull",
        "/Pod/s14/s14-web-x#web:ImagePullBackOff",
    ]
    assert [c["id"] for c in body["changes"]] == [env.id, image.id]
    assert body["missing_changes"] == [seeded["gone"]]
    env_change, image_change_ = body["changes"]
    # The image change: possible, guarded by a test of the current image, never applied.
    assert image_change_["likely_trigger"] is True
    rollback = image_change_["rollback"]
    assert rollback["possible"] is True
    assert rollback["patch"]["body"][0] == {
        "op": "test",
        "path": "/spec/template/spec/containers/0/image",
        "value": f"{REGISTRY}/s14-web:v2",
    }
    assert rollback["patch"]["target"]["apiVersion"] == "apps/v1"
    assert rollback["undo"].startswith(f"Re-apply change {image.id}")
    # The env change touched a hidden value: refused with the reason, and no value is shown.
    assert env_change["likely_trigger"] is False
    assert env_change["rollback"]["possible"] is False
    assert "hidden values" in env_change["rollback"]["reason"]
    assert env_change["rollback"]["patch"] is None
    assert env_change["diff"]["redacted"] is True
    assert all("before" not in op for op in env_change["diff"]["ops"] if op.get("value_changed"))
    for canary in (ENV_CANARY, ENV_CANARY_2, CM_CANARY):
        assert canary not in response.text
    # The incident's own timeline, ordered by (ts, kind, ref).
    timeline = body["timeline"]
    assert [(i["kind"], i["ref"]) for i in timeline[:2]] == [("trigger", t["ref"]) for t in body["triggers"]]
    assert [i["kind"] for i in timeline].count("change") == 2
    assert ("opened", "i_0000000000000001") in [(i["kind"], i["ref"]) for i in timeline]
    assert timeline == sorted(timeline, key=lambda i: (i["ts"], i["kind"], i["ref"]))


def test_a_rollback_is_refused_for_an_object_the_synced_cache_no_longer_holds(
    replica: Replica, client: TestClient
) -> None:
    seed(replica)
    replica.objects(node("worker-1"))  # the Deployment was deleted
    body = client.get("/api/v1/incidents/i_0000000000000001").json()
    rollback = body["changes"][1]["rollback"]
    assert rollback == {
        "change_id": body["changes"][1]["id"],
        "object": DEPLOY,
        "possible": False,
        "reason": "the object no longer exists",
        "patch": None,
        "description": "No rollback: the object no longer exists",
        "steps": [],
        "notes": [],
        "undo": None,
    }


def test_before_the_cache_synced_a_rollback_is_computed_without_the_object(
    replica: Replica, client: TestClient
) -> None:
    seed(replica)
    replica.objects(node("worker-1"))
    replica.core.cache.discovered = False
    rollback = client.get("/api/v1/incidents/i_0000000000000001").json()["changes"][1]["rollback"]
    assert rollback["possible"] is True
    assert any("not checked against the current object" in n for n in rollback["notes"])


def test_a_rollback_is_refused_when_the_object_moved_on(replica: Replica, client: TestClient) -> None:
    seed(replica)
    moved = deployment(image=f"{REGISTRY}/s14-web:v3", generation=3, rv="102")
    replica.objects(moved, node("worker-1"))
    rollback = client.get("/api/v1/incidents/i_0000000000000001").json()["changes"][1]["rollback"]
    assert rollback["possible"] is False
    assert rollback["reason"] == "the object changed since (generation 2 -> 3)"


def test_unknown_and_malformed_ids(client: TestClient) -> None:
    missing = client.get("/api/v1/incidents/i_00000000000000aa")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")
    for bad in ("i_123", "x_0000000000000001", "i_000000000000000G"):
        assert client.get(f"/api/v1/incidents/{bad}").status_code == 422


# ---------------------------------------------------------------- overview, timeline, OpenAPI


def test_overview_counts_open_and_critical_incidents(replica: Replica, client: TestClient) -> None:
    seed(replica)
    assert client.get("/api/v1/overview").json()["incidents"] == {"open": 4, "critical": 1}


def test_timeline_has_incident_items(replica: Replica, client: TestClient) -> None:
    seed(replica)
    response = client.get("/api/v1/timeline", params={"types": "incident", "from": ts(-3600), "to": ts(3600)})
    assert response.status_code == 200
    items = response.json()["items"]
    assert [(i["ts"], i["title"]) for i in items] == [
        (ts(900), "resolved: network incident on the cluster"),
        (ts(180), "medium crash_loop incident on Deployment other/api"),
        (ts(180), "low oom incident on Pod s14/debug"),
        (ts(120), "medium network incident on the cluster"),
        (ts(60), "high node_down incident on Node worker-2"),
        (ts(0), "critical image_pull incident on Deployment s14/s14-web"),
    ]
    first = items[-1]
    assert first == {
        "ts": ts(0),
        "type": "incident",
        "title": "critical image_pull incident on Deployment s14/s14-web",
        "ref": "i_0000000000000001",
        "object": DEPLOY,
        "actor": None,
        "severity": "critical",
        "rollout_id": None,
    }


def test_openapi_has_the_incident_reads_and_the_analysis_routes() -> None:
    paths = openapi_document()["paths"]
    assert "/api/v1/incidents" in paths
    assert "/api/v1/incidents/{incident_id}" in paths
    # Phase 2 track I4 registered incident analyses (api.md "Phasing").
    assert sorted(p for p in paths if "analys" in p) == [
        "/api/v1/analyses/{analysis_id}",
        "/api/v1/incidents/{incident_id}/analysis",
    ]
    schemas = openapi_document()["components"]["schemas"]
    assert {
        "IncidentSummary",
        "IncidentDetail",
        "RollbackProposal",
        "IncidentTimelineItem",
        "IncidentMaintenance",
    } <= set(schemas)
    assert {"during_maintenance", "maintenance"} <= set(schemas["IncidentSummary"]["properties"])
    params = {p["name"] for p in paths["/api/v1/incidents"]["get"]["parameters"]}
    assert "maintenance" in params

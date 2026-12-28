"""`GET /api/v1/map`, `/map/pods` and `/map/nodes` (api.md "Map") through a real core and store.

What each part says is tested in `tests/service/test_service_clustermap.py`. Here: the document fits the
models, an unchanged map costs a 304, compression, pages, wrong input, sign-in, and what the store adds.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from incidentcore import Replica
from incidentfixtures import ts
from kubepulse.api.app import create_app, openapi_document
from kubepulse.api.auth import Authenticator
from kubepulse.api.models import ClusterMap, MapNodeList, MapPodList
from kubepulse.service.clustermap import Behind
from mapfixtures import (
    CANARY,
    budget,
    fill,
    ingress,
    make_node,
    make_pod,
    make_service,
    named,
    webhook,
    workload,
)

APP = "apps/StatefulSet/shop/web"


def cluster() -> list[dict[str, Any]]:
    return [
        make_node("cp-1", role="control-plane"),
        make_node("worker-1", zone="a", pool="fast"),
        make_node("worker-2", cordoned=True),
        workload("StatefulSet", want=3, have=2),
        make_pod("web-0", "worker-1"),
        make_pod("web-1", "worker-2"),
        make_pod("web-2", "worker-1", ready=False, waiting="ImagePullBackOff"),
        make_service(),
        ingress("web", "gone"),
        budget(allowed=0),
        webhook("web"),
    ]


def stored_finding(number: int, kb_id: str, obj: dict[str, str], **values: Any) -> dict[str, Any]:
    empty = dict.fromkeys(
        (
            "category",
            "confidence",
            "field",
            "remediation_hint",
            "snapshot_id",
            "current_version",
            "kb_version",
        )
    )
    return {
        **empty,
        "id": f"f_{number:016d}",
        "kb_id": kb_id,
        "phase": "pre-change",
        "severity": "high",
        "object": obj,
        "evidence": {},
        "message": "m",
        "sources": [],
        "target_version": "1.24",
        "created_at": ts(0),
        **values,
    }


def stored_incident(number: int, kind: str, key: str) -> dict[str, Any]:
    return {
        "id": f"i_{number:016d}",
        "state": "open",
        "type": "image_pull",
        "severity": "high",
        "entity": {"kind": kind, "key": key},
        "opened_at": ts(-60),
        "resolved_at": None,
        "reopened_at": None,
        "likely_cause": "x",
        "cause": {"rule": "image_pull", "confidence": 0.9, "change_id": None},
        "affected": {
            "pods": 1,
            "nodes": 1,
            "workloads": 1,
            "pod_keys": [],
            "node_names": [],
            "workload_keys": [],
        },
        "during_rollout": None,
        "triggers": [{"kind": "reason", "ref": "/Pod/shop/web-2#main:ImagePullBackOff", "ts": ts(-60)}],
        "linked_changes": [],
        "linked_findings": [],
        "analyses": [],
    }


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path)
    fill(r.core.cache, cluster(), known=True)
    yield r
    r.core.map.close()
    r.close()


@pytest.fixture
def client(replica: Replica) -> Iterator[TestClient]:
    with replica.client() as c:
        yield c


def test_the_map_of_a_cluster(replica: Replica, client: TestClient) -> None:
    replica.store.save_incidents([stored_incident(1, "workload", APP), stored_incident(2, "cluster", "")])
    response = client.get("/api/v1/map")
    assert response.status_code == 200
    doc = ClusterMap.model_validate(response.json(), strict=True)
    assert (doc.level, doc.synced, doc.unread) == ("pods", True, [])
    assert [i.id for i in doc.incidents] == ["i_0000000000000002"]
    raw = response.json()
    assert named(raw["apps"], "web")["incidents"][0]["type"] == "image_pull"
    assert named(raw["pods"], "web-1")["state"] == "blocked"
    assert named(raw["ways"], "front")["missing"] == ["/Service/shop/gone"]
    assert set(raw) == set(ClusterMap.model_fields)  # nothing the contract does not have
    assert CANARY not in response.text
    assert "secret" not in response.text.lower()


def test_a_finding_with_node_sets_becomes_a_selection(replica: Replica, client: TestClient) -> None:
    kb_id = next(e.id for e in replica.core.kb.entries if e.check_kind == "selector_depends_on_label")
    peer = {"apiVersion": "crd.projectcalico.org/v1", "kind": "BGPPeer", "name": "peer"}
    replica.store.record_run(
        "ua-1",
        [
            stored_finding(
                1,
                kb_id,
                peer,
                severity="critical",
                field="spec.nodeSelector",
                evidence={"selector": "has(master)", "before": ["cp-1"], "after": [], "nodes_lost": ["cp-1"]},
            ),
            stored_finding(
                2, "kb-other", {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "shop", "name": "x"}
            ),
        ],
    )
    doc = client.get("/api/v1/map").json()
    [row] = doc["selections"]
    assert (row["object"], row["before"], row["after"]) == (
        "crd.projectcalico.org/BGPPeer//peer",
        ["cp-1"],
        [],
    )
    assert (row["finding"]["severity"], row["target_version"]) == ("critical", "1.24")
    assert doc["totals"]["elsewhere"]["findings"] == 1


def test_a_watched_rollout(replica: Replica, client: TestClient) -> None:
    row = {
        "id": "r_0000000000000001",
        "origin": "auto",
        "phase": "Watching",
        "kind": "node_upgrade",
        "from_version": "1.34",
        "to_version": "1.35",
        "started_at": ts(-600),
        "cohorts": {"upgraded": ["cp-1"], "pending": ["worker-1", "worker-2"]},
    }
    steps = [
        {"id": "s_1", "kind": "cp_upgrade", "node": "cp-1", "ts_start": ts(-600), "ts_end": ts(-300)},
        {"id": "s_2", "kind": "node_upgrade", "node": "worker-1", "ts_start": ts(-30), "ts_end": None},
    ]
    replica.store.save_rollout(row, steps=steps)
    doc = client.get("/api/v1/map").json()
    assert (doc["upgrade"]["rollout_id"], doc["upgrade"]["upgraded"]) == ("r_0000000000000001", 1)
    assert {n["name"]: n["upgrade"] for n in doc["nodes"]} == {
        "cp-1": "upgraded",
        "worker-1": "upgrading",
        "worker-2": "draining",
    }


def test_the_map_and_the_overview_say_since_when_they_show_the_past(
    replica: Replica, client: TestClient
) -> None:
    assert client.get("/api/v1/overview").json()["behind"] is None
    lost = Behind(datetime(2026, 12, 28, 5, 10, 41, tzinfo=UTC))
    replica.core.behind = lambda: lost  # type: ignore[method-assign]
    said = {"since": "2026-12-28T05:10:41Z", "all": True, "resources": []}
    assert client.get("/api/v1/overview").json()["behind"] == said
    assert client.get("/api/v1/map").json()["behind"] == said


def test_an_unchanged_map_costs_nothing(client: TestClient) -> None:
    first = client.get("/api/v1/map")
    tag = first.headers["etag"]
    assert tag == f'W/"{first.json()["revision"]}"'
    assert first.headers["cache-control"] == "private, no-cache"
    for known in (tag, tag.removeprefix("W/"), f'"other", {tag}', "*"):
        again = client.get("/api/v1/map", headers={"If-None-Match": known})
        assert (again.status_code, again.content, again.headers["etag"]) == (304, b"", tag)
    assert client.get("/api/v1/map", headers={"If-None-Match": 'W/"other"'}).status_code == 200


def test_the_body_is_compressed_for_clients_that_take_it(client: TestClient) -> None:
    plain = client.get("/api/v1/map", headers={"Accept-Encoding": "identity"})
    packed = client.get("/api/v1/map", headers={"Accept-Encoding": "br, gzip;q=0.8"})
    refused = client.get("/api/v1/map", headers={"Accept-Encoding": "gzip;q=0, identity"})
    assert "content-encoding" not in plain.headers
    assert "content-encoding" not in refused.headers
    assert packed.headers["content-encoding"] == "gzip"
    assert int(packed.headers["content-length"]) < int(plain.headers["content-length"]) / 2
    assert packed.json() == plain.json()
    assert "Accept-Encoding" in plain.headers["vary"]


def test_the_pods_of_one_part_page_by_page(client: TestClient) -> None:
    first = client.get("/api/v1/map/pods", params={"app": APP, "limit": 2}).json()
    MapPodList.model_validate(first, strict=True)
    assert [p["name"] for p in first["items"]] == ["web-1", "web-2"]  # those with a problem first
    rest = client.get(
        "/api/v1/map/pods", params={"app": APP, "limit": 2, "cursor": first["next_cursor"]}
    ).json()
    assert ([p["name"] for p in rest["items"]], rest["next_cursor"]) == (["web-0"], None)
    on_node = client.get("/api/v1/map/pods", params={"node": "worker-1"}).json()
    assert [p["name"] for p in on_node["items"]] == ["web-2", "web-0"]
    assert client.get("/api/v1/map/pods", params={"node": "gone"}).json() == {
        "items": [],
        "next_cursor": None,
    }
    assert client.get("/api/v1/map/pods", params={"app": "x"}).json()["items"] == []


def test_the_nodes_of_one_group(client: TestClient) -> None:
    fast = client.get("/api/v1/map/nodes", params={"group": "a/fast"}).json()
    MapNodeList.model_validate(fast, strict=True)
    assert [n["name"] for n in fast["items"]] == ["worker-1"]
    first = client.get("/api/v1/map/nodes", params={"group": "/", "limit": 1}).json()
    assert [n["name"] for n in first["items"]] == ["worker-2"]  # it holds a blocked pod
    rest = client.get("/api/v1/map/nodes", params={"group": "/", "cursor": first["next_cursor"]}).json()
    assert ([n["name"] for n in rest["items"]], rest["next_cursor"]) == (["cp-1"], None)
    assert client.get("/api/v1/map/nodes", params={"group": "z/none"}).json()["items"] == []


@pytest.mark.parametrize(
    ("path", "params", "code"),
    [
        ("pods", {}, 400),
        ("pods", {"node": "a", "app": "b"}, 400),
        ("pods", {"node": ""}, 400),
        ("pods", {"node": "worker-1", "cursor": "nonsense"}, 400),
        ("pods", {"node": "worker-1", "cursor": "WzEsMiwzXQ"}, 400),  # [1,2,3]
        ("pods", {"node": "worker-1", "limit": 0}, 422),
        ("nodes", {"group": "fast"}, 400),
        ("nodes", {}, 422),
    ],
)
def test_wrong_input(client: TestClient, path: str, params: dict[str, Any], code: int) -> None:
    response = client.get(f"/api/v1/map/{path}", params=params)
    assert response.status_code == code
    assert response.headers["content-type"].startswith("application/problem+json")


def test_nobody_sees_the_map_without_signing_in(replica: Replica, tmp_path: Path) -> None:
    (tmp_path / "token").write_text("t" * 40, encoding="utf-8")
    app = create_app(replica.core, Authenticator("token", tmp_path / "token"), manage_lifecycle=False)
    with TestClient(app) as client:
        for path in ("map", "map/pods?node=worker-1", "map/nodes?group=/"):
            assert client.get(f"/api/v1/{path}").status_code == 401
            signed_in = client.get(f"/api/v1/{path}", headers={"Authorization": f"Bearer {'t' * 40}"})
            assert signed_in.status_code == 200


def test_the_contract_is_in_the_openapi_document() -> None:
    doc = openapi_document()
    assert {"/api/v1/map", "/api/v1/map/pods", "/api/v1/map/nodes"} <= set(doc["paths"])
    answers = doc["paths"]["/api/v1/map"]["get"]["responses"]
    assert answers["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/ClusterMap")
    assert "304" in answers
    assert "secret" not in json.dumps(doc["components"]["schemas"]["ClusterMap"]).lower()

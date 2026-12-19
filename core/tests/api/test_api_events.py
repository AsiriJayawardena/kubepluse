"""`/api/v1/events`, `/events/{id}` and the timeline's `event` items (api.md "Events").

The store is seeded through the Events store's own parser and buffer (`EventIngest`), as the leader's
writer would; the watch itself is covered in test_service_eventstore.py. Covered: the KubeEvent shape,
order and filters, cursor pagination, 400/404/422, timeline items (Warning only, titles), canary
credentials never served, readiness `checks.events`, and the OpenAPI document.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from eventfixtures import k8s_event
from incidentcore import Replica
from incidentfixtures import TAINT_MESSAGE, ts
from kubepulse.api.app import create_app, openapi_document
from kubepulse.api.auth import Authenticator

from kubefake import wait_for

LIVENESS = "Liveness probe failed: HTTP probe failed with statuscode: 500"
CANARY = "CANARY-api-event-pw-5c1a"
LONG = "Back-off pulling image " + "x" * 200


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path)
    yield r
    r.close()


@pytest.fixture
def client(replica: Replica) -> Iterator[TestClient]:
    with replica.client() as c:
        yield c


def ingest(replica: Replica, *raws: dict[str, Any]) -> None:
    buffer = replica.core.events_store.ingest
    buffer.open()
    try:
        for raw in raws:
            assert buffer.offer(raw, via="watch")
        replica.store.merge_events(buffer.take(1000))
    finally:
        buffer.close()


def seed(replica: Replica) -> None:
    ingest(
        replica,
        k8s_event("Unhealthy", LIVENESS, name="web-1", first=ts(0), last=ts(300), count=9, uid="a"),
        k8s_event("FailedScheduling", TAINT_MESSAGE, name="web-2", first=ts(60), last=ts(120), uid="b"),
        k8s_event(
            "Pulled", "Container image already present", name="web-1", first=ts(30), type_="Normal", uid="c"
        ),
        k8s_event(
            "NodeNotReady",
            "Node worker-2 status is now: NodeNotReady",
            kind="Node",
            name="worker-2",
            first=ts(90),
            type_="Normal",
            controller="node-controller",
            uid="d",
        ),
        k8s_event("BackOff", LONG, name="web-3", first=ts(200), last=ts(260), count=4, uid="e"),
    )


def keys(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [f"{i['regarding']}#{i['reason']}" for i in response.json()["items"]]


# ---------------------------------------------------------------- list and detail


def test_the_list_serves_kube_events_latest_occurrence_first(replica: Replica, client: TestClient) -> None:
    seed(replica)
    response = client.get("/api/v1/events")
    assert keys(response) == [
        "/Pod/s14/web-1#Unhealthy",
        "/Pod/s14/web-3#BackOff",
        "/Pod/s14/web-2#FailedScheduling",
        "/Node//worker-2#NodeNotReady",
        "/Pod/s14/web-1#Pulled",
    ]
    first = response.json()["items"][0]
    assert set(first) == {
        "id",
        "ts",
        "first_seen",
        "type",
        "reason",
        "regarding",
        "note",
        "reporting_controller",
        "count",
    }
    assert {k: first[k] for k in ("ts", "first_seen", "type", "note", "reporting_controller", "count")} == {
        "ts": ts(300),
        "first_seen": ts(0),
        "type": "Warning",
        "note": LIVENESS,
        "reporting_controller": "kubelet",
        "count": 9,
    }
    assert response.json()["next_cursor"] is None
    detail = client.get(f"/api/v1/events/{first['id']}")
    assert detail.status_code == 200
    assert detail.json() == first


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"object": "/Pod/s14/web-1"}, ["/Pod/s14/web-1#Unhealthy", "/Pod/s14/web-1#Pulled"]),
        ({"namespace": ""}, ["/Node//worker-2#NodeNotReady"]),
        ({"namespace": "s14", "kind": "Node"}, []),
        ({"kind": "Node"}, ["/Node//worker-2#NodeNotReady"]),
        (
            {"reason": "Pulled, FailedScheduling"},
            ["/Pod/s14/web-2#FailedScheduling", "/Pod/s14/web-1#Pulled"],
        ),
        (
            {"type": "Warning"},
            ["/Pod/s14/web-1#Unhealthy", "/Pod/s14/web-3#BackOff", "/Pod/s14/web-2#FailedScheduling"],
        ),
        ({"type": "Normal,Warning"}, None),
        ({"type": "all"}, None),
        ({"from": ts(130), "to": ts(150)}, ["/Pod/s14/web-1#Unhealthy"]),
        (
            {"from": ts(50), "to": "2026-12-17T12:01:00+02:00"},
            ["/Pod/s14/web-1#Unhealthy", "/Pod/s14/web-2#FailedScheduling"],
        ),
    ],
)
def test_list_filters(
    replica: Replica, client: TestClient, params: dict[str, str], expected: list[str] | None
) -> None:
    seed(replica)
    everything = keys(client.get("/api/v1/events"))
    assert keys(client.get("/api/v1/events", params=params)) == (everything if expected is None else expected)


def test_the_list_pages_with_a_cursor(replica: Replica, client: TestClient) -> None:
    seed(replica)
    seen: list[str] = []
    params: dict[str, Any] = {"limit": 2}
    while True:
        response = client.get("/api/v1/events", params=params)
        seen.extend(keys(response))
        cursor = response.json()["next_cursor"]
        if cursor is None:
            break
        params = {"limit": 2, "cursor": cursor}
    assert seen == keys(client.get("/api/v1/events"))


@pytest.mark.parametrize(
    "params",
    [
        {"type": "Error"},
        {"from": ts(200), "to": ts(100)},
        {"from": "2026-12-17T10:00:00"},  # no offset
        {"reason": ",".join(f"Reason{i}" for i in range(21))},
        {"reason": "R" * 129},
        {"cursor": "not-a-cursor"},
    ],
)
def test_bad_filters_answer_400_without_echoing_the_input(client: TestClient, params: dict[str, str]) -> None:
    response = client.get("/api/v1/events", params=params)
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    assert all(value not in response.text for value in params.values())


@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "501"}])
def test_a_bad_limit_answers_422(client: TestClient, params: dict[str, str]) -> None:
    assert client.get("/api/v1/events", params=params).status_code == 422


def test_an_unknown_id_answers_404_and_a_malformed_one_422(client: TestClient) -> None:
    missing = client.get("/api/v1/events/e_0000000000000000")
    assert missing.status_code == 404
    assert missing.json()["type"].endswith("not-found")
    assert client.get("/api/v1/events/c_0000000000000000").status_code == 422
    assert client.get("/api/v1/events/e_XYZ").status_code == 422


# ---------------------------------------------------------------- timeline


def test_timeline_event_items_are_warning_rows_at_their_first_occurrence(
    replica: Replica, client: TestClient
) -> None:
    seed(replica)
    response = client.get("/api/v1/timeline", params={"types": "event", "from": ts(-60), "to": ts(3600)})
    assert response.status_code == 200
    items = response.json()["items"]
    note = LONG[:119] + "…"
    assert [(i["ts"], i["title"]) for i in items] == [
        (ts(200), f"BackOff on Pod s14/web-3: {note} (4 times)"),
        (ts(60), f"FailedScheduling on Pod s14/web-2: {TAINT_MESSAGE[:119]}…"),
        (ts(0), f"Unhealthy on Pod s14/web-1: {LIVENESS} (9 times)"),
    ]
    stored = client.get("/api/v1/events", params={"object": "/Pod/s14/web-1", "reason": "Unhealthy"})
    assert items[-1] == {
        "ts": ts(0),
        "type": "event",
        "title": f"Unhealthy on Pod s14/web-1: {LIVENESS} (9 times)",
        "ref": stored.json()["items"][0]["id"],  # GET /events/{ref}
        "object": "/Pod/s14/web-1",
        "actor": None,
        "severity": None,
        "rollout_id": None,
    }
    # Merged with the other types and paged by (ts desc, type, ref) like every timeline item.
    everything = client.get("/api/v1/timeline", params={"from": ts(-60), "to": ts(3600), "limit": 2})
    assert [i["type"] for i in everything.json()["items"]] == ["event", "event"]
    rest = client.get(
        "/api/v1/timeline",
        params={"from": ts(-60), "to": ts(3600), "limit": 2, "cursor": everything.json()["next_cursor"]},
    )
    assert [i["ts"] for i in rest.json()["items"]] == [ts(0)]


# ---------------------------------------------------------------- privacy, readiness, schema


def test_credentials_in_event_messages_are_never_served(replica: Replica, client: TestClient) -> None:
    ingest(
        replica,
        k8s_event("Failed", f"Error: exec failed: DB_PASSWORD={CANARY}", name="web-9", first=ts(0), uid="z"),
    )
    responses = [
        client.get("/api/v1/events"),
        client.get("/api/v1/timeline", params={"types": "event", "from": ts(-60), "to": ts(60)}),
    ]
    event_id = responses[0].json()["items"][0]["id"]
    responses.append(client.get(f"/api/v1/events/{event_id}"))
    for response in responses:
        assert response.status_code == 200
        assert CANARY not in response.text
        assert "<redacted>" in response.text


def test_readyz_reports_the_events_store_without_gating_readiness(client: TestClient) -> None:
    body = client.get("/readyz").json()
    assert body["checks"]["events"] == {
        "running": False,
        "synced": False,
        "failure": None,
        "buffer": 0,
        "rows": None,
        "last_write_at": None,
        "consecutive_failures": 0,
        "errors": {},
    }
    assert "events" not in body["checks"]["loops"]["failing"]


def test_the_leader_runs_the_events_store_and_readyz_reports_it(replica: Replica) -> None:
    with TestClient(create_app(replica.core, Authenticator("none"))) as client:  # starts core
        wait_for(lambda: client.get("/readyz").json()["checks"]["events"]["synced"] is True)
        checks = client.get("/readyz").json()["checks"]
        assert "events-store" in {t.get_name() for t in replica.core._leader_tasks}
        assert checks["events"]["running"] is True
        assert checks["events"]["failure"] is None
        assert checks["events"]["rows"] == 0
        assert not [name for name in checks["loops"]["stopped"] if "events" in name]
        paths = {path for _, path, _ in replica.core.kube.requests}  # type: ignore[attr-defined]
        assert "/apis/events.k8s.io/v1/events" in paths
        assert not [p for p in paths if "secrets" in p or p.startswith("/api/v1/events")]
    assert replica.core.events_store.running is False  # stopped with the service


def test_openapi_has_the_event_reads() -> None:
    document = openapi_document()
    assert {"/api/v1/events", "/api/v1/events/{event_id}"} <= set(document["paths"])
    schemas = document["components"]["schemas"]
    assert {"KubeEvent", "KubeEventList"} <= set(schemas)
    assert set(schemas["KubeEvent"]["properties"]) == {
        "id",
        "ts",
        "first_seen",
        "type",
        "reason",
        "regarding",
        "note",
        "reporting_controller",
        "count",
    }

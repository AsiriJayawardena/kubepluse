"""`/api/v1/rollouts`, `/rollouts/{id}`, `/rollouts/{id}/cohorts`, `/rollouts/{id}/detections`, the
overview's `rollouts.active` and the timeline's `step` items (api.md, "Rollouts").

The store is seeded directly (the leader's tracker is covered in test_service_rollouts.py); the
metrics store is the stub HTTP server. Timestamps are relative to now where a default window is.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubepulse.api.app import create_app, openapi_document
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.promql import PromqlClient
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store
from promqlstub import Response, StubStore

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

TOKEN = "rollouts-test-token-0123456789"  # noqa: S105 - test token
NOW = datetime.now(UTC).replace(microsecond=0)
LIVE, DONE, OLD = "r_0000000000a1", "r_0000000000b2", "r_0000000000c3"
VALUES = {"cp-1": 1.0, "w1": 0.5, "w2": 0.9, "w3": 0.7}


def ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def step(sid: str, kind: str, node: str, start: float, end: float | None) -> dict[str, Any]:
    return {
        "id": sid,
        "kind": kind,
        "node": node,
        "ts_start": ago(start),
        "ts_end": ago(end) if end else None,
    }


def recommendation(
    rid: str, minutes_ago: float, action: str = "continue", risk: float = 0.0
) -> dict[str, Any]:
    return {
        "rollout_id": rid,
        "ts": ago(minutes_ago),
        "action": action,
        "risk": risk,
        "reasons": ["d_00000000000000a1"] if action != "continue" else [],
        "hysteresis": {"state": action, "since": ago(minutes_ago)},
    }


def rollout(rid: str, started: float, **values: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": rid,
        "cr_name": f"r-{rid[-4:]}",
        "cr_uid": f"uid-{rid}",
        "origin": "auto",
        "phase": "Watching",
        "reason": None,
        "kind": "kubeadm",
        "from_version": "1.23",
        "to_version": "1.24",
        "started_at": ago(started),
        "ended_at": None,
        "cohorts": {"upgraded": ["cp-1", "w1"], "pending": ["w2", "w3"]},
        "current_step": None,
        "action": None,
        "risk": None,
        "recommendation": None,
        "hysteresis": {"action": "continue", "since": None, "levels": [], "reasons": []},
        "status": {"phase": "Watching"},
    }
    doc.update(values)
    return doc


def detection(n: int, minutes_ago: float, **values: Any) -> dict[str, Any]:
    doc = {
        "id": f"d_{n:016x}",
        "ts": ago(minutes_ago),
        "detector": "mean-shift",
        "mode": "step",
        "entity_kind": "cluster",
        "entity": "cluster",
        "risk": 0.9,
        "contributing_signals": [
            {"feature": "probe_cross_node_success", "entity": "cluster", "delta": -0.4, "weight": 1.0}
        ],
        "explanation": "The cluster changed at step s_drain.",
        "rollout_id": LIVE,
        "step_id": "s_drain",
    }
    doc.update(values)
    return doc


def seed(store: Store) -> None:
    current = step("s_up", "node_upgrade", "w1", 20, None)
    store.save_rollout(
        rollout(
            LIVE,
            40,
            current_step=current,
            action="pause",
            risk=0.9,
            recommendation=recommendation(LIVE, 1, "pause", 0.9),
        ),
        [
            step("s_cp", "cp_upgrade", "cp-1", 40, 40),
            step("s_cordon", "node_cordon", "w1", 25, None),
            step("s_drain", "node_drain", "w1", 25, 20),
            current,
        ],
        recommendation(LIVE, 3),
    )
    store.save_rollout(rollout(LIVE, 40), [], recommendation(LIVE, 2, "investigate", 0.7))
    store.save_rollout(
        rollout(
            LIVE,
            40,
            current_step=current,
            action="pause",
            risk=0.9,
            recommendation=recommendation(LIVE, 1, "pause", 0.9),
        ),
        [],
        recommendation(LIVE, 1, "pause", 0.9),
    )
    store.save_rollout(
        rollout(
            DONE, 3000, phase="Completed", ended_at=ago(2900), origin="user", cr_name="to-1-24", kind="manual"
        ),
        [step("s_old", "node_cordon", "w2", 2990, 2980)],
        recommendation(DONE, 2910),
    )
    store.save_rollout(
        rollout(OLD, 6000, phase="Aborted", reason="Superseded", ended_at=ago(5000), cr_name=None),
    )
    store.add_detections(
        [
            detection(0xA1, 1),
            detection(
                0xA2, 2, detector="did", mode="cohort", entity_kind="node", entity="w1", step_id="s_up"
            ),
            detection(
                0xA3, 3, detector="rules", mode="baseline", entity_kind="node", entity="w1", step_id="s_up"
            ),
            detection(0xA4, 4, rollout_id=None, step_id=None, detector="rules", mode="baseline", entity="w3"),
            detection(0xB1, 2950, rollout_id=DONE, step_id="s_old"),
        ]
    )


def build(
    tmp_path: Path,
    *,
    metrics: StubStore | str | None = None,
    auth: Authenticator | None = None,
    runtime: dict[str, Any] | None = None,
) -> tuple[CoreService, Store]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    store = Store(engine)
    url = metrics.url if isinstance(metrics, StubStore) else metrics
    promql = (
        PromqlClient(
            url, timeout=2.0, retry=RetryPolicy(attempts=1, base_seconds=0.001), sleep=lambda _: None
        )
        if url
        else None
    )
    options = RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False)
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    settings = parse_settings(
        {"agent": {"enabled": False}, "intelligence": {"runtime": {"enabled": False, **(runtime or {})}}}
    )
    return CoreService(settings, options, FakeKubeClient(), store, kb, promql), store


@pytest.fixture
def api(tmp_path: Path) -> Iterator[tuple[TestClient, Store]]:
    core, store = build(tmp_path)
    seed(store)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        yield client, store
    store.close()


def ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


# ---------------------------------------------------------------- GET /rollouts


def test_the_list_is_newest_first_with_the_current_recommendation(api: tuple[TestClient, Store]) -> None:
    client, _ = api
    body = client.get("/api/v1/rollouts").json()
    assert [i["id"] for i in body["items"]] == [LIVE, DONE, OLD]
    assert body["next_cursor"] is None
    live = body["items"][0]
    assert live == {
        "id": LIVE,
        "name": "r-00a1",
        "origin": "auto",
        "phase": "Watching",
        "reason": None,
        "kind": "kubeadm",
        "from_version": "1.23",
        "to_version": "1.24",
        "started_at": ago(40),
        "ended_at": None,
        "cohorts": {"upgraded": 2, "pending": 2},
        "current_step": {
            "id": "s_up",
            "kind": "node_upgrade",
            "node": "w1",
            "ts_start": ago(20),
            "ts_end": None,
        },
        "recommendation": recommendation(LIVE, 1, "pause", 0.9),
        "updated_at": live["updated_at"],
    }
    old = body["items"][2]
    assert (old["phase"], old["reason"], old["name"], old["recommendation"]) == (
        "Aborted",
        "Superseded",
        None,
        None,
    )


def test_phase_filter_and_cursor(api: tuple[TestClient, Store]) -> None:
    client, _ = api
    assert ids(client.get("/api/v1/rollouts", params={"phase": "Watching"})) == [LIVE]
    assert ids(client.get("/api/v1/rollouts", params={"phase": "Completed,Aborted"})) == [DONE, OLD]
    assert ids(client.get("/api/v1/rollouts", params={"phase": "all"})) == [LIVE, DONE, OLD]
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/api/v1/rollouts", params=params).json()
        seen.extend(i["id"] for i in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [LIVE, DONE, OLD]


# ---------------------------------------------------------------- GET /rollouts/{id}


def test_the_detail_has_the_context_and_the_history(api: tuple[TestClient, Store]) -> None:
    client, _ = api
    body = client.get(f"/api/v1/rollouts/{LIVE}").json()
    assert body["recommendation"]["action"] == "pause"
    context = body["context"]
    assert {k: v for k, v in context.items() if k != "steps"} == {
        "rollout_id": LIVE,
        "kind": "kubeadm",
        "from_version": "1.23",
        "to_version": "1.24",
        "started_at": ago(40),
        "ended_at": None,
        "cohorts": {"upgraded": ["cp-1", "w1"], "pending": ["w2", "w3"]},
    }
    assert [s["id"] for s in context["steps"]] == ["s_cp", "s_cordon", "s_drain", "s_up"]  # oldest first
    assert context["steps"][2] == {
        "id": "s_drain",
        "kind": "node_drain",
        "node": "w1",
        "ts_start": ago(25),
        "ts_end": ago(20),
    }
    assert [(h["ts"], h["action"]) for h in body["history"]] == [
        (ago(3), "continue"),
        (ago(2), "investigate"),
        (ago(1), "pause"),
    ]
    assert body["history"][-1] == recommendation(LIVE, 1, "pause", 0.9)
    # The configuration it is scored with (api.md): the defaults, 30 windows of 60 s.
    assert body["thresholds"] == {"investigate": 0.6, "pause": 0.8}
    assert body["reference_seconds"] == 1800
    done = client.get(f"/api/v1/rollouts/{DONE}").json()
    assert (done["origin"], done["name"], done["phase"]) == ("user", "to-1-24", "Completed")
    assert done["ended_at"] == ago(2900)
    aborted = client.get(f"/api/v1/rollouts/{OLD}").json()
    assert (aborted["phase"], aborted["reason"]) == ("Aborted", "Superseded")


def test_the_detail_reports_configured_thresholds_and_reference(tmp_path: Path) -> None:
    core, store = build(
        tmp_path,
        runtime={
            "windowSeconds": 30,
            "thresholds": {"investigate": 0.5, "pause": 0.9},
            "rollout": {"preWindows": 10},
        },
    )
    seed(store)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        body = client.get(f"/api/v1/rollouts/{LIVE}").json()
    assert body["thresholds"] == {"investigate": 0.5, "pause": 0.9}
    assert body["reference_seconds"] == 300
    store.close()


# ---------------------------------------------------------------- GET /rollouts/{id}/detections


def test_the_rollout_detections_are_the_tied_ones_with_filters(api: tuple[TestClient, Store]) -> None:
    client, _ = api
    url = f"/api/v1/rollouts/{LIVE}/detections"
    assert ids(client.get(url)) == ["d_00000000000000a1", "d_00000000000000a2", "d_00000000000000a3"]
    assert ids(client.get(url, params={"step_id": "s_up"})) == ["d_00000000000000a2", "d_00000000000000a3"]
    assert ids(client.get(url, params={"mode": "cohort"})) == ["d_00000000000000a2"]
    assert ids(client.get(url, params={"mode": "step", "step_id": "s_up"})) == []
    assert ids(client.get(f"/api/v1/rollouts/{DONE}/detections")) == ["d_00000000000000b1"]
    first = client.get(url, params={"limit": 2}).json()
    assert len(first["items"]) == 2
    rest = client.get(url, params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [i["id"] for i in rest["items"]] == ["d_00000000000000a3"]
    signal = first["items"][0]["contributing_signals"][0]
    assert signal["series_feature"] == "probe_success:cross_node_pod"
    assert first["items"][0]["rollout_id"] == LIVE


# ---------------------------------------------------------------- overview and timeline


def test_the_overview_counts_watched_rollouts_from_the_store(api: tuple[TestClient, Store]) -> None:
    client, store = api
    assert client.get("/api/v1/overview").json()["rollouts"] == {"active": 1}
    store.update_rollout(LIVE, phase="Completed", ended_at=ago(0))
    assert client.get("/api/v1/overview").json()["rollouts"] == {"active": 0}


def test_the_timeline_has_one_item_per_step_start(api: tuple[TestClient, Store]) -> None:
    client, _ = api
    response = client.get("/api/v1/timeline", params={"types": "step"})
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [i["ref"] for i in items] == ["s_up", "s_cordon", "s_drain", "s_cp"]  # s_old is 2 days old
    assert items[0] == {
        "ts": ago(20),
        "type": "step",
        "title": "node_upgrade w1 (rollout 1.23 to 1.24)",
        "ref": "s_up",
        "object": "/Node//w1",
        "actor": None,
        "severity": None,
        "rollout_id": LIVE,
    }
    wide = client.get("/api/v1/timeline", params={"types": "step", "from": ago(4000)}).json()["items"]
    assert [i["ref"] for i in wide][-1] == "s_old"
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, Any] = {"types": "step,detection", "limit": 1}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/api/v1/timeline", params=params).json()
        seen.extend(f"{i['type']}:{i['ref']}" for i in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen[:2] == ["detection:d_00000000000000a1", "detection:d_00000000000000a2"]
    assert "step:s_up" in seen
    assert len(seen) == len(set(seen))


# ---------------------------------------------------------------- GET /rollouts/{id}/cohorts


def matrix(params: dict[str, str]) -> bytes:
    start, end, step_seconds = float(params["start"]), float(params["end"]), float(params["step"])
    result = []
    for node, value in VALUES.items():
        points, t = [], start
        while t <= end:
            points.append([t, str(value)])
            t += step_seconds
        result.append({"metric": {"node": node}, "values": points})
    return json.dumps({"status": "success", "data": {"resultType": "matrix", "result": result}}).encode()


def respond(path: str, params: dict[str, str]) -> Response:
    if path.endswith("query_range"):
        return 200, matrix(params), 0.0
    return (
        200,
        json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}).encode(),
        0.0,
    )


def test_the_cohort_chart_is_the_median_per_cohort(tmp_path: Path) -> None:
    with StubStore(respond) as stub:
        core, store = build(tmp_path, metrics=stub)
        seed(store)
        with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
            response = client.get(
                f"/api/v1/rollouts/{LIVE}/cohorts", params={"feature": "probe_success:cross_node_pod"}
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["feature"] == "probe_success:cross_node_pod"
            assert body["unit"] == "ratio"
            # Default window: preWindows (30) x windowSeconds (60) before the start, to now.
            assert body["from"] == ago(70)
            assert body["to"] >= ago(0)  # now
            upgraded, pending = body["series"]
            assert (upgraded["cohort"], upgraded["nodes"]) == ("upgraded", ["cp-1", "w1"])
            assert (pending["cohort"], pending["nodes"]) == ("pending", ["w2", "w3"])
            assert upgraded["points"]
            assert {v for _, v in upgraded["points"]} == {0.75}
            assert {v for _, v in pending["points"]} == {0.8}
            assert [s["id"] for s in body["steps"]] == ["s_cp", "s_cordon", "s_drain", "s_up"]
            query = next(p for path, p in stub.requests if path.endswith("query_range"))["query"]
            assert 'probe="cross_node_pod"' in query

            done = client.get(f"/api/v1/rollouts/{DONE}/cohorts", params={"feature": "node_cpu"}).json()
            assert (done["from"], done["to"]) == (ago(3030), ago(2900))  # the reference, to the end
            explicit = client.get(
                f"/api/v1/rollouts/{DONE}/cohorts",
                params={"feature": "node_cpu", "from": ago(2960), "to": ago(2950), "step": "60"},
            ).json()
            assert (explicit["from"], explicit["to"], explicit["step"]) == (ago(2960), ago(2950), 60)
            assert explicit["series"][1]["nodes"] == ["w2", "w3"]

            for params, problem in (
                ({"feature": "nope-secret"}, "invalid-parameter"),
                ({"feature": "node_cpu", "from": "garbage"}, "invalid-parameter"),
                ({"feature": "node_cpu", "from": ago(1), "to": ago(10)}, "invalid-parameter"),
                ({"feature": "node_cpu", "from": ago(30 * 24 * 60)}, "invalid-parameter"),  # over 7 days
            ):
                bad = client.get(f"/api/v1/rollouts/{LIVE}/cohorts", params=params)
                assert bad.status_code == 400, params
                assert problem in bad.json()["type"]
                assert "nope-secret" not in bad.text
                assert "garbage" not in bad.text
            missing = client.get("/api/v1/rollouts/r_ffffffffffff/cohorts", params={"feature": "node_cpu"})
            assert missing.status_code == 404
        store.close()


def test_the_cohort_chart_without_or_with_an_unreachable_metrics_store(tmp_path: Path) -> None:
    core, store = build(tmp_path / "none")
    seed(store)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        response = client.get(f"/api/v1/rollouts/{LIVE}/cohorts", params={"feature": "node_cpu"})
        assert response.status_code == 501
        assert "metrics-store-not-configured" in response.json()["type"]
    store.close()
    core, store = build(tmp_path / "down", metrics="http://127.0.0.1:9")
    seed(store)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        response = client.get(f"/api/v1/rollouts/{LIVE}/cohorts", params={"feature": "node_cpu"})
        assert response.status_code == 503
        assert "metrics-store-unavailable" in response.json()["type"]
    store.close()


# ---------------------------------------------------------------- errors and auth


def test_bad_input_is_a_problem_and_never_echoed(api: tuple[TestClient, Store]) -> None:
    client, _ = api
    for url, params, problem in (
        ("/api/v1/rollouts", {"phase": "ZZ-secret"}, "invalid-parameter"),
        ("/api/v1/rollouts", {"cursor": "not-a-cursor"}, "invalid-cursor"),
        (f"/api/v1/rollouts/{LIVE}/detections", {"mode": "ZZ-secret"}, "invalid-parameter"),
        (f"/api/v1/rollouts/{LIVE}/detections", {"cursor": "garbage"}, "invalid-cursor"),
    ):
        response = client.get(url, params=params)
        assert response.status_code == 400, (url, params)
        assert response.headers["content-type"].startswith("application/problem+json")
        assert problem in response.json()["type"]
        assert "ZZ-secret" not in response.text
        assert "garbage" not in response.text
    for url in (
        "/api/v1/rollouts/not-an-id",
        "/api/v1/rollouts/r_XYZ/detections",
        "/api/v1/rollouts/r_1/cohorts",
    ):
        assert client.get(url, params={"feature": "node_cpu"}).status_code == 422, url
    assert client.get("/api/v1/rollouts", params={"limit": 0}).status_code == 422
    for url in ("/api/v1/rollouts/r_ffffffffffff", "/api/v1/rollouts/r_ffffffffffff/detections"):
        missing = client.get(url)
        assert missing.status_code == 404, url
        assert missing.headers["content-type"].startswith("application/problem+json")


def test_token_mode_guards_every_rollout_read(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    core, store = build(tmp_path / "s")
    seed(store)
    auth = Authenticator("token", token_file)
    with TestClient(create_app(core, auth, manage_lifecycle=False)) as client:
        for url in (
            "/api/v1/rollouts",
            f"/api/v1/rollouts/{LIVE}",
            f"/api/v1/rollouts/{LIVE}/detections",
            f"/api/v1/rollouts/{LIVE}/cohorts?feature=node_cpu",
        ):
            assert client.get(url).status_code == 401, url
            assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401, url
            allowed = client.get(url, headers={"Authorization": f"Bearer {TOKEN}"})
            assert allowed.status_code in (200, 501), url  # the cohort chart has no metrics store here
    store.close()


def test_the_openapi_document_has_the_rollout_endpoints_and_shapes() -> None:
    doc = openapi_document()
    paths = doc["paths"]
    for path in (
        "/api/v1/rollouts",
        "/api/v1/rollouts/{rollout_id}",
        "/api/v1/rollouts/{rollout_id}/cohorts",
        "/api/v1/rollouts/{rollout_id}/detections",
    ):
        assert set(paths[path]) == {"get"}, path
    schemas = doc["components"]["schemas"]
    assert {"Rollout", "RolloutDetail", "RolloutList", "RolloutContext", "RolloutStep"} <= set(schemas)
    # `reason` is an enum (null outside Aborted); the detail carries the scoring configuration.
    reason = schemas["Rollout"]["properties"]["reason"]
    assert {"enum": ["Superseded", "MonitorDeleted"], "type": "string"} in reason["anyOf"]
    assert {"type": "null"} in reason["anyOf"]
    detail = schemas["RolloutDetail"]
    assert {"thresholds", "reference_seconds"} <= set(detail["required"])
    assert set(schemas["RiskThresholds"]["properties"]) == {"investigate", "pause"}
    # When each route answers 501 (api.md, "Rollouts"): only oidc, and for the chart no metrics store.
    for path in (
        "/api/v1/rollouts",
        "/api/v1/rollouts/{rollout_id}",
        "/api/v1/rollouts/{rollout_id}/detections",
    ):
        described = paths[path]["get"]["responses"]["501"]["description"]
        assert "oidc" in described, path
        assert "metrics" not in described, path
    cohorts = paths["/api/v1/rollouts/{rollout_id}/cohorts"]["get"]["responses"]["501"]["description"]
    assert "metrics-store-not-configured" in cohorts
    assert "oidc" in cohorts
    assert {"RolloutRecommendation", "CohortSeries", "CohortPoints"} <= set(schemas)
    assert "rollout_id" in schemas["TimelineItem"]["properties"]
    assert set(schemas["CohortSeries"]["properties"]) == {
        "feature",
        "unit",
        "from",
        "to",
        "step",
        "series",
        "steps",
    }

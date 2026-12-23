"""`/api/v1/detections`, the node and overview detection fields, the timeline's `detection` type
and `series_feature` (docs/specs/api.md, "Runtime detections").

Timestamps are relative to now, because the 24-hour windows (nodes, overview, the default list
window) are too.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.runtime.features import load_catalogue
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.detections import SERIES_FEATURE
from kubepulse.service.discovery import ApiResource
from kubepulse.service.series import CATALOGUE
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

NODES = ApiResource("", "v1", "nodes", "Node", False, frozenset({"list", "watch"}))
TOKEN = "detections-test-token-0123456789"  # noqa: S105 - test token
NOW = datetime.now(UTC).replace(microsecond=0)


def ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def did(n: int) -> str:
    return f"d_{n:016x}"


def det(
    n: int,
    minutes_ago: float,
    *,
    entity: str = "worker-1",
    kind: str = "node",
    detector: str = "rules",
    risk: float = 0.8,
    features: tuple[str, ...] = ("probe_cross_node_success",),
) -> dict[str, Any]:
    return {
        "id": did(n),
        "ts": ago(minutes_ago),
        "detector": detector,
        "mode": "baseline",
        "entity_kind": kind,
        "entity": entity,
        "risk": risk,
        "contributing_signals": [
            {"feature": f, "entity": entity, "delta": -0.9, "weight": 0.4} for f in features
        ],
        "explanation": f"{entity} is unlike itself.",
        "rollout_id": None,
        "step_id": None,
    }


def node(name: str) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Node", "metadata": {"name": name, "uid": name}, "spec": {}}


def build(tmp_path: Path, auth: Authenticator | None = None, **settings: Any) -> tuple[CoreService, Store]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    store = Store(engine)
    options = RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False)
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    parsed = parse_settings({"agent": {"enabled": False}, **settings})
    return CoreService(parsed, options, FakeKubeClient(), store, kb), store


@pytest.fixture
def api(tmp_path: Path) -> Iterator[tuple[TestClient, Store, CoreService]]:
    core, store = build(tmp_path)
    store.add_detections(
        [
            det(1, 5, entity="worker-1", risk=0.9, features=("probe_cross_node_success", "cpu_saturation")),
            det(2, 10, entity="worker-2", risk=0.65, detector="holt-winters", features=("cpu_saturation",)),
            det(3, 30 * 60, entity="worker-1", risk=0.7),  # 30 hours ago: outside the 24 h windows
            det(4, 20, entity="cluster", kind="cluster", risk=0.4, features=("pending_pods",)),
        ]
    )
    core.cache.register(NODES)
    core.cache.replace("nodes", [node("worker-1"), node("worker-2"), node("worker-3")])
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        yield client, store, core
    store.close()


def ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


# ---------------------------------------------------------------- GET /detections


def test_the_window_defaults_to_the_24_hours_before_now(api: tuple[TestClient, Store, CoreService]) -> None:
    client, _, _ = api
    assert ids(client.get("/api/v1/detections")) == [did(1), did(2), did(4)]  # newest first; d3 is too old
    wide = {"from": ago(31 * 60)}
    assert ids(client.get("/api/v1/detections", params=wide)) == [did(1), did(2), did(4), did(3)]
    window = {"from": ago(7), "to": ago(1)}
    assert ids(client.get("/api/v1/detections", params=window)) == [did(1)]
    # `to` moves the default window: 24 hours before 29 hours ago holds d3 only.
    assert ids(client.get("/api/v1/detections", params={"to": ago(29 * 60)})) == [did(3)]


def test_every_filter(api: tuple[TestClient, Store, CoreService]) -> None:
    client, _, _ = api
    url = "/api/v1/detections"
    assert ids(client.get(url, params={"entity_kind": "cluster"})) == [did(4)]
    assert ids(client.get(url, params={"entity_kind": "node", "entity": "worker-2"})) == [did(2)]
    assert ids(client.get(url, params={"detector": "holt-winters"})) == [did(2)]
    assert ids(client.get(url, params={"min_risk": 0.65})) == [did(1), did(2)]  # inclusive
    assert ids(client.get(url, params={"min_risk": 0.95})) == []
    assert ids(client.get(url, params={"feature": "cpu_saturation"})) == [did(1), did(2)]  # any signal
    assert ids(client.get(url, params={"feature": "probe_cross_node_success"})) == [did(1)]
    assert ids(client.get(url, params={"feature": "nothing"})) == []
    both = {"feature": "cpu_saturation", "detector": "rules"}
    assert ids(client.get(url, params=both)) == [did(1)]


def test_the_cursor_walks_every_detection_once(api: tuple[TestClient, Store, CoreService]) -> None:
    client, _, _ = api
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 1, "from": ago(31 * 60)}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/api/v1/detections", params=params).json()
        seen.extend(i["id"] for i in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [did(1), did(2), did(4), did(3)]


def test_a_detection_has_the_data_formats_shape_plus_series_feature(
    api: tuple[TestClient, Store, CoreService],
) -> None:
    client, _, _ = api
    one = client.get(f"/api/v1/detections/{did(1)}").json()
    assert set(one) == {
        "id",
        "ts",
        "detector",
        "mode",
        "entity_kind",
        "entity",
        "risk",
        "contributing_signals",
        "explanation",
        "rollout_id",
        "step_id",
        "evaluated_at",
        "late",
    }
    assert one["late"] is False  # scored on time (data-formats §5 "Late windows")
    assert one["evaluated_at"] >= ago(1)  # no `evaluated_at` given: the insert time
    assert one["contributing_signals"] == [
        {
            "feature": "probe_cross_node_success",
            "entity": "worker-1",
            "delta": -0.9,
            "weight": 0.4,
            "source": None,  # from the metrics store (data-formats §5, "NodeReport fallback")
            "series_feature": "probe_success:cross_node_pod",
        },
        {
            "feature": "cpu_saturation",
            "entity": "worker-1",
            "delta": -0.9,
            "weight": 0.4,
            "source": None,
            "series_feature": "node_cpu",
        },
    ]
    assert one["rollout_id"] is None
    assert one["step_id"] is None
    listed = client.get("/api/v1/detections").json()["items"][0]
    assert listed == one


def test_series_feature_mapping_covers_every_scored_feature_with_real_series() -> None:
    scored = set(load_catalogue().names(role="signal"))
    assert set(SERIES_FEATURE) == scored
    assert {v for v in SERIES_FEATURE.values() if v is not None} <= set(CATALOGUE)
    assert SERIES_FEATURE == {
        "probe_cross_node_success": "probe_success:cross_node_pod",
        "probe_dns_success": "probe_success:dns",
        "probe_large_payload_success": "probe_success:large_payload",
        "cpu_saturation": "node_cpu",
        "memory_pressure": "node_memory",
        "pod_restart_rate": "pod_restarts",
        "container_restarts_max": "pod_restarts",
        "node_ready": None,
        "agent_silent": None,
        "pending_pods": None,
        "oom_kills_rate": None,
    }


def test_a_signal_filled_from_a_node_report_says_so(tmp_path: Path) -> None:
    """data-formats §5 "NodeReport fallback": the stored signal's `source` is served as it is, and
    the explanation's second sentence names the signal (api.md, "Runtime detections")."""
    core, store = build(tmp_path)
    doc = det(1, 1, features=("probe_dns_success", "probe_large_payload_success"))
    doc["contributing_signals"][0]["source"] = "nodereport"
    doc["explanation"] = (
        "Node worker-1 breaks static alert rules: probe_dns_success is 0 (rule < 0.5). probe_dns_success "
        "came from the node's NodeReport: the metrics store had no sample for this window."
    )
    store.add_detections([doc])
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        one = client.get(f"/api/v1/detections/{did(1)}").json()
        listed = client.get("/api/v1/detections").json()["items"][0]
    assert [(s["feature"], s["source"]) for s in one["contributing_signals"]] == [
        ("probe_dns_success", "nodereport"),
        ("probe_large_payload_success", None),
    ]
    assert one["explanation"].endswith("the metrics store had no sample for this window.")
    assert listed == one
    store.close()


def test_series_feature_is_null_for_a_feature_without_a_series(tmp_path: Path) -> None:
    core, store = build(tmp_path)
    store.add_detections([det(1, 1, features=("agent_silent", "something_new"))])
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        signals = client.get(f"/api/v1/detections/{did(1)}").json()["contributing_signals"]
    assert [s["series_feature"] for s in signals] == [None, None]
    store.close()


def test_bad_input_is_a_problem_and_never_echoed(api: tuple[TestClient, Store, CoreService]) -> None:
    client, _, _ = api
    url = "/api/v1/detections"
    for params, problem in (
        ({"entity_kind": "ZZ-secret"}, "invalid-parameter"),
        ({"from": "2026-12-16T10:00:00"}, "invalid-parameter"),  # no offset
        ({"from": "garbage"}, "invalid-parameter"),
        ({"from": ago(1), "to": ago(10)}, "invalid-parameter"),
        ({"cursor": "not-a-cursor"}, "invalid-cursor"),
    ):
        response = client.get(url, params=params)
        assert response.status_code == 400, params
        assert response.headers["content-type"].startswith("application/problem+json")
        assert problem in response.json()["type"]
        assert "ZZ-secret" not in response.text
        assert "garbage" not in response.text
    assert client.get(url, params={"min_risk": 1.5}).status_code == 422
    assert client.get(url, params={"min_risk": "high"}).status_code == 422
    assert client.get(url, params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/detections/not-an-id").status_code == 422
    missing = client.get(f"/api/v1/detections/{did(999)}")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")


def test_token_mode_guards_the_reads(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    core, store = build(tmp_path / "s", Authenticator("token", token_file))
    store.add_detections([det(1, 1)])
    with TestClient(create_app(core, Authenticator("token", token_file), manage_lifecycle=False)) as client:
        for url in ("/api/v1/detections", f"/api/v1/detections/{did(1)}"):
            assert client.get(url).status_code == 401
            assert client.get(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
            assert client.get(url, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    store.close()


# ---------------------------------------------------------------- nodes and overview


def test_nodes_carry_detections_24h(api: tuple[TestClient, Store, CoreService]) -> None:
    client, _, _ = api
    items = {n["name"]: n for n in client.get("/api/v1/nodes").json()["items"]}
    assert items["worker-1"]["detections_24h"] == {"count": 1, "max_risk": 0.9}  # d3 is older than 24 h
    assert items["worker-2"]["detections_24h"] == {"count": 1, "max_risk": 0.65}
    assert items["worker-3"]["detections_24h"] == {"count": 0, "max_risk": None}


def test_the_node_detail_lists_its_last_24_hours_newest_first_at_most_20(
    api: tuple[TestClient, Store, CoreService],
) -> None:
    client, store, _ = api
    detail = client.get("/api/v1/nodes/worker-1").json()
    assert [d["id"] for d in detail["detections"]] == [did(1)]
    assert (
        detail["detections"][0]["contributing_signals"][0]["series_feature"] == "probe_success:cross_node_pod"
    )
    assert detail["detections_24h"] == {"count": 1, "max_risk": 0.9}
    assert client.get("/api/v1/nodes/worker-3").json()["detections"] == []
    store.add_detections([det(100 + i, 40 + i, entity="worker-2") for i in range(30)])
    many = client.get("/api/v1/nodes/worker-2").json()["detections"]
    assert len(many) == 20
    assert many[0]["id"] == did(2)  # the newest
    stamps = [d["ts"] for d in many]
    assert stamps == sorted(stamps, reverse=True)
    assert client.get("/api/v1/nodes/nope").status_code == 404


def test_the_overview_counts_the_last_24_hours(api: tuple[TestClient, Store, CoreService]) -> None:
    client, _, _ = api
    # d1 0.9, d2 0.65, d4 0.4 are inside the window (d3 is not); thresholds 0.6 and 0.8.
    assert client.get("/api/v1/overview").json()["detections"] == {
        "last_24h": 3,
        "investigate": 2,
        "pause": 1,
    }


def test_the_overview_follows_the_configured_thresholds(tmp_path: Path) -> None:
    core, store = build(
        tmp_path, intelligence={"runtime": {"thresholds": {"investigate": 0.3, "pause": 0.6}}}
    )
    store.add_detections([det(1, 1, risk=0.9), det(2, 2, risk=0.4), det(3, 3, risk=0.3)])
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        assert client.get("/api/v1/overview").json()["detections"] == {
            "last_24h": 3,
            "investigate": 3,
            "pause": 1,
        }
    store.close()


def test_an_empty_store_gives_zero_counts(tmp_path: Path) -> None:
    core, store = build(tmp_path)
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        assert client.get("/api/v1/overview").json()["detections"] == {
            "last_24h": 0,
            "investigate": 0,
            "pause": 0,
        }
        assert client.get("/api/v1/detections").json() == {"items": [], "next_cursor": None}
    store.close()


# ---------------------------------------------------------------- the timeline


def timeline(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = client.get("/api/v1/timeline", params={"types": "detection", **params})
    assert response.status_code == 200, response.text
    return response.json()["items"]  # type: ignore[no-any-return]


def test_a_sustained_fault_is_one_timeline_item_and_a_fault_after_a_gap_is_another(
    tmp_path: Path,
) -> None:
    core, store = build(tmp_path)
    # Six consecutive windows (60 s apart) for worker-1, then silence for ten minutes, then four more.
    sustained = [det(10 + i, 60 - i, risk=0.84 if i == 0 else 0.7) for i in range(6)]
    again = [det(30 + i, 40 - i, risk=0.9) for i in range(4)]
    store.add_detections([*sustained, *again, det(50, 30, entity="worker-2", detector="holt-winters")])
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        items = timeline(client)
        assert [(i["ref"], i["object"]) for i in items] == [
            (did(50), "worker-2"),
            (did(30), "worker-1"),
            (did(10), "worker-1"),
        ]
        assert items[2] == {
            "ts": ago(60),
            "type": "detection",
            "title": "rules: worker-1 probe_cross_node_success (risk 0.84)",
            "ref": did(10),
            "object": "worker-1",
            "actor": None,
            "severity": None,
            "rollout_id": None,
        }
        assert items[0]["title"] == "holt-winters: worker-2 probe_cross_node_success (risk 0.80)"
        # A window that starts mid-episode does not repeat it.
        assert [i["ref"] for i in timeline(client, **{"from": ago(55)})] == [did(50), did(30)]
    store.close()


def test_the_episode_gap_follows_the_window_length(tmp_path: Path) -> None:
    core, store = build(tmp_path, intelligence={"runtime": {"windowSeconds": 600}})
    # 15 minutes apart: more than 2 windows of 60 s, but fewer than 2 windows of 600 s.
    store.add_detections([det(1, 30), det(2, 15), det(3, 0.5)])
    with TestClient(create_app(core, Authenticator("none"), manage_lifecycle=False)) as client:
        assert [i["ref"] for i in timeline(client)] == [did(1)]
    store.close()


def test_the_timeline_cursor_walks_detection_items_with_other_types(
    api: tuple[TestClient, Store, CoreService],
) -> None:
    client, store, _ = api
    store.add_changes(
        [
            {
                "id": "c_0000000000000001",
                "ts": ago(10),
                "object": "apps/Deployment/shop/web",
                "op": "update",
                "generation": {"before": 1, "after": 2},
                "manager": "kubectl-edit",
                "manager_operation": "Update",
                "actor": "user",
                "category": "workload",
                "summary": ["image web: a to b"],
                "fields": ["spec"],
                "diff": {"format": "json-patch", "ops": [], "redacted": False},
            }
        ]
    )
    seen: list[tuple[str, str]] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 1, "types": "detection,change"}
        if cursor:
            params["cursor"] = cursor
        body = client.get("/api/v1/timeline", params=params).json()
        seen.extend((i["type"], i["ref"]) for i in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [
        ("detection", did(1)),
        ("change", "c_0000000000000001"),  # same timestamp as d2: "change" sorts before "detection"
        ("detection", did(2)),
        ("detection", did(4)),
    ]

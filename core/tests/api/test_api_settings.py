"""`GET` and `PUT /api/v1/settings` (api.md "Settings"; config.md "Runtime overrides").

Covered: the view (origins, overrides, schemas, Secret names only), auth (403 in mode none, 401
without the token), 400 for keys that are not writable, 422 for invalid changes and bodies, live keys
applied at once on this replica and after a re-read on another one (remediation and analysis jobs
follow), restart keys stored and pending until a new core applies them to the incident engine, the
provider rebuilt for a new model, the API key file rule, the audit action and SSE
`settings.changed`, and the OpenAPI document.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from incidentcore import Replica
from kubepulse.api.app import create_app, openapi_document
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.overrides import OverrideState
from kubepulse.service.settings import parse_settings

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

TOKEN = "s3cr3t-settings-token"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path / "a")
    yield r
    r.close()


@pytest.fixture
def events(replica: Replica) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    replica.core.publish = lambda event, data: seen.append((event, dict(data)))  # type: ignore[method-assign]
    return seen


def token_client(replica: Replica, tmp_path: Path) -> TestClient:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN, encoding="utf-8")
    return TestClient(create_app(replica.core, Authenticator("token", token_file), manage_lifecycle=False))


@pytest.fixture
def client(replica: Replica, tmp_path: Path) -> Iterator[TestClient]:
    with token_client(replica, tmp_path) as c:
        yield c


def fields(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in body["fields"]}


def put(client: TestClient, body: dict[str, Any]) -> Any:
    return client.put("/api/v1/settings", json=body, headers=AUTH)


# ---------------------------------------------------------------- reads


def test_the_view_lists_writable_keys_with_their_origin(client: TestClient) -> None:
    response = client.get("/api/v1/settings", headers=AUTH)
    assert response.status_code == 200, response.text
    body = response.json()
    mode = fields(body)["remediation.mode"]
    assert mode == {
        "key": "remediation.mode",
        "applies": "live",
        "value": "advise",
        "origin": "config",
        "config_value": "advise",
        "override": None,
        "pending_restart": False,
        "description": mode["description"],
        "value_schema": {"enum": ["none", "advise", "pull-request"], "type": "string"},
    }
    assert fields(body)["intelligence.runtime.detectors"]["applies"] == "restart"
    assert body["settings"]["remediation"]["provider"]["apiKeySecret"] == ""
    assert body["settings"]["intelligence"]["runtime"]["detectors"] == [
        {"name": "rules", "enabled": True, "params": {}, "modelPath": None, "device": None}
    ]
    assert body["rejected"] == []
    assert body["writes_enabled"] is True


def test_reads_follow_the_auth_mode(replica: Replica, client: TestClient) -> None:
    assert client.get("/api/v1/settings").status_code == 401
    with replica.client() as anonymous:  # mode none: reads open, writes refused
        body = anonymous.get("/api/v1/settings").json()
        assert body["writes_enabled"] is False
        refused = anonymous.put("/api/v1/settings", json={"set": {"remediation.mode": "none"}})
    assert refused.status_code == 403
    assert refused.json()["type"].endswith("/writes-disabled")
    assert client.put("/api/v1/settings", json={"set": {"remediation.mode": "none"}}).status_code == 401
    assert replica.store.settings_overrides() == {}


# ---------------------------------------------------------------- refusals


def test_keys_that_are_not_writable_answer_400_and_store_nothing(
    replica: Replica, client: TestClient
) -> None:
    response = put(
        client,
        {"set": {"remediation.provider.baseUrl": "https://elsewhere.example/v1", "remediation.mode": "none"}},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["type"].endswith("/setting-not-writable")
    assert body["keys"] == ["remediation.provider.baseUrl"]
    assert "elsewhere" not in response.text
    assert replica.store.settings_overrides() == {}
    assert replica.store.list_audit() == []


def test_invalid_changes_answer_422_with_errors_per_key(replica: Replica, client: TestClient) -> None:
    response = put(
        client,
        {
            "set": {
                "remediation.limits.concurrentJobs": 0,
                "remediation.redaction.mask": ["ips"],
            }
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/invalid-settings")
    assert {e["key"] for e in body["errors"]} == {"remediation.limits.concurrentJobs"}
    masks = put(client, {"set": {"remediation.redaction.mask": ["ips"]}})
    assert masks.status_code == 422
    assert masks.json()["errors"][0]["key"] == "remediation.redaction.mask"
    detectors = put(client, {"set": {"intelligence.runtime.detectors": [{"name": "CANARY-detector-1d2e"}]}})
    assert detectors.status_code == 422
    assert detectors.json()["errors"][0]["key"] == "intelligence.runtime.detectors"
    assert replica.store.settings_overrides() == {}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"set": {}, "reset": []},
        {"set": {"remediation.mode": "none"}, "reset": ["remediation.mode"]},
        {"set": {"remediation mode; drop": "none"}},
        {"set": {f"k{i}": 1 for i in range(51)}},
        {"set": {"remediation.mode": "none"}, "extra": True},
    ],
)
def test_bodies_that_do_not_match_the_schema_answer_422(client: TestClient, body: dict[str, Any]) -> None:
    response = put(client, body)
    assert response.status_code == 422, response.text
    assert response.json()["type"].endswith("/validation")


# ---------------------------------------------------------------- live keys


def test_a_live_change_applies_at_once_and_is_audited_and_announced(
    replica: Replica, client: TestClient, events: list[tuple[str, dict[str, Any]]]
) -> None:
    response = put(client, {"set": {"remediation.mode": "none", "incidents.explain": "off"}})
    assert response.status_code == 200, response.text
    mode = fields(response.json())["remediation.mode"]
    assert (mode["value"], mode["origin"], mode["override"]["value"]) == ("none", "override", "none")
    assert mode["override"]["updated_by"] == "token"
    assert replica.core.settings.remediation.mode == "none"
    assert replica.core.remediations.enabled is False
    assert replica.core.analyses.explain == "off"

    refused = client.post("/api/v1/findings/f_0000000000000001/remediations", json={}, headers=AUTH)
    assert refused.status_code == 403
    assert refused.json()["type"].endswith("/remediation-disabled")
    analysis = client.post("/api/v1/incidents/i_0000000000000001/analysis", json={}, headers=AUTH)
    assert analysis.status_code == 403
    assert analysis.json()["type"].endswith("/analysis-disabled")

    [action] = replica.store.list_audit()
    assert (action["action"], action["actor"], action["target"]) == ("settings.update", "token", "settings")
    assert action["detail"]["set"] == {"remediation.mode": "none", "incidents.explain": "off"}
    assert events == [
        ("settings.changed", {"keys": ["incidents.explain", "remediation.mode"], "pending_restart": []})
    ]

    back = put(client, {"reset": ["remediation.mode", "incidents.explain"]})
    assert back.status_code == 200
    assert fields(back.json())["remediation.mode"]["origin"] == "config"
    assert replica.core.remediations.enabled is True
    assert len(replica.store.list_audit()) == 2


def test_a_put_that_changes_nothing_is_audited_but_not_announced(
    replica: Replica, client: TestClient, events: list[tuple[str, dict[str, Any]]]
) -> None:
    assert put(client, {"set": {"remediation.limits.perFinding": 2}}).status_code == 200
    assert put(client, {"set": {"remediation.limits.perFinding": 2}}).status_code == 200
    assert len(replica.store.list_audit()) == 2
    assert [e for e, _ in events] == ["settings.changed"]


def test_a_new_model_rebuilds_the_shared_provider(replica: Replica, client: TestClient) -> None:
    before = replica.core.remediations.providers["openai-compatible"]
    response = put(
        client,
        {
            "set": {
                "remediation.provider.model": "qwen2.5-1.5b-instruct",
                "remediation.provider.temperature": 0.0,
            }
        },
    )
    assert response.status_code == 200, response.text
    after = replica.core.remediations.providers["openai-compatible"]
    assert after is not before
    assert after.model == "qwen2.5-1.5b-instruct"
    assert replica.core.analyses.providers["openai-compatible"] is after  # one dict, shared
    assert replica.core.remediations.config.temperature == 0.0
    assert replica.core.analyses.config.temperature == 0.0


def test_another_replica_applies_live_changes_when_it_re_reads(
    tmp_path: Path, replica: Replica, client: TestClient
) -> None:
    other = Replica(tmp_path / "b", store=replica.store)
    try:
        assert put(client, {"set": {"remediation.limits.concurrentJobs": 9}}).status_code == 200
        assert other.core.settings.remediation.limits.concurrent_jobs == 4
        assert asyncio.run(other.core.reload_settings()) is True  # the 10 s loop's work
        assert other.core.settings.remediation.limits.concurrent_jobs == 9
        assert other.core.remediations.settings.remediation.limits.concurrent_jobs == 9
        assert asyncio.run(other.core.reload_settings()) is False
    finally:
        other.close()


def test_mode_needs_the_mounted_key_file_when_a_key_secret_is_set(
    replica: Replica, client: TestClient, tmp_path: Path
) -> None:
    hosted = parse_settings(
        {
            "remediation": {
                "mode": "none",
                "provider": {"baseUrl": "https://llm.example/v1", "apiKeySecret": "llm-key"},
            }
        }
    )
    replica.core.overrides = OverrideState(hosted)
    replica.core.options.llm_api_key_file = tmp_path / "missing-apiKey"
    refused = put(client, {"set": {"remediation.mode": "advise"}})
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["key"] == "remediation.mode"
    (tmp_path / "missing-apiKey").write_text("CANARY-api-key-0b0b", encoding="utf-8")
    accepted = put(client, {"set": {"remediation.mode": "advise"}})
    assert accepted.status_code == 200
    assert "CANARY-api-key-0b0b" not in accepted.text


# ---------------------------------------------------------------- restart keys


def test_restart_keys_are_stored_and_pending_until_a_new_core_applies_them(
    tmp_path: Path, replica: Replica, client: TestClient, events: list[tuple[str, dict[str, Any]]]
) -> None:
    response = put(
        client, {"set": {"intelligence.runtime.thresholds.pause": 0.9, "incidents.openAfterSeconds": 30}}
    )
    assert response.status_code == 200, response.text
    pause = fields(response.json())["intelligence.runtime.thresholds.pause"]
    assert (pause["value"], pause["origin"], pause["pending_restart"]) == (0.8, "config", True)
    assert pause["override"]["value"] == 0.9
    assert replica.core.settings.intelligence.runtime.thresholds.pause == 0.8  # not before a restart
    assert events[0][1]["pending_restart"] == [
        "intelligence.runtime.thresholds.pause",
        "incidents.openAfterSeconds",
    ]

    # What serve.py does at start-up: the file, then the stored overrides, before core is built.
    file_settings = parse_settings(
        {
            "agent": {"enabled": False},
            "intelligence": {"runtime": {"windowSeconds": 60, "detectors": [{"name": "rules"}]}},
        }
    )
    state = OverrideState(file_settings, replica.store.settings_overrides())
    restarted = CoreService(
        state.settings,
        RuntimeOptions(data_dir=tmp_path / "c", namespace=None, identity="t", leader_elect=False),
        FakeKubeClient(),
        replica.store,
        load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False),
        overrides=state,
    )
    try:
        assert restarted.settings.intelligence.runtime.thresholds.pause == 0.9
        assert restarted.incidents.config.open_after.total_seconds() == 30  # reached the engine
        with TestClient(create_app(restarted, Authenticator("none"), manage_lifecycle=False)) as fresh:
            body = fresh.get("/api/v1/settings").json()
        pause = fields(body)["intelligence.runtime.thresholds.pause"]
        assert (pause["value"], pause["origin"], pause["pending_restart"]) == (0.9, "override", False)
    finally:
        restarted.detections.close()
        restarted.incidents.close()


def test_a_stored_override_the_file_makes_invalid_is_rejected_not_fatal(
    tmp_path: Path, replica: Replica
) -> None:
    replica.store.save_settings_overrides(
        set_values={"remediation.redaction.mask": ["ips", "hostnames", "tokens"]},
        reset=[],
        actor="token",
        request_id=None,
    )
    # A chart upgrade that adds a mask: the stored override would now drop it.
    stricter = parse_settings(
        {"remediation": {"redaction": {"mask": ["ips", "hostnames", "tokens", "emails"]}}}
    )
    state = OverrideState(stricter, replica.store.settings_overrides())
    assert state.settings.remediation.redaction.mask == ["ips", "hostnames", "tokens", "emails"]
    view = state.view(writes_enabled=True)
    assert [r["key"] for r in view["rejected"]] == ["remediation.redaction.mask"]


# ---------------------------------------------------------------- the OpenAPI document


def test_the_openapi_document_has_both_settings_operations() -> None:
    doc = openapi_document()
    operations = doc["paths"]["/api/v1/settings"]
    assert set(operations) == {"get", "put"}
    assert operations["put"]["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/SettingsUpdate"
    )
    schemas = doc["components"]["schemas"]
    assert set(schemas["SettingsUpdate"]["properties"]) == {"set", "reset"}
    assert {"settings", "fields", "rejected", "writes_enabled"} <= set(schemas["SettingsView"]["properties"])

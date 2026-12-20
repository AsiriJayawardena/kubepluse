"""`GET /api/v1/about` (api.md "About"): version and commit, auth mode, remediation and incident
settings in effect (overrides included), and never a credential."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from incidentcore import Replica
from kubepulse import __version__
from kubepulse.api.app import create_app, openapi_document
from kubepulse.api.auth import Authenticator

TOKEN = "s3cr3t-about-token"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}
KEY_CANARY = "CANARY-about-api-key-31c4"


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path)
    yield r
    r.close()


def test_about_reports_what_the_dashboard_needs_without_secrets(
    replica: Replica, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUBEPULSE_COMMIT", "f489f27")
    key_file = tmp_path / "apiKey"
    key_file.write_text(KEY_CANARY, encoding="utf-8")
    replica.core.options.llm_api_key_file = key_file
    with replica.client() as client:
        response = client.get("/api/v1/about")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "version": __version__,
        "commit": "f489f27",
        "auth_mode": "none",
        "writes_enabled": False,
        "cluster_name": "",
        "store": "sqlite",
        "leader": True,
        "started_at": replica.core.started_at,
        "remediation": {
            "mode": "advise",
            "provider": "openai-compatible",
            "model": "local-model-name",
            "endpoint": "http://ollama.kubepulse-system.svc:11434",
            "cluster_local": True,
            "api_key_secret": "",
            "api_key_file": str(key_file),
            "api_key_mounted": True,
            "redaction": {"enabled": True, "mask": ["ips", "hostnames", "tokens"]},
        },
        "incidents": {"enabled": True, "explain": "on_demand"},
    }
    assert KEY_CANARY not in response.text


def test_about_follows_overrides_auth_and_an_unknown_commit(
    replica: Replica, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUBEPULSE_COMMIT", "unknown")
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN, encoding="utf-8")
    app = create_app(replica.core, Authenticator("token", token_file), manage_lifecycle=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/about").status_code == 401
        changed = client.put(
            "/api/v1/settings",
            json={"set": {"remediation.provider.model": "qwen2.5-1.5b-instruct", "remediation.mode": "none"}},
            headers=AUTH,
        )
        assert changed.status_code == 200
        body = client.get("/api/v1/about", headers=AUTH).json()
    assert body["commit"] is None
    assert (body["auth_mode"], body["writes_enabled"]) == ("token", True)
    assert body["remediation"]["model"] == "qwen2.5-1.5b-instruct"
    assert body["remediation"]["mode"] == "none"
    assert body["remediation"]["api_key_file"] is None
    assert body["remediation"]["api_key_mounted"] is False


def test_about_is_in_the_openapi_document() -> None:
    doc = openapi_document()
    assert set(doc["paths"]["/api/v1/about"]) == {"get"}
    about = doc["components"]["schemas"]["About"]
    assert {"version", "commit", "auth_mode", "remediation", "incidents"} <= set(about["properties"])

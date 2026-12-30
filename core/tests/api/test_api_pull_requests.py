"""`POST` and `GET /api/v1/remediations/{id}/pull-request` (api.md "Pull requests").

The routes over the real service object, a fake API server and the in-memory Git host: auth, the id
format, 201 with Location, the stored record on `GET /remediations/{id}`, 409, 422, 404, 502 and 503,
and the Git host calls in `GET /audit`. No cluster and no network.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.remediation.engine import suggestion_document
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import KEEP_ALL, SCHEMA_PATH, TEST_KB
from githoststub import GITHUB_REPO, TOKEN, FakeGitHost
from kubefake import KUBEPULSE_CRDS, FakeKubeClient
from remediationfixtures import s1_answer, s1_finding, s1_objects

DASHBOARD = "s3cr3t-pull-request-token"
AUTH = {"Authorization": f"Bearer {DASHBOARD}"}
RID = "s_00000000000000c1"
FINDING = "f_6022f649b35e7ade"
TYPE = "https://kubepulse.example.io/problems/"
FILE = (
    "# route reflectors\napiVersion: crd.projectcalico.org/v1\nkind: BGPPeer\nmetadata:\n"
    "  name: peer-with-route-reflectors\nspec:\n  peerSelector: has(node-role.kubernetes.io/master)  # old\n"
)
STEPS = [
    {"name": "schema", "status": "pass", "detail": "ok"},
    {"name": "evidence", "status": "pass", "detail": "ok"},
    *(
        {"name": n, "status": "skipped", "detail": "not run"}
        for n in ("kubeconform", "dry_run", "policy", "sandbox")
    ),
]


def poll(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


class Env:
    def __init__(self, tmp_path: Path, *, auth: str = "token", mode: str = "pull-request") -> None:
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        token_file = tmp_path / "dashboard-token"
        token_file.write_text(DASHBOARD + "\n", encoding="utf-8")
        git_token = tmp_path / "gitops-token"
        git_token.write_text(TOKEN, encoding="utf-8")
        settings = parse_settings(
            {
                **KEEP_ALL,
                "agent": {"enabled": False},
                "remediation": {
                    "mode": mode,
                    "gitops": {
                        "provider": "github",
                        "repo": GITHUB_REPO,
                        "tokenSecret": "kubepulse-git",
                        "pathMapping": [{"match": {"kind": "BGPPeer"}, "path": "calico/peers.yaml"}],
                    },
                },
            }
        )
        options = RuntimeOptions(
            data_dir=tmp_path / "data",
            namespace=None,
            identity="test",
            leader_elect=False,
            informer_kwargs={"retry_failed_seconds": 0.05},
            gitops_token_file=git_token,
        )
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        fake_kube = FakeKubeClient(s1_objects(), extra_resources=KUBEPULSE_CRDS)
        self.core = CoreService(settings, options, fake_kube, self.store, kb)
        self.git = FakeGitHost("github", {"calico/peers.yaml": FILE})
        self.core.pull_requests._transport = self.git.transport  # recorded Git host responses
        assert self.core.pull_requests.token.present()
        self.app = create_app(self.core, Authenticator(auth, token_file))
        self.store.record_run("ua-s1", [s1_finding()])

    def add_job(self, *, valid: bool = True) -> None:
        self.store.start_remediation(
            remediation_id=RID, finding_id=FINDING, grounded=True, provider="openai-compatible", model="m",
            prompt_version="remediate.v1", requested_by="token", request_id=None, owner=None, per_finding=1,
            concurrent=4, stale_before="1970-01-01T00:00:00Z",
        )  # fmt: skip
        answer = json.loads(json.dumps(s1_answer()).replace("HOST_1", "cp-1"))
        suggestion = suggestion_document(
            suggestion_id=RID, finding_id=FINDING, provider="openai-compatible", model="m", grounded=True,
            prompt_version="remediate.v1", answer=answer, created_at="2026-12-21T10:00:00Z",
        )  # fmt: skip
        report = {"suggestion_id": RID, "valid": valid, "unsafe": [], "steps": STEPS}
        self.store.update_remediation(
            RID, state="completed", suggestion=suggestion, validation=report, valid=valid,
            pack={"items": [{"id": "F1", "kind": "finding", "source": f"finding {FINDING}"}], "metadata": {}},
            completed_at="2026-12-21T10:00:01Z",
        )  # fmt: skip

    def post(self, client: TestClient, rid: str = RID, **kwargs: Any) -> Any:
        return client.post(f"/api/v1/remediations/{rid}/pull-request", headers=AUTH, **kwargs)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_post_opens_the_pull_request_and_get_serves_it(env: Env) -> None:
    env.add_job()
    with TestClient(env.app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        answer = env.post(client, json={})
        assert answer.status_code == 201, answer.text
        assert answer.headers["location"] == f"/api/v1/remediations/{RID}/pull-request"
        record = answer.json()
        assert record["state"] == "open"
        assert record["url"] == "https://github.com/acme/gitops/pull/1"
        assert record["path"] == "calico/peers.yaml"
        assert record["formatting"] == "kept"
        assert client.get(f"/api/v1/remediations/{RID}/pull-request", headers=AUTH).json() == record
        assert client.get(f"/api/v1/remediations/{RID}", headers=AUTH).json()["pull_request"] == record
        again = env.post(client)
        assert again.status_code == 409
        assert again.json()["type"] == TYPE + "pull-request-exists"
        assert again.json()["url"] == record["url"]
        audit = client.get("/api/v1/audit?type=action", headers=AUTH).json()["items"]
    actions = [item["action"]["action"] for item in audit]
    assert "gitops.open_pull_request" in actions
    assert "gitops.commit_file" in actions
    assert actions.count("remediation.pull_request") == 2  # created, then refused (409)
    assert TOKEN not in json.dumps(audit)
    assert "has(node-role.kubernetes.io/control-plane)  # old" in (
        env.git.file(record["branch"], "calico/peers.yaml") or ""
    )
    env.store.close()


def test_writes_are_disabled_in_auth_mode_none(tmp_path: Path) -> None:
    env = Env(tmp_path, auth="none")
    env.add_job()
    with TestClient(env.app) as client:
        answer = client.post(f"/api/v1/remediations/{RID}/pull-request")
        assert answer.status_code == 403
        assert client.get(f"/api/v1/remediations/{RID}/pull-request").status_code == 404  # reads stay open
    assert env.git.requests == []
    env.store.close()


def test_refusals(env: Env, tmp_path: Path) -> None:
    with TestClient(env.app) as client:
        assert env.post(client, rid="not-an-id").status_code == 422
        assert env.post(client, json={"draft": True}).status_code == 422  # unknown fields
        missing = env.post(client)
        assert missing.status_code == 404
        env.add_job(valid=False)
        invalid = env.post(client)
        assert invalid.status_code == 422
        assert invalid.json()["type"] == TYPE + "suggestion-not-eligible"
        assert "validation did not pass" in invalid.json()["reason"]
        assert client.get(f"/api/v1/remediations/{RID}/pull-request", headers=AUTH).status_code == 404
    assert env.git.requests == []
    env.store.close()
    (tmp_path / "advise").mkdir()
    advise = Env(tmp_path / "advise", mode="advise")
    advise.add_job()
    with TestClient(advise.app) as client:
        answer = advise.post(client)
        assert answer.status_code == 422
        assert answer.json()["type"] == TYPE + "pull-request-disabled"
    advise.store.close()


@pytest.mark.parametrize(
    ("failure", "status", "kind"), [(500, 502, "git-host-error"), ("transport", 503, "git-host-unavailable")]
)
def test_git_host_errors(env: Env, failure: Any, status: int, kind: str) -> None:
    env.add_job()
    env.git.fail["open_pull_request"] = failure
    with TestClient(env.app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        answer = env.post(client)
        assert answer.status_code == status
        assert answer.json()["type"] == TYPE + kind
        assert TOKEN not in answer.text
        stored = client.get(f"/api/v1/remediations/{RID}/pull-request", headers=AUTH).json()
        assert stored["state"] == "failed"
        assert "open_pull_request" in stored["error"]
    env.store.close()

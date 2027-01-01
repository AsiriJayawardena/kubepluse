"""`POST /incidents/{id}/analysis`, `GET /analyses/{id}` (api.md "Incident analyses"; data-formats §9).

The S14 incident end to end through a recorded provider answer: the pack built from core's cache
and store, the replayed call, the checks, the computed rollback, the store, the API, the incident's
`analyses`, SSE `analysis.updated` and the redacted ProviderCall audit record. Plus reuse of the same
evidence, the limits (409, 429), every refusal (auth `none`, `incidents.explain: off`,
`remediation.mode: none`, 404, 422), failures that stay stored, a stop, and automatic analyses. No
cluster and no network: a fake API server and recordings.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from analysisfixtures import S14_CHANGE_ID, as_content, s14_answer, s14_world
from incidentfixtures import CM_CANARY, ENV_CANARY
from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.remediation.provider import AttemptSink, JsonSchema, LLMProvider, Message, ProviderResult
from kubepulse.remediation.replay import Recording, ReplayProvider
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store
from logfixtures import POD, REASON, crash_log

from conftest import KEEP_ALL, SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

TOKEN = "s3cr3t-analysis-token"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def poll(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


class Blocking:
    """A provider that never answers until cancelled (keeps jobs running)."""

    name = "blocking"
    model = "blocking-model"

    async def complete(
        self,
        messages: Sequence[Message],
        schema: JsonSchema,
        *,
        temperature: float,
        max_tokens: int,
        seed: int | None,
        on_attempt: AttemptSink | None = None,
    ) -> ProviderResult:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def api_answer(**overrides: Any) -> dict[str, Any]:
    """The S14 answer for core's live pack, which has no E items: Events are not stored yet."""
    answer = s14_answer(
        S14_CHANGE_ID,
        probable_cause=(
            f"Change {S14_CHANGE_ID} (C1) set the image to kind-registry:5000/s14-web:v2, which the "
            "registry does not have; the pull fails with not found (S1)."
        ),
        citations=["I1", "C1", "S1"],
    )
    answer["actions"][1]["citations"] = ["S1"]
    answer.update(overrides)
    return answer


class Env:
    def __init__(
        self,
        tmp_path: Path,
        provider: LLMProvider,
        *,
        auth: str = "token",
        config: dict[str, Any] | None = None,
    ) -> None:
        self.world = s14_world()
        self.incident = self.world["incident"].to_dict()
        self.incident_id = str(self.incident["id"])
        self.fake = FakeKubeClient(self.world["raw"])
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        self.store.add_changes([self.world["change"].document()])
        self.store.save_incidents([self.incident])
        token_file = tmp_path / "token"
        token_file.write_text(TOKEN + "\n", encoding="utf-8")
        options = RuntimeOptions(
            data_dir=tmp_path / "data",
            namespace=None,
            identity="test",
            leader_elect=False,
            informer_kwargs={"retry_failed_seconds": 0.05},
        )
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        settings = parse_settings(
            {**KEEP_ALL, "agent": {"enabled": False}, "incidents": {"enabled": False}, **(config or {})}
        )
        self.core = CoreService(settings, options, self.fake, self.store, kb)
        self.core.analyses.providers = {provider.name: provider}
        self.core.analyses.default_provider = provider.name
        self.provider = provider
        self.app = create_app(self.core, Authenticator("token" if auth == "token" else "none", token_file))

    def record(self, answer: dict[str, Any], incident_id: str | None = None) -> str:
        """Record `answer` for the pack core builds now (the replay is keyed by the prompt hash)."""
        prepared = self.core.analyses.prepare(incident_id or self.incident_id)
        assert prepared is not None
        assert isinstance(self.provider, ReplayProvider)
        self.provider.recordings[prepared.prompt_sha256] = Recording(
            as_content(answer), model="recorded-model", tokens_in=2400, tokens_out=300
        )
        return prepared.prompt_sha256

    def post(self, client: TestClient, incident_id: str | None = None, **body: Any) -> Any:
        return client.post(
            f"/api/v1/incidents/{incident_id or self.incident_id}/analysis", json=body, headers=AUTH
        )

    def finished(self, client: TestClient, job_id: str) -> dict[str, Any]:
        def done() -> bool:
            return client.get(f"/api/v1/analyses/{job_id}", headers=AUTH).json()["state"] in (
                "completed",
                "failed",
            )

        poll(done)
        doc: dict[str, Any] = client.get(f"/api/v1/analyses/{job_id}", headers=AUTH).json()
        return doc

    def events(self, event_type: str = "analysis.updated") -> list[dict[str, Any]]:
        return [e.data for e in self.core.broadcaster.replay("elsewhere-0") if e.type == event_type]


def ready(client: TestClient) -> None:
    poll(lambda: client.get("/readyz").status_code == 200)


@pytest.fixture
def replay_env(tmp_path: Path) -> Iterator[Env]:
    env = Env(tmp_path, ReplayProvider())
    yield env
    env.store.close()


# ---------------------------------------------------------------- log patterns (ADR-0014)


@pytest.mark.parametrize(("switch", "version"), [(True, "incident.v2"), (False, "incident.v1")])
def test_log_patterns_reach_the_model_only_with_the_switch(
    tmp_path: Path, switch: bool, version: str, caplog: pytest.LogCaptureFixture
) -> None:
    """From the store to the audit, as core runs: the agents read logs, and the switch decides the rest."""
    config = {
        "agent": {"enabled": True, "logTemplates": {"enabled": True}},
        "remediation": {"grounding": {"logPatterns": switch}},
    }
    env = Env(tmp_path, ReplayProvider(), config=config)
    env.store.save_incidents([{**env.incident, "last_logs": [crash_log()]}])
    with TestClient(env.app) as client:
        ready(client)
        env.record(api_answer(citations=["I1", "L1"] if switch else ["I1"]))
        job = env.finished(client, env.post(client).json()["id"])
        assert (job["state"], job["outcome"], job["prompt_version"]) == ("completed", "ok", version), job
        assert job["analysis"]["prompt_version"] == version
        sent = [i for i in job["pack"]["items"] if i["id"] == "L1"]
        assert [i["source"] for i in sent] == (
            [f"last log of web in {POD} at {crash_log()['at']}"] if switch else []
        )
        [item] = client.get("/api/v1/audit", params={"type": "provider_call"}, headers=AUTH).json()["items"]
        record = item["provider_call"]
        assert record["params"]["prompt_version"] == version
        assert (REASON in record["prompt_redacted"]) is switch
    assert "logPatterns has no effect" not in caplog.text
    env.store.close()


def test_core_says_when_the_switch_has_no_effect(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    config = {"remediation": {"grounding": {"logPatterns": True}}}
    env = Env(tmp_path, ReplayProvider(), config=config)
    env.store.save_incidents([{**env.incident, "last_logs": [crash_log()]}])
    with TestClient(env.app) as client:
        ready(client)
        prepared = env.core.analyses.prepare(env.incident_id)
    assert prepared is not None
    assert prepared.pack.prompt_version == "incident.v1"
    assert "remediation.grounding.logPatterns has no effect" in caplog.text
    env.store.close()


# ---------------------------------------------------------------- S14 end to end


def test_s14_analysis_end_to_end(replay_env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env = replay_env
    caplog.set_level(logging.DEBUG)
    with TestClient(env.app) as client:
        ready(client)
        sha = env.record(api_answer())
        response = env.post(client)
        assert response.status_code == 202, response.text
        assert response.json()["reused"] is False
        job_id = response.json()["id"]
        assert job_id.startswith("a_")
        assert len(job_id) == 18
        assert response.headers["location"] == f"/api/v1/analyses/{job_id}"

        job = env.finished(client, job_id)
        assert (job["state"], job["outcome"], job["error"]) == ("completed", "ok", None), job
        assert (job["incident_id"], job["trigger"], job["requested_by"]) == (
            env.incident_id,
            "request",
            "token",
        )
        # The job keeps the model it asked for; the analysis names the model the server answered with.
        assert (job["provider"], job["model"], job["prompt_version"]) == ("replay", "replay", "incident.v1")
        assert job["analysis"]["model"] == "recorded-model"
        assert job["pack_sha256"] == sha
        assert job["provider_calls"] == 1
        assert [(c["name"], c["status"]) for c in job["checks"]] == [
            ("schema", "pass"),
            ("citations", "pass"),
        ]
        assert [i["id"] for i in job["pack"]["items"]] == [
            "I1",
            "S1",
            "C1",
            "G1",
            "G2",
            "G3",
            "G4",
            "G5",
            "G6",
        ]
        assert "text_or_yaml" not in str(job["pack"])

        analysis = job["analysis"]
        assert analysis["id"] == job_id
        assert analysis["citations"] == ["I1", "C1", "S1"]  # the change record is cited
        rollback, manual = analysis["actions"]
        assert (rollback["kind"], rollback["change_id"], rollback["patch_source"]) == (
            "rollback",
            S14_CHANGE_ID,
            "computed",
        )
        assert rollback["patch"]["target"] == {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "namespace": "s14",
            "name": "s14-web",
        }
        assert rollback["patch"]["body"][-1] == {
            "op": "replace",
            "path": "/spec/template/spec/containers/0/image",
            "value": "kind-registry:5000/s14-web:v1",
        }
        assert rollback["validation"]["valid"] is True
        assert rollback["validation"]["steps"][-1]["status"] == "skipped"
        assert manual["validation"] is None

        # The incident lists the analysis; its own rollback proposal is the same patch.
        detail = client.get(f"/api/v1/incidents/{env.incident_id}", headers=AUTH).json()
        assert detail["analyses"] == [job_id]
        assert detail["changes"][0]["rollback"]["patch"] == rollback["patch"]
        listed = client.get("/api/v1/incidents", headers=AUTH).json()["items"]
        assert listed[0]["analyses"] == [job_id]

        audit = client.get("/api/v1/audit", params={"type": "provider_call"}, headers=AUTH).json()
        [item] = audit["items"]
        record = item["provider_call"]
        assert (record["kind"], record["analysis_id"], record["suggestion_id"]) == (
            "incident_analysis",
            job_id,
            None,
        )
        assert (record["outcome"], record["model"], record["prompt_sha256"]) == ("ok", "recorded-model", sha)
        assert record["params"]["prompt_version"] == "incident.v1"
        assert (record["tokens_in"], record["tokens_out"], record["cost_usd"]) == (2400, 300, None)
        assert record["response"] == as_content(api_answer())
        prompt = record["prompt_redacted"]
        assert prompt.startswith("### system\nYou are the incident assistant of KubePulse")
        for secret in (ENV_CANARY, CM_CANARY, "worker-1", "worker-2"):
            assert secret not in prompt, secret
        assert "HOST_1" in prompt
        actions = client.get("/api/v1/audit", params={"type": "action"}, headers=AUTH).json()["items"]
        [request] = [a["action"] for a in actions if a["action"]["action"] == "incident.analysis.request"]
        assert request["target"] == f"Incident/{env.incident_id}"
        assert request["detail"] == {"analysis_id": job_id, "reused": False, "provider": "replay"}

        events = env.events()
        assert [(e["id"], e["state"], e["outcome"]) for e in events] == [
            (job_id, "queued", None),
            (job_id, "running", None),
            (job_id, "completed", "ok"),
        ]
        assert all(set(e) == {"id", "incident_id", "state", "outcome"} for e in events)
        env.core.broadcaster.close()
        stream = client.get(
            "/api/v1/stream", headers={**AUTH, "Last-Event-ID": f"{env.core.broadcaster.boot}-0"}
        )
        assert stream.text.count("event: analysis.updated") == 3

    # Logs carry ids and hashes, never the prompt, the answer or the reverse map.
    assert "HOST_1" not in caplog.text
    assert "kind-registry:5000/s14-web:v1" not in caplog.text


def test_the_same_evidence_is_analysed_once(replay_env: Env) -> None:
    env = replay_env
    with TestClient(env.app) as client:
        ready(client)
        env.record(api_answer())
        first = env.post(client).json()["id"]
        env.finished(client, first)
        again = env.post(client)
        assert again.status_code == 200
        assert again.json() == {"id": first, "reused": True}
        assert again.headers["location"] == f"/api/v1/analyses/{first}"
        assert len(env.provider.calls) == 1  # type: ignore[attr-defined]
        detail = client.get(f"/api/v1/incidents/{env.incident_id}", headers=AUTH).json()
        assert detail["analyses"] == [first]
        actions = client.get("/api/v1/audit", params={"type": "action"}, headers=AUTH).json()["items"]
        reused = [
            a["action"]["detail"]["reused"] for a in actions if a["action"]["action"].startswith("incident.")
        ]
        assert sorted(reused) == [False, True]
        # New evidence (here: the incident's severity) gives a new pack and a new analysis.
        env.store.save_incidents([{**env.incident, "severity": "critical"}])
        env.record(api_answer())
        fresh = env.post(client)
        assert fresh.status_code == 202
        assert fresh.json()["id"] != first
        env.finished(client, fresh.json()["id"])
        assert client.get(f"/api/v1/incidents/{env.incident_id}", headers=AUTH).json()["analyses"] == [
            first,
            fresh.json()["id"],
        ]


def test_rejected_and_failed_analyses_are_stored_listed_and_audited(replay_env: Env) -> None:
    env = replay_env
    with TestClient(env.app) as client:
        ready(client)
        failed = env.finished(client, env.post(client).json()["id"])  # no recording yet
        assert (failed["state"], failed["outcome"], failed["analysis"]) == ("failed", None, None)
        assert failed["error"].startswith("no_recording:")
        assert failed["provider_calls"] == 1
        assert failed["pack"]["items"][0]["id"] == "I1"
        [call] = env.store.list_provider_calls(analysis_id=failed["id"])
        assert (call["outcome"], call["response"]) == ("no_recording", None)

        env.record(api_answer(citations=["I1", "C9"]))  # invented evidence
        rejected = env.finished(client, env.post(client).json()["id"])  # a failed one is retried
        assert rejected["id"] != failed["id"]
        assert (rejected["state"], rejected["outcome"], rejected["analysis"]) == (
            "completed",
            "rejected",
            None,
        )
        assert rejected["checks"][1]["detail"].startswith("unknown_citation: C9")
        assert [e["outcome"] for e in env.events() if e["state"] == "completed"] == ["rejected"]
        retried = env.post(client)
        assert retried.status_code == 202  # a rejected one is retried too
        detail = client.get(f"/api/v1/incidents/{env.incident_id}", headers=AUTH).json()
        assert detail["analyses"][:2] == [failed["id"], rejected["id"]]


# ---------------------------------------------------------------- limits


def test_limits_per_incident_409_and_total_429(tmp_path: Path) -> None:
    env = Env(
        tmp_path, Blocking(), config={"remediation": {"limits": {"concurrentJobs": 1, "perFinding": 1}}}
    )
    second = {**env.incident, "id": "i_00000000000000ff"}
    env.store.save_incidents([second])
    with TestClient(env.app) as client:
        ready(client)
        first = env.post(client)
        assert first.status_code == 202
        first_id = first.json()["id"]
        poll(lambda: client.get(f"/api/v1/analyses/{first_id}", headers=AUTH).json()["state"] == "running")
        same = env.post(client)
        assert (same.status_code, same.json()) == (200, {"id": first_id, "reused": True})
        env.store.save_incidents([{**env.incident, "severity": "critical"}])  # other evidence
        busy = env.post(client)
        assert busy.status_code == 409
        assert busy.json()["type"].endswith("/analysis-in-progress")
        assert busy.json()["analysis_id"] == first_id
        total = env.post(client, "i_00000000000000ff")
        assert total.status_code == 429
        assert total.json()["type"].endswith("/too-many-jobs")
        assert total.headers["retry-after"] == "10"
    # Leaving the client stops core: running jobs are stored as interrupted, never left running.
    job = env.store.get_analysis(first_id)
    assert job is not None
    assert (job["state"], job["error"]) == ("failed", "interrupted: core stopped")
    env.store.close()


def test_start_up_fails_analyses_a_crashed_process_left_running(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider())
    env.store.start_analysis(
        analysis_id="a_00000000000000aa",
        incident_id=env.incident_id,
        provider="replay",
        model="replay",
        prompt_version="incident.v1",
        prompt_sha256="0" * 64,
        trigger="request",
        requested_by="token",
        request_id=None,
        owner="crashed-replica",
        pack=None,
        per_incident=1,
        concurrent=4,
        stale_before="1970-01-01T00:00:00Z",
    )
    with TestClient(env.app) as client:
        ready(client)
        job = env.store.get_analysis("a_00000000000000aa")
        assert job is not None
        assert (job["state"], job["error"]) == ("failed", "interrupted")
        assert {
            "id": "a_00000000000000aa",
            "incident_id": env.incident_id,
            "state": "failed",
            "outcome": None,
        } in (env.events())
    env.store.close()


# ---------------------------------------------------------------- refusals


def test_writes_are_disabled_in_auth_mode_none(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider(), auth="none")
    with TestClient(env.app) as client:
        response = client.post(f"/api/v1/incidents/{env.incident_id}/analysis", json={})
        assert response.status_code == 403
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["type"].endswith("/writes-disabled")
        assert client.get("/api/v1/analyses/a_0000000000000000").status_code == 404
    assert env.store.list_analyses(env.incident_id) == []
    env.store.close()


@pytest.mark.parametrize(
    ("config", "problem"),
    [
        ({"incidents": {"enabled": False, "explain": "off"}}, "analysis-disabled"),
        ({"remediation": {"mode": "none"}}, "remediation-disabled"),
    ],
    ids=["explain-off", "provider-off"],
)
def test_analysis_off_answers_a_clear_problem(tmp_path: Path, config: dict[str, Any], problem: str) -> None:
    env = Env(tmp_path, ReplayProvider(), config=config)
    with TestClient(env.app) as client:
        response = env.post(client)
        assert response.status_code == 403
        body = response.json()
        assert body["type"].endswith(f"/{problem}")
        assert (
            "incidents.explain is off" if problem == "analysis-disabled" else "remediation.mode is none"
        ) in (body["detail"])
    assert env.store.list_analyses(env.incident_id) == []
    env.store.close()


def test_bad_requests(replay_env: Env) -> None:
    env = replay_env
    with TestClient(env.app) as client:
        ready(client)
        assert env.post(client, "i_ffffffffffffffff").status_code == 404
        assert env.post(client, "i_ffffffffffffffff").json()["type"].endswith("/not-found")
        assert env.post(client, "not-an-incident").status_code == 422
        unknown = env.post(client, provider="anthropic")
        assert unknown.status_code == 400
        assert unknown.json()["type"].endswith("/invalid-parameter")
        assert "anthropic" not in unknown.text
        assert env.post(client, apply=True).status_code == 422
        assert client.get("/api/v1/analyses/a_0000000000000000", headers=AUTH).status_code == 404
        assert client.get("/api/v1/analyses/s_0000000000000000", headers=AUTH).status_code == 422
        assert client.get("/api/v1/analyses/a_xyz", headers=AUTH).status_code == 422
        assert client.post(f"/api/v1/incidents/{env.incident_id}/analysis", json={}).status_code == 401
    assert env.store.list_analyses(env.incident_id) == []


def test_a_job_on_a_cache_that_is_not_synced_is_refused(tmp_path: Path) -> None:
    from kubepulse.remediation.jobs import JobRefused

    env = Env(tmp_path, ReplayProvider())

    async def scenario() -> None:
        # Core is not started: discovery has not run, so the cache is not synced.
        with pytest.raises(JobRefused, match="not synced") as info:
            await env.core.analyses.submit(env.incident_id, provider=None, actor="t", request_id=None)
        assert (info.value.status, info.value.problem_type) == (503, "cache-not-synced")

    asyncio.run(scenario())
    env.store.close()


# ---------------------------------------------------------------- automatic analyses


def test_explain_auto_analyses_a_high_incident_once(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider(), config={"incidents": {"enabled": False, "explain": "auto"}})
    with TestClient(env.app) as client:
        ready(client)
        env.record(api_answer())
        base = {"id": env.incident_id, "entity_kind": "workload", "entity": "apps/Deployment/s14/s14-web"}
        # The controller publishes from its worker thread; a medium incident starts nothing.
        env.core._incident_event("incident.opened", {**base, "type": "image_pull", "severity": "medium"})
        env.core._incident_event(
            "incident.updated", {**base, "type": "image_pull", "severity": "high", "fields": ["affected"]}
        )
        time.sleep(0.3)
        assert env.store.list_analyses(env.incident_id) == []
        env.core._incident_event(
            "incident.updated", {**base, "type": "image_pull", "severity": "high", "fields": ["severity"]}
        )
        poll(lambda: len(env.store.list_analyses(env.incident_id)) == 1)
        [job] = env.store.list_analyses(env.incident_id)
        assert (job["trigger"], job["requested_by"]) == ("auto", "auto")
        env.finished(client, job["id"])
        # It already has an analysis: a re-open does not start another.
        env.core._incident_event("incident.opened", {**base, "type": "image_pull", "severity": "critical"})
        time.sleep(0.3)
        assert len(env.store.list_analyses(env.incident_id)) == 1
        assert any(
            e["action"] == "incident.analysis.request" and e["actor"] == "auto"
            for e in env.store.list_audit()
        )
    env.store.close()


def test_openapi_documents_the_analysis_routes(replay_env: Env) -> None:
    with TestClient(replay_env.app) as client:
        document = client.get("/api/openapi.json").json()
    paths = document["paths"]
    post = paths["/api/v1/incidents/{incident_id}/analysis"]["post"]
    assert {"200", "202", "403", "409", "422", "429", "503"} <= set(post["responses"])
    assert "/api/v1/analyses/{analysis_id}" in paths
    assert {"AnalysisJob", "IncidentAnalysis", "AnalysisAction", "AnalysisCreated"} <= set(
        document["components"]["schemas"]
    )

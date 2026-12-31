"""`POST /findings/{id}/remediations`, `GET /remediations/{id}`, `GET /audit` (api.md, "Remediation jobs").

The S1 finding end to end through `ReplayProvider`: the pack built from core's cache, the replayed
call, validation, the store, the API, SSE `remediation.updated` and the ProviderCall audit record.
Plus auth (403 in mode `none`), `remediation.mode: none`, the limits (409, 429), failures that stay
listed, and jobs interrupted by a stop. No cluster and no network: a fake API server and recordings.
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

from fixfixtures import Answers
from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.remediation.jobs import JobRefused, RemediationJobs
from kubepulse.remediation.metrics import SECOND_TRIES
from kubepulse.remediation.openai_compatible import OpenAICompatibleProvider
from kubepulse.remediation.provider import (
    AttemptSink,
    JsonSchema,
    LLMProvider,
    Message,
    ProviderError,
    ProviderResult,
)
from kubepulse.remediation.replay import Recording, ReplayProvider
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.settings import Settings, parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient
from openaistub import Reply, StubProvider, error
from remediationfixtures import (
    CONTROL_PLANE_SELECTOR,
    S1_PROMPT_SHA256,
    S1_REPLAY,
    S1_UNGROUNDED_PROMPT_SHA256,
    SECRETS_BY_POSITION,
    as_content,
    credential_workload,
    s1_answer,
    s1_finding,
    s1_objects,
    s1_patch,
)

TOKEN = "s3cr3t-remediation-token"  # noqa: S105 - test token
AUTH = {"Authorization": f"Bearer {TOKEN}"}
S1_FINDING_ID = "f_6022f649b35e7ade"
S1_KEY = "crd.projectcalico.org/BGPPeer//peer-with-route-reflectors"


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


class Env:
    def __init__(
        self,
        tmp_path: Path,
        provider: LLMProvider,
        *,
        auth: str = "token",
        config: dict[str, Any] | None = None,
        findings: Sequence[dict[str, Any]] = (),
        extra_objects: Sequence[dict[str, Any]] = (),
    ) -> None:
        self.fake = FakeKubeClient([*s1_objects(), *extra_objects], extra_resources=KUBEPULSE_CRDS)
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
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
        self.settings: Settings = parse_settings({"agent": {"enabled": False}, **(config or {})})
        self.core = CoreService(self.settings, options, self.fake, self.store, kb)
        jobs: RemediationJobs = self.core.remediations
        jobs.providers = {provider.name: provider}
        jobs.default_provider = provider.name
        self.provider = provider
        self.app = create_app(self.core, Authenticator("token" if auth == "token" else "none", token_file))
        self.store.record_run("ua-s1", [s1_finding(), *findings])

    def post(self, client: TestClient, finding_id: str = S1_FINDING_ID, **body: Any) -> Any:
        return client.post(f"/api/v1/findings/{finding_id}/remediations", json=body, headers=AUTH)

    def finished(self, client: TestClient, job_id: str) -> dict[str, Any]:
        def done() -> bool:
            state = client.get(f"/api/v1/remediations/{job_id}", headers=AUTH).json()["state"]
            return state in ("completed", "failed")

        poll(done)
        doc: dict[str, Any] = client.get(f"/api/v1/remediations/{job_id}", headers=AUTH).json()
        return doc


def ready(client: TestClient) -> None:
    poll(lambda: client.get("/readyz").status_code == 200)


def other_finding(fid: str, name: str) -> dict[str, Any]:
    doc = s1_finding()
    doc["id"] = fid
    doc["object"] = {**doc["object"], "name": name}
    return doc


@pytest.fixture
def replay_env(tmp_path: Path) -> Iterator[Env]:
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY))
    yield env
    env.store.close()


# ---------------------------------------------------------------- S1 end to end


def test_s1_end_to_end(replay_env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env = replay_env
    caplog.set_level(logging.DEBUG)
    with TestClient(env.app) as client:
        ready(client)
        response = env.post(client)
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        assert job_id.startswith("s_")
        assert response.headers["location"] == f"/api/v1/remediations/{job_id}"

        job = env.finished(client, job_id)
        assert job["state"] == "completed", job
        assert job["error"] is None
        assert (job["provider_calls"], job["tries"]) == (1, 1)
        assert (job["provider"], job["model"], job["grounded"]) == ("replay", "recorded-model", True)
        assert job["prompt_version"] == "remediate.v1"
        assert job["requested_by"] == "token"
        suggestion = job["suggestion"]
        assert suggestion["id"] == job_id
        assert suggestion["finding_id"] == S1_FINDING_ID
        assert suggestion["status"] == "ok"
        assert suggestion["patch"] == {
            "format": "json-patch",
            "target": {
                "apiVersion": "crd.projectcalico.org/v1",
                "kind": "BGPPeer",
                "namespace": None,
                "name": "peer-with-route-reflectors",
            },
            "body": [{"op": "replace", "path": "/spec/peerSelector", "value": CONTROL_PLANE_SELECTOR}],
        }
        assert suggestion["citations"] == ["F1", "K1", "G1", "G2"]
        assert "cp-1" in suggestion["probable_cause"]  # re-hydrated for the people reading it
        validation = job["validation"]
        assert validation["valid"] is True
        assert validation["unsafe"] == []
        assert validation["suggestion_id"] == job_id
        assert [(s["name"], s["status"]) for s in validation["steps"]] == [
            ("schema", "pass"),
            ("evidence", "pass"),
            ("effect", "pass"),
            ("kubeconform", "skipped"),
            ("dry_run", "skipped"),
            ("policy", "skipped"),
            ("sandbox", "skipped"),
        ]
        assert [(i["id"], i["source"]) for i in job["pack"]["items"]] == [
            ("F1", f"finding {S1_FINDING_ID}"),
            ("K1", "kb k8s-1.24-kubeadm-master-label-removed"),
            ("G1", f"object {S1_KEY}"),
            ("G2", "nodes cp-1"),
            ("G3", "object crd.projectcalico.org/BGPConfiguration//default"),
            *[
                (
                    f"R{n}",
                    f"https://github.com/kubernetes/kubernetes/blob/master/CHANGELOG/CHANGELOG-1.24.md#{a}",
                )
                for n, a in ((1, "v1240"), (2, "v1241"), (3, "v1240"))
            ],
        ]
        assert "text_or_yaml" not in str(job["pack"])

        # The replay answered by prompt hash: the cache gives the same prompt as the fixture.
        assert env.provider.calls == [S1_PROMPT_SHA256]  # type: ignore[attr-defined]

        detail = client.get(f"/api/v1/findings/{S1_FINDING_ID}", headers=AUTH).json()
        assert [r["id"] for r in detail["remediations"]] == [job_id]
        assert detail["remediations"][0]["validation"]["valid"] is True

        audit = client.get("/api/v1/audit", params={"type": "provider_call"}, headers=AUTH).json()
        [item] = audit["items"]
        record = item["provider_call"]
        assert item["type"] == "provider_call"
        assert item["ref"] == record["id"]
        assert item["action"] is None
        assert record["prompt_sha256"] == S1_PROMPT_SHA256
        assert record["suggestion_id"] == job_id
        assert (record["provider"], record["model"], record["outcome"]) == ("replay", "recorded-model", "ok")
        assert (record["tokens_in"], record["tokens_out"], record["cost_usd"]) == (1630, 310, None)
        assert record["params"] == {
            "temperature": 0.2,
            "max_tokens": 1500,
            "seed": None,
            "structured_output": True,
            "prompt_version": "remediate.v1",
            "attempt": 1,
            "try": 1,
        }
        assert record["response"] == as_content(s1_answer())
        assert "HOST_1" in record["prompt_redacted"]
        assert "cp-1" not in record["prompt_redacted"]
        assert record["prompt_redacted"].startswith("### system\n")
        actions = client.get("/api/v1/audit", params={"type": "action"}, headers=AUTH).json()["items"]
        [request] = [a["action"] for a in actions if a["action"]["action"] == "remediation.request"]
        assert request["target"] == f"Finding/{S1_FINDING_ID}"
        assert request["detail"] == {"remediation_id": job_id, "grounded": True, "provider": "replay"}

        timeline = client.get("/api/v1/timeline", params={"types": "remediation"}, headers=AUTH).json()
        [entry] = timeline["items"]
        assert (entry["type"], entry["ref"], entry["object"]) == ("remediation", job_id, S1_KEY)
        # Not a bare "valid": in-cluster only schema and evidence ran (ADR-0010).
        assert (
            entry["title"]
            == "suggestion for BGPPeer peer-with-route-reflectors: schema and evidence checks passed"
        )

        events = [e for e in env.core.broadcaster.replay("elsewhere-0") if e.type == "remediation.updated"]
        assert [(e.data["id"], e.data["state"], e.data["valid"]) for e in events] == [
            (job_id, "queued", None),
            (job_id, "running", None),
            (job_id, "completed", True),
        ]
        fields = {"id", "finding_id", "state", "valid", "pull_request_state"}
        assert all(set(e.data) == fields for e in events)
        assert all(e.data["pull_request_state"] is None for e in events)  # no pull request asked for
        env.core.broadcaster.close()
        stream = client.get(
            "/api/v1/stream", headers={**AUTH, "Last-Event-ID": f"{env.core.broadcaster.boot}-0"}
        )
        assert stream.text.count("event: remediation.updated") == 3

    # Logs carry ids and hashes, never the prompt, the answer or the reverse map.
    assert "peerSelector" not in caplog.text
    assert "HOST_1" not in caplog.text
    assert as_content(s1_answer())[:40] not in caplog.text


def test_ungrounded_baseline_uses_f1_and_the_object_only(tmp_path: Path) -> None:
    answer = s1_answer(citations=["F1", "G1"])
    env = Env(tmp_path, ReplayProvider({S1_UNGROUNDED_PROMPT_SHA256: Recording(as_content(answer))}))
    with TestClient(env.app) as client:
        ready(client)
        response = env.post(client, grounded=False)
        assert response.status_code == 202, response.text
        job = env.finished(client, response.json()["id"])
    assert job["grounded"] is False
    assert job["suggestion"]["grounded"] is False
    assert [i["id"] for i in job["pack"]["items"]] == ["F1", "G1"]
    # The ungrounded pack has no K1 or G2: the control-plane label key is not grounded.
    evidence = next(s for s in job["validation"]["steps"] if s["name"] == "evidence")
    assert evidence["status"] == "fail"
    assert "node-role.kubernetes.io/control-plane" in evidence["detail"]
    assert job["validation"]["valid"] is False
    env.store.close()


SAME = s1_answer(  # a check stops it: the selector already reads like this
    patch=s1_patch(
        [{"op": "replace", "path": "/spec/peerSelector", "value": "has(node-role.kubernetes.io/master)"}]
    )
)


ASK_TWICE = {"remediation": {"suggest": {"secondTry": "reason"}}}


@pytest.mark.parametrize(
    ("second", "valid", "result"),
    [(s1_answer(), True, "valid"), (ProviderError("timeout", "too slow"), False, "no_answer")],
)
def test_a_second_try_is_stored_and_audited(tmp_path: Path, second: Any, valid: bool, result: str) -> None:
    count = SECOND_TRIES.labels(result=result)
    before = count._value.get()
    provider = Answers(SAME, second)
    env = Env(tmp_path, provider, config=ASK_TWICE)
    with TestClient(env.app) as client:
        ready(client)
        job = env.finished(client, env.post(client).json()["id"])
        audit = client.get("/api/v1/audit", params={"type": "provider_call"}, headers=AUTH).json()["items"]
    assert (job["state"], job["error"]) == ("completed", None)
    assert (job["tries"], job["provider_calls"], job["validation"]["valid"]) == (2, 2, valid)
    assert job["prompt_version"] == "remediate.v1"
    # The API has the number of tries and nothing more about them; the store has both answers.
    assert not {"tries", "first_objection"} & set(job["suggestion"])
    first, last = env.store.remediation_tries(job["id"])
    assert (first["counts"], last["counts"]) == (not valid, valid)
    assert first["suggestion"]["patch"] == SAME["patch"]
    assert [s["name"] for s in first["validation"]["steps"] if s["status"] == "fail"] == ["effect"]
    assert job["suggestion"]["patch"] == (last if valid else first)["suggestion"]["patch"]
    assert (last["error"] or "").startswith("" if valid else "timeout")
    calls = {a["provider_call"]["params"]["try"]: a["provider_call"] for a in audit}
    assert calls[2]["params"]["prompt_version"] == "again.v1"
    assert calls[1]["response"] in calls[2]["prompt_redacted"]
    assert {c["suggestion_id"] for c in calls.values()} == {job["id"]}
    assert count._value.get() == before + 1
    env.store.close()


def test_the_second_try_is_off_by_default(tmp_path: Path) -> None:
    provider = Answers(SAME, s1_answer())
    env = Env(tmp_path, provider)
    with TestClient(env.app) as client:
        ready(client)
        job = env.finished(client, env.post(client).json()["id"])
    assert (job["tries"], len(provider.asked), job["validation"]["valid"]) == (1, 1, False)
    env.store.close()


def test_the_time_limit_of_the_job_covers_both_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job may take 60 s, and one answer up to 120 s (`provider.timeoutSeconds`)."""
    monkeypatch.setattr(RemediationJobs, "deadline_seconds", lambda _: 60.0)
    provider = Answers(SAME, s1_answer())
    env = Env(tmp_path, provider, config=ASK_TWICE)
    with TestClient(env.app) as client:
        ready(client)
        job = env.finished(client, env.post(client).json()["id"])
    assert (job["state"], job["tries"], len(provider.asked)) == ("completed", 1, 1)
    env.store.close()


def test_the_first_answer_is_stored_before_the_second_question_is_sent(tmp_path: Path) -> None:
    class Stuck(Answers):
        async def complete(self, *args: Any, **kwargs: Any) -> ProviderResult:
            if self.asked:
                await asyncio.Event().wait()
            return await super().complete(*args, **kwargs)

    env = Env(tmp_path, Stuck(SAME), config=ASK_TWICE)
    with TestClient(env.app) as client:
        ready(client)
        job_id = env.post(client).json()["id"]
        poll(lambda: len(env.store.remediation_tries(job_id)) == 1)
    job = env.store.get_remediation(job_id)
    assert job is not None
    assert (job["state"], job["error"]) == ("failed", "interrupted: core stopped")
    [first] = env.store.remediation_tries(job_id)
    assert first["suggestion"]["patch"] == SAME["patch"]
    env.store.close()


def test_a_provider_failure_is_stored_listed_and_audited(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider())  # no recording: the provider gives no answer
    with TestClient(env.app) as client:
        ready(client)
        job_id = env.post(client).json()["id"]
        job = env.finished(client, job_id)
        assert job["state"] == "failed"
        assert job["error"].startswith("no_recording:")
        assert job["suggestion"] is None
        assert job["validation"] is None
        assert job["pack"]["items"][0]["id"] == "F1"
        assert job["provider_calls"] == 1
        [item] = client.get("/api/v1/audit", params={"type": "provider_call"}, headers=AUTH).json()["items"]
        assert item["provider_call"]["outcome"] == "no_recording"
        assert item["provider_call"]["response"] is None
        listed = client.get(f"/api/v1/findings/{S1_FINDING_ID}", headers=AUTH).json()["remediations"]
        assert [r["state"] for r in listed] == ["failed"]
        timeline = client.get("/api/v1/timeline", params={"types": "remediation"}, headers=AUTH).json()
        assert timeline["items"][0]["title"].endswith(": failed")
    env.store.close()


def test_credentials_by_position_never_reach_the_audit_row(tmp_path: Path) -> None:
    # Review blocker: flag values and probe headers of a pack object stay out of the stored prompt.
    env = Env(tmp_path, ReplayProvider(), extra_objects=[credential_workload()])
    with TestClient(env.app) as client:
        ready(client)
        job = env.finished(client, env.post(client).json()["id"])
        assert any(i["source"].endswith("Deployment/monitoring/rr-exporter") for i in job["pack"]["items"])
    [record] = env.store.list_provider_calls(suggestion_id=job["id"])
    assert "--password" in record["prompt_redacted"]
    for secret in SECRETS_BY_POSITION:
        assert secret not in record["prompt_redacted"], secret
    env.store.close()


# ---------------------------------------------------------------- audit survives failures (review finding 2)


def audit_rows(env: Env, job_id: str) -> list[dict[str, Any]]:
    return env.store.list_provider_calls(suggestion_id=job_id)


def test_a_validation_crash_fails_the_job_and_keeps_its_audit_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*args: Any, **kwargs: Any) -> Any:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("kubepulse.remediation.engine.run_chain", crash)
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY))
    with TestClient(env.app) as client:
        ready(client)
        job = env.finished(client, env.post(client).json()["id"])
    assert job["state"] == "failed"
    assert job["error"] == "validation: internal error (RecursionError)"
    assert job["provider_calls"] == 1
    assert job["pack"] is not None
    assert [r["outcome"] for r in audit_rows(env, job["id"])] == ["ok"]
    env.store.close()


def test_a_deeply_nested_answer_is_a_schema_failure_with_its_audit_row(tmp_path: Path) -> None:
    deep = '{"status": ' + "[" * 100_000 + "]" * 100_000 + "}"
    env = Env(tmp_path, ReplayProvider({S1_PROMPT_SHA256: Recording(deep)}))
    with TestClient(env.app) as client:
        ready(client)
        job = env.finished(client, env.post(client).json()["id"])
    assert job["state"] == "completed", job["error"]
    assert job["validation"]["valid"] is False
    schema = job["validation"]["steps"][0]
    assert (schema["name"], schema["status"]) == ("schema", "fail")
    assert "nests deeper than 64 levels" in schema["detail"]
    assert len(audit_rows(env, job["id"])) == 1
    env.store.close()


def stuck_backoff_provider(base_url: str) -> OpenAICompatibleProvider:
    async def never(_: float) -> None:
        await asyncio.Event().wait()

    return OpenAICompatibleProvider(
        base_url=base_url, model="stub-model", timeout_seconds=30, sleep=never, trust_env=False
    )


def test_a_stop_during_the_429_backoff_keeps_one_audit_row_per_sent_request(tmp_path: Path) -> None:
    with StubProvider([error(429)]) as stub:
        env = Env(tmp_path, stuck_backoff_provider(stub.base_url))
        with TestClient(env.app) as client:
            ready(client)
            job_id = env.post(client).json()["id"]
            poll(lambda: len(audit_rows(env, job_id)) == 1)
        # Leaving the client stops core and cancels the job in its backoff sleep.
        requests = len(stub.requests)
    job = env.store.get_remediation(job_id)
    assert job is not None
    assert (job["state"], job["error"]) == ("failed", "interrupted: core stopped")
    rows = audit_rows(env, job_id)
    assert [r["outcome"] for r in rows] == ["http_429"]
    assert requests == len(rows) == job["provider_calls"] == 1
    env.store.close()


def test_a_stop_during_a_request_audits_it_as_cancelled(tmp_path: Path) -> None:
    with StubProvider([Reply(200, b"{}", delay=10.0)]) as stub:
        env = Env(tmp_path, stuck_backoff_provider(stub.base_url))
        with TestClient(env.app) as client:
            ready(client)
            job_id = env.post(client).json()["id"]
            poll(lambda: len(stub.requests) == 1)
    rows = audit_rows(env, job_id)
    assert [(r["outcome"], r["params"]["attempt"]) for r in rows] == [("cancelled", 1)]
    assert rows[0]["response"] is None
    env.store.close()


def test_the_pack_is_stored_once_built(tmp_path: Path) -> None:
    # Review finding 12: `pack` is set while the job runs, not only when it finishes.
    env = Env(tmp_path, Blocking())
    with TestClient(env.app) as client:
        ready(client)
        job_id = env.post(client).json()["id"]
        poll(lambda: client.get(f"/api/v1/remediations/{job_id}", headers=AUTH).json()["pack"] is not None)
        job = client.get(f"/api/v1/remediations/{job_id}", headers=AUTH).json()
        assert job["state"] == "running"
        assert [i["id"] for i in job["pack"]["items"]][:2] == ["F1", "K1"]
    env.store.close()


# ---------------------------------------------------------------- stale jobs (review finding 5)


def leave_job_running(env: Env, job_id: str, *, clock: str | None = None) -> None:
    """A job a crashed process left running (optionally last updated at `clock`)."""
    store = Store(env.store.engine, clock=lambda: clock) if clock else env.store
    store.start_remediation(
        remediation_id=job_id,
        finding_id=S1_FINDING_ID,
        grounded=True,
        provider="replay",
        model="m",
        prompt_version="remediate.v1",
        requested_by="token",
        request_id=None,
        owner="crashed-replica",
        per_finding=1,
        concurrent=4,
        stale_before="1970-01-01T00:00:00Z",
    )
    store.update_remediation(job_id, state="running")


def test_start_up_fails_jobs_a_crashed_process_left_running(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY))
    leave_job_running(env, "s_crashed000000001")  # updated just now: not past its deadline
    with TestClient(env.app) as client:
        ready(client)
        job = env.store.get_remediation("s_crashed000000001")
        assert job is not None
        assert (job["state"], job["error"]) == ("failed", "interrupted")
        events = [
            e.data for e in env.core.broadcaster.replay("elsewhere-0") if e.type == "remediation.updated"
        ]
        assert {
            "id": "s_crashed000000001",
            "finding_id": S1_FINDING_ID,
            "state": "failed",
            "valid": None,
            "pull_request_state": None,
        } in events
        # "Suggest a fix" works again for the finding: no 409.
        assert env.post(client).status_code == 202
    env.store.close()


def test_the_retention_job_sweeps_jobs_past_their_deadline(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY))
    leave_job_running(env, "s_stale0000000001", clock="2026-01-01T00:00:00Z")
    asyncio.run(env.core.run_retention())
    job = env.store.get_remediation("s_stale0000000001")
    assert job is not None
    assert (job["state"], job["error"]) == ("failed", "interrupted")
    env.store.close()


# ---------------------------------------------------------------- refusals


def test_writes_are_disabled_in_auth_mode_none(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY), auth="none")
    with TestClient(env.app) as client:
        response = client.post(f"/api/v1/findings/{S1_FINDING_ID}/remediations", json={})
        assert response.status_code == 403
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["type"].endswith("/writes-disabled")
        assert client.get("/api/v1/remediations/s_0000000000000000").status_code == 404
        assert client.get("/api/v1/audit").json() == {"items": [], "next_cursor": None}
    assert env.store.list_remediations(S1_FINDING_ID) == []
    env.store.close()


def test_remediation_mode_none_refuses(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY), config={"remediation": {"mode": "none"}})
    with TestClient(env.app) as client:
        response = env.post(client)
        assert response.status_code == 403
        assert response.json()["type"].endswith("/remediation-disabled")
    env.store.close()


def test_bad_requests(replay_env: Env) -> None:
    with TestClient(replay_env.app) as client:
        ready(client)
        missing = replay_env.post(client, finding_id="f_missing")
        assert missing.status_code == 404
        assert missing.json()["type"].endswith("/not-found")
        unknown = replay_env.post(client, provider="anthropic")
        assert unknown.status_code == 400
        assert unknown.json()["type"].endswith("/invalid-parameter")
        assert "anthropic" not in unknown.text
        extra = replay_env.post(client, grounded=True, apply=True)
        assert extra.status_code == 422
        assert client.get("/api/v1/remediations/s_missing", headers=AUTH).status_code == 404
        bad_cursor = client.get("/api/v1/audit", params={"cursor": "!!"}, headers=AUTH)
        assert bad_cursor.status_code == 400
        bad_type = client.get("/api/v1/audit", params={"type": "secrets"}, headers=AUTH)
        assert bad_type.status_code == 400
        reversed_window = client.get(
            "/api/v1/audit",
            params={"from": "2026-12-16T10:00:00Z", "to": "2026-12-15T10:00:00Z"},
            headers=AUTH,
        )
        assert reversed_window.status_code == 400
        unauthorized = client.post(f"/api/v1/findings/{S1_FINDING_ID}/remediations", json={})
        assert unauthorized.status_code == 401


def test_limits_per_finding_409_and_total_429(tmp_path: Path) -> None:
    env = Env(
        tmp_path,
        Blocking(),
        config={"remediation": {"limits": {"concurrentJobs": 2, "perFinding": 1}}},
        findings=[other_finding("f_b", "peer-b"), other_finding("f_c", "peer-c")],
    )
    with TestClient(env.app) as client:
        ready(client)
        first = env.post(client)
        assert first.status_code == 202
        first_id = first.json()["id"]
        again = env.post(client)
        assert again.status_code == 409
        assert again.json()["type"].endswith("/remediation-in-progress")
        assert again.json()["remediation_id"] == first_id
        assert env.post(client, finding_id="f_b").status_code == 202
        third = env.post(client, finding_id="f_c")
        assert third.status_code == 429
        assert third.json()["type"].endswith("/too-many-jobs")
        assert third.headers["retry-after"] == "10"
        poll(
            lambda: client.get(f"/api/v1/remediations/{first_id}", headers=AUTH).json()["state"] == "running"
        )
    # Leaving the client stops core: running jobs are stored as interrupted, never left running.
    job = env.store.get_remediation(first_id)
    assert job is not None
    assert job["state"] == "failed"
    assert job["error"] == "interrupted: core stopped"
    assert {r["state"] for r in env.store.list_remediations("f_b")} == {"failed"}
    env.store.close()


def test_a_job_on_a_cache_that_is_not_synced_is_refused(tmp_path: Path) -> None:
    env = Env(tmp_path, ReplayProvider.load(S1_REPLAY))

    async def scenario() -> None:
        # Core is not started: discovery has not run, so the cache is not synced.
        with pytest.raises(JobRefused, match="not synced") as info:
            await env.core.remediations.submit(
                S1_FINDING_ID, grounded=True, provider=None, actor="t", request_id=None
            )
        assert info.value.status == 503
        assert info.value.problem_type == "cache-not-synced"

    asyncio.run(scenario())
    env.store.close()


def test_openapi_documents_the_remediation_routes(replay_env: Env) -> None:
    with TestClient(replay_env.app) as client:
        paths = client.get("/api/openapi.json").json()["paths"]
    assert {
        "/api/v1/findings/{finding_id}/remediations",
        "/api/v1/remediations/{remediation_id}",
        "/api/v1/remediations/{remediation_id}/pull-request",
        "/api/v1/audit",
    } <= set(paths)
    assert set(paths["/api/v1/remediations/{remediation_id}/pull-request"]) == {"get", "post"}

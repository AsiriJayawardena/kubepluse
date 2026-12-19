"""Provider contract (llm-remediation skill): `openai-compatible` against a local stub server, the
replay double, and the API key file. No network beyond 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from kubepulse.remediation.credentials import ApiKeyFile
from kubepulse.remediation.openai_compatible import OpenAICompatibleProvider
from kubepulse.remediation.provider import Attempt, Message, ProviderError, ProviderResult, prompt_sha256
from kubepulse.remediation.replay import Recording, RecordingProvider, ReplayProvider

from openaistub import Reply, StubProvider, completion, error

MESSAGES: list[Message] = [
    {"role": "system", "content": "Answer with JSON."},
    {"role": "user", "content": '<item id="F1" kind="finding" source="x">\nkb_id: a\n</item>'},
]
SCHEMA = {"type": "object", "required": ["status"], "properties": {"status": {"type": "string"}}}
ANSWER = '{"status": "ok"}'
KEY = "sk-test-0123456789abcdefghijkl"  # a fake key; never a real credential


def provider(
    stub: StubProvider, *, key: str | None = None, timeout: float = 5.0, sleeps: list[float] | None = None
) -> OpenAICompatibleProvider:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return OpenAICompatibleProvider(
        base_url=stub.base_url,
        model="local-model",
        timeout_seconds=timeout,
        api_key=lambda: key,
        sleep=sleep,
        trust_env=False,
    )


def call(p: OpenAICompatibleProvider, *, seed: int | None = 7) -> ProviderResult:
    return asyncio.run(p.complete(MESSAGES, SCHEMA, temperature=0.2, max_tokens=900, seed=seed))


def fails(p: OpenAICompatibleProvider) -> ProviderError:
    with pytest.raises(ProviderError) as info:
        call(p)
    return info.value


def test_structured_output_request_and_usage() -> None:
    with StubProvider([completion(ANSWER)]) as stub:
        p = provider(stub, key=KEY)
        result = call(p)
    assert result.content == ANSWER
    assert result.model == "stub-model"
    assert (result.tokens_in, result.tokens_out) == (1200, 340)
    assert result.structured_output is True
    assert p.structured_output is True
    [attempt] = result.attempts
    assert attempt.outcome == "ok"
    assert attempt.response == ANSWER
    assert attempt.structured_output
    body = stub.requests[0].body
    assert body["model"] == "local-model"
    assert body["messages"] == [dict(m) for m in MESSAGES]
    assert (body["temperature"], body["max_tokens"], body["seed"], body["stream"]) == (0.2, 900, 7, False)
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "kubepulse_suggestion", "schema": SCHEMA, "strict": False},
    }
    assert stub.requests[0].headers["authorization"] == f"Bearer {KEY}"


def test_no_seed_and_no_key_are_left_out() -> None:
    with StubProvider([completion(ANSWER, usage=False)]) as stub:
        result = call(provider(stub), seed=None)
    assert "seed" not in stub.requests[0].body
    assert "authorization" not in stub.requests[0].headers
    assert (result.tokens_in, result.tokens_out) == (None, None)


def test_unsupported_structured_output_falls_back_to_plain_json_once() -> None:
    fenced = f"```json\n{ANSWER}\n```"
    with StubProvider(when_structured=error(400), when_plain=completion(fenced)) as stub:
        p = provider(stub)
        result = call(p)
        assert [a.outcome for a in result.attempts] == ["http_400", "ok"]
        assert [a.structured_output for a in result.attempts] == [True, False]
        assert "response_format" in stub.requests[0].body
        assert "response_format" not in stub.requests[1].body
        assert result.content == fenced
        assert result.structured_output is False
        assert p.structured_output is False
        # The provider remembers: the next call asks for plain JSON straight away.
        again = call(p)
        assert [a.outcome for a in again.attempts] == ["ok"]
        assert len(stub.requests) == 3


def test_a_known_structured_server_does_not_fall_back_on_400() -> None:
    with StubProvider([completion(ANSWER), error(400)]) as stub:
        p = provider(stub)
        call(p)
        err = fails(p)
    assert err.kind == "client"
    assert [a.outcome for a in err.attempts] == ["http_400"]


@pytest.mark.parametrize(
    "reply",
    [
        Reply(200, b"this is not json"),
        Reply(200, b'{"choices": []}'),
        Reply(200, b'{"choices": [{"message": {"content": 42}}]}'),
        Reply(200, b""),
    ],
)
def test_malformed_responses_fail_without_retry(reply: Reply) -> None:
    with StubProvider([reply]) as stub:
        err = fails(provider(stub))
        assert len(stub.requests) == 1
    assert err.kind == "malformed"
    assert [a.outcome for a in err.attempts] == ["malformed"]


def test_a_refusal_is_an_empty_answer_for_the_schema_step() -> None:
    body = json.dumps({"choices": [{"message": {"role": "assistant", "content": None, "refusal": "no"}}]})
    with StubProvider([Reply(200, body.encode())]) as stub:
        result = call(provider(stub))
    assert result.content == ""


def test_timeout_is_not_retried() -> None:
    with StubProvider([Reply(200, completion(ANSWER).body, delay=2.0)]) as stub:
        started = time.monotonic()
        err = fails(provider(stub, timeout=0.3))
        elapsed = time.monotonic() - started
        assert len(stub.requests) == 1
    assert err.kind == "timeout"
    assert [a.outcome for a in err.attempts] == ["timeout"]
    assert elapsed < 1.9


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_not_retried_and_do_not_echo(status: int) -> None:
    with StubProvider([error(status)]) as stub:
        err = fails(provider(stub, key=KEY))
        assert len(stub.requests) == 1
    assert err.kind == "auth"
    assert "apiKeySecret" in err.message
    text = f"{err} {err.attempts}"
    assert KEY not in text
    assert "SECRET-ECHO" not in text


def test_429_then_success_honours_retry_after() -> None:
    sleeps: list[float] = []
    with StubProvider([error(429, retry_after="3"), completion(ANSWER)]) as stub:
        result = call(provider(stub, sleeps=sleeps))
    assert [a.outcome for a in result.attempts] == ["http_429", "ok"]
    assert sleeps == [3.0]
    assert result.content == ANSWER


def test_5xx_is_retried_a_bounded_number_of_times() -> None:
    sleeps: list[float] = []
    with StubProvider([error(503)]) as stub:
        err = fails(provider(stub, sleeps=sleeps))
        assert len(stub.requests) == 3  # the first request and two retries
    assert err.kind == "server"
    assert [a.outcome for a in err.attempts] == ["http_503"] * 3
    assert sleeps == [1.0, 2.0]


def test_other_4xx_is_not_retried() -> None:
    with StubProvider([completion(ANSWER), error(413)]) as stub:
        p = provider(stub)
        call(p)
        err = fails(p)
        assert len(stub.requests) == 2
    assert err.kind == "client"


def test_redirects_are_not_followed_so_the_key_stays_with_base_url() -> None:
    with StubProvider([completion(ANSWER)]) as elsewhere:
        redirect = Reply(307, b"", headers={"Location": f"{elsewhere.base_url}/chat/completions"})
        with StubProvider([redirect]) as stub:
            err = fails(provider(stub, key=KEY))
        assert elsewhere.requests == []
    assert err.kind == "client"
    assert [a.outcome for a in err.attempts] == ["http_307"]


def test_every_attempt_is_reported_before_the_next_request() -> None:
    # Review finding 2: the job audits each request as it happens, so nothing sent is lost later.
    seen: list[tuple[str, int]] = []
    with StubProvider([error(503), error(429), completion(ANSWER)]) as stub:

        async def on_attempt(attempt: Attempt) -> None:
            seen.append((attempt.outcome, len(stub.requests)))

        p = provider(stub, sleeps=[])
        result = asyncio.run(
            p.complete(MESSAGES, SCHEMA, temperature=0.2, max_tokens=900, seed=None, on_attempt=on_attempt)
        )
    assert seen == [("http_503", 1), ("http_429", 2), ("ok", 3)]
    assert result.attempts[-1].model == "stub-model"


def test_a_failing_audit_stops_further_requests() -> None:
    async def broken(_: Attempt) -> None:
        raise OSError("the store is gone")

    with StubProvider([error(503)]) as stub:
        with pytest.raises(OSError, match="the store is gone"):
            asyncio.run(
                provider(stub, sleeps=[]).complete(
                    MESSAGES, SCHEMA, temperature=0.2, max_tokens=900, seed=None, on_attempt=broken
                )
            )
        assert len(stub.requests) == 1  # fail closed: no unaudited retry


def test_a_cancelled_request_is_reported_as_cancelled() -> None:
    seen: list[str] = []

    async def on_attempt(attempt: Attempt) -> None:
        seen.append(attempt.outcome)

    async def scenario(stub: StubProvider) -> None:
        task = asyncio.create_task(
            provider(stub, timeout=30).complete(
                MESSAGES, SCHEMA, temperature=0.2, max_tokens=900, seed=None, on_attempt=on_attempt
            )
        )
        while not stub.requests:
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with StubProvider([Reply(200, completion(ANSWER).body, delay=5.0)]) as stub:
        asyncio.run(scenario(stub))
    assert seen == ["cancelled"]


def test_the_http_client_ignores_proxy_and_netrc_environment() -> None:
    # Review finding 9: no HTTP(S)_PROXY, .netrc or SSL_CERT_FILE from the pod's environment.
    p = OpenAICompatibleProvider(base_url="https://api.example.com/v1", model="m", timeout_seconds=5)
    assert p._trust_env is False


def test_unreachable_provider_is_a_transport_error() -> None:
    with StubProvider([completion(ANSWER)]) as stub:
        url = stub.base_url
    p = OpenAICompatibleProvider(base_url=url, model="m", timeout_seconds=2, trust_env=False)
    err = fails(p)
    assert err.kind in ("transport", "timeout")
    assert len(err.attempts) == 1


# ---------------------------------------------------------------- replay


def test_replay_answers_by_prompt_hash_only() -> None:
    replay = ReplayProvider()
    key = replay.add(MESSAGES, Recording(ANSWER, "recorded", 10, 2))
    assert key == prompt_sha256(MESSAGES)
    result = asyncio.run(replay.complete(MESSAGES, SCHEMA, temperature=0.0, max_tokens=1, seed=None))
    assert (result.content, result.model, result.tokens_in) == (ANSWER, "recorded", 10)
    changed: list[Message] = [MESSAGES[0], {"role": "user", "content": MESSAGES[1]["content"] + " "}]
    with pytest.raises(ProviderError) as info:
        asyncio.run(replay.complete(changed, SCHEMA, temperature=0.0, max_tokens=1, seed=None))
    assert info.value.kind == "no_recording"
    assert [a.outcome for a in info.value.attempts] == ["no_recording"]
    assert replay.calls == [key, prompt_sha256(changed)]


def test_replay_file_round_trip_and_recording(tmp_path: Path) -> None:
    with StubProvider([completion(ANSWER)]) as stub:
        into = ReplayProvider()
        recorder = RecordingProvider(provider(stub), into)
        asyncio.run(recorder.complete(MESSAGES, SCHEMA, temperature=0.2, max_tokens=10, seed=None))
    path = tmp_path / "replay.json"
    into.save(path)
    loaded = ReplayProvider.load(path)
    result = asyncio.run(loaded.complete(MESSAGES, SCHEMA, temperature=0.2, max_tokens=10, seed=None))
    assert result.content == ANSWER
    assert result.model == "stub-model"
    path.write_text(json.dumps({"format": "other"}), encoding="utf-8")
    with pytest.raises(ValueError, match="kubepulse-replay"):
        ReplayProvider.load(path)


def test_prompt_hash_is_canonical() -> None:
    reordered: list[dict[str, Any]] = [{"content": m["content"], "role": m["role"]} for m in MESSAGES]
    assert prompt_sha256(MESSAGES) == prompt_sha256(reordered)  # type: ignore[arg-type]
    assert len(prompt_sha256(MESSAGES)) == 64


# ---------------------------------------------------------------- API key file


def test_api_key_file_is_reread_on_change_and_hidden(tmp_path: Path) -> None:
    path = tmp_path / "apiKey"
    keys = ApiKeyFile(path)
    assert keys.get() is None  # not mounted
    path.write_text(KEY + "\n", encoding="utf-8")
    assert keys.get() == KEY
    path.write_text("sk-rotated-key-abcdefghijklmnop", encoding="utf-8")
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 5))
    assert keys.get() == "sk-rotated-key-abcdefghijklmnop"
    assert KEY not in repr(keys)
    assert "rotated" not in repr(keys)
    path.write_text("", encoding="utf-8")
    os.utime(path, (stat.st_atime, stat.st_mtime + 10))
    assert keys.get() is None
    assert ApiKeyFile(None).get() is None


def test_provider_reads_the_key_per_request(tmp_path: Path) -> None:
    path = tmp_path / "apiKey"
    path.write_text(KEY, encoding="utf-8")
    keys = ApiKeyFile(path)
    with StubProvider([completion(ANSWER)]) as stub:
        p = OpenAICompatibleProvider(
            base_url=stub.base_url, model="m", timeout_seconds=5, api_key=keys.get, trust_env=False
        )
        call(p)
        path.write_text("sk-second-key-abcdefghijklmnopq", encoding="utf-8")
        stat = path.stat()
        os.utime(path, (stat.st_atime, stat.st_mtime + 5))
        call(p)
    assert [r.headers["authorization"] for r in stub.requests] == [
        f"Bearer {KEY}",
        "Bearer sk-second-key-abcdefghijklmnopq",
    ]
    assert KEY not in repr(p)

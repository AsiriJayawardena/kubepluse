"""The provider contract (llm-remediation skill, "Provider interface").

A provider sends already-redacted messages to a model and returns the model's text. It never sees
the cluster, the store or the reverse redaction map, and it never parses or acts on the answer:
the validation chain does that.

Every HTTP request a provider sends is one `Attempt`. The job writes one ProviderCall audit record
per attempt (data-formats §6), so retries and the structured-output fallback are all audited.

A provider hands each attempt to `on_attempt` as soon as it is recorded, and awaits it before
sending the next request, raising or returning. The job writes the audit record there, so an
attempt is stored even when the call is cancelled later (a stop during a 429 backoff) or the
answer breaks validation. A request cancelled before the provider answered is an attempt too
(`cancelled`): the prompt may already have left the cluster.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict


class Message(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


JsonSchema = Mapping[str, Any]


def prompt_sha256(messages: Sequence[Message]) -> str:
    """sha256 of the messages as canonical JSON (data-formats §6, ProviderCall `prompt_sha256`)."""
    canonical = json.dumps(
        [{"content": m["content"], "role": m["role"]} for m in messages],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def prompt_text(messages: Sequence[Message]) -> str:
    """The redacted prompt as stored in the audit log: each message under a role header."""
    return "\n\n".join(f"### {m['role']}\n{m['content']}" for m in messages)


@dataclass(frozen=True)
class Attempt:
    """One HTTP request to the provider."""

    ts: str
    latency_ms: int
    outcome: str  # ok | http_<status> | timeout | transport_error | malformed | no_recording | cancelled
    structured_output: bool
    response: str | None = None  # the model's message content, only when outcome is ok
    error: str | None = None  # short; never a response body, prompt or credential
    tokens_in: int | None = None
    tokens_out: int | None = None
    model: str | None = None  # the model the server named, when it answered


AttemptSink = Callable[[Attempt], Awaitable[None]]


def call_record(
    attempt: Attempt,
    provider: LLMProvider,
    *,
    kind: str,
    params: Mapping[str, Any],
    prompt_sha256: str,
    prompt_redacted: str,
    **ids: str | None,
) -> dict[str, Any]:
    """The audit record of one attempt (data-formats §6, ProviderCall). `ids` name what it belongs to."""
    return {
        "id": f"c_{secrets.token_hex(8)}",
        "ts": attempt.ts,
        "kind": kind,
        "provider": provider.name,
        "model": attempt.model or provider.model,
        "params": dict(params),
        "prompt_sha256": prompt_sha256,
        "prompt_redacted": prompt_redacted,
        "response": attempt.response,
        "outcome": attempt.outcome,
        "error": attempt.error,
        "latency_ms": attempt.latency_ms,
        "tokens_in": attempt.tokens_in,
        "tokens_out": attempt.tokens_out,
        "cost_usd": None,
        "suggestion_id": None,
        "analysis_id": None,
        "fix_id": None,
        **ids,
    }


@dataclass(frozen=True)
class ProviderResult:
    content: str
    model: str
    attempts: tuple[Attempt, ...]
    structured_output: bool
    tokens_in: int | None = None
    tokens_out: int | None = None


class ProviderError(Exception):
    """No usable answer. `kind` is auth, rate_limited, server, client, timeout, transport,
    malformed or no_recording. The message is safe to store and show."""

    def __init__(self, kind: str, message: str, attempts: Sequence[Attempt] = ()) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.attempts = tuple(attempts)


class LLMProvider(Protocol):
    """`name` is the provider type (`openai-compatible`, `replay`); `model` the model id sent.

    `on_attempt`, when given, is awaited with every attempt as soon as it is recorded (see above).
    """

    name: str
    model: str

    async def complete(
        self,
        messages: Sequence[Message],
        schema: JsonSchema,
        *,
        temperature: float,
        max_tokens: int,
        seed: int | None,
        on_attempt: AttemptSink | None = None,
    ) -> ProviderResult: ...

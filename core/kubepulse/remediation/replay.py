"""Record and replay provider answers by prompt hash (llm-remediation skill, `ReplayProvider`).

Tests and deterministic E3/E4 re-analysis use recordings instead of a model: the key is
`prompt_sha256` of the redacted messages (data-formats §6), so a recording only replays for exactly
the prompt it was made from. A prompt that changed (a new template, a different pack) has no
recording and fails with `no_recording`, which is how a frozen prompt is checked.

The audit file of `kubepulse remediate` (one ProviderCall per line, data-formats §12) works too: a run
can be checked again without its model.

Recording file (JSON): `{"format": "kubepulse-replay/v1", "recordings": {"<sha256>": {"content": "...",
"model": "...", "tokens_in": 1, "tokens_out": 2}}}`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from kubepulse.remediation.provider import (
    Attempt,
    AttemptSink,
    JsonSchema,
    LLMProvider,
    Message,
    ProviderError,
    ProviderResult,
    prompt_sha256,
)
from kubepulse.snapshot.formats import utc_now

FORMAT: Final = "kubepulse-replay/v1"


@dataclass(frozen=True)
class Recording:
    content: str
    model: str = "replay"
    tokens_in: int | None = None
    tokens_out: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "model": self.model,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
        }


class ReplayProvider:
    name = "replay"

    def __init__(self, recordings: Mapping[str, Recording] | None = None, *, model: str = "replay") -> None:
        self.recordings: dict[str, Recording] = dict(recordings or {})
        self.model = model
        self.calls: list[str] = []  # prompt hashes asked for, in order

    @classmethod
    def load(cls, path: Path) -> ReplayProvider:
        """The answers of a recording or an audit file. Raises ValueError for anything else."""
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None  # an audit file with more than one line
        if not isinstance(data, Mapping) or data.get("format") != FORMAT:
            return cls(_from_audit(text, path.name))
        recordings = {
            str(h): Recording(
                content=str(r["content"]),
                model=str(r.get("model") or "replay"),
                tokens_in=r.get("tokens_in"),
                tokens_out=r.get("tokens_out"),
            )
            for h, r in dict(data.get("recordings") or {}).items()
        }
        return cls(recordings)

    def save(self, path: Path) -> None:
        document = {
            "format": FORMAT,
            "recordings": {h: r.to_dict() for h, r in sorted(self.recordings.items())},
        }
        path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def add(self, messages: Sequence[Message], recording: Recording) -> str:
        key = prompt_sha256(messages)
        self.recordings[key] = recording
        return key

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
        key = prompt_sha256(messages)
        self.calls.append(key)
        recording = self.recordings.get(key)
        if recording is None:
            attempt = Attempt(
                ts=utc_now(),
                latency_ms=0,
                outcome="no_recording",
                structured_output=False,
                error=f"no recording for prompt {key[:12]}",
            )
            if on_attempt is not None:
                await on_attempt(attempt)
            raise ProviderError("no_recording", f"no recording for prompt {key[:12]}", (attempt,))
        attempt = Attempt(
            ts=utc_now(),
            latency_ms=0,
            outcome="ok",
            structured_output=True,
            response=recording.content,
            tokens_in=recording.tokens_in,
            tokens_out=recording.tokens_out,
            model=recording.model,
        )
        if on_attempt is not None:
            await on_attempt(attempt)
        return ProviderResult(
            content=recording.content,
            model=recording.model,
            attempts=(attempt,),
            structured_output=True,
            tokens_in=recording.tokens_in,
            tokens_out=recording.tokens_out,
        )


class RecordingProvider:
    """Wraps a real provider and records each answer into a `ReplayProvider` (E3/E4 harness)."""

    def __init__(self, inner: LLMProvider, into: ReplayProvider) -> None:
        self.inner = inner
        self.into = into
        self.name = inner.name
        self.model = inner.model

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
        result = await self.inner.complete(
            messages, schema, temperature=temperature, max_tokens=max_tokens, seed=seed, on_attempt=on_attempt
        )
        self.into.add(
            messages,
            Recording(result.content, result.model, result.tokens_in, result.tokens_out),
        )
        return result


def _from_audit(text: str, name: str) -> dict[str, Recording]:
    """The answers in an audit file by prompt hash. A request without an answer has none here either."""
    recordings = {}
    for line in filter(str.strip, text.splitlines()):
        try:
            call = json.loads(line)
            if call["outcome"] == "ok":
                recordings[str(call["prompt_sha256"])] = Recording(
                    str(call["response"]), str(call["model"]), call.get("tokens_in"), call.get("tokens_out")
                )
        except (ValueError, KeyError, TypeError):
            raise ValueError(f"{name}: neither a {FORMAT} file nor an audit file") from None
    return recordings

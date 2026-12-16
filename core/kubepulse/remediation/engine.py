"""One suggestion, end to end: pack, redaction, prompt, provider, validation (ADR-0005).

`suggest` is what a remediation job runs and what the E3/E4 harness can call directly. It has no
store, no cluster client and no write path: it reads a snapshot and a KB entry, talks to the
provider through redacted messages, and returns everything the caller needs to store and audit.
Provider failures are returned, never raised, so a failure stays in the metrics' denominators.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor
from kubepulse.remediation.pack import GroundingPack, build_pack
from kubepulse.remediation.prompt import REMEDIATE, load_prompt, render
from kubepulse.remediation.provider import (
    Attempt,
    LLMProvider,
    Message,
    ProviderError,
    ProviderResult,
    prompt_sha256,
    prompt_text,
)
from kubepulse.remediation.validate import ChainConfig, ChainResult, run_chain
from kubepulse.snapshot.model import Snapshot


@dataclass(frozen=True)
class EngineConfig:
    """The `remediation.*` values one suggestion uses."""

    temperature: float = 0.2
    max_tokens: int = 1500
    seed: int | None = None
    max_context_tokens: int = 6000
    redaction_enabled: bool = True
    mask: tuple[str, ...] = ("ips", "hostnames", "tokens")
    chain: ChainConfig = field(default_factory=ChainConfig)
    prompt_version: str = REMEDIATE

    def params(self, *, structured_output: bool, attempt: int) -> dict[str, Any]:
        """ProviderCall `params` (data-formats §6)."""
        return {
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "seed": self.seed,
            "structured_output": structured_output,
            "prompt_version": self.prompt_version,
            "attempt": attempt,
        }


@dataclass
class Outcome:
    pack: GroundingPack
    messages: list[Message]
    prompt_sha256: str
    prompt_redacted: str
    attempts: tuple[Attempt, ...]
    result: ProviderResult | None = None
    chain: ChainResult | None = None
    error: str | None = None  # why there is no answer (provider failure); safe to store

    @property
    def model(self) -> str | None:
        return self.result.model if self.result is not None else None


def build(
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    *,
    grounded: bool,
    config: EngineConfig,
) -> tuple[GroundingPack, Redactor, list[Message]]:
    """The pack, its redactor (holding the reverse map) and the rendered messages. Blocking."""
    redactor = Redactor(config.mask, enabled=config.redaction_enabled)
    pack = build_pack(
        finding,
        entry,
        snapshot,
        grounded=grounded,
        max_context_tokens=config.max_context_tokens,
        redactor=redactor,
        prompt_version=config.prompt_version,
    )
    messages = render(load_prompt(config.prompt_version), pack)
    return pack, redactor, messages


async def suggest(
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    provider: LLMProvider,
    *,
    grounded: bool,
    config: EngineConfig,
) -> Outcome:
    pack, redactor, messages = await asyncio.to_thread(
        build, finding, entry, snapshot, grounded=grounded, config=config
    )
    outcome = Outcome(
        pack=pack,
        messages=messages,
        prompt_sha256=prompt_sha256(messages),
        prompt_redacted=prompt_text(messages),
        attempts=(),
    )
    template = load_prompt(config.prompt_version)
    try:
        result = await provider.complete(
            messages,
            template.schema,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            seed=config.seed,
        )
    except ProviderError as exc:
        outcome.attempts = exc.attempts
        outcome.error = f"{exc.kind}: {exc.message}"
        return outcome
    outcome.result = result
    outcome.attempts = result.attempts
    outcome.chain = run_chain(
        result.content,
        pack=pack,
        redactor=redactor,
        schema=template.schema,
        finding_object=dict(finding.get("object") or {}),
        config=config.chain,
    )
    return outcome


def suggestion_document(
    *,
    suggestion_id: str,
    finding_id: str,
    provider: str,
    model: str,
    grounded: bool,
    prompt_version: str,
    answer: Mapping[str, Any],
    created_at: str,
) -> dict[str, Any]:
    """The data-formats §6 Suggestion from a parsed, re-hydrated answer."""
    return {
        "id": suggestion_id,
        "finding_id": finding_id,
        "provider": provider,
        "model": model,
        "grounded": grounded,
        "prompt_version": prompt_version,
        "status": answer.get("status"),
        "summary": answer.get("summary"),
        "probable_cause": answer.get("probable_cause"),
        "patch": answer.get("patch"),
        "risk_of_applying": answer.get("risk_of_applying"),
        "rollback": answer.get("rollback"),
        "confidence": answer.get("confidence"),
        "assumptions": list(answer.get("assumptions") or []),
        "citations": list(answer.get("citations") or []),
        "created_at": created_at,
    }

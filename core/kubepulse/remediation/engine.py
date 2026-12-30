"""One suggestion, end to end: pack, redaction, prompt, provider, validation, and one second try (ADR-0005).

`suggest` is what a remediation job runs and what the E3/E4 harness can call directly. It has no
store, no cluster client and no write path: it reads a snapshot and a KB entry, talks to the
provider through redacted messages, and returns everything the caller needs to store and audit.
Provider failures and validation crashes are returned (`Outcome.error`), never raised, so a failure
stays in the metrics' denominators.

When a check stops the patch, the model is asked once more (`again.py`; `EngineConfig.second_try`). The
second answer counts, whatever it is. The first one stays only when the second never came or cannot be
read (`Outcome.counted`).

Three hooks let a caller persist as it goes, so nothing is lost when the job is cancelled or a later
step fails: `on_pack` gets the pack once it is built, before any provider call; `on_attempt` gets
every provider attempt as soon as the provider records it (numbered from 1 over both tries) with the
question it belongs to, plus, after the call, any attempt the provider returned without reporting;
`on_second_try` runs before the second question is sent. A hook that raises stops the job: no further
request is sent when the audit cannot be written (AGENTS.md rule 16).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor
from kubepulse.remediation.again import (
    SecondTry,
    objection,
    safe_detail,
    second_question,
    wants_second_try,
)
from kubepulse.remediation.pack import EvidenceLevel, GroundingPack, build_pack
from kubepulse.remediation.prompt import AGAIN, REMEDIATE, load_prompt, render
from kubepulse.remediation.provider import (
    Attempt,
    LLMProvider,
    Message,
    ProviderError,
    ProviderResult,
    call_record,
    prompt_sha256,
    prompt_text,
)
from kubepulse.remediation.validate import ChainConfig, ChainResult, run_chain
from kubepulse.snapshot.model import Snapshot

log = logging.getLogger(__name__)
NO_TIME: Final = "no second try: the time limit of the job leaves no room for another answer"
CUT_OFF: Final = "timeout: the time limit of the job ended the second try"


@dataclass(frozen=True)
class EngineConfig:
    """The `remediation.*` values one suggestion uses."""

    temperature: float = 0.2
    max_tokens: int = 1500
    seed: int | None = None
    max_context_tokens: int = 6000
    release_notes: bool = True  # R items (grounded packs only): remediation.grounding.releaseNotes.enabled
    redaction_enabled: bool = True
    mask: tuple[str, ...] = ("ips", "hostnames", "tokens")
    chain: ChainConfig = field(default_factory=ChainConfig)
    prompt_version: str = REMEDIATE
    level: EvidenceLevel = "full"  # another one only in experiments; `grounded` False means `object`
    second_try: SecondTry = "off"  # what the model is told when a check stops its patch; `off`: nothing
    answer_seconds: float = 0.0  # the longest that one answer may take: a second try needs this much time


@dataclass
class Try:
    """One question to the model, and what came of it."""

    number: int  # 1 or 2
    prompt_version: str
    messages: list[Message]
    result: ProviderResult | None = None
    chain: ChainResult | None = None
    error: str | None = None  # why there is no checked answer (provider or validation); safe to store

    @functools.cached_property
    def prompt_sha256(self) -> str:
        return prompt_sha256(self.messages)

    @functools.cached_property
    def prompt_redacted(self) -> str:
        return prompt_text(self.messages)

    @property
    def answered(self) -> bool:
        """Whether there is an answer that could be read. What the checks say about it is another matter."""
        return self.chain is not None and self.chain.readable


@dataclass
class Outcome:
    pack: GroundingPack
    tries: list[Try]  # one or two
    attempts: tuple[Attempt, ...] = ()  # the requests of all tries, in order
    note: str | None = None  # why a stopped patch got no second try, when it was wanted

    @property
    def counted(self) -> Try:
        """The try that counts: the last one, unless its answer never came or cannot be read. Never the
        better of the two, which would hide how often the second try fails."""
        return self.tries[-1] if self.tries[-1].answered else self.tries[0]

    @property
    def result(self) -> ProviderResult | None:
        return self.counted.result

    @property
    def chain(self) -> ChainResult | None:
        return self.counted.chain

    @property
    def error(self) -> str | None:
        return self.counted.error

    @property
    def model(self) -> str | None:
        return self.result.model if self.result is not None else None

    @property
    def first_objection(self) -> dict[str, str] | None:
        """The step that stopped the first answer, when the model was asked again."""
        first = self.tries[0].chain
        step = first.failed if len(self.tries) > 1 and first is not None else None
        return None if step is None else {"step": step["name"], "detail": step["detail"]}


PackHook = Callable[[GroundingPack], Awaitable[None]]
AttemptHook = Callable[[Try, Attempt, int], Awaitable[None]]
TryHook = Callable[[Outcome], Awaitable[None]]


def provider_call(
    asked: Try,
    attempt: Attempt,
    number: int,
    *,
    provider: LLMProvider,
    config: EngineConfig,
    suggestion_id: str,
) -> dict[str, Any]:
    """The audit record of one request (§6 ProviderCall)."""
    params = {
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
        "seed": config.seed,
        "structured_output": attempt.structured_output,
        "prompt_version": asked.prompt_version,
        "attempt": number,
        "try": asked.number,
    }
    return call_record(
        attempt,
        provider,
        kind="remediation",
        params=params,
        prompt_sha256=asked.prompt_sha256,
        prompt_redacted=asked.prompt_redacted,
        suggestion_id=suggestion_id,
    )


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
        release_notes=config.release_notes,
        level=config.level,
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
    on_pack: PackHook | None = None,
    on_attempt: AttemptHook | None = None,
    on_second_try: TryHook | None = None,
    deadline: float | None = None,
) -> Outcome:
    """`deadline` (`time.monotonic`) is when the caller's job ends. A second try starts only when one more
    answer fits before it, and is cut off there."""
    pack, redactor, messages = await asyncio.to_thread(
        build, finding, entry, snapshot, grounded=grounded, config=config
    )
    schema = load_prompt(config.prompt_version).schema
    outcome = Outcome(pack, [Try(1, config.prompt_version, messages)])
    if on_pack is not None:
        await on_pack(pack)
    reported: list[Attempt] = []

    async def ask(question: Try) -> None:
        async def report(attempt: Attempt) -> None:
            reported.append(attempt)
            outcome.attempts = tuple(reported)
            if on_attempt is not None:
                await on_attempt(question, attempt, len(reported))

        async def report_rest(attempts: Iterable[Attempt]) -> None:
            """Attempts a provider returned without reporting them (a provider without the hook)."""
            for attempt in attempts:
                if not any(attempt is seen for seen in reported):
                    await report(attempt)

        try:
            result = await provider.complete(
                question.messages,
                schema,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
                seed=config.seed,
                on_attempt=report,
            )
        except ProviderError as exc:
            await report_rest(exc.attempts)
            question.error = f"{exc.kind}: {exc.message}"
            return
        await report_rest(result.attempts)
        question.result = result
        try:
            # CPU work over an answer of up to 4 MiB (depth scan, schema, evidence regexes) and over the
            # snapshot (the effect step analyzes it again): in a thread, so it never stalls the event
            # loop. The redactor belongs to this call only.
            question.chain = await asyncio.to_thread(
                run_chain,
                result.content,
                pack=pack,
                redactor=redactor,
                schema=schema,
                finding=finding,
                entry=entry,
                snapshot=snapshot,
                config=config.chain,
            )
        except Exception as exc:  # noqa: BLE001 - a crash in validation is a stored failure, not a lost call
            log.warning("validation failed with %s", exc.__class__.__name__)
            question.error = f"validation: internal error ({exc.__class__.__name__})"

    first = outcome.tries[0]
    await ask(first)
    if first.chain is None or first.result is None or not wants_second_try(first.chain, config.second_try):
        return outcome
    if deadline is not None and deadline - time.monotonic() < config.answer_seconds:
        outcome.note = NO_TIME
        return outcome
    try:
        again = await asyncio.to_thread(
            _second_messages,
            first,
            first.chain,
            first.result.content,
            config,
            pack,
            redactor,
            snapshot,
            finding,
        )
    except Exception as exc:  # noqa: BLE001 - it costs the second try, not the answer that is there
        log.warning("the second question failed with %s", exc.__class__.__name__)
        outcome.note = f"no second try: internal error ({exc.__class__.__name__})"
        return outcome
    if on_second_try is not None:
        await on_second_try(outcome)
    second = Try(2, AGAIN, again)
    outcome.tries.append(second)
    limit = asyncio.timeout(None if deadline is None else max(0.0, deadline - time.monotonic()))
    try:
        async with limit:
            await ask(second)
    except TimeoutError:
        if not limit.expired():
            raise  # not this limit: a hook's own trouble
        second.error = CUT_OFF
    return outcome


def _second_messages(
    first: Try,
    chain: ChainResult,
    answer: str,
    config: EngineConfig,
    pack: GroundingPack,
    redactor: Redactor,
    snapshot: Snapshot,
    finding: Mapping[str, Any],
) -> list[Message]:
    failed = chain.failed
    if config.second_try != "reason" or failed is None:
        return second_question(first.messages, answer, config.second_try)
    patch = (chain.answer or {}).get("patch")
    found = objection(failed, patch)
    detail = safe_detail(
        found.detail,
        messages=first.messages,
        answer=answer,
        pack=pack,
        redactor=redactor,
        snapshot=snapshot,
        finding=finding,
        patch=patch,
    )
    report = f"{found.lead}{detail}."
    return second_question(first.messages, answer, "reason", report=report, help_text=found.help_text)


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
    tries: int = 1,
    first_objection: Mapping[str, str] | None = None,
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
        "tries": tries,
        "first_objection": None if first_objection is None else dict(first_objection),
        "created_at": created_at,
    }


def tries_document(
    outcome: Outcome,
    *,
    suggestion_id: str,
    finding_id: str,
    provider: LLMProvider,
    grounded: bool,
    created_at: str,
) -> list[dict[str, Any]]:
    """Every try with its Suggestion and its ValidationReport (§6 "Second try"). The entry with `counts`
    is the result."""
    out = []
    for one in outcome.tries:
        answer = one.chain.answer if one.chain is not None else None
        suggestion = None
        if answer is not None:
            suggestion = suggestion_document(
                suggestion_id=suggestion_id,
                finding_id=finding_id,
                provider=provider.name,
                model=one.result.model if one.result is not None else provider.model,
                grounded=grounded,
                prompt_version=outcome.tries[0].prompt_version,
                answer=answer,
                created_at=created_at,
                tries=len(outcome.tries),
                first_objection=outcome.first_objection,
            )
        out.append(
            {
                "try": one.number,
                "prompt_version": one.prompt_version,
                "prompt_sha256": one.prompt_sha256,
                "counts": one is outcome.counted,
                "suggestion": suggestion,
                "validation": one.chain.report(suggestion_id) if one.chain is not None else None,
                "error": one.error,
            }
        )
    return out

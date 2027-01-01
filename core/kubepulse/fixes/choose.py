"""The pick: a model names one candidate of a plan, or none of them, and says why (data-formats §11).

    prepared = prepare_finding(plan, finding, entry, snapshot, config)   # or prepare_incident(...)
    choice = await ask(prepared, provider, on_attempt=audit)

The model gets short, redacted evidence and the list of actions, and answers with an id of that list. It
never writes a change. When it is too slow, cannot be reached or gives an answer that does not fit, the
fixed order of the rules decides (`by_rules`), and `Choice.error` says why the model did not.

Nothing here writes to a cluster. The answer is data: it is checked against a schema and shown as text.
"""

from __future__ import annotations

import dataclasses
import json
import random
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Final, Literal, get_args

from kubepulse.fixer.privacy import cut
from kubepulse.fixes.evidence import (
    MAX_TOKENS,
    Evidence,
    estimate_tokens,
    finding_evidence,
    in_line,
    incident_evidence,
    masked,
    readable,
)
from kubepulse.fixes.for_incidents import IncidentCase
from kubepulse.fixes.model import Candidate, DiffEntry, Plan
from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor
from kubepulse.remediation.pack import LOG_KIND, EvidenceLevel, finding_key
from kubepulse.remediation.prompt import CHOOSE, CHOOSE_LOGS, escape_block, load_sections
from kubepulse.remediation.provider import (
    Attempt,
    LLMProvider,
    Message,
    ProviderError,
    call_record,
    prompt_sha256,
    prompt_text,
)
from kubepulse.remediation.validate import schema_check
from kubepulse.snapshot.model import Snapshot

NoneWay = Literal["listed", "word", "each", "cause"]
NONE_WAYS: Final[tuple[NoneWay, ...]] = get_args(NoneWay)
NONE: Final = "none"

PROMPT_TOKENS: Final = 1500  # the whole prompt
LIST_TOKENS: Final = 450  # the actions in it
MAX_REASON: Final = 700
SHORT_ANSWER: Final = 300  # the cause, and the reason for one yes or no
MAX_CITATIONS: Final = 5
# How the list gets shorter until it fits: changes shown per action, characters per line.
SHAPES: Final = ((4, 200), (2, 140), (1, 100), (0, 100))
PROVIDER_ERRORS: Final = {"transport": "unreachable", "malformed": "bad answer"}


@dataclass(frozen=True)
class ChooseConfig:
    """What one pick uses of `remediation.*`. `level` and `none` are for comparisons on the command line."""

    temperature: float = 0.2
    max_tokens: int = 400
    seed: int | None = None  # for the model; the order of the list has its own (`Plan.order_seed`)
    redaction_enabled: bool = True
    mask: tuple[str, ...] = ("ips", "hostnames", "tokens")
    release_notes: bool = True
    level: EvidenceLevel = "full"
    none: NoneWay = "word"
    log_patterns: bool = False  # the last log of an incident as L1 (ADR-0014)
    prompt_version: str = CHOOSE  # `Prepared.config` has the one that fits its evidence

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


@dataclass(frozen=True)
class Choice:
    """Who picked what, and why (§11). `candidate_id` None by a model means "none of them"."""

    by: Literal["model", "rules", "random"]  # random: only `kubepulse remediate`, as a baseline
    candidate_id: str | None
    order_seed: int
    agrees_with_rules: bool
    explanation: str | None = None  # text of the model: shown, never parsed
    citations: tuple[str, ...] = ()
    model: str | None = None
    prompt_version: str | None = None
    latency_ms: int | None = None
    error: str | None = None  # why the model did not decide

    def to_dict(self) -> dict[str, Any]:
        return {
            "by": self.by,
            "candidate_id": self.candidate_id,
            "explanation": self.explanation,
            "citations": list(self.citations),
            "model": self.model,
            "prompt_version": self.prompt_version,
            "order_seed": self.order_seed,
            "latency_ms": self.latency_ms,
            "agrees_with_rules": self.agrees_with_rules,
            "error": self.error,
        }


@dataclass(frozen=True)
class Question:
    """One request to the model: redacted messages and the schema of the answer."""

    messages: tuple[Message, ...]
    schema: Mapping[str, Any]

    @cached_property
    def prompt_sha256(self) -> str:
        return prompt_sha256(self.messages)

    @cached_property
    def prompt_redacted(self) -> str:
        return prompt_text(self.messages)

    @property
    def tokens(self) -> int:
        return estimate_tokens("".join(m["content"] for m in self.messages))


AttemptHook = Callable[[Question, Attempt, int], Awaitable[None]]


# ---------------------------------------------------------------- the prompt


@dataclass(frozen=True)
class Prepared:
    """Everything one pick needs. The redactor holds what the placeholders stand for: it stays in memory
    for this pick and is never stored, logged or sent."""

    plan: Plan
    config: ChooseConfig
    evidence: Evidence
    redactor: Redactor = field(repr=False)
    actions: Mapping[str, str]  # the text of each action by id, in the order of the list; redacted
    none_id: str | None  # the id of "none of these", when it is on the list

    def pick(self, ids: Sequence[str] | None = None, *, after: Sequence[Message] = ()) -> Question:
        """Which action? `ids` narrows the list down, and `after` is what was said before."""
        listed = {k: v for k, v in self.actions.items() if ids is None or k in ids}
        word = self.config.none == "word"
        asked = [
            self._fill("actions", actions=_blocks(listed)),
            self._fill("pick_or_none" if word else "pick"),
        ]
        schema = _answer(
            {"reason": _text(MAX_REASON), "choice": _one_of([*listed, *([NONE] if word else [])])},
            self.evidence.ids,
        )
        if after:
            return Question((*after, _said("user", *asked)), schema)
        return self._question(asked, schema)

    def judge(self, candidate_id: str) -> Question:
        """Would this one action fix it?"""
        asked = [
            self._fill("actions", actions=_blocks({candidate_id: self.actions[candidate_id]})),
            self._fill("judge"),
        ]
        answer = {"reason": _text(SHORT_ANSWER), "answer": _one_of(["yes", "no"])}
        return self._question(asked, _answer(answer, self.evidence.ids))

    def cause(self) -> Question:
        asked = [self._fill("cause")]
        return self._question(asked, _answer({"cause": _text(SHORT_ANSWER)}, self.evidence.ids))

    def _question(self, asked: Sequence[str], schema: Mapping[str, Any]) -> Question:
        items = "\n\n".join(
            f'<item id="{item.id}" kind="{item.kind}">\n{escape_block(item.text, actions=True)}\n</item>'
            for item in self.evidence.sent
        )
        rules, evidence = self._fill("system"), self._fill("evidence", items=items)
        return Question((_said("system", rules), _said("user", evidence, *asked)), schema)

    def _fill(self, section: str, **values: str) -> str:
        return _fill(section, self.config.prompt_version, **values)


def _said(role: Literal["system", "user", "assistant"], *parts: str) -> Message:
    return {"role": role, "content": "\n\n".join(parts)}


def _fill(section: str, version: str, **values: str) -> str:
    text = load_sections(version)[section]
    for name, value in values.items():
        text = text.replace("{{" + name + "}}", value)
    return text


def _blocks(actions: Mapping[str, str]) -> str:
    return "\n\n".join(
        f'<action id="{key}">\n{escape_block(text, actions=True)}\n</action>' for key, text in actions.items()
    )


def _text(most: int) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": most}


def _one_of(values: Sequence[str]) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _answer(properties: Mapping[str, Any], items: Sequence[str]) -> dict[str, Any]:
    """The schema of an answer. Its keys keep their order, so the model writes its reason first."""
    citations = {"type": "array", "minItems": 1, "maxItems": MAX_CITATIONS, "items": _one_of(items)}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [*properties, "citations"],
        "properties": {**properties, "citations": citations},
    }


def _change(entry: DiffEntry, obj: Any, redactor: Redactor, most: int) -> str:
    """One changed field as `path: before -> after`."""
    path = redactor.text(readable(entry.path, obj))
    if entry.hidden:
        return f"{path}: a value that KubePulse does not show"
    name = path.rpartition(".")[2]
    before, after = masked(redactor, name, entry.before), masked(redactor, name, entry.after)
    if isinstance(before, str) and isinstance(after, str) and "\n" in before + after:
        return cut(f"{path}: {_changed_lines(before, after)}", 2 * most)
    left, right = ("not set" if v is None else in_line(v, most // 2) for v in (before, after))
    return f"{path}: {left} -> {right}"


def _changed_lines(before: str, after: str) -> str:
    """Of two long texts, only the lines that differ."""
    old, new = before.splitlines(), after.splitlines()
    gone = [f"- {line.strip()}" for line in old if line not in new]
    come = [f"+ {line.strip()}" for line in new if line not in old]
    return "; ".join([*gone, *come]) or "the same lines in another order"


def _action(candidate: Candidate, obj: Any, redactor: Redactor, shape: tuple[int, int]) -> str:
    """What the model reads about a candidate: its title and what it changes. Not what the checks found."""
    changes, most = shape
    lines = [cut(redactor.text(candidate.title), max(most, 160))]
    lines += [f"Change: {_change(entry, obj, redactor, most)}" for entry in candidate.diff[:changes]]
    if changes and len(candidate.diff) > changes:
        lines.append(f"Change: {len(candidate.diff) - changes} more")
    return "\n".join(lines)


def _prepare(
    plan: Plan,
    snapshot: Snapshot,
    config: ChooseConfig,
    evidence: Callable[[Redactor, int], Evidence],
    *about: Mapping[str, Any] | None,
    logs: bool = False,
) -> Prepared:
    """`logs` says that the evidence may hold a log, so there must be room for the rule about it."""
    if not plan.candidates:
        raise ValueError("there is nothing to choose from")
    # Every name the prompt may show is learned before anything is masked, so it gets one placeholder.
    targets = {
        c.id: snapshot.get(f"{c.target.group}/{c.target.kind}/{c.target.namespace}/{c.target.name}")
        for c in plan.candidates
    }
    redactor = Redactor(config.mask, enabled=config.redaction_enabled)
    redactor.learn(snapshot.objects_of("Node"))
    redactor.learn(obj for obj in (*about, *targets.values()) if obj is not None)

    actions: dict[str, str] = {}
    for shape in SHAPES:
        actions = {c.id: _action(c, targets[c.id], redactor, shape) for c in plan.candidates}
        if estimate_tokens(_blocks(actions)) <= LIST_TOKENS:
            break
    none_id = None
    if config.none in ("listed", "cause"):
        none_id = f"A{len(actions) + 1}"
        place = random.Random(f"none {plan.order_seed}").randint(0, len(actions))  # noqa: S311 - an order
        rows = [*actions.items()]
        actions = dict([*rows[:place], (none_id, _fill("none", CHOOSE)), *rows[place:]])

    version = CHOOSE_LOGS if logs else CHOOSE
    fixed = "".join(_fill(name, version) for name in ("system", "evidence", "actions", "pick_or_none"))
    if config.none == "cause":
        fixed += _fill("cause", version) + SHORT_ANSWER * "x"
    left = PROMPT_TOKENS - estimate_tokens(fixed + _blocks(actions))
    found = evidence(redactor, min(MAX_TOKENS, left))
    if not any(item.kind == LOG_KIND for item in found.sent):
        version = CHOOSE  # nothing in the question is a log
    config = dataclasses.replace(config, prompt_version=version)
    return Prepared(plan, config, found, redactor, actions, none_id)


def prepare_finding(
    plan: Plan,
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    config: ChooseConfig,
) -> Prepared:
    """The prompt for a finding's plan. Blocking (CPU): call it in a thread."""

    def evidence(redactor: Redactor, budget: int) -> Evidence:
        return finding_evidence(
            finding,
            entry,
            snapshot,
            plan,
            redactor,
            budget=budget,
            level=config.level,
            release_notes=config.release_notes,
        )

    return _prepare(plan, snapshot, config, evidence, snapshot.get(finding_key(finding)))


def prepare_incident(plan: Plan, case: IncidentCase, config: ChooseConfig) -> Prepared:
    """The prompt for an incident's plan. Blocking (CPU): call it in a thread."""

    def evidence(redactor: Redactor, budget: int) -> Evidence:
        return incident_evidence(
            case, plan, redactor, budget=budget, level=config.level, log_patterns=config.log_patterns
        )

    changed = (case.snapshot.get(change.object) for change in case.changes)
    logs = config.log_patterns and config.level != "object" and bool(case.incident.last_logs)
    return _prepare(plan, case.snapshot, config, evidence, case.workload, *changed, logs=logs)


# ---------------------------------------------------------------- the pick


class _BadAnswerError(Exception):
    """The model answered, but not what was asked."""


@dataclass
class _Talk:
    """The requests of one pick. Each attempt goes to the audit before anything else is sent."""

    prepared: Prepared
    provider: LLMProvider
    on_attempt: AttemptHook | None
    attempts: list[Attempt] = field(default_factory=list)
    model: str | None = None

    async def ask(self, question: Question) -> dict[str, Any]:
        config, seen = self.prepared.config, len(self.attempts)

        async def record(attempt: Attempt) -> None:
            self.attempts.append(attempt)
            if self.on_attempt is not None:
                await self.on_attempt(question, attempt, len(self.attempts))

        async def record_rest(attempts: Sequence[Attempt]) -> None:
            """What a provider returned without reporting it."""
            for attempt in attempts:
                if not any(attempt is known for known in self.attempts[seen:]):
                    await record(attempt)

        try:
            result = await self.provider.complete(
                question.messages,
                question.schema,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
                seed=config.seed,
                on_attempt=record,
            )
        except ProviderError as exc:
            await record_rest(exc.attempts)
            raise
        await record_rest(result.attempts)
        self.model = result.model
        answer, step = schema_check(result.content, question.schema)
        if answer is None:
            raise _BadAnswerError(step["detail"])
        return answer

    def picked(self, candidate_id: str | None, reason: str, citations: Sequence[str]) -> Choice:
        first = self.prepared.plan.first_by_rule
        return Choice(
            by="model",
            candidate_id=candidate_id,
            explanation=cut(str(self.prepared.redactor.rehydrate(reason)), MAX_REASON),
            citations=tuple(dict.fromkeys(citations)),
            model=self.model,
            prompt_version=self.prepared.config.prompt_version,
            order_seed=self.prepared.plan.order_seed,
            latency_ms=sum(a.latency_ms for a in self.attempts),
            agrees_with_rules=first is not None and first.id == candidate_id,
        )


async def _pick(talk: _Talk, question: Question) -> Choice:
    answer = await talk.ask(question)
    choice = str(answer["choice"])
    declined = choice in (NONE, talk.prepared.none_id)
    return talk.picked(None if declined else choice, str(answer["reason"]), answer["citations"])


async def _judge_each(talk: _Talk) -> Choice:
    """A yes or no for each action. Several yes answers get one more question."""
    answers = {c.id: await talk.ask(talk.prepared.judge(c.id)) for c in talk.prepared.plan.candidates}
    accepted = [key for key, answer in answers.items() if answer["answer"] == "yes"]
    if len(accepted) > 1:
        return await _pick(talk, talk.prepared.pick(accepted))
    if accepted:
        answer = answers[accepted[0]]
        return talk.picked(accepted[0], str(answer["reason"]), answer["citations"])
    reason = " ".join(f"{key}: {answer['reason']}" for key, answer in answers.items())
    return talk.picked(None, reason, [str(c) for answer in answers.values() for c in answer["citations"]])


async def _cause_first(talk: _Talk) -> Choice:
    question = talk.prepared.cause()
    answer = await talk.ask(question)
    said = _said("assistant", json.dumps(answer, ensure_ascii=False))
    return await _pick(talk, talk.prepared.pick(after=(*question.messages, said)))


async def ask(prepared: Prepared, provider: LLMProvider, *, on_attempt: AttemptHook | None = None) -> Choice:
    """The model's pick, or the first by rule with the reason why there is none. `on_attempt` gets every
    request as soon as it is over and before the next one is sent; when it raises, nothing more is sent."""
    talk = _Talk(prepared, provider, on_attempt)
    try:
        if prepared.config.none == "each":
            return await _judge_each(talk)
        if prepared.config.none == "cause":
            return await _cause_first(talk)
        return await _pick(talk, prepared.pick())
    except ProviderError as exc:
        return by_rules(prepared.plan, f"{PROVIDER_ERRORS.get(exc.kind, exc.kind)}: {exc.message}")
    except _BadAnswerError as exc:
        return by_rules(prepared.plan, f"bad answer: {exc}")


def by_rules(plan: Plan, error: str | None = None) -> Choice:
    """The fixed order decides. `error` says why no model did."""
    first = plan.first_by_rule
    return Choice(
        by="rules",
        candidate_id=None if first is None else first.id,
        order_seed=plan.order_seed,
        agrees_with_rules=True,
        error=error,
    )


def at_random(plan: Plan, seed: int) -> Choice:
    """A baseline for experiments: every candidate and "none" have the same chance."""
    ids = [*(c.id for c in sorted(plan.candidates, key=lambda c: c.rule_rank)), None]
    picked = random.Random(f"pick {seed}").choice(ids)  # noqa: S311 - a draw that can be repeated
    return dataclasses.replace(
        by_rules(plan), by="random", candidate_id=picked, agrees_with_rules=picked == ids[0]
    )


def provider_call(
    question: Question,
    attempt: Attempt,
    number: int,
    *,
    provider: LLMProvider,
    config: ChooseConfig,
    fix_id: str | None = None,
) -> dict[str, Any]:
    """The audit record of one request (§6 ProviderCall)."""
    return call_record(
        attempt,
        provider,
        kind="fix_choice",
        params=config.params(structured_output=attempt.structured_output, attempt=number),
        prompt_sha256=question.prompt_sha256,
        prompt_redacted=question.prompt_redacted,
        fix_id=fix_id,
    )

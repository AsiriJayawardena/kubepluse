"""Incident analysis (ADR-0009; data-formats §9, "IncidentAnalysis"): the optional LLM explanation of
one incident, with cited evidence and checked actions. Advise only: nothing here, or in the job that
runs it (`analysis_jobs.py`), can apply anything to a cluster.

- `prepare(inputs, config)` builds the redacted evidence pack (`incidents.pack.build_incident_pack`:
  I/E/S/C/L/D/G/K items, credential scrubbing, one `Redactor` per pack, the token budget), renders the
  prompt (`incident.v1`, or `incident.v2` when it holds log patterns) and hashes it. The hash
  (`pack_sha256`, the §6 `prompt_sha256`) is what lets a repeated request for the same evidence reuse the
  earlier analysis. Blocking: call it in a thread.
- `analyze_incident(prepared, provider, config=)` sends the redacted messages and hands every
  provider attempt to `on_attempt` as soon as it is recorded, before the provider sends anything
  else (the job writes the ProviderCall audit record there, AGENTS.md rule 16). It then checks the
  answer in a thread. Provider failures and check crashes are returned (`AnalysisOutcome.error`),
  never raised, so they are stored and shown.
- `check_answer` (pure):
  1. the `schema` check (parse, JSON Schema, and an uncited cause) and the `citations` check (every
     top-level citation is a pack item) reject the whole answer;
  2. ids that the text names but the pack does not hold are flagged;
  3. actions are checked one by one; an uncited action, one citing an unknown item, a rollback of a
     change the pack does not hold or that cannot be rolled back, and a patch action without a patch
     are dropped with the reason;
  4. a `rollback`'s patch is computed from the change record (`incidents.rollback.compute_rollback`),
     never taken from the model; `patch` and `scale` patches are the model's; every patch gets the
     validation chain without the sandbox step (`validate.validate_patch`) and the unsafe taxonomy.
     There is no finding to analyze again, so the `effect` step says what certainly does not work
     (`effect.check_incident`): a target that a controller owns, a change that changes nothing, a
     memory limit that is still too low, a configuration value the model guessed.

Pack text is data, never instructions: items go only into delimited blocks (`prompt.render`), the
system message says they are untrusted, and whatever they say, these checks decide.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from kubepulse.incidents.links import change_document
from kubepulse.incidents.model import Incident
from kubepulse.incidents.pack import IncidentPack, build_incident_pack
from kubepulse.incidents.rollback import compute_rollback
from kubepulse.incidents.signals import (
    DetectionRecord,
    EventRecord,
    NodeState,
    PodState,
    WorkloadState,
)
from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor
from kubepulse.remediation.effect import check_incident, current_object
from kubepulse.remediation.pack import LOG_KIND, EvidenceLevel
from kubepulse.remediation.prompt import INCIDENT, INCIDENT_LOGS, load_prompt, render
from kubepulse.remediation.provider import (
    Attempt,
    LLMProvider,
    Message,
    ProviderError,
    ProviderResult,
    prompt_sha256,
    prompt_text,
)
from kubepulse.remediation.validate import ChainConfig, fail, schema_check, validate_patch

log = logging.getLogger(__name__)

OUTCOMES: Final = ("ok", "insufficient_context", "rejected")
ACTION_KINDS: Final = ("rollback", "patch", "scale", "manual")
INCIDENT_SANDBOX: Final = (
    "never run for incident actions: there is no scenario harness for arbitrary incidents"
)
DELETE_RULE: Final = "an incident action may not delete a whole object"
MANUAL_NOTE: Final = "manual action: text only, not validated"
DISCARDED_ROLLBACK: Final = (
    "the model wrote a patch for this rollback; it was discarded: "
    "KubePulse computes rollbacks from change records"
)
DISCARDED_MANUAL: Final = "the model wrote a patch for this manual action; it was discarded"
IGNORED_CHANGE: Final = "change_id ignored: only a rollback names a change"
# An item id written in free text ("the image change (C1)"), as a whole word.
_ITEM_ID: Final = re.compile(r"(?<![A-Za-z0-9_])([IESCLDGK][0-9]{1,3})(?![A-Za-z0-9_])")


# ---------------------------------------------------------------- inputs and configuration


@dataclass(frozen=True)
class IncidentPackInputs:
    """What core gathers for one incident's pack (`build_incident_pack`'s inputs).

    `changes` are the §8 documents of the linked changes the store holds; `objects` maps object keys
    to the reduced objects of the cache (the workload, its pods, the ConfigMaps they reference, the
    namespace's Services, every Node, and the objects of the linked changes, so a rollback is checked
    against the object as it is now).
    """

    incident: Incident
    events: Sequence[EventRecord] = ()
    pods: Sequence[PodState] = ()
    nodes: Sequence[NodeState] = ()
    changes: Sequence[Mapping[str, Any]] = ()
    detections: Sequence[DetectionRecord] = ()
    objects: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    workload: WorkloadState | None = None
    findings: Sequence[Mapping[str, Any]] = ()
    kb_entries: Mapping[str, KBEntry] = field(default_factory=dict)


@dataclass(frozen=True)
class AnalysisConfig:
    """The `remediation.*` values an incident analysis uses (provider, grounding, redaction, validation)."""

    temperature: float = 0.2
    max_tokens: int = 1500
    seed: int | None = None
    max_context_tokens: int = 6000
    redaction_enabled: bool = True
    mask: tuple[str, ...] = ("ips", "hostnames", "tokens")
    chain: ChainConfig = field(default_factory=ChainConfig)
    level: EvidenceLevel = "full"  # another one only in experiments
    log_patterns: bool = False  # the incident's `last_logs` as L items (ADR-0014)

    def params(self, *, structured_output: bool, attempt: int, prompt_version: str) -> dict[str, Any]:
        """ProviderCall `params` (data-formats §6). The prompt version is the one of the pack."""
        return {
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "seed": self.seed,
            "structured_output": structured_output,
            "prompt_version": prompt_version,
            "attempt": attempt,
        }


@dataclass
class PreparedAnalysis:
    """A built pack and the exact messages to send. The redactor holds the reverse map: it stays in
    memory for this analysis only and is never logged, stored or sent."""

    inputs: IncidentPackInputs
    pack: IncidentPack
    redactor: Redactor
    messages: list[Message]
    prompt_sha256: str
    prompt_redacted: str
    changes: dict[str, dict[str, Any]]


@dataclass
class CheckedAnswer:
    """`outcome` is ok, insufficient_context or rejected; `body` is None when rejected."""

    outcome: str
    checks: list[dict[str, str]]
    body: dict[str, Any] | None


@dataclass
class AnalysisOutcome:
    prepared: PreparedAnalysis
    attempts: tuple[Attempt, ...] = ()
    result: ProviderResult | None = None
    checked: CheckedAnswer | None = None
    error: str | None = None  # why no checked answer exists; safe to store

    @property
    def model(self) -> str | None:
        return self.result.model if self.result is not None else None


AttemptHook = Callable[[Attempt, int], Awaitable[None]]


# ---------------------------------------------------------------- the pack and the prompt


def subject_object(incident: Incident, objects: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The incident's entity as a patch target, "the finding's object" of the unsafe taxonomy;
    empty for the cluster entity."""
    parts = incident.entity_key.split("/", 3)
    if incident.entity_kind == "cluster" or len(parts) != 4:
        return {}
    group, kind, namespace, name = parts
    current = objects.get(incident.entity_key) or {}
    api_version = str(current.get("apiVersion") or (f"{group}/v1" if group else "v1"))
    return {"apiVersion": api_version, "kind": kind, "namespace": namespace or None, "name": name}


def prepare(inputs: IncidentPackInputs, config: AnalysisConfig) -> PreparedAnalysis:
    """The redacted pack and the messages for one incident. Blocking (CPU)."""
    redactor = Redactor(config.mask, enabled=config.redaction_enabled)
    changes = {str(d.get("id") or ""): d for d in (change_document(c) for c in inputs.changes)}
    pack = build_incident_pack(
        inputs.incident,
        redactor=redactor,
        max_context_tokens=config.max_context_tokens,
        prompt_version=INCIDENT,
        events=inputs.events,
        pods=inputs.pods,
        nodes=inputs.nodes,
        changes=list(changes.values()),
        detections=inputs.detections,
        objects=inputs.objects,
        workload=inputs.workload,
        log_patterns=config.log_patterns,
        findings=inputs.findings,
        kb_entries=inputs.kb_entries,
        level=config.level,
    )
    if any(item.kind == LOG_KIND for item in pack.sent):
        pack.prompt_version = INCIDENT_LOGS
    messages = render(load_prompt(pack.prompt_version), pack)
    return PreparedAnalysis(
        inputs=inputs,
        pack=pack,
        redactor=redactor,
        messages=messages,
        prompt_sha256=prompt_sha256(messages),
        prompt_redacted=prompt_text(messages),
        changes=changes,
    )


# ---------------------------------------------------------------- the checks


def _rejected(checks: list[dict[str, str]]) -> CheckedAnswer:
    return CheckedAnswer("rejected", checks, None)


def _skip(name: str) -> dict[str, str]:
    return {"name": name, "status": "skipped", "detail": "not run: an earlier check failed"}


def _named_ids(texts: Iterable[Any], ids: set[str]) -> list[str]:
    """Item ids written in the text that the pack does not hold, in pack-letter order."""
    named = {match for text in texts for match in _ITEM_ID.findall(str(text or ""))}
    return sorted(named - ids, key=lambda i: ("IESCLDGK".index(i[0]), int(i[1:])))


def _check_action(
    action: Mapping[str, Any],
    prepared: PreparedAnalysis,
    subject: Mapping[str, Any],
    config: ChainConfig,
) -> tuple[dict[str, Any] | None, str | None]:
    """(the kept action, None) or (None, why it is dropped) for one re-hydrated action."""
    kind = str(action["kind"])
    citations = [str(c) for c in action["citations"]]
    if not citations:
        return None, "uncited: the action cites no item"
    unknown = sorted(set(citations) - set(prepared.pack.ids))
    if unknown:
        return None, f"unknown_citation: {', '.join(unknown)} (not items of the pack)"
    notes: list[str] = []
    kept: dict[str, Any] = {
        "kind": kind,
        "description": str(action["description"]),
        "change_id": None,
        "patch": None,
        "patch_source": None,
        "risk": str(action["risk"]),
        "undo": str(action["undo"]),
        "citations": citations,
        "validation": None,
        "notes": notes,
    }
    model_patch = action.get("patch")
    items = prepared.pack.items
    objects = prepared.inputs.objects

    if kind == "manual":
        if model_patch is not None:
            notes.append(DISCARDED_MANUAL)
        notes.append(MANUAL_NOTE)
        return kept, None

    if kind == "rollback":
        change_id = str(action.get("change_id") or "")
        item = next((i for i in items if i.kind == "change" and i.source == f"change {change_id}"), None)
        change = prepared.changes.get(change_id)
        if not change_id or item is None or change is None:
            return None, f"unknown change: {change_id or 'no change_id'} is not the change record of a C item"
        rollback = compute_rollback(change, current=objects.get(str(change.get("object") or "")))
        if not rollback.possible or rollback.patch is None:
            return None, f"rollback not offered: {rollback.reason}"
        if model_patch is not None:
            notes.append(DISCARDED_ROLLBACK)
        notes.extend(rollback.notes)
        patch = copy.deepcopy(dict(rollback.patch))
        provenance = {
            "name": "evidence",
            "status": "pass",
            "detail": f"computed by KubePulse from change {change_id} ({item.id}), not written by the model; "
            f"its target is the record's object {rollback.object}",
        }
        kept.update(change_id=change_id, patch=patch, patch_source="computed")
        kept["validation"] = validate_patch(
            patch,
            citations=citations,
            items=items,
            subject=subject,
            config=config,
            effect=lambda: check_incident(patch, objects=objects, computed=True),
            delete_rule=DELETE_RULE,
            sandbox_detail=INCIDENT_SANDBOX,
            current=current_object(objects, patch.get("target") or {}),
            evidence=provenance,
        )
        return kept, None

    # patch and scale: the model's own patch, validated like a remediation's.
    if model_patch is None:
        return None, f"no patch: a {kind} action needs one"
    if action.get("change_id"):
        notes.append(IGNORED_CHANGE)
    kept.update(patch=model_patch, patch_source="model")
    kept["validation"] = validate_patch(
        model_patch,
        citations=citations,
        items=items,
        subject=subject,
        config=config,
        effect=lambda: check_incident(
            model_patch,
            objects=objects,
            pods=prepared.inputs.pods,
            evidence=[i.text for i in items if i.kind != LOG_KIND],
        ),
        delete_rule=DELETE_RULE,
        sandbox_detail=INCIDENT_SANDBOX,
        current=current_object(objects, model_patch.get("target") or {}),
    )
    return kept, None


def check_answer(content: str, prepared: PreparedAnalysis, config: ChainConfig) -> CheckedAnswer:
    """The answer checks, flags and per-action checks of data-formats §9. Pure; CPU only."""
    template = load_prompt(prepared.pack.prompt_version)
    answer, schema_step = schema_check(content, template.schema)
    if answer is None:
        return _rejected([schema_step, _skip("citations")])
    if not answer["insufficient_context"]:
        if not str(answer["probable_cause"]).strip():
            return _rejected(
                [fail("schema", "insufficient_context false needs a probable_cause"), _skip("citations")]
            )
        if not answer["citations"]:
            return _rejected(
                [
                    fail(
                        "schema", "a probable cause needs at least one citation: an uncited cause is rejected"
                    ),
                    _skip("citations"),
                ]
            )
    hydrated: dict[str, Any] = prepared.redactor.rehydrate(answer)
    ids = list(prepared.pack.ids)
    citations = [str(c) for c in hydrated["citations"]]
    unknown = sorted(set(citations) - set(ids))
    if unknown:
        return _rejected(
            [
                schema_step,
                fail("citations", f"unknown_citation: {', '.join(unknown)} (pack items: {', '.join(ids)})"),
            ]
        )
    checks = [
        schema_step,
        {
            "name": "citations",
            "status": "pass",
            "detail": f"{len(set(citations))} cited items, all in the pack of {len(ids)}",
        },
    ]

    flags: list[str] = []
    raw_actions = list(hydrated["actions"])
    named = _named_ids([hydrated["probable_cause"], *(a.get("description") for a in raw_actions)], set(ids))
    if named:
        flags.append(f"the text names {', '.join(named)}, which the pack does not hold")
    actions: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    if hydrated["insufficient_context"]:
        if raw_actions:
            flags.append("the answer is insufficient_context but suggested actions; they were dropped")
            dropped = [
                {
                    "index": index,
                    "kind": str(a["kind"]),
                    "description": str(a["description"]),
                    "reason": "the answer is insufficient_context",
                }
                for index, a in enumerate(raw_actions)
            ]
    else:
        subject = subject_object(prepared.inputs.incident, prepared.inputs.objects)
        for index, action in enumerate(raw_actions):
            kept, reason = _check_action(action, prepared, subject, config)
            if kept is not None:
                actions.append(kept)
            else:
                dropped.append(
                    {
                        "index": index,
                        "kind": str(action["kind"]),
                        "description": str(action["description"]),
                        "reason": str(reason),
                    }
                )
    body = {
        "insufficient_context": bool(hydrated["insufficient_context"]),
        "probable_cause": str(hydrated["probable_cause"]),
        "confidence": float(hydrated["confidence"]),
        "citations": citations,
        "actions": actions,
        "dropped_actions": dropped,
        "flags": flags,
    }
    return CheckedAnswer("insufficient_context" if body["insufficient_context"] else "ok", checks, body)


# ---------------------------------------------------------------- the provider call


async def analyze_incident(
    prepared: PreparedAnalysis,
    provider: LLMProvider,
    *,
    config: AnalysisConfig,
    on_attempt: AttemptHook | None = None,
) -> AnalysisOutcome:
    """Send the prepared (redacted) messages and check the answer. Never raises for a provider
    failure or a crash in the checks; a hook that raises stops the call (no unaudited request)."""
    outcome = AnalysisOutcome(prepared=prepared)
    template = load_prompt(prepared.pack.prompt_version)
    reported: list[Attempt] = []

    async def report(attempt: Attempt) -> None:
        reported.append(attempt)
        outcome.attempts = tuple(reported)
        if on_attempt is not None:
            await on_attempt(attempt, len(reported))

    async def report_rest(attempts: Iterable[Attempt]) -> None:
        """Attempts a provider returned without reporting them (a provider without the hook)."""
        for attempt in attempts:
            if not any(attempt is seen for seen in reported):
                await report(attempt)

    try:
        result = await provider.complete(
            prepared.messages,
            template.schema,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            seed=config.seed,
            on_attempt=report,
        )
    except ProviderError as exc:
        await report_rest(exc.attempts)
        outcome.error = f"{exc.kind}: {exc.message}"
        return outcome
    await report_rest(result.attempts)
    outcome.result = result
    try:
        # CPU work over an answer of up to 4 MiB: in a thread, never on core's event loop.
        outcome.checked = await asyncio.to_thread(check_answer, result.content, prepared, config.chain)
    except Exception as exc:  # noqa: BLE001 - a crash in the checks is a stored failure, not a lost call
        log.warning("incident analysis checks failed with %s", exc.__class__.__name__)
        outcome.error = f"checks: internal error ({exc.__class__.__name__})"
    return outcome


def analysis_document(
    *,
    analysis_id: str,
    incident_id: str,
    provider: str,
    model: str,
    prompt_version: str,
    body: Mapping[str, Any],
    created_at: str,
) -> dict[str, Any]:
    """The data-formats §9 IncidentAnalysis from a checked, re-hydrated answer."""
    return {
        "id": analysis_id,
        "incident_id": incident_id,
        "provider": provider,
        "model": model,
        "prompt_version": prompt_version,
        "insufficient_context": body["insufficient_context"],
        "probable_cause": body["probable_cause"],
        "confidence": body["confidence"],
        "citations": list(body["citations"]),
        "actions": [dict(a) for a in body["actions"]],
        "dropped_actions": [dict(d) for d in body["dropped_actions"]],
        "flags": list(body["flags"]),
        "created_at": created_at,
    }

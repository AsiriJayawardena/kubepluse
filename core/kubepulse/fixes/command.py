"""`kubepulse remediate`: a fix from stored data, without a cluster (data-formats §12).

    case = finding_case(findings, wanted, entries, snapshot)   # or stored_incident(document, snapshot)
    document = await remediate(case, options, provider, Calls(audit_file))

Either code computes the list and one of its changes is picked (`mode: list`), or the model writes a patch
itself (`mode: text`). Everything a run must record is in the document. The caller reads and writes files.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Final, Literal

from kubepulse import __version__
from kubepulse.fixes.choose import (
    Choice,
    ChooseConfig,
    NoneWay,
    Prepared,
    Question,
    ask,
    at_random,
    by_rules,
    prepare_finding,
    prepare_incident,
)
from kubepulse.fixes.choose import provider_call as pick_call
from kubepulse.fixes.evidence import estimate_tokens
from kubepulse.fixes.for_incidents import IncidentCase, incident_case, revision_number
from kubepulse.fixes.model import ADVICE_ONLY, Candidate, Plan, Policy
from kubepulse.fixes.plan import patch_of, plan_finding, plan_incident
from kubepulse.incidents.model import Incident
from kubepulse.incidents.signals import (
    EventRecord,
    event_from_object,
    node_from_object,
    pod_from_object,
    workload_from_object,
)
from kubepulse.kb.model import KBEntry
from kubepulse.remediation.again import SecondTry
from kubepulse.remediation.engine import EngineConfig, Try, provider_call, suggest, tries_document
from kubepulse.remediation.incident import (
    AnalysisConfig,
    IncidentPackInputs,
    analysis_document,
    analyze_incident,
    prepare,
)
from kubepulse.remediation.pack import EvidenceLevel
from kubepulse.remediation.provider import Attempt, LLMProvider, Message, call_record
from kubepulse.snapshot.formats import object_key, utc_now
from kubepulse.snapshot.model import Snapshot

FORMAT: Final = "kubepulse-remediate/v1"
LIST_TOKENS: Final = 400  # for the answer: an id and a reason
TEXT_TOKENS: Final = 1500  # for the answer: a patch with its reasons
MOST_NAMED: Final = 20  # findings an error message lists

Mode = Literal["list", "text"]
Picker = Literal["model", "rules", "random"]
Result = Literal["fix", "none", "nothing_to_offer", "rejected", "no_answer"]


class InputError(Exception):
    """The case cannot be used. The message says why, for the person who gave it."""


@dataclass(frozen=True)
class Options:
    mode: Mode = "list"
    level: EvidenceLevel = "full"
    by: Picker = "model"
    none: NoneWay = "word"
    seed: int = 0  # for the order of the list, the random pick and the model
    keep_dropped: bool = False
    second_try: SecondTry = "off"  # a written patch that a check stopped: `off` keeps it at one request
    log_patterns: bool = False  # the `last_logs` of the incident go into the question (ADR-0014)
    policy: Policy = ADVICE_ONLY
    temperature: float = 0.2
    max_tokens: int | None = None  # None: LIST_TOKENS or TEXT_TOKENS

    @property
    def answer_tokens(self) -> int:
        return self.max_tokens or (LIST_TOKENS if self.mode == "list" else TEXT_TOKENS)

    @property
    def asks_a_model(self) -> bool:
        return self.mode == "text" or self.by == "model"

    @cached_property
    def choose(self) -> ChooseConfig:
        return ChooseConfig(
            temperature=self.temperature,
            max_tokens=self.answer_tokens,
            seed=self.seed,
            level=self.level,
            none=self.none,
            log_patterns=self.log_patterns,
        )


# ---------------------------------------------------------------- requests to the model


class Calls:
    """The requests to the model. Each is a line of the audit file before the next one is sent, and an
    entry without its prompt in the output. An audit file that cannot be written stops the command: at
    the start, so that nothing is sent, or after the request it could not record."""

    def __init__(self, audit: Path | None = None) -> None:
        if audit is not None:
            audit.open("a", encoding="utf-8").close()
        self.audit = audit
        self.made: list[dict[str, Any]] = []

    def add(self, record: Mapping[str, Any], messages: Sequence[Message]) -> None:
        if self.audit is not None:
            with self.audit.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        self.made.append(
            {
                **{key: record[key] for key in ("id", "ts", "outcome", "error")},
                "prompt_version": record["params"]["prompt_version"],
                "prompt_sha256": record["prompt_sha256"],
                "tokens_estimate": estimate_tokens("".join(m["content"] for m in messages)),
                **{key: record[key] for key in ("tokens_in", "tokens_out", "latency_ms", "response")},
            }
        )


# ---------------------------------------------------------------- the case


@dataclass(frozen=True)
class Written:
    """What came of a patch that a model wrote."""

    result: Result
    pack: Mapping[str, Any]
    patch: Mapping[str, Any] | None = None
    error: str | None = None
    # The suggestion and its validation with every try, or the analysis.
    parts: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StoredFinding:
    """A finding of the analyzer (§4), its knowledge base entry and the cluster before the upgrade."""

    finding: Mapping[str, Any]
    entry: KBEntry
    snapshot: Snapshot

    def describe(self) -> dict[str, Any]:
        keys = ("id", "kb_id", "object", "current_version", "target_version", "kb_version", "snapshot_id")
        return {"kind": "finding", **{key: self.finding.get(key) for key in keys}}

    def plan(self, options: Options) -> Plan:
        return plan_finding(
            self.finding,
            self.entry,
            self.snapshot,
            options.policy,
            seed=options.seed,
            keep_dropped=options.keep_dropped,
        )

    def question(self, plan: Plan, config: ChooseConfig) -> Prepared:
        return prepare_finding(plan, self.finding, self.entry, self.snapshot, config)

    async def written_by(self, provider: LLMProvider, options: Options, calls: Calls) -> Written:
        """The free-text suggestion of §6, checked like the product's. With `second_try`, a patch that a
        check stopped gets one more answer."""
        suggestion_id = f"s_{secrets.token_hex(8)}"
        config = EngineConfig(
            temperature=options.temperature,
            max_tokens=options.answer_tokens,
            seed=options.seed,
            level=options.level,
            second_try=options.second_try,
        )

        async def audit(asked: Try, attempt: Attempt, number: int) -> None:
            record = provider_call(
                asked, attempt, number, provider=provider, config=config, suggestion_id=suggestion_id
            )
            calls.add(record, asked.messages)

        grounded = options.level != "object"
        outcome = await suggest(
            self.finding,
            self.entry,
            self.snapshot,
            provider,
            grounded=grounded,
            config=config,
            on_attempt=audit,
        )
        pack = outcome.pack.stored()
        tries = tries_document(
            outcome,
            suggestion_id=suggestion_id,
            finding_id=str(self.finding["id"]),
            provider=provider,
            grounded=grounded,
            created_at=utc_now(),
        )
        parts: dict[str, Any] = {"tries": tries}
        if (chain := outcome.chain) is None:
            return Written("no_answer", pack, error=outcome.error, parts=parts)
        parts.update(
            {key: one[key] for one in tries if one["counts"] for key in ("suggestion", "validation")}
        )
        if (answer := chain.answer) is None:
            return Written("rejected", pack, error="the answer does not match the schema", parts=parts)
        patch = answer.get("patch")
        if answer.get("status") != "ok" or patch is None:
            return Written("none", pack, parts=parts)
        return Written("fix" if chain.valid else "rejected", pack, patch=patch, parts=parts)


@dataclass(frozen=True)
class StoredIncident:
    """An incident as the API answered it, and the cluster while it was open."""

    case: IncidentCase
    changes: tuple[Mapping[str, Any], ...]  # the change records (§8), without what the API adds
    events: tuple[EventRecord, ...] = ()

    @property
    def snapshot(self) -> Snapshot:
        return self.case.snapshot

    def describe(self) -> dict[str, Any]:
        incident = self.case.incident
        return {
            "kind": "incident",
            "id": incident.id,
            "type": incident.type,
            "entity": {"kind": incident.entity_kind, "key": incident.entity_key},
            "opened_at": incident.opened_at,
            "snapshot_at": self.snapshot.meta.collected_at,
            "snapshot_id": self.snapshot.meta.id,
        }

    def plan(self, options: Options) -> Plan:
        return plan_incident(
            self.case.incident,
            self.changes,
            self.snapshot,
            options.policy,
            seed=options.seed,
            keep_dropped=options.keep_dropped,
        )

    def question(self, plan: Plan, config: ChooseConfig) -> Prepared:
        return prepare_incident(plan, self.case, config)

    def pack_inputs(self) -> IncidentPackInputs:
        """What core gathers for an analysis (`service.incidents.analysis_inputs`), from the snapshot."""
        incident, snapshot = self.case.incident, self.snapshot
        found = (snapshot.get(key) for key in incident.affected.pod_keys)
        pods = [pod_from_object(obj, lookup=snapshot.get) for obj in found if obj is not None]
        nodes = snapshot.objects_of("Node")
        namespace = (self.case.workload or {}).get("metadata", {}).get("namespace")
        services = [s for s in snapshot.objects_of("Service") if s["metadata"].get("namespace") == namespace]
        keys = {
            incident.entity_key,
            *incident.affected.pod_keys,
            *(configmap for pod in pods for configmap in pod.configmaps),
            *(change.object for change in self.case.changes),
        }
        named = {key: obj for key in sorted(keys) if (obj := snapshot.get(key)) is not None}
        return IncidentPackInputs(
            incident=incident,
            events=self.events,
            pods=pods,
            nodes=[node_from_object(node, agent="unknown") for node in nodes],
            changes=[change.document for change in self.case.changes],
            objects={**named, **{object_key(obj): obj for obj in (*nodes, *services)}},
            workload=workload_from_object(self.case.workload) if self.case.workload else None,
        )

    async def written_by(self, provider: LLMProvider, options: Options, calls: Calls) -> Written:
        """The free-text analysis of §9, checked like the product's."""
        analysis_id = f"a_{secrets.token_hex(8)}"
        config = AnalysisConfig(
            temperature=options.temperature,
            max_tokens=options.answer_tokens,
            seed=options.seed,
            level=options.level,
            log_patterns=options.log_patterns,
        )
        prepared = prepare(self.pack_inputs(), config)
        version = prepared.pack.prompt_version

        async def audit(attempt: Attempt, number: int) -> None:
            record = call_record(
                attempt,
                provider,
                kind="incident_analysis",
                params=config.params(
                    structured_output=attempt.structured_output, attempt=number, prompt_version=version
                ),
                prompt_sha256=prepared.prompt_sha256,
                prompt_redacted=prepared.prompt_redacted,
                analysis_id=analysis_id,
            )
            calls.add(record, prepared.messages)

        outcome = await analyze_incident(prepared, provider, config=config, on_attempt=audit)
        pack = prepared.pack.stored()
        if (checked := outcome.checked) is None:
            return Written("no_answer", pack, error=outcome.error)
        if checked.body is None:
            failed = "; ".join(c["detail"] for c in checked.checks if c["status"] == "fail")
            return Written("rejected", pack, error=failed)
        analysis = analysis_document(
            analysis_id=analysis_id,
            incident_id=self.case.incident.id,
            provider=provider.name,
            model=outcome.model or provider.model,
            prompt_version=version,
            body=checked.body,
            created_at=utc_now(),
        )
        changes = [a for a in checked.body["actions"] if a["patch"] is not None]
        valid = [a for a in changes if a["validation"]["valid"]]
        result: Result = "fix" if valid else "rejected" if changes else "none"
        first = next(iter(valid or changes), None)
        patch = None if first is None else first["patch"]
        return Written(result, pack, patch=patch, parts={"analysis": analysis})


Case = StoredFinding | StoredIncident


def finding_case(
    findings: Sequence[Mapping[str, Any]],
    wanted: str | None,
    entries: Mapping[str, KBEntry],
    snapshot: Snapshot,
) -> StoredFinding:
    """The one finding that `wanted` names by its id or KB id. Without `wanted` there must be only one."""
    if not findings:
        raise InputError("the analyzer has no finding for this snapshot and target")
    matches = [f for f in findings if wanted is None or wanted in (f["id"], f["kb_id"])]
    if len(matches) != 1:
        what = f"no finding has the id {wanted!r}" if not matches else "more than one finding fits"
        shown = [_named(f) for f in (matches or findings)[:MOST_NAMED]]
        raise InputError("\n  ".join([f"{what}; give one of these ids with --finding:", *shown]))
    finding = matches[0]
    return StoredFinding(finding, entries[str(finding["kb_id"])], snapshot)


def _named(finding: Mapping[str, Any]) -> str:
    obj = finding["object"]
    name = "/".join(filter(None, (obj.get("namespace"), obj.get("name"))))
    return f"{finding['id']}  {finding['kb_id']}  {obj.get('kind')} {name}"


def stored_incident(document: Any, snapshot: Snapshot) -> StoredIncident:
    """The incident in an answer of `GET /api/v1/incidents/{id}`, or in the form `{status, body}`."""
    if isinstance(document, Mapping) and "body" in document:
        document = document["body"]
    if not isinstance(document, Mapping):
        raise InputError("the incident file holds no JSON object")
    try:
        incident = Incident.from_dict(document)
    except ValueError as exc:
        raise InputError(f"the file holds no incident: {exc}") from None
    parts = {key: document.get(key) or [] for key in ("changes", "events")}
    for key, part in parts.items():
        if not isinstance(part, list) or not all(isinstance(item, Mapping) for item in part):
            raise InputError(f"the incident file: `{key}` is not a list of objects")
    # What the API adds is worked out again, and `likely_trigger` would tell a model what the rules think.
    changes = [
        {k: v for k, v in c.items() if k not in ("likely_trigger", "rollback")} for c in parts["changes"]
    ]
    case = incident_case(incident, changes, snapshot)
    if incident.entity_kind == "workload" and case.workload is None:
        raise InputError(
            f"the snapshot does not hold {incident.entity_key}: take it while the incident is open"
        )
    events = tuple(e for e in map(event_from_object, parts["events"]) if e is not None)
    return StoredIncident(case, tuple(changes), events)


# ---------------------------------------------------------------- the command


async def remediate(
    case: Case, options: Options, provider: LLMProvider | None, calls: Calls
) -> dict[str, Any]:
    """The §12 document. `provider` may be None when no model is asked."""
    if options.asks_a_model and provider is None:
        raise InputError("a model has to answer, and none is given")
    if options.second_try != "off" and not (options.mode == "text" and isinstance(case, StoredFinding)):
        raise InputError("a second try is for a patch that a model writes for a finding")
    if options.log_patterns and not isinstance(case, StoredIncident):
        raise InputError("only an incident has log patterns")
    empty = ("result", "plan", "pack", "choice", "suggestion", "analysis", "validation", "tries", "fix")
    document: dict[str, Any] = {
        "format": FORMAT,
        "kubepulse_version": __version__,
        "case": case.describe(),
        "settings": _settings(options, provider if options.asks_a_model else None),
        **dict.fromkeys(empty),
        "calls": calls.made,
        "error": None,
        "started_at": utc_now(),
    }
    clock = time.perf_counter()
    if options.mode == "text" and provider is not None:
        document.update(await _write(case, options, provider, calls))
    else:
        document.update(await _pick(case, options, provider, calls))
    took = round((time.perf_counter() - clock) * 1000)
    document["completed_at"] = utc_now()
    document["code_ms"] = max(0, took - sum(call["latency_ms"] for call in calls.made))
    return document


async def _pick(case: Case, options: Options, provider: LLMProvider | None, calls: Calls) -> dict[str, Any]:
    plan = case.plan(options)
    listed: dict[str, Any] = {"plan": {"order_seed": plan.order_seed, **plan.to_dict()}}
    if not plan.candidates:
        return {**listed, "result": "nothing_to_offer"}
    if options.by == "random":
        choice = at_random(plan, options.seed)
    elif options.by == "rules" or provider is None:
        choice = by_rules(plan)
    else:
        prepared = case.question(plan, options.choose)
        listed["pack"] = prepared.evidence.stored()

        async def audit(question: Question, attempt: Attempt, number: int) -> None:
            record = pick_call(question, attempt, number, provider=provider, config=prepared.config)
            calls.add(record, question.messages)

        choice = await ask(prepared, provider, on_attempt=audit)
    picked = plan.candidate(choice.candidate_id)
    result: Result = "none" if picked is None else "fix"
    if options.by == "model" and choice.by == "rules":
        result = "no_answer"
    fix = None if picked is None else _fix(picked, choice, case.snapshot)
    return {**listed, "choice": choice.to_dict(), "result": result, "fix": fix, "error": choice.error}


async def _write(case: Case, options: Options, provider: LLMProvider, calls: Calls) -> dict[str, Any]:
    written = await case.written_by(provider, options, calls)
    fix = {"source": f"kubepulse remediate: written by {provider.model}", "patch": written.patch}
    return {
        **written.parts,
        "result": written.result,
        "pack": written.pack,
        "fix": fix if written.patch is not None else None,
        "error": written.error,
    }


def _fix(candidate: Candidate, choice: Choice, snapshot: Snapshot) -> dict[str, Any]:
    """The change as a fix file of the test harness (scenarios.md)."""
    source = f"kubepulse remediate: {candidate.id} {candidate.action}, picked by {choice.by}"
    target, earlier = candidate.target, candidate.previous_revision
    if candidate.operations is not None:
        return {"source": source, "patch": patch_of(target, candidate.operations)}
    if earlier is None:
        raise AssertionError(f"{candidate.id} has neither operations nor an earlier revision")
    replica_set = snapshot.get(f"apps/ReplicaSet/{target.namespace}/{earlier.replica_set}")
    undo = {
        "apiVersion": target.api_version,
        "kind": target.kind,
        "namespace": target.namespace,
        "name": target.name,
        "replica_set": earlier.replica_set,
        "to_revision": revision_number(replica_set or {}) or None,
    }
    return {"source": source, "patch": None, "rollout_undo": undo}


def _settings(options: Options, provider: LLMProvider | None) -> dict[str, Any]:
    lists = options.mode == "list"
    return {
        "mode": options.mode,
        "evidence": options.level if options.asks_a_model else None,
        "by": options.by if lists else None,
        "none": options.none if lists and options.asks_a_model else None,
        "seed": options.seed,
        "keep_dropped": options.keep_dropped,
        "second_try": None if lists else options.second_try,
        "provider": provider.name if provider else None,
        "model": provider.model if provider else None,
        "temperature": options.temperature if provider else None,
        "max_tokens": options.answer_tokens if provider else None,
        # Only when it is on, so that the output of every other run stays what it was.
        **({"log_patterns": True} if options.log_patterns else {}),
    }

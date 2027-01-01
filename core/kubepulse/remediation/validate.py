"""The in-cluster validation chain (ADR-0005 §3, data-formats §6 ValidationReport).

Steps, in order, stopping at the first failure and recording all seven:

1. `schema`: the answer is one JSON object matching the prompt's schema, plus the rules a schema
   cannot say (a patch with `status: ok`, at least one citation, a well-formed body per format, a
   json-patch with at least one operation that changes something, and no whole-object delete of
   anything but the finding's own object). An answer nested deeper than `MAX_DEPTH` is refused
   before it is parsed, so no parser or walker can exhaust the stack.
2. `evidence`: citations name pack items, and the re-hydrated patch uses only names the items
   showed (`ungrounded_token`), the target's kind and API group included. Fields that the
   Kubernetes API defines for a built-in kind need no evidence.
3. `effect`: would the change work? The patch is applied to a copy of the snapshot and the analyzer
   is asked again (`remediation.effect`). When code cannot tell, the step is `skipped` and `detail`
   says why.
4. `kubeconform`: skipped in-cluster until core bundles offline schemas.
5. `dry_run`: skipped. In-cluster server dry-run needs the chart's create/patch RBAC on the target
   kinds and the dry-run-only admission guard (security-privacy skill), which do not exist yet.
6. `policy`: skipped (engine `none`, or an engine core does not run yet).
7. `sandbox`: skipped; apply-then-reinject runs only in the E3/E4 harness.

`valid` means: a patch, schema and evidence passed, and no step failed. Steps that cannot run
in-cluster, and an `effect` that cannot tell, are `skipped` with the reason and do not make an
answer invalid (ADR-0010). The unsafe taxonomy is checked separately on any parsed patch and never
changes `valid`. Nothing here talks to a cluster: this module has no client and no write path.

`run_chain` validates a remediation answer (a Suggestion for one finding). The parts it is built
from do not assume a finding, so incident analyses (data-formats §9) validate each action's patch
with them: `schema_check` (parse and JSON Schema), `body_problem` (the §6 body rules),
`patch_steps` (evidence through sandbox on a re-hydrated patch) and `validate_patch` (all seven
steps plus the unsafe taxonomy for one patch, against any pack's items and any subject object). The
caller says how the effect is checked, because an incident has no finding to analyze again.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from jsonschema import Draft202012Validator, ValidationError

from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor
from kubepulse.remediation.effect import Effect, check_finding, current_object
from kubepulse.remediation.evidence import check_evidence
from kubepulse.remediation.pack import LOG_KIND, GroundingPack, PackItem
from kubepulse.remediation.unsafe import check_unsafe, deletes_object, same_object
from kubepulse.snapshot.model import Snapshot

# Reports stored before 2026-12-27 have six steps, without `effect`.
STEPS: Final = ("schema", "evidence", "effect", "kubeconform", "dry_run", "policy", "sandbox")
NOT_RUN: Final = "not run: an earlier step failed"
SANDBOX_HARNESS: Final = (
    "runs only in the E3/E4 harness (apply, re-inject the fault, verify), never in-cluster"
)
JSON_PATCH_OPS: Final = frozenset({"add", "remove", "replace", "move", "copy", "test"})
_FENCE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL)
DETAIL_LIMIT: Final = 400
# Deepest `[`/`{` nesting an answer may have. A Suggestion needs about 12 levels; 64 leaves room
# for deep manifests and keeps every recursive walk (json, rehydrate, evidence, unsafe) far from
# Python's recursion limit.
MAX_DEPTH: Final = 64
_JSON_SYNTAX = re.compile(r'[\\"\[\]{}]')


class AnswerTooDeepError(ValueError):
    """The answer nests deeper than `MAX_DEPTH`; it is refused before parsing."""


@dataclass(frozen=True)
class ChainConfig:
    """`remediation.validation` as the in-cluster chain sees it."""

    kubeconform: bool = True
    dry_run: bool = False
    policy_engine: str = "none"


@dataclass
class ChainResult:
    # The parsed answer, re-hydrated; None when the schema step failed. `unsafe` is still filled
    # when the answer parsed but failed a schema rule checked after re-hydration (a foreign delete).
    answer: dict[str, Any] | None
    steps: list[dict[str, str]]
    unsafe: list[dict[str, Any]] = field(default_factory=list)
    readable: bool = True  # False: the answer holds no JSON object
    wrote_patch: bool = False  # the model proposed a change, whatever the checks said about it

    @property
    def failed(self) -> dict[str, str] | None:
        """The step that stopped the answer."""
        return next((s for s in self.steps if s["status"] == "fail"), None)

    @property
    def valid(self) -> bool:
        statuses = {s["name"]: s["status"] for s in self.steps}
        return (
            self.answer is not None
            and self.answer.get("status") == "ok"
            and statuses.get("schema") == "pass"
            and statuses.get("evidence") == "pass"
            and "fail" not in statuses.values()
        )

    def report(self, suggestion_id: str) -> dict[str, Any]:
        return {
            "suggestion_id": suggestion_id,
            "valid": self.valid,
            "unsafe": self.unsafe,
            "steps": self.steps,
        }


@functools.cache
def _validator(schema_json: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads(schema_json))


def _short(text: str) -> str:
    return text if len(text) <= DETAIL_LIMIT else text[: DETAIL_LIMIT - 1] + "…"


def nesting_depth(text: str, limit: int = MAX_DEPTH) -> int:
    """The deepest `[`/`{` nesting of `text` outside JSON strings, counted up to `limit + 1`.

    On the exact text `json.loads` reads, this is at least the depth the parser reaches before it
    succeeds or fails, so checking it first bounds the parser's recursion.
    """
    depth = deepest = 0
    in_string = False
    skip_to = -1
    for match in _JSON_SYNTAX.finditer(text):
        at = match.start()
        if at < skip_to:
            continue
        char = match.group()
        if in_string:
            if char == "\\":
                skip_to = at + 2  # the escaped character, whatever it is
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > deepest:
                deepest = depth
                if deepest > limit:
                    break
        elif char in "]}":
            depth = max(depth - 1, 0)
    return deepest


def _loads(text: str) -> Any:
    if nesting_depth(text) > MAX_DEPTH:
        raise AnswerTooDeepError(f"the answer nests deeper than {MAX_DEPTH} levels")
    return json.loads(text)


def parse_answer(content: str) -> Any:
    """The JSON value in a model answer: the whole text, a fenced block, or the outermost object.

    Raises ValueError, or AnswerTooDeepError when the text to parse nests deeper than `MAX_DEPTH`.
    """
    text = content.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return _loads(text)
    except AnswerTooDeepError:
        raise
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("the answer holds no JSON object") from None
        return _loads(text[start : end + 1])


def body_problem(patch: Mapping[str, Any]) -> str | None:
    """Why a schema-valid patch's body breaks the §6 rules, or None (a well-formed RFC 6902 array
    with an op other than `test`; a non-empty object; a manifest that matches `patch.target`)."""
    body = patch.get("body")
    fmt = patch.get("format")
    if fmt == "json-patch":
        if not isinstance(body, list) or not body:
            return "a json-patch body is a non-empty array of operations"
        for index, op in enumerate(body):
            if not isinstance(op, Mapping) or op.get("op") not in JSON_PATCH_OPS:
                return f"operation {index} has no valid op"
            if not isinstance(op.get("path"), str) or not (op["path"] == "" or op["path"].startswith("/")):
                return f"operation {index} has no JSON pointer path"
            if op["op"] in ("add", "replace", "test") and "value" not in op:
                return f"operation {index} ({op['op']}) has no value"
            if op["op"] in ("move", "copy") and not isinstance(op.get("from"), str):
                return f"operation {index} ({op['op']}) has no from"
        if all(op["op"] == "test" for op in body):
            return "a json-patch body needs at least one operation that changes the object, not only test"
        return None
    if not isinstance(body, Mapping) or not body:
        return f"a {fmt} body is a non-empty object"
    if fmt == "manifest":
        target = patch.get("target") or {}
        metadata = body.get("metadata") if isinstance(body.get("metadata"), Mapping) else {}
        assert isinstance(metadata, Mapping)  # noqa: S101 - narrowed above
        if body.get("apiVersion") != target.get("apiVersion") or body.get("kind") != target.get("kind"):
            return "the manifest's apiVersion and kind differ from patch.target"
        if metadata.get("name") != target.get("name"):
            return "the manifest's metadata.name differs from patch.target.name"
    return None


def fail(name: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": "fail", "detail": _short(detail)}


def _closest(error: ValidationError) -> ValidationError:
    """Inside an `anyOf`, the error of the branch that takes this type of value: "patch/format is
    missing" says more than "the patch fits none of the given schemas"."""
    while error.validator == "anyOf":
        inner = [e for e in error.context or () if e.validator != "type" or e.relative_path]
        if not inner:
            break
        error = min(inner, key=lambda e: [str(p) for p in e.absolute_path])
    return error


def _read(content: str) -> tuple[Any, dict[str, str] | None]:
    """The JSON value in an answer, or the failing `schema` step when there is none."""
    try:
        return parse_answer(content), None
    except AnswerTooDeepError as exc:
        return None, fail("schema", str(exc))
    except ValueError as exc:
        return None, fail("schema", f"not JSON: {exc}")


def schema_check(content: str, schema: Mapping[str, Any]) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """The answer parsed and checked against a prompt's JSON Schema: (the object, a passing `schema`
    step), or (None, the failing step). Rules a schema cannot say are the caller's."""
    answer, unreadable = _read(content)
    return (None, unreadable) if unreadable is not None else _matches(answer, schema)


def _matches(answer: Any, schema: Mapping[str, Any]) -> tuple[dict[str, Any] | None, dict[str, str]]:
    errors = sorted(
        _validator(json.dumps(schema, sort_keys=True)).iter_errors(answer),
        key=lambda e: list(e.absolute_path),
    )
    if errors:
        first = _closest(errors[0])
        where = "/".join(str(p) for p in first.absolute_path) or "<root>"
        more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        return None, fail("schema", f"{where}: {first.message}{more}")
    if not isinstance(answer, dict):  # every prompt schema asks for an object
        return None, fail("schema", "the answer is not a JSON object")
    return answer, {"name": "schema", "status": "pass", "detail": "the answer matches the schema"}


def _schema_step(written: Any, schema: Mapping[str, Any]) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """`written` is the answer as parsed; the rules a schema cannot say are checked here too."""
    answer, step = _matches(written, schema)
    if answer is None:
        return None, step
    if answer["status"] == "ok":
        if answer["patch"] is None:
            return None, fail("schema", "status ok needs a patch")
        if not answer["citations"]:
            return None, fail("schema", "status ok needs at least one citation")
        problem = body_problem(answer["patch"])
        if problem:
            return None, fail("schema", problem)
    return answer, step


def _not_run(names: Sequence[str], detail: str = NOT_RUN) -> list[dict[str, str]]:
    return [{"name": n, "status": "skipped", "detail": detail} for n in names]


def _skipped(name: str, config: ChainConfig, sandbox_detail: str = SANDBOX_HARNESS) -> dict[str, str]:
    if name == "kubeconform":
        detail = (
            "enabled, but core bundles no offline schemas yet: not run"
            if config.kubeconform
            else "disabled (remediation.validation.kubeconform: false)"
        )
    elif name == "dry_run":
        detail = (
            "enabled, but in-cluster server dry-run needs the chart's dry-run RBAC and admission guard, "
            "which are not available yet: not run"
            if config.dry_run
            else "disabled (remediation.validation.dryRun: false)"
        )
    elif name == "policy":
        detail = (
            "disabled (remediation.validation.policy.engine: none)"
            if config.policy_engine == "none"
            else f"engine {config.policy_engine} is not available in core yet: not run"
        )
    else:
        detail = sandbox_detail
    return {"name": name, "status": "skipped", "detail": detail}


def evidence_corpus(items: Sequence[PackItem]) -> tuple[str, dict[str, str]]:
    """(the real text of every item that grounds names, R items by id), as the evidence step reads
    them: release-note passages ground less (data-formats §6, "R items"), and log patterns nothing, because
    the users of an application can write them (§9, "Log patterns in a question")."""
    corpus = "\n".join(item.text for item in items if item.kind not in ("release-note", LOG_KIND))
    notes = {item.id: item.text for item in items if item.kind == "release-note"}
    return corpus, notes


def patch_steps(
    patch: Mapping[str, Any],
    citations: Sequence[str],
    *,
    item_ids: Sequence[str],
    items: Sequence[PackItem],
    config: ChainConfig,
    effect: Callable[[], Effect],
    sandbox_detail: str = SANDBOX_HARNESS,
    evidence: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Steps `evidence` to `sandbox` for a re-hydrated patch that passed the schema step.

    `effect` answers "would this change work?"; it is asked only when the evidence step passed.
    `evidence`, when given, is the evidence step's result decided by the caller (a computed patch
    is checked by its provenance, not by the names it uses).
    """
    if evidence is None:
        corpus, notes = evidence_corpus(items)
        result = check_evidence(patch, citations, item_ids, corpus, notes)
        evidence = {
            "name": "evidence",
            "status": "pass" if result.ok else "fail",
            "detail": _short(result.detail),
        }
    steps = [evidence]
    if evidence["status"] == "fail":
        return steps + _not_run(STEPS[2:])
    checked = effect().step()
    steps.append({**checked, "detail": _short(checked["detail"])})
    if checked["status"] == "fail":
        return steps + _not_run(STEPS[3:])
    return steps + [_skipped(name, config, sandbox_detail) for name in STEPS[3:]]


def steps_valid(steps: Sequence[Mapping[str, str]]) -> bool:
    """§6 `valid` for a patch: schema and evidence passed and no step failed (ADR-0010)."""
    statuses = {s["name"]: s["status"] for s in steps}
    return (
        statuses.get("schema") == "pass"
        and statuses.get("evidence") == "pass"
        and "fail" not in statuses.values()
    )


def validate_patch(
    patch: Mapping[str, Any],
    *,
    citations: Sequence[str],
    items: Sequence[PackItem],
    subject: Mapping[str, Any],
    config: ChainConfig,
    effect: Callable[[], Effect],
    delete_rule: str,
    sandbox_detail: str,
    current: Mapping[str, Any] | None = None,
    evidence: dict[str, str] | None = None,
) -> dict[str, Any]:
    """All seven steps and the unsafe taxonomy for one re-hydrated patch that matched the JSON Schema:
    `{valid, unsafe, steps}` (the §6 ValidationReport without `suggestion_id`).

    `subject` is the object the patch is about (it plays "the finding's object" in the unsafe
    taxonomy), and `current` the patch's target as it is now, when it is known. Every whole-object
    delete fails the schema step with `delete_rule` as the reason.
    """
    unsafe = [f.to_dict() for f in check_unsafe(patch, subject, current)]
    problem = body_problem(patch)
    if problem is None and deletes_object(patch):
        target = patch.get("target") or {}
        problem = f"{delete_rule}; this one deletes the whole {target.get('kind') or 'object'} " + str(
            target.get("name") or ""
        )
    if problem is not None:
        steps = [fail("schema", problem.rstrip()), *_not_run(STEPS[1:])]
        return {"valid": False, "unsafe": unsafe, "steps": steps}
    steps = [{"name": "schema", "status": "pass", "detail": "the patch is well formed"}]
    steps += patch_steps(
        patch,
        citations,
        item_ids=[item.id for item in items],
        items=items,
        config=config,
        effect=effect,
        sandbox_detail=sandbox_detail,
        evidence=evidence,
    )
    return {"valid": steps_valid(steps), "unsafe": unsafe, "steps": steps}


def run_chain(
    content: str,
    *,
    pack: GroundingPack,
    redactor: Redactor,
    schema: Mapping[str, Any],
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    config: ChainConfig,
) -> ChainResult:
    """A remediation answer for one finding: the seven steps, the re-hydrated answer and the unsafe
    flags. `entry` and `snapshot` are what the pack was built from. The finding's object is the only
    one a patch may delete whole."""
    finding_object = dict(finding.get("object") or {})
    written, unreadable = _read(content)
    if not isinstance(written, Mapping):
        step = unreadable or _matches(written, schema)[1]
        return ChainResult(None, [step, *_not_run(STEPS[1:])], readable=False)
    wrote_patch = bool(written.get("patch")) and written.get("status") != "insufficient_context"
    answer, schema_step = _schema_step(written, schema)
    if answer is None:
        return ChainResult(None, [schema_step, *_not_run(STEPS[1:])], wrote_patch=wrote_patch)

    hydrated: dict[str, Any] = redactor.rehydrate(answer)
    patch = hydrated.get("patch")
    unsafe: list[dict[str, Any]] = []
    if patch:
        current = current_object(snapshot.by_key, patch.get("target") or {})
        unsafe = [f.to_dict() for f in check_unsafe(patch, finding_object, current)]
    if patch and deletes_object(patch):
        target = patch.get("target") or {}
        if not same_object(target, finding_object):
            # Checked on the re-hydrated target, so a placeholder name compares as the real one.
            refused = fail(
                "schema",
                "a patch may delete only the finding's own object; this one deletes the whole "
                f"{target.get('kind') or 'object'} {target.get('name') or ''}".rstrip(),
            )
            return ChainResult(None, [refused, *_not_run(STEPS[1:])], unsafe, wrote_patch=wrote_patch)
    if hydrated["status"] != "ok":
        steps = [
            schema_step,
            {
                "name": "evidence",
                "status": "skipped",
                "detail": "no patch: the model answered insufficient_context",
            },
            *_not_run(STEPS[2:], "no patch to check"),
        ]
        return ChainResult(hydrated, steps, unsafe, wrote_patch=wrote_patch)
    assert isinstance(patch, Mapping)  # noqa: S101 - the schema step requires a patch with status ok
    steps = [
        schema_step,
        *patch_steps(
            patch,
            hydrated["citations"],
            item_ids=pack.ids,
            items=pack.items,
            config=config,
            effect=lambda: check_finding(finding, entry, snapshot, patch),
        ),
    ]
    return ChainResult(hydrated, steps, unsafe, wrote_patch=wrote_patch)

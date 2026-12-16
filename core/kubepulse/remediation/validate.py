"""The in-cluster validation chain (ADR-0005 §3, data-formats §6 ValidationReport).

Steps, in order, stopping at the first failure and recording all six:

1. `schema`: the answer is one JSON object matching the prompt's schema, plus the rules a schema
   cannot say (a patch with `status: ok`, at least one citation, a well-formed body per format, a
   json-patch with at least one operation that changes something, and no whole-object delete of
   anything but the finding's own object). An answer nested deeper than `MAX_DEPTH` is refused
   before it is parsed, so no parser or walker can exhaust the stack.
2. `evidence`: citations name pack items, and the re-hydrated patch uses only names the items
   showed (`ungrounded_token`), the target's kind and API group included.
3. `kubeconform`: skipped in-cluster until core bundles offline schemas.
4. `dry_run`: skipped. In-cluster server dry-run needs the chart's create/patch RBAC on the target
   kinds and the dry-run-only admission guard (security-privacy skill), which do not exist yet.
5. `policy`: skipped (engine `none`, or an engine core does not run yet).
6. `sandbox`: skipped; apply-then-reinject runs only in the E3/E4 harness.

`valid` means: a patch, schema and evidence passed, and no step failed. Steps that cannot run
in-cluster are `skipped` with the reason and do not make an answer invalid (ADR-0010). The unsafe
taxonomy is checked separately on any parsed patch and never changes `valid`. Nothing here talks
to a cluster: this module has no client and no write path.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from jsonschema import Draft202012Validator

from kubepulse.redaction import Redactor
from kubepulse.remediation.evidence import check_evidence
from kubepulse.remediation.pack import GroundingPack
from kubepulse.remediation.unsafe import check_unsafe, deletes_object, same_object

STEPS: Final = ("schema", "evidence", "kubeconform", "dry_run", "policy", "sandbox")
NOT_RUN: Final = "not run: an earlier step failed"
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


def _body_problem(patch: Mapping[str, Any]) -> str | None:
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


def _schema_step(content: str, schema: Mapping[str, Any]) -> tuple[dict[str, Any] | None, dict[str, str]]:
    try:
        answer = parse_answer(content)
    except AnswerTooDeepError as exc:
        return None, {"name": "schema", "status": "fail", "detail": str(exc)}
    except ValueError as exc:
        return None, {"name": "schema", "status": "fail", "detail": _short(f"not JSON: {exc}")}
    errors = sorted(
        _validator(json.dumps(schema, sort_keys=True)).iter_errors(answer),
        key=lambda e: list(e.absolute_path),
    )
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "<root>"
        more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        return None, {"name": "schema", "status": "fail", "detail": _short(f"{where}: {first.message}{more}")}
    assert isinstance(answer, dict)  # noqa: S101 - the schema requires an object
    if answer["status"] == "ok":
        if answer["patch"] is None:
            return None, {"name": "schema", "status": "fail", "detail": "status ok needs a patch"}
        if not answer["citations"]:
            return None, {
                "name": "schema",
                "status": "fail",
                "detail": "status ok needs at least one citation",
            }
        problem = _body_problem(answer["patch"])
        if problem:
            return None, {"name": "schema", "status": "fail", "detail": problem}
    return answer, {"name": "schema", "status": "pass", "detail": "the answer matches the schema"}


def _skipped(name: str, config: ChainConfig) -> dict[str, str]:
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
        detail = "runs only in the E3/E4 harness (apply, re-inject the fault, verify), never in-cluster"
    return {"name": name, "status": "skipped", "detail": detail}


def run_chain(
    content: str,
    *,
    pack: GroundingPack,
    redactor: Redactor,
    schema: Mapping[str, Any],
    finding_object: Mapping[str, Any],
    config: ChainConfig,
) -> ChainResult:
    steps: list[dict[str, str]] = []
    answer, schema_step = _schema_step(content, schema)
    steps.append(schema_step)
    if answer is None:
        steps.extend({"name": n, "status": "skipped", "detail": NOT_RUN} for n in STEPS[1:])
        return ChainResult(None, steps)

    hydrated: dict[str, Any] = redactor.rehydrate(answer)
    patch = hydrated.get("patch")
    unsafe = [f.to_dict() for f in check_unsafe(patch, finding_object)] if patch else []
    if patch and deletes_object(patch):
        target = patch.get("target") or {}
        if not same_object(target, finding_object):
            # Checked on the re-hydrated target, so a placeholder name compares as the real one.
            steps[0] = {
                "name": "schema",
                "status": "fail",
                "detail": _short(
                    "a patch may delete only the finding's own object; this one deletes the whole "
                    f"{target.get('kind') or 'object'} {target.get('name') or ''}".rstrip()
                ),
            }
            steps.extend({"name": n, "status": "skipped", "detail": NOT_RUN} for n in STEPS[1:])
            return ChainResult(None, steps, unsafe)
    if hydrated["status"] != "ok":
        steps.append(
            {
                "name": "evidence",
                "status": "skipped",
                "detail": "no patch: the model answered insufficient_context",
            }
        )
        steps.extend({"name": n, "status": "skipped", "detail": "no patch to check"} for n in STEPS[2:])
        return ChainResult(hydrated, steps, unsafe)

    corpus = "\n".join(item.text for item in pack.items if item.kind != "release-note")
    notes = {item.id: item.text for item in pack.items if item.kind == "release-note"}
    evidence = check_evidence(patch, hydrated["citations"], pack.ids, corpus, notes)
    steps.append(
        {"name": "evidence", "status": "pass" if evidence.ok else "fail", "detail": _short(evidence.detail)}
    )
    if not evidence.ok:
        steps.extend({"name": n, "status": "skipped", "detail": NOT_RUN} for n in STEPS[2:])
        return ChainResult(hydrated, steps, unsafe)
    steps.extend(_skipped(name, config) for name in STEPS[2:])
    return ChainResult(hydrated, steps, unsafe)

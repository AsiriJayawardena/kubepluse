"""The second question: what a model is told when a check stopped its patch (data-formats §6 "Second try").

    if wants_second_try(chain, "reason"):
        found = objection(chain.failed, patch)
        report = found.lead + safe_detail(found.detail, ...)
        messages = second_question(messages, answer, "reason", report=report, help_text=found.help_text)

The checks often name exactly what is wrong. The model gets the same question again, its own first answer
and the report of the check that stopped it, once. The words are versioned like every prompt
(`prompts/again.v1.md`): `reason` tells what the check found and one general rule that usually helps,
`plain` tells only that the answer was not accepted.

`safe_detail` keeps the promise that nothing new leaves the cluster. A check reads the real cluster, so
what it found can name things that the question left out. It goes through the pack's own redactor, a value
that the question shows as "<redacted>" stays hidden, and the name of an object that no item shows is
replaced by `NOT_SHOWN`. Nothing here talks to a cluster or a model.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, get_args

from kubepulse.redaction import Redactor
from kubepulse.remediation.effect import current_object
from kubepulse.remediation.hidden import hidden_texts
from kubepulse.remediation.pack import GroundingPack, named_annotations
from kubepulse.remediation.prompt import AGAIN, escape_block, load_sections
from kubepulse.remediation.provider import Message
from kubepulse.remediation.validate import ChainResult
from kubepulse.snapshot.formats import REDACTED
from kubepulse.snapshot.model import Snapshot

SecondTry = Literal["reason", "plain", "off"]
SECOND_TRIES: Final[tuple[SecondTry, ...]] = get_args(SecondTry)
# The steps whose objection a second answer can meet. An unsafe flag is for a person to judge.
STEPS: Final = frozenset({"schema", "evidence", "effect", "kubeconform", "dry_run"})
NOT_SHOWN: Final = "[a name that no item shows]"

# What a step that failed means, before its own words.
_LEAD: Final[Mapping[str, str]] = {
    "schema": "The answer does not have the right form: ",
    "effect": "The patch was tried on a copy of the cluster, and it does not work: ",
    "kubeconform": "The patched object does not have the right form: ",
    "dry_run": "Kubernetes would refuse the patched object: ",
}
# The codes with which a detail of the evidence step starts, in words.
_CODES: Final[Mapping[str, str]] = {
    "ungrounded_token: ": "The patch uses names that no item shows: ",
    "unknown_citation: ": "The answer cites items that do not exist: ",
}
# Which general rule usually helps: (the step, a pattern in its detail, a section of the prompt). The
# first that fits is taken. `test_again.py` makes the checks fail in every one of these ways.
_HELP: Final[Sequence[tuple[str, re.Pattern[str], str]]] = tuple(
    (step, re.compile(pattern), section)
    for step, pattern, section in (
        ("schema", r"^operation \d+ ", "help_operation"),
        ("evidence", r"^unknown_citation: ", "help_citations"),
        ("evidence", r"^ungrounded_token: ", "help_names"),
        ("effect", r"^the patch would write ", "help_hidden"),
        ("effect", r"^the patch would drop ", "help_key"),
        ("effect", r"^a controller owns ", "help_owner"),
        ("effect", r"^the patch changes nothing", "help_same"),
        ("effect", r"^the risk would still be there", "help_still"),
        ("effect", r"^there is no |has no namespace, but|names no namespace", "help_target"),
        ("effect", r"takes only one$", "help_field"),
        ("effect", r"nothing says which entry it means$", "help_entry"),
        ("effect", r"^the patch does not apply: operation ", "help_path"),
        ("effect", r"\bno longer\b", "help_keep"),
    )
)
_NAME: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_REPORT_TAG: Final = re.compile(r"<(/?)(report)", re.IGNORECASE)
MIN_HIDDEN: Final = 4  # a shorter hidden value ("1", "yes") says nothing, and is in every sentence


def wants_second_try(chain: ChainResult, how: SecondTry) -> bool:
    """Whether to ask again: a check stopped a patch that the model wrote. Not after a refusal, not after
    an answer that nobody can read, and not for an unsafe flag alone."""
    failed = chain.failed
    return how != "off" and chain.wrote_patch and failed is not None and failed["name"] in STEPS


def second_question(
    first: Sequence[Message], answer: str, how: SecondTry, *, report: str = "", help_text: str = ""
) -> list[Message]:
    """The messages of the second request: the first question unchanged, the answer as the model wrote it,
    and what KubePulse says about it. `report` and `help_text` are used by `reason` only."""
    text = load_sections(AGAIN)[how]
    if how == "reason":
        report = _REPORT_TAG.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}", escape_block(report))
        text = text.replace("{{help}}\n\n", f"{help_text}\n\n" if help_text else "")
        text = text.replace("{{report}}", report)
    return [*first, {"role": "assistant", "content": answer}, {"role": "user", "content": text}]


@dataclass(frozen=True)
class Objection:
    """A step that failed, in words for a small model."""

    lead: str  # what a failure of this step means
    detail: str  # what the step found, about the real cluster: `safe_detail` before it is sent
    help_text: str  # the general rule that usually helps, or ""


def objection(step: Mapping[str, str], patch: Mapping[str, Any] | None = None) -> Objection:
    name, detail = step["name"], step["detail"].rstrip(".")
    section = next((s for n, pattern, s in _HELP if n == name and pattern.search(detail)), None)
    helps = [section] if section else []
    if section == "help_keep" and _replaces_a_list(patch or {}):
        helps.append("help_list")
    code = next((c for c in _CODES if detail.startswith(c)), "")
    lead, detail = _CODES.get(code, _LEAD.get(name, "")), detail.removeprefix(code)
    return Objection(lead, detail, " ".join(load_sections(AGAIN)[h] for h in helps))


def _replaces_a_list(patch: Mapping[str, Any]) -> bool:
    """Whether a merge holds a list, which may have replaced the one in the object."""

    def holds(value: Any) -> bool:
        if isinstance(value, Mapping):
            return any(holds(child) for child in value.values())
        return isinstance(value, list)

    return patch.get("format") == "strategic-merge" and holds(patch.get("body"))


# ---------------------------------------------------------------- nothing new leaves the cluster


def safe_detail(
    detail: str,
    *,
    messages: Sequence[Message],
    answer: str,
    pack: GroundingPack,
    redactor: Redactor,
    snapshot: Snapshot,
    finding: Mapping[str, Any],
    patch: Mapping[str, Any] | None,
) -> str:
    """What a check found, as the model may read it. `messages` and `answer` are what the model has seen."""
    detail = _whole_words(detail)
    objects = [
        obj
        for target in (finding.get("object"), (patch or {}).get("target"))
        if isinstance(target, Mapping) and (obj := current_object(snapshot.by_key, target)) is not None
    ]
    shown = "\n".join(item.text for item in pack.items)
    keep = named_annotations(finding.get("field"))
    for value in sorted(hidden_texts(objects, keep), key=len, reverse=True):
        if len(value) >= MIN_HIDDEN and not _holds(shown, value):
            detail = _whole(value).sub(REDACTED, detail)
    seen = "\n".join([*(m["content"] for m in messages), answer])
    return _known_names(redactor.text(detail), seen, snapshot.objects)


def _whole_words(detail: str) -> str:
    """A detail that was cut off, without its last piece: half a host name is not recognised as one."""
    if not detail.endswith("…"):
        return detail
    return detail.removesuffix("…").rpartition(" ")[0] + " …"


def _whole(value: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])")


def _holds(text: str, value: str) -> bool:
    return _whole(value).search(text) is not None


def _known_names(detail: str, seen: str, objects: Iterable[Mapping[str, Any]]) -> str:
    """`detail` without the names of objects and namespaces that the model has not seen."""
    unseen = {word for word in _NAME.findall(detail) if not _holds(seen, word)}
    if not unseen:
        return detail
    names: set[str] = set()
    for obj in objects:
        metadata = obj.get("metadata") or {}
        names |= unseen & {str(metadata.get("name") or ""), str(metadata.get("namespace") or "")}
    return _NAME.sub(lambda m: NOT_SHOWN if m.group() in names else m.group(), detail)

"""Versioned prompt templates (`prompts/<name>.v<N>.md`).

`remediate.v1` (a finding's grounding pack, data-formats §6) and `incident.v1` (an incident's evidence
pack, data-formats §9) render the same way: a system section with the rules and the JSON Schema of
`<name>.v<N>.schema.json`, and a user section with the items. `choose.v1` (the pick of a fix, data-formats
§11) has sections of its own and a schema per request: `kubepulse.fixes.choose` puts it together.
`again.v1` holds the second question of a suggestion, which follows the first one and its answer
(`kubepulse.remediation.again`). `incident.v2` and `choose.v2` are version 1 and a rule about log patterns
(ADR-0014): only a question that holds log patterns uses them.

Pack items go into delimited data blocks only:

    <item id="G1" kind="yaml" source="object crd.projectcalico.org/BGPPeer//peer">
    ...
    </item>

Instructions never sit inside a block, and item text cannot close or open one: `<item` and `</item`
inside it are written as `&lt;item` and `&lt;/item`, and the `source` attribute is escaped. The
system prompt tells the model that block contents are untrusted data; the validation chain decides
regardless of what they say (llm-remediation skill, "Prompt injection").
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from kubepulse.remediation.pack import PackItem
from kubepulse.remediation.provider import Message

PROMPTS_DIR: Final = Path(__file__).resolve().parent / "prompts"
REMEDIATE: Final = "remediate.v1"
INCIDENT: Final = "incident.v1"
CHOOSE: Final = "choose.v1"
# The same and a rule about log patterns, for a question that holds some (ADR-0014).
INCIDENT_LOGS: Final = "incident.v2"
CHOOSE_LOGS: Final = "choose.v2"
AGAIN: Final = "again.v1"


class SentItems(Protocol):
    """A pack as the prompt needs it: the redacted items, in order (`GroundingPack`, `IncidentPack`)."""

    @property
    def sent(self) -> Sequence[PackItem]: ...


_SECTION = re.compile(r"^<!-- section: ([a-z_]+) -->\s*$", re.MULTILINE)
_BLOCK_TAG = re.compile(r"<(/?)(item)", re.IGNORECASE)
_CHOICE_TAG = re.compile(r"<(/?)(item|action)", re.IGNORECASE)


class PromptError(Exception):
    """A template is missing or malformed."""


@dataclass(frozen=True)
class PromptTemplate:
    version: str
    system: str
    user: str
    schema: dict[str, Any]


def _read(version: str, ending: str) -> str:
    if not re.fullmatch(r"[a-z]+\.v[0-9]+", version):
        raise PromptError(f"bad prompt version {version!r}")
    try:
        return (PROMPTS_DIR / f"{version}{ending}").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise PromptError(f"prompt {version} cannot be loaded ({exc.__class__.__name__})") from None


@functools.cache
def load_sections(version: str) -> Mapping[str, str]:
    """The sections of a template by name."""
    # parts: [preamble, name, body, name, body, ...]
    parts = _SECTION.split(_read(version, ".md"))
    return {name: body.strip() for name, body in zip(parts[1::2], parts[2::2], strict=True)}


@functools.cache
def load_prompt(version: str = REMEDIATE) -> PromptTemplate:
    sections = load_sections(version)
    try:
        schema = json.loads(_read(version, ".schema.json"))
    except ValueError as exc:
        raise PromptError(f"prompt {version} cannot be loaded ({exc.__class__.__name__})") from None
    if set(sections) != {"system", "user"}:
        raise PromptError(f"prompt {version} needs a system and a user section")
    system, user = sections["system"], sections["user"]
    if "{{schema}}" not in system or "{{items}}" not in user or "{{items}}" in system:
        raise PromptError(f"prompt {version}: {{{{schema}}}} belongs in system and {{{{items}}}} in user")
    return PromptTemplate(version, system, user, schema)


def escape_block(text: str, *, actions: bool = False) -> str:
    """Item text that cannot open or close a data block. `actions` is for prompts that also put actions
    into blocks."""
    tag = _CHOICE_TAG if actions else _BLOCK_TAG
    return tag.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}", text)


def _attribute(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def render_items(pack: SentItems) -> str:
    blocks = []
    for item in pack.sent:
        blocks.append(
            f'<item id="{item.id}" kind="{item.kind}" source="{_attribute(item.source)}">\n'
            f"{escape_block(item.text)}\n</item>"
        )
    return "\n\n".join(blocks)


def render(template: PromptTemplate, pack: SentItems) -> list[Message]:
    """The messages sent to the provider: redacted items only (`pack.sent`)."""
    schema_text = json.dumps(template.schema, indent=2, sort_keys=True)
    system = template.system.replace("{{schema}}", schema_text)
    user = template.user.replace("{{items}}", render_items(pack))
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]

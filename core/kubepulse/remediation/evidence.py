"""The evidence step (ADR-0005 §3.2; data-formats §6): a patch may only use names the pack showed.

Every label key, field name, object name and namespace in the re-hydrated patch, and the target's
kind and API group, must appear, as a whole token, in the text of an item that was sent to the
model. Otherwise the step fails with `ungrounded_token`. The kind and group close a retargeting
gap: without them, a patch could aim at another kind that happens to share a grounded name (a
`Namespace kube-system` next to a ConfigMap in `kube-system`). The core group (`v1`) has no group
token. Citations must name items of the pack (`unknown_citation`).

Release-note items (R) are public text, not the cluster, so they ground less than F, K and G: a
`label key` or `field` that appears only in an R item is accepted when the patch cites that item
(a replacement label or a new field name is exactly what a release note introduces). Object
names, namespaces, kinds and API groups must appear in F, K or G, so a passage cannot retarget a
patch at an object the cluster evidence never showed. The detail names such tokens.

Log patterns (L items of an incident) ground nothing: the users of an application can write them
(`validate.evidence_corpus` leaves them out).

A field that the Kubernetes API defines at that path for the target's built-in kind is not an
invented name, so it needs no evidence (`kinds.py`). Map keys (labels, `data`, resource names),
object names, namespaces, kinds and API groups always do.

Values are not checked: a fix sets new values by nature. Whether they would work is the next step's
question (`effect.py`). Placeholders the redactor does not know (a model inventing `HOST_9`) stay in
the patch and fail here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.graph.selectors import SelectorError, parse_calico_selector, parse_label_selector
from kubepulse.remediation.kinds import api_fields
from kubepulse.snapshot.formats import api_group

LABEL_MAP_KEYS: Final = frozenset({"labels", "matchLabels", "nodeSelector", "annotations"})
RELEASE_NOTE_GROUNDS: Final = frozenset({"label key", "field"})
KEYED_LISTS: Final = frozenset({"matchExpressions", "tolerations", "taints", "matchFields"})
# Strategic-merge directives are syntax, not fields.
_DIRECTIVE = re.compile(r"^\$(patch|retainKeys|setElementOrder/.*|deleteFromPrimitiveList/.*)$")
_INDEX = re.compile(r"^(?:\d+|-)$")
_SELECTOR_KEY = re.compile(
    r"has\(\s*([^)\s]+)\s*\)|([A-Za-z0-9][A-Za-z0-9._/-]*)\s*(?:==|!=|\bnot in\b|\bin\b)"
)


@dataclass(frozen=True)
class Token:
    category: str  # label key | field | object name | namespace | kind | api group
    value: str
    where: str  # a JSON pointer into the patch, for the report


def _unescape(segment: str) -> str:
    return segment.replace("~1", "/").replace("~0", "~")


def _selector_keys(text: str) -> set[str]:
    for parse in (parse_calico_selector, parse_label_selector):
        try:
            return set(parse(text).keys())
        except (SelectorError, ValueError):
            continue
    return {a or b for a, b in _SELECTOR_KEY.findall(text)}


class _Walker:
    def __init__(self) -> None:
        self.tokens: list[Token] = []

    def add(self, category: str, value: str, where: str) -> None:
        if value:
            self.tokens.append(Token(category, value, where))

    def walk(self, value: Any, where: str, parent: str | None, grandparent: str | None) -> None:
        if isinstance(value, Mapping):
            for raw_key, child in value.items():
                key = str(raw_key)
                here = f"{where}/{key}"
                if _DIRECTIVE.match(key):
                    continue
                if parent in LABEL_MAP_KEYS:
                    self.add("label key", key, here)
                else:
                    self.add("field", key, here)
                if isinstance(child, str):
                    self.scalar(key, child, here, parent)
                self.walk(child, here, key, parent)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                self.walk(item, f"{where}/{index}", parent, grandparent)

    def scalar(self, key: str, value: str, where: str, parent: str | None) -> None:
        if key == "key" and parent in KEYED_LISTS:
            self.add("label key", value, where)
        elif key == "namespace":
            self.add("namespace", value, where)
        elif (key == "name" and parent == "metadata") or key == "nodeName":
            self.add("object name", value, where)
        elif key == "selector" or key.endswith("Selector"):
            for label_key in sorted(_selector_keys(value)):
                self.add("label key", label_key, where)


def patch_tokens(patch: Mapping[str, Any]) -> list[Token]:
    """The names a re-hydrated patch uses (target, paths, keys, selector label keys)."""
    walker = _Walker()
    target = patch.get("target") or {}
    walker.add("kind", str(target.get("kind") or ""), "/target/kind")
    walker.add("api group", api_group(str(target.get("apiVersion") or "")), "/target/apiVersion")
    walker.add("object name", str(target.get("name") or ""), "/target/name")
    if target.get("namespace"):
        walker.add("namespace", str(target["namespace"]), "/target/namespace")
    body = patch.get("body")
    if patch.get("format") == "json-patch" and isinstance(body, list):
        for index, op in enumerate(body):
            if not isinstance(op, Mapping):
                continue
            for pointer_key in ("path", "from"):
                pointer = op.get(pointer_key)
                if not isinstance(pointer, str) or not pointer:
                    continue
                segments = [_unescape(s) for s in pointer.split("/")[1:]]
                previous: str | None = None
                for segment in segments:
                    where = f"/body/{index}/{pointer_key}"
                    if _INDEX.match(segment):
                        continue
                    category = "label key" if previous in LABEL_MAP_KEYS else "field"
                    walker.add(category, segment, where)
                    previous = segment
            last = [s for s in str(op.get("path") or "").split("/")[1:] if not _INDEX.match(s)]
            parent = _unescape(last[-1]) if last else None
            grandparent = _unescape(last[-2]) if len(last) > 1 else None
            value = op.get("value")
            if isinstance(value, str) and parent is not None:
                walker.scalar(parent, value, f"/body/{index}/value", grandparent)
            else:
                walker.walk(value, f"/body/{index}/value", parent, grandparent)
    else:
        walker.walk(body, "/body", None, None)
    return walker.tokens


def _pattern(token: Token) -> re.Pattern[str]:
    escaped = re.escape(token.value)
    if token.category in ("field", "kind"):
        return re.compile(rf"(?<![A-Za-z0-9_$-]){escaped}(?![A-Za-z0-9_-])")
    if token.category == "api group":
        # As items show it: the group part of an apiVersion (`crd.projectcalico.org/v1`).
        return re.compile(rf"(?<![A-Za-z0-9_./-]){escaped}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])")
    return re.compile(rf"(?<![A-Za-z0-9_./-]){escaped}(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])")


@dataclass(frozen=True)
class EvidenceResult:
    ok: bool
    detail: str
    ungrounded: tuple[Token, ...] = ()


def check_evidence(
    patch: Mapping[str, Any] | None,
    citations: Sequence[str],
    item_ids: Iterable[str],
    corpus: str,
    release_notes: Mapping[str, str] | None = None,
) -> EvidenceResult:
    """`corpus` is the real text of the F, K and G items sent (placeholders restored);
    `release_notes` maps each R item id to its real text (see the module docstring for what it grounds)."""
    ids = set(item_ids)
    unknown = sorted({c for c in citations if c not in ids})
    if unknown:
        return EvidenceResult(
            False, f"unknown_citation: {', '.join(unknown)} (pack items: {', '.join(sorted(ids))})"
        )
    if patch is None:
        return EvidenceResult(True, "no patch to check")
    cited_notes = {i: t for i, t in (release_notes or {}).items() if i in citations}
    by_note: set[str] = set()
    seen: set[tuple[str, str]] = set()
    missing: list[Token] = []
    tokens = patch_tokens(patch)
    for token in tokens:
        if (token.category, token.value) in seen:
            continue
        seen.add((token.category, token.value))
        pattern = _pattern(token)
        if pattern.search(corpus):
            continue
        note = next((i for i, t in sorted(cited_notes.items()) if pattern.search(t)), None)
        if note is not None and token.category in RELEASE_NOTE_GROUNDS:
            by_note.add(note)
            continue
        missing.append(token)
    defined: set[str] = set()
    if any(token.category == "field" for token in missing):
        # Names the pack does not show, but that the Kubernetes API defines at that path (kinds.py).
        fields = api_fields(patch)
        defined = {t.value for t in missing if t.category == "field" and t.value in fields}
        missing = [t for t in missing if not (t.category == "field" and t.value in defined)]
    if missing:
        listed = "; ".join(f"{t.category} {t.value!r} at {t.where}" for t in missing[:10])
        more = f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""
        return EvidenceResult(False, f"ungrounded_token: {listed}{more}", tuple(missing))
    detail = f"{len(seen)} names checked against {len(ids)} items"
    if by_note:
        detail += f" (some grounded by release notes: {', '.join(sorted(by_note))})"
    if defined:
        detail += f" (fields of the Kubernetes API that no item shows: {', '.join(sorted(defined))})"
    return EvidenceResult(True, detail)

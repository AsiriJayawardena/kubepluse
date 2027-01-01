"""The evidence for the model's pick (data-formats §11, "The question to the model").

A small model on CPUs spends most of its time reading, so the pick gets a few short items instead of the
whole objects of a §6 pack. `finding_evidence` and `incident_evidence` are pure. Every text is redacted
before its size is counted, and what does not fit is cut or left out, the least important item first. The
redactor they get must have learned the objects already (`kubepulse.fixes.choose` does that).

`L1`, what a container logged last before it restarted, is there only when asked for (ADR-0014). It comes
after the problem and before the changes, so what follows gives way when space is short.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import yaml

from kubepulse.changes.diff import render_field
from kubepulse.fixer.privacy import cut
from kubepulse.fixes.drafts import Obj, key_label, label
from kubepulse.fixes.for_incidents import IncidentCase
from kubepulse.fixes.model import Plan
from kubepulse.graph.paths import get_path
from kubepulse.incidents.links import ChangeView
from kubepulse.incidents.logs import describe, for_model
from kubepulse.incidents.model import CLUSTER, Incident, LastLog, parse_time
from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor
from kubepulse.remediation.gitops.jsonpatch import parse_pointer
from kubepulse.remediation.pack import (
    LOG_KIND,
    EvidenceLevel,
    PackItem,
    clean_object,
    finding_key,
    minor_version,
    named_annotations,
)
from kubepulse.remediation.relnotes import RelnoteIndex, bundled_index, query_terms
from kubepulse.snapshot.formats import object_key
from kubepulse.snapshot.model import Snapshot

CHARS_PER_TOKEN: Final = 3.2  # Qwen2.5 on the prompts of the development cases
MAX_TOKENS: Final = 700
# What one item may use of that. Items come in this order, so the last ones get what is left.
SHARE: Final[Mapping[str, int]] = {
    "F1": 260,
    "K1": 230,
    "I1": 260,
    "L1": 150,
    "C1": 90,
    "C2": 90,
    "C3": 90,
    "G1": 170,
}
RELEASE_NOTE: Final = 110
LEAST: Final = 30  # an item cut shorter than this says nothing
TAGS: Final = 14  # the block around an item
MAX_CHANGES: Final = 3
MAX_QUOTES: Final = 2
LONG: Final = 200  # characters of one value
LOG_LINES: Final = (LONG, 150, 120, 90, 60)  # characters of one log line: the first that lets all of them fit
WIDE: Final = 100  # a value shorter than this is one line; a longer one gets a line per field
# Fields of a workload that say nothing about why it fails.
NOISE: Final = frozenset(
    {
        "dnsPolicy",
        "imagePullPolicy",
        "progressDeadlineSeconds",
        "restartPolicy",
        "revisionHistoryLimit",
        "schedulerName",
        "terminationGracePeriodSeconds",
        "terminationMessagePath",
        "terminationMessagePolicy",
    }
)
# What the analyzer writes for people and for itself. The message of the finding has it in words.
NOT_SHOWN: Final = frozenset({"detail", "adapter", "selector_language", "basis", "source"})


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


@dataclass(frozen=True)
class Evidence:
    """`items` hold the real texts, which stay in the cluster; `sent` the redacted ones for the prompt."""

    items: tuple[PackItem, ...]
    sent: tuple[PackItem, ...]
    metadata: Mapping[str, Any]

    @property
    def ids(self) -> list[str]:
        return [item.id for item in self.sent]

    def stored(self) -> dict[str, Any]:
        """The form kept with a fix: ids, kinds and sources, never texts."""
        return {
            "items": [{"id": i.id, "kind": i.kind, "source": i.source} for i in self.items],
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------- text


def in_line(value: Any, most: int = LONG) -> str:
    """A value on one line."""
    if isinstance(value, str):
        text = value
    else:
        text = yaml.safe_dump(
            value, default_flow_style=True, sort_keys=False, allow_unicode=True, width=10**6
        )
        text = text.removesuffix("...\n")
    return cut(" ".join(text.split()), most)


def masked(redactor: Redactor, name: str, value: Any) -> Any:
    """The value without what may not leave the cluster. Its name tells labels and flags from other text."""
    (out,) = redactor.value({name: value}).values()
    return out


def readable(pointer: str, obj: Any) -> str:
    """`spec.template.spec.containers[web].image` for `/spec/template/spec/containers/0/image`."""
    path: list[tuple[str, str | int]] = []
    for token in parse_pointer(pointer):
        if isinstance(obj, list):
            number = int(token) if token.isdigit() else len(obj)
            obj = obj[number] if number < len(obj) else None
            name = obj.get("name") if isinstance(obj, Mapping) else None
            path.append(("name", name) if isinstance(name, str) else ("index", number))
        else:
            path.append(("key", token))
            obj = obj.get(token) if isinstance(obj, Mapping) else None
    return render_field(tuple(path))


def _plain(value: Any) -> Any:
    """The value without what the API server fills in or leaves empty."""
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items() if k not in NOISE and v is not None}
    return [_plain(v) for v in value] if isinstance(value, list) else value


def _lines(value: Any, path: tuple[tuple[str, str | int], ...] = ()) -> Iterator[tuple[str, str]]:
    """Each field of an object with its value. A small map or list is one value."""
    text = in_line(value, 10**6)
    if path and (len(text) <= WIDE or not isinstance(value, Mapping | list)):
        yield render_field(path), cut(text, LONG)
    elif isinstance(value, Mapping):
        for key, child in value.items():
            if ("name", child) not in path[-1:]:  # the path has the name already
                yield from _lines(child, (*path, ("key", str(key))))
    else:
        for number, child in enumerate(value):
            name = child.get("name") if isinstance(child, Mapping) else None
            yield from _lines(child, (*path, ("name", name) if isinstance(name, str) else ("index", number)))


class _Items:
    """The items so far, each within its share of what is left."""

    def __init__(self, redactor: Redactor, budget: int) -> None:
        self.redactor = redactor
        self.budget = budget
        self.left = budget
        self.sent: list[PackItem] = []
        self.sources: list[str] = []
        self.dropped: list[str] = []

    def add(self, item_id: str, kind: str, source: str, lines: Iterable[str], share: int) -> None:
        """An item with the redacted `lines` that fit. The first line may be cut, a later one is left out."""
        room = min(share, self.left - TAGS)
        kept: list[str] = []
        for line in lines:
            free = int((room - estimate_tokens("\n".join([*kept, ""]))) * CHARS_PER_TOKEN)
            if len(line) <= free:
                kept.append(line)
            elif not kept and room >= LEAST:
                kept.append(cut(line, free))
        if not kept:
            self.dropped.append(source)
            return
        text = "\n".join(kept)
        self.left -= estimate_tokens(text) + TAGS
        self.sent.append(PackItem(item_id, kind, text, self.redactor.text(source)))
        self.sources.append(source)

    def text(self, name: str, value: Any, most: int = LONG) -> str:
        """`name: value`, redacted."""
        return f"{name}: {in_line(masked(self.redactor, name, value), most)}"

    def done(self, level: EvidenceLevel, **metadata: Any) -> Evidence:
        real = tuple(
            PackItem(item.id, item.kind, str(self.redactor.rehydrate(item.text)), source)
            for item, source in zip(self.sent, self.sources, strict=True)
        )
        return Evidence(
            real,
            tuple(self.sent),
            {
                "level": level,
                "max_context_tokens": self.budget,
                "token_estimate": self.budget - self.left,
                "dropped": self.dropped,
                **metadata,
                "redaction": {
                    "enabled": self.redactor.enabled,
                    "mask": sorted(self.redactor.mask),
                    "placeholders": self.redactor.placeholder_counts(),
                },
            },
        )


def _add_object(items: _Items, obj: Obj, named: Collection[str], keep: frozenset[str] = frozenset()) -> None:
    """G1: the fields of the object that the finding, a change or a candidate names, then those of its
    containers, then the others."""
    cleaned = clean_object(obj, keep)
    shown = {k: v for k, v in cleaned.items() if k not in ("apiVersion", "kind", "metadata")}

    def rank(line: tuple[str, str]) -> int:
        path = line[0]
        if any(path.startswith(name) or name.startswith(path) for name in named):
            return 0
        return 1 if "ontainers[" in path or path == "spec.replicas" else 2

    ordered = sorted(_lines(_plain(items.redactor.value(shown))), key=rank)
    head = f"{label(obj)} ({obj.get('apiVersion')})"
    texts = [items.redactor.text(head), *(f"{path}: {value}" for path, value in ordered)]
    items.add("G1", "yaml", f"object {object_key(obj)}", texts, SHARE["G1"])


def _named_by(plan: Plan, obj: Obj) -> set[str]:
    """The fields of `obj` that a candidate changes."""
    uid = (obj.get("metadata") or {}).get("uid")
    return {
        readable(entry.path, obj)
        for candidate in plan.candidates
        if candidate.target.uid == uid and candidate.target.kind == obj.get("kind")
        for entry in candidate.diff
    }


# ---------------------------------------------------------------- a finding


def finding_evidence(
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    plan: Plan,
    redactor: Redactor,
    *,
    budget: int = MAX_TOKENS,
    level: EvidenceLevel = "full",
    release_notes: bool = True,
    index: RelnoteIndex | None = None,
) -> Evidence:
    """What the model reads about a finding. At level `object` that is the object, the field and the two
    versions; `sources` adds the quotes and a release note; `full` adds what KubePulse's own entry says."""
    items, key = _Items(redactor, budget), finding_key(finding)
    obj = snapshot.get(key)
    lines = [items.text("object", key_label(key))]
    if finding.get("field"):
        lines.append(items.text("field", finding["field"]))
    window = (finding.get("current_version"), finding.get("target_version"))
    if all(window):
        lines.append(f"upgrade: {window[0]} to {window[1]}")
    if level == "full":
        # The message names the object as `Kind/namespace/name`, which the line above it says already.
        name = "/".join(part for part in key.split("/")[1:] if part)
        problem = str(finding.get("message") or "").replace(name, "this object")
        lines = [lines[0], items.text("problem", problem, 3 * LONG), *lines[1:], *_seen(items, finding)]
    items.add("F1", "finding", f"finding {finding.get('id')}", lines, SHARE["F1"])
    if entry is not None and level != "object":
        hint = [items.text("advice", entry.remediation_hint, 2 * LONG)] if level == "full" else []
        quotes = [items.text("source", f'"{s.quote}"', 230) for s in entry.sources[:MAX_QUOTES]]
        items.add("K1", "kb", f"kb {entry.id}", [*hint, *quotes], SHARE["K1"])
    if obj is not None:
        named = {str(finding.get("field") or ""), *_named_by(plan, obj)} - {""}
        _add_object(items, obj, named, named_annotations(finding.get("field")))
    note: dict[str, Any] = {"enabled": release_notes and level != "object", "index_version": None}
    if entry is not None and note["enabled"] and not entry.is_readiness:  # no release changed anything there
        note["index_version"] = _add_release_note(items, finding, entry, index or bundled_index())
    return items.done(level, r_items=note)


def _seen(items: _Items, finding: Mapping[str, Any]) -> list[str]:
    """What the analyzer saw, without its long lists, its notes to itself and what is not set."""
    seen = {
        k: v
        for k, v in (finding.get("evidence") or {}).items()
        if k not in NOT_SHOWN and v not in (None, False, "", "{}", {})
    }
    return [items.text(k, v) for k, v in seen.items() if len(in_line(v, 10**6)) <= LONG]


def _add_release_note(
    items: _Items, finding: Mapping[str, Any], entry: KBEntry, index: RelnoteIndex | None
) -> str | None:
    """R1: the passage that fits the entry best, from the releases of this upgrade."""
    current, target = (minor_version(finding.get(f"{end}_version")) for end in ("current", "target"))
    if index is None or current is None or target is None:
        return None
    for hit in index.search(query_terms(entry), current, target, k=1):
        text = f"Kubernetes v{hit.passage.version}, {hit.passage.section}: {hit.passage.text}"
        text = items.redactor.text(cut(" ".join(text.split()), int(RELEASE_NOTE * CHARS_PER_TOKEN)))
        items.add("R1", "release-note", hit.url, [text], RELEASE_NOTE)
    return index.version


# ---------------------------------------------------------------- an incident


def incident_evidence(
    case: IncidentCase,
    plan: Plan,
    redactor: Redactor,
    *,
    budget: int = MAX_TOKENS,
    level: EvidenceLevel = "full",
    log_patterns: bool = False,
) -> Evidence:
    """What the model reads about an incident. Level `object` has the object and its signs, `sources` adds
    the linked changes, what the pod says and, with `log_patterns`, what a container logged last, and `full`
    the likely cause that the rules found."""
    incident, workload = case.incident, case.workload
    changes = case.suspects[:MAX_CHANGES] if level != "object" else ()
    items = _Items(redactor, budget)
    entity = "the whole cluster" if incident.entity_kind == CLUSTER else key_label(incident.entity_key)
    pods = incident.affected.pods
    first = _first_sign(incident)
    problem = f"{incident.type} in {entity}, {pods} pod{'' if pods == 1 else 's'} affected, since {first}"
    lines = [items.text("problem", problem), items.text("signs", ", ".join(_signs(incident)) or "none")]
    if level != "object" and (said := _pod_says(case)):
        lines.append(items.text("the pod says", said))
    if level == "full" and (cause := incident.likely_cause):
        for number, change in enumerate(changes, start=1):
            cause = cause.replace(change.id, f"C{number}")
        lines.insert(1, items.text("likely cause, by fixed rules", cause, 2 * LONG))
    items.add("I1", "incident", f"incident {incident.id}", lines, SHARE["I1"])
    about_logs = {}
    if log_patterns and level != "object":
        about_logs = {
            "log_patterns": {"held": len(incident.last_logs), "sent": _add_log(items, incident.last_logs)}
        }
    for number, change in enumerate(changes, start=1):
        text = items.redactor.text(_told(change, first))
        items.add(f"C{number}", "change", f"change {change.id}", [text], SHARE[f"C{number}"])
    if workload is not None:
        changed = {f for c in changes if c.object == incident.entity_key for f in c.fields}
        _add_object(items, workload, changed | _named_by(plan, workload))
    return items.done(level, **about_logs)


def _add_log(items: _Items, logs: Sequence[LastLog]) -> int:
    """L1: the newest log, as quoted lines. Long ones are cut, so that each of them shows. Returns how many
    logs were sent; the record names the others as dropped."""
    if not logs:
        return 0
    newest, *older = logs
    container = items.redactor.text(in_line(for_model(newest.container), 63))
    said = [
        (line.level, items.redactor.text(for_model(line.text)).replace('"', "'")) for line in newest.lines
    ]
    room, lines = min(SHARE["L1"], items.left - TAGS), [""]
    for most in LOG_LINES:
        lines = [f"{container} logged this last before it restarted at {newest.at}:"]
        lines += [
            f'- {"" if level == "unknown" else f"{level}: "}"{cut(text, most)}"' for level, text in said
        ]
        if estimate_tokens("\n".join([*lines, ""])) < room:
            break
    before = len(items.sent)
    items.add("L1", LOG_KIND, describe(newest), lines, SHARE["L1"])
    items.dropped += [describe(entry) for entry in older]
    return len(items.sent) - before


def _first_sign(incident: Incident) -> str:
    return min((t.ts for t in incident.triggers if parse_time(t.ts)), default=incident.opened_at)


def _signs(incident: Incident) -> list[str]:
    """`web:ErrImagePull` for `/Pod/shop/web-1#web:ErrImagePull`. Events and detections are only ids."""
    refs = [t.ref for t in incident.triggers if t.kind in ("reason", "rule")]
    signs = (ref.partition("#")[2] or ref.partition(":/")[0] for ref in refs)
    return list(dict.fromkeys(signs))[:5]


def _pod_says(case: IncidentCase) -> str:
    """Why the first affected container that does not run says it does not."""
    for key in case.incident.affected.pod_keys:
        status = (case.snapshot.get(key) or {}).get("status") or {}
        for container in (
            *(status.get("initContainerStatuses") or ()),
            *(status.get("containerStatuses") or ()),
        ):
            ended = (
                get_path(container, "lastState.terminated") or get_path(container, "state.terminated") or {}
            )
            waits = get_path(container, "state.waiting") or {}
            said = [
                waits.get("reason"),
                waits.get("message"),
                ended.get("reason"),
                f"exit code {ended['exitCode']}" if ended.get("exitCode") else None,
                ended.get("message"),
            ]
            if any(said):
                return f"{container.get('name')}: " + ", ".join(in_line(s, 120) for s in said if s)
    return ""


def _told(change: ChangeView, first_sign: str) -> str:
    """One linked change in a sentence."""
    start = parse_time(first_sign) or change.ts
    minutes, seconds = divmod(max(int((start - change.ts).total_seconds()), 0), 60)
    before = f"{minutes} min" if minutes else f"{seconds} s"
    who, what = change.manager or "somebody", cut("; ".join(change.summary) or change.op, LONG)
    text = f"{before} before the first sign, {who} changed {key_label(change.object)}: {what}"
    return in_line(f"{change.ts_text}, {text}", 2 * LONG)

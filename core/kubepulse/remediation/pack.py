"""Grounding packs: the evidence one remediation call may use (data-formats §6, ADR-0005 §2).

`build_pack` is pure: it reads a finding, its KB entry and a snapshot (core's current cache), and
never touches the cluster. Order and budget follow data-formats §6:

- F1: the finding (no volatile fields, so the same finding gives the same prompt);
- K1: the KB entry with its remediation hint, check params, source URLs and quotes;
- G1..n: the finding's object, its controllers, the nodes involved (labels and taints only), the
  same API group's `*Configuration` objects, related PDBs, Services and workloads (for a webhook
  these come before the `*Configuration` objects), and other objects whose selectors use the entry's
  label key;
- R1..n: release-note passages: BM25 over the bundled CHANGELOG index for the releases in
  (current, target], queried with the KB entry's terms, top 3 (`relnotes/`). They come last, so
  they are the first to go when the budget is short; `metadata.r_items` reports what happened.

Objects and F1 first lose credential-bearing values by position (`scrub_credentials`: flag values in
`command`/`args`, credential-named `{name, value}` entries such as probe headers), whatever the
redaction settings. Every item is then redacted with the job's `Redactor` before its size is
counted. F1 and K1 always go in
(truncated only when they alone exceed the budget); a G item that does not fit is named in
`metadata.dropped`. The ungrounded baseline (E3) has F1 and the finding's object only.
"""

from __future__ import annotations

import contextlib
import copy
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

from kubepulse.graph.graph import ContextGraph
from kubepulse.graph.model import ObjectRef
from kubepulse.graph.paths import get_path
from kubepulse.graph.selectors import (
    LabelSelector,
    SelectorError,
    label_selector_from_dict,
    label_selector_from_map,
)
from kubepulse.kb.model import KBEntry
from kubepulse.redaction import Redactor, scrub_credentials
from kubepulse.remediation.relnotes import RelnoteIndex, bundled_index, query_terms
from kubepulse.snapshot.formats import api_group
from kubepulse.snapshot.model import Snapshot

CHARS_PER_TOKEN: Final = 4
MAX_NODES: Final = 20
MAX_SAME_LABEL: Final = 5
TRUNCATED: Final = "\n…[truncated]"
MAX_R_CHARS: Final = 1600  # one release-note passage as the model sees it (longer ones are cut)
_MINOR = re.compile(r"^v?(\d+\.\d+)(?:\.|$)")
EVIDENCE_NODE_KEYS: Final = ("before", "after", "nodes_lost", "nodes_gained", "nodes_losing_label", "nodes")
LAST_APPLIED: Final = "kubectl.kubernetes.io/last-applied-configuration"
DROPPED_METADATA: Final = (
    "managedFields",
    "uid",
    "resourceVersion",
    "generation",
    "creationTimestamp",
    "selfLink",
)
WEBHOOK_KINDS: Final = ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration")


@dataclass(frozen=True)
class PackItem:
    id: str
    kind: str  # finding | kb | yaml | node-labels | release-note
    text: str
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "text_or_yaml": self.text, "source": self.source}


@dataclass
class GroundingPack:
    """`items` hold the real texts (for the evidence check, in-cluster only); `sent` hold the
    redacted texts that go into the prompt. Both lists have the same ids in the same order."""

    finding_id: str
    grounded: bool
    prompt_version: str
    items: list[PackItem]
    sent: list[PackItem]
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ids(self) -> list[str]:
        return [item.id for item in self.items]

    def stored(self) -> dict[str, Any]:
        """The form kept with a remediation: ids, kinds and sources, never texts."""
        return {
            "items": [{"id": i.id, "kind": i.kind, "source": i.source} for i in self.items],
            "metadata": dict(self.metadata),
        }


def tokens(text: str) -> int:
    """The budget's token estimate: 4 characters per token, rounded up."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def finding_key(finding: Mapping[str, Any]) -> str:
    obj = finding.get("object") or {}
    group = api_group(str(obj.get("apiVersion") or ""))
    return f"{group}/{obj.get('kind') or ''}/{obj.get('namespace') or ''}/{obj.get('name') or ''}"


def _dump(value: Any) -> str:
    return yaml.safe_dump(
        value, sort_keys=True, default_flow_style=False, allow_unicode=True, width=100
    ).rstrip()


def clean_object(obj: Mapping[str, Any]) -> dict[str, Any]:
    """The object as a G item shows it: no status, no bookkeeping metadata, no last-applied copy,
    and no credential-bearing values (flag values in `command`/`args`, `{name, value}` entries such
    as probe headers whose name names a credential: `scrub_credentials`, data-formats §6)."""
    out = copy.deepcopy(dict(obj))
    out.pop("status", None)
    metadata = out.get("metadata")
    if isinstance(metadata, dict):
        for key in DROPPED_METADATA:
            metadata.pop(key, None)
        annotations = metadata.get("annotations")
        if isinstance(annotations, dict):
            annotations.pop(LAST_APPLIED, None)
            if not annotations:
                metadata.pop("annotations", None)
    scrubbed: dict[str, Any] = scrub_credentials(out)
    return scrubbed


# F1 is what the analyzer observed (llm-remediation skill: KB id, object, field, evidence, severity)
# plus the version window. The finding's `message`, `remediation_hint` and `category` come from the
# KB entry, so they appear in K1 only: the ungrounded baseline (F1 and the object) must not see KB
# text, or E3 would compare grounding with partial grounding.
F1_KEYS: Final = (
    "id",
    "kb_id",
    "severity",
    "object",
    "field",
    "evidence",
    "current_version",
    "target_version",
)


def finding_view(finding: Mapping[str, Any]) -> dict[str, Any]:
    """F1: the finding's own keys, with credential-bearing evidence values scrubbed like G objects."""
    view: dict[str, Any] = scrub_credentials(
        {k: finding.get(k) for k in F1_KEYS if finding.get(k) is not None}
    )
    return view


def kb_view(entry: KBEntry) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": entry.id,
        "title": entry.title,
        "component": entry.component,
        "change_type": entry.change_type,
        "applies": {"trigger": entry.trigger, "version": entry.version},
        "message": entry.message,
        "remediation_hint": entry.remediation_hint,
        "check": {"kind": entry.check_kind, "params": dict(entry.params)},
        "sources": [{"url": s.url, "quote": s.quote} for s in entry.sources],
    }
    if entry.notes:
        view["notes"] = entry.notes
    return view


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _label_and_taint_keys(finding: Mapping[str, Any], entry: KBEntry | None) -> tuple[set[str], set[str]]:
    labels: set[str] = set()
    taints: set[str] = set()
    evidence = finding.get("evidence") or {}
    if isinstance(evidence.get("label_key"), str):
        labels.add(evidence["label_key"])
    if entry is not None:
        params = entry.params
        for key in ("label_key", "replacement_label_key"):
            if isinstance(params.get(key), str):
                labels.add(params[key])
        for key in ("taint", "nodes_with_taint"):
            spec = params.get(key)
            if isinstance(spec, Mapping) and isinstance(spec.get("key"), str):
                taints.add(spec["key"])
    return labels, taints


@dataclass
class _Candidate:
    kind: str
    source: str
    value: Any  # an object (yaml) or a list of node summaries (node-labels)
    objects: list[Mapping[str, Any]]  # what the redactor learns from


class _Collector:
    """G candidates in priority order, each object once."""

    def __init__(self, graph: ContextGraph) -> None:
        self.graph = graph
        self.items: list[_Candidate] = []
        self.missing: list[str] = []
        self._seen: set[str] = set()

    def add_object(self, key: str) -> bool:
        if key in self._seen:
            return False
        obj = self.graph.by_key.get(key)
        if obj is None:
            return False
        self._seen.add(key)
        self.items.append(_Candidate("yaml", f"object {key}", clean_object(obj), [obj]))
        return True

    def add_nodes(self, names: Sequence[str]) -> None:
        nodes = []
        for name in names[:MAX_NODES]:
            obj = self.graph.by_key.get(f"/Node//{name}")
            if obj is None:
                continue
            metadata = obj.get("metadata") or {}
            spec = obj.get("spec") or {}
            summary: dict[str, Any] = {"name": name, "labels": dict(metadata.get("labels") or {})}
            if spec.get("taints"):
                summary["taints"] = list(spec["taints"])
            if spec.get("unschedulable"):
                summary["unschedulable"] = True
            nodes.append((summary, obj))
        if not nodes:
            return
        source = "nodes " + ", ".join(s["name"] for s, _ in nodes)
        if len(names) > MAX_NODES:
            source += f" (first {MAX_NODES} of {len(names)})"
        self.items.append(_Candidate("node-labels", source, [s for s, _ in nodes], [o for _, o in nodes]))


def _pod_labels(obj: Mapping[str, Any], pod_spec_path: str) -> Mapping[str, str]:
    path = "metadata.labels" if pod_spec_path == "spec" else pod_spec_path[: -len("spec")] + "metadata.labels"
    labels = get_path(obj, path)
    return labels if isinstance(labels, Mapping) else {}


def _is_webhook(ref: ObjectRef) -> bool:
    return ref.group == "admissionregistration.k8s.io" and ref.kind in WEBHOOK_KINDS


def _add_workloads(collector: _Collector, namespace: str, selector: LabelSelector) -> None:
    """The root workloads of a namespace whose pod labels a selector matches."""
    graph = collector.graph
    for w in graph.workloads:
        if w.ref.namespace == namespace and w.root and w.adapter.pod_spec_path:
            labels = _pod_labels(graph.by_key[w.ref.key], w.adapter.pod_spec_path)
            if labels and selector.matches(labels):
                collector.add_object(w.ref.key)


def _related(collector: _Collector, key: str, obj: Mapping[str, Any]) -> None:
    """PDBs and Services of a workload; workloads of a PDB; the Services a webhook calls and the
    workloads behind them (one more copy of such a workload can be the right fix)."""
    graph = collector.graph
    ref = graph.refs[key]
    workload = next((w for w in graph.workloads if w.ref.key == key), None)
    if workload is not None and workload.adapter.pod_spec_path:
        labels = _pod_labels(obj, workload.adapter.pod_spec_path)
        for other_key, other in graph.by_key.items():
            other_ref = graph.refs[other_key]
            if other_ref.namespace != ref.namespace:
                continue
            try:
                if other_ref.group == "policy" and other_ref.kind == "PodDisruptionBudget":
                    selected = label_selector_from_dict((other.get("spec") or {}).get("selector"))
                elif other_ref.group == "" and other_ref.kind == "Service":
                    raw = (other.get("spec") or {}).get("selector")
                    if not raw:
                        continue
                    selected = label_selector_from_map(raw)
                else:
                    continue
            except SelectorError:
                continue
            if labels and selected.matches(labels):
                collector.add_object(other_key)
    if ref.group == "policy" and ref.kind == "PodDisruptionBudget":
        try:
            selector = label_selector_from_dict((obj.get("spec") or {}).get("selector"))
        except SelectorError:
            selector = None
        if selector is not None:
            _add_workloads(collector, ref.namespace, selector)
    if _is_webhook(ref):
        for hook in obj.get("webhooks") or []:
            service = ((hook or {}).get("clientConfig") or {}).get("service") or {}
            if not service.get("name"):
                continue
            namespace = str(service.get("namespace") or "")
            service_key = f"/Service/{namespace}/{service['name']}"
            collector.add_object(service_key)
            backing = ((graph.by_key.get(service_key) or {}).get("spec") or {}).get("selector")
            if backing:  # a Service without a selector says nothing about its pods
                with contextlib.suppress(SelectorError):
                    _add_workloads(collector, namespace, label_selector_from_map(backing))


def _candidates(
    finding: Mapping[str, Any], entry: KBEntry | None, graph: ContextGraph, *, grounded: bool
) -> _Collector:
    collector = _Collector(graph)
    key = finding_key(finding)
    obj = graph.by_key.get(key)
    if obj is None:
        collector.missing.append(f"object {key}")
    else:
        collector.add_object(key)
    if not grounded:
        return collector
    if obj is not None:
        for owner in graph.controller_chain(key):
            collector.add_object(owner)
    # Nodes: named in the evidence, the finding's own Node, or carrying the entry's label/taint keys.
    evidence = finding.get("evidence") or {}
    named: list[str] = []
    for k in EVIDENCE_NODE_KEYS:
        named.extend(_strings(evidence.get(k)))
    if isinstance(evidence.get("node"), str):
        named.append(evidence["node"])
    ref = graph.refs.get(key)
    if ref is not None and ref.group == "" and ref.kind == "Node":
        named.append(ref.name)
    label_keys, taint_keys = _label_and_taint_keys(finding, entry)
    for node in graph.nodes:
        if label_keys & set(node.labels) or taint_keys & {t.key for t in node.taints}:
            named.append(node.name)
    collector.add_nodes(sorted(dict.fromkeys(n for n in named if graph.nodes.get(n) is not None)))
    if ref is not None and obj is not None:
        # The other `*Configuration` objects of a webhook's API group are every other webhook of the
        # cluster, so what stands behind this one comes first.
        if _is_webhook(ref):
            _related(collector, key, obj)
        for other_key in sorted(graph.by_key):
            other = graph.refs[other_key]
            if other.group == ref.group and other.kind.endswith("Configuration") and other_key != key:
                collector.add_object(other_key)
        if not _is_webhook(ref):
            _related(collector, key, obj)
    added = 0
    for label_key in sorted(label_keys):
        for binding in graph.label_index.get(label_key, ()):
            if added >= MAX_SAME_LABEL:
                break
            if collector.add_object(binding.ref.key):
                added += 1
    return collector


def _truncate(text: str, budget_tokens: int) -> str:
    """`text` cut so that it fits `budget_tokens`, marked as truncated; unchanged when it fits."""
    if tokens(text) <= budget_tokens:
        return text
    limit = max(budget_tokens * CHARS_PER_TOKEN - len(TRUNCATED), 0)
    return text[:limit] + TRUNCATED


def _minor(value: Any) -> str | None:
    m = _MINOR.match(str(value or "").strip())
    return m.group(1) if m else None


def _release_note_text(hit: Any) -> str:
    passage = hit.passage
    prs = "".join(f" #{n}" for n in passage.prs[:3])
    text = (
        f"Kubernetes v{passage.version}, {passage.section}{' (PR' + prs + ')' if prs else ''}: {passage.text}"
    )
    return _truncate(text, math.ceil(MAX_R_CHARS / CHARS_PER_TOKEN)) if len(text) > MAX_R_CHARS else text


def _add_release_notes(
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    sent: list[PackItem],
    sources: list[str],
    dropped: list[str],
    redactor: Redactor,
    used: int,
    max_context_tokens: int,
    *,
    grounded: bool,
    enabled: bool,
    index: RelnoteIndex | None,
) -> dict[str, Any]:
    """Append up to 3 R items after the G items, if the budget has room; returns `metadata.r_items`
    (with the new token total under "used", which the caller removes). R never displaces F, K or G:
    a passage that does not fit is left out and named in `dropped`, like a G item."""
    report: dict[str, Any] = {"enabled": False, "count": 0, "index_version": None, "window": None}

    def done(note: str | None = None) -> dict[str, Any]:
        if note:
            report["note"] = note
        report["used"] = used
        return report

    if not grounded:
        return done("not used: ungrounded baseline")
    if not enabled:
        return done("disabled (remediation.grounding.releaseNotes.enabled)")
    report["enabled"] = True
    current, target = _minor(finding.get("current_version")), _minor(finding.get("target_version"))
    if entry is None:
        return done("no KB entry to build a query from")
    if current is None or target is None:
        return done("the finding has no version window")
    idx = index or bundled_index()
    if idx is None:
        return done("the bundled release-note index is missing or unreadable")
    report["index_version"] = idx.version
    report["window"] = f"({current}, {target}]"
    for hit in idx.search(query_terms(entry), current, target):
        masked = redactor.text(_release_note_text(hit))
        cost = tokens(masked)
        label = f"release note v{hit.passage.version}" + (
            f" #{hit.passage.prs[0]}" if hit.passage.prs else ""
        )
        if used + cost > max_context_tokens:
            dropped.append(label)
            continue
        used += cost
        number = sum(1 for item in sent if item.kind == "release-note") + 1
        sent.append(PackItem(f"R{number}", "release-note", masked, redactor.text(hit.url)))
        sources.append(hit.url)
        report["count"] += 1
    return done()


def build_pack(
    finding: Mapping[str, Any],
    entry: KBEntry | None,
    snapshot: Snapshot,
    *,
    grounded: bool,
    max_context_tokens: int,
    redactor: Redactor,
    prompt_version: str,
    release_notes: bool = False,
    relnote_index: RelnoteIndex | None = None,
) -> GroundingPack:
    """`release_notes` adds R items to a grounded pack (`remediation.grounding.releaseNotes.enabled`);
    `relnote_index` defaults to the index bundled in the package."""
    graph = ContextGraph(snapshot)
    collector = _candidates(finding, entry, graph, grounded=grounded)
    missing = list(collector.missing)
    if grounded and entry is None:
        missing.append(f"kb entry {finding.get('kb_id')}")

    # Learn every name the prompt may show before masking anything (consistent placeholders).
    redactor.learn(snapshot.objects_of("Node"))
    for candidate in collector.items:
        redactor.learn(candidate.objects)

    # F1 and K1 always go in. When together they exceed the budget, K1 is cut first (keeping at
    # least half the budget), then F1.
    f1 = _dump(redactor.value(finding_view(finding)))
    k1 = _dump(redactor.value(kb_view(entry))) if grounded and entry is not None else None
    if k1 is not None and tokens(f1) + tokens(k1) > max_context_tokens:
        k1 = _truncate(k1, max(max_context_tokens - tokens(f1), max_context_tokens // 2))
    f1 = _truncate(f1, max(max_context_tokens - (tokens(k1) if k1 is not None else 0), 1))

    sent: list[PackItem] = [PackItem("F1", "finding", f1, redactor.text(f"finding {finding.get('id')}"))]
    if k1 is not None and entry is not None:
        sent.append(PackItem("K1", "kb", k1, redactor.text(f"kb {entry.id}")))
    used = sum(tokens(item.text) for item in sent)
    sources = [f"finding {finding.get('id')}", *([f"kb {entry.id}"] if k1 is not None and entry else [])]

    dropped: list[str] = []
    number = 0
    for candidate in collector.items:
        masked = _dump(redactor.value(candidate.value))
        cost = tokens(masked)
        if used + cost > max_context_tokens:
            dropped.append(candidate.source)
            continue
        number += 1
        used += cost
        sent.append(PackItem(f"G{number}", candidate.kind, masked, redactor.text(candidate.source)))
        sources.append(candidate.source)

    r_report = _add_release_notes(
        finding,
        entry,
        sent,
        sources,
        dropped,
        redactor,
        used,
        max_context_tokens,
        grounded=grounded,
        enabled=release_notes,
        index=relnote_index,
    )
    used = r_report.pop("used")

    # The real texts are the sent texts with the placeholders restored, so the evidence check
    # compares the patch with exactly what the model saw.
    items = [
        PackItem(item.id, item.kind, str(redactor.rehydrate(item.text)), source)
        for item, source in zip(sent, sources, strict=True)
    ]

    metadata: dict[str, Any] = {
        "max_context_tokens": max_context_tokens,
        "token_estimate": used,
        "dropped": dropped,
        "missing": missing,
        "r_items": r_report,
        "redaction": {
            "enabled": redactor.enabled,
            "mask": sorted(redactor.mask),
            "placeholders": redactor.placeholder_counts(),
        },
    }
    return GroundingPack(
        finding_id=str(finding.get("id") or ""),
        grounded=grounded,
        prompt_version=prompt_version,
        items=items,
        sent=sent,
        metadata=metadata,
    )

"""Incident evidence packs (data-formats §9, "Incident evidence pack"): the I/E/S/C/L/D/G/K items an
incident analysis may cite.

`build_incident_pack` is pure: it reads the incident and the inputs core gathers for it (Events,
pod and node states, change records, detections, reduced objects, findings and KB entries) and never
touches the cluster. It reuses the §6 pack parts (`remediation.pack`: object cleaning with credential
scrubbing, the token estimate, `PackItem`) and the job's `Redactor`:

- every item is masked with the redactor before its size is counted, after the redactor has
  learned every object the pack may show (consistent placeholders across items);
- ConfigMaps appear as key names only, never values, whatever the allowlist;
- each C item says whether a rollback can be computed from it (`rollback.compute_rollback`);
- L items, the incident's `last_logs`, are there only when asked for (`log_patterns`, ADR-0014).

Budget: I1 always goes in (cut only when it alone exceeds the budget). The other items are added in
the priority order C, S, E, D, L, G, K while they fit; each that does not fit is named in
`metadata.dropped`. Items are numbered within their kind and listed in the table order I, E, S, C,
L, D, G, K. `items` hold the real texts (placeholders restored, in-cluster only); `sent` the redacted
texts that go into the prompt.

Experiments compare the evidence levels of §6 here too: `object` has the incident and its object,
`sources` everything core looked up, and `full` also the likely cause that the rules found.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import yaml

from kubepulse.graph.selectors import SelectorError, label_selector_from_map
from kubepulse.incidents.links import change_document
from kubepulse.incidents.logs import MAX_LOGS, describe, for_model
from kubepulse.incidents.model import Incident, key_kind, node_key, node_name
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
from kubepulse.remediation.pack import (
    CHARS_PER_TOKEN,
    LOG_KIND,
    TRUNCATED,
    EvidenceLevel,
    PackItem,
    clean_object,
    kb_view,
    tokens,
)

PROMPT_VERSION: Final = "incident.v1"
ORDER: Final = ("I", "E", "S", "C", "L", "D", "G", "K")
PRIORITY: Final = ("C", "S", "E", "D", "L", "G", "K")
CAPS: Final[Mapping[str, int]] = {"E": 10, "S": 5, "C": 10, "L": MAX_LOGS, "D": 5, "G": 8, "K": 3}
LOG_SHARE: Final = 0.1  # of the budget, for all L items together
MAX_NODE_LABELS: Final = 20
# Why a pack has no L item.
LOG_TEMPLATES_ABSENT: Final = "no log templates: agent.logTemplates is off, or core does not read them yet"
LOGS_OFF: Final = "log patterns not sent: remediation.grounding.logPatterns is off"
LOGS_NONE: Final = "no log patterns: the incident has no log from before a restart"
LOGS_TOO_LONG: Final = "log patterns not sent: they did not fit"


@dataclass
class IncidentPack:
    """`items` hold the real texts (in-cluster only); `sent` the redacted ones for the prompt.

    Both lists have the same ids in the same order.
    """

    incident_id: str
    prompt_version: str
    items: list[PackItem]
    sent: list[PackItem]
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ids(self) -> list[str]:
        return [item.id for item in self.items]

    def stored(self) -> dict[str, Any]:
        """The form kept with an analysis: ids, kinds and sources, never texts."""
        return {
            "items": [{"id": i.id, "kind": i.kind, "source": i.source} for i in self.items],
            "metadata": dict(self.metadata),
        }


@dataclass
class _Candidate:
    letter: str
    kind: str
    source: str
    value: Any


def _dump(value: Any) -> str:
    return yaml.safe_dump(
        value, sort_keys=True, default_flow_style=False, allow_unicode=True, width=100
    ).rstrip()


def _truncate(text: str, budget_tokens: int) -> str:
    if tokens(text) <= budget_tokens:
        return text
    return text[: max(budget_tokens * CHARS_PER_TOKEN - len(TRUNCATED), 0)] + TRUNCATED


# ---------------------------------------------------------------- views


def incident_view(incident: Incident, workload: WorkloadState | None) -> dict[str, Any]:
    """I1. Without `last_signal_at`, which moves at every evaluation: the same evidence must give the
    same pack (and prompt hash), so a repeated analysis request is answered by the earlier one."""
    view = incident.to_dict()
    view.pop("analyses", None)
    view.pop("triggers", None)
    view.pop("last_signal_at", None)
    # Log text goes to a model only behind a switch of its own, as L items (ADR-0014, decision 5).
    view.pop("last_logs", None)
    # Planned maintenance (§9): `maintenance` (the cordon record, the node, when it ended) is evidence
    # for a tagged incident only; the flag repeats it. An untagged incident's I1, and so its prompt
    # hash, is the same as before the tag existed.
    view.pop("during_maintenance", None)
    if view.get("maintenance") is None:
        view.pop("maintenance", None)
    view["affected"]["pod_keys"] = view["affected"]["pod_keys"][:10]
    if workload is not None:
        view["availability"] = {"desired": workload.desired, "available": workload.available}
    return view


def pod_status_view(pod: PodState) -> dict[str, Any]:
    containers = []
    for c in pod.containers:
        entry: dict[str, Any] = {
            "name": c.name,
            "image": c.image,
            "ready": c.ready,
            "restarts": c.restart_count,
        }
        if c.init:
            entry["init"] = True
        if c.waiting_reason:
            entry["waiting"] = {"reason": c.waiting_reason, "message": c.waiting_message}
        if c.last_reason:
            entry["last_termination"] = {
                "reason": c.last_reason,
                "exit_code": c.last_exit_code,
                "message": c.last_message,
                "finished_at": c.last_finished_at,
            }
        containers.append(entry)
    view: dict[str, Any] = {
        "pod": pod.key,
        "node": pod.node,
        "phase": pod.phase,
        "ready": pod.ready,
        "containers": containers,
    }
    if pod.unschedulable:
        view["unschedulable"] = {"message": pod.unschedulable_message, "since": pod.unschedulable_since}
    if pod.deleting:
        view["deleting"] = True
    return view


def node_status_view(node: NodeState) -> dict[str, Any]:
    return {
        "node": node.name,
        "control_plane": node.control_plane,
        "unschedulable": node.unschedulable,
        "agent": node.agent,
        "agent_silent_since": node.agent_since,
        "conditions": [
            {"type": c.type, "status": c.status, "reason": c.reason, "message": c.message, "since": c.since}
            for c in node.conditions
        ],
    }


def configmap_keys_view(key: str, obj: Mapping[str, Any] | None) -> dict[str, Any]:
    """A ConfigMap as key names only (never values), or `missing`."""
    _, _, namespace, name = key.split("/", 3)
    if obj is None:
        return {"kind": "ConfigMap", "namespace": namespace, "name": name, "missing": True}
    names: set[str] = set()
    for data_field in ("data", "binaryData"):
        data = obj.get(data_field)
        if isinstance(data, Mapping):
            names.update(str(k) for k in data)
    redacted = obj.get("kubepulseRedactedKeys")
    if isinstance(redacted, list):
        names.update(str(k) for k in redacted)
    return {"kind": "ConfigMap", "namespace": namespace, "name": name, "keys": sorted(names)}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def pod_spec_excerpt(obj: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = clean_object(obj)
    metadata = _mapping(cleaned.get("metadata"))
    return {
        "apiVersion": cleaned.get("apiVersion"),
        "kind": cleaned.get("kind"),
        "metadata": {k: metadata[k] for k in ("name", "namespace", "labels") if k in metadata},
        "spec": cleaned.get("spec"),
    }


def node_labels_view(obj: Mapping[str, Any]) -> dict[str, Any]:
    metadata = _mapping(obj.get("metadata"))
    spec = _mapping(obj.get("spec"))
    view: dict[str, Any] = {"name": metadata.get("name"), "labels": dict(metadata.get("labels") or {})}
    if spec.get("taints"):
        view["taints"] = copy.deepcopy(list(spec["taints"]))
    if spec.get("unschedulable"):
        view["unschedulable"] = True
    return view


def _template_labels(obj: Mapping[str, Any]) -> Mapping[str, str]:
    if key_kind_of(obj) == ("", "Pod"):
        labels = (obj.get("metadata") or {}).get("labels")
    else:
        labels = (((obj.get("spec") or {}).get("template") or {}).get("metadata") or {}).get("labels")
    return labels if isinstance(labels, Mapping) else {}


def key_kind_of(obj: Mapping[str, Any]) -> tuple[str, str]:
    api_version = str(obj.get("apiVersion") or "")
    return (api_version.rpartition("/")[0] if "/" in api_version else "", str(obj.get("kind") or ""))


# ---------------------------------------------------------------- candidates


def _event_candidates(incident: Incident, events: Iterable[EventRecord]) -> list[_Candidate]:
    keys = {incident.entity_key, *incident.affected.pod_keys}
    if incident.entity_kind != "workload":
        keys |= {node_key(n) for n in incident.affected.nodes}
    chosen = sorted(
        (e for e in events if e.regarding in keys), key=lambda e: (e.last_seen, e.ref), reverse=True
    )
    return [_Candidate("E", "event", f"event {e.ref}", e.to_dict()) for e in chosen[: CAPS["E"]]]


def _status_candidates(
    incident: Incident, pods: Iterable[PodState], nodes: Iterable[NodeState]
) -> list[_Candidate]:
    if incident.entity_kind in ("node", "cluster"):
        names = set(incident.affected.nodes)
        chosen_nodes = sorted((n for n in nodes if n.name in names), key=lambda n: n.name)
        return [
            _Candidate("S", "status", f"node {n.name}", node_status_view(n))
            for n in chosen_nodes[: CAPS["S"]]
        ]
    affected = set(incident.affected.pod_keys)
    chosen = sorted((p for p in pods if p.key in affected), key=lambda p: p.key)
    return [_Candidate("S", "status", f"pod {p.key}", pod_status_view(p)) for p in chosen[: CAPS["S"]]]


def _change_candidates(
    incident: Incident, changes: Iterable[Any], objects: Mapping[str, Mapping[str, Any]], missing: list[str]
) -> list[_Candidate]:
    docs = {str(d.get("id")): d for d in (change_document(c) for c in changes)}
    out = []
    for change_id in incident.linked_changes:
        doc = docs.get(change_id)
        if doc is None:
            missing.append(f"change {change_id}")
            continue
        rollback = compute_rollback(doc, current=objects.get(str(doc.get("object"))))
        view = {**doc, "rollback": {"possible": rollback.possible, "reason": rollback.reason}}
        out.append(_Candidate("C", "change", f"change {change_id}", view))
    return out[: CAPS["C"]]


def _detection_candidates(incident: Incident, detections: Iterable[DetectionRecord]) -> list[_Candidate]:
    refs = {t.ref for t in incident.triggers if t.kind == "detection"}
    chosen = sorted(
        (d for d in detections if d.id in refs or d.entity_key == incident.entity_key),
        key=lambda d: (d.ts, d.id),
        reverse=True,
    )
    return [_Candidate("D", "detection", f"detection {d.id}", d.to_dict()) for d in chosen[: CAPS["D"]]]


def _log_candidates(incident: Incident) -> list[_Candidate]:
    """What containers logged last before a restart, newest first (`last_logs`)."""
    return [
        _Candidate(
            "L",
            LOG_KIND,
            describe(entry),
            {
                "pod": entry.pod,
                "container": entry.container,
                "restarted_at": entry.at,
                "last_lines": [{"level": x.level, "text": for_model(x.text)} for x in entry.lines],
            },
        )
        for entry in incident.last_logs[: CAPS["L"]]
    ]


def _object_candidates(
    incident: Incident,
    pods: Sequence[PodState],
    objects: Mapping[str, Mapping[str, Any]],
    missing: list[str],
) -> tuple[list[_Candidate], list[Mapping[str, Any]]]:
    """G candidates and the objects they show (for the redactor to learn)."""
    out: list[_Candidate] = []
    shown: list[Mapping[str, Any]] = []
    workload = objects.get(incident.entity_key) if incident.entity_kind == "workload" else None
    if incident.entity_kind == "workload":
        if workload is None:
            missing.append(f"object {incident.entity_key}")
        else:
            out.append(_Candidate("G", "yaml", f"object {incident.entity_key}", clean_object(workload)))
            shown.append(workload)
        pod_obj = next((objects[k] for k in incident.affected.pod_keys if k in objects), None)
        if pod_obj is not None and pod_obj is not workload:
            out.append(
                _Candidate(
                    "G", "yaml", f"pod spec {incident.affected.pod_keys[0]}", pod_spec_excerpt(pod_obj)
                )
            )
            shown.append(pod_obj)
        affected = set(incident.affected.pod_keys)
        configmaps = sorted({cm for p in pods if p.key in affected for cm in p.configmaps})
        for cm in configmaps:
            out.append(
                _Candidate("G", "configmap-keys", f"configmap {cm}", configmap_keys_view(cm, objects.get(cm)))
            )
        source = workload or pod_obj
        if source is not None:
            labels = _template_labels(source)
            namespace = incident.entity_key.split("/", 3)[2]
            for key in sorted(objects):
                if key_kind(key) != ("", "Service") or key.split("/", 3)[2] != namespace:
                    continue
                selector = (objects[key].get("spec") or {}).get("selector")
                try:
                    matched = (
                        bool(selector) and bool(labels) and label_selector_from_map(selector).matches(labels)
                    )
                except SelectorError:
                    matched = False
                if matched:
                    out.append(_Candidate("G", "yaml", f"object {key}", clean_object(objects[key])))
                    shown.append(objects[key])
    node_objects = {k: v for k, v in objects.items() if key_kind(k) == ("", "Node")}
    if incident.entity_kind == "node":
        obj = node_objects.get(incident.entity_key)
        if obj is None:
            missing.append(f"object {incident.entity_key}")
        else:
            out.append(_Candidate("G", "yaml", f"object {incident.entity_key}", clean_object(obj)))
    else:
        if incident.type == "unschedulable":
            names = sorted(node_name(k) or "" for k in node_objects)
        else:
            names = sorted(incident.affected.nodes)
        summaries = [
            node_labels_view(node_objects[node_key(n)]) for n in names if node_key(n) in node_objects
        ]
        if summaries:
            shown_names = ", ".join(s["name"] for s in summaries[:MAX_NODE_LABELS])
            out.append(_Candidate("G", "node-labels", f"nodes {shown_names}", summaries[:MAX_NODE_LABELS]))
    shown.extend(node_objects.values())
    return out[: CAPS["G"]], shown


def _kb_candidates(
    incident: Incident,
    findings: Iterable[Mapping[str, Any]],
    kb_entries: Mapping[str, KBEntry],
    missing: list[str],
    level: EvidenceLevel,
) -> list[_Candidate]:
    by_id = {str(f.get("id")): f for f in findings}
    out: list[_Candidate] = []
    for finding_id in incident.linked_findings:
        kb_id = str((by_id.get(finding_id) or {}).get("kb_id") or "")
        entry = kb_entries.get(kb_id) if kb_id else None
        if entry is None:
            missing.append(f"kb entry for finding {finding_id}")
            continue
        seen = [c.source for c in out]
        # The id of the entry names the change, so the level `sources` does not show it.
        source = f"kb {entry.id}" if level == "full" else f"quoted sources of finding {finding_id}"
        if source not in seen:
            out.append(_Candidate("K", "kb", source, kb_view(entry, level)))
    return out[: CAPS["K"]]


def _about_logs(incident: Incident, switched_on: bool, sent: int) -> dict[str, Any]:
    """How many log patterns the pack has and, without any, why."""
    if sent:
        return {"count": sent}
    if switched_on:
        note = LOGS_TOO_LONG if incident.last_logs else LOGS_NONE
    else:
        note = LOGS_OFF if incident.last_logs else LOG_TEMPLATES_ABSENT
    return {"count": 0, "note": note}


# ---------------------------------------------------------------- the builder


def build_incident_pack(
    incident: Incident,
    *,
    redactor: Redactor,
    max_context_tokens: int,
    prompt_version: str = PROMPT_VERSION,
    events: Sequence[EventRecord] = (),
    pods: Sequence[PodState] = (),
    nodes: Sequence[NodeState] = (),
    changes: Sequence[Any] = (),
    detections: Sequence[DetectionRecord] = (),
    objects: Mapping[str, Mapping[str, Any]] | None = None,
    workload: WorkloadState | None = None,
    log_patterns: bool = False,
    findings: Sequence[Mapping[str, Any]] = (),
    kb_entries: Mapping[str, KBEntry] | None = None,
    level: EvidenceLevel = "full",
) -> IncidentPack:
    """The evidence pack of one incident (data-formats §9).

    `objects` maps object keys to reduced objects from the cache: the workload, its pods, the
    ConfigMaps they reference, the Services of the namespace and every Node. `changes` must hold the
    incident's linked change records; `findings` its linked findings (with `kb_id`). `log_patterns` adds the
    incident's `last_logs` (ADR-0014).
    """
    objects = objects or {}
    missing: list[str] = []
    groups: dict[str, list[_Candidate]] = {
        "C": _change_candidates(incident, changes, objects, missing),
        "S": _status_candidates(incident, pods, nodes),
        "E": _event_candidates(incident, events),
        "D": _detection_candidates(incident, detections),
        "L": _log_candidates(incident) if log_patterns else [],
        "K": _kb_candidates(incident, findings, kb_entries or {}, missing, level),
    }
    groups["G"], shown = _object_candidates(incident, pods, objects, missing)
    if level == "object":
        own = [c for c in groups["G"] if c.source == f"object {incident.entity_key}"]
        groups = {letter: own if letter == "G" else [] for letter in groups}

    # Learn every name the prompt may show before masking anything (consistent placeholders).
    redactor.learn([{"apiVersion": "v1", "kind": "Node", "metadata": {"name": n.name}} for n in nodes])
    redactor.learn(shown)

    view = incident_view(incident, workload)
    if level != "full":
        view = {k: v for k, v in view.items() if k not in ("likely_cause", "cause", "linked_changes")}
    i1 = _dump(redactor.value(view))
    i1 = _truncate(i1, max(max_context_tokens, 1))
    used = tokens(i1)
    accepted: dict[str, list[tuple[_Candidate, str]]] = {letter: [] for letter in ORDER}
    dropped: list[str] = []
    for letter in PRIORITY:
        most = max_context_tokens
        if letter == "L":
            most = min(most, used + int(max_context_tokens * LOG_SHARE))
        for candidate in groups[letter]:
            masked = _dump(redactor.value(candidate.value))
            cost = tokens(masked)
            if used + cost > most:
                dropped.append(candidate.source)
                continue
            used += cost
            accepted[letter].append((candidate, masked))

    sent = [PackItem("I1", "incident", i1, redactor.text(f"incident {incident.id}"))]
    sources = [f"incident {incident.id}"]
    for letter in ORDER[1:]:
        for number, (candidate, masked) in enumerate(accepted[letter], start=1):
            sent.append(
                PackItem(f"{letter}{number}", candidate.kind, masked, redactor.text(candidate.source))
            )
            sources.append(candidate.source)
    items = [
        PackItem(item.id, item.kind, str(redactor.rehydrate(item.text)), source)
        for item, source in zip(sent, sources, strict=True)
    ]
    metadata: dict[str, Any] = {
        "level": level,
        "max_context_tokens": max_context_tokens,
        "token_estimate": used,
        "dropped": dropped,
        "missing": missing,
        "log_templates": _about_logs(incident, log_patterns, len(accepted["L"])),
        "redaction": {
            "enabled": redactor.enabled,
            "mask": sorted(redactor.mask),
            "placeholders": redactor.placeholder_counts(),
        },
    }
    return IncidentPack(incident.id, prompt_version, items, sent, metadata)

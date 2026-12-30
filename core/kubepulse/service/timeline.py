"""The merged timeline behind `GET /api/v1/timeline` (docs/specs/api.md).

Items are `{ts, type, title, ref, object, actor, severity}`, newest first, ordered by
(ts desc, type asc, ref asc). The cursor is that triple of the last item returned, so every source
can resume after it on its own (`store.repo.keyset_after`) and the merge stays exact.

Sources by type: `change` (the change journal, data-formats §8), `finding` (a finding opening at
`first_seen` and resolving at `resolved_at`) and, from Phase 3, `remediation` (a remediation job
finishing at `completed_at`, and an approved fix at the time of its write) and `detection` (one item
per detection episode start: consecutive windows for the same detector, entity and top feature, a new
episode after a gap of more than 2 windows) and, from Phase 2 slice 3b, `step` (one item per rollout
step start, with its rollout id), and from track I2 `incident` (an incident opening, re-opening and
resolving, with its severity), and from track E1 `event` (one item per stored Warning Event row at its
`first_seen`, data-formats §10; Normal Events stay in `GET /events`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.fixes.record import approved
from kubepulse.store.repo import Page, Store, encode_cursor, object_key_of

TYPES: Final = ("event", "change", "finding", "detection", "step", "remediation", "incident")
LIVE_TYPES: Final = frozenset({"event", "change", "finding", "remediation", "detection", "step", "incident"})
EVENT_NOTE_TITLE: Final = 120  # characters of an Event's note in its timeline title


@dataclass(frozen=True)
class TimelineQuery:
    from_ts: str
    to_ts: str
    types: tuple[str, ...]
    actors: tuple[str, ...]  # change items only; empty = every actor
    limit: int
    after: tuple[str, str, str] | None = None
    detection_gap_seconds: float = 120.0  # an episode ends after more than 2 windows without a detection


def object_label(key: str) -> str:
    """`apps/Deployment/shop/web` -> `Deployment shop/web`; `/Node//cp-1` -> `Node cp-1`."""
    _group, kind, namespace, name = ([*key.split("/", 3), "", "", ""])[:4]
    return f"{kind} {namespace}/{name}" if namespace else f"{kind} {name}"


def change_title(doc: Mapping[str, Any]) -> str:
    label = object_label(str(doc["object"]))
    if doc["op"] == "create":
        return f"{label} created"
    if doc["op"] == "delete":
        return f"{label} deleted"
    summary = list(doc.get("summary") or [])
    if not summary:
        return f"{label} changed"
    more = f" (+{len(summary) - 1} more)" if len(summary) > 1 else ""
    return f"{label}: {summary[0]}{more}"


def change_item(doc: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ts": doc["ts"],
        "type": "change",
        "title": change_title(doc),
        "ref": doc["id"],
        "object": doc["object"],
        "actor": doc["actor"],
        "severity": None,
    }


def finding_item(ts: str, event: str, doc: Mapping[str, Any]) -> dict[str, Any]:
    key = object_key_of(doc["object"])
    label = object_label(key)
    title = (
        f"{doc['severity']} finding {doc['kb_id']} on {label}"
        if event == "opened"
        else f"resolved: {doc['kb_id']} on {label}"
    )
    return {
        "ts": ts,
        "type": "finding",
        "title": title,
        "ref": doc["id"],
        "object": key,
        "actor": None,
        "severity": doc["severity"],
    }


def remediation_item(doc: Mapping[str, Any], object_key: str | None) -> dict[str, Any]:
    validation = doc.get("validation") or {}
    if doc["state"] == "failed":
        outcome = "failed"
    elif (doc.get("suggestion") or {}).get("status") == "insufficient_context":
        outcome = "insufficient context"
    else:
        # Not a bare "valid": in-cluster, steps such as kubeconform and the sandbox are skipped,
        # so `valid` means the schema and evidence checks passed (ADR-0010).
        outcome = "schema and evidence checks passed" if validation.get("valid") else "validation failed"
    kind = "suggestion" if doc.get("grounded", True) else "ungrounded suggestion"
    target = f" for {object_label(object_key)}" if object_key else ""
    return {
        "ts": doc["completed_at"],
        "type": "remediation",
        "title": f"{kind}{target}: {outcome}",
        "ref": doc["id"],
        "object": object_key,
        "actor": None,
        "severity": None,
    }


def fix_item(ts: str, doc: Mapping[str, Any]) -> dict[str, Any]:
    """An approved fix, at the time the fixer wrote (`store.timeline_fixes`; api.md "Fixes")."""
    chosen = approved(doc)
    key = None if chosen is None else object_key_of(chosen["target"])
    about = "fix" if key is None else f"fix on {object_label(key)}"
    return {
        "ts": ts,
        "type": "remediation",
        "title": f"{about}: {doc['state'].replace('_', ' ')}",
        "ref": doc["id"],
        "object": key,
        "actor": None,
        "severity": None,
    }


def detection_item(doc: Mapping[str, Any]) -> dict[str, Any]:
    """One item per episode start (`store.timeline_detections`), not per window."""
    return {
        "ts": doc["ts"],
        "type": "detection",
        "title": f"{doc['detector']}: {doc['entity']} {doc['feature']} (risk {doc['risk']:.2f})",
        "ref": doc["id"],
        "object": doc["entity"],
        "actor": None,
        "severity": None,
    }


def step_item(doc: Mapping[str, Any]) -> dict[str, Any]:
    """One item per rollout step start (`store.timeline_steps`)."""
    versions = f"{doc['from_version'] or '?'} to {doc['to_version'] or '?'}"
    return {
        "ts": doc["ts_start"],
        "type": "step",
        "title": f"{doc['kind']} {doc['node']} (rollout {versions})",
        "ref": doc["id"],
        "object": f"/Node//{doc['node']}",
        "actor": None,
        "severity": None,
        "rollout_id": doc["rollout_id"],
    }


def incident_item(ts: str, event: str, doc: Mapping[str, Any]) -> dict[str, Any]:
    """An incident opening, re-opening or resolving (`store.timeline_incidents`; api.md "Incidents")."""
    key = str(doc["entity"]["key"])
    label = "the cluster" if key == "cluster" else object_label(key)
    titles = {
        "opened": f"{doc['severity']} {doc['type']} incident on {label}",
        "reopened": f"re-opened: {doc['type']} incident on {label}",
        "resolved": f"resolved: {doc['type']} incident on {label}",
    }
    return {
        "ts": ts,
        "type": "incident",
        "title": titles[event],
        "ref": doc["id"],
        "object": key,
        "actor": None,
        "severity": doc["severity"],
    }


def event_item(doc: Mapping[str, Any]) -> dict[str, Any]:
    """A stored Warning Event row at its first occurrence (`store.timeline_events`; api.md "Events")."""
    title = f"{doc['reason']} on {object_label(str(doc['regarding']))}"
    note = " ".join(str(doc.get("note") or "").split())
    if note:
        title += f": {note if len(note) <= EVENT_NOTE_TITLE else note[: EVENT_NOTE_TITLE - 1] + '…'}"
    if int(doc.get("count") or 1) > 1:
        title += f" ({doc['count']} times)"
    return {
        "ts": doc["first_seen"],
        "type": "event",
        "title": title,
        "ref": doc["id"],
        "object": doc["regarding"],
        "actor": None,
        "severity": None,
    }


def _order(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(items, key=lambda i: (i["type"], i["ref"]))
    return sorted(ordered, key=lambda i: i["ts"], reverse=True)


def timeline(store: Store, query: TimelineQuery) -> Page:
    """One page of the merged timeline (blocking: call it off the event loop)."""
    fetch = query.limit + 1
    items: list[dict[str, Any]] = []
    if "event" in query.types:
        events = store.timeline_events(
            from_ts=query.from_ts, to_ts=query.to_ts, after=query.after, limit=fetch
        )
        items.extend(event_item(d) for d in events)
    if "change" in query.types:
        docs = store.timeline_changes(
            from_ts=query.from_ts, to_ts=query.to_ts, actors=query.actors, after=query.after, limit=fetch
        )
        items.extend(change_item(d) for d in docs)
    if "finding" in query.types:
        rows = store.timeline_findings(
            from_ts=query.from_ts, to_ts=query.to_ts, after=query.after, limit=fetch
        )
        items.extend(finding_item(ts, event, doc) for ts, event, doc in rows)
    if "remediation" in query.types:
        jobs = store.timeline_remediations(
            from_ts=query.from_ts, to_ts=query.to_ts, after=query.after, limit=fetch
        )
        items.extend(remediation_item(doc, key) for doc, key in jobs)
        fixes = store.timeline_fixes(from_ts=query.from_ts, to_ts=query.to_ts, after=query.after, limit=fetch)
        items.extend(fix_item(ts, doc) for ts, doc in fixes)
    if "detection" in query.types:
        starts = store.timeline_detections(
            from_ts=query.from_ts,
            to_ts=query.to_ts,
            gap_seconds=query.detection_gap_seconds,
            after=query.after,
            limit=fetch,
        )
        items.extend(detection_item(d) for d in starts)
    if "step" in query.types:
        steps = store.timeline_steps(from_ts=query.from_ts, to_ts=query.to_ts, after=query.after, limit=fetch)
        items.extend(step_item(d) for d in steps)
    if "incident" in query.types:
        rows = store.timeline_incidents(
            from_ts=query.from_ts, to_ts=query.to_ts, after=query.after, limit=fetch
        )
        items.extend(incident_item(ts, event, doc) for ts, event, doc in rows)
    ordered = _order(items)
    page = ordered[: query.limit]
    next_cursor = None
    if len(ordered) > query.limit:
        last = page[-1]
        next_cursor = encode_cursor([last["ts"], last["type"], last["ref"]])
    return Page(page, next_cursor)

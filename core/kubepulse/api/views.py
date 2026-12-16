"""Assemble API documents from the cache, the KB and the heartbeat tracker (no I/O, no decisions)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from kubepulse.kb.model import KBEntry
from kubepulse.service.cache import ClusterCache
from kubepulse.service.crds import GROUP, NODE_FACTS, NODE_REPORTS, ROLLOUT_MONITORS, nodefacts_from_cr
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.snapshot.formats import SnapshotError

ROLE_PREFIX = "node-role.kubernetes.io/"


def kb_summary(entry: KBEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "title": entry.title,
        "component": entry.component,
        "change_type": entry.change_type,
        "severity": entry.severity,
        "trigger": entry.trigger,
        "version": entry.version,
        "check_kind": entry.check_kind,
        "review_status": entry.review_status,
    }


def kb_detail(entry: KBEntry) -> dict[str, Any]:
    return {
        **kb_summary(entry),
        "message": entry.message,
        "remediation_hint": entry.remediation_hint,
        "sources": [
            {"url": s.url, "kind": s.kind, "retrieved": s.retrieved, "quote": s.quote} for s in entry.sources
        ],
        "params": dict(entry.params),
        "notes": entry.notes,
        "when_detected": dict(entry.when_detected) if entry.when_detected is not None else None,
        "unless_detected": dict(entry.unless_detected) if entry.unless_detected is not None else None,
    }


def node_ready(node: Mapping[str, Any]) -> bool | None:
    conditions = (node.get("status") or {}).get("conditions")
    for cond in conditions if isinstance(conditions, list) else []:
        if isinstance(cond, Mapping) and cond.get("type") == "Ready":
            return cond.get("status") == "True"
    return None


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if ts is not None else None


def node_view(
    node: Mapping[str, Any],
    cache: ClusterCache,
    heartbeats: HeartbeatTracker,
    open_findings: int,
    detections: tuple[int, float] | None = None,
) -> dict[str, Any]:
    metadata = node.get("metadata") or {}
    name = str(metadata.get("name"))
    labels = metadata.get("labels") or {}
    spec = node.get("spec") or {}
    node_info = (node.get("status") or {}).get("nodeInfo") or {}

    facts: dict[str, Any] | None = None
    facts_cr = cache.get(NODE_FACTS.name, f"{GROUP}/NodeFacts//{name}")
    if facts_cr is not None:
        try:
            facts = nodefacts_from_cr(facts_cr).redacted().to_dict()
        except SnapshotError:
            facts = None
    report_cr = cache.get(NODE_REPORTS.name, f"{GROUP}/NodeReport//{name}")
    report = report_cr.get("status") if report_cr is not None else None

    agent = heartbeats.status(name)
    return {
        "name": name,
        "ready": node_ready(node),
        "roles": sorted(
            k[len(ROLE_PREFIX) :] for k in labels if isinstance(k, str) and k.startswith(ROLE_PREFIX)
        ),
        "kubelet_version": node_info.get("kubeletVersion"),
        "unschedulable": bool(spec.get("unschedulable")),
        "taints": [t for t in spec.get("taints") or [] if isinstance(t, Mapping)],
        "facts": facts,
        "report": report if isinstance(report, Mapping) else None,
        "agent": {
            "state": agent.state,
            "renewed_at": _iso(agent.renewed_at),
            "lease_age_seconds": round(agent.age_seconds, 1) if agent.age_seconds is not None else None,
        },
        "open_findings": open_findings,
        "detections_24h": {
            "count": detections[0] if detections else 0,
            "max_risk": detections[1] if detections else None,
        },
        "risk": None,
    }


def active_rollouts(cache: ClusterCache) -> int:
    return sum(
        1
        for obj in cache.list_objects(ROLLOUT_MONITORS.name)
        if (obj.get("status") or {}).get("phase") == "Watching"
    )

"""What core sees of the objects a fix is about, for `verify`: object status and NodeReports from the cluster
cache, and the analyzer's answer about a finding.

It reads the cache only: no request to the API server, and nothing from the metrics store, which may be
part of the outage. An analysis builds a snapshot of the whole cache, so `collect` belongs on a worker
thread. In a big cluster it takes seconds.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

from kubepulse.fixes.drafts import group_kind
from kubepulse.fixes.for_incidents import ROLLED_KINDS
from kubepulse.fixes.model import ACCEPT_NEW_LABEL, ACTIONS
from kubepulse.fixes.verify import FOR_INCIDENTS, Report, Scene, Subject
from kubepulse.graph.graph import ContextGraph
from kubepulse.incidents.signals import (
    ObjectLookup,
    PodState,
    node_from_object,
    pod_from_object,
    resolve_workload,
)
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import AnalysisInputError, analyze
from kubepulse.remediation.effect import node_selections, relevant_part
from kubepulse.remediation.gitops.mapping import target_key as key_of_target
from kubepulse.remediation.patched import target_key
from kubepulse.service.crds import NODE_REPORTS
from kubepulse.service.discovery import ApiResource
from kubepulse.service.probereports import parse_report
from kubepulse.snapshot.model import Snapshot

DNS_NAMESPACE: Final = "kube-system"
DNS_LABEL: Final = ("k8s-app", "kube-dns")
FOR_FINDINGS: Final = frozenset(ACTIONS) - FOR_INCIDENTS


# A node's clock may be a little ahead. A report from further in the future would count as fresh for too long.
AHEAD_S: Final = 60.0


class Cluster(Protocol):
    """The part of the cluster cache that is read here."""

    def resources(self) -> Sequence[ApiResource]: ...

    def get(self, name: str, key: str) -> Mapping[str, Any] | None: ...

    def list_objects(self, name: str) -> Sequence[Mapping[str, Any]]: ...


@dataclass(frozen=True)
class Risk:
    """The finding a fix is about, with its knowledge base entry (None when the entry is gone)."""

    finding: Mapping[str, Any]
    entry: KBEntry | None


def by_key(cluster: Cluster) -> ObjectLookup:
    """Objects of the cache by their key, `group/kind/namespace/name`."""
    names = {(r.group, r.kind): r.name for r in cluster.resources()}

    def lookup(key: str) -> Mapping[str, Any] | None:
        group, kind, _ = key.split("/", 2)
        name = names.get((group, kind))
        return None if name is None else cluster.get(name, key)

    return lookup


def subject_of(chosen: Mapping[str, Any], incident: Mapping[str, Any] | None) -> Subject:
    """What the approved change is about: the workload it changes, or else the one of the incident."""
    target = chosen["target"]
    changed = key_of_target(target) if group_kind(target) in ROLLED_KINDS | {("batch", "CronJob")} else None
    if incident is None:
        return Subject("finding", changed)
    entity = incident["entity"]
    if entity["kind"] == "node":
        return Subject("node", changed, entity["key"].rpartition("/")[2])
    if entity["kind"] == "cluster":
        return Subject("cluster", changed)
    return Subject("workload", changed or entity["key"])


def collect(
    cluster: Cluster,
    chosen: Mapping[str, Any],
    subject: Subject,
    risk: Risk | None,
    *,
    snapshot: Callable[[], Snapshot],
    now: datetime,
    report_age_s: float,
) -> Scene:
    """One look at everything an action is judged by. `report_age_s` is how old a NodeReport may be."""
    lookup = by_key(cluster)
    nodes = [node_from_object(node) for node in cluster.list_objects("nodes")]
    findings = selected = None
    if chosen["action"] in FOR_FINDINGS and risk is not None:
        whole = snapshot()
        findings = _findings(risk, whole)
        selected = _selected(risk, whole) if chosen["action"] == ACCEPT_NEW_LABEL else None
    return Scene(
        at=now,
        subject=subject,
        target=lookup(key_of_target(chosen["target"])),
        workload=None if subject.workload is None else lookup(subject.workload),
        pods=() if subject.workload is None else _pods(cluster, subject.workload, lookup),
        nodes=frozenset(n.name for n in nodes),
        ready_nodes=frozenset(n.name for n in nodes if n.ready == "True"),
        reports=_reports(cluster, now, report_age_s),
        dns_pods=_dns_pods(cluster, lookup),
        findings=findings,
        selected=selected,
    )


def _pods(cluster: Cluster, workload: str, lookup: ObjectLookup) -> tuple[PodState, ...]:
    namespace = workload.split("/")[2]
    return tuple(
        pod_from_object(pod, lookup=lookup)
        for pod in cluster.list_objects("pods")
        if (pod.get("metadata") or {}).get("namespace") == namespace
        and resolve_workload(pod, lookup) == workload
    )


def _dns_pods(cluster: Cluster, lookup: ObjectLookup) -> tuple[PodState, ...]:
    label, value = DNS_LABEL
    found = []
    for pod in cluster.list_objects("pods"):
        metadata = pod.get("metadata") or {}
        if metadata.get("namespace") == DNS_NAMESPACE and (metadata.get("labels") or {}).get(label) == value:
            found.append(pod_from_object(pod, lookup=lookup))
    return tuple(found)


def _reports(cluster: Cluster, now: datetime, age_s: float) -> dict[str, Report]:
    found = {}
    for obj in cluster.list_objects(NODE_REPORTS.name):
        parsed = parse_report(obj)
        if parsed is not None and -AHEAD_S <= now.timestamp() - parsed[0] <= age_s:
            cross_node, dns, _ = parsed[1]
            found[str((obj.get("metadata") or {}).get("name"))] = Report(cross_node, dns)
    return found


def _about(risk: Risk, snapshot: Snapshot) -> str | None:
    """The key of the finding's object, None when it is gone."""
    return target_key(snapshot.by_key, risk.finding.get("object") or {})


def _findings(risk: Risk, snapshot: Snapshot) -> tuple[str, ...] | None:
    """The ids of what the analyzer reports now about the finding's object, for the same entry. None when
    it cannot tell."""
    finding, entry, about = risk.finding, risk.entry, _about(risk, snapshot)
    if entry is None or about is None:
        return None
    service = str((finding.get("evidence") or {}).get("service") or "")
    try:
        result = analyze(
            relevant_part(snapshot, {about.split("/")[2], service.partition("/")[0]}),
            [entry],
            target=str(finding.get("target_version") or ""),
            current=str(finding.get("current_version") or ""),
            include_readiness=True,
            generated_at="-",
        )
    except AnalysisInputError:
        return None
    unread = [item.ref.key for _, item in result.not_evaluated]
    unread += [error.object.key for error in result.errors if error.object is not None]
    if about in unread:
        return None
    return tuple(sorted(f.id for f in result.findings if f.ref.key == about))


def _selected(risk: Risk, snapshot: Snapshot) -> dict[str, tuple[str, ...]] | None:
    """The nodes that each selector of the finding's object picks."""
    about = _about(risk, snapshot)
    if about is None:
        return None
    graph = ContextGraph(relevant_part(snapshot, {about.split("/")[2]}))
    return {field: graph.nodes.select(chosen) for field, chosen in node_selections(graph, about).items()}

"""The incident controller: the leader's loop around the incident library (data-formats §9, "Core").

Every 15 seconds while `incidents.enabled`, the leader:

1. reads its inputs: pods, nodes and workloads from the cluster cache, agent states from the
   heartbeat tracker, recent detections, change records, open findings, the watched rollout and
   the recent Kubernetes Events of the §9 Event reasons from the store (the Events store,
   data-formats §10; api.md "Incidents");
2. runs `IncidentEngine.evaluate` (pure, CPU only);
3. stores every update and upserts every open incident (only `last_signal_at` changed: a cheap
   update), then announces the stored updates as SSE `incident.opened` (also for a re-open),
   `incident.updated` and `incident.resolved`;
4. reports agent problems (an agent silent on a `Ready` node) as findings, never as incidents.

All of it runs on ONE dedicated worker thread, never on the event loop: the engine is not
thread-safe and the inputs of a large cluster take real CPU. A leader term starts with a fresh
engine and a restore from the store (open incidents and those resolved within the re-open window)
and evaluates nothing until that read succeeded, so a new leader never opens a second incident for
an entity that already has one; two open rows for one entity (an old leader's late write) are
reduced to the newest, the others stored as resolved. When the term ends, an evaluation still
running on the worker thread stores nothing more (the term's stop event). A failed store write
keeps the updates for the next evaluation, merged per incident, and their events are sent once they
are stored. After `PERSISTENT_FAILURES` failed evaluations in a row the loop is reported in
`/readyz` `checks.loops.failing`; it never stops on its own.

Change records for linking come from the term's `LinkChanges` (`service/linkchanges.py`): only the
windows linking reads, read incrementally by insert order. Agent states are `unknown` while the
agent Lease informer reports a failure; with `agent.enabled` nothing is evaluated before its first
list (data-formats §9, "Core").

The read side (`incident_detail`) builds the API's incident detail: the linked change records with a
rollback computed from each record and the object in this replica's cache (`compute_rollback`), and
the incident's own timeline. Rollbacks are proposals for people: nothing here writes to a cluster.

`analysis_inputs` gathers what an incident analysis pack needs (api.md "Incident analyses"), on any
replica: the stored incident, its linked change records, detections and findings, and from the cache
the workload, its pods, the ConfigMaps they reference, the namespace's Services, every Node with its
agent state, and the objects of the linked changes. Blocking: call it off the event loop.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import threading
import time
from collections import Counter as Tally
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol

from prometheus_client import Counter, Gauge, Histogram

from kubepulse.incidents import (
    ActiveRollout,
    AgentProblem,
    EvaluationResult,
    Incident,
    IncidentConfig,
    IncidentEngine,
    IncidentUpdate,
    Inputs,
    Rollback,
    WorkloadState,
    compute_rollback,
    detection_from_dict,
    event_from_object,
    node_from_object,
    pod_from_object,
    workload_from_object,
)
from kubepulse.incidents.logs import last_logs_from_report
from kubepulse.incidents.model import CLUSTER, TYPES, AgentState, format_time, node_key, parse_time
from kubepulse.kb.loader import KnowledgeBase
from kubepulse.prechange.findings import finding_id
from kubepulse.remediation.incident import IncidentPackInputs
from kubepulse.service.cache import ClusterCache
from kubepulse.service.crds import NODE_REPORTS
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.linkchanges import LinkChanges
from kubepulse.service.settings import Settings
from kubepulse.service.timeline import change_title, object_label
from kubepulse.snapshot.formats import object_key
from kubepulse.store.repo import ChangeFilter, ChangeHeads, Page, RunOutcome

log = logging.getLogger(__name__)

__all__ = [
    "AGENT_PROBLEM_KB_ID",
    "EVALUATION_SECONDS",
    "PERSISTENT_FAILURES",
    "IncidentController",
    "IncidentStore",
    "agent_problem_finding",
    "agent_state",
    "analysis_inputs",
    "event_data",
    "incident_detail",
    "incident_summary",
    "incident_timeline",
    "rollback_for",
]

EVALUATION_SECONDS: Final = 15.0
PERSISTENT_FAILURES: Final = 5
AGENT_PROBLEM_KB_ID: Final = "kubepulse-agent-silent"
DETECTION_WINDOWS: Final = 3  # detections of the last three windows (the engine keeps two active)
MAX_DETECTION_ROWS: Final = 5_000
MAX_PENDING_INCIDENTS: Final = 10_000  # incidents whose updates are kept across failed store writes
WORKLOAD_KINDS: Final = (
    ("apps", "Deployment"),
    ("apps", "StatefulSet"),
    ("apps", "ReplicaSet"),
    ("apps", "DaemonSet"),
)
STAGES: Final = ("restore", "inputs", "evaluate", "store", "latest_change", "node_changes", "findings")
NODE_CHANGE_ROWS: Final = 100  # a Node's newest change records read for planned maintenance (§9)
ANALYSIS_DETECTIONS: Final = 20  # detection refs read for an analysis pack (the pack keeps 5)
ANALYSIS_FINDINGS: Final = 10  # linked findings read for an analysis pack (K items: 3)
ANALYSIS_EVENT_LOOKBACK: Final = timedelta(hours=1)  # Events before opening an analysis may show

# ---------------------------------------------------------------- self-metrics (api.md "Incidents")

INCIDENTS_OPEN: Final = Gauge(
    "kubepulse_core_incidents_open",
    "Open incidents by type, as of the leader's last incident evaluation.",
    ["type"],
)
INCIDENT_EVALUATIONS: Final = Counter(
    "kubepulse_core_incident_evaluations_total",
    "Incident evaluations by result: ok, idle (the cluster cache has not synced yet) or error.",
    ["result"],
)
INCIDENT_EVALUATION_SECONDS: Final = Histogram(
    "kubepulse_core_incident_evaluation_seconds",
    "Duration of one incident evaluation: reading the inputs, the engine and the store writes.",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
INCIDENT_UPDATES: Final = Counter(
    "kubepulse_core_incident_updates_total",
    "Incident lifecycle updates stored by the leader: opened, reopened, updated or resolved.",
    ["kind"],
)
INCIDENT_ERRORS: Final = Counter(
    "kubepulse_core_incident_errors_total",
    "Incident controller failures by stage: restore, inputs, evaluate, store, latest_change "
    "(the entity's latest change could not be read; nothing is linked), node_changes (a node's "
    "change records could not be read for planned maintenance; nothing is tagged) and findings "
    "(agent problems could not be written as findings).",
    ["stage"],
)


# ---------------------------------------------------------------- the store the controller needs


class IncidentStore(Protocol):
    """The store operations the controller and the incident reads use (`store.repo.Store`)."""

    def incidents_for_restore(self, *, resolved_since: str) -> list[dict[str, Any]]: ...

    def save_incidents(self, docs: Sequence[Mapping[str, Any]]) -> None: ...

    def touch_incidents(self, seen: Mapping[str, str]) -> None: ...

    def get_incident(self, incident_id: str) -> dict[str, Any] | None: ...

    def get_changes(self, change_ids: Sequence[str]) -> dict[str, dict[str, Any]]: ...

    def list_changes(self, flt: ChangeFilter, *, limit: int, cursor: str | None = None) -> Page: ...

    def max_change_seq(self) -> int: ...

    def change_heads_since(self, seq: int, *, limit: int) -> ChangeHeads: ...

    def change_heads_between(
        self, from_ts: str, to_ts: str | None, *, limit: int, after: tuple[str, int] | None = None
    ) -> tuple[list[dict[str, Any]], tuple[str, int] | None]: ...

    def recent_detections(self, *, since_ts: str, min_risk: float, limit: int) -> list[dict[str, Any]]: ...

    def open_finding_refs(self) -> list[dict[str, Any]]: ...

    def rollout_rows(self) -> list[dict[str, Any]]: ...

    def sync_runtime_findings(self, kb_id: str, findings: Sequence[Mapping[str, Any]]) -> RunOutcome: ...


# ---------------------------------------------------------------- documents


def incident_summary(doc: Mapping[str, Any]) -> dict[str, Any]:
    """The API's IncidentSummary: the §9 document without `triggers` and `last_logs`, plus `trigger_count`."""
    out = {k: v for k, v in doc.items() if k not in ("triggers", "last_logs")}
    out.setdefault("trigger_count", len(doc.get("triggers") or ()))
    return out


def event_data(update: IncidentUpdate) -> tuple[str, dict[str, Any]]:
    """SSE event type and data of one stored update (api.md "Incidents"): ids, names, kinds only.
    `during_maintenance` lets a client label planned maintenance without fetching the incident."""
    incident = update.incident
    base: dict[str, Any] = {
        "id": incident.id,
        "entity_kind": incident.entity_kind,
        "entity": incident.entity_key,
        "type": incident.type,
        "severity": incident.severity,
        "during_maintenance": incident.during_maintenance,
    }
    if update.kind in ("opened", "reopened"):
        return "incident.opened", {
            **base,
            "opened_at": incident.opened_at,
            "reopened": update.kind == "reopened",
        }
    if update.kind == "resolved":
        return "incident.resolved", {**base, "resolved_at": incident.resolved_at}
    return "incident.updated", {**base, "fields": list(update.fields)}


def entity_label(key: str) -> str:
    """`apps/Deployment/shop/web` -> `Deployment shop/web`; `cluster` -> `the cluster`."""
    return "the cluster" if key == CLUSTER else object_label(key)


_TRIGGER_TITLES: Final[Mapping[str, str]] = {
    "reason": "Signal",
    "event": "Event",
    "detection": "Detection",
    "rule": "Rule",
}


def incident_timeline(doc: Mapping[str, Any], changes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The incident's own events, ordered by (ts, kind, ref) (api.md "Incidents")."""
    label = entity_label(str((doc.get("entity") or {}).get("key") or ""))
    items: list[dict[str, Any]] = [
        {
            "ts": doc["opened_at"],
            "kind": "opened",
            "ref": doc["id"],
            "title": f"Opened: {doc['type']} incident on {label}",
        }
    ]
    if doc.get("reopened_at"):
        items.append(
            {"ts": doc["reopened_at"], "kind": "reopened", "ref": doc["id"], "title": f"Re-opened on {label}"}
        )
    if doc.get("resolved_at"):
        items.append(
            {"ts": doc["resolved_at"], "kind": "resolved", "ref": doc["id"], "title": f"Resolved on {label}"}
        )
    for trigger in doc.get("triggers") or ():
        kind = str(trigger.get("kind") or "")
        items.append(
            {
                "ts": trigger.get("ts") or doc["opened_at"],
                "kind": "trigger",
                "ref": str(trigger.get("ref") or ""),
                "title": f"{_TRIGGER_TITLES.get(kind, kind)}: {trigger.get('ref')}",
            }
        )
    for change in changes:
        items.append(
            {"ts": change["ts"], "kind": "change", "ref": change["id"], "title": change_title(change)}
        )
    return sorted(items, key=lambda i: (str(i["ts"]), i["kind"], i["ref"]))


def agent_problem_finding(problem: AgentProblem, now: str) -> dict[str, Any]:
    """The §4 finding of an agent problem (data-formats §9, "Core"): built in, not a KB entry."""
    key = f"/Node//{problem.node}"
    since = f" (silent since {problem.since})" if problem.since else ""
    return {
        "id": finding_id(AGENT_PROBLEM_KB_ID, key, None),
        "kb_id": AGENT_PROBLEM_KB_ID,
        "phase": "runtime",
        "category": "agent_problem",
        "severity": "medium",
        "confidence": None,
        "object": {"apiVersion": "v1", "kind": "Node", "namespace": None, "name": problem.node},
        "field": None,
        "evidence": {"since": problem.since, "detections": list(problem.detections)},
        "message": (
            f"The KubePulse agent on node {problem.node} stopped reporting{since} while the node is "
            "Ready. Its probes and node facts for this node are stale. This is a problem with "
            "KubePulse, not a cluster incident."
        ),
        "remediation_hint": f"Check the kubepulse-agent pod on node {problem.node} and its logs.",
        "sources": [],
        "created_at": now,
    }


# ---------------------------------------------------------------- the cache as the library needs it


class CacheLookup:
    """Object key -> reduced object from the cluster cache (thread-safe reads)."""

    def __init__(self, cache: ClusterCache) -> None:
        self.cache = cache
        self.names = {(r.group, r.kind): r.name for r in cache.resources()}

    def resource(self, key: str) -> str | None:
        parts = key.split("/", 3)
        return self.names.get((parts[0], parts[1])) if len(parts) == 4 else None

    def __call__(self, key: str) -> dict[str, Any] | None:
        name = self.resource(key)
        return self.cache.get(name, key) if name is not None else None


class _Workloads(Mapping[str, WorkloadState]):
    """Availability of Deployments, StatefulSets, ReplicaSets and DaemonSets, read on demand."""

    def __init__(self, lookup: CacheLookup) -> None:
        self.lookup = lookup

    def __getitem__(self, key: str) -> WorkloadState:
        parts = key.split("/", 3)
        if len(parts) != 4 or (parts[0], parts[1]) not in WORKLOAD_KINDS:
            raise KeyError(key)
        obj = self.lookup(key)
        state = workload_from_object(obj) if obj is not None else None
        if state is None:
            raise KeyError(key)
        return state

    def _names(self) -> list[str]:
        return [n for k in WORKLOAD_KINDS if (n := self.lookup.names.get(k)) is not None]

    def __iter__(self) -> Iterator[str]:
        for name in self._names():
            for obj in self.lookup.cache.list_objects(name):
                yield object_key(obj)

    def __len__(self) -> int:
        return sum(len(self.lookup.cache.list_objects(name)) for name in self._names())


def rollback_for(change: Mapping[str, Any], lookup: CacheLookup, *, synced: bool) -> Rollback:
    """The rollback of one change record against the object the cache holds now (never applied)."""
    key = str(change.get("object") or "")
    current = lookup(key)
    known = lookup.resource(key) is not None
    if current is None and synced and known and change.get("op") == "update":
        reason = "the object no longer exists"
        return Rollback(str(change.get("id") or ""), key, False, reason, description=f"No rollback: {reason}")
    rollback = compute_rollback(change, current=current)
    if current is None and rollback.possible:
        note = (
            "not checked against the current object: core's cache has not synced yet"
            if known
            else "not checked against the current object: core does not watch this resource"
        )
        rollback = dataclasses.replace(rollback, notes=(*rollback.notes, note))
    return rollback


def incident_detail(store: IncidentStore, cache: ClusterCache, incident_id: str) -> dict[str, Any] | None:
    """`GET /incidents/{id}` (blocking: call it off the event loop). None for an unknown id."""
    doc = store.get_incident(incident_id)
    if doc is None:
        return None
    linked = [str(c) for c in doc.get("linked_changes") or ()]
    stored = store.get_changes(linked) if linked else {}
    lookup = CacheLookup(cache)
    synced = cache.synced()
    trigger = (doc.get("cause") or {}).get("change_id")
    changes = []
    for change_id in linked:
        change = stored.get(change_id)
        if change is None:
            continue
        changes.append(
            {
                **change,
                "likely_trigger": change_id == trigger,
                "rollback": rollback_for(change, lookup, synced=synced).to_dict(),
            }
        )
    return {
        **doc,
        "changes": changes,
        "missing_changes": [c for c in linked if c not in stored],
        "timeline": incident_timeline(doc, changes),
    }


def agent_state(heartbeats: HeartbeatTracker, name: str, epoch: float) -> tuple[AgentState, str | None]:
    """A node's agent state and, when silent, since when: the last renewal plus that node's own silence
    threshold (from its Lease), plus any time in between without an API server."""
    status = heartbeats.status(name, epoch)
    if status.state == "silent" and status.silent_since is not None:
        return "silent", format_time(datetime.fromtimestamp(status.silent_since, UTC))
    return status.state, None


class AnalysisStore(Protocol):
    """The store reads `analysis_inputs` uses (`store.repo.Store`)."""

    def get_incident(self, incident_id: str) -> dict[str, Any] | None: ...

    def get_changes(self, change_ids: Sequence[str]) -> dict[str, dict[str, Any]]: ...

    def get_detection(self, detection_id: str) -> dict[str, Any] | None: ...

    def get_finding(self, finding_id: str) -> dict[str, Any] | None: ...


def analysis_inputs(
    store: AnalysisStore,
    cache: ClusterCache,
    heartbeats: HeartbeatTracker,
    kb: KnowledgeBase,
    incident_id: str,
    *,
    events: Callable[[Sequence[str], str], Sequence[Mapping[str, Any]]] | None = None,
    clock: Callable[[], float] = time.time,
) -> IncidentPackInputs | None:
    """What one incident's analysis pack needs (data-formats §9, "Incident evidence pack"), or None
    when the store no longer holds the incident. Blocking: store and cache reads only.

    `events(keys, since)` gives the stored Events (data-formats §10) about these objects active since
    then, newest first: the objects the pack's E items may name (the entity, its affected pods and,
    for node and cluster incidents, its nodes), from an hour before the incident opened."""
    doc = store.get_incident(incident_id)
    if doc is None:
        return None
    incident = Incident.from_dict(doc)
    lookup = CacheLookup(cache)
    objects: dict[str, dict[str, Any]] = {}
    pods = []
    workload: WorkloadState | None = None
    if incident.entity_kind == "workload":
        workload_obj = lookup(incident.entity_key)
        if workload_obj is not None:
            objects[incident.entity_key] = workload_obj
            workload = workload_from_object(workload_obj)
        for key in incident.affected.pod_keys:
            pod_obj = lookup(key)
            if pod_obj is None:
                continue
            objects[key] = pod_obj
            pods.append(pod_from_object(pod_obj, lookup=lookup))
        for configmap in sorted({cm for pod in pods for cm in pod.configmaps}):
            cm_obj = lookup(configmap)
            if cm_obj is not None:
                objects[configmap] = cm_obj
        namespace = incident.entity_key.split("/", 3)[2] if incident.entity_key.count("/") >= 3 else ""
        services = lookup.names.get(("", "Service"))
        for svc in cache.list_objects(services) if services else ():
            if (svc.get("metadata") or {}).get("namespace") == namespace:
                objects[object_key(svc)] = svc
    epoch = clock()
    nodes = []
    for node_obj in cache.list_objects("nodes"):
        name = (node_obj.get("metadata") or {}).get("name")
        if not isinstance(name, str) or not name:
            continue
        objects[node_key(name)] = node_obj
        state, since = agent_state(heartbeats, name, epoch)
        nodes.append(node_from_object(node_obj, agent=state, agent_since=since))
    linked = list(incident.linked_changes)
    stored = store.get_changes(linked) if linked else {}
    changes = [stored[c] for c in linked if c in stored]
    for change in changes:
        key = str(change.get("object") or "")
        current = lookup(key)
        if current is not None:
            objects.setdefault(key, current)  # a rollback is checked against the object as it is now
    refs = [t.ref for t in incident.triggers if t.kind == "detection"][-ANALYSIS_DETECTIONS:]
    detections = [detection_from_dict(d) for d in (store.get_detection(r) for r in refs) if d is not None]
    findings = [
        f
        for f in (store.get_finding(i) for i in incident.linked_findings[:ANALYSIS_FINDINGS])
        if f is not None
    ]
    event_records = []
    if events is not None:
        opened = parse_time(incident.opened_at) or datetime.fromtimestamp(epoch, UTC)
        keys = {incident.entity_key, *incident.affected.pod_keys}
        if incident.entity_kind != "workload":
            keys |= {node_key(n) for n in incident.affected.nodes}
        rows = events(sorted(keys), format_time(opened - ANALYSIS_EVENT_LOOKBACK))
        event_records = [e for e in (event_from_object(row) for row in rows) if e is not None]
    return IncidentPackInputs(
        incident=incident,
        events=event_records,
        pods=pods,
        nodes=nodes,
        changes=changes,
        detections=detections,
        objects=objects,
        workload=workload,
        findings=findings,
        kb_entries=kb.by_id(),
    )


# ---------------------------------------------------------------- the controller


def _fingerprint(doc: Mapping[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k != "last_signal_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _latest_open(incident: Incident) -> str:
    return incident.reopened_at or incident.opened_at


@dataclass
class _Pending:
    """One incident's updates kept across failed store writes (data-formats §9, "Storing").

    The document stored is the latest; the events sent are the first `opened` or `reopened` update,
    then the final state: the last update itself, or for `updated` one update naming every field
    that changed after that first open."""

    last: IncidentUpdate
    first_open: IncidentUpdate | None = None
    fields: dict[str, None] = field(default_factory=dict)  # an ordered set
    kinds: Tally[str] = field(default_factory=Tally)

    @classmethod
    def of(cls, update: IncidentUpdate) -> _Pending:
        pending = cls(update)
        pending.add(update, first=True)
        return pending

    def add(self, update: IncidentUpdate, *, first: bool = False) -> None:
        if not first:
            self.last = update
        self.kinds[update.kind] += 1
        if update.kind in ("opened", "reopened") and self.first_open is None:
            self.first_open = update
            self.fields.clear()
        elif update.kind == "updated":
            self.fields.update(dict.fromkeys(update.fields))

    @property
    def is_open(self) -> bool:
        return self.last.incident.state == "open"

    def events(self) -> list[IncidentUpdate]:
        out = [self.first_open] if self.first_open is not None else []
        last = self.last
        if last is self.first_open:
            return out
        if last.kind != "updated":
            return [*out, last]
        if self.fields:
            return [*out, IncidentUpdate("updated", last.incident, tuple(self.fields))]
        return out


def _cap_pending(pending: dict[str, _Pending]) -> dict[str, _Pending]:
    """At most `MAX_PENDING_INCIDENTS`: incidents still open go first (the next evaluation writes
    them again from the engine; only their events are lost), then the oldest kept."""
    excess = len(pending) - MAX_PENDING_INCIDENTS
    if excess <= 0:
        return pending
    gone = {i: None for i, p in pending.items() if p.is_open}  # oldest first (insertion order)
    gone = dict.fromkeys(list(gone)[:excess])
    if len(gone) < excess:
        gone.update(dict.fromkeys([i for i in pending if i not in gone][: excess - len(gone)]))
    lost_resolved = sum(1 for i in gone if not pending[i].is_open)
    log.warning(
        "incident store writes keep failing: dropped the pending updates of %d incidents (%d resolved)",
        len(gone),
        lost_resolved,
    )
    return {i: p for i, p in pending.items() if i not in gone}


class _TermEnded(Exception):
    """The leader term ended while an evaluation ran on the worker thread: store nothing more."""


@dataclass
class _Term:
    """One leader term's state. Only the worker thread touches it after it is made, except `stop`,
    which `run` sets when the term ends."""

    engine: IncidentEngine
    changes: LinkChanges
    stop: threading.Event = field(default_factory=threading.Event)
    restored: bool = False
    last_now: datetime | None = None
    written: dict[str, tuple[str, str | None]] = field(default_factory=dict)  # id -> (fingerprint, signal)
    pending: dict[str, _Pending] = field(default_factory=dict)  # incident id -> unstored updates
    agent_signature: tuple[tuple[str, str | None, tuple[str, ...]], ...] | None = None

    def check(self) -> None:
        if self.stop.is_set():
            raise _TermEnded


@dataclass(frozen=True)
class _Summary:
    open_by_type: dict[str, int]
    pending: int
    agent_problems: int
    errors: dict[str, str]


class _Failure(Exception):
    def __init__(self, stage: str, cause: BaseException, errors: dict[str, str]) -> None:
        super().__init__(stage)
        self.stage = stage
        self.cause = cause.__class__.__name__
        self.errors = {**errors, stage: self.cause}


def _zero_open_gauges() -> None:
    for incident_type in TYPES:
        INCIDENTS_OPEN.labels(type=incident_type).set(0)


class IncidentController:
    """The incident loop and its state. Built by `CoreService`; `run` is a leader task."""

    def __init__(
        self,
        settings: Settings,
        *,
        cache: ClusterCache,
        store: IncidentStore,
        heartbeats: HeartbeatTracker,
        publish: Callable[[str, Any], None],
        clock: Callable[[], float] = time.time,
        interval: float = EVALUATION_SECONDS,
        events: Callable[[str], Sequence[Mapping[str, Any]]] | None = None,
    ) -> None:
        runtime = settings.intelligence.runtime
        self.enabled = settings.incidents.enabled
        # With `agent.enabled` the heartbeat tracker is fed by the agent Lease informer, whose first
        # list the loop waits for (data-formats §9, "Core"); without it every agent is `missing`.
        self.agents = settings.agent.enabled
        self.config = IncidentConfig.from_settings(
            settings.incidents,
            investigate=runtime.thresholds.investigate,
            window_seconds=runtime.window_seconds,
        )
        self.cache = cache
        self.store = store
        self.heartbeats = heartbeats
        self.publish = publish
        self.clock = clock
        self.interval = interval
        # Events-store rows of the §9 Event reasons active since a time (data-formats §9 "Signals",
        # §10); core passes `EventStore.signal_rows`. None: no Event signals.
        self.events = events
        self._executor: ThreadPoolExecutor | None = None
        self._term = self._new_term()
        self.running = False
        self.evaluations = 0
        self.last_evaluation_at: float | None = None
        self.last_result: str | None = None
        self.consecutive_failures = 0
        self._open = 0
        self._pending = 0
        self._agent_problems = 0
        self._errors: dict[str, str] = {}
        _zero_open_gauges()

    # ------------------------------------------------------------ state for /readyz

    @property
    def failing(self) -> bool:
        return self.consecutive_failures >= PERSISTENT_FAILURES

    def report(self) -> dict[str, Any]:
        """`checks.incidents` (api.md "Incidents"): what the last evaluation left behind; read-only."""
        return {
            "enabled": self.enabled,
            "running": self.running,
            "evaluations": self.evaluations,
            "last_evaluation_at": (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.last_evaluation_at))
                if self.last_evaluation_at is not None
                else None
            ),
            "last_result": self.last_result,
            "consecutive_failures": self.consecutive_failures,
            "open": self._open,
            "pending": self._pending,
            "agent_problems": self._agent_problems,
            "errors": dict(self._errors),
        }

    # ------------------------------------------------------------ leader task

    def _new_term(self) -> _Term:
        return _Term(IncidentEngine(self.config), LinkChanges(self.config.lookback))

    def start_term(self) -> _Term:
        """A new leader term: a fresh engine, restored from the store at the first evaluation. An
        evaluation of the previous term that is still running stores nothing more."""
        self._term.stop.set()
        self._term = self._new_term()
        return self._term

    async def run(self) -> None:
        """Every `interval` seconds until cancelled (leadership lost or shutdown)."""
        if not self.enabled:
            return
        self.running = True
        term = self.start_term()
        try:
            while True:
                started = time.monotonic()
                await self.run_round()
                await asyncio.sleep(max(0.0, self.interval - (time.monotonic() - started)))
        finally:
            term.stop.set()  # a round still on the worker thread writes nothing more
            self.running = False
            _zero_open_gauges()  # this replica no longer knows what is open

    def close(self) -> None:
        """Release the worker thread (after the leader task has ended)."""
        self._term.stop.set()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kubepulse-incidents")
        return self._executor

    def _agents_listed(self) -> bool:
        """False while the agent Lease informer has neither listed nor failed (a new process)."""
        return not self.agents or self.heartbeats.listed or self.heartbeats.failure is not None

    def _agents_known(self) -> bool:
        """Can agent states be read? Not while the agent Lease informer reports a failure."""
        return not self.agents or (self.heartbeats.listed and self.heartbeats.failure is None)

    async def run_round(self) -> str:
        """One evaluation. Returns the metric's result label (`ok`, `idle` or `error`)."""
        if not self.cache.synced() or not self._agents_listed():
            return self._finish("idle", failed=False)
        term = self._term
        started = time.perf_counter()
        self.evaluations += 1
        self.last_evaluation_at = self.clock()
        loop = asyncio.get_running_loop()
        try:
            summary = await loop.run_in_executor(self._pool(), self._round, term)
        except asyncio.CancelledError:
            raise
        except _TermEnded:
            return self._finish("idle", failed=False)
        except _Failure as failure:
            self._errors = failure.errors
            INCIDENT_ERRORS.labels(stage=failure.stage).inc()
            log.warning("incident evaluation failed at %s (%s)", failure.stage, failure.cause)
            return self._finish("error", failed=True)
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
            self._errors = {"evaluate": exc.__class__.__name__}
            INCIDENT_ERRORS.labels(stage="evaluate").inc()
            log.warning("incident evaluation failed (%s)", exc.__class__.__name__)
            return self._finish("error", failed=True)
        finally:
            INCIDENT_EVALUATION_SECONDS.observe(time.perf_counter() - started)
        for incident_type in TYPES:
            INCIDENTS_OPEN.labels(type=incident_type).set(summary.open_by_type.get(incident_type, 0))
        self._open = sum(summary.open_by_type.values())
        self._pending = summary.pending
        self._agent_problems = summary.agent_problems
        self._errors = summary.errors
        return self._finish("ok", failed=False)

    def _finish(self, result: str, *, failed: bool) -> str:
        INCIDENT_EVALUATIONS.labels(result=result).inc()
        self.last_result = result
        self.consecutive_failures = self.consecutive_failures + 1 if failed else 0
        return result

    # ------------------------------------------------------------ one evaluation (worker thread)

    def _now(self, term: _Term) -> datetime:
        """The evaluation time: the clock, never before the term's previous evaluation."""
        now = datetime.fromtimestamp(self.clock(), UTC)
        if term.last_now is not None and now < term.last_now:
            now = term.last_now
        term.last_now = now
        return now

    def _round(self, term: _Term) -> _Summary:
        errors: dict[str, str] = {}
        term.check()
        now = self._now(term)
        if not term.restored:
            try:
                self._restore(term, now)
            except _TermEnded:
                raise
            except Exception as exc:  # evaluate nothing until the restore succeeds
                raise _Failure("restore", exc, errors) from exc
        agents_known = self._agents_known()
        try:
            inputs = self._inputs(term, now, errors, agents_known=agents_known)
        except Exception as exc:  # a missing input could resolve incidents wrongly: skip the round
            raise _Failure("inputs", exc, errors) from exc
        try:
            result = term.engine.evaluate(now, inputs)
        except Exception as exc:
            raise _Failure("evaluate", exc, errors) from exc
        term.check()  # the term ended meanwhile: the next leader evaluates from the store
        try:
            self._persist(term, result)
        except Exception as exc:  # the updates stay in `term.pending` and are written next time
            raise _Failure("store", exc, errors) from exc
        if agents_known:  # while agent states are unknown, agent-problem findings stay as they are
            term.check()
            self._report_agent_problems(term, result, format_time(now), errors)
        open_by_type: dict[str, int] = {}
        for incident in result.open:
            open_by_type[incident.type] = open_by_type.get(incident.type, 0) + 1
        return _Summary(open_by_type, len(result.pending), len(result.agent_problems), errors)

    def _restore(self, term: _Term, now: datetime) -> None:
        rows = self.store.incidents_for_restore(resolved_since=format_time(now - self.config.resolve_after))
        incidents: list[Incident] = []
        for row in rows:
            try:
                incidents.append(Incident.from_dict(row))
            except Exception as exc:  # noqa: BLE001 - one unreadable row must not block the others
                log.warning("incident %s could not be restored (%s)", row.get("id"), exc.__class__.__name__)
        # Two open incidents for one entity (an old leader's late write): keep the one opened or
        # re-opened most recently and store the others as resolved (data-formats §9 "Leader terms").
        newest: dict[tuple[str, str], Incident] = {}
        for incident in incidents:
            if incident.state != "open":
                continue
            ref = (incident.entity_kind, incident.entity_key)
            rank = (_latest_open(incident), incident.last_signal_at or "", incident.id)
            kept = newest.get(ref)
            if kept is None or rank > (_latest_open(kept), kept.last_signal_at or "", kept.id):
                newest[ref] = incident
        keep = {i.id for i in newest.values()}
        duplicates = [
            dataclasses.replace(i, state="resolved", resolved_at=format_time(now))
            for i in incidents
            if i.state == "open" and i.id not in keep
        ]
        if duplicates:
            term.check()
            self.store.save_incidents([i.to_dict() for i in duplicates])
            log.warning("incidents restored: %d duplicate open incidents stored as resolved", len(duplicates))
            for duplicate in duplicates:
                INCIDENT_UPDATES.labels(kind="resolved").inc()
                event_type, data = event_data(IncidentUpdate("resolved", duplicate))
                self.publish(event_type, data)
        gone = {i.id for i in duplicates}
        for incident in incidents:
            if incident.id in gone:
                continue
            try:
                term.engine.restore([incident])
            except Exception as exc:  # noqa: BLE001 - one unreadable row must not block the others
                log.warning("incident %s could not be restored (%s)", incident.id, exc.__class__.__name__)
                continue
            term.written[incident.id] = (_fingerprint(incident.to_dict()), incident.last_signal_at)
        term.restored = True
        if rows:
            log.info("incidents restored: %d", len(term.written))

    def _agent(self, name: str, epoch: float) -> tuple[AgentState, str | None]:
        return agent_state(self.heartbeats, name, epoch)

    def _rollout(self) -> ActiveRollout | None:
        watching = [
            r for r in self.store.rollout_rows() if r.get("phase") == "Watching" and not r.get("ended_at")
        ]
        if not watching:
            return None
        row = max(watching, key=lambda r: (str(r.get("started_at") or ""), str(r.get("id") or "")))
        return ActiveRollout.from_context(
            {
                "rollout_id": row["id"],
                "cohorts": row.get("cohorts") or {},
                "ended_at": None,
                "recommendation": row.get("recommendation") or row.get("action"),
            }
        )

    def _inputs(self, term: _Term, now: datetime, errors: dict[str, str], *, agents_known: bool) -> Inputs:
        lookup = CacheLookup(self.cache)
        epoch = now.timestamp()
        pods = [pod_from_object(p, lookup=lookup) for p in self.cache.list_objects("pods")]
        nodes = []
        for obj in self.cache.list_objects("nodes"):
            name = (obj.get("metadata") or {}).get("name")
            if not isinstance(name, str) or not name:
                continue
            state: AgentState = "unknown"
            since: str | None = None
            if agents_known:
                state, since = self._agent(name, epoch)
            nodes.append(node_from_object(obj, agent=state, agent_since=since))
        events = []
        if self.events is not None:
            since_events = format_time(now - self.config.open_after - timedelta(seconds=self.interval))
            events = [
                e for e in (event_from_object(row) for row in self.events(since_events)) if e is not None
            ]
        # Detections of the last windows, and late ones (data-formats §5 "Late windows") scored in
        # them: a late detection's signal is active from when it was scored but starts at its `ts`.
        window = timedelta(seconds=DETECTION_WINDOWS * self.config.window_seconds)
        detections = self.store.recent_detections(
            since_ts=format_time(now - window), min_risk=self.config.investigate, limit=MAX_DETECTION_ROWS
        )
        changes = term.changes.refresh(self.store, now, term.engine.open_times())

        def latest_change(key: str) -> dict[str, Any] | None:
            # Called by the engine when an incident opens; it does not catch errors itself.
            try:
                page = self.store.list_changes(ChangeFilter(object_key=key), limit=1)
            except Exception as exc:  # noqa: BLE001 - an unreadable latest change links nothing
                INCIDENT_ERRORS.labels(stage="latest_change").inc()
                errors["latest_change"] = exc.__class__.__name__
                log.warning("latest change could not be read (%s)", exc.__class__.__name__)
                return None
            return page.items[0] if page.items else None

        def node_changes(key: str) -> list[dict[str, Any]]:
            # Called by the engine when an incident opens on a node that may be under planned
            # maintenance (data-formats §9); an unreadable history tags nothing.
            try:
                page = self.store.list_changes(ChangeFilter(object_key=key), limit=NODE_CHANGE_ROWS)
            except Exception as exc:  # noqa: BLE001 - an unreadable node history tags nothing
                INCIDENT_ERRORS.labels(stage="node_changes").inc()
                errors["node_changes"] = exc.__class__.__name__
                log.warning("node change records could not be read (%s)", exc.__class__.__name__)
                return []
            return list(page.items)

        return Inputs(
            pods=pods,
            nodes=nodes,
            events=events,
            detections=[detection_from_dict(d) for d in detections],
            workloads=_Workloads(lookup),
            changes=changes,
            latest_change=latest_change,
            findings=self.store.open_finding_refs(),
            rollout=self._rollout(),
            node_changes=node_changes,
            last_logs=[
                entry
                for report in self.cache.list_objects(NODE_REPORTS.name)
                for entry in last_logs_from_report(report)
            ],
        )

    def _persist(self, term: _Term, result: EvaluationResult) -> None:
        """Store the updates and every open incident; then announce the stored updates."""
        pending = term.pending
        for update in result.updates:
            entry = pending.get(update.incident.id)
            if entry is None:
                pending[update.incident.id] = _Pending.of(update)
            else:
                entry.add(update)
        docs: dict[str, dict[str, Any]] = {i: p.last.incident.to_dict() for i, p in pending.items()}
        for incident in result.open:
            docs[incident.id] = incident.to_dict()
        full: list[dict[str, Any]] = []
        touch: dict[str, str] = {}
        marks: dict[str, tuple[str, str | None]] = {}
        for incident_id, doc in docs.items():
            mark = (_fingerprint(doc), doc.get("last_signal_at"))
            marks[incident_id] = mark
            previous = term.written.get(incident_id)
            if previous is None or previous[0] != mark[0]:
                full.append(doc)
            elif previous[1] != mark[1] and mark[1]:
                touch[incident_id] = str(mark[1])
        try:
            if full:
                self.store.save_incidents(full)
            if touch:
                self.store.touch_incidents(touch)
        except Exception:
            term.pending = _cap_pending(pending)
            raise
        term.pending = {}
        for incident_id, mark in marks.items():
            if docs[incident_id].get("state") == "resolved":
                term.written.pop(incident_id, None)
            else:
                term.written[incident_id] = mark
        for entry in pending.values():
            for kind, count in entry.kinds.items():
                INCIDENT_UPDATES.labels(kind=kind).inc(count)
            for update in entry.events():
                event_type, data = event_data(update)
                self.publish(event_type, data)

    def _report_agent_problems(
        self, term: _Term, result: EvaluationResult, now: str, errors: dict[str, str]
    ) -> None:
        """Agent problems as findings, rewritten only when they change (or a term starts)."""
        signature = tuple((p.node, p.since, p.detections) for p in result.agent_problems)
        if signature == term.agent_signature:
            return
        findings = [agent_problem_finding(p, now) for p in result.agent_problems]
        try:
            outcome = self.store.sync_runtime_findings(AGENT_PROBLEM_KB_ID, findings)
        except Exception as exc:  # noqa: BLE001 - retried next evaluation; incidents are unaffected
            INCIDENT_ERRORS.labels(stage="findings").inc()
            errors["findings"] = exc.__class__.__name__
            log.warning("agent problems could not be stored as findings (%s)", exc.__class__.__name__)
            return
        term.agent_signature = signature
        self._announce_findings(outcome)

    def retire_agent_problems(self) -> int:
        """Resolve the agent-problem findings an earlier run left open (with `incidents.enabled:
        false`; the leader's retention job at the start of each term). Blocking: off the loop."""
        outcome = self.store.sync_runtime_findings(AGENT_PROBLEM_KB_ID, [])
        self._announce_findings(outcome)
        return len(outcome.resolved)

    def _announce_findings(self, outcome: RunOutcome) -> None:
        for finding in [*outcome.created, *outcome.reopened]:
            self.publish(
                "finding.created",
                {
                    "id": finding["id"],
                    "kb_id": finding["kb_id"],
                    "severity": finding["severity"],
                    "object": finding["object"],
                    "assessment_id": None,
                },
            )
        for finding in outcome.resolved:
            self.publish(
                "finding.resolved", {"id": finding["id"], "kb_id": finding["kb_id"], "assessment_id": None}
            )

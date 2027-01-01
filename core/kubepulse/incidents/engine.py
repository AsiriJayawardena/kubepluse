"""Incident lifecycle (data-formats §9, "Grouping" and "Lifecycle"): a deterministic state machine.

Core's incident controller calls `IncidentEngine.evaluate(now, inputs)` every 15 s on the leader,
in a worker thread (it is CPU only). The evaluation time is an input, never read from a clock, so
the same sequence of calls gives the same incidents, ids and updates.

Per evaluation:

1. **Intake.** Pods, nodes, Events and detections become observations (`signals.py`), each assigned
   to one entity: a workload, a node or `cluster`. Pods on a node that is not ready roll up to that
   node; probe detections join a down node, or become a cluster `network` signal when they come
   from two or more nodes; a node detection whose top signal is a pod-churn feature (restarts, OOM
   kills) joins the one workload of the failing pods on that node, when it has any; an agent silent
   on a `Ready` node is an agent problem, never a signal.
2. **Timing.** Each (family, object, container or stream) is a track with the time its signal
   started. A track that disappears and returns within `openAfterSeconds` keeps its start. While no
   incident is open, a track gone for longer takes what it showed with it (type, triggers, start):
   the start-up of a healthy version is no part of the next version's failure.
3. **Lifecycle.** An entity opens an incident when a signal that is not rolled up has held for
   `openAfterSeconds`, or a detection reaches `investigate`, and a rule row with a type matches.
   An open incident merges new signals, links changes and findings, keeps its peak severity, and
   resolves after `resolveAfterMinutes` without an active signal. It re-opens (same id) when the
   entity would open again within `resolveAfterMinutes` of resolving.
4. **Planned maintenance.** An incident whose signals started while its nodes were cordoned with a
   human-operated tool (`humanManagers`; or by anyone while in the watched rollout), on nodes that
   showed no problem before the cordon, opens as usual, tagged with `maintenance`, its severity one
   level lower until `openAfterSeconds` after the maintenance ended (or earlier: it spread beyond
   the maintenance's nodes, `maxAgeHours`, the rollout recommends pause or investigate), and its
   likely cause marked. Never suppressed (§9 Lifecycle, "Planned maintenance").

`restore` takes stored incidents back after a leader change.
"""

from __future__ import annotations

import dataclasses
import fnmatch
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, cast

from kubepulse.incidents.links import (
    ChangeView,
    ends_cordon,
    is_cordon,
    link,
    linked_findings,
    trigger_change,
    trigger_cutoff,
    view,
    views,
)
from kubepulse.incidents.logs import merge_last_logs
from kubepulse.incidents.model import (
    CLUSTER,
    MAX_LINKED_CHANGES,
    MAX_POD_KEYS,
    MAX_TRIGGERS,
    SEVERITIES,
    Affected,
    AgentProblem,
    Cause,
    EntityKind,
    Incident,
    IncidentType,
    IncidentUpdate,
    LastLog,
    Maintenance,
    Severity,
    Trigger,
    TriggerKind,
    UpdateKind,
    format_time,
    incident_id,
    key_kind,
    node_key,
    node_name,
    parse_time,
    require_time,
)
from kubepulse.incidents.rules import (
    AGENT_PROBLEM_SIGNALS,
    PRESSURE_CONDITIONS,
    RULES_BY_ID,
    CauseRule,
    DetectionFacts,
    SignalFacts,
    better,
    classify,
    describe,
    event_signal,
)
from kubepulse.incidents.signals import (
    OOM_KILLS_FEATURE,
    ActiveRollout,
    DetectionRecord,
    EventRecord,
    NodeState,
    Observation,
    PodState,
    WorkloadState,
    churn_detection,
    detection_observation,
    detection_probes,
    event_observation,
    node_observations,
    only_agent_signals,
    oom_evidence,
    pod_observations,
    probe_detection,
    restart_evidence,
)

EntityRef = tuple[EntityKind, str]
DETECTION_ACTIVE_WINDOWS: Final = 2
MAINTENANCE_NOTE: Final = " (during planned maintenance on {node})"  # ends a tagged likely cause
_NOT_READY: Final = ("False", "Unknown")
_DONE_PHASES: Final = ("Succeeded", "Failed")


# `incidents.maintenance` defaults (config.md; the same as service/settings.py, which a test holds).
HUMAN_MANAGERS: Final = ("kubectl*", "k9s", "Lens", "OpenLens", "kubernetes-dashboard")
MAINTENANCE_MAX_AGE_HOURS: Final = 24
# A first crash restarts at once and shows no signal, so a log may be a little older than the incident.
LOG_LOOKBACK: Final = timedelta(minutes=10)
_LIFTING_ACTIONS: Final = ("pause", "investigate")


@dataclass(frozen=True)
class IncidentConfig:
    """`incidents` (config.md) plus the runtime settings the rules need."""

    open_after_seconds: int = 120
    resolve_after_minutes: int = 10
    change_lookback_minutes: int = 30
    investigate: float = 0.6  # intelligence.runtime.thresholds.investigate
    window_seconds: int = 60  # intelligence.runtime.windowSeconds
    human_managers: tuple[str, ...] = HUMAN_MANAGERS  # incidents.maintenance.humanManagers
    maintenance_max_age_hours: int = MAINTENANCE_MAX_AGE_HOURS  # incidents.maintenance.maxAgeHours

    @classmethod
    def from_settings(
        cls, incidents: Any, *, investigate: float = 0.6, window_seconds: int = 60
    ) -> IncidentConfig:
        """From core's `IncidentsConfig` (or anything with the same attribute names; `maintenance`
        is optional)."""
        maintenance = getattr(incidents, "maintenance", None)
        return cls(
            open_after_seconds=int(incidents.open_after_seconds),
            resolve_after_minutes=int(incidents.resolve_after_minutes),
            change_lookback_minutes=int(incidents.change_lookback_minutes),
            investigate=float(investigate),
            window_seconds=int(window_seconds),
            human_managers=tuple(getattr(maintenance, "human_managers", HUMAN_MANAGERS)),
            maintenance_max_age_hours=int(getattr(maintenance, "max_age_hours", MAINTENANCE_MAX_AGE_HOURS)),
        )

    @property
    def maintenance_max_age(self) -> timedelta:
        return timedelta(hours=self.maintenance_max_age_hours)

    def human_manager(self, manager: str | None) -> bool:
        """Is `manager` a human-operated tool (`humanManagers`: globs, case-insensitive, whole name)?"""
        if not manager:
            return False
        name = manager.casefold()
        return any(fnmatch.fnmatchcase(name, pattern.casefold()) for pattern in self.human_managers)

    @property
    def open_after(self) -> timedelta:
        return timedelta(seconds=self.open_after_seconds)

    @property
    def resolve_after(self) -> timedelta:
        return timedelta(minutes=self.resolve_after_minutes)

    @property
    def lookback(self) -> timedelta:
        return timedelta(minutes=self.change_lookback_minutes)

    @property
    def detection_active(self) -> timedelta:
        return timedelta(seconds=DETECTION_ACTIVE_WINDOWS * self.window_seconds)


@dataclass(frozen=True)
class Inputs:
    """One evaluation's inputs. Every field is optional; missing sources give no signals.

    - `events`: Events whose last occurrence is recent (at least the last `openAfterSeconds`).
    - `detections`: detections of the last two windows (any risk; the engine applies `investigate`).
    - `workloads`: availability by workload key, for severity (a lazy mapping is fine).
    - `changes`: change records (`ChangeRecord`, §8 documents or `ChangeView`s) whose `ts` falls
      within `changeLookbackMinutes` before an open time of an incident the engine holds
      (`open_times`), or since `changeLookbackMinutes` before `now`; extra records are filtered out.
    - `latest_change(object_key)`: the newest change record of an object of any age, or None. Called
      only when an incident opens or re-opens.
    - `node_changes(node_key)`: the newest change records of one Node of any age (newest first; core
      reads at most 100), for planned maintenance. Called only when an incident opens or re-opens,
      for a node of it that is cordoned now or has a cordon or uncordon record in `changes`.
    - `findings`: open findings (§4 documents or store rows with `id` and `object`).
    - `rollout`: the RolloutMonitor core is watching, while it runs.
    - `last_logs`: what containers logged last before a restart, from the NodeReports. Evidence for
      people and for the model: no rule reads it.
    """

    pods: Sequence[PodState] = ()
    nodes: Sequence[NodeState] = ()
    events: Sequence[EventRecord] = ()
    detections: Sequence[DetectionRecord] = ()
    workloads: Mapping[str, WorkloadState] = field(default_factory=dict)
    changes: Sequence[Any] = ()
    latest_change: Callable[[str], Any] | None = None
    findings: Sequence[Mapping[str, Any]] = ()
    rollout: ActiveRollout | None = None
    node_changes: Callable[[str], Sequence[Any]] | None = None
    last_logs: Sequence[LastLog] = ()


@dataclass(frozen=True)
class EvaluationResult:
    """What one evaluation changed (`updates`, in entity-key order) and where things stand."""

    now: str
    updates: tuple[IncidentUpdate, ...]
    open: tuple[Incident, ...]
    agent_problems: tuple[AgentProblem, ...]
    pending: tuple[str, ...]  # entity keys with signals that have not opened an incident yet


# ---------------------------------------------------------------- internal state


@dataclass
class _Track:
    first: Observation
    latest: Observation
    since: datetime
    last_seen: datetime
    # What it showed before an incident opened, one entry per (signal, ref, message): the latest
    # observation, its earliest start, and whether it is a trigger (`IncidentEngine._forget_ended`).
    shown: dict[tuple[str, str, str], tuple[Observation, datetime, bool]] = field(default_factory=dict)


@dataclass
class _Live:
    """One incident's mutable state; `freeze` gives the §9 view."""

    id: str
    entity_kind: EntityKind
    entity_key: str
    opened_at: datetime
    rule: CauseRule
    severity: Severity
    likely_cause: str
    state: str = "open"
    change_id: str | None = None
    resolved_at: datetime | None = None
    reopened_at: datetime | None = None
    last_signal_at: datetime | None = None
    triggers: dict[tuple[str, str], Trigger] = field(default_factory=dict)
    linked: dict[str, ChangeView] = field(default_factory=dict)
    restored_links: list[str] = field(default_factory=list)
    findings: set[str] = field(default_factory=set)
    analyses: list[str] = field(default_factory=list)
    pods: set[str] = field(default_factory=set)
    restored_pod_count: int = 0
    nodes: set[str] = field(default_factory=set)
    workloads: set[str] = field(default_factory=set)
    configmaps: set[str] = field(default_factory=set)
    during_rollout: str | None = None
    maintenance: Maintenance | None = None
    last_logs: tuple[LastLog, ...] = ()
    frozen: Incident | None = None

    @property
    def open_times(self) -> list[datetime]:
        return [self.opened_at] + ([self.reopened_at] if self.reopened_at is not None else [])

    def linked_ids(self) -> list[str]:
        ordered = sorted(self.linked.values(), key=lambda v: (-v.ts.timestamp(), v.id))
        ids = [v.id for v in ordered]
        ids += [i for i in self.restored_links if i not in self.linked]
        return ids[:MAX_LINKED_CHANGES]

    def freeze(self) -> Incident:
        pods = sorted(self.pods)
        rule_type: IncidentType = self.rule.type or "unknown"
        return Incident(
            id=self.id,
            entity_kind=self.entity_kind,
            entity_key=self.entity_key,
            state="resolved" if self.state == "resolved" else "open",
            opened_at=format_time(self.opened_at),
            type=rule_type,
            severity=self.severity,
            likely_cause=self.likely_cause,
            cause=Cause(
                self.rule.id,
                self.change_id,
                self.rule.confidence_with_change if self.change_id else self.rule.confidence,
            ),
            resolved_at=format_time(self.resolved_at) if self.resolved_at else None,
            reopened_at=format_time(self.reopened_at) if self.reopened_at else None,
            last_signal_at=format_time(self.last_signal_at) if self.last_signal_at else None,
            affected=Affected(
                pods=max(len(pods), self.restored_pod_count),
                nodes=tuple(sorted(self.nodes)),
                pod_keys=tuple(pods[:MAX_POD_KEYS]),
                workloads=tuple(sorted(self.workloads)),
            ),
            during_rollout=self.during_rollout,
            triggers=tuple(sorted(self.triggers.values(), key=lambda t: (t.ts, t.kind, t.ref))),
            linked_changes=tuple(self.linked_ids()),
            linked_findings=tuple(sorted(self.findings)),
            analyses=tuple(self.analyses),
            maintenance=self.maintenance,
            last_logs=self.last_logs,
        )

    @classmethod
    def thaw(cls, incident: Incident) -> _Live:
        """Back from a stored incident (`IncidentEngine.restore`)."""
        rule = RULES_BY_ID.get(incident.cause.rule)
        if rule is None or rule.type is None:
            rule = next(r for r in RULES_BY_ID.values() if r.type == incident.type)
        opened_at = require_time(incident.opened_at, "opened_at")
        live = cls(
            id=incident.id,
            entity_kind=incident.entity_kind,
            entity_key=incident.entity_key,
            opened_at=opened_at,
            rule=rule,
            severity=incident.severity,
            likely_cause=incident.likely_cause,
            state=incident.state,
            change_id=incident.cause.change_id,
            resolved_at=parse_time(incident.resolved_at),
            reopened_at=parse_time(incident.reopened_at),
            last_signal_at=parse_time(incident.last_signal_at) or opened_at,
            triggers={(t.kind, t.ref): t for t in incident.triggers},
            restored_links=list(incident.linked_changes),
            findings=set(incident.linked_findings),
            analyses=list(incident.analyses),
            pods=set(incident.affected.pod_keys),
            restored_pod_count=incident.affected.pods,
            nodes=set(incident.affected.nodes),
            workloads=set(incident.affected.workloads),
            during_rollout=incident.during_rollout,
            maintenance=incident.maintenance,
            last_logs=incident.last_logs,
        )
        live.frozen = incident
        return live


@dataclass
class _Entity:
    kind: EntityKind
    key: str
    tracks: dict[tuple[str, str, str], _Track] = field(default_factory=dict)
    seen: dict[str, SignalFacts] = field(default_factory=dict)  # own signals since the first one
    refs: dict[tuple[str, str], datetime] = field(default_factory=dict)  # trigger (kind, ref) -> start
    starts: dict[str, datetime] = field(default_factory=dict)  # own signal name -> its earliest start
    agent_silent_seen: bool = False
    incident: _Live | None = None

    def note_start(self, signal: str, start: datetime) -> None:
        known = self.starts.get(signal)
        if known is None or start < known:
            self.starts[signal] = start


def _reason_signal(ref: str) -> str | None:
    """The signal a `reason` trigger ref names (data-formats §9 `triggers`), or None:
    `<pod>#<container>:<Reason>`, `<pod>#PodScheduled=Unschedulable`, `<pod>#Ready=False` or
    `<node>#<Condition>=<Status>`."""
    subject, _, detail = ref.rpartition("#")
    if not subject or not detail:
        return None
    kind = key_kind(subject)
    if detail == "PodScheduled=Unschedulable":
        return "Unschedulable"
    if kind == ("", "Pod") and detail == "Ready=False":
        return "PodNotReady"
    if kind == ("", "Node"):
        condition, _, status = detail.partition("=")
        if condition == "Ready" and status in _NOT_READY:
            return f"NodeReady{status}"
        return condition if condition in PRESSURE_CONDITIONS and status == "True" else None
    container, _, reason = detail.rpartition(":")
    if not container or not reason:
        return None
    return "ContainerNotReady" if reason == "NotReady" else reason


@dataclass
class _Intake:
    groups: dict[EntityRef, list[Observation]] = field(default_factory=dict)
    agent_problems: dict[str, list[str]] = field(default_factory=dict)  # node -> detection ids
    node_pods: dict[str, set[str]] = field(default_factory=dict)  # not-ready node -> its pods
    nodes: dict[str, NodeState] = field(default_factory=dict)
    pods: dict[str, PodState] = field(default_factory=dict)

    def add(self, ref: EntityRef, observation: Observation) -> None:
        self.groups.setdefault(ref, []).append(observation)


def _severity_index(severity: str) -> int:
    return SEVERITIES.index(severity)


def _peak(a: Severity, b: Severity) -> Severity:
    return a if _severity_index(a) >= _severity_index(b) else b


def _lower(severity: Severity) -> Severity:
    """One level lower (§9 "Planned maintenance"): critical -> high -> medium -> low; low stays."""
    return SEVERITIES[max(0, _severity_index(severity) - 1)]


def _newest_first(records: Iterable[ChangeView]) -> list[ChangeView]:
    return sorted(records, key=lambda v: (-v.ts.timestamp(), v.id))


def _failing_before(state: NodeState | None, when: datetime) -> bool:
    """Did the node already show a problem at `when` (§9 "Planned maintenance", Refused)? Its `Ready`
    condition not `True`, or any other condition `True` (pressure, `NetworkUnavailable`,
    node-problem-detector conditions), since a `lastTransitionTime` at or before `when` (a failing
    condition without one counts); or its agent silent since then. Only the current conditions are
    known: a problem that came and went before the cordon leaves no trace."""
    if state is None:
        return False
    if state.agent == "silent":
        silent_since = parse_time(state.agent_since)
        if silent_since is None or silent_since <= when:
            return True
    for condition in state.conditions:
        failing = condition.status != "True" if condition.type == "Ready" else condition.status == "True"
        if not failing:
            continue
        since = parse_time(condition.since)
        if since is None or since <= when:
            return True
    return False


# ---------------------------------------------------------------- the engine


class IncidentEngine:
    """The incident state machine. Not thread-safe: one caller (the leader's controller) at a time."""

    def __init__(self, config: IncidentConfig | None = None) -> None:
        self.config = config or IncidentConfig()
        self._entities: dict[EntityRef, _Entity] = {}
        self._resolved: dict[EntityRef, _Live] = {}
        self._previous: datetime | None = None

    # ------------------------------------------------------------ public

    def restore(self, incidents: Iterable[Incident | Mapping[str, Any]]) -> None:
        """Take back stored incidents after a leader change or restart: the open ones, and those
        resolved within the re-open window. Call before the first `evaluate`."""
        for item in incidents:
            incident = item if isinstance(item, Incident) else Incident.from_dict(item)
            live = _Live.thaw(incident)
            ref: EntityRef = (incident.entity_kind, incident.entity_key)
            if incident.state == "open":
                entity = self._entities.setdefault(ref, _Entity(incident.entity_kind, incident.entity_key))
                entity.incident = live
                # The signal starts behind the likely trigger's time rule (§9): a container's waiting
                # reason has no start of its own, so without these the restore time would be its start.
                for trigger in incident.triggers:
                    signal = _reason_signal(trigger.ref) if trigger.kind == "reason" else None
                    started = parse_time(trigger.ts)
                    if signal is not None and started is not None:
                        entity.note_start(signal, started)
            else:
                prior = self._resolved.get(ref)
                if prior is None or (prior.resolved_at or prior.opened_at) < (
                    live.resolved_at or live.opened_at
                ):
                    self._resolved[ref] = live

    def incidents(self) -> list[Incident]:
        """Every incident the engine holds: open ones, then those resolved within the re-open window."""
        live = [e.incident for e in self._entities.values() if e.incident is not None]
        live += list(self._resolved.values())
        return sorted((i.freeze() for i in live), key=lambda i: (i.state != "open", i.opened_at, i.id))

    def get(self, incident_id: str) -> Incident | None:
        return next((i for i in self.incidents() if i.id == incident_id), None)

    def open_times(self) -> list[datetime]:
        """Every open and re-open time of the incidents the engine holds (open, and resolved within
        the re-open window): linking reads changes within `lookback` before each (`Inputs.changes`)."""
        held = [e.incident for e in self._entities.values() if e.incident is not None]
        held += list(self._resolved.values())
        return [t for live in held for t in live.open_times]

    def note_analysis(self, incident_id: str, analysis_id: str) -> Incident | None:
        """Record an analysis id on an incident the engine holds; returns the incident."""
        for live in [e.incident for e in self._entities.values()] + list(self._resolved.values()):
            if live is not None and live.id == incident_id:
                if analysis_id not in live.analyses:
                    live.analyses.append(analysis_id)
                live.frozen = live.freeze()
                return live.frozen
        return None

    def evaluate(self, now: datetime | str, inputs: Inputs) -> EvaluationResult:
        """One evaluation at `now` (data-formats §9, Lifecycle)."""
        at = require_time(now, "now")
        if self._previous is not None and at < self._previous:
            raise ValueError("evaluation time went backwards")
        intake = self._intake(at, inputs)
        change_views: list[ChangeView] | None = None

        def changes() -> list[ChangeView]:
            nonlocal change_views
            if change_views is None:
                change_views = views(inputs.changes)
            return change_views

        updates: list[IncidentUpdate] = []
        for ref in sorted(set(intake.groups) | set(self._entities)):
            update = self._step(ref, at, intake, inputs, changes)
            if update is not None:
                updates.append(update)
        cutoff = at - self.config.resolve_after
        for ref in [r for r, live in self._resolved.items() if (live.resolved_at or at) < cutoff]:
            del self._resolved[ref]
        self._previous = at
        open_incidents = tuple(
            e.incident.freeze() for _, e in sorted(self._entities.items()) if e.incident is not None
        )
        pending = tuple(
            ref[1]
            for ref, e in sorted(self._entities.items())
            if e.incident is None and any(t.last_seen == at for t in e.tracks.values())
        )
        problems = tuple(
            AgentProblem(
                node=name,
                since=intake.nodes[name].agent_since if name in intake.nodes else None,
                detections=tuple(sorted(set(ids))),
            )
            for name, ids in sorted(intake.agent_problems.items())
        )
        return EvaluationResult(format_time(at), tuple(updates), open_incidents, problems, pending)

    # ------------------------------------------------------------ intake

    def _intake(self, now: datetime, inputs: Inputs) -> _Intake:
        config = self.config
        intake = _Intake()
        intake.nodes = {n.name: n for n in sorted(inputs.nodes, key=lambda n: n.name)}
        intake.pods = {p.key: p for p in sorted(inputs.pods, key=lambda p: p.key)}
        down = sorted(name for name, n in intake.nodes.items() if n.ready in _NOT_READY)
        down_set = set(down)

        def pod_target(pod: PodState) -> tuple[EntityRef, bool] | None:
            if pod.node is not None and pod.node in down_set:
                return ("node", node_key(pod.node)), True
            if pod.deleting or pod.phase in _DONE_PHASES:
                return None
            return ("workload", pod.workload), False

        for pod in intake.pods.values():
            if pod.node in down_set and pod.phase not in _DONE_PHASES:
                intake.node_pods.setdefault(str(pod.node), set()).add(pod.key)
            target = pod_target(pod)
            if target is None:
                continue
            for observation in pod_observations(pod, now, open_after=config.open_after):
                intake.add(target[0], dataclasses.replace(observation, rolled_up=target[1]))

        for node in intake.nodes.values():
            for observation in node_observations(node):
                if observation.signal in AGENT_PROBLEM_SIGNALS:
                    intake.agent_problems.setdefault(node.name, [])
                    continue
                intake.add(("node", node.key), observation)

        for event in sorted(inputs.events, key=lambda e: (e.last_seen, e.ref)):
            signal = event_signal(event.reason, event.message)
            if signal is None:
                continue
            if key_kind(event.regarding) == ("", "Pod"):
                regarding_pod = intake.pods.get(event.regarding)
                target = pod_target(regarding_pod) if regarding_pod is not None else None
                if target is None:
                    continue
                event_obs = event_observation(event, signal, now, hold=config.open_after, pod=regarding_pod)
                if event_obs is not None:
                    intake.add(target[0], dataclasses.replace(event_obs, rolled_up=target[1]))
            elif key_kind(event.regarding) == ("", "Node"):
                name = node_name(event.regarding)
                if name not in intake.nodes:
                    continue
                event_obs = event_observation(event, signal, now, hold=config.open_after)
                if event_obs is not None:
                    intake.add(("node", event.regarding), dataclasses.replace(event_obs, node=name))

        probes: list[Observation] = []
        failing: dict[str, dict[str, set[str]]] | None = None  # built at the first churn detection
        for detection in sorted(inputs.detections, key=lambda d: (d.ts, d.id)):
            det_obs = detection_observation(
                detection, now, threshold=config.investigate, active=config.detection_active
            )
            if det_obs is None or detection.entity_kind not in ("node", "workload", "cluster"):
                continue
            det_node = intake.nodes.get(detection.entity) if detection.entity_kind == "node" else None
            if det_node is not None and det_node.ready == "True" and only_agent_signals(detection):
                intake.agent_problems.setdefault(det_node.name, []).append(detection.id)
                continue
            if probe_detection(detection):
                probes.append(det_obs)
                continue
            if churn_detection(detection) and detection.entity not in down_set:
                if failing is None:  # every pod and Event observation is in `intake` by now
                    failing = self._failing_workloads(intake)
                joins = self._churn_target(detection, det_obs, failing.get(detection.entity, {}), intake)
                if joins is not None:
                    intake.add(("workload", joins), det_obs)
                    continue
            intake.add((cast(EntityKind, detection.entity_kind), det_obs.subject), det_obs)
        self._group_probes(intake, probes, down)
        return intake

    def _failing_workloads(self, intake: _Intake) -> dict[str, dict[str, set[str]]]:
        """Node name -> workload key -> its failing pods bound to that node (§9 Grouping, pod-churn
        detections): pods with a restart signal in this evaluation (`restart_evidence`, from their
        status or Events), plus the pods of each open workload incident that are bound to a node now.
        Pods that are being deleted or are done count for neither; pods on a node that is not ready
        roll up to it and are never here."""
        out: dict[str, dict[str, set[str]]] = {}

        def add(pod: PodState | None, workload: str) -> None:
            if pod is None or pod.node is None or pod.deleting or pod.phase in _DONE_PHASES:
                return
            out.setdefault(pod.node, {}).setdefault(workload, set()).add(pod.key)

        for (kind, key), observations in intake.groups.items():
            if kind != "workload":
                continue
            for observation in observations:
                pod = intake.pods.get(observation.pod) if observation.pod else None
                if (
                    not observation.rolled_up
                    and pod is not None
                    and restart_evidence(observation.signal, pod)
                ):
                    add(pod, key)
        for (kind, key), entity in self._entities.items():
            if kind == "workload" and entity.incident is not None:
                for pod_key in entity.incident.pods:
                    add(intake.pods.get(pod_key), key)
        return out

    def _churn_target(
        self,
        detection: DetectionRecord,
        observation: Observation,
        failing: Mapping[str, set[str]],
        intake: _Intake,
    ) -> str | None:
        """The one workload a node's pod-churn detection joins, or None (it stays on the node): the
        workload this detection episode already joined; then, for `oom_kills_rate`, one whose failing
        pods there were OOM-killed; then the most failing pods on the node; then the lower key."""
        if not failing:
            return None
        oom = detection.top_feature == OOM_KILLS_FEATURE

        def rank(workload: str) -> tuple[bool, bool, int, str]:
            entity = self._entities.get(("workload", workload))
            joined = entity is not None and observation.ident in entity.tracks
            pods = failing[workload]
            killed = oom and any(oom_evidence(intake.pods[k]) for k in pods if k in intake.pods)
            return (not joined, not killed, -len(pods), workload)

        return min(failing, key=rank)

    def _group_probes(self, intake: _Intake, probes: list[Observation], down: list[str]) -> None:
        """Probe detections: join a down node, or become a cluster network signal (§9 Grouping)."""
        if not probes:
            return
        if down:
            for observation in probes:
                intake.add(("node", node_key(down[0])), dataclasses.replace(observation, rolled_up=True))
            return
        detections = [o.detection for o in probes if o.detection is not None]
        nodes = sorted({d.entity for d in detections if d.entity_kind == "node"})
        cluster = self._entities.get(("cluster", CLUSTER))
        network_open = (
            cluster is not None
            and cluster.incident is not None
            and cluster.incident.state == "open"
            and cluster.incident.rule.change == "network"
        )
        if not network_open and not any(d.entity_kind == "cluster" for d in detections) and len(nodes) < 2:
            for observation in probes:
                kind = cast(
                    EntityKind, observation.detection.entity_kind if observation.detection else "cluster"
                )
                detection = observation.detection
                if kind != "node" or detection is None:
                    intake.add((kind, observation.subject), observation)
                    continue
                # One node alone: hold `openAfterSeconds` (from the detection's ts) before it opens, as a
                # node network signal; a second node or the cluster incident takes it over meanwhile.
                intake.add(("node", observation.subject), dataclasses.replace(observation, hold=True))
                intake.add(
                    ("node", observation.subject),
                    Observation(
                        kind="rule",
                        signal="NetworkProbeDrop",
                        subject=observation.subject,
                        ref=f"network:{detection.entity}",
                        since=observation.since,
                        node=detection.entity,
                        stream=detection.entity,
                        probes=detection_probes(detection),
                    ),
                )
            return
        for observation in probes:
            intake.add(("cluster", CLUSTER), observation)
            detection = observation.detection
            reporting = (
                detection.entity if detection is not None and detection.entity_kind == "node" else None
            )
            intake.add(
                ("cluster", CLUSTER),
                Observation(
                    kind="rule",
                    signal="NetworkProbeDrop",
                    subject=CLUSTER,
                    ref="network:cluster",
                    since=observation.since,
                    node=reporting,
                    stream=reporting or CLUSTER,
                    probes=detection_probes(detection) if detection is not None else (),
                ),
            )

    # ------------------------------------------------------------ one entity

    def _track(self, entity: _Entity, observations: list[Observation], now: datetime) -> None:
        """Time the entity's signals: one track per (family, object, container or stream).

        Every observation is remembered (facts for the rules) and gives a trigger the first time its
        ref is seen; a detection gives one per episode (a new track), not one per window. A track
        starts at the earliest start among its observations, and a new episode's detection trigger is
        that earliest one: late windows (§5 "Late windows") arrive together, in no time order. Until an
        incident opens, what an ended track showed is forgotten (§9 "Ended signals").
        """
        gap = self.config.open_after

        def start_of(observation: Observation) -> datetime:
            since = observation.since
            return since if since is not None and since <= now else now

        current: dict[tuple[str, str, str], Observation] = {}
        first: dict[tuple[str, str, str], Observation] = {}  # the earliest start per track
        for observation in sorted(observations, key=lambda o: (o.ident, o.signal, o.ref)):
            current.setdefault(observation.ident, observation)
            earliest = first.get(observation.ident)
            if earliest is None or start_of(observation) < start_of(earliest):
                first[observation.ident] = observation
        fresh = {
            ident
            for ident in current
            if (known := entity.tracks.get(ident)) is None or now - known.last_seen > gap
        }
        pending = entity.incident is None
        ended = any(ident in entity.tracks for ident in fresh)
        for observation in sorted(observations, key=lambda o: (o.ident, o.signal, o.ref)):
            ident = observation.ident
            start = start_of(observation)
            new_track = ident in fresh
            if observation is current[ident]:
                since = start_of(first[ident])
                track = entity.tracks.get(ident)
                if track is None or new_track:
                    entity.tracks[ident] = _Track(observation, observation, since, now)
                else:
                    track.latest = observation
                    track.last_seen = now
                    track.since = min(track.since, since)
            # A detection: one trigger per episode, the earliest of the new track's detections.
            trigger = (new_track and observation is first[ident]) if observation.kind == "detection" else True
            self._note(entity, observation, start, trigger)
            if pending:
                shown = entity.tracks[ident].shown
                key = (observation.signal, observation.ref, observation.message)
                if (before := shown.get(key)) is not None:
                    shown[key] = (observation, min(start, before[1]), before[2])
                elif len(shown) < SignalFacts.LIMIT:
                    shown[key] = (observation, start, trigger)
        for ident in [i for i, t in entity.tracks.items() if now - t.last_seen > gap]:
            del entity.tracks[ident]
            ended = True
        if pending and ended:
            self._forget_ended(entity)

    def _forget_ended(self, entity: _Entity) -> None:
        """Rebuild what a pending entity remembers from the tracks it still has (§9 "Ended signals")."""
        entity.seen, entity.refs, entity.starts, entity.agent_silent_seen = {}, {}, {}, False
        for track in entity.tracks.values():
            for observation, start, trigger in track.shown.values():
                self._note(entity, observation, start, trigger)

    def _note(self, entity: _Entity, observation: Observation, start: datetime, trigger: bool) -> None:
        if not observation.rolled_up:
            self._remember(entity, observation)
            entity.note_start(observation.signal, start)
        if trigger and len(entity.refs) < 2 * MAX_TRIGGERS:
            entity.refs.setdefault((observation.kind, observation.ref), start)

    @staticmethod
    def _remember(entity: _Entity, observation: Observation) -> None:
        if observation.signal == "AgentSilent":
            entity.agent_silent_seen = True
        detection = observation.detection
        facts = entity.seen.setdefault(observation.signal, SignalFacts())
        facts.add(
            message=observation.message,
            image=observation.image,
            container=observation.container,
            exit_code=observation.exit_code,
            node=observation.node,
            probes=observation.probes,
            detection=DetectionFacts(
                id=detection.id,
                ts=detection.ts,
                detector=detection.detector,
                entity=detection.entity,
                risk=detection.risk,
                signals=tuple((s.feature, s.delta) for s in detection.signals if s.feature != "agent_silent"),
            )
            if detection is not None
            else None,
        )

    def _classify(self, entity: _Entity, intake: _Intake) -> CauseRule | None:
        agent: str | None = None
        if entity.kind == "node":
            node = intake.nodes.get(node_name(entity.key) or "")
            agent = "silent" if entity.agent_silent_seen else (node.agent if node is not None else "missing")
        seen = {signal: facts.messages or [""] for signal, facts in entity.seen.items()}
        return classify(seen, agent=agent)

    def _should_open(self, entity: _Entity, now: datetime) -> bool:
        for track in entity.tracks.values():
            if track.last_seen != now or track.latest.rolled_up:
                continue
            at_once = track.latest.kind == "detection" and not track.latest.hold
            if at_once or now - track.since >= self.config.open_after:
                return True
        return False

    def _step(
        self,
        ref: EntityRef,
        now: datetime,
        intake: _Intake,
        inputs: Inputs,
        changes: Callable[[], list[ChangeView]],
    ) -> IncidentUpdate | None:
        entity = self._entities.get(ref) or _Entity(ref[0], ref[1])
        self._entities[ref] = entity
        self._track(entity, intake.groups.get(ref, []), now)
        active = any(t.last_seen == now for t in entity.tracks.values())
        live = entity.incident

        if live is None:
            rule = self._classify(entity, intake)
            if not (active and rule is not None and rule.type is not None and self._should_open(entity, now)):
                if not entity.tracks:
                    del self._entities[ref]
                return None
            prior = self._resolved.pop(ref, None)
            kind: UpdateKind
            if (
                prior is not None
                and prior.resolved_at is not None
                and now - prior.resolved_at <= self.config.resolve_after
            ):
                live = prior
                live.state, live.resolved_at, live.reopened_at = "open", None, now
                live.rule = better(live.rule, rule) or rule
                kind = "reopened"
            else:
                opened = format_time(now)
                live = _Live(
                    id=incident_id(ref[0], ref[1], opened),
                    entity_kind=ref[0],
                    entity_key=ref[1],
                    opened_at=now,
                    rule=rule,
                    severity="low",
                    likely_cause=rule.likely_cause,
                )
                kind = "opened"
            entity.incident = live
            live.last_signal_at = now
            self._refresh(live, entity, now, intake, inputs, changes(), opening=True)
            live.frozen = live.freeze()
            return IncidentUpdate(kind, live.frozen)

        if active:
            live.last_signal_at = now
            self._refresh(live, entity, now, intake, inputs, changes(), opening=False)
            return self._changed(live)
        if live.last_signal_at is None or now - live.last_signal_at >= self.config.resolve_after:
            live.state, live.resolved_at = "resolved", now
            live.frozen = live.freeze()
            self._resolved[ref] = live
            del self._entities[ref]
            return IncidentUpdate("resolved", live.frozen)
        # Quiet: still follow the maintenance's end, so the severity cap is right if signals return.
        if live.maintenance is not None and live.maintenance.until is None:
            ended = self._maintenance_end(live.maintenance, now, intake, changes())
            if ended is not live.maintenance:
                live.maintenance = ended
                return self._changed(live)
        return None

    @staticmethod
    def _changed(live: _Live) -> IncidentUpdate | None:
        before = live.frozen.to_dict() if live.frozen is not None else {}
        frozen = live.freeze()
        after = frozen.to_dict()
        fields = tuple(k for k in after if k != "last_signal_at" and before.get(k) != after[k])
        live.frozen = frozen
        return IncidentUpdate("updated", frozen, fields) if fields else None

    # ------------------------------------------------------------ refresh

    def _refresh(
        self,
        live: _Live,
        entity: _Entity,
        now: datetime,
        intake: _Intake,
        inputs: Inputs,
        changes: list[ChangeView],
        *,
        opening: bool,
    ) -> None:
        # Triggers: one per signal ref (per episode for detections), at the time it started.
        for (kind, ref), start in sorted(entity.refs.items(), key=lambda item: (item[1], item[0])):
            if (kind, ref) not in live.triggers and len(live.triggers) < MAX_TRIGGERS:
                live.triggers[(kind, ref)] = Trigger(cast(TriggerKind, kind), ref, format_time(start))

        # Affected pods, nodes and workloads.
        for track in entity.tracks.values():
            observation = track.latest
            if observation.pod:
                live.pods.add(observation.pod)
            if observation.workload and observation.pod:
                live.workloads.add(observation.workload)
            if observation.node and live.entity_kind != "node":
                live.nodes.add(observation.node)
        if live.entity_kind == "node":
            name = node_name(live.entity_key) or ""
            live.nodes = {name}
            for pod_key in intake.node_pods.get(name, ()):
                live.pods.add(pod_key)
                pod = intake.pods.get(pod_key)
                if pod is not None:
                    live.workloads.add(pod.workload)
        for pod_key in live.pods:
            pod = intake.pods.get(pod_key)
            if pod is not None:
                live.configmaps.update(pod.configmaps)
        if live.entity_kind == "workload" and inputs.last_logs:
            self._note_logs(live, intake, inputs.last_logs)

        # Type: the highest row seen; it only moves up while open.
        rule = better(live.rule, self._classify(entity, intake)) or live.rule
        rule_changed = rule.id != live.rule.id
        live.rule = rule

        if (
            live.during_rollout is None
            and inputs.rollout is not None
            and live.nodes & inputs.rollout.upgraded
        ):
            live.during_rollout = inputs.rollout.rollout_id
        live.findings.update(linked_findings(inputs.findings, live.entity_key))
        self._link(live, now, inputs, changes, opening=opening)

        starts = [entity.starts[s] for s in rule.signals if s in entity.starts]
        cutoff = trigger_cutoff(max(live.open_times), starts)

        dropped = entity.seen.get("NetworkProbeDrop")
        probes = tuple(sorted(dropped.probes)) if dropped is not None else ()

        def pick() -> ChangeView | None:
            if rule.change == "network" and not probes and live.change_id in live.linked:
                # After a restore the dropped probe kinds are unknown until a new detection arrives: keep
                # the trigger that was chosen while they were known.
                return live.linked[live.change_id]
            return trigger_change(
                rule,
                list(live.linked.values()),
                entity_key=live.entity_key,
                before=cutoff,
                configmaps=live.configmaps,
                probes=probes,
            )

        # Planned maintenance (decided at opening) before the trigger is final: a cordon it links from
        # the node's history is then a candidate now as at every later evaluation, so the likely cause
        # does not flip between the opening and the next one. The provisional pick only names the node
        # of a pod that never got one.
        trigger = pick()
        if self._follow_maintenance(live, now, intake, inputs, changes, trigger, starts, opening=opening):
            trigger = pick()
        if trigger is not None:
            live.change_id = trigger.id
        elif rule_changed or live.change_id not in live.restored_links:
            live.change_id = None

        severity = self._severity(live, intake, inputs)
        if live.maintenance is not None and self._capped(live, now, inputs):
            severity = _lower(severity)
        live.severity = _peak(live.severity, severity)

        facts_known = bool(rule.signals & set(entity.seen))
        if facts_known or rule_changed or opening:
            linked = live.linked.get(live.change_id or "")
            text = describe(
                rule,
                entity.seen,
                change_id=live.change_id,
                change_ts=linked.ts_text if linked is not None else None,
                change_manager=linked.manager if linked is not None else None,
                change_summary=linked.summary if linked is not None else (),
                scope=node_name(live.entity_key) if live.entity_kind == "node" else None,
            )
            if live.maintenance is not None:
                text += MAINTENANCE_NOTE.format(node=live.maintenance.node)
            live.likely_cause = text

    @staticmethod
    def _note_logs(live: _Live, intake: _Intake, reported: Sequence[LastLog]) -> None:
        """Keep what the incident's pods logged before they restarted. A node speaks only for its own pods."""

        def own(entry: LastLog) -> bool:
            pod = intake.pods.get(entry.pod)
            return pod is None or pod.node is None or pod.node == entry.node

        starts = [t for t in (parse_time(trigger.ts) for trigger in live.triggers.values()) if t is not None]
        since = min(starts, default=live.opened_at) - LOG_LOOKBACK
        live.last_logs = merge_last_logs(live.last_logs, filter(own, reported), pods=live.pods, since=since)

    def _link(
        self, live: _Live, now: datetime, inputs: Inputs, changes: list[ChangeView], *, opening: bool
    ) -> None:
        node_keys = {node_key(n) for n in live.nodes}
        found = link(
            changes,
            entity_kind=live.entity_kind,
            entity_key=live.entity_key,
            incident_type=live.rule.type,
            open_times=live.open_times,
            lookback=self.config.lookback,
            configmaps=live.configmaps,
            node_keys=node_keys,
        )
        if opening and inputs.latest_change is not None and live.entity_key != CLUSTER:
            latest = inputs.latest_change(live.entity_key)
            latest_view = view(latest) if latest is not None else None
            if latest_view is not None and latest_view.ts <= now:
                found.append(latest_view)
        for change in found:
            live.linked.setdefault(change.id, change)
        self._cap_links(live)

    @staticmethod
    def _cap_links(live: _Live) -> None:
        if len(live.linked) > MAX_LINKED_CHANGES:
            live.linked = {v.id: v for v in _newest_first(live.linked.values())[:MAX_LINKED_CHANGES]}

    # ------------------------------------------------------------ planned maintenance (§9 Lifecycle)

    def _ended(self, maintenance: Maintenance, now: datetime) -> bool:
        """Has the maintenance ended more than `openAfterSeconds` ago?"""
        until = parse_time(maintenance.until)
        return until is not None and now >= until + self.config.open_after

    def _capped(self, live: _Live, now: datetime, inputs: Inputs) -> bool:
        """Is the severity still lowered? While the maintenance goes on and until `openAfterSeconds`
        after it ended, unless the incident spread to a node outside the maintenance, the cordon is
        older than `maxAgeHours`, or the watched rollout holding one of its nodes recommends `pause`
        or `investigate` (§9 "Severity"). The peak keeps what a lifted evaluation raised."""
        maintenance = live.maintenance
        if maintenance is None or self._ended(maintenance, now):
            return False
        since = parse_time(maintenance.since)
        if since is None or now >= since + self.config.maintenance_max_age:
            return False
        if live.entity_kind != "node" and not live.nodes <= set(maintenance.nodes):
            return False
        rollout = inputs.rollout
        return not (
            rollout is not None
            and rollout.recommendation in _LIFTING_ACTIONS
            and rollout.nodes & set(maintenance.nodes)
        )

    def _follow_maintenance(
        self,
        live: _Live,
        now: datetime,
        intake: _Intake,
        inputs: Inputs,
        changes: list[ChangeView],
        trigger: ChangeView | None,
        starts: list[datetime],
        *,
        opening: bool,
    ) -> bool:
        """Decide the tag at opening (or a re-open, when none is set or the one set has ended), then
        follow the maintenance's end. Once set, `maintenance` is never cleared. True when the decision
        linked a change the incident did not hold (the caller picks the trigger again)."""
        current = live.maintenance
        added = False
        if opening and (current is None or self._ended(current, now)):
            found = self._find_maintenance(live, intake, inputs, changes, trigger, starts)
            if found is not None:
                live.maintenance, cordon = found
                if cordon.id not in live.linked:
                    live.linked[cordon.id] = cordon  # context; the trigger rules decide the cause
                    added = True
                self._cap_links(live)
        if live.maintenance is not None:
            live.maintenance = self._maintenance_end(live.maintenance, now, intake, changes)
        return added

    def _find_maintenance(
        self,
        live: _Live,
        intake: _Intake,
        inputs: Inputs,
        changes: list[ChangeView],
        trigger: ChangeView | None,
        starts: list[datetime],
    ) -> tuple[Maintenance, ChangeView] | None:
        """The maintenance the incident's signals started in: every node of it under maintenance at
        the start of the row's own signals (the open time without one). The first node by name, with
        every node in `nodes`."""
        if live.entity_kind == "cluster":
            return None
        if live.entity_kind == "node":
            names = [node_name(live.entity_key) or ""]
        elif live.nodes:
            names = sorted(live.nodes)
        elif trigger is not None and is_cordon(trigger):  # pods that never got a node: the cordon's
            names = [node_name(trigger.object) or ""]
        else:
            return None
        start = min(starts) if starts else max(live.open_times)
        # The cheap test first: a node neither cordoned now nor in a cordon record is not maintained.
        nearby: dict[str, list[ChangeView]] = {}
        for name in names:
            key = node_key(name)
            records = [c for c in changes if c.object == key and (is_cordon(c) or ends_cordon(c))]
            state = intake.nodes.get(name)
            if not records and not (state is not None and state.unschedulable):
                return None
            nearby[name] = records
        found = []
        for name in names:
            span = self._cordon_span(name, start, nearby[name], intake, inputs)
            if span is None:
                return None
            found.append(span)
        first, cordon = found[0]
        return dataclasses.replace(first, nodes=tuple(names)), cordon

    def _cordon_span(
        self, name: str, start: datetime, records: list[ChangeView], intake: _Intake, inputs: Inputs
    ) -> tuple[Maintenance, ChangeView] | None:
        """The node's maintenance holding at `start`, or None: its newest cordon at or before `start`
        (no skew: a cordon made after the signal started is a reaction, not a plan), at most
        `maxAgeHours` old, made with a human-operated tool (`humanManagers`, actor `user`) or by anyone
        while the node is in the watched rollout, on a node that showed no problem yet, and not ended
        more than `openAfterSeconds` before `start`. A node that is not cordoned now and has no record
        of the end is not counted."""
        key = node_key(name)
        if inputs.node_changes is not None:  # a cordon made long before the incident
            known = {c.id for c in records}
            for extra in views(inputs.node_changes(key)):
                if extra.id not in known and extra.object == key and (is_cordon(extra) or ends_cordon(extra)):
                    records.append(extra)
                    known.add(extra.id)
        cordons = [c for c in records if is_cordon(c) and c.ts <= start]
        if not cordons:
            return None
        cordon = max(cordons, key=lambda c: (c.ts, c.id))
        if start > cordon.ts + self.config.maintenance_max_age:
            return None  # a forgotten cordon is no plan
        rollout = inputs.rollout if inputs.rollout is not None and name in inputs.rollout.nodes else None
        human = cordon.actor == "user" and self.config.human_manager(cordon.manager)
        if not human and rollout is None:
            return None  # automation (an autoscaler, draino, a repair agent) or an unlisted tool: fail safe
        state = intake.nodes.get(name)
        if _failing_before(state, cordon.ts):
            return None  # the cordon followed a problem: a reaction, whoever made it
        ends = [c for c in records if ends_cordon(c) and c.ts >= cordon.ts]
        until: str | None = None
        if ends:
            end = min(ends, key=lambda c: (c.ts, c.id))
            if start > end.ts + self.config.open_after:
                return None
            until = format_time(end.ts)
        elif state is None or not state.unschedulable:
            return None
        maintenance = Maintenance(
            node=name,
            change_id=cordon.id,
            since=format_time(cordon.ts),
            manager=cordon.manager,
            until=until,
            rollout_id=rollout.rollout_id if rollout is not None else None,
        )
        return maintenance, cordon

    @staticmethod
    def _maintenance_end(
        maintenance: Maintenance, now: datetime, intake: _Intake, changes: Sequence[ChangeView]
    ) -> Maintenance:
        """Set `until` once the maintenance ended: for each of its nodes, the end record's time, or
        else this evaluation when the node is no longer cordoned or no longer listed; the earliest
        (the incident needs all of them under maintenance). The same object while it goes on."""
        if maintenance.until is not None:
            return maintenance
        since = parse_time(maintenance.since)
        ended: list[datetime] = []
        for name in maintenance.nodes:
            key = node_key(name)
            ends = [
                c.ts
                for c in changes
                if c.object == key and ends_cordon(c) and (since is None or c.ts >= since)
            ]
            if ends:
                ended.append(min(ends))
                continue
            state = intake.nodes.get(name)
            if state is None or not state.unschedulable:
                ended.append(now)
        if not ended:
            return maintenance
        return dataclasses.replace(maintenance, until=format_time(min(ended)))

    def _severity(self, live: _Live, intake: _Intake, inputs: Inputs) -> Severity:
        """Severity now (data-formats §9, Severity); the caller keeps the peak."""
        rule_type = live.rule.type
        if live.entity_kind == "node":
            if rule_type != "node_down":
                return "medium"
            node = intake.nodes.get(node_name(live.entity_key) or "")
            return "critical" if node is not None and node.control_plane else "high"
        if live.entity_kind == "cluster":
            total, reporting = len(intake.nodes), len(live.nodes)
            if total and reporting >= total:
                return "critical"
            return "high" if total and 2 * reporting > total else "medium"
        desired, available = self._availability(live.entity_key, intake, inputs)
        if desired is None or available is None or desired <= 0:
            return "medium"
        if available <= 0:
            return "critical"
        if 2 * (desired - available) > desired:
            return "high"
        if rule_type == "probe_failure" and available >= desired:
            return "low"
        return "medium"

    @staticmethod
    def _availability(key: str, intake: _Intake, inputs: Inputs) -> tuple[int | None, int | None]:
        if key_kind(key) == ("", "Pod"):
            pod = intake.pods.get(key)
            return (None, None) if pod is None else (1, 1 if pod.ready else 0)
        workload = inputs.workloads.get(key)
        return (None, None) if workload is None else (workload.desired, workload.available)

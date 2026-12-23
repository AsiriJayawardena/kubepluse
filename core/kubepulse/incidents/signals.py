"""Signal intake (data-formats §9, "Signals"): plain inputs, parsers, and the observations made from them.

Inputs are frozen dataclasses so the wiring can build them from the cluster cache, the Events store,
the heartbeat tracker and the detection store without this package touching any of them:

- `PodState` (`pod_from_object`), `NodeState` (`node_from_object`), `EventRecord`
  (`event_from_object`: an `events.k8s.io/v1` or `v1` Event, or an Events-store row),
  `DetectionRecord` (`detection_from_dict`: a §5 Detection), `WorkloadState`
  (`workload_from_object`), `ActiveRollout` and `LogTemplate`.

An `Observation` is one active signal on one object at one evaluation. `pod_observations`,
`node_observations`, `event_observation` and `detection_observation` make them; the engine groups
them into entities and times them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, cast

from kubepulse.incidents.model import (
    CLUSTER,
    AgentState,
    EntityKind,
    TriggerKind,
    node_key,
    parse_time,
)
from kubepulse.incidents.rules import AFTER_RESTART_SIGNALS, FAMILIES, RESTART_SIGNALS, WAITING_SIGNALS
from kubepulse.snapshot.formats import api_group

MAX_OWNER_DEPTH: Final = 5
CONTROL_PLANE_LABELS: Final = ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")

# Node features that add up the restarts and OOM kills of the pods bound to a node (features.yaml,
# data-formats §5). A node detection whose top signal is one of them joins the workload of the failing
# pods on that node (§9 Grouping). Not drain masking's churn list (`churn: true`): that one holds
# `pending_pods` (Pending pods, not restarts) and leaves out `oom_kills_rate` (drains never OOM-kill).
OOM_KILLS_FEATURE: Final = "oom_kills_rate"
POD_CHURN_FEATURES: Final = frozenset({"pod_restart_rate", "container_restarts_max", OOM_KILLS_FEATURE})

ObjectLookup = Callable[[str], Mapping[str, Any] | None]

# ---------------------------------------------------------------- inputs


@dataclass(frozen=True)
class ContainerStatus:
    """One container of a pod as its status shows it. `last_*` is the last termination
    (`lastState.terminated`, or the current `state.terminated`)."""

    name: str
    image: str | None = None
    ready: bool = False
    restart_count: int = 0
    running: bool = False
    waiting_reason: str | None = None
    waiting_message: str | None = None
    last_reason: str | None = None
    last_exit_code: int | None = None
    last_message: str | None = None
    last_finished_at: str | None = None
    init: bool = False


@dataclass(frozen=True)
class PodState:
    """A pod as the incident rules need it. `workload` is its owning workload's key (or its own)."""

    key: str
    workload: str
    node: str | None = None
    phase: str | None = None
    deleting: bool = False
    ready: bool | None = None
    ready_since: str | None = None
    unschedulable: bool = False
    unschedulable_message: str | None = None
    unschedulable_since: str | None = None
    containers: tuple[ContainerStatus, ...] = ()
    configmaps: tuple[str, ...] = ()  # ConfigMap keys the pod spec references
    uid: str | None = None  # metadata.uid: a pod re-created under its name is a new pod
    created: str | None = None  # metadata.creationTimestamp


@dataclass(frozen=True)
class Condition:
    type: str
    status: str
    reason: str | None = None
    message: str | None = None
    since: str | None = None  # lastTransitionTime


@dataclass(frozen=True)
class NodeState:
    """A node plus its agent's heartbeat state (`reporting`, `silent`, `missing`, or `unknown` while
    core cannot read the agent Leases)."""

    name: str
    ready: str | None = None  # the Ready condition's status: True | False | Unknown; None = no condition
    conditions: tuple[Condition, ...] = ()
    control_plane: bool = False
    unschedulable: bool = False
    agent: AgentState = "missing"
    agent_since: str | None = None  # when the agent went silent

    @property
    def key(self) -> str:
        return node_key(self.name)

    def condition(self, kind: str) -> Condition | None:
        return next((c for c in self.conditions if c.type == kind), None)


@dataclass(frozen=True)
class EventRecord:
    """A Kubernetes Event: `regarding` is the object key, `last_seen` its latest occurrence, and
    `regarding_uid` the uid of the object it is about (None when unknown)."""

    reason: str
    regarding: str
    last_seen: str
    message: str = ""
    type: str = "Normal"
    count: int = 1
    first_seen: str | None = None
    id: str | None = None
    reporting_controller: str | None = None
    regarding_uid: str | None = None

    @property
    def ref(self) -> str:
        return self.id or f"{self.regarding}#{self.reason}@{self.first_seen or self.last_seen}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "type": self.type,
            "regarding": self.regarding,
            "message": self.message,
            "count": self.count,
            "first_seen": self.first_seen or self.last_seen,
            "last_seen": self.last_seen,
            "reporting_controller": self.reporting_controller,
        }


@dataclass(frozen=True)
class SignalValue:
    """One contributing signal of a detection (§5)."""

    feature: str
    entity: str
    delta: float
    weight: float = 0.0


@dataclass(frozen=True)
class DetectionRecord:
    """A §5 Detection, independent of the runtime package (no pandas)."""

    id: str
    ts: str
    detector: str
    mode: str
    entity_kind: str
    entity: str
    risk: float
    signals: tuple[SignalValue, ...] = ()
    explanation: str = ""
    rollout_id: str | None = None
    step_id: str | None = None
    # §5 "Late windows": a window scored after the metrics store came back, and when it was scored.
    late: bool = False
    evaluated_at: str | None = None

    @property
    def top_feature(self) -> str:
        return self.signals[0].feature if self.signals else ""

    @property
    def entity_key(self) -> str:
        """The incident entity key: a node key, a workload key or `cluster`."""
        if self.entity_kind == "node":
            return node_key(self.entity)
        return self.entity if self.entity_kind == "workload" else CLUSTER

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": self.ts,
            "detector": self.detector,
            "mode": self.mode,
            "entity_kind": self.entity_kind,
            "entity": self.entity,
            "risk": self.risk,
            "contributing_signals": [
                {"feature": s.feature, "entity": s.entity, "delta": s.delta, "weight": s.weight}
                for s in self.signals
            ],
            "explanation": self.explanation,
            "rollout_id": self.rollout_id,
            "step_id": self.step_id,
        }


@dataclass(frozen=True)
class WorkloadState:
    """Availability of a workload, for severity. None = unknown."""

    key: str
    desired: int | None
    available: int | None


@dataclass(frozen=True)
class ActiveRollout:
    """The RolloutMonitor core watches, while it runs: its id, its upgraded cohort (`during_rollout`),
    every node of either cohort (`nodes`: a cordon of one of them is planned maintenance, §9) and its
    latest recommendation's action (`pause` or `investigate` lifts planned maintenance's cap)."""

    rollout_id: str
    upgraded: frozenset[str]
    nodes: frozenset[str] = frozenset()
    recommendation: str | None = None  # continue | pause | investigate; None before the first one

    @classmethod
    def from_context(cls, context: Any) -> ActiveRollout | None:
        """From a §5 RolloutContext (object or dict, with an optional `recommendation`: a §5
        Recommendation or its action); None once it has ended."""

        def get(key: str) -> Any:
            return context.get(key) if isinstance(context, Mapping) else getattr(context, key, None)

        if get("ended_at"):
            return None
        cohorts = get("cohorts") or {}
        upgraded = (cohorts.get("upgraded") or ()) if isinstance(cohorts, Mapping) else ()
        pending = (cohorts.get("pending") or ()) if isinstance(cohorts, Mapping) else ()
        members = frozenset(str(n) for n in upgraded)
        raw = get("recommendation")
        action = raw.get("action") if isinstance(raw, Mapping) else raw
        return cls(
            str(get("rollout_id") or ""),
            members,
            members | frozenset(str(n) for n in pending),
            action if isinstance(action, str) and action else None,
        )


@dataclass(frozen=True)
class LogTemplate:
    """A new or rising log template for an entity (agent `NodeReport` `logTemplates`)."""

    entity: str
    template: str
    count: int
    first_seen: str | None = None
    last_seen: str | None = None
    new: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity,
            "template": self.template,
            "count": self.count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "new": self.new,
        }


# ---------------------------------------------------------------- object helpers


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _controller_ref(obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for ref in _list(_map(obj.get("metadata")).get("ownerReferences")):
        if isinstance(ref, Mapping) and ref.get("controller") is True and ref.get("kind") and ref.get("name"):
            return ref
    return None


def _ref_key(ref: Mapping[str, Any], namespace: str) -> str:
    return f"{api_group(str(ref.get('apiVersion') or ''))}/{ref['kind']}/{namespace}/{ref['name']}"


def _guess_owner(owner_key: str, pod: Mapping[str, Any]) -> str:
    """A ReplicaSet the cache does not hold: its Deployment, from the pod-template-hash suffix."""
    group, kind, namespace, name = owner_key.split("/", 3)
    template_hash = _str(_map(_map(pod.get("metadata")).get("labels")).get("pod-template-hash"))
    if group == "apps" and kind == "ReplicaSet" and template_hash and name.endswith("-" + template_hash):
        return f"apps/Deployment/{namespace}/{name[: -len(template_hash) - 1]}"
    return owner_key


def resolve_workload(obj: Mapping[str, Any], lookup: ObjectLookup | None = None) -> str:
    """The key of the workload that owns a pod: its controller chain to the top (ReplicaSet ->
    Deployment, Job -> CronJob), read through `lookup` (object key -> cached object). A pod without
    a controller is its own workload. Without the ReplicaSet in `lookup`, the Deployment is derived
    from the pod-template-hash suffix."""
    metadata = _map(obj.get("metadata"))
    namespace = _str(metadata.get("namespace")) or ""
    ref = _controller_ref(obj)
    if ref is None:
        return f"/Pod/{namespace}/{metadata.get('name') or ''}"
    key = _ref_key(ref, namespace)
    for depth in range(MAX_OWNER_DEPTH):
        parent = lookup(key) if lookup is not None else None
        if parent is None:
            return _guess_owner(key, obj) if depth == 0 else key
        parent_ref = _controller_ref(parent)
        if parent_ref is None:
            return key
        key = _ref_key(parent_ref, namespace)
    return key


def referenced_configmaps(pod: Mapping[str, Any]) -> tuple[str, ...]:
    """Keys of the ConfigMaps a pod spec references: volumes, projected sources, envFrom, env."""
    metadata = _map(pod.get("metadata"))
    namespace = _str(metadata.get("namespace")) or ""
    spec = _map(pod.get("spec"))
    names: set[str] = set()
    for volume in _list(spec.get("volumes")):
        volume = _map(volume)
        name = _str(_map(volume.get("configMap")).get("name"))
        if name:
            names.add(name)
        for source in _list(_map(volume.get("projected")).get("sources")):
            name = _str(_map(_map(source).get("configMap")).get("name"))
            if name:
                names.add(name)
    for field in ("containers", "initContainers", "ephemeralContainers"):
        for container in _list(spec.get(field)):
            container = _map(container)
            for source in _list(container.get("envFrom")):
                name = _str(_map(_map(source).get("configMapRef")).get("name"))
                if name:
                    names.add(name)
            for env in _list(container.get("env")):
                name = _str(_map(_map(_map(env).get("valueFrom")).get("configMapKeyRef")).get("name"))
                if name:
                    names.add(name)
    return tuple(f"/ConfigMap/{namespace}/{n}" for n in sorted(names))


def _container_status(raw: Mapping[str, Any], images: Mapping[str, str], *, init: bool) -> ContainerStatus:
    name = str(raw.get("name") or "")
    state = _map(raw.get("state"))
    waiting = _map(state.get("waiting"))
    terminated = _map(state.get("terminated"))
    last = _map(_map(raw.get("lastState")).get("terminated")) or terminated
    return ContainerStatus(
        name=name,
        image=images.get(name) or _str(raw.get("image")),
        ready=raw.get("ready") is True,
        restart_count=_int(raw.get("restartCount")) or 0,
        running="running" in state,
        waiting_reason=_str(waiting.get("reason")),
        waiting_message=_str(waiting.get("message")),
        last_reason=_str(last.get("reason")),
        last_exit_code=_int(last.get("exitCode")),
        last_message=_str(last.get("message")),
        last_finished_at=_str(last.get("finishedAt")),
        init=init,
    )


def pod_from_object(obj: Mapping[str, Any], *, lookup: ObjectLookup | None = None) -> PodState:
    """A `PodState` from a (reduced) Pod object. `lookup` resolves its owners (`resolve_workload`)."""
    metadata = _map(obj.get("metadata"))
    namespace = _str(metadata.get("namespace")) or ""
    spec = _map(obj.get("spec"))
    status = _map(obj.get("status"))
    images: dict[str, str] = {}
    for field in ("containers", "initContainers"):
        for container in _list(spec.get(field)):
            container = _map(container)
            name, image = _str(container.get("name")), _str(container.get("image"))
            if name and image:
                images[name] = image
    containers = [
        _container_status(_map(raw), images, init=init)
        for init, field in ((False, "containerStatuses"), (True, "initContainerStatuses"))
        for raw in _list(status.get(field))
    ]
    conditions = {str(_map(c).get("type")): _map(c) for c in _list(status.get("conditions"))}
    scheduled = conditions.get("PodScheduled", {})
    ready = conditions.get("Ready", {})
    unschedulable = scheduled.get("status") == "False" and scheduled.get("reason") == "Unschedulable"
    return PodState(
        key=f"/Pod/{namespace}/{metadata.get('name') or ''}",
        workload=resolve_workload(obj, lookup),
        node=_str(spec.get("nodeName")),
        phase=_str(status.get("phase")),
        deleting=bool(metadata.get("deletionTimestamp")),
        ready=None if not ready else ready.get("status") == "True",
        ready_since=_str(ready.get("lastTransitionTime")),
        unschedulable=unschedulable,
        unschedulable_message=_str(scheduled.get("message")) if unschedulable else None,
        unschedulable_since=_str(scheduled.get("lastTransitionTime")) if unschedulable else None,
        containers=tuple(sorted(containers, key=lambda c: (c.init, c.name))),
        configmaps=referenced_configmaps(obj),
        uid=_str(metadata.get("uid")),
        created=_str(metadata.get("creationTimestamp")),
    )


def node_from_object(
    obj: Mapping[str, Any], *, agent: AgentState = "missing", agent_since: str | None = None
) -> NodeState:
    """A `NodeState` from a Node object plus the heartbeat tracker's state for its agent."""
    metadata = _map(obj.get("metadata"))
    labels = _map(metadata.get("labels"))
    conditions = tuple(
        sorted(
            (
                Condition(
                    type=str(c.get("type")),
                    status=str(c.get("status")),
                    reason=_str(c.get("reason")),
                    message=_str(c.get("message")),
                    since=_str(c.get("lastTransitionTime")),
                )
                for c in (_map(raw) for raw in _list(_map(obj.get("status")).get("conditions")))
                if c.get("type")
            ),
            key=lambda c: c.type,
        )
    )
    ready = next((c.status for c in conditions if c.type == "Ready"), None)
    return NodeState(
        name=str(metadata.get("name") or ""),
        ready=ready,
        conditions=conditions,
        control_plane=any(label in labels for label in CONTROL_PLANE_LABELS),
        unschedulable=_map(obj.get("spec")).get("unschedulable") is True,
        agent=agent,
        agent_since=agent_since,
    )


def _object_ref_key(ref: Mapping[str, Any]) -> str:
    return (
        f"{api_group(str(ref.get('apiVersion') or ''))}/{ref.get('kind') or ''}/"
        f"{ref.get('namespace') or ''}/{ref.get('name') or ''}"
    )


def event_from_object(obj: Mapping[str, Any]) -> EventRecord | None:
    """An `EventRecord` from an `events.k8s.io/v1` Event, a `v1` Event, or an Events-store row
    (`{id, ts, type, reason, regarding (object key), note, reporting_controller, count}`, plus an
    optional `first_seen` and `regarding_uid`). None when it has no reason, object or time."""
    reason = _str(obj.get("reason"))
    regarding_raw = obj.get("regarding", obj.get("involvedObject"))
    if isinstance(regarding_raw, str):  # a store row
        last = _str(obj.get("ts")) or _str(obj.get("last_seen"))
        if not reason or not regarding_raw or not last:
            return None
        return EventRecord(
            reason=reason,
            regarding=regarding_raw,
            last_seen=last,
            message=_str(obj.get("note")) or _str(obj.get("message")) or "",
            type=_str(obj.get("type")) or "Normal",
            count=_int(obj.get("count")) or 1,
            first_seen=_str(obj.get("first_seen")),
            id=_str(obj.get("id")),
            reporting_controller=_str(obj.get("reporting_controller")),
            regarding_uid=_str(obj.get("regarding_uid")),
        )
    regarding = _map(regarding_raw)
    metadata = _map(obj.get("metadata"))
    series = _map(obj.get("series"))
    first = (
        _str(obj.get("deprecatedFirstTimestamp"))
        or _str(obj.get("firstTimestamp"))
        or _str(obj.get("eventTime"))
        or _str(metadata.get("creationTimestamp"))
    )
    last = (
        _str(series.get("lastObservedTime"))
        or _str(obj.get("deprecatedLastTimestamp"))
        or _str(obj.get("lastTimestamp"))
        or first
    )
    if not reason or not regarding or not last:
        return None
    source = _map(obj.get("source"))
    return EventRecord(
        reason=reason,
        regarding=_object_ref_key(regarding),
        last_seen=last,
        message=_str(obj.get("note")) or _str(obj.get("message")) or "",
        type=_str(obj.get("type")) or "Normal",
        count=_int(series.get("count")) or _int(obj.get("deprecatedCount")) or _int(obj.get("count")) or 1,
        first_seen=first,
        id=_str(metadata.get("uid")),
        reporting_controller=_str(obj.get("reportingController"))
        or _str(obj.get("reportingComponent"))
        or _str(source.get("component")),
        regarding_uid=_str(regarding.get("uid")),
    )


def detection_from_dict(data: Any) -> DetectionRecord:
    """A `DetectionRecord` from a §5 Detection dict, or any object with a `to_dict()` giving one."""
    doc: Mapping[str, Any] = data.to_dict() if hasattr(data, "to_dict") else _map(data)
    signals = tuple(
        SignalValue(
            feature=str(s.get("feature") or ""),
            entity=str(s.get("entity") or ""),
            delta=float(s.get("delta") or 0.0),
            weight=float(s.get("weight") or 0.0),
        )
        for s in (
            _map(raw.to_dict() if hasattr(raw, "to_dict") else raw)
            for raw in doc.get("contributing_signals") or ()
        )
    )
    return DetectionRecord(
        id=str(doc.get("id") or ""),
        ts=str(doc.get("ts") or ""),
        detector=str(doc.get("detector") or ""),
        mode=str(doc.get("mode") or ""),
        entity_kind=str(doc.get("entity_kind") or ""),
        entity=str(doc.get("entity") or ""),
        risk=float(doc.get("risk") or 0.0),
        signals=signals,
        explanation=str(doc.get("explanation") or ""),
        rollout_id=_str(doc.get("rollout_id")),
        step_id=_str(doc.get("step_id")),
        late=doc.get("late") is True,
        evaluated_at=_str(doc.get("evaluated_at")),
    )


def workload_from_object(obj: Mapping[str, Any]) -> WorkloadState | None:
    """Availability of a Deployment, StatefulSet, ReplicaSet or DaemonSet; None for other kinds."""
    group = api_group(str(obj.get("apiVersion") or ""))
    kind = obj.get("kind")
    metadata = _map(obj.get("metadata"))
    key = f"{group}/{kind}/{metadata.get('namespace') or ''}/{metadata.get('name') or ''}"
    spec, status = _map(obj.get("spec")), _map(obj.get("status"))
    if group == "apps" and kind in ("Deployment", "StatefulSet", "ReplicaSet"):
        desired = _int(spec.get("replicas"))
        return WorkloadState(
            key, 1 if desired is None else desired, _int(status.get("availableReplicas")) or 0
        )
    if group == "apps" and kind == "DaemonSet":
        return WorkloadState(
            key, _int(status.get("desiredNumberScheduled")), _int(status.get("numberAvailable")) or 0
        )
    return None


# ---------------------------------------------------------------- observations


@dataclass(frozen=True)
class Observation:
    """One active signal at one evaluation.

    `since` is the start time the source reports (a condition's `lastTransitionTime`, when the
    agent went silent, an Event's first occurrence inside the window, a detection's `ts`), or None
    when the engine should use the time it first saw the signal. `rolled_up` signals belong to a
    node incident without choosing its type (data-formats §9, Grouping).
    """

    kind: TriggerKind
    signal: str
    subject: str
    ref: str
    since: datetime | None = None
    message: str = ""
    container: str | None = None
    pod: str | None = None
    node: str | None = None
    workload: str | None = None
    image: str | None = None
    exit_code: int | None = None
    detection: DetectionRecord | None = None
    rolled_up: bool = False
    stream: str = ""  # distinguishes tracks of one family on one object (an Event id, a detector)
    probes: tuple[str, ...] = ()  # probe kinds that dropped (`NetworkProbeDrop`; §9 "Network causes")
    hold: bool = False  # a detection that must hold `openAfterSeconds` before it opens (§9 Grouping)

    @property
    def family(self) -> str:
        return FAMILIES.get(self.signal, self.signal)

    @property
    def ident(self) -> tuple[str, str, str]:
        """What stays the same while the signal holds: family, object, container or stream."""
        return (self.family, self.subject, self.container or self.stream)


def _pod_signal(
    pod: PodState,
    signal: str,
    ref: str,
    *,
    container: ContainerStatus | None = None,
    since: datetime | None = None,
    message: str | None = None,
) -> Observation:
    return Observation(
        kind="reason",
        signal=signal,
        subject=pod.key,
        ref=ref,
        since=since,
        message=message or "",
        container=container.name if container is not None else None,
        pod=pod.key,
        node=pod.node,
        workload=pod.workload,
        image=container.image if container is not None else None,
        exit_code=container.last_exit_code if container is not None else None,
    )


def pod_observations(pod: PodState, now: datetime, *, open_after: timedelta) -> list[Observation]:
    """The signals of one pod (data-formats §9, "Signals": container and pod rows)."""
    out: list[Observation] = []
    for c in pod.containers:
        if c.waiting_reason in WAITING_SIGNALS:
            ref = f"{pod.key}#{c.name}:{c.waiting_reason}"
            out.append(_pod_signal(pod, c.waiting_reason, ref, container=c, message=c.waiting_message))
        if c.last_reason == "OOMKilled":
            finished = parse_time(c.last_finished_at)
            if not c.ready or (finished is not None and now - finished < open_after):
                ref = f"{pod.key}#{c.name}:OOMKilled"
                out.append(_pod_signal(pod, "OOMKilled", ref, container=c, message=c.last_message))
        if c.running and not c.ready and not c.init and c.waiting_reason is None:
            out.append(_pod_signal(pod, "ContainerNotReady", f"{pod.key}#{c.name}:NotReady", container=c))
    if pod.unschedulable:
        out.append(
            _pod_signal(
                pod,
                "Unschedulable",
                f"{pod.key}#PodScheduled=Unschedulable",
                since=parse_time(pod.unschedulable_since),
                message=pod.unschedulable_message,
            )
        )
    if pod.ready is False and pod.phase == "Running" and not out:
        out.append(
            _pod_signal(pod, "PodNotReady", f"{pod.key}#Ready=False", since=parse_time(pod.ready_since))
        )
    return out


def node_observations(node: NodeState) -> list[Observation]:
    """The signals of one node: Ready and pressure conditions, and agent silence.

    An agent that is silent while the node is `Ready` gives `AgentSilentReady`, the
    `agent_problem` row's signal, which never opens or extends an incident.
    """
    key = node.key
    out: list[Observation] = []
    ready = node.condition("Ready")
    if ready is not None and ready.status in ("False", "Unknown"):
        out.append(
            Observation(
                kind="reason",
                signal=f"NodeReady{ready.status}",
                subject=key,
                ref=f"{key}#Ready={ready.status}",
                since=parse_time(ready.since),
                message=ready.message or ready.reason or "",
                node=node.name,
            )
        )
    for condition in node.conditions:
        if condition.type in ("MemoryPressure", "DiskPressure", "PIDPressure") and condition.status == "True":
            out.append(
                Observation(
                    kind="reason",
                    signal=condition.type,
                    subject=key,
                    ref=f"{key}#{condition.type}=True",
                    since=parse_time(condition.since),
                    message=condition.message or condition.reason or "",
                    node=node.name,
                )
            )
    if node.agent == "silent":
        out.append(
            Observation(
                kind="rule",
                signal="AgentSilentReady" if node.ready == "True" else "AgentSilent",
                subject=key,
                ref=f"agent_silent:{key}",
                since=parse_time(node.agent_since),
                node=node.name,
            )
        )
    return out


def event_about_pod(event: EventRecord, pod: PodState) -> bool:
    """False when the Event is about an earlier pod of the same name (data-formats §9, "Events about
    pods"): the uids differ, or, without a uid on either side, every occurrence predates the pod."""
    if event.regarding_uid and pod.uid:
        return event.regarding_uid == pod.uid
    created, last = parse_time(pod.created), parse_time(event.last_seen)
    return created is None or last is None or last >= created


def event_ended(signal: str, pod: PodState, last: datetime) -> bool:
    """True when the pod's status shows that the condition an Event describes is over:

    - `Unhealthy`: the pod is `Ready` again since the latest occurrence (`Ready=True` with a
      `lastTransitionTime` at or after it). A pod that stayed `Ready` through the failure (below the
      probe's failureThreshold) keeps the signal; a pod that is not scheduled runs no probes, so the
      Event is about an earlier pod of the same name;
    - `Unschedulable` (`FailedScheduling`): the pod is scheduled.
    """
    if signal == "Unschedulable":
        return pod.node is not None
    if signal == "Unhealthy":
        if pod.node is None:
            return True
        ready_since = parse_time(pod.ready_since)
        return pod.ready is True and ready_since is not None and ready_since >= last
    return False


def event_observation(
    event: EventRecord,
    signal: str,
    now: datetime,
    *,
    hold: timedelta,
    pod: PodState | None = None,
) -> Observation | None:
    """The signal of one Event (data-formats §9, "Signals"), or None when it is not active.

    - Active while its latest occurrence is less than `hold` before `now` (strict: one occurrence
      never holds a signal for a whole `hold`).
    - About a pod (`pod`): only an Event about this pod, not an earlier one of the same name
      (`event_about_pod`), and only until the pod's status shows the condition ended (`event_ended`).
    - It starts at the episode's first occurrence when the episode began less than `hold` ago (every
      occurrence is in the window), else at its latest occurrence: a stored row keeps no occurrence
      times between its first and its latest, so for a long-running episode only `ts` is known to be
      in the window. Never before the pod was created.
    """
    last = parse_time(event.last_seen)
    if last is None or now - last >= hold:
        return None
    if pod is not None and (not event_about_pod(event, pod) or event_ended(signal, pod, last)):
        return None
    first = parse_time(event.first_seen) or last
    since = first if first <= last and now - first < hold else last
    created = parse_time(pod.created) if pod is not None else None
    if created is not None and since < created <= last:
        since = created
    return Observation(
        kind="event",
        signal=signal,
        subject=event.regarding,
        ref=event.ref,
        since=since,
        message=event.message,
        pod=pod.key if pod is not None else None,
        node=pod.node if pod is not None else None,
        workload=pod.workload if pod is not None else None,
        stream=f"event:{event.ref}",
    )


def detection_observation(
    detection: DetectionRecord,
    now: datetime,
    *,
    threshold: float,
    active: timedelta,
    signal: str = "Detection",
) -> Observation | None:
    """A detection at or above `investigate` while it is active: until `active` after its `ts`, or
    for a late one (§5 "Late windows") after its `evaluated_at`. It starts at its `ts` either way,
    the window's time, never when it was scored."""
    ts = parse_time(detection.ts)
    if ts is None or detection.risk < threshold:
        return None
    seen = parse_time(detection.evaluated_at) if detection.late and detection.evaluated_at else None
    if now - max(ts, seen or ts) > active:
        return None
    entity_kind = cast(EntityKind, detection.entity_kind)
    return Observation(
        kind="detection",
        signal=signal,
        subject=detection.entity_key,
        ref=detection.id,
        since=ts,
        message=detection.explanation,
        node=detection.entity if entity_kind == "node" else None,
        detection=detection,
        stream=f"{detection.detector}:{detection.top_feature}",
    )


def only_agent_signals(detection: DetectionRecord) -> bool:
    """True when every contributing signal is KubePulse's own `agent_silent`."""
    return bool(detection.signals) and all(s.feature == "agent_silent" for s in detection.signals)


def probe_detection(detection: DetectionRecord) -> bool:
    """True when the detection's top signal is a canary probe feature (`probe_*`)."""
    return detection.top_feature.startswith("probe_")


def churn_detection(detection: DetectionRecord) -> bool:
    """True for a node detection whose top signal is a pod-churn feature (`POD_CHURN_FEATURES`)."""
    return detection.entity_kind == "node" and detection.top_feature in POD_CHURN_FEATURES


def restart_evidence(signal: str, pod: PodState) -> bool:
    """Does this pod signal show the restarts a pod-churn feature counts (§9 Grouping)? `OOMKilled`
    and `CrashLoopBackOff` do; another container or probe signal does when a container of the pod has
    restarted (`restartCount` above 0, the count kube-state-metrics exports)."""
    if signal in RESTART_SIGNALS:
        return True
    return signal in AFTER_RESTART_SIGNALS and any(c.restart_count > 0 for c in pod.containers)


def oom_evidence(pod: PodState) -> bool:
    """True when a container of the pod last terminated as `OOMKilled`."""
    return any(c.last_reason == "OOMKilled" for c in pod.containers)


def probe_kind(feature: str) -> str | None:
    """The probe kind a feature names: `probe_dns_success` -> `dns`, `probe_cross_node_success` ->
    `cross_node_pod`, `probe_cross_node_host_success` -> `cross_node_host`, `probe_large_payload_success`
    -> `large_payload`. None for a feature that is not a probe ratio."""
    if not feature.startswith("probe_"):
        return None
    name = feature[len("probe_") :].removesuffix("_success")
    if not name:
        return None
    return "cross_node_pod" if name == "cross_node" else name


def detection_probes(detection: DetectionRecord) -> tuple[str, ...]:
    """The probe kinds a detection's contributing signals name, sorted and unique."""
    kinds = {k for s in detection.signals if (k := probe_kind(s.feature)) is not None}
    return tuple(sorted(kinds))

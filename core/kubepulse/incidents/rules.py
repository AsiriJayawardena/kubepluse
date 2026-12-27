"""The cause-rule table (data-formats §9, "Cause rules") as plain data, and the matching that reads it.

`RULES` is matched in order: the first row matched by any of an entity's own signals names the type,
the likely cause and the confidence. A row matches when:

- one of its `signals` was seen on the entity;
- when it lists `messages`, a message of one of those signals contains one of them (case-insensitive);
- when it lists `agent` states, the node's agent was in one of them (`silent` once `AgentSilent` was
  seen during the incident, else the agent's current state; `unknown` while core cannot read the
  agent Leases, which only `node_down.no_agent` accepts);
- when `only` is set (the `agent_problem` row), every signal of the entity is one of its `signals`.

A row whose `type` is None is not an incident: `agent_problem` (KubePulse's own agent is silent on a
`Ready` node) sits before `unknown`, so such a node never opens a spurious user incident.

`EVENT_RULES` maps Kubernetes Event reasons (and message prefixes) to the same signal names, so an
Event and a container status that say the same thing are matched by the same row.

`CHANGE_KINDS` names, per row family, which change records (data-formats §8) can be the likely
trigger: field-path patterns over a record's `fields`, plus whole-object kinds, and for Node records
the direction (`unschedulable`: only changes that narrow where pods fit). `links.trigger_change`
adds the time rule: never a change made after the row's first signal started.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from kubepulse.incidents.model import IncidentType

# ---------------------------------------------------------------- signal names

IMAGE_PULL: Final = frozenset({"ErrImagePull", "ImagePullBackOff"})
WAITING_SIGNALS: Final = frozenset(
    {
        "ErrImagePull",
        "ImagePullBackOff",
        "ErrImageNeverPull",
        "InvalidImageName",
        "CrashLoopBackOff",
        "CreateContainerConfigError",
    }
)
PRESSURE_CONDITIONS: Final = ("MemoryPressure", "DiskPressure", "PIDPressure")
AGENT_PROBLEM_SIGNALS: Final = frozenset({"AgentSilentReady", "AgentOnlyDetection"})

# Pod signals that name the failing workload of a node's pod-churn detection (§9 Grouping): these two
# on their own; the other container and probe signals (`AFTER_RESTART_SIGNALS`) only on a pod whose
# container has restarted. `PodNotReady` (no row) and `Unschedulable` (no node) never do.
RESTART_SIGNALS: Final = frozenset({"OOMKilled", "CrashLoopBackOff"})
AFTER_RESTART_SIGNALS: Final = WAITING_SIGNALS | {"ContainerNotReady", "Unhealthy"}

# Signals of one family are one signal for timing (Continuity). A container's failure reasons are one
# family: an image pull alternates between ErrImagePull and ImagePullBackOff, and a crash loop
# between CrashLoopBackOff and a running container that is not ready, and both must still hold for
# `openAfterSeconds`. The rows still match each signal by its own name.
FAMILIES: Final[Mapping[str, str]] = {
    "ErrImagePull": "container",
    "ImagePullBackOff": "container",
    "ErrImageNeverPull": "container",
    "InvalidImageName": "container",
    "CrashLoopBackOff": "container",
    "OOMKilled": "container",
    "CreateContainerConfigError": "container",
    "ContainerNotReady": "container",
    "PodNotReady": "pod_ready",
    "Unschedulable": "unschedulable",
    "Unhealthy": "probe",
    "NodeReadyFalse": "node_ready",
    "NodeReadyUnknown": "node_ready",
    "MemoryPressure": "MemoryPressure",
    "DiskPressure": "DiskPressure",
    "PIDPressure": "PIDPressure",
    "AgentSilent": "agent",
    "AgentSilentReady": "agent",
    "NetworkProbeDrop": "network",
    "Detection": "detection",
    "AgentOnlyDetection": "detection",
}


# ---------------------------------------------------------------- cause rules


@dataclass(frozen=True)
class CauseRule:
    """One row of the cause-rule table."""

    id: str
    type: IncidentType | None  # None: not an incident (agent_problem)
    signals: frozenset[str]
    likely_cause: str
    confidence: float = 0.0
    confidence_with_change: float = 0.0
    messages: tuple[str, ...] = ()  # lower-case substrings; () = any message
    ignores: tuple[str, ...] = ()  # lower-case substrings; messages with one do not count for the row
    agent: frozenset[str] | None = None  # agent states the row needs (node rows)
    change: str | None = None  # a CHANGE_KINDS key: which changes can be the likely trigger
    only: bool = False  # every signal of the entity must be one of `signals`


# The kubelet's cache of a ConfigMap or Secret did not fill in time ("failed to sync configmap cache:
# timed out waiting for the condition"): the API server did not answer, which does not mean that the
# object is missing.
UNREAD_CONFIG: Final = ("failed to sync configmap cache", "failed to sync secret cache")

RULES: Final[tuple[CauseRule, ...]] = (
    CauseRule(
        "image_pull.not_found",
        "image_pull",
        IMAGE_PULL,
        "The image or tag doesn't exist",
        0.8,
        0.9,
        messages=("not found", "manifest unknown"),
        change="image",
    ),
    CauseRule(
        "image_pull.auth",
        "image_pull",
        IMAGE_PULL,
        "Registry credentials or permissions",
        0.7,
        0.8,
        messages=("unauthorized", "denied", "authentication required"),
        change="image",
    ),
    CauseRule(
        "image_pull.unreachable",
        "image_pull",
        IMAGE_PULL,
        "Nodes can't reach the registry",
        0.7,
        0.7,
        messages=("timeout", "no such host", "connection refused"),
        change="image",
    ),
    CauseRule(
        "image_pull.invalid_name",
        "image_pull",
        frozenset({"InvalidImageName"}),
        "Malformed image reference",
        0.9,
        0.9,
        change="image",
    ),
    CauseRule(
        "image_pull.other",
        "image_pull",
        IMAGE_PULL | {"ErrImageNeverPull"},
        "The image could not be pulled",
        0.5,
        0.7,
        change="image",
    ),
    CauseRule(
        "oom",
        "oom",
        frozenset({"OOMKilled"}),
        "The container exceeded its memory limit",
        0.8,
        0.9,
        change="resources",
    ),
    CauseRule(
        "crash_loop",
        "crash_loop",
        frozenset({"CrashLoopBackOff"}),
        "The app exits at start; the newest error log template (if any) is attached",
        0.5,
        0.7,
        change="config",
    ),
    CauseRule(
        "config_error",
        "config_error",
        frozenset({"CreateContainerConfigError"}),
        "A referenced ConfigMap or Secret (or a key in it) is missing",
        0.8,
        0.9,
        ignores=UNREAD_CONFIG,
        change="config",
    ),
    CauseRule(
        "config_error.unread",
        "config_error",
        frozenset({"CreateContainerConfigError"}),
        "The node could not read a referenced ConfigMap or Secret from the API server in time",
        0.5,
        0.5,
        messages=UNREAD_CONFIG,
    ),
    CauseRule(
        "unschedulable",
        "unschedulable",
        frozenset({"Unschedulable"}),
        "No node fits: the event message names the reason (resources, taints, affinity)",
        0.7,
        0.8,
        change="scheduling",
    ),
    CauseRule(
        "probe_failure",
        "probe_failure",
        frozenset({"Unhealthy", "ContainerNotReady"}),
        "Probe failing",
        0.5,
        0.6,
        change="probe",
    ),
    CauseRule(
        "node_down.unreachable",
        "node_down",
        frozenset({"NodeReadyFalse", "NodeReadyUnknown"}),
        "The node is down or unreachable",
        0.8,
        0.8,
        agent=frozenset({"silent"}),
    ),
    CauseRule(
        "node_down.kubelet",
        "node_down",
        frozenset({"NodeReadyUnknown"}),
        "The kubelet stopped reporting; the machine is up",
        0.7,
        0.7,
        agent=frozenset({"reporting"}),
    ),
    CauseRule(
        "node_down.not_ready",
        "node_down",
        frozenset({"NodeReadyFalse"}),
        "The kubelet reports the node not ready",
        0.7,
        0.7,
        agent=frozenset({"reporting"}),
    ),
    CauseRule(
        "node_down.no_agent",
        "node_down",
        frozenset({"NodeReadyFalse", "NodeReadyUnknown"}),
        "The node is down or its kubelet stopped reporting (no agent heartbeat to tell which)",
        0.6,
        0.6,
        agent=frozenset({"missing", "unknown"}),
    ),
    CauseRule(
        "node_pressure",
        "node_pressure",
        frozenset(PRESSURE_CONDITIONS),
        "Node resource pressure",
        0.8,
        0.8,
    ),
    CauseRule(
        "network",
        "network",
        frozenset({"NetworkProbeDrop"}),
        "Pod network problem",
        0.5,
        0.6,
        change="network",
    ),
    CauseRule(
        "agent_problem",
        None,
        AGENT_PROBLEM_SIGNALS,
        "KubePulse's agent stopped reporting",
        only=True,
    ),
    CauseRule(
        "unknown",
        "unknown",
        frozenset({"Detection"}),
        "From the detection's contributing signals",
        0.3,
        0.3,
    ),
)
RULES_BY_ID: Final[Mapping[str, CauseRule]] = {rule.id: rule for rule in RULES}
RULE_INDEX: Final[Mapping[str, int]] = {rule.id: index for index, rule in enumerate(RULES)}
AGENT_PROBLEM_RULE: Final = RULES_BY_ID["agent_problem"]


def _row_matches(
    rule: CauseRule, seen: Mapping[str, Sequence[str]], agent: str | None, signals: Collection[str]
) -> bool:
    present = rule.signals & set(seen)
    if not present:
        return False
    if rule.only and not set(signals) <= rule.signals:
        return False
    if rule.agent is not None and agent not in rule.agent:
        return False
    texts = [m for signal in sorted(present) for m in seen[signal]]
    counted = [m for m in texts if not _ignored(rule, m)]
    if texts and not counted:
        return False
    if rule.messages:
        return any(needle in text.lower() for text in counted for needle in rule.messages)
    return True


def _ignored(rule: CauseRule, message: str) -> bool:
    return any(needle in message.lower() for needle in rule.ignores)


def classify(seen: Mapping[str, Sequence[str]], *, agent: str | None = None) -> CauseRule | None:
    """The first row matched by the signals seen on one entity (signal name -> its messages).

    `agent` is the node's agent state for the node rows (`silent`, `reporting`, `missing` or `unknown`; None
    for workloads and the cluster). Returns None when no row matches.
    """
    signals = [s for s in seen if seen.get(s) is not None]
    for rule in RULES:
        if _row_matches(rule, seen, agent, signals):
            return rule
    return None


def better(a: CauseRule | None, b: CauseRule | None) -> CauseRule | None:
    """The row higher in the table (a type only moves up while an incident is open)."""
    if a is None:
        return b
    if b is None:
        return a
    return a if RULE_INDEX[a.id] <= RULE_INDEX[b.id] else b


# ---------------------------------------------------------------- likely cause text

MAX_MESSAGE: Final = 300


@dataclass(frozen=True)
class DetectionFacts:
    """What the `unknown` and `network` texts need from one detection."""

    id: str
    ts: str
    detector: str
    entity: str
    risk: float
    signals: tuple[tuple[str, float], ...]  # (feature, delta), strongest first


@dataclass
class SignalFacts:
    """What was seen of one signal on one entity during an incident (first-seen order, bounded)."""

    messages: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    containers: dict[str, int | None] = field(default_factory=dict)  # container -> last exit code
    nodes: list[str] = field(default_factory=list)
    detections: list[DetectionFacts] = field(default_factory=list)
    probes: dict[str, list[str]] = field(default_factory=dict)  # probe kind -> nodes it dropped on

    LIMIT = 20

    def add(
        self,
        *,
        message: str = "",
        image: str | None = None,
        container: str | None = None,
        exit_code: int | None = None,
        node: str | None = None,
        detection: DetectionFacts | None = None,
        probes: Iterable[str] = (),
    ) -> None:
        _add(self.messages, message.strip(), self.LIMIT)
        _add(self.images, image, self.LIMIT)
        _add(self.nodes, node, self.LIMIT)
        for probe in probes:
            if probe in self.probes or len(self.probes) < self.LIMIT:
                _add(self.probes.setdefault(probe, []), node, self.LIMIT)
        room = container in self.containers or len(self.containers) < self.LIMIT
        if container and room and (exit_code is not None or container not in self.containers):
            self.containers[container] = exit_code
        if detection is not None and all(d.id != detection.id for d in self.detections):
            self.detections.append(detection)
            del self.detections[: -self.LIMIT]


def _add(items: list[str], value: str | None, limit: int) -> None:
    if value and value not in items and len(items) < limit:
        items.append(value)


def _cut(text: str, limit: int = MAX_MESSAGE) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _join(values: Iterable[str], limit: int = 3) -> str:
    unique = sorted(set(values))
    shown = ", ".join(unique[:limit])
    return shown + (f" (+{len(unique) - limit} more)" if len(unique) > limit else "")


def _signal_text(feature: str, delta: float) -> str:
    direction = "rose" if delta > 0 else "fell" if delta < 0 else "changed"
    return f"{feature} {direction} by {abs(delta):.3g}"


PROBE_TEXT: Final[Mapping[str, str]] = {
    "dns": "DNS probes failed",
    "cross_node_pod": "cross-node pod probes dropped",
    "cross_node_host": "cross-node host probes dropped",
    "large_payload": "large-payload probes dropped",
}


def _network_detail(facts: Sequence[SignalFacts], *, scoped: bool = False) -> str:
    """Which probe kinds dropped, and on which nodes (DNS first: it names the likelier components).
    A node-scoped text leaves the nodes out: the text already names the node."""
    probes: dict[str, list[str]] = {}
    for f in facts:
        for probe, nodes in f.probes.items():
            probes.setdefault(probe, []).extend(n for n in nodes if n not in probes.get(probe, ()))
    parts = []
    for probe in sorted(probes, key=lambda p: (p != "dns", p)):
        label = PROBE_TEXT.get(probe, f"{probe.replace('_', '-')} probes dropped")
        nodes = probes[probe]
        parts.append(f"{label} on {_join(nodes, 5)}" if nodes and not scoped else label)
    if parts:
        return "; ".join(parts)
    if scoped:
        return "probes dropped"
    nodes = [n for f in facts for n in f.nodes]
    return f"probes dropped on {_join(nodes, 5)}" if nodes else ""


def _detail(rule: CauseRule, seen: Mapping[str, SignalFacts], *, scoped: bool = False) -> str:
    facts = [seen[s] for s in sorted(rule.signals & set(seen))]
    messages = [m for f in facts for m in f.messages if not _ignored(rule, m)]
    if rule.type == "image_pull":
        return _join(i for f in facts for i in f.images)
    if rule.type in ("oom", "crash_loop"):
        containers: dict[str, int | None] = {}
        for f in facts:
            for name, code in f.containers.items():
                containers[name] = code if code is not None else containers.get(name)
        parts = [
            f"container {name} exited with code {code}" if code is not None else f"container {name}"
            for name, code in sorted(containers.items())
        ]
        return "; ".join(parts[:3])
    if rule.type == "probe_failure":
        unhealthy = seen.get("Unhealthy")
        if unhealthy is not None and unhealthy.messages:
            return _cut(unhealthy.messages[0])
        names = sorted({c for f in facts for c in f.containers})
        return f"container {_join(names)} is running but not ready" if names else ""
    if rule.type in ("config_error", "unschedulable") or rule.id == "node_down.not_ready":
        return _cut(messages[0]) if messages else ""
    if rule.type == "node_pressure":
        return ", ".join(sorted(rule.signals & set(seen)))
    if rule.type == "network":
        return _network_detail(facts, scoped=scoped)
    if rule.type == "unknown":
        detections = [d for f in facts for d in f.detections]
        if not detections:
            return ""
        top = max(detections, key=lambda d: (d.risk, d.ts, d.id))
        signals = ", ".join(_signal_text(feature, delta) for feature, delta in top.signals[:3])
        return f"{signals} ({top.detector} on {top.entity}, risk {top.risk:.2f})"
    return ""


def describe(
    rule: CauseRule,
    seen: Mapping[str, SignalFacts],
    *,
    change_id: str | None = None,
    change_ts: str | None = None,
    change_manager: str | None = None,
    change_summary: Sequence[str] = (),
    scope: str | None = None,
) -> str:
    """The likely-cause text (data-formats §9, `likely_cause`): the row's text, what it is about,
    then the likely trigger change when there is one. `scope` names the node of a node-scoped
    `network` incident ("Pod network problem on worker-2: DNS probes failed")."""
    text = rule.likely_cause
    scoped = scope if rule.type == "network" and scope else None
    if scoped:
        text += f" on {scoped}"
    detail = _detail(rule, seen, scoped=scoped is not None)
    if detail:
        text += f": {detail}"
    if change_id:
        text += (
            f". Likely trigger: change {change_id} at {change_ts} by {change_manager or 'an unknown manager'}"
        )
        if change_summary:
            text += f" ({_cut('; '.join(change_summary[:2]), 200)})"
    return text


# ---------------------------------------------------------------- Kubernetes Event reasons


@dataclass(frozen=True)
class EventRule:
    """An Event reason (and message prefixes, lower-case) that is a signal; () = any message.

    With `contains` as well, the message must also contain one of those substrings.
    """

    reason: str
    signal: str
    prefixes: tuple[str, ...] = ()
    contains: tuple[str, ...] = ()


EVENT_RULES: Final[tuple[EventRule, ...]] = (
    EventRule("FailedScheduling", "Unschedulable"),
    EventRule("Unhealthy", "Unhealthy"),
    EventRule("Failed", "ErrImagePull", ("failed to pull image", "error: errimagepull")),
    EventRule("Failed", "ImagePullBackOff", ("error: imagepullbackoff",)),
    EventRule("BackOff", "ImagePullBackOff", ("back-off pulling image",)),
    EventRule("Failed", "ErrImageNeverPull", ("error: errimageneverpull",)),
    EventRule("Failed", "InvalidImageName", ("error: invalidimagename",)),
    EventRule("InspectFailed", "InvalidImageName"),
    EventRule("BackOff", "CrashLoopBackOff", ("back-off restarting failed container",)),
    EventRule(
        "Failed",
        "CreateContainerConfigError",
        ("error: ",),
        ("configmap", "secret", "couldn't find key"),
    ),
)


def event_signal(reason: str, message: str) -> str | None:
    """The signal an Event stands for, or None when it is evidence only."""
    text = message.strip().lower()
    for rule in EVENT_RULES:
        if rule.reason != reason:
            continue
        if rule.prefixes and not text.startswith(rule.prefixes):
            continue
        if rule.contains and not any(c in text for c in rule.contains):
            continue
        return rule.signal
    return None


# ---------------------------------------------------------------- likely trigger changes

# Container fields per kind of change. `None` stands for a whole container added or removed (the
# field path ends at `containers[name]`) and for a whole container list replaced.
_IMAGE: Final = frozenset({None, "image"})
_CONFIG: Final = _IMAGE | {
    "command",
    "args",
    "env",
    "envFrom",
    "volumeMounts",
    "securityContext",
    "workingDir",
}
_PROBE: Final = _CONFIG | {"readinessProbe", "livenessProbe", "startupProbe", "ports"}


@dataclass(frozen=True)
class ChangeKind:
    """Which change records can be a row family's likely trigger (data-formats §9).

    - `container_fields`: container fields (`containers[web].image` -> "image"); None = the whole
      container or container list;
    - `pod_fields`: pod-spec or workload field patterns (regular expressions over §8 `fields`);
    - `configmaps`: a change to a ConfigMap the pods reference counts;
    - `nodes`: a Node record that narrows where pods fit counts (`links.narrows_scheduling`: a
      cordon, a taint added, a label removed or changed, a delete; never an uncordon, a taint
      removed, a label added or a create);
    - `category`: any record of this §8 category counts;
    - `workload_create`: the create of the entity itself counts.
    """

    container_fields: frozenset[str | None] = frozenset()
    pod_fields: tuple[re.Pattern[str], ...] = ()
    configmaps: bool = False
    nodes: bool = False
    category: str | None = None
    workload_create: bool = True


_VOLUMES: Final = re.compile(r"(^|\.)volumes([.\[]|$)")
_SCHEDULING: Final = re.compile(
    r"(^|\.)(nodeSelector|affinity|tolerations|topologySpreadConstraints|priorityClassName|"
    r"schedulerName|nodeName)([.\[]|$)"
)
_REPLICAS: Final = re.compile(r"^spec\.replicas$")
_RESOURCES_FIELD: Final = "resources"

CHANGE_KINDS: Final[Mapping[str, ChangeKind]] = {
    "image": ChangeKind(container_fields=_IMAGE),
    "config": ChangeKind(container_fields=_CONFIG, pod_fields=(_VOLUMES,), configmaps=True),
    "resources": ChangeKind(
        container_fields=_CONFIG | {_RESOURCES_FIELD}, pod_fields=(_VOLUMES,), configmaps=True
    ),
    "probe": ChangeKind(container_fields=_PROBE, pod_fields=(_VOLUMES,), configmaps=True),
    "scheduling": ChangeKind(
        container_fields=frozenset({_RESOURCES_FIELD}),
        pod_fields=(_SCHEDULING, _REPLICAS),
        nodes=True,
    ),
    "network": ChangeKind(category="network", workload_create=False),
}

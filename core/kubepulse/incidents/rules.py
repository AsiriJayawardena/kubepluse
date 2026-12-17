"""The cause-rule table (data-formats §9, "Cause rules") as plain data, and the matching that reads it.

`RULES` is matched in order: the first row matched by any of an entity's own signals names the type,
the likely cause and the confidence. A row matches when:

- one of its `signals` was seen on the entity;
- when it lists `messages`, a message of one of those signals contains one of them (case-insensitive);
- when it lists `agent` states, the node's agent was in one of them (`silent` once `AgentSilent` was
  seen during the incident, else the agent's current state);
- when `only` is set (the `agent_problem` row), every signal of the entity is one of its `signals`.

A row whose `type` is None is not an incident: `agent_problem` (KubePulse's own agent is silent on a
`Ready` node) sits before `unknown`, so such a node never opens a spurious user incident.

`EVENT_RULES` maps Kubernetes Event reasons (and message prefixes) to the same signal names, so an
Event and a container status that say the same thing are matched by the same row.

`CHANGE_KINDS` names, per row family, which change records (data-formats §8) can be the likely
trigger: field-path patterns over a record's `fields`, plus whole-object kinds.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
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

# Signals of one family are one signal for timing (Continuity): an image pull alternates between
# ErrImagePull and ImagePullBackOff, and must still hold for `openAfterSeconds`.
FAMILIES: Final[Mapping[str, str]] = {
    "ErrImagePull": "image",
    "ImagePullBackOff": "image",
    "ErrImageNeverPull": "image",
    "InvalidImageName": "image",
    "CrashLoopBackOff": "crash",
    "OOMKilled": "oom",
    "CreateContainerConfigError": "config",
    "ContainerNotReady": "notready",
    "PodNotReady": "notready",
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
    agent: frozenset[str] | None = None  # agent states the row needs (node rows)
    change: str | None = None  # a CHANGE_KINDS key: which changes can be the likely trigger
    only: bool = False  # every signal of the entity must be one of `signals`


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
        change="config",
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
        "The node is down or its kubelet stopped reporting (no agent on the node to tell which)",
        0.6,
        0.6,
        agent=frozenset({"missing"}),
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
    if rule.messages:
        texts = [m.lower() for signal in sorted(present) for m in seen[signal]]
        return any(needle in text for text in texts for needle in rule.messages)
    return True


def classify(seen: Mapping[str, Sequence[str]], *, agent: str | None = None) -> CauseRule | None:
    """The first row matched by the signals seen on one entity (signal name -> its messages).

    `agent` is the node's agent state for the node rows (`silent`, `reporting` or `missing`; None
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
    - `nodes`: a Node record other than a kubelet version change counts;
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

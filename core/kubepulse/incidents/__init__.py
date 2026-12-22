"""Incidents: rules, lifecycle, rollbacks and evidence packs (data-formats §9, ADR-0009).

A pure library: no cluster, store or clock access. Core's incident controller (leader only) builds
the inputs from the cluster cache, the Events store, the heartbeat tracker, the change journal and
the detection store, then:

1. `IncidentEngine(IncidentConfig.from_settings(...))`, then `restore(stored incidents)` once;
2. every 15 s, `evaluate(now, Inputs(...))` (in a worker thread) gives `EvaluationResult.updates`
   (`opened`, `updated`, `resolved`, `reopened`) to store and announce, and `agent_problems` to
   report as findings;
3. on request, `build_incident_pack(incident, ...)` gives the I/E/S/C/L/D/G/K items for an analysis,
   and `compute_rollback(change)` the reverse patch of a linked change.

Modules: `model` (Incident and parts), `signals` (inputs, parsers, observations), `rules` (the
cause-rule table as data, Event reasons, likely-cause text), `links` (change and finding links,
the likely trigger change), `engine` (the state machine), `rollback`, `pack`.
"""

from kubepulse.incidents.engine import EvaluationResult, IncidentConfig, IncidentEngine, Inputs
from kubepulse.incidents.model import (
    FORMAT,
    Affected,
    AgentProblem,
    Cause,
    Incident,
    IncidentUpdate,
    Maintenance,
    Trigger,
)
from kubepulse.incidents.pack import IncidentPack, build_incident_pack
from kubepulse.incidents.rollback import Rollback, compute_rollback
from kubepulse.incidents.rules import RULES, CauseRule, classify
from kubepulse.incidents.signals import (
    ActiveRollout,
    Condition,
    ContainerStatus,
    DetectionRecord,
    EventRecord,
    LogTemplate,
    NodeState,
    PodState,
    WorkloadState,
    detection_from_dict,
    event_from_object,
    node_from_object,
    pod_from_object,
    resolve_workload,
    workload_from_object,
)

__all__ = [
    "FORMAT",
    "RULES",
    "ActiveRollout",
    "Affected",
    "AgentProblem",
    "Cause",
    "CauseRule",
    "Condition",
    "ContainerStatus",
    "DetectionRecord",
    "EvaluationResult",
    "EventRecord",
    "Incident",
    "IncidentConfig",
    "IncidentEngine",
    "IncidentPack",
    "IncidentUpdate",
    "Inputs",
    "LogTemplate",
    "Maintenance",
    "NodeState",
    "PodState",
    "Rollback",
    "Trigger",
    "WorkloadState",
    "build_incident_pack",
    "classify",
    "compute_rollback",
    "detection_from_dict",
    "event_from_object",
    "node_from_object",
    "pod_from_object",
    "resolve_workload",
    "workload_from_object",
]

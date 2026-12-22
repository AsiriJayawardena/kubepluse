"""Planned maintenance (data-formats §9, Lifecycle "Planned maintenance"; option A, 2026-12-22).

An incident whose signals started while its nodes were cordoned by a user, or cordoned by anyone
while the node is in the watched rollout, opens as usual: tagged, its severity one level lower until
`openAfterSeconds` after the maintenance ended, its likely cause marked, its cordon linked. It is
never suppressed. Covered:

- the S15 drain with the pinned StatefulSet pod Pending past openAfterSeconds: tagged, severity
  lowered, the cordon linked (and the likely trigger, as the trigger rules pick it); `until` follows
  the uncordon; the lowered peak stays when the problem ends with the maintenance;
- the cap lifts when the problem outlives the maintenance (severity rises to the rule's);
- the same Pending pod without a cordon: a normal incident;
- a node outage on a node nobody cordoned, on a node cordoned only after it went down, or with only
  another node cordoned: never tagged;
- a planned reboot of a cordoned node: a `node_down` incident during maintenance, its pods rolled up;
- a controller-made cordon: not planned maintenance, unless the node is in the watched rollout;
- a cordon made long before the incident counts through the node's history (`node_changes`);
- the tag survives a restore (a leader change) and is never cleared; the document round trips;
- review 2026-12-22 M1: only managers in `humanManagers` count outside a rollout (autoscaler, draino
  and other automation cordons are not tagged; kubectl, k9s, Lens are), and a cordon after the node
  already failed (Ready, a pressure or node-problem-detector condition, a silent agent) never counts;
- m1: the cap lifts when the incident spreads to a node outside `maintenance.nodes`, after
  `maxAgeHours`, or when the watched rollout recommends pause or investigate; a workload failing on
  two nodes with one cordoned is not tagged; a several-node maintenance keeps its cap after a restore;
- nit 6: the likely trigger is the same at the opening evaluation and every later one.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from incidentfixtures import (
    KUBECTL,
    NOT_READY_UNKNOWN,
    VM_KEY,
    at,
    cordon_by,
    cordon_state,
    drain_records,
    node,
    node_state,
    pod,
    pods,
    s15_vm_pod,
    ts,
)
from kubepulse.incidents import (
    ActiveRollout,
    Condition,
    EvaluationResult,
    Incident,
    IncidentConfig,
    IncidentEngine,
    IncidentUpdate,
    Inputs,
    Maintenance,
    WorkloadState,
)
from kubepulse.incidents.model import parse_time

STEP = 15
NOTE = " (during planned maintenance on worker-2)"
NEVER = 10**6


def run(
    engine: IncidentEngine, inputs_at: Callable[[int], Inputs], start: int, end: int
) -> list[tuple[int, EvaluationResult]]:
    return [(t, engine.evaluate(at(t), inputs_at(t))) for t in range(start, end + 1, STEP)]


def updates(results: list[tuple[int, EvaluationResult]]) -> list[tuple[int, IncidentUpdate]]:
    return [(t, u) for t, r in results for u in r.updates]


def opened(results: list[tuple[int, EvaluationResult]]) -> tuple[int, Incident]:
    found = [(t, u.incident) for t, u in updates(results) if u.kind == "opened"]
    assert len(found) == 1, found
    return found[0]


def made_by(records: Sequence[Any], t: int) -> list[Any]:
    """The records that exist at T0 + t (the journal holds nothing from the future)."""
    return [r for r in records if (parse_time(r.ts) or at(NEVER)) <= at(t)]


def vm_inputs(
    records: Sequence[Any],
    *,
    cordoned: Callable[[int], bool],
    scheduled_at: int,
    ready_at: int,
    rollout: ActiveRollout | None = None,
    node_changes: Callable[[str], Sequence[Any]] | None = None,
) -> Callable[[int], Inputs]:
    """The S15 control on kind: `kubepulse-vm-0` (its volume pinned to worker-2) evicted by the drain
    at 15 s, re-created at 35 s and Pending until `scheduled_at`, Ready at `ready_at`. One replica,
    none available from the eviction until Ready, so the rule's severity is `critical`."""

    def inputs(t: int) -> Inputs:
        worker2 = cordon_state("worker-2", rv="65", unschedulable=cordoned(t), taint=False, managed=[])
        available = 0 if 15 <= t < ready_at else 1
        return Inputs(
            pods=pods(s15_vm_pod(t, scheduled_at=scheduled_at, ready_at=ready_at)),
            nodes=[
                node_state(node("cp-1", control_plane=True)),
                node_state(node("worker-1")),
                node_state(worker2),
            ],
            workloads={VM_KEY: WorkloadState(VM_KEY, 1, available)},
            changes=made_by(records, t),
            rollout=rollout,
            node_changes=node_changes,
        )

    return inputs


# ---------------------------------------------------------------- the S15 drain: tagged, lowered, linked


def test_s15_drain_with_a_pod_stuck_past_open_after_is_tagged_lowered_and_links_the_cordon() -> None:
    cordon, taint, uncordon, _ = drain_records(cordon_s=0, uncordon_s=240)
    assert (cordon.actor, uncordon.actor) == ("user", "user")
    inputs = vm_inputs(
        drain_records(cordon_s=0, uncordon_s=240),
        cordoned=lambda t: 0 <= t < 240,
        scheduled_at=240,
        ready_at=270,
    )
    results = run(IncidentEngine(), inputs, 15, 1500)
    t_open, incident = opened(results)
    assert t_open == 165  # Pending since 35 s, held openAfterSeconds: reported, never suppressed
    assert (incident.entity_key, incident.type) == (VM_KEY, "unschedulable")
    assert incident.during_maintenance is True
    assert incident.maintenance == Maintenance(
        node="worker-2", change_id=cordon.id, since=ts(0), manager="kubectl.exe", until=None, rollout_id=None
    )
    assert incident.severity == "high"  # none available is critical; one level lower during maintenance
    assert incident.likely_cause.endswith(NOTE)
    assert "volume node affinity conflict" in incident.likely_cause
    assert cordon.id in incident.linked_changes
    assert taint.id in incident.linked_changes
    assert incident.cause.change_id == cordon.id  # the trigger rules pick the cordon for a Pending pod

    ups = updates(results)
    ended = [(t, u) for t, u in ups if u.kind == "updated" and "maintenance" in u.fields]
    assert ended[0][0] == 240  # the uncordon
    assert ended[0][1].incident.maintenance is not None
    assert ended[0][1].incident.maintenance.until == ts(240)
    # The pod was Ready 30 s after the uncordon, inside the cap: the lowered peak stays.
    assert {u.incident.severity for _, u in ups} == {"high"}
    assert all(u.incident.during_maintenance for _, u in ups)
    (resolved,) = [u.incident for _, u in ups if u.kind == "resolved"]
    assert resolved.maintenance is not None
    assert resolved.maintenance.until == ts(240)
    assert resolved.likely_cause.endswith(NOTE)


def test_the_cap_lifts_when_the_problem_outlives_the_maintenance() -> None:
    """Uncordoned at 240 but still Pending: at 240 + openAfterSeconds it is an outage, at full severity."""
    inputs = vm_inputs(
        drain_records(cordon_s=0, uncordon_s=240),
        cordoned=lambda t: 0 <= t < 240,
        scheduled_at=NEVER,
        ready_at=NEVER,
    )
    results = run(IncidentEngine(), inputs, 15, 600)
    _, incident = opened(results)
    assert incident.severity == "high"
    raised = [(t, u.incident) for t, u in updates(results) if "severity" in u.fields]
    assert [(t, i.severity) for t, i in raised] == [(360, "critical")]
    assert raised[0][1].during_maintenance is True  # the tag stays for the incident's life
    assert raised[0][1].likely_cause.endswith(NOTE)


def test_the_same_stuck_pod_without_a_cordon_is_a_normal_incident() -> None:
    inputs = vm_inputs((), cordoned=lambda t: False, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(), inputs, 15, 300))
    assert incident.type == "unschedulable"
    assert incident.during_maintenance is False
    assert incident.maintenance is None
    assert incident.severity == "critical"
    assert "planned maintenance" not in incident.likely_cause
    assert incident.to_dict()["during_maintenance"] is False
    assert incident.to_dict()["maintenance"] is None


# ---------------------------------------------------------------- node incidents


def outage_inputs(
    records: Sequence[Any], *, cordoned: Callable[[str, int], bool], down_at: int, up_at: int, silent_at: int
) -> Callable[[int], Inputs]:
    """worker-2 stops reporting (agent silent from `silent_at`, Ready Unknown from `down_at`) until
    `up_at`; a web pod and kube-proxy run on it."""

    def inputs(t: int) -> Inputs:
        down = down_at <= t < up_at
        silent = silent_at <= t < up_at

        def state(name: str, raw: dict[str, Any], **agent: Any) -> Any:
            if cordoned(name, t):
                raw["spec"]["unschedulable"] = True
            return node_state(raw, **agent)

        worker2 = node(
            "worker-2",
            ready="Unknown" if down else "True",
            since=ts(down_at) if down else ts(-86400),
            **(NOT_READY_UNKNOWN if down else {}),
        )
        return Inputs(
            pods=pods(
                pod("web-6d5f8c7b9-aaaaa", namespace="s15", owner="web", template_hash="6d5f8c7b9"),
                pod(
                    "web-6d5f8c7b9-bbbbb",
                    namespace="s15",
                    owner="web",
                    template_hash="6d5f8c7b9",
                    node="worker-2",
                    ready=not down,
                    ready_since=ts(down_at) if down else None,
                ),
                pod(
                    "kube-proxy-k2x9z",
                    namespace="kube-system",
                    owner="kube-proxy",
                    owner_kind="DaemonSet",
                    node="worker-2",
                    ready=not down,
                    ready_since=ts(down_at) if down else None,
                ),
            ),
            nodes=[
                state("cp-1", node("cp-1", control_plane=True)),
                state("worker-1", node("worker-1")),
                state(
                    "worker-2",
                    worker2,
                    agent="silent" if silent else "reporting",
                    agent_since=ts(silent_at) if silent else None,
                ),
            ],
            workloads={
                "apps/Deployment/s15/web": WorkloadState("apps/Deployment/s15/web", 2, 1 if down else 2)
            },
            changes=made_by(records, t),
        )

    return inputs


@pytest.mark.parametrize(
    ("records", "cordoned"),
    [
        ((), lambda name, t: False),
        (drain_records("worker-1", cordon_s=0, uncordon_s=NEVER)[:2], lambda name, t: name == "worker-1"),
        (
            drain_records("worker-2", cordon_s=100, uncordon_s=NEVER)[:2],
            lambda name, t: name == "worker-2" and t >= 100,
        ),
    ],
    ids=["nobody-cordoned", "another-node-cordoned", "cordoned-after-it-went-down"],
)
def test_a_node_outage_on_a_node_nobody_cordoned_first_is_never_tagged(
    records: Sequence[Any], cordoned: Callable[[str, int], bool]
) -> None:
    inputs = outage_inputs(records, cordoned=cordoned, down_at=45, up_at=NEVER, silent_at=30)
    results = run(IncidentEngine(), inputs, 15, 600)
    assert {u.incident.entity_key for _, u in updates(results)} == {"/Node//worker-2"}
    _, incident = opened(results)
    assert incident.type == "node_down"
    assert incident.maintenance is None
    assert incident.severity == "high"
    assert "planned maintenance" not in incident.likely_cause
    assert all(not u.incident.during_maintenance for _, u in updates(results))


def test_a_planned_reboot_of_a_cordoned_node_is_a_node_down_incident_during_maintenance() -> None:
    """Cordon and drain at 0, reboot at 290 (the agent stops first), back at 600, uncordon at 700."""
    records = drain_records("worker-2", cordon_s=0, uncordon_s=700)
    inputs = outage_inputs(
        records,
        cordoned=lambda name, t: name == "worker-2" and 0 <= t < 700,
        down_at=300,
        up_at=600,
        silent_at=290,
    )
    results = run(IncidentEngine(), inputs, 15, 1500)
    _, incident = opened(results)
    assert (incident.entity_key, incident.type) == ("/Node//worker-2", "node_down")
    assert incident.maintenance is not None
    assert (incident.maintenance.node, incident.maintenance.change_id) == ("worker-2", records[0].id)
    assert incident.severity == "medium"  # high on a worker, one level lower
    assert incident.likely_cause.endswith(NOTE)
    assert "/Pod/kube-system/kube-proxy-k2x9z" in incident.affected.pod_keys  # its pods roll up
    assert records[0].id in incident.linked_changes
    assert incident.cause.change_id is None  # node_down names no change: the cordon is context only
    ups = updates(results)
    final = ups[-1][1].incident
    assert final.state == "resolved"
    assert final.maintenance is not None
    assert final.maintenance.until == ts(700)
    assert {u.incident.severity for _, u in ups} == {"medium"}


# ---------------------------------------------------------------- who cordoned


@pytest.mark.parametrize("in_rollout", [False, True], ids=["no-rollout", "watched-rollout"])
def test_a_controller_cordon_counts_only_for_a_node_in_the_watched_rollout(in_rollout: bool) -> None:
    """A cordon by a manager in `controllerManagers` (an autoscaler's scale-down) is no plan, unless the
    node is in the rollout core is watching (either cohort): managed upgrades cordon through one."""
    cordon = cordon_by("cluster-autoscaler", at_s=0, controller=True)
    assert cordon.actor == "controller"
    rollout = (
        ActiveRollout("r_000000000001", frozenset({"cp-1"}), frozenset({"cp-1", "worker-1", "worker-2"}))
        if in_rollout
        else None
    )
    inputs = vm_inputs(
        [cordon], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER, rollout=rollout
    )
    _, incident = opened(run(IncidentEngine(), inputs, 15, 300))
    assert incident.cause.change_id == cordon.id  # still the likely trigger, whoever made it
    if in_rollout:
        assert incident.maintenance == Maintenance(
            node="worker-2",
            change_id=cordon.id,
            since=ts(0),
            manager="cluster-autoscaler",
            until=None,
            rollout_id="r_000000000001",
        )
        assert incident.severity == "high"
        assert incident.during_rollout is None  # worker-2 is not in the upgraded cohort yet
    else:
        assert incident.maintenance is None
        assert incident.severity == "critical"


def test_a_rollout_context_lists_both_cohorts_as_its_nodes() -> None:
    rollout = ActiveRollout.from_context(
        {"rollout_id": "r_x", "ended_at": None, "cohorts": {"upgraded": ["cp-1"], "pending": ["worker-1"]}}
    )
    assert rollout is not None
    assert rollout.upgraded == frozenset({"cp-1"})
    assert rollout.nodes == frozenset({"cp-1", "worker-1"})


def test_a_cordon_made_long_before_the_incident_counts_through_the_nodes_history() -> None:
    """Cordoned two hours before the reboot: outside the linked-change window, so the engine asks for
    the node's own records, once, when the incident opens."""
    cordon = drain_records("worker-2", cordon_s=-7200, uncordon_s=NEVER)[0]
    calls: list[str] = []

    def node_changes(key: str) -> list[Any]:
        calls.append(key)
        return [cordon.document()]

    base = outage_inputs(
        (), cordoned=lambda name, t: name == "worker-2", down_at=45, up_at=NEVER, silent_at=30
    )

    def inputs(t: int) -> Inputs:
        current = base(t)
        return Inputs(
            pods=current.pods,
            nodes=current.nodes,
            workloads=current.workloads,
            node_changes=node_changes,
        )

    _, incident = opened(run(IncidentEngine(), inputs, 15, 600))
    assert incident.maintenance is not None
    assert (incident.maintenance.change_id, incident.maintenance.since) == (cordon.id, ts(-7200))
    assert cordon.id in incident.linked_changes
    assert calls == ["/Node//worker-2"]


def test_a_node_that_is_no_longer_cordoned_without_a_record_of_the_end_is_not_counted() -> None:
    """The journal holds the cordon but not the uncordon (made while no core replica watched): the end
    is unknown, so nothing is tagged."""
    cordon = drain_records("worker-2", cordon_s=-60, uncordon_s=NEVER)[0]
    inputs = vm_inputs([cordon], cordoned=lambda t: False, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(), inputs, 15, 300))
    assert incident.maintenance is None


# ---------------------------------------------------------------- stable across a leader change


def test_the_tag_survives_a_restore_and_is_never_cleared() -> None:
    cordon = drain_records(cordon_s=0, uncordon_s=240)[0]
    inputs = vm_inputs(
        drain_records(cordon_s=0, uncordon_s=240),
        cordoned=lambda t: 0 <= t < 240,
        scheduled_at=240,
        ready_at=270,
    )
    first = IncidentEngine()
    results = run(first, inputs, 15, 180)
    (stored,) = [i.to_dict() for i in results[-1][1].open]
    assert stored["during_maintenance"] is True
    assert stored["maintenance"]["change_id"] == cordon.id
    assert Incident.from_dict(stored).to_dict() == stored

    second = IncidentEngine()  # the next leader
    second.restore([stored])
    later = run(second, inputs, 195, 1500)
    ups = updates(later)
    assert [u.kind for _, u in ups if u.kind in ("opened", "reopened")] == []
    assert all(u.incident.id == stored["id"] and u.incident.during_maintenance for _, u in ups)
    until = [u.incident.maintenance.until for _, u in ups if u.incident.maintenance is not None]
    assert until[-1] == ts(240)
    assert {u.incident.severity for _, u in ups} == {"high"}


def test_a_maintenance_object_without_a_node_change_or_time_reads_as_none() -> None:
    assert Maintenance.from_dict(None) is None
    assert Maintenance.from_dict({"node": "worker-2", "change_id": "c_1"}) is None
    assert Maintenance.from_dict({"node": "", "change_id": "c_1", "since": ts(0)}) is None
    old = {  # stored before `nodes` existed: reads as [node]
        "node": "worker-2",
        "change_id": "c_1",
        "manager": "kubectl",
        "since": ts(0),
        "until": None,
        "rollout_id": None,
    }
    parsed = Maintenance.from_dict(old)
    assert parsed is not None
    assert parsed.nodes == ("worker-2",)
    full = {**old, "nodes": ["worker-1", "worker-2"]}
    assert parsed.to_dict() == {**old, "nodes": ["worker-2"]}
    again = Maintenance.from_dict(full)
    assert again is not None
    assert again.to_dict() == full
    assert Maintenance(node="worker-2", change_id="c_1", since=ts(0)).nodes == ("worker-2",)


# ---------------------------------------------------------------- review M1: who cordoned, and when

AUTOMATION = [
    "cluster-autoscaler",
    "karpenter",
    "draino",
    "node-healthcheck-operator",
    "kured",
    "aks-node-repair",
]
HUMANS = [
    "kubectl",
    KUBECTL,
    "kubectl-cordon",
    "kubectl-client-side-apply",
    "KUBECTL-edit",
    "k9s",
    "Lens",
    "openlens",
    "kubernetes-dashboard",
]


@pytest.mark.parametrize("manager", AUTOMATION)
def test_an_automation_cordon_outside_a_rollout_is_not_planned_maintenance(manager: str) -> None:
    """Not in `controllerManagers`, so its actor is `user`; still no plan: only the human-operated tools
    in `humanManagers` count, so an unlisted manager fails safe to a full-severity incident."""
    cordon = cordon_by(manager, at_s=0, controller=False)
    assert cordon.actor == "user"
    inputs = vm_inputs([cordon], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(), inputs, 15, 300))
    assert incident.cause.change_id == cordon.id  # still the likely trigger
    assert incident.maintenance is None
    assert incident.severity == "critical"


@pytest.mark.parametrize("manager", HUMANS)
def test_a_cordon_made_with_a_human_operated_tool_is_planned_maintenance(manager: str) -> None:
    cordon = cordon_by(manager, at_s=0, controller=False)
    inputs = vm_inputs([cordon], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(), inputs, 15, 300))
    assert incident.maintenance is not None
    assert incident.maintenance.manager == manager
    assert incident.severity == "high"


def test_human_managers_are_configurable_and_a_listed_tool_still_needs_the_user_actor() -> None:
    draino = cordon_by("draino", at_s=0, controller=False)
    listed = IncidentConfig(human_managers=("drain?",))
    inputs = vm_inputs([draino], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(listed), inputs, 15, 300))
    assert incident.maintenance is not None
    kubectl = cordon_by("kubectl", at_s=0, controller=False)
    inputs = vm_inputs([kubectl], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(IncidentConfig(human_managers=())), inputs, 15, 300))
    assert incident.maintenance is None
    as_controller = cordon_by("kubectl", at_s=0, controller=True)  # someone listed kubectl as a controller
    inputs = vm_inputs([as_controller], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)
    _, incident = opened(run(IncidentEngine(), inputs, 15, 300))
    assert incident.maintenance is None


def test_the_config_reads_incidents_maintenance_and_defaults_without_it() -> None:
    timers = {"open_after_seconds": 120, "resolve_after_minutes": 10, "change_lookback_minutes": 30}
    bare = IncidentConfig.from_settings(SimpleNamespace(**timers))
    assert bare.human_managers == IncidentConfig().human_managers
    assert bare.maintenance_max_age_hours == 24
    given = IncidentConfig.from_settings(
        SimpleNamespace(**timers, maintenance=SimpleNamespace(human_managers=["oc"], max_age_hours=6))
    )
    assert (given.human_managers, given.maintenance_max_age_hours) == (("oc",), 6)
    assert given.human_manager("OC")
    assert not given.human_manager("oc-adm")
    assert not given.human_manager(None)


def npd_outage(
    records: Sequence[Any], *, condition: str | None, condition_since: int
) -> Callable[[int], Inputs]:
    """worker-2: `condition` True since `condition_since` (node-problem-detector, or a pressure), a
    cordon at 0, the kubelet and the agent stop at 40."""
    base = outage_inputs(
        records, cordoned=lambda name, t: name == "worker-2" and t >= 0, down_at=40, up_at=NEVER, silent_at=40
    )

    def inputs(t: int) -> Inputs:
        current = base(t)
        if condition is None:
            return current
        problem = Condition(
            condition, "True", "Problem", "reported by node-problem-detector", ts(condition_since)
        )
        nodes = [
            dataclasses.replace(n, conditions=(*n.conditions, problem)) if n.name == "worker-2" else n
            for n in current.nodes
        ]
        return dataclasses.replace(current, nodes=nodes)

    return inputs


@pytest.mark.parametrize(
    ("manager", "condition", "tagged"),
    [
        (KUBECTL, None, True),  # the control: a person's cordon of a healthy node, then a reboot
        (KUBECTL, "KernelDeadlock", False),
        (KUBECTL, "DiskPressure", False),
        ("draino", None, False),
        ("draino", "KernelDeadlock", False),
    ],
    ids=["kubectl-healthy", "kubectl-after-npd", "kubectl-after-pressure", "draino", "draino-after-npd"],
)
def test_a_cordon_after_the_node_reported_a_problem_is_never_planned_maintenance(
    manager: str, condition: str | None, tagged: bool
) -> None:
    """The review's case: node-problem-detector reports, draino cordons, the kubelet goes NotReady
    40 s later. The `node_down` incident keeps its full severity."""
    cordon = cordon_by(manager, at_s=0, controller=False)
    results = run(IncidentEngine(), npd_outage([cordon], condition=condition, condition_since=-30), 15, 600)
    node_incidents = [u.incident for _, u in updates(results) if u.incident.entity_key == "/Node//worker-2"]
    assert node_incidents
    assert node_incidents[0].type == "node_down"
    if tagged:
        assert all(i.maintenance is not None for i in node_incidents)
        assert node_incidents[0].severity == "medium"
    else:
        assert all(i.maintenance is None for i in node_incidents)
        assert {i.severity for i in node_incidents} == {"high"}


@pytest.mark.parametrize(
    ("down_at", "silent_at"), [(-30, -30), (60, -10)], ids=["not-ready-before", "agent-silent-before"]
)
def test_a_cordon_of_a_node_that_had_already_failed_is_not_planned_maintenance(
    down_at: int, silent_at: int
) -> None:
    records = drain_records("worker-2", cordon_s=0, uncordon_s=NEVER)[:2]
    inputs = outage_inputs(
        records,
        cordoned=lambda name, t: name == "worker-2" and t >= 0,
        down_at=down_at,
        up_at=NEVER,
        silent_at=silent_at,
    )
    results = run(IncidentEngine(), inputs, 15, 600)
    node_incidents = [u.incident for _, u in updates(results) if u.incident.entity_key == "/Node//worker-2"]
    assert node_incidents
    assert all(i.maintenance is None for i in node_incidents)


# ---------------------------------------------------------------- review m1: the cap ends with its reason

WEB = "apps/Deployment/s15/web"
WEB_PODS = (
    ("web-6d5f8c7b9-aaaaa", "worker-2"),
    ("web-6d5f8c7b9-bbbbb", "worker-1"),
    ("web-6d5f8c7b9-ccccc", "worker-1"),
)


def crash_inputs(
    records: Sequence[Any], *, cordoned: Sequence[str], failing: Callable[[str, int], bool]
) -> Callable[[int], Inputs]:
    """Three web replicas (one on worker-2, two on worker-1); `failing(pod, t)` puts one in
    CrashLoopBackOff. The nodes in `cordoned` are cordoned from 0."""

    def inputs(t: int) -> Inputs:
        raws = []
        bad_count = 0
        for name, node_name in WEB_PODS:
            bad = failing(name, t)
            bad_count += bad
            raws.append(
                pod(
                    name,
                    namespace="s15",
                    owner="web",
                    template_hash="6d5f8c7b9",
                    node=node_name,
                    ready=not bad,
                    running=not bad,
                    waiting=("CrashLoopBackOff", "back-off 40s restarting failed container=web")
                    if bad
                    else None,
                    last=("Error", 1, ts(10)) if bad else None,
                    restarts=3 if bad else 0,
                    ready_since=ts(15) if bad else None,
                )
            )
        nodes = [node_state(node("cp-1", control_plane=True))] + [
            node_state(
                cordon_state(n, rv="65", unschedulable=n in cordoned and t >= 0, taint=False, managed=[])
            )
            for n in ("worker-1", "worker-2")
        ]
        return Inputs(
            pods=pods(*raws),
            nodes=nodes,
            workloads={WEB: WorkloadState(WEB, 3, 3 - bad_count)},
            changes=made_by(records, t),
        )

    return inputs


def test_a_workload_failing_on_two_nodes_with_one_cordoned_is_not_tagged() -> None:
    cordon = cordon_by(KUBECTL, at_s=0, controller=False)
    inputs = crash_inputs(
        [cordon], cordoned=["worker-2"], failing=lambda name, t: t >= 15 and not name.endswith("ccccc")
    )
    _, incident = opened(run(IncidentEngine(), inputs, 15, 400))
    assert incident.entity_key == WEB
    assert set(incident.affected.nodes) == {"worker-1", "worker-2"}
    assert incident.maintenance is None
    assert incident.severity == "high"  # one of three available


def test_an_incident_that_spreads_beyond_the_maintenance_loses_the_cap_and_keeps_the_tag() -> None:
    cordon = cordon_by(KUBECTL, at_s=0, controller=False)
    inputs = crash_inputs(
        [cordon],
        cordoned=["worker-2"],
        failing=lambda name, t: (name.endswith("aaaaa") and t >= 15) or (name.endswith("bbbbb") and t >= 405),
    )
    results = run(IncidentEngine(), inputs, 15, 900)
    _, incident = opened(results)
    assert incident.maintenance is not None
    assert incident.maintenance.nodes == ("worker-2",)
    assert incident.severity == "low"  # two of three available is medium, one level lower
    raised = [(t, u.incident) for t, u in updates(results) if "severity" in u.fields]
    assert [(t, i.severity) for t, i in raised] == [(405, "high")]  # one of three, at full severity
    assert raised[0][1].during_maintenance is True
    assert set(raised[0][1].affected.nodes) == {"worker-1", "worker-2"}


def test_a_maintenance_of_several_nodes_keeps_its_cap_across_a_restore() -> None:
    records = [
        cordon_by(KUBECTL, "worker-1", at_s=0, controller=False),
        cordon_by(KUBECTL, at_s=0, controller=False),
    ]
    inputs = crash_inputs(
        records,
        cordoned=["worker-1", "worker-2"],
        failing=lambda name, t: t >= 15 and not name.endswith("ccccc"),
    )
    first = IncidentEngine()
    results = run(first, inputs, 15, 300)
    _, incident = opened(results)
    assert incident.maintenance is not None
    assert (incident.maintenance.node, incident.maintenance.nodes) == ("worker-1", ("worker-1", "worker-2"))
    assert incident.severity == "medium"  # high, one level lower
    (stored,) = [i.to_dict() for i in results[-1][1].open]
    assert stored["maintenance"]["nodes"] == ["worker-1", "worker-2"]

    second = IncidentEngine()
    second.restore([stored])
    later = run(second, inputs, 315, 900)
    assert {u.incident.severity for _, u in updates(later)} <= {"medium"}
    assert later[-1][1].open[0].severity == "medium"


def long_cordon_outage(cordon_s: int) -> Callable[[int], Inputs]:
    """worker-2 cordoned at `cordon_s` (only in the node's history), its kubelet and agent stop at 45."""
    cordon = drain_records("worker-2", cordon_s=cordon_s, uncordon_s=NEVER)[0]
    base = outage_inputs(
        (), cordoned=lambda name, t: name == "worker-2", down_at=45, up_at=NEVER, silent_at=45
    )

    def inputs(t: int) -> Inputs:
        return dataclasses.replace(base(t), node_changes=lambda key: [cordon.document()])

    return inputs


def test_a_cordon_older_than_max_age_is_not_planned_maintenance() -> None:
    _, incident = opened(run(IncidentEngine(), long_cordon_outage(-25 * 3600), 15, 300))
    assert incident.maintenance is None
    assert incident.severity == "high"


def test_the_cap_lifts_max_age_after_the_cordon() -> None:
    """Cordoned 23 h 50 min before the outage: tagged and lowered, then full severity at 24 h."""
    results = run(IncidentEngine(), long_cordon_outage(-(24 * 3600 - 600)), 15, 900)
    _, incident = opened(results)
    assert incident.maintenance is not None
    assert incident.severity == "medium"
    raised = [(t, u.incident.severity) for t, u in updates(results) if "severity" in u.fields]
    assert raised == [(600, "high")]
    shorter = IncidentConfig(maintenance_max_age_hours=1)
    _, untagged = opened(run(IncidentEngine(shorter), long_cordon_outage(-7200), 15, 300))
    assert untagged.maintenance is None


@pytest.mark.parametrize("action", ["pause", "investigate"])
def test_the_cap_lifts_when_the_watched_rollout_recommends_pause_or_investigate(action: str) -> None:
    cordon = cordon_by("cluster-autoscaler", at_s=0, controller=True)
    nodes = frozenset({"cp-1", "worker-1", "worker-2"})
    base = vm_inputs([cordon], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)

    def inputs(t: int) -> Inputs:
        rollout = ActiveRollout("r_1", frozenset({"cp-1"}), nodes, action if t >= 300 else "continue")
        return dataclasses.replace(base(t), rollout=rollout)

    results = run(IncidentEngine(), inputs, 15, 600)
    _, incident = opened(results)
    assert incident.maintenance is not None
    assert incident.maintenance.rollout_id == "r_1"
    assert incident.severity == "high"
    raised = [(t, u.incident.severity) for t, u in updates(results) if "severity" in u.fields]
    assert raised == [(300, "critical")]


def test_a_rollout_that_does_not_hold_the_node_leaves_the_cap() -> None:
    cordon = cordon_by(KUBECTL, at_s=0, controller=False)
    base = vm_inputs([cordon], cordoned=lambda t: t >= 0, scheduled_at=NEVER, ready_at=NEVER)
    elsewhere = ActiveRollout("r_1", frozenset({"cp-1"}), frozenset({"cp-1", "worker-1"}), "pause")
    results = run(IncidentEngine(), lambda t: dataclasses.replace(base(t), rollout=elsewhere), 15, 600)
    _, incident = opened(results)
    assert incident.maintenance is not None
    assert {u.incident.severity for _, u in updates(results)} == {"high"}


def test_a_rollout_context_reads_its_latest_recommendation() -> None:
    context = {"rollout_id": "r_x", "ended_at": None, "cohorts": {"upgraded": [], "pending": ["worker-1"]}}
    assert ActiveRollout.from_context(context).recommendation is None  # type: ignore[union-attr]
    for given in ({"action": "pause", "risk": 0.9}, "investigate"):
        rollout = ActiveRollout.from_context({**context, "recommendation": given})
        assert rollout is not None
        assert rollout.recommendation in ("pause", "investigate")


# ---------------------------------------------------------------- review nit 6: a stable likely cause


def test_the_likely_trigger_does_not_change_after_the_opening_evaluation() -> None:
    """A Deployment with one replica not ready on worker-2 and one Pending: worker-2 was cordoned two
    hours before (only in the node's history). The cordon the maintenance links is a trigger candidate
    at the opening evaluation already, so the cause is the same at every evaluation."""
    cordon = drain_records("worker-2", cordon_s=-7200, uncordon_s=NEVER)[0]

    def inputs(t: int) -> Inputs:
        raws = [
            pod(
                "web-6d5f8c7b9-aaaaa",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node="worker-2",
                ready=t < 20,
                ready_since=ts(20) if t >= 20 else None,
            ),
            pod(
                "web-6d5f8c7b9-bbbbb",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node=None,
                phase="Pending",
                ready=False,
                unschedulable=("0/3 nodes are available: 1 node(s) were unschedulable.", ts(20)),
            ),
        ]
        return Inputs(
            pods=pods(*raws),
            nodes=[
                node_state(node("cp-1", control_plane=True)),
                node_state(node("worker-1")),
                node_state(cordon_state("worker-2", rv="65", unschedulable=True, taint=False, managed=[])),
            ],
            workloads={WEB: WorkloadState(WEB, 2, 0 if t >= 20 else 1)},
            node_changes=lambda key: [cordon.document()] if key == "/Node//worker-2" else [],
        )

    results = run(IncidentEngine(), inputs, 15, 600)
    _, incident = opened(results)
    assert incident.maintenance is not None
    causes = {(u.incident.cause.change_id, u.incident.likely_cause) for _, u in updates(results)}
    causes |= {(i.cause.change_id, i.likely_cause) for _, r in results for i in r.open}
    assert len(causes) == 1, causes
    assert incident.cause.change_id == cordon.id

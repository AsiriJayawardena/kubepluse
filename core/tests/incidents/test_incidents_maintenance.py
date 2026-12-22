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
- the tag survives a restore (a leader change) and is never cleared; the document round trips.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest

from incidentfixtures import (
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
    EvaluationResult,
    Incident,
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
    full = {
        "node": "worker-2",
        "change_id": "c_1",
        "manager": "kubectl",
        "since": ts(0),
        "until": None,
        "rollout_id": None,
    }
    parsed = Maintenance.from_dict(full)
    assert parsed is not None
    assert parsed.to_dict() == full

"""Incident lifecycle on recorded-style objects (data-formats §9; scenarios S14 and S15).

Each test drives `IncidentEngine.evaluate` every 15 s with the inputs core would pass at that time.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from incidentfixtures import (
    BACKOFF_PULL,
    ENV_CANARY,
    ENV_CANARY_2,
    NEW_VM,
    NOT_FOUND,
    NOT_READY_UNKNOWN,
    OLD_VM,
    REFUSED,
    REGISTRY,
    TAINT_MESSAGE,
    VM_KEY,
    VM_NS,
    VM_POD,
    VOLUME_MESSAGE,
    at,
    bump,
    cordon_state,
    deployment,
    drain_records,
    event,
    events,
    image_change,
    mf,
    node,
    node_state,
    pod,
    pods,
    record,
    s15_vm_pod,
    ts,
)
from kubepulse.incidents import (
    ActiveRollout,
    DetectionRecord,
    EvaluationResult,
    Incident,
    IncidentConfig,
    IncidentEngine,
    IncidentUpdate,
    Inputs,
    WorkloadState,
    compute_rollback,
    detection_from_dict,
    event_from_object,
)
from kubepulse.incidents.model import parse_time

DEPLOY = "apps/Deployment/s14/s14-web"
NEW_HASH = "7f4b8c9d6"
STEP = 15


def run(
    engine: IncidentEngine, inputs_at: Callable[[int], Inputs], start: int, end: int
) -> list[tuple[int, EvaluationResult]]:
    return [(t, engine.evaluate(at(t), inputs_at(t))) for t in range(start, end + 1, STEP)]


def updates(results: list[tuple[int, EvaluationResult]]) -> list[tuple[int, IncidentUpdate]]:
    return [(t, u) for t, r in results for u in r.updates]


def healthy_nodes(*names: str) -> list[Any]:
    return [node_state(node(n)) for n in names or ("worker-1",)]


def old_pods() -> list[dict[str, Any]]:
    return [pod(f"s14-web-6c8d9f7b5-{s}") for s in ("aaaaa", "bbbbb", "ccccc")]


def workloads(available: int = 3, desired: int = 3, key: str = DEPLOY) -> dict[str, WorkloadState]:
    return {key: WorkloadState(key, desired, available)}


# ---------------------------------------------------------------- S14 A: image pull


def s14a_inputs(change: Any) -> Callable[[int], Inputs]:
    def inputs(t: int) -> Inputs:
        if t < 10:
            return Inputs(
                pods=pods(*old_pods()), nodes=healthy_nodes(), workloads=workloads(), changes=[change]
            )
        waiting = ("ErrImagePull", NOT_FOUND) if (t // STEP) % 2 == 0 else ("ImagePullBackOff", BACKOFF_PULL)
        new = pod(
            f"s14-web-{NEW_HASH}-xxxxx",
            template_hash=NEW_HASH,
            image=f"{REGISTRY}/s14-web:v2",
            phase="Pending",
            ready=False,
            waiting=waiting,
        )
        evs = events(
            event(
                "Failed",
                f'Failed to pull image "{REGISTRY}/s14-web:v2": {NOT_FOUND}',
                name=new["metadata"]["name"],
                first=ts(10),
                last=ts(t),
                count=max(1, t // 30),
            ),
            event(
                "BackOff",
                BACKOFF_PULL,
                name=new["metadata"]["name"],
                first=ts(12),
                last=ts(t),
                type_="Normal",
            ),
        )
        return Inputs(
            pods=pods(*old_pods(), new),
            nodes=healthy_nodes(),
            events=evs,
            workloads=workloads(),
            changes=[change],
        )

    return inputs


def test_s14a_bad_image_opens_one_image_pull_incident_linked_to_the_image_change() -> None:
    change, new_deployment = image_change("v2", at_s=0)
    engine = IncidentEngine()
    results = run(engine, s14a_inputs(change), 15, 300)
    ups = updates(results)
    opened = [(t, u) for t, u in ups if u.kind == "opened"]
    assert len(opened) == 1
    t_open, update = opened[0]
    incident = update.incident
    assert t_open == 135  # first seen at 15, held for openAfterSeconds
    assert t_open <= 240  # S14 ground truth: open within 4 min of inject
    assert incident.entity_kind == "workload"
    assert incident.entity_key == DEPLOY
    assert incident.type == "image_pull"
    assert incident.cause.rule == "image_pull.not_found"
    assert incident.cause.change_id == change.id
    assert incident.cause.confidence == 0.9
    assert change.id in incident.linked_changes
    assert f"{REGISTRY}/s14-web:v2" in incident.likely_cause
    assert change.id in incident.likely_cause
    assert "kubectl-set" in incident.likely_cause
    assert incident.severity == "medium"  # the old ReplicaSet keeps all 3 replicas available
    assert incident.affected.pods == 1
    assert incident.affected.nodes == ("worker-1",)
    assert {t.kind for t in incident.triggers} == {"reason", "event"}
    # Rollback computed from the record: back to v1, guarded by a test of v2.
    rollback = compute_rollback(change, current=new_deployment)
    assert rollback.possible
    assert rollback.patch is not None
    assert rollback.patch["target"] == {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "namespace": "s14",
        "name": "s14-web",
    }
    assert rollback.patch["body"] == [
        {"op": "test", "path": "/spec/template/spec/containers/0/image", "value": f"{REGISTRY}/s14-web:v2"},
        {
            "op": "replace",
            "path": "/spec/template/spec/containers/0/image",
            "value": f"{REGISTRY}/s14-web:v1",
        },
    ]
    # Later evaluations merge into the same incident; nothing else opens.
    assert {u.incident.id for _, u in ups} == {incident.id}
    assert not any(r.agent_problems for _, r in results)


def test_s14a_control_healthy_rollout_opens_nothing() -> None:
    """A rollout to a healthy image: new pods are briefly not ready, well under openAfterSeconds."""
    change, _ = image_change("v1b")
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        starting = 15 <= t <= 45
        new = pod(f"s14-web-{NEW_HASH}-yyyyy", template_hash=NEW_HASH, ready=not starting)
        return Inputs(
            pods=pods(*old_pods(), new), nodes=healthy_nodes(), workloads=workloads(), changes=[change]
        )

    results = run(engine, inputs, 15, 600)
    assert updates(results) == []


# ---------------------------------------------------------------- S14 B: crash loop


def crashing_pod(
    name: str, t: int, *, template_hash: str = NEW_HASH, node_name: str = "worker-1"
) -> dict[str, Any]:
    if (t // STEP) % 3 == 2:  # briefly running between back-offs
        return pod(
            name, template_hash=template_hash, node=node_name, ready=False, last=("Error", 1, ts(t - 20))
        )
    return pod(
        name,
        template_hash=template_hash,
        node=node_name,
        ready=False,
        running=False,
        waiting=("CrashLoopBackOff", f"back-off 40s restarting failed container=web pod={name}"),
        last=("Error", 1, ts(t - 5)),
        restarts=t // 30,
    )


def test_s14b_crashing_image_opens_crash_loop_linked_to_the_image_change() -> None:
    change, _ = image_change("v3", at_s=0)
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        crashing = crashing_pod(f"s14-web-{NEW_HASH}-zzzzz", t)
        return Inputs(
            pods=pods(*old_pods(), crashing), nodes=healthy_nodes(), workloads=workloads(), changes=[change]
        )

    ups = updates(run(engine, inputs, 15, 300))
    opened = [u.incident for _, u in ups if u.kind == "opened"]
    assert len(opened) == 1
    incident = opened[0]
    assert incident.type == "crash_loop"
    assert incident.cause.rule == "crash_loop"
    assert incident.cause.change_id == change.id
    assert incident.cause.confidence == 0.7
    assert "container web exited with code 1" in incident.likely_cause
    # The alternation with a running, not-ready container never turns it into probe_failure.
    assert all(u.incident.type == "crash_loop" for _, u in ups)


def test_crash_loop_after_env_change_links_the_env_change_but_cannot_roll_it_back() -> None:
    old = deployment(env=[{"name": "MODE", "value": ENV_CANARY}])
    new = bump(
        deployment(env=[{"name": "MODE", "value": ENV_CANARY_2}]),
        rv="102",
        generation=2,
        managed=[mf("kubectl-client-side-apply", ts(-3600)), mf("kubectl-edit", ts(0))],
    )
    change = record("update", old, new)
    assert change.redacted
    assert change.fields == ("spec.template.spec.containers[web].env[MODE].value",)
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        return Inputs(
            pods=pods(*[crashing_pod(f"s14-web-{NEW_HASH}-{s}", t) for s in ("a1aaa", "b1bbb")]),
            nodes=healthy_nodes(),
            workloads=workloads(available=1),
            changes=[change],
        )

    ups = updates(run(engine, inputs, 15, 300))
    incident = next(u.incident for _, u in ups if u.kind == "opened")
    assert incident.type == "crash_loop"
    assert incident.cause.change_id == change.id
    assert incident.severity == "high"  # 2 of 3 unavailable
    rollback = compute_rollback(change, current=new)
    assert not rollback.possible
    assert rollback.patch is None
    assert rollback.reason is not None
    assert "MODE" in rollback.reason
    assert "never keeps" in rollback.reason
    for text in (str(incident.to_dict()), str(rollback.to_dict())):
        assert ENV_CANARY not in text
        assert ENV_CANARY_2 not in text


# ---------------------------------------------------------------- unschedulable after a taint


def test_pending_after_a_taint_change_is_unschedulable_linked_to_the_node_change() -> None:
    before = node("worker-1")
    after = node(
        "worker-1",
        rv="51",
        taints=[{"key": "dedicated", "value": "gpu", "effect": "NoSchedule"}],
        managed=[mf("kubelet", ts(-86400), api_version="v1"), mf("kubectl-taint", ts(0), api_version="v1")],
    )
    taint = record("update", before, after)
    assert taint.fields == ("spec.taints",)
    unrelated = record(
        "update",
        deployment("other", "shop"),
        bump(deployment("other", "shop", replicas=4), rv="200", managed=[mf("kubectl-scale", ts(5))]),
    )
    engine = IncidentEngine()
    key = "apps/Deployment/shop/api"

    def inputs(t: int) -> Inputs:
        pending = [
            pod(
                f"api-5b6c7d8e9-{s}",
                namespace="shop",
                owner="api",
                template_hash="5b6c7d8e9",
                node=None,
                phase="Pending",
                ready=False,
                unschedulable=(TAINT_MESSAGE, ts(8)),
            )
            for s in ("p1ppp", "p2ppp")
        ]
        evs = events(
            event(
                "FailedScheduling",
                TAINT_MESSAGE,
                name="api-5b6c7d8e9-p1ppp",
                namespace="shop",
                first=ts(8),
                last=ts(t),
                controller="default-scheduler",
            )
        )
        return Inputs(
            pods=pods(*pending),
            nodes=[node_state(after), node_state(node("worker-2"))],
            events=evs,
            workloads=workloads(available=0, desired=2, key=key),
            changes=[taint, unrelated],
        )

    ups = updates(run(engine, inputs, 15, 300))
    opened = [(t, u.incident) for t, u in ups if u.kind == "opened"]
    assert len(opened) == 1
    t_open, incident = opened[0]
    assert t_open == 135  # the PodScheduled condition says since 8 s; held 120 s at 128 s
    assert incident.entity_key == key
    assert incident.type == "unschedulable"
    assert incident.cause.change_id == taint.id
    assert taint.id in incident.linked_changes
    assert unrelated.id not in incident.linked_changes
    assert "untolerated taint {dedicated: gpu}" in incident.likely_cause
    assert incident.severity == "critical"  # none of the 2 replicas available
    rollback = compute_rollback(taint, current=after)
    assert rollback.possible
    assert rollback.patch is not None
    assert rollback.patch["body"] == [
        {
            "op": "test",
            "path": "/spec/taints",
            "value": [{"key": "dedicated", "value": "gpu", "effect": "NoSchedule"}],
        },
        {"op": "remove", "path": "/spec/taints"},
    ]


# ---------------------------------------------------------------- the likely trigger: time and direction

API_KEY = "apps/Deployment/shop/api"


def pending_api_inputs(changes: list[Any], *, since: int = 8) -> Callable[[int], Inputs]:
    """Two `api` pods Pending from `since` until the end (their volume is pinned to worker-2)."""

    def inputs(t: int) -> Inputs:
        pending = [
            pod(
                f"api-5b6c7d8e9-{s}",
                namespace="shop",
                owner="api",
                template_hash="5b6c7d8e9",
                node=None,
                phase="Pending",
                ready=False,
                unschedulable=(VOLUME_MESSAGE, ts(since)),
            )
            for s in ("p1ppp", "p2ppp")
        ]
        return Inputs(
            pods=pods(*pending),
            nodes=[node_state(node("worker-1")), node_state(node("worker-2"))],
            workloads=workloads(available=0, desired=2, key=API_KEY),
            changes=changes,
        )

    return inputs


def opened_incident(results: list[tuple[int, EvaluationResult]]) -> tuple[int, Incident]:
    opened = [(t, u.incident) for t, u in updates(results) if u.kind == "opened"]
    assert len(opened) == 1
    return opened[0]


def test_a_cordon_then_an_uncordon_around_an_unschedulable_signal_names_the_cordon() -> None:
    """S15 control, b: the uncordon ended the Pending, the cordon caused it. Both are linked (evidence);
    only the cordon can be the likely trigger, by time (the uncordon came after the signal started) and
    by direction (an uncordon only widens where pods fit). The controller's mirror taint is no trigger."""
    cordon, taint, uncordon, untaint = drain_records(cordon_s=0, uncordon_s=60)
    assert (cordon.summary, cordon.manager, cordon.actor) == (("cordoned",), "kubectl.exe", "user")
    assert (uncordon.summary, uncordon.manager, uncordon.actor) == (("uncordoned",), "kubectl.exe", "user")
    assert taint.actor == untaint.actor == "controller"
    changes = [cordon, taint, uncordon, untaint]
    t_open, incident = opened_incident(run(IncidentEngine(), pending_api_inputs(changes), 15, 300))
    assert t_open == 135  # Pending since 8 s, held 120 s
    assert incident.type == "unschedulable"
    assert incident.cause.change_id == cordon.id
    assert incident.cause.confidence == 0.8
    assert f"Likely trigger: change {cordon.id}" in incident.likely_cause
    assert "by kubectl.exe (cordoned)" in incident.likely_cause
    assert set(incident.linked_changes) == {c.id for c in changes}


def test_an_uncordon_alone_is_never_the_likely_trigger() -> None:
    """Even made before the signal started, an uncordon cannot leave a pod with nowhere to go."""
    _, _, uncordon, untaint = drain_records(cordon_s=-600, uncordon_s=-30)
    _, incident = opened_incident(run(IncidentEngine(), pending_api_inputs([uncordon, untaint]), 15, 300))
    assert incident.type == "unschedulable"
    assert incident.cause.change_id is None
    assert incident.cause.confidence == 0.7
    assert "Likely trigger" not in incident.likely_cause
    assert set(incident.linked_changes) == {uncordon.id, untaint.id}  # evidence, never the cause


def node_update(name: str, at_s: int, rv: str, *, labels: dict[str, str], new_labels: dict[str, str]) -> Any:
    before = node(name, labels=labels, rv=rv)
    after = node(
        name,
        labels=new_labels,
        rv=str(int(rv) + 1),
        managed=[
            mf("kubelet", ts(-86400), api_version="v1"),
            mf("kubectl-label", ts(at_s), api_version="v1"),
        ],
    )
    return record("update", before, after)


def test_a_label_removed_from_a_node_can_be_the_trigger_and_a_label_added_cannot() -> None:
    removed = node_update(
        "worker-2",
        -60,
        "70",
        labels={"disk": "ssd", "kubernetes.io/hostname": "worker-2"},
        new_labels={"kubernetes.io/hostname": "worker-2"},
    )
    added = node_update(
        "worker-1",
        -20,
        "80",
        labels={"kubernetes.io/hostname": "worker-1"},
        new_labels={"zone": "b", "kubernetes.io/hostname": "worker-1"},
    )
    assert removed.summary == ("label disk removed",)
    assert added.summary == ("label zone=b added",)
    _, incident = opened_incident(run(IncidentEngine(), pending_api_inputs([removed, added]), 15, 300))
    assert incident.cause.change_id == removed.id  # the nearer label addition widens; it is skipped


def image_record(tag: str, at_s: int, rv: str) -> Any:
    """`kubectl set image` to `tag` at T0 + at_s (each its own record: its own resourceVersion)."""
    old = deployment()
    new = bump(
        deployment(image=f"{REGISTRY}/s14-web:{tag}"),
        rv=rv,
        generation=int(rv),
        managed=[mf("kubectl-client-side-apply", ts(-3600)), mf("kubectl-set", ts(at_s))],
    )
    return record("update", old, new)


def pulling_inputs(changes: list[Any]) -> Callable[[int], Inputs]:
    """The new pod fails to pull from 15 s (first seen then; container reasons have no own start)."""

    def inputs(t: int) -> Inputs:
        waiting = ("ErrImagePull", NOT_FOUND) if (t // STEP) % 2 == 0 else ("ImagePullBackOff", BACKOFF_PULL)
        failing = pod(
            f"s14-web-{NEW_HASH}-xxxxx",
            template_hash=NEW_HASH,
            image=f"{REGISTRY}/s14-web:v2",
            phase="Pending",
            ready=False,
            waiting=waiting,
        )
        return Inputs(
            pods=pods(*old_pods(), failing), nodes=healthy_nodes(), workloads=workloads(), changes=changes
        )

    return inputs


def test_a_change_made_after_the_signal_started_is_linked_but_never_the_trigger() -> None:
    bad, retry = image_record("v2", 0, "2"), image_record("v4", 60, "3")
    _, incident = opened_incident(run(IncidentEngine(), pulling_inputs([bad, retry]), 15, 300))
    assert incident.type == "image_pull"
    assert incident.cause.change_id == bad.id  # the retry at 60 s came after the pull failed at 15 s
    assert incident.linked_changes == (retry.id, bad.id)  # nearest before opening first
    # Within the 10 s skew of the signal's start a change still counts (clocks, whole seconds).
    late = image_record("v3", 22, "4")
    _, incident = opened_incident(run(IncidentEngine(), pulling_inputs([bad, late]), 15, 300))
    assert incident.cause.change_id == late.id
    _, incident = opened_incident(
        run(IncidentEngine(), pulling_inputs([image_record("v5", 26, "5")]), 15, 300)
    )
    assert incident.cause.change_id is None


def test_a_restored_incident_keeps_its_signal_start_for_the_trigger() -> None:
    """After a leader change the container's waiting reason restarts at the restore, but its stored
    `reason` trigger still says when it began: the retry made after it stays out."""
    bad, retry = image_record("v2", 0, "2"), image_record("v4", 60, "3")
    inputs = pulling_inputs([bad, retry])
    first = IncidentEngine()
    run(first, inputs, 15, 150)
    (stored,) = [i.to_dict() for i in first.incidents()]
    assert stored["cause"]["change_id"] == bad.id
    second = IncidentEngine()
    second.restore([stored])
    run(second, inputs, 165, 300)
    (incident,) = second.incidents()
    assert incident.cause.change_id == bad.id
    assert set(incident.linked_changes) == {bad.id, retry.id}


# ---------------------------------------------------------------- an earlier version's own start-up


def second_release_inputs(
    changes: list[Any], *, waiting: tuple[str, str] | None = None, ready_at: int = 15
) -> Callable[[int], Inputs]:
    """The first version's pod needs until `ready_at` to come up (with `waiting` as its container's reason
    until then) and stays healthy. The second version, released at 45 s, never becomes ready (from 60 s).
    Seen on kind 2026-12-26: a Deployment created, then its readiness port changed a minute later."""

    def inputs(t: int) -> Inputs:
        starting = t < ready_at
        found = [
            pod(
                "s14-web-6c8d9f7b5-aaaaa",
                ready=not starting,
                waiting=waiting if starting else None,
                phase="Pending" if starting and waiting else "Running",
            )
        ]
        if t >= 60:
            found.append(pod(f"s14-web-{NEW_HASH}-xxxxx", template_hash=NEW_HASH, ready=False))
        return Inputs(pods=pods(*found), nodes=healthy_nodes(), workloads=workloads(1, 1), changes=changes)

    return inputs


def created_record(at_s: int) -> Any:
    return record("create", None, deployment(managed=[mf("kubectl-client-side-apply", ts(at_s))]))


def test_the_start_up_of_an_earlier_healthy_version_does_not_start_the_incident() -> None:
    """The first pod's normal start-up ended long before the incident opened, so it is no part of it: the
    second release is the likely trigger, not the creation that came before the first signal of all."""
    created, second = created_record(-20), image_record("v2", 45, "2")
    engine = IncidentEngine()
    results = run(engine, second_release_inputs([created, second]), 0, 420)
    opened_at, incident = opened_incident(results)
    assert opened_at == 180  # the second version's pod has not been ready for 120 s
    assert (incident.type, incident.cause.change_id) == ("probe_failure", second.id)
    assert [t.ref for t in incident.triggers] == [f"/Pod/s14/s14-web-{NEW_HASH}-xxxxx#web:NotReady"]
    assert all(u.incident.cause.change_id == second.id for _, u in updates(results))
    # A new leader reads the stored triggers, so it keeps the same start and the same trigger.
    restored = IncidentEngine()
    restored.restore([i.to_dict() for i in engine.incidents()])
    run(restored, second_release_inputs([created, second]), 435, 600)
    assert [i.cause.change_id for i in restored.incidents()] == [second.id]


def test_a_problem_an_earlier_version_recovered_from_does_not_choose_the_type() -> None:
    """The first version's image pull failed once and recovered. The incident is about the second version,
    whose probe fails: `image_pull` ranks higher, but nothing of it was left when the incident opened."""
    created, second = created_record(-20), image_record("v2", 45, "2")
    inputs = second_release_inputs([created, second], waiting=("ErrImagePull", NOT_FOUND))
    _, incident = opened_incident(run(IncidentEngine(), inputs, 0, 420))
    assert (incident.type, incident.cause.change_id) == ("probe_failure", second.id)
    assert "doesn't exist" not in incident.likely_cause


def test_forgetting_an_ended_signal_keeps_the_latest_facts_of_the_others() -> None:
    """The first version recovers while the second one crash loops: at the evaluation that forgets the
    first one's signals and opens the incident, the second one's last exit code is still known."""
    created, second = created_record(-20), image_record("v2", 45, "2")
    base = second_release_inputs([created, second])

    def inputs(t: int) -> Inputs:
        if t < 60:
            return base(t)
        crashing = pod(
            f"s14-web-{NEW_HASH}-xxxxx",
            template_hash=NEW_HASH,
            ready=False,
            waiting=("CrashLoopBackOff", "back-off restarting failed container"),
            last=("Error", 3 if t >= 90 else 1, ts(t - 5)),
            restarts=t // 30,
        )
        healthy = pod("s14-web-6c8d9f7b5-aaaaa")
        return dataclasses.replace(base(t), pods=pods(healthy, crashing))

    opened_at, incident = opened_incident(run(IncidentEngine(), inputs, 0, 300))
    assert (opened_at, incident.type, incident.cause.change_id) == (180, "crash_loop", second.id)
    assert "code 3" in incident.likely_cause


def test_a_signal_that_lasts_until_the_incident_opens_keeps_its_start() -> None:
    """The first version is still failing when the second one starts to fail: the first signal is part of
    the incident, so a change made after it is evidence only."""
    created, second = created_record(-20), image_record("v2", 45, "2")
    _, incident = opened_incident(
        run(IncidentEngine(), second_release_inputs([created, second], ready_at=9_000), 0, 420)
    )
    assert incident.cause.change_id == created.id
    assert incident.linked_changes == (second.id, created.id)


# ---------------------------------------------------------------- S15: node outage


def detection(
    entity: str, t: int, features: list[tuple[str, float]], *, risk: float, detector: str
) -> DetectionRecord:
    return detection_from_dict(
        {
            "id": f"d_{detector}_{entity}_{t}",
            "ts": ts(t),
            "detector": detector,
            "mode": "baseline",
            "entity_kind": "node" if entity != "cluster" else "cluster",
            "entity": entity,
            "risk": risk,
            "contributing_signals": [
                {"feature": f, "entity": entity, "delta": d, "weight": 1 / len(features)} for f, d in features
            ],
            "explanation": f"Node {entity} is unlike its own history.",
            "rollout_id": None,
            "step_id": None,
        }
    )


def s15_inputs(*, with_detections: bool, restore_at: int = 600) -> Callable[[int], Inputs]:
    def inputs(t: int) -> Inputs:
        down = 45 <= t < restore_at
        silent = 30 <= t < restore_at
        worker2 = node(
            "worker-2",
            ready="Unknown" if down else "True",
            since=ts(45) if down else ts(restore_at if t >= restore_at else -86400),
            **(NOT_READY_UNKNOWN if down else {}),
        )
        nodes = [
            node_state(node("cp-1", control_plane=True)),
            node_state(node("worker-1")),
            node_state(
                worker2, agent="silent" if silent else "reporting", agent_since=ts(30) if silent else None
            ),
        ]
        not_ready_since = ts(45)
        pod_list = pods(
            pod(
                "web-6d5f8c7b9-aaaaa",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node="worker-1",
            ),
            pod(
                "web-6d5f8c7b9-bbbbb",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node="worker-2",
                ready=not down,
                ready_since=not_ready_since if down else None,
            ),
            pod(
                "kube-proxy-k2x9z",
                namespace="kube-system",
                owner="kube-proxy",
                owner_kind="DaemonSet",
                node="worker-2",
                ready=not down,
                ready_since=not_ready_since if down else None,
            ),
        )
        detections: list[DetectionRecord] = []
        if with_detections and 60 <= t < restore_at:
            window = t - t % 60
            detections = [
                detection(
                    "worker-2",
                    window,
                    [("node_ready", -1.0), ("agent_silent", 1.0)],
                    risk=1.0,
                    detector="rules",
                ),
                detection(
                    "worker-1",
                    window,
                    [("probe_cross_node_success", -0.34)],
                    risk=0.7,
                    detector="holt-winters",
                ),
                detection(
                    "cp-1", window, [("probe_cross_node_success", -0.34)], risk=0.7, detector="holt-winters"
                ),
            ]
        return Inputs(
            pods=pod_list,
            nodes=nodes,
            detections=detections,
            workloads={
                "apps/Deployment/s15/web": WorkloadState("apps/Deployment/s15/web", 2, 1 if down else 2),
            },
        )

    return inputs


@pytest.mark.parametrize("with_detections", [True, False], ids=["with-metrics", "without-metrics"])
def test_s15_node_outage_opens_one_node_down_incident_with_its_pods(with_detections: bool) -> None:
    engine = IncidentEngine()
    results = run(engine, s15_inputs(with_detections=with_detections), 15, 1500)
    ups = updates(results)
    assert {u.incident.entity_key for _, u in ups} == {"/Node//worker-2"}  # pods and peers roll up
    opened = [(t, u.incident) for t, u in ups if u.kind == "opened"]
    assert len(opened) == 1
    t_open, incident = opened[0]
    assert t_open <= 180  # S15 ground truth: within 3 min
    assert t_open == (60 if with_detections else 150)  # a detection opens at once; else silence held 120 s
    final = [u.incident for _, u in ups][-1]
    for current in (incident, final):
        assert current.type == "node_down"
        assert current.cause.rule == "node_down.unreachable"
        assert current.severity == "high"
    assert final.affected.pod_keys == ("/Pod/kube-system/kube-proxy-k2x9z", "/Pod/s15/web-6d5f8c7b9-bbbbb")
    assert final.affected.workloads == ("apps/DaemonSet/kube-system/kube-proxy", "apps/Deployment/s15/web")
    assert final.affected.nodes == ("worker-2",)
    resolved = [(t, u.incident) for t, u in ups if u.kind == "resolved"]
    assert len(resolved) == 1
    t_resolved, done = resolved[0]
    assert done.last_signal_at is not None
    last_signal = int((at_time(done.last_signal_at) - at(0)).total_seconds())
    assert t_resolved - last_signal == 600  # resolveAfterMinutes of quiet
    assert last_signal <= 600 + 2 * 60  # signals end at restore (detections stay active 2 windows)
    assert all(r.agent_problems == () for t, r in results if t < 30)


def at_time(value: str) -> Any:
    parsed = parse_time(value)
    assert parsed is not None
    return parsed


def test_s15_control_planned_cordon_and_drain_opens_nothing() -> None:
    cordon = record(
        "update",
        node("worker-2"),
        node(
            "worker-2",
            rv="60",
            managed=[
                mf("kubelet", ts(-86400), api_version="v1"),
                mf("kubectl-cordon", ts(0), api_version="v1"),
            ],
        )
        | {"spec": {"podCIDR": "10.244.1.0/24", "unschedulable": True}},
    )
    assert cordon.summary == ("cordoned",)
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        draining = 10 <= t < 40
        moved = t >= 40
        pod_list = [
            pod(
                "web-6d5f8c7b9-aaaaa",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node="worker-1",
            ),
            pod(
                "web-6d5f8c7b9-bbbbb",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node="worker-2",
                deleting=draining,
            ),
        ]
        if moved:
            pod_list[1] = pod(
                "web-6d5f8c7b9-ccccc",
                namespace="s15",
                owner="web",
                template_hash="6d5f8c7b9",
                node="worker-1",
                ready=t >= 70,
            )
        worker2 = node("worker-2")
        worker2["spec"]["unschedulable"] = 0 <= t < 300
        return Inputs(
            pods=pods(*pod_list),
            nodes=[node_state(node("worker-1")), node_state(worker2)],
            changes=[cordon],
            workloads={"apps/Deployment/s15/web": WorkloadState("apps/Deployment/s15/web", 2, 2)},
        )

    results = run(engine, inputs, 15, 600)
    assert updates(results) == []


# ---------------------------------------------------------------- S15 control on kind: a pinned StatefulSet


def vm_events(t: int, *, scheduled_at: int, ready_at: int) -> list[Any]:
    """The Events store's rows (data-formats §10) about `kubepulse-vm-0`. The old pod's readiness row
    has grown for days (VictoriaMetrics restarting under load) and takes its last failures during the
    shutdown, one of them stamped a second after the new pod was created. The new pod's rows are its
    own (another uid): one FailedScheduling, then readiness failures while it starts."""
    rows = [
        {
            "id": "e_old_unhealthy",
            "ts": ts(min(t, 36) if t >= 20 else -900),
            "first_seen": ts(-2 * 86400),
            "type": "Warning",
            "reason": "Unhealthy",
            "regarding": f"/Pod/{VM_NS}/{VM_POD}",
            "regarding_uid": OLD_VM,
            "note": REFUSED,
            "count": 4800 + (min(t, 36) - 18) // 2 if t >= 20 else 4800,
        }
    ]
    if t >= 35:
        rows.append(
            {
                "id": "e_new_failedscheduling",
                "ts": ts(35),
                "first_seen": ts(35),
                "type": "Warning",
                "reason": "FailedScheduling",
                "regarding": f"/Pod/{VM_NS}/{VM_POD}",
                "regarding_uid": NEW_VM,
                "note": VOLUME_MESSAGE,
                "reporting_controller": "default-scheduler",
                "count": 1,
            }
        )
    if t >= scheduled_at + 10:
        last = min(t, ready_at - 5)
        rows.append(
            {
                "id": "e_new_unhealthy",
                "ts": ts(last),
                "first_seen": ts(scheduled_at + 10),
                "type": "Warning",
                "reason": "Unhealthy",
                "regarding": f"/Pod/{VM_NS}/{VM_POD}",
                "regarding_uid": NEW_VM,
                "note": REFUSED,
                "count": 1 + (last - scheduled_at - 10) // 10,
            }
        )
    return events_from_rows(rows)


def events_from_rows(rows: list[dict[str, Any]]) -> list[Any]:
    out = []
    for row in rows:
        parsed = event_from_object(row)
        assert parsed is not None
        out.append(parsed)
    return out


def s15_vm_inputs(*, scheduled_at: int, ready_at: int, uncordon_s: int) -> Callable[[int], Inputs]:
    changes = list(drain_records(cordon_s=0, uncordon_s=uncordon_s))

    def inputs(t: int) -> Inputs:
        worker2 = cordon_state(
            "worker-2", rv="65", unschedulable=0 <= t < uncordon_s, taint=1 <= t < uncordon_s + 1, managed=[]
        )
        return Inputs(
            pods=pods(s15_vm_pod(t, scheduled_at=scheduled_at, ready_at=ready_at)),
            nodes=[
                node_state(node("cp-1", control_plane=True)),
                node_state(node("worker-1")),
                node_state(worker2),
            ],
            events=vm_events(t, scheduled_at=scheduled_at, ready_at=ready_at),
            changes=changes,
        )

    return inputs


def test_s15_control_the_pinned_statefulset_pending_61_s_opens_nothing() -> None:
    """S15 control, b: Pending 61 s, then 55 s starting, is no incident. The old pod's readiness Events
    are about the old pod (another uid), FailedScheduling ends when the pod is scheduled, and the new
    pod's readiness failures end when it is Ready."""
    inputs = s15_vm_inputs(scheduled_at=96, ready_at=155, uncordon_s=96)
    results = run(IncidentEngine(), inputs, 15, 900)
    assert updates(results) == []
    assert dict(results)[45].pending == (VM_KEY,)  # the Pending pod is a signal, not yet an incident
    assert dict(results)[165].pending == ()  # Ready: nothing holds on


def test_s15_control_a_long_pending_is_an_incident_triggered_by_the_cordon() -> None:
    """The same drain with the uncordon 4 minutes later: now an incident, its trigger the user's
    cordon (not the controller's mirror taint a second later)."""
    cordon, taint, _, _ = drain_records(cordon_s=0, uncordon_s=240)
    inputs = s15_vm_inputs(scheduled_at=240, ready_at=270, uncordon_s=240)
    t_open, incident = opened_incident(run(IncidentEngine(), inputs, 15, 900))
    assert t_open == 165  # Pending since 35 s, held 120 s; the old pod's Events never counted
    assert (incident.entity_key, incident.type) == (VM_KEY, "unschedulable")
    assert incident.cause.change_id == cordon.id
    assert incident.linked_changes == (taint.id, cordon.id)
    assert "volume node affinity conflict" in incident.likely_cause
    assert not any(t.ref == "e_old_unhealthy" for t in incident.triggers)


def test_an_unhealthy_event_ends_when_the_pod_is_ready_again() -> None:
    """Readiness fails for 50 s while the app starts, then the pod is Ready at 70 s: the Event no longer
    holds the signal for openAfterSeconds after its last failure (it did, and this opened an incident)."""

    def inputs(t: int) -> Inputs:
        ready = t >= 75
        starting = pod(
            f"s14-web-{NEW_HASH}-sssss",
            template_hash=NEW_HASH,
            ready=ready,
            ready_since=ts(70 if ready else 10),
        )
        evs = events(
            event(
                "Unhealthy",
                REFUSED,
                name=starting["metadata"]["name"],
                first=ts(12),
                last=ts(min(t, 60)),
                count=1 + (min(t, 60) - 12) // 10,
            )
        )
        return Inputs(
            pods=pods(*old_pods(), starting), nodes=healthy_nodes(), events=evs, workloads=workloads()
        )

    results = run(IncidentEngine(), inputs, 15, 400)
    assert updates(results) == []
    assert dict(results)[60].pending == (DEPLOY,)
    assert dict(results)[90].pending == ()


def test_an_old_long_running_row_is_no_older_than_its_latest_occurrence() -> None:
    """A readiness row that has grown for three days takes one more failure while the pod stays Ready:
    a signal from that occurrence on, never from the row's first_seen, so nothing opens. The same row
    about the pod's predecessor (another uid) is no signal at all."""
    name = f"s14-web-{NEW_HASH}-lllll"
    steady = pod(name, template_hash=NEW_HASH, ready_since=ts(-86400))

    def row(t: int, regarding_uid: str) -> dict[str, Any]:
        return {
            "id": "e_long",
            "ts": ts(30 if t >= 30 else -1800),
            "first_seen": ts(-3 * 86400),
            "type": "Warning",
            "reason": "Unhealthy",
            "regarding": f"/Pod/s14/{name}",
            "regarding_uid": regarding_uid,
            "note": REFUSED,
            "count": 4801 if t >= 30 else 4800,
        }

    for regarding_uid, pending_at_45 in ((f"uid-pod-{name}", (DEPLOY,)), ("uid-pod-predecessor", ())):

        def inputs(t: int, regarding_uid: str = regarding_uid) -> Inputs:
            return Inputs(
                pods=pods(steady),
                nodes=healthy_nodes(),
                events=events_from_rows([row(t, regarding_uid)]),
                workloads=workloads(),
            )

        results = run(IncidentEngine(), inputs, 15, 600)
        assert updates(results) == []
        assert dict(results)[45].pending == pending_at_45
        assert dict(results)[150].pending == ()  # strict hold: 120 s after 30 s, the signal is gone


# ---------------------------------------------------------------- debounce, resolve, re-open


def test_a_blip_shorter_than_open_after_opens_nothing_and_is_forgotten() -> None:
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        blip = 15 <= t <= 75
        new = pod(
            f"s14-web-{NEW_HASH}-bbbbb",
            template_hash=NEW_HASH,
            phase="Pending" if blip else "Running",
            ready=not blip,
            waiting=("ImagePullBackOff", BACKOFF_PULL) if blip else None,
        )
        return Inputs(pods=pods(new), nodes=healthy_nodes(), workloads=workloads())

    results = run(engine, inputs, 15, 600)
    assert updates(results) == []
    assert dict(results)[30].pending == (DEPLOY,)
    assert dict(results)[600].pending == ()
    assert engine.incidents() == []


def test_open_resolve_reopen_within_the_window_then_a_new_incident_later() -> None:
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        failing = 15 <= t <= 300 or 1000 <= t <= 1200 or 2500 <= t <= 2700
        p = (
            crashing_pod(f"s14-web-{NEW_HASH}-rrrrr", t)
            if failing
            else pod(f"s14-web-{NEW_HASH}-rrrrr", template_hash=NEW_HASH)
        )
        return Inputs(pods=pods(p), nodes=healthy_nodes(), workloads=workloads(available=2))

    ups = updates(run(engine, inputs, 15, 3500))
    kinds = [(t, u.kind) for t, u in ups if u.kind != "updated"]
    # Evaluations run every 15 s from 15 s, so the second and third episodes are first seen at 1005
    # and 2505 and hold openAfterSeconds 120 s later.
    assert kinds == [
        (135, "opened"),
        (900, "resolved"),  # last signal at 300, then resolveAfterMinutes of quiet
        (1125, "reopened"),  # 225 s after resolving: the same incident
        (1800, "resolved"),
        (2625, "opened"),  # 825 s after resolving: a new incident
        (3300, "resolved"),
    ]
    by_time = dict(ups)
    first, reopened, later = by_time[135].incident, by_time[1125].incident, by_time[2625].incident
    assert reopened.id == first.id
    assert reopened.reopened_at == ts(1125)
    assert reopened.resolved_at is None
    assert reopened.opened_at == ts(135)
    resolved = by_time[900].incident
    assert resolved.state == "resolved"
    assert resolved.resolved_at == ts(900)
    assert resolved.last_signal_at == ts(300)
    assert later.id != first.id


def test_many_pods_of_one_deployment_are_one_incident() -> None:
    engine = IncidentEngine()
    names = [f"s14-web-{NEW_HASH}-{s}" for s in ("p0000", "p1111", "p2222")]

    def inputs(t: int) -> Inputs:
        crashing = [crashing_pod(n, t, node_name=f"worker-{i % 2 + 1}") for i, n in enumerate(names)]
        return Inputs(
            pods=pods(*crashing), nodes=healthy_nodes("worker-1", "worker-2"), workloads=workloads(0)
        )

    results = run(engine, inputs, 15, 300)
    assert len(results[-1][1].open) == 1
    incident = results[-1][1].open[0]
    assert incident.entity_key == DEPLOY
    assert incident.affected.pods == 3
    assert incident.affected.pod_keys == tuple(sorted(f"/Pod/s14/{n}" for n in names))
    assert incident.affected.nodes == ("worker-1", "worker-2")
    assert incident.severity == "critical"


# ---------------------------------------------------------------- KubePulse's own agent


def test_agent_silent_on_a_ready_node_is_an_agent_problem_until_the_node_goes_down() -> None:
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        down = t >= 300
        worker = node("worker-1", ready="Unknown" if down else "True", since=ts(300) if down else None)
        window = t - t % 60
        features = [("agent_silent", 1.0)] + ([("node_ready", -1.0)] if down else [])
        return Inputs(
            nodes=[node_state(worker, agent="silent", agent_since=ts(0)), node_state(node("worker-2"))],
            detections=[detection("worker-1", window, features, risk=1.0, detector="rules")]
            if t >= 60
            else [],
        )

    results = run(engine, inputs, 15, 420)
    before = [r for t, r in results if t < 300]
    assert all(r.updates == () and r.open == () for r in before)
    problem = dict(results)[120].agent_problems
    assert len(problem) == 1
    assert problem[0].node == "worker-1"
    assert problem[0].since == ts(0)
    assert problem[0].detections == ("d_rules_worker-1_120",)
    # Once the node is NotReady, the silence (since 0) is an ordinary signal: node_down opens at once.
    opened = [(t, u.incident) for t, u in updates(results) if u.kind == "opened"]
    assert [(t, i.type, i.cause.rule) for t, i in opened] == [(300, "node_down", "node_down.unreachable")]
    assert dict(results)[300].agent_problems == ()


def test_probe_drops_on_two_nodes_are_one_network_incident() -> None:
    engine = IncidentEngine()

    def inputs(t: int) -> Inputs:
        return Inputs(
            nodes=healthy_nodes("cp-1", "worker-1", "worker-2"),
            detections=[
                detection(n, 60, [("probe_cross_node_success", -0.6)], risk=0.8, detector="holt-winters")
                for n in ("worker-1", "worker-2")
            ],
        )

    results = run(engine, inputs, 60, 90)
    opened = [u.incident for _, u in updates(results) if u.kind == "opened"]
    assert len(opened) == 1
    incident = opened[0]
    assert (incident.entity_kind, incident.entity_key, incident.type) == ("cluster", "cluster", "network")
    assert incident.affected.nodes == ("worker-1", "worker-2")
    assert incident.severity == "high"  # 2 of 3 nodes
    assert "cross-node pod probes dropped on worker-1, worker-2" in incident.likely_cause
    assert [t.ref for t in incident.triggers if t.kind == "rule"] == ["network:cluster"]


def test_a_detection_with_no_known_reason_is_unknown_with_its_signals() -> None:
    engine = IncidentEngine()
    det = detection("worker-1", 60, [("cpu_saturation", 0.4)], risk=0.65, detector="holt-winters")
    result = engine.evaluate(at(60), Inputs(nodes=healthy_nodes("worker-1", "worker-2"), detections=[det]))
    (update,) = result.updates
    assert update.kind == "opened"
    assert (update.incident.entity_key, update.incident.type) == ("/Node//worker-1", "unknown")
    assert "cpu_saturation rose by 0.4 (holt-winters on worker-1, risk 0.65)" in update.incident.likely_cause
    assert update.incident.cause.confidence == 0.3
    below = detection("worker-2", 60, [("cpu_saturation", 0.3)], risk=0.5, detector="holt-winters")
    assert IncidentEngine().evaluate(at(60), Inputs(nodes=healthy_nodes(), detections=[below])).updates == ()


# ---------------------------------------------------------------- severity, rollout, restore


def test_control_plane_node_down_is_critical() -> None:
    engine = IncidentEngine()
    cp = node("cp-1", control_plane=True, ready="Unknown", since=ts(-600), **NOT_READY_UNKNOWN)
    result = engine.evaluate(at(0), Inputs(nodes=[node_state(cp, agent="silent", agent_since=ts(-610))]))
    (update,) = result.updates
    assert (update.incident.type, update.incident.severity) == ("node_down", "critical")


def test_probe_failure_with_full_availability_is_low() -> None:
    engine = IncidentEngine()
    unready = pod(f"s14-web-{NEW_HASH}-uuuuu", template_hash=NEW_HASH, ready=False)
    evs = events(
        event(
            "Unhealthy",
            "Readiness probe failed: HTTP probe failed with statuscode: 503",
            name=unready["metadata"]["name"],
            first=ts(0),
            last=ts(0),
        )
    )
    results = [
        engine.evaluate(
            at(t), Inputs(pods=pods(unready), nodes=healthy_nodes(), events=evs, workloads=workloads())
        )
        for t in range(0, 136, STEP)
    ]
    opened = [u.incident for r in results for u in r.updates if u.kind == "opened"]
    assert [(i.type, i.severity) for i in opened] == [("probe_failure", "low")]
    assert "Readiness probe failed: HTTP probe failed with statuscode: 503" in opened[0].likely_cause


def test_an_incident_on_an_upgraded_node_is_during_rollout() -> None:
    engine = IncidentEngine()
    rollout = ActiveRollout.from_context(
        {
            "rollout_id": "r_0123456789ab",
            "ended_at": None,
            "cohorts": {"upgraded": ["worker-1"], "pending": []},
        }
    )
    assert rollout is not None

    def inputs(t: int) -> Inputs:
        return Inputs(
            pods=pods(crashing_pod(f"s14-web-{NEW_HASH}-qqqqq", t)),
            nodes=healthy_nodes(),
            workloads=workloads(),
            rollout=rollout,
        )

    incident = next(u.incident for _, u in updates(run(engine, inputs, 15, 150)))
    assert incident.during_rollout == "r_0123456789ab"
    assert ActiveRollout.from_context({"rollout_id": "r_x", "ended_at": ts(0), "cohorts": {}}) is None


def test_links_use_the_lookback_window_plus_the_latest_change_and_findings() -> None:
    """A change 2 h before opening is outside changeLookbackMinutes; it is linked only as the
    entity's latest change of any age. Findings on the entity are linked too."""
    old_change, _ = image_change("v3", at_s=-7200)
    stale_neighbour = record(
        "update",
        deployment("other", "s14"),
        bump(deployment("other", "s14", image="x:v2"), rv="300", managed=[mf("kubectl-set", ts(-60))]),
    )
    calls: list[str] = []

    def latest(key: str) -> Any:
        calls.append(key)
        return old_change if key == DEPLOY else None

    finding = {
        "id": "f_1",
        "kb_id": "k",
        "object": {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "s14", "name": "s14-web"},
    }
    other_finding = {"id": "f_2", "object_key": "apps/Deployment/s14/other"}

    def inputs(t: int) -> Inputs:
        return Inputs(
            pods=pods(crashing_pod(f"s14-web-{NEW_HASH}-lllll", t)),
            nodes=healthy_nodes(),
            workloads=workloads(),
            changes=[old_change, stale_neighbour],
            latest_change=latest,
            findings=[finding, other_finding],
        )

    engine = IncidentEngine()
    ups = updates(run(engine, inputs, 15, 300))
    incident = ups[-1][1].incident
    assert incident.linked_changes == (old_change.id,)
    assert incident.cause.change_id == old_change.id  # an image change is a crash_loop trigger kind
    assert incident.linked_findings == ("f_1",)
    assert calls == [DEPLOY]  # asked once, when the incident opened
    no_latest = IncidentEngine()
    plain = updates(run(no_latest, lambda t: dataclasses.replace(inputs(t), latest_change=None), 15, 300))
    assert plain[-1][1].incident.linked_changes == ()
    assert plain[-1][1].incident.cause.change_id is None
    assert "Likely trigger" not in plain[-1][1].incident.likely_cause


def test_restore_after_a_leader_change_keeps_the_incident() -> None:
    change, _ = image_change("v2")
    inputs = s14a_inputs(change)
    first = IncidentEngine()
    run(first, inputs, 15, 150)
    stored = [i.to_dict() for i in first.incidents()]
    assert [Incident.from_dict(d) for d in stored] == first.incidents()

    second = IncidentEngine()
    second.restore(stored)
    results = run(second, inputs, 165, 300)
    assert all(u.kind == "updated" for _, u in updates(results))
    assert [i.id for i in second.incidents()] == [stored[0]["id"]]
    assert second.incidents()[0].cause.change_id == change.id
    # Signals stop: the restored incident resolves after resolveAfterMinutes.
    quiet = run(second, lambda t: Inputs(pods=pods(*old_pods()), nodes=healthy_nodes()), 315, 1000)
    resolved = [(t, u) for t, u in updates(quiet) if u.kind == "resolved"]
    assert [t for t, _ in resolved] == [900]


def test_evaluation_time_may_not_go_backwards() -> None:
    engine = IncidentEngine()
    engine.evaluate(at(60), Inputs())
    with pytest.raises(ValueError, match="backwards"):
        engine.evaluate(at(30), Inputs())


def test_config_from_settings() -> None:
    class Settings:
        open_after_seconds = 60
        resolve_after_minutes = 5
        change_lookback_minutes = 15

    config = IncidentConfig.from_settings(Settings(), investigate=0.7, window_seconds=30)
    assert config == IncidentConfig(60, 5, 15, 0.7, 30)
    assert config.detection_active.total_seconds() == 60


# ---------------------------------------------------------------- determinism


def _trace(results: list[tuple[int, EvaluationResult]]) -> list[Any]:
    return [
        (
            t,
            r.now,
            [(u.kind, u.fields, u.incident.to_dict()) for u in r.updates],
            [a.to_dict() for a in r.agent_problems],
        )
        for t, r in results
    ]


def test_the_same_inputs_give_the_same_incidents_ids_and_updates() -> None:
    change, _ = image_change("v2")
    traces = []
    for _ in range(2):
        s14 = run(IncidentEngine(), s14a_inputs(change), 15, 600)
        s15 = run(IncidentEngine(), s15_inputs(with_detections=True), 15, 1500)
        traces.append((_trace(s14), _trace(s15)))
    assert traces[0] == traces[1]
    s14_ids = {u["id"] for _, _, ups, _ in traces[0][0] for _, _, u in ups}
    assert len(s14_ids) == 1

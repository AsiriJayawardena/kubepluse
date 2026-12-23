"""Pod-churn node detections join the workload of the failing pods (data-formats §9, "Grouping").

`pod_restart_rate`, `container_restarts_max` and `oom_kills_rate` add up the restarts and OOM kills
of the pods on a node, so a node detection whose top signal is one of them is about a workload's
failure. It joins that workload's incident (the one its pods' reasons open), never a second,
`unknown` node incident: S7 (a Deployment OOM-looping on worker-1) and S14 B (a crash loop).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest

from incidentfixtures import at, event, events, image_change, node, node_state, pod, pods, ts
from kubepulse.incidents import (
    DetectionRecord,
    EvaluationResult,
    Incident,
    IncidentEngine,
    Inputs,
    WorkloadState,
    build_incident_pack,
    classify,
    detection_from_dict,
)
from kubepulse.incidents.signals import POD_CHURN_FEATURES
from kubepulse.redaction import Redactor
from kubepulse.runtime.features import load_catalogue

STEP = 15
S7 = "apps/Deployment/s7/s7-mem"
S7_HASH = "5b7d9c8f6"
S14 = "apps/Deployment/s14/s14-web"
S14_HASH = "7f4b8c9d6"
WORKER = "/Node//worker-1"


def detection(
    window: int,
    features: Sequence[tuple[str, float]],
    *,
    entity: str = "worker-1",
    detector: str = "rules",
    risk: float = 0.8,
    evaluated: int | None = None,
) -> DetectionRecord:
    doc: dict[str, Any] = {
        "id": f"d_{detector}_{entity}_{window}",
        "ts": ts(window),
        "detector": detector,
        "mode": "baseline",
        "entity_kind": "node",
        "entity": entity,
        "risk": risk,
        "contributing_signals": [
            {"feature": f, "entity": entity, "delta": d, "weight": 1 / len(features)} for f, d in features
        ],
        "explanation": f"{features[0][0]} on {entity}",
        "rollout_id": None,
        "step_id": None,
    }
    if evaluated is not None:
        doc.update(late=True, evaluated_at=ts(evaluated))
    return detection_from_dict(doc)


OOM_TOP = (("oom_kills_rate", 1.5), ("container_restarts_max", 3.0))
RESTARTS_TOP = (("container_restarts_max", 4.0),)


def windows(t: int, features: Sequence[tuple[str, float]], **kw: Any) -> list[DetectionRecord]:
    """The detections core reads at `t`: the last three windows (60 s) at or before it."""
    return [detection(w, features, **kw) for w in range(60, t + 1, 60) if t - w < 180]


def oom_pod(
    name: str, t: int, *, owner: str = "s7-mem", node_name: str = "worker-1", namespace: str = "s7"
) -> dict[str, Any]:
    """A container looping over its memory limit: OOMKilled (137), then CrashLoopBackOff."""
    return pod(
        name,
        namespace=namespace,
        owner=owner,
        template_hash=S7_HASH,
        node=node_name,
        ready=False,
        running=False,
        waiting=("CrashLoopBackOff", f"back-off 40s restarting failed container=web pod={name}"),
        last=("OOMKilled", 137, ts(t - 5)),
        restarts=max(1, t // 30),
    )


def crash_pod(
    name: str,
    t: int,
    *,
    owner: str = "s14-web",
    namespace: str = "s14",
    node_name: str = "worker-1",
    template_hash: str = S14_HASH,
) -> dict[str, Any]:
    """An app that exits at start: CrashLoopBackOff, briefly running (not ready) between back-offs."""
    restarts = max(1, t // 30)
    if (t // STEP) % 3 == 2:
        return pod(
            name,
            namespace=namespace,
            owner=owner,
            template_hash=template_hash,
            node=node_name,
            ready=False,
            last=("Error", 1, ts(t - 20)),
            restarts=restarts,
        )
    return pod(
        name,
        namespace=namespace,
        owner=owner,
        template_hash=template_hash,
        node=node_name,
        ready=False,
        running=False,
        waiting=("CrashLoopBackOff", f"back-off 40s restarting failed container=web pod={name}"),
        last=("Error", 1, ts(t - 5)),
        restarts=restarts,
    )


def nodes(*, ready: str = "True") -> list[Any]:
    worker = node("worker-1", ready=ready, since=ts(-300) if ready != "True" else None)
    return [node_state(worker), node_state(node("worker-2"))]


def run(
    engine: IncidentEngine, inputs_at: Callable[[int], Inputs], start: int, end: int
) -> list[tuple[int, EvaluationResult]]:
    return [(t, engine.evaluate(at(t), inputs_at(t))) for t in range(start, end + 1, STEP)]


def detection_refs(incident: Incident) -> list[str]:
    return [t.ref for t in incident.triggers if t.kind == "detection"]


def entity_keys(results: list[tuple[int, EvaluationResult]]) -> set[str]:
    keys = {u.incident.entity_key for _, r in results for u in r.updates}
    keys |= {i.entity_key for _, r in results for i in r.open}
    return keys


# ---------------------------------------------------------------- S7 and S14 B


def test_s7_oom_kills_on_a_node_join_the_workloads_oom_incident() -> None:
    def inputs(t: int) -> Inputs:
        return Inputs(
            pods=pods(oom_pod(f"s7-mem-{S7_HASH}-aaaaa", t)),
            nodes=nodes(),
            detections=windows(t, OOM_TOP),
            workloads={S7: WorkloadState(S7, 1, 0)},
        )

    results = run(IncidentEngine(), inputs, 15, 300)
    assert entity_keys(results) == {S7}  # no node incident for the same failure
    assert not any(WORKER in r.pending for _, r in results)
    opened = [(t, u.incident) for t, r in results for u in r.updates if u.kind == "opened"]
    assert len(opened) == 1
    t_open, incident = opened[0]
    assert t_open == 60  # the detection opens it at once (the pod reasons alone would wait 120 s)
    final = results[-1][1].open[0]
    for current in (incident, final):
        assert (current.entity_kind, current.type, current.cause.rule) == ("workload", "oom", "oom")
    assert all(u.incident.type == "oom" for _, r in results for u in r.updates)
    assert "container web exited with code 137" in final.likely_cause
    assert detection_refs(final) == ["d_rules_worker-1_60"]  # one trigger per episode
    (trigger,) = [t for t in final.triggers if t.kind == "detection"]
    assert trigger.ts == ts(60)
    assert final.affected.nodes == ("worker-1",)
    assert final.severity == "critical"  # the workload's availability, as before
    # Its packs carry the detection as a D item.
    pack = build_incident_pack(
        final,
        redactor=Redactor(),
        max_context_tokens=6000,
        detections=[*windows(300, OOM_TOP), detection(60, OOM_TOP)],
    )
    assert [i.source for i in pack.items if i.kind == "detection"] == ["detection d_rules_worker-1_60"]


def test_s14b_container_restarts_on_a_node_join_the_crash_loop_incident() -> None:
    change, _ = image_change("v3", at_s=0)

    def inputs(t: int) -> Inputs:
        return Inputs(
            pods=pods(crash_pod(f"s14-web-{S14_HASH}-zzzzz", t)),
            nodes=nodes(),
            detections=windows(t, RESTARTS_TOP, risk=0.7),
            workloads={S14: WorkloadState(S14, 3, 3)},
            changes=[change],
        )

    results = run(IncidentEngine(), inputs, 15, 300)
    assert entity_keys(results) == {S14}
    opened = [u.incident for _, r in results for u in r.updates if u.kind == "opened"]
    assert len(opened) == 1
    final = results[-1][1].open[0]
    for current in (opened[0], final):
        assert (current.type, current.cause.rule) == ("crash_loop", "crash_loop")
        assert current.cause.change_id == change.id  # the likely trigger is still the image change
    assert all(u.incident.type == "crash_loop" for _, r in results for u in r.updates)
    assert detection_refs(final) == ["d_rules_worker-1_60"]


def test_a_crash_loop_back_off_event_alone_names_the_workload() -> None:
    """The pod is running (not ready) between back-offs and has not restarted per its status; the
    kubelet's BackOff Event about it is the restart signal."""
    name = f"s14-web-{S14_HASH}-eeeee"
    between = pod(name, template_hash=S14_HASH, ready=False)
    evs = events(
        event("BackOff", "Back-off restarting failed container web", name=name, first=ts(20), last=ts(55))
    )
    det = detection(60, RESTARTS_TOP)
    result = IncidentEngine().evaluate(
        at(60), Inputs(pods=pods(between), nodes=nodes(), events=evs, detections=[det])
    )
    (update,) = result.updates
    assert (update.incident.entity_key, update.incident.type) == (S14, "crash_loop")
    assert detection_refs(update.incident) == [det.id]


def test_the_detection_never_makes_a_pod_reason_incident_unknown() -> None:
    """`unknown` is the last row: with a pod reason seen, the detection never chooses the type."""
    cases = {
        "oom": {"OOMKilled": [""], "CrashLoopBackOff": [""], "Detection": [""]},
        "crash_loop": {"CrashLoopBackOff": [""], "Detection": [""]},
        "probe_failure": {"ContainerNotReady": [""], "Detection": [""]},
    }
    for expected, seen in cases.items():
        rule = classify(seen)
        assert rule is not None
        assert rule.id == expected


# ---------------------------------------------------------------- one target


def two_workloads(t: int) -> list[Any]:
    """On worker-1: `a-mem` with one OOM-killed pod, `b-crash` with two crash-looping pods (and three
    more on worker-2, which do not count for worker-1)."""
    raw = [oom_pod(f"a-mem-{S7_HASH}-aaaaa", t, owner="a-mem")]
    raw += [
        crash_pod(f"b-crash-{S14_HASH}-{s}", t, owner="b-crash", namespace="s7") for s in ("bbbbb", "ccccc")
    ]
    raw += [
        crash_pod(f"b-crash-{S14_HASH}-{s}", t, owner="b-crash", namespace="s7", node_name="worker-2")
        for s in ("ddddd", "eeeee", "fffff")
    ]
    return pods(*raw)


@pytest.mark.parametrize(
    ("features", "target", "other"),
    [
        (OOM_TOP, "apps/Deployment/s7/a-mem", "apps/Deployment/s7/b-crash"),  # OOM evidence first
        (RESTARTS_TOP, "apps/Deployment/s7/b-crash", "apps/Deployment/s7/a-mem"),  # then pods on the node
        ((("pod_restart_rate", 2.0),), "apps/Deployment/s7/b-crash", "apps/Deployment/s7/a-mem"),
    ],
    ids=["oom-kills", "container-restarts", "pod-restart-rate"],
)
def test_two_failing_workloads_on_the_node_get_the_detection_exactly_once(
    features: Sequence[tuple[str, float]], target: str, other: str
) -> None:
    det = detection(
        60, features, detector="holt-winters" if features[0][0] == "pod_restart_rate" else "rules"
    )
    result = IncidentEngine().evaluate(
        at(60), Inputs(pods=two_workloads(60), nodes=nodes(), detections=[det])
    )
    (update,) = result.updates  # only the target opens (a detection opens at once)
    assert update.kind == "opened"
    assert update.incident.entity_key == target
    assert detection_refs(update.incident) == [det.id]
    assert other in result.pending  # its pod reasons still wait for openAfterSeconds
    assert WORKER not in result.pending


def test_equal_failing_workloads_go_to_the_lower_key() -> None:
    raw = [
        crash_pod(f"zeta-{S14_HASH}-aaaaa", 60, owner="zeta", namespace="s7"),
        crash_pod(f"alpha-{S14_HASH}-bbbbb", 60, owner="alpha", namespace="s7"),
    ]
    det = detection(60, OOM_TOP)  # no OOM evidence on either: the pod count, then the key
    result = IncidentEngine().evaluate(at(60), Inputs(pods=pods(*raw), nodes=nodes(), detections=[det]))
    (update,) = result.updates
    assert update.incident.entity_key == "apps/Deployment/s7/alpha"
    assert set(result.pending) == {"apps/Deployment/s7/zeta"}


def test_one_episode_stays_with_the_workload_it_joined() -> None:
    """A second workload that later has more failing pods on the node does not take the episode."""
    a = "apps/Deployment/s7/a-crash"
    b = "apps/Deployment/s7/b-crash"

    def inputs(t: int) -> Inputs:
        raw = [crash_pod(f"a-crash-{S14_HASH}-aaaaa", t, owner="a-crash", namespace="s7")]
        if t >= 75:
            raw += [
                crash_pod(f"b-crash-{S14_HASH}-{s}", t, owner="b-crash", namespace="s7")
                for s in ("bbbbb", "ccccc")
            ]
        return Inputs(pods=pods(*raw), nodes=nodes(), detections=windows(t, RESTARTS_TOP))

    results = run(IncidentEngine(), inputs, 60, 180)
    opened = {
        u.incident.entity_key: (t, u.incident) for t, r in results for u in r.updates if u.kind == "opened"
    }
    assert opened[a][0] == 60
    assert b not in opened  # its own pod reasons (first seen at 75) open it only at 195
    final = {i.entity_key: i for i in results[-1][1].open}
    assert detection_refs(final[a]) == ["d_rules_worker-1_60"]
    assert set(final) == {a}


# ---------------------------------------------------------------- an open incident is a candidate


def test_an_open_workload_incident_with_a_pod_on_the_node_takes_the_detection() -> None:
    """The workload's pod shows no signal at this moment (Ready again, its OOM kill long ago), but its
    incident is open: the node's churn is still that workload's."""
    name = f"s7-mem-{S7_HASH}-aaaaa"

    def inputs(t: int) -> Inputs:
        if t <= 150:
            return Inputs(pods=pods(oom_pod(name, t)), nodes=nodes())
        recovered = pod(
            name,
            namespace="s7",
            owner="s7-mem",
            template_hash=S7_HASH,
            ready=True,
            last=("OOMKilled", 137, ts(10)),
            restarts=5,
        )
        detections = [detection(180, OOM_TOP)] if t >= 180 else []
        return Inputs(pods=pods(recovered), nodes=nodes(), detections=detections)

    results = run(IncidentEngine(), inputs, 15, 210)
    assert entity_keys(results) == {S7}
    opened = [(t, u.incident) for t, r in results for u in r.updates if u.kind == "opened"]
    assert [t for t, _ in opened] == [135]  # the pod reasons, held for openAfterSeconds
    final = results[-1][1].open[0]
    assert final.type == "oom"
    assert detection_refs(final) == ["d_rules_worker-1_180"]


# ---------------------------------------------------------------- stays on the node


@pytest.mark.parametrize(
    "workload_pods",
    [
        [oom_pod(f"s7-mem-{S7_HASH}-aaaaa", 60, node_name="worker-2")],  # failing on another node
        [  # restarted earlier, healthy now: no signal
            pod(f"s7-mem-{S7_HASH}-aaaaa", namespace="s7", owner="s7-mem", template_hash=S7_HASH, restarts=4)
        ],
        [  # a pull failure never restarted anything
            pod(
                f"s7-mem-{S7_HASH}-aaaaa",
                namespace="s7",
                owner="s7-mem",
                template_hash=S7_HASH,
                phase="Pending",
                ready=False,
                waiting=("ErrImagePull", "rpc error: code = NotFound desc = not found"),
            )
        ],
        [  # being deleted
            pod(
                f"s7-mem-{S7_HASH}-aaaaa",
                namespace="s7",
                owner="s7-mem",
                template_hash=S7_HASH,
                ready=False,
                running=False,
                waiting=("CrashLoopBackOff", "back-off 40s restarting failed container=web"),
                restarts=3,
                deleting=True,
            )
        ],
    ],
    ids=["other-node", "healthy", "image-pull", "deleting"],
)
def test_without_failing_pods_on_the_node_the_detection_stays_on_the_node(
    workload_pods: list[dict[str, Any]],
) -> None:
    det = detection(60, OOM_TOP)
    result = IncidentEngine().evaluate(
        at(60), Inputs(pods=pods(*workload_pods), nodes=nodes(), detections=[det])
    )
    (update,) = result.updates
    assert (update.incident.entity_key, update.incident.type) == (WORKER, "unknown")
    assert detection_refs(update.incident) == [det.id]
    assert "oom_kills_rate rose by 1.5" in update.incident.likely_cause
    assert "(rules on worker-1, risk 0.80)" in update.incident.likely_cause


def test_on_a_node_that_is_not_ready_the_detection_stays_on_the_node() -> None:
    det = detection(60, OOM_TOP)
    inputs = Inputs(
        pods=pods(oom_pod(f"s7-mem-{S7_HASH}-aaaaa", 60)), nodes=nodes(ready="Unknown"), detections=[det]
    )
    result = IncidentEngine().evaluate(at(60), inputs)
    (update,) = result.updates
    incident = update.incident
    assert (incident.entity_key, incident.type) == (WORKER, "node_down")
    assert detection_refs(incident) == [det.id]
    assert incident.affected.pod_keys == (f"/Pod/s7/s7-mem-{S7_HASH}-aaaaa",)  # rolled up, as before
    assert S7 not in result.pending


@pytest.mark.parametrize(
    "features",
    [
        (("cpu_saturation", 0.4), ("oom_kills_rate", 1.0)),  # a churn feature, but not the top one
        (("cpu_saturation", 0.4),),
    ],
    ids=["cpu-saturation", "cpu-only"],
)
def test_a_node_detection_without_a_churn_top_signal_is_routed_as_before(
    features: Sequence[tuple[str, float]],
) -> None:
    det = detection(60, features, detector="holt-winters")
    inputs = Inputs(pods=pods(oom_pod(f"s7-mem-{S7_HASH}-aaaaa", 60)), nodes=nodes(), detections=[det])
    result = IncidentEngine().evaluate(at(60), inputs)
    (update,) = result.updates
    assert (update.incident.entity_key, update.incident.type) == (WORKER, "unknown")
    assert detection_refs(update.incident) == [det.id]
    assert S7 in result.pending  # the workload's own reasons are untouched


def test_a_probe_topped_node_detection_never_joins_the_failing_workload() -> None:
    """A probe drop is not pod churn: it stays a node (or cluster) network signal, even with an
    OOM-looping pod on the node. Alone on one node it is held for openAfterSeconds (§9 Grouping)
    rather than opening at once, and the workload's own reasons are untouched."""
    det = detection(60, (("probe_dns_success", -0.4),), detector="holt-winters")
    inputs = Inputs(pods=pods(oom_pod(f"s7-mem-{S7_HASH}-aaaaa", 60)), nodes=nodes(), detections=[det])
    result = IncidentEngine().evaluate(at(60), inputs)
    assert not [u for u in result.updates if det.id in detection_refs(u.incident)]  # joined nothing
    assert all(u.incident.entity_key != WORKER for u in result.updates)  # held, not opened at once
    assert S7 in result.pending


# ---------------------------------------------------------------- late windows


def test_a_late_churn_detection_joins_the_workload_and_starts_at_its_window() -> None:
    det = detection(300, OOM_TOP, evaluated=900)  # skipped at 300, scored once the store came back
    inputs = Inputs(pods=pods(oom_pod(f"s7-mem-{S7_HASH}-aaaaa", 900)), nodes=nodes(), detections=[det])
    result = IncidentEngine().evaluate(at(900), inputs)
    (update,) = result.updates
    assert (update.incident.entity_key, update.incident.type) == (S7, "oom")
    (trigger,) = [t for t in update.incident.triggers if t.kind == "detection"]
    assert (trigger.ref, trigger.ts) == (det.id, ts(300))  # the window's time, not when it was scored
    assert WORKER not in result.pending


# ---------------------------------------------------------------- the feature list


def test_the_pod_churn_features_are_the_catalogues_restart_features_plus_oom_kills() -> None:
    """Drain masking's churn list (`churn: true`) holds `pending_pods` (Pending pods, not restarts) and
    leaves out `oom_kills_rate` (drains never OOM-kill); every other churn feature is a restart count."""
    catalogue = load_catalogue()
    restarts = catalogue.churn_features - {"pending_pods"}
    assert restarts | {"oom_kills_rate"} == POD_CHURN_FEATURES
    for name in POD_CHURN_FEATURES:
        feature = catalogue.get(name)
        assert "node" in feature.entity_kinds
        assert feature.bad_direction == "high"

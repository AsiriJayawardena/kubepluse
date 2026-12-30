"""The signals of a change and the verdict about it (data-formats §11, "Verification"): one part for each
row of the table, then the times."""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

import pytest

from incidentfixtures import T0, deployment, pod, ts
from kubepulse.fixes import verify
from kubepulse.fixes.verdict import MARGIN_S, Judgement, judge
from kubepulse.fixes.verify import Reading, Report, Scene, Subject, baseline, helped, readings
from kubepulse.incidents.signals import PodState, pod_from_object

WEB = "apps/Deployment/s14/s14-web"
OPEN_AFTER = timedelta(seconds=120)
NODES = frozenset({"a", "b", "c"})


# ---------------------------------------------------------------- the pieces


def change(action: str = "rollback_change", **target: Any) -> dict[str, Any]:
    """An approved candidate, as the record holds it."""
    where = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "s14", "name": "s14-web", "uid": "u"}
    path = "/spec/template/spec/containers/0/image"
    return {
        "id": "A1",
        "action": action,
        "target": {**where, **target},
        "operations": [
            {"op": "test", "path": path, "value": "v2"},
            {"op": "replace", "path": path, "value": "v1"},
        ],
        "previous_revision": None,
        "hold_s": 120,
        "wait_s": 600,
    }


def web(
    *,
    generation: int = 2,
    seen: int | None = None,
    new: int = 3,
    ready: int = 3,
    total: int = 3,
    **options: Any,
) -> dict[str, Any]:
    obj = deployment(generation=generation, available=ready, **options)
    seen = generation if seen is None else seen
    obj["status"] = {
        "observedGeneration": seen,
        "replicas": total,
        "updatedReplicas": new,
        "readyReplicas": ready,
        "availableReplicas": ready,
    }
    return obj


def of(kind: str, status: Mapping[str, Any], **spec: Any) -> dict[str, Any]:
    obj = deployment(generation=2)
    obj["kind"] = kind
    obj["spec"] |= spec
    obj["status"] = {"observedGeneration": 2, **status}
    return obj


def pods(*names: str, **options: Any) -> tuple[PodState, ...]:
    return tuple(pod_from_object(pod(name, **options)) for name in names)


OLD = pods("old-1", "old-2", "old-3")
STUCK = pods("bad", phase="Pending", ready=False, running=False, waiting=("ImagePullBackOff", "not found"))
NEW = pods("new-1", "new-2", "new-3")


def scene(workload: Mapping[str, Any] | None = None, seen: Iterable[PodState] = (), **parts: Any) -> Scene:
    parts = {"subject": Subject("workload", WEB), "nodes": NODES, "ready_nodes": NODES, **parts}
    return Scene(at=T0, target=parts.pop("target", workload), workload=workload, pods=tuple(seen), **parts)


def remember(chosen: Mapping[str, Any], before: Scene) -> dict[str, Any]:
    trigger = {"type": "finding" if before.subject.about == "finding" else "incident", "id": "f_1"}
    return baseline({"trigger": trigger}, chosen, before)


def read(chosen: Mapping[str, Any], before: Scene, after: Scene | None) -> dict[str, Reading]:
    found = readings(chosen, remember(chosen, before), after, open_after=OPEN_AFTER)
    names = [r.name for r in found]
    assert len(names) == len(set(names))
    return {r.name: r for r in found}


def results(found: Mapping[str, Reading]) -> dict[str, str]:
    return {name: reading.result for name, reading in found.items()}


BROKEN = scene(web(generation=2, new=1, ready=3, total=4), [*OLD, *STUCK])  # S14: a rollout that hangs
REPAIRED = scene(web(generation=3), NEW)


# ---------------------------------------------------------------- a rollout


def test_a_finished_rollout_meets_every_signal() -> None:
    found = read(change(), BROKEN, REPAIRED)
    assert set(results(found).values()) == {"met"}
    assert list(found) == ["rollout_complete", "enough_pods", "no_incident_signal", "new_pods_start"]
    done = found["rollout_complete"]
    assert (done.before, done.target, done.value, done.source) == ("3 of 3", "all", "3 of 3", "object status")


@pytest.mark.parametrize(
    ("workload", "value"),
    [
        (web(generation=2), "0 of 3"),  # the cache has not seen the change yet
        (web(generation=3, seen=2), "0 of 3"),  # the controller has not
        (web(generation=3, new=2, total=4), "2 of 3"),  # one old pod is left
        (web(generation=3, new=3, ready=2), "2 of 3"),  # a new pod is not ready
        (web(generation=3, new=3, total=4), "3 of 3"),  # an old pod still runs beside the new ones
    ],
)
def test_an_unfinished_rollout_is_not_met(workload: dict[str, Any], value: str) -> None:
    rollout = read(change(), BROKEN, scene(workload, NEW))["rollout_complete"]
    assert (rollout.result, rollout.value, rollout.breaks_after) == ("not_met", value, None)


def test_a_deleted_workload_cannot_be_read() -> None:
    found = read(change(), BROKEN, scene(None))
    assert found["rollout_complete"].result == found["enough_pods"].result == "missing"


@pytest.mark.parametrize(
    ("kind", "status", "spec", "complete"),
    [
        (
            "DaemonSet",
            {"desiredNumberScheduled": 2, "updatedNumberScheduled": 2, "numberAvailable": 2},
            {},
            True,
        ),
        (
            "DaemonSet",
            {"desiredNumberScheduled": 2, "updatedNumberScheduled": 1, "numberAvailable": 2},
            {},
            False,
        ),
        (
            "DaemonSet",
            {"desiredNumberScheduled": 2, "updatedNumberScheduled": 2, "numberAvailable": 1},
            {},
            False,
        ),
        (
            "StatefulSet",
            {"replicas": 3, "updatedReplicas": 3, "readyReplicas": 3, "availableReplicas": 3},
            {},
            True,
        ),
        (
            "StatefulSet",
            {"replicas": 3, "updatedReplicas": 1, "readyReplicas": 3, "availableReplicas": 3},
            {},
            False,
        ),
        (
            "StatefulSet",
            {"replicas": 3, "updatedReplicas": 1, "readyReplicas": 3, "availableReplicas": 3},
            {"updateStrategy": {"rollingUpdate": {"partition": 2}}},
            True,
        ),
    ],
)
def test_the_other_kinds_with_copies(
    kind: str, status: dict[str, Any], spec: dict[str, Any], complete: bool
) -> None:
    before, after = of(kind, status, **spec), of(kind, status, **spec)
    after["metadata"]["generation"] = after["status"]["observedGeneration"] = 3
    found = read(
        change(kind=kind),
        scene(before, subject=Subject("workload", f"apps/{kind}/s14/s14-web")),
        scene(after),
    )
    assert (found["rollout_complete"].result == "met") is complete


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (STUCK, "ImagePullBackOff"),
        (pods("new", ready=False, waiting=("CrashLoopBackOff", "")), "CrashLoopBackOff"),
        (pods("new", ready=False, waiting=("CreateContainerConfigError", "")), "CreateContainerConfigError"),
        (pods("new", last=("OOMKilled", 137, ts(-1))), "OOMKilled"),
    ],
)
def test_a_new_pod_that_fails_ends_the_wait_at_once(bad: tuple[PodState, ...], why: str) -> None:
    after = scene(web(generation=3, new=1), [*OLD, *bad])
    before = scene(web(), OLD)
    start = read(change(), before, after)["new_pods_start"]
    assert (start.result, start.breaks_after) == ("not_met", 0)
    assert why in (start.value or "")
    assert why in start.why
    # The pods of before are the reason for the fix. They do not count against it.
    assert read(change(), scene(web(), [*OLD, *bad]), after)["new_pods_start"].result == "met"


def test_a_new_pod_on_its_way_is_no_failure() -> None:
    starting = pods("new", phase="Pending", ready=False, running=False, waiting=("ContainerCreating", ""))
    found = read(change(), BROKEN, scene(web(generation=3, new=1), [*OLD, *starting]))
    assert found["new_pods_start"].result == "met"


def test_signs_of_the_incident() -> None:
    sign = read(change(), BROKEN, scene(web(generation=3), [*NEW, *STUCK]))["no_incident_signal"]
    assert (sign.result, sign.value) == ("not_met", "bad: ImagePullBackOff")
    leaving = pods("bad", ready=False, waiting=("CrashLoopBackOff", ""), deleting=True)
    assert (
        read(change(), BROKEN, scene(web(generation=3), [*NEW, *leaving]))["no_incident_signal"].result
        == "met"
    )
    many = pods(*(f"p{i}" for i in range(5)), ready=False, waiting=("CrashLoopBackOff", ""))
    value = read(change(), BROKEN, scene(web(generation=3), many))["no_incident_signal"].value
    assert value == "p0: CrashLoopBackOff, p1: CrashLoopBackOff, p2: CrashLoopBackOff and 2 more"


@pytest.mark.parametrize(
    ("strategy", "wanted", "least"),
    [
        ({}, 3, 3),  # 25% of 3, rounded down
        ({}, 8, 6),
        ({"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 1}}, 3, 2),
        ({"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": "50%"}}, 3, 2),
        ({"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": 0, "maxSurge": 0}}, 3, 2),
        ({"type": "RollingUpdate", "rollingUpdate": {"maxUnavailable": "10%", "maxSurge": "0%"}}, 3, 2),
        ({"type": "Recreate"}, 3, 0),
    ],
)
def test_how_many_pods_may_be_missing(strategy: dict[str, Any], wanted: int, least: int) -> None:
    def app(ready: int, generation: int) -> dict[str, Any]:
        obj = web(generation=generation, ready=ready, replicas=wanted)
        obj["spec"]["strategy"] = strategy
        return obj

    before = scene(app(wanted, 2))
    at_least = read(change(), before, scene(app(least, 3)))["enough_pods"]
    assert (at_least.result, at_least.breaks_after) == ("met", 60)
    if least:
        fewer = read(change(), before, scene(app(least - 1, 3)))["enough_pods"]
        assert (fewer.result, fewer.before, fewer.value) == ("not_met", str(wanted), str(least - 1))


def test_a_daemonset_and_a_statefulset_round_up() -> None:
    status = {"desiredNumberScheduled": 5, "updatedNumberScheduled": 5, "numberAvailable": 5}
    before = of("DaemonSet", status, updateStrategy={"rollingUpdate": {"maxUnavailable": "30%"}})
    after = copy.deepcopy(before)
    after["status"]["numberAvailable"] = 3
    subject = Subject("workload", "apps/DaemonSet/s14/s14-web")
    chosen = change(kind="DaemonSet")
    assert read(chosen, scene(before, subject=subject), scene(after))["enough_pods"].result == "met"
    after["status"]["numberAvailable"] = 2
    assert read(chosen, scene(before, subject=subject), scene(after))["enough_pods"].result == "not_met"


def test_fewer_pods_do_not_count_when_there_were_none() -> None:
    before = scene(web(ready=0), STUCK)
    assert read(change(), before, scene(web(generation=3, ready=0)))["enough_pods"].result == "met"


def test_fewer_pods_are_fine_when_fewer_are_wanted() -> None:
    """An autoscaler, or a person, scales down while the change is watched."""
    before = scene(web(generation=2, new=1, ready=8, total=10, replicas=10), [*OLD, *STUCK])
    scaled = web(generation=4, new=3, ready=3, total=3, replicas=3)
    assert set(results(read(change(), before, scene(scaled, NEW))).values()) == {"met"}
    halved = web(generation=4, new=5, ready=2, total=5, replicas=5)
    assert read(change(), before, scene(halved, NEW))["enough_pods"].result == "not_met"


def test_nothing_is_proven_without_pods() -> None:
    before = scene(web(generation=2, new=1, ready=0, total=3), STUCK)
    empty = web(generation=4, new=0, ready=0, total=0, replicas=0)
    done = read(change(), before, scene(empty))["rollout_complete"]
    assert (done.result, done.value) == ("missing", "0 of 0")
    assert "scaled to 0" in done.why


def test_a_change_of_another_object_needs_no_rollout() -> None:
    """The incident of a workload, and the change was made to its ConfigMap."""
    chosen = change(apiVersion="v1", kind="ConfigMap", name="settings")
    chosen["operations"] = [{"op": "replace", "path": "/data/mode", "value": "a"}]
    before, after = scene(web(ready=0), STUCK), scene(web(ready=3), NEW)
    found = read(chosen, before, after)
    assert results(found) == {"pods_ready": "met", "enough_pods": "met", "no_incident_signal": "met"}
    assert read(chosen, before, scene(web(ready=2), NEW))["pods_ready"].value == "2 of 3"


def test_a_label_of_the_object_needs_no_rollout() -> None:
    chosen = change()
    chosen["operations"] = [{"op": "replace", "path": "/metadata/labels/team", "value": "a"}]
    assert "rollout_complete" not in read(chosen, BROKEN, REPAIRED)


def test_previous_revision_and_restart_are_judged_like_a_rollback() -> None:
    previous = {**change("previous_revision"), "operations": None}
    restart = change("restart_workload")
    expected = list(read(change(), BROKEN, REPAIRED))
    assert list(read(previous, BROKEN, REPAIRED)) == list(read(restart, BROKEN, REPAIRED)) == expected


# ---------------------------------------------------------------- the other rows of the table


def test_more_memory_also_needs_a_node_with_room() -> None:
    chosen = change("raise_memory_limit")
    waiting = pods("new", phase="Pending", ready=False, running=False, unschedulable=("0/3 nodes", ts(-5)))
    found = read(chosen, BROKEN, scene(web(generation=3, new=1), [*OLD, *waiting]))["new_pods_scheduled"]
    assert (found.result, found.value, found.breaks_after) == ("not_met", "new", 120)
    assert read(chosen, BROKEN, REPAIRED)["new_pods_scheduled"].result == "met"
    assert "new_pods_scheduled" not in read(change(), BROKEN, REPAIRED)


def test_a_cronjob_is_judged_by_its_next_pod() -> None:
    chosen = change("raise_memory_limit", apiVersion="batch/v1", kind="CronJob")
    subject = Subject("workload", "batch/CronJob/s14/s14-web")
    job = {"apiVersion": "batch/v1", "kind": "CronJob", "metadata": {"generation": 1}, "spec": {}}
    before = scene(
        job, pods("run-1", last=("OOMKilled", 137, ts(-600)), phase="Failed", ready=False), subject=subject
    )
    # The next run can be hours away. That says nothing about the change.
    assert read(chosen, before, scene(job, before.pods))["pod_ran"].result == "missing"
    failed = [*before.pods, *pods("run-2", last=("OOMKilled", 137, ts(0)), phase="Failed", ready=False)]
    assert read(chosen, before, scene(job, failed))["pod_ran"].result == "not_met"
    ended = [*before.pods, *pods("run-2", phase="Succeeded", ready=False, running=False)]
    found = read(chosen, before, scene(job, ended))
    assert (found["pod_ran"].result, found["pod_ran"].value) == ("met", "run-2")
    assert "enough_pods" not in found
    assert "rollout_complete" not in found


COREDNS = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "kube-system", "name": "coredns"}
GOOD = {n: Report(cross_node=1.0, dns=1.0) for n in NODES}
CLUSTER = Subject("cluster")


def test_dns_needs_a_fresh_report_from_every_node() -> None:
    chosen = change(**COREDNS)
    before = scene(
        subject=CLUSTER, reports={n: Report(1.0, 0.0) for n in NODES}, dns_pods=pods("dns-1", "dns-2")
    )
    good = dataclasses.replace(before, reports=GOOD)
    assert results(read(chosen, before, good)) == {"dns": "met", "dns_pods": "met"}
    low = dataclasses.replace(before, reports={**GOOD, "b": Report(1.0, 0.899)})
    dns = read(chosen, before, low)["dns"]
    assert (dns.result, dns.value, dns.target) == ("not_met", "89% on b", "at least 90% on every node")
    silent = dataclasses.replace(before, reports={n: GOOD[n] for n in ("a", "b")})
    dns = read(chosen, before, silent)["dns"]
    assert (dns.result, dns.why) == ("missing", "There is no fresh report from c.")
    # A node that was removed meanwhile, or was not Ready before, has nothing to say.
    gone = dataclasses.replace(silent, nodes=frozenset({"a", "b"}))
    assert read(chosen, before, gone)["dns"].result == "met"
    was_off = dataclasses.replace(before, ready_nodes=frozenset({"a", "b"}))
    assert read(chosen, was_off, silent)["dns"].result == "met"


def test_without_any_report_dns_is_missing() -> None:
    before = scene(subject=CLUSTER)
    dns = read(change(**COREDNS), before, before)["dns"]
    assert (dns.result, dns.value) == ("missing", None)
    nothing = scene(subject=CLUSTER, nodes=frozenset(), ready_nodes=frozenset())
    assert read(change(**COREDNS), nothing, nothing)["dns"].why == "There is no fresh report from any node."


def test_a_dns_pod_that_stops_being_ready_ends_the_wait() -> None:
    chosen = change(**COREDNS)
    before = scene(subject=CLUSTER, reports=GOOD, dns_pods=(*pods("dns-1"), *pods("dns-2", ready=False)))
    broken = dataclasses.replace(before, dns_pods=pods("dns-1", "dns-2", ready=False))
    found = read(chosen, before, broken)["dns_pods"]
    assert (found.result, found.breaks_after, found.before, found.value) == (
        "not_met",
        0,
        "1 ready",
        "0 ready",
    )
    assert "dns-1" in found.why
    assert "dns-2" not in found.why
    replaced = dataclasses.replace(before, dns_pods=pods("dns-3"))
    assert read(chosen, before, replaced)["dns_pods"].result == "met"


def test_an_incident_of_the_cluster_or_a_node_asks_the_nodes() -> None:
    """A change to another object than a workload: only the nodes can say whether it helped."""
    chosen = change(apiVersion="networking.k8s.io/v1", kind="NetworkPolicy", name="deny")
    before = scene(subject=CLUSTER, reports=GOOD)
    assert list(read(chosen, before, before)) == ["cross_node", "dns"]
    node = scene(subject=Subject("node", node="b"), reports=GOOD)
    off = dataclasses.replace(node, ready_nodes=frozenset({"a", "c"}))
    assert results(read(chosen, node, node)) == {"node_ready": "met", "cross_node": "met", "dns": "met"}
    assert read(chosen, node, off)["node_ready"].result == "not_met"
    both = scene(web(generation=2), OLD, subject=Subject("cluster", WEB), reports=GOOD)
    after = scene(web(generation=3), NEW, subject=Subject("cluster", WEB), reports=GOOD)
    assert {"cross_node", "dns", "rollout_complete"} <= set(read(change(), both, after))


# ---------------------------------------------------------------- the risks before an upgrade


def finding(action: str, workload: str | None = None, **target: Any) -> tuple[dict[str, Any], Subject]:
    return change(action, **target), Subject("finding", workload)


def test_accepting_a_new_label() -> None:
    chosen, subject = finding(
        "accept_new_label", apiVersion="crd.projectcalico.org/v1", kind="BGPPeer", name="p"
    )
    picked = {"spec.nodeSelector": ["a"]}
    before = scene(subject=subject, reports=GOOD, findings=("f_1",), selected=picked)
    after = dataclasses.replace(before, findings=())
    found = read(chosen, before, after)
    assert results(found) == dict.fromkeys(
        ["finding_gone", "same_nodes", "cross_node", "cross_node_kept"], "met"
    )
    more = dataclasses.replace(after, selected={"spec.nodeSelector": ["a", "b"]})
    assert "b" in read(chosen, before, more)["same_nodes"].why
    fewer = dataclasses.replace(after, selected={})
    assert read(chosen, before, fewer)["same_nodes"].result == "not_met"
    # A node that joined or left meanwhile says nothing about the selector.
    joined = dataclasses.replace(more, nodes=NODES | {"d"}, selected={"spec.nodeSelector": ["a", "d"]})
    assert read(chosen, before, joined)["same_nodes"].result == "met"
    unreadable = dataclasses.replace(after, selected=None)
    assert read(chosen, before, unreadable)["same_nodes"].result == "missing"


@pytest.mark.parametrize(
    ("ratio", "kept", "breaks"), [(0.95, "met", 45), (0.8, "met", 45), (0.79, "not_met", 45)]
)
def test_a_node_that_loses_its_connection(ratio: float, kept: str, breaks: float) -> None:
    chosen, subject = finding("accept_new_label", kind="BGPPeer")
    before = scene(subject=subject, reports=GOOD, findings=("f_1",), selected={"s": ["a"]})
    after = dataclasses.replace(before, reports={**GOOD, "b": Report(ratio, 1.0)})
    found = read(chosen, before, after)
    assert (found["cross_node_kept"].result, found["cross_node_kept"].breaks_after) == (kept, breaks)
    assert found["cross_node"].result == ("met" if ratio >= 0.9 else "not_met")
    # A node without a report is no loss: it is missing in the other signal.
    silent = dataclasses.replace(before, reports={"a": Report(1.0, 1.0)})
    assert results(read(chosen, before, silent))["cross_node_kept"] == "met"
    assert results(read(chosen, before, silent))["cross_node"] == "missing"


def test_one_node_has_nobody_to_reach() -> None:
    chosen, subject = finding("accept_new_label", kind="BGPPeer")
    one = frozenset({"a"})
    before = scene(subject=subject, nodes=one, ready_nodes=one, findings=("f_1",), selected={"s": ["a"]})
    assert list(read(chosen, before, before)) == ["finding_gone", "same_nodes"]


def test_a_new_label_for_a_workload_also_needs_its_rollout() -> None:
    chosen, subject = finding("accept_new_label", WEB)
    before = scene(web(), OLD, subject=subject, reports=GOOD, findings=("f_1",), selected={"s": ["a"]})
    after = scene(web(generation=3), NEW, subject=subject, reports=GOOD, findings=(), selected={"s": ["a"]})
    found = read(chosen, before, after)
    assert {"rollout_complete", "new_pods_start", "enough_pods"} < set(found)
    assert set(results(found).values()) == {"met"}


@pytest.mark.parametrize(
    ("now", "result"),
    [((), "met"), (("f_2",), "met"), (("f_1",), "not_met"), (("f_2", "f_3"), "not_met"), (None, "missing")],
)
def test_whether_the_finding_is_gone(now: tuple[str, ...] | None, result: str) -> None:
    """`f_2` was there before and is another problem of the object. `f_3` is the same risk in a new place."""
    chosen, subject = finding("add_toleration", WEB)
    before = scene(web(), OLD, subject=subject, findings=("f_1", "f_2"))
    after = scene(web(generation=3), NEW, subject=subject, findings=now)
    found = read(chosen, before, after)
    assert found["finding_gone"].result == result
    assert list(found) == ["finding_gone", "rollout_complete", "new_pods_start", "enough_pods"]


def test_two_copies() -> None:
    chosen, subject = finding("scale_out", WEB)
    before = scene(web(ready=1, new=1, total=1, replicas=1), subject=subject, findings=("f_1",))
    after = scene(web(generation=3, ready=2, new=2, total=2, replicas=2), subject=subject, findings=())
    found = read(chosen, before, after)
    assert results(found) == {"finding_gone": "met", "rollout_complete": "met"}
    assert all(r.breaks_after is None for r in found.values())


def test_a_budget_that_allows_a_disruption() -> None:
    chosen, subject = finding("relax_pdb", apiVersion="policy/v1", kind="PodDisruptionBudget")

    def budget(generation: int, seen: int, allowed: int, found: tuple[str, ...] = ()) -> Scene:
        status = {"observedGeneration": seen, "disruptionsAllowed": allowed}
        obj = {"kind": "PodDisruptionBudget", "metadata": {"generation": generation}, "status": status}
        return scene(target=obj, subject=subject, findings=found)

    before = budget(1, 1, 0, ("f_1",))
    found = read(chosen, before, budget(2, 2, 1))
    assert results(found) == {"finding_gone": "met", "disruption_allowed": "met"}
    assert (found["disruption_allowed"].before, found["disruption_allowed"].value) == ("0", "1")
    for later in (budget(1, 1, 1), budget(2, 1, 1), budget(2, 2, 0)):
        assert read(chosen, before, later)["disruption_allowed"].result == "not_met"
    gone = scene(subject=subject, findings=None)
    assert read(chosen, before, gone)["disruption_allowed"].result == "missing"


def test_an_unknown_action_is_a_mistake() -> None:
    with pytest.raises(ValueError, match="turn_it_off"):
        read(change("turn_it_off"), BROKEN, REPAIRED)


def test_every_action_has_signals() -> None:
    from kubepulse.fixes.model import ACTIONS

    for action in ACTIONS:
        assert read(change(action), BROKEN, REPAIRED)


def test_without_a_scene_everything_is_missing() -> None:
    found = read(change(), BROKEN, None)
    assert set(results(found).values()) == {"missing"}
    assert {r.why for r in found.values()} == {verify.OUT_OF_DATE}
    assert list(found) == list(read(change(), BROKEN, REPAIRED))


# ---------------------------------------------------------------- not fixed, but better


@pytest.mark.parametrize(
    ("ready", "seen", "better"),
    [
        (2, NEW, True),
        (1, NEW, False),  # no more than before
        (3, NEW, False),  # that is all of them
        (2, [*NEW, *STUCK], False),  # one of them fails
        (2, [*NEW, *pods("late", phase="Pending", ready=False, running=False)], True),
    ],
)
def test_more_pods_than_before(ready: int, seen: list[PodState], better: bool) -> None:
    before = remember(change(), scene(web(ready=1), OLD))
    after = scene(web(generation=3, ready=ready), seen)
    assert helped(change(), before, after) is better
    assert not helped(change("add_toleration"), before, after)
    assert not helped(change(), before, None)


# ---------------------------------------------------------------- the verdict


def reading(name: str = "one", result: Any = "met", breaks: float | None = None) -> Reading:
    return Reading(name, "A sign", "object status", result, why=f"{name} is wrong.", breaks_after=breaks)


UNDO_AT = 600


def verdict(
    at: float, *now: Reading, before: Judgement | None = None, since: float = 0, **options: Any
) -> Judgement:
    options = {"hold_s": 120, "undo_at": ts(UNDO_AT), "watched_since": ts(since), **options}
    return judge(now, () if before is None else before.signals, now=ts(at), **options)


def test_a_change_works_when_every_signal_holds_long_enough() -> None:
    first = verdict(0, reading("a"), reading("b", "not_met"))
    assert first.verdict is None
    assert [s["since"] for s in first.signals] == [ts(0), ts(0)]
    second = verdict(50, reading("a"), reading("b"), before=first)
    assert [s["since"] for s in second.signals] == [ts(0), ts(50)]
    assert verdict(169, reading("a"), reading("b"), before=second).verdict is None
    works = verdict(170, reading("a"), reading("b"), before=second)
    assert (works.verdict, works.detail) == ("works", "Every signal was good for 120 seconds.")


def test_a_signal_that_fails_again_starts_over() -> None:
    good = verdict(0, reading())
    bad = verdict(100, reading(result="missing"), before=good)
    again = verdict(110, reading(), before=bad)
    assert verdict(229, reading(), before=again).verdict is None
    assert verdict(230, reading(), before=again).verdict == "works"


def test_nobody_vouches_for_the_time_before_the_watch_began() -> None:
    """After a restart of core the record says "met since 10:00:00", but nobody has looked meanwhile."""
    good = verdict(0, reading())
    later = verdict(200, reading(), before=good, since=200)
    assert later.verdict is None
    assert later.signals[0]["since"] == ts(200)
    assert verdict(320, reading(), before=later, since=200).verdict == "works"


def test_nothing_to_hold() -> None:
    now = verdict(0, reading(), hold_s=0)
    assert (now.verdict, now.detail) == ("works", "Every signal is good.")


@pytest.mark.parametrize("limit", [0, 60])
def test_an_early_undo(limit: float) -> None:
    bad = [reading("a"), reading("b", "not_met", limit)]
    first = verdict(0, *bad)
    if limit:
        assert first.verdict is None
        assert verdict(59, *bad, before=first).verdict is None
        first = verdict(60, *bad, before=first)
    assert first.verdict == "does_not_work"
    assert first.detail.startswith("b is wrong.")
    # What cannot be seen never breaks anything early, and other signals have the whole time.
    assert (
        verdict(
            300, reading("b", "missing", limit), before=verdict(0, reading("b", "missing", limit))
        ).verdict
        is None
    )
    assert verdict(300, reading("c", "not_met"), before=verdict(0, reading("c", "not_met"))).verdict is None


def test_when_the_time_is_over() -> None:
    last = UNDO_AT - MARGIN_S
    assert verdict(last - 1, reading("a", "not_met")).verdict is None
    wrong = verdict(last, reading("a"), reading("b", "missing"), reading("c", "not_met"))
    assert (wrong.verdict, wrong.detail) == ("does_not_work", "The time is over. c is wrong.")
    missing = verdict(last, reading("a"), reading("b", "missing"))
    assert (missing.verdict, missing.detail) == ("cannot_tell", "The time is over. b is wrong.")
    partly = verdict(last, reading("c", "not_met"), partly=True)
    assert partly.verdict == "partly_works"
    assert "c is wrong." in partly.detail
    assert verdict(last - 1, reading("c", "not_met"), partly=True).verdict is None
    short = verdict(last, reading("a"), before=verdict(last - 30, reading("a")))
    assert short.verdict == "cannot_tell"
    assert ts(last - 30) in short.detail


def test_a_long_reason_is_cut() -> None:
    long = dataclasses.replace(reading("a", "not_met", 0), why="x" * 5000)
    assert len(verdict(0, long).detail) == 1024  # crds.md

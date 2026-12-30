"""The actions for incidents (data-formats §11): for each one a case where it is offered, cases where it
is not, and one where another candidate competes with it."""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

import pytest

from fixfixtures import (
    COREFILE,
    RESTARTED,
    REVISION,
    World,
    container_of,
    edited,
    incident,
    key_of,
    killed_pod,
    memory_node,
    oom_app,
    replica_set,
    rollout,
    s5,
    s7,
    s8,
    s14,
    s15,
    world,
)
from incidentfixtures import T0, configmap, deployment, mf, record, ts
from kubepulse.fixer.owners import FIELD_MANAGER
from kubepulse.fixes.model import Candidate, Plan
from kubepulse.fixes.plan import tried_changes
from kubepulse.incidents.links import link, views

CONTAINER = "/spec/template/spec/containers/0"
HISTORY = "deployment.kubernetes.io/revision-history"


def ranked(plan: Plan) -> list[Candidate]:
    return sorted(plan.candidates, key=lambda c: c.rule_rank)


def only(plan: Plan) -> Candidate:
    (candidate,) = plan.candidates
    return candidate


def why(plan: Plan, action: str) -> str:
    (reason,) = [d.reason for d in plan.dropped if d.action == action]
    return reason


def actions(plan: Plan) -> list[str]:
    return [c.action for c in ranked(plan)]


def one_change(old: dict[str, Any], change: Any, type_: str = "crash_loop") -> World:
    """An incident on `old` after one change to it by a person."""
    new = edited(old, change)
    made = record("update", old, new)
    return world(incident(type_, key_of(new), cause=made, linked=[made]), [made], new)


# ---------------------------------------------------------------- rollback_change


def test_a_rollback_puts_the_old_value_back() -> None:
    candidate = only(s14().plan())
    old, new = "kind-registry:5000/s14-web:v1", "kind-registry:5000/s14-web:v2"
    assert candidate.operations == (
        {"op": "test", "path": f"{CONTAINER}/image", "value": new},
        {"op": "replace", "path": f"{CONTAINER}/image", "value": old},
    )
    assert "image web" in candidate.title
    assert candidate.restarts_pods


def test_a_field_that_was_removed_must_still_be_absent() -> None:
    """The fixer writes a removed field only when nobody has set it again in between."""
    plan = one_change(deployment(), lambda d: container_of(d).pop("readinessProbe"), "probe_failure").plan()
    path = f"{CONTAINER}/readinessProbe"
    probe = {"httpGet": {"path": "/healthz", "port": 8080}}
    assert only(plan).operations == (
        {"op": "test", "path": path},
        {"op": "add", "path": path, "value": probe},
    )


def test_the_rollback_of_the_dns_setting_shows_no_restart() -> None:
    candidate = only(s5().plan())
    assert (candidate.restarts_pods, candidate.works_when) == (False, "Names resolve again on every node")
    (entry,) = candidate.diff
    assert (entry.path, entry.after) == ("/data/Corefile", COREFILE)


def test_a_hidden_value_cannot_be_put_back() -> None:
    assert "never keeps them" in why(s8().plan(), "rollback_change")
    assert "never keeps them" in why(s7().plan(), "rollback_change")


def test_an_object_that_was_created_broken_has_no_rollback() -> None:
    app = deployment()
    made = record("create", None, app)
    document = incident("image_pull", key_of(app), rule="image_pull.not_found", cause=made, linked=[made])
    plan = world(document, [made], *rollout(app, ready=[0])).plan()
    assert plan.candidates == ()
    assert "undoing it would delete it" in why(plan, "rollback_change")
    assert why(plan, "previous_revision") == "it has no earlier version"


def test_what_a_controller_changed_is_not_undone() -> None:
    assert s15().plan().dropped == ()  # not even a suspect
    by_controller = s14()
    by_controller.changes[0].update(actor="controller", manager="shop-operator")
    assert "shop-operator made this change by itself" in why(by_controller.plan(), "rollback_change")


def test_a_change_that_did_not_cause_it_is_not_offered() -> None:
    """A restart, a change made after the first signal, and one to an earlier object of the same name."""

    def changed(**fields: Any) -> World:
        made = s14()
        made.incident["cause"]["change_id"] = None
        made.changes[0].update(fields)
        return made

    assert actions(changed().plan()) == ["rollback_change"]
    assert actions(changed(ts=ts(45)).plan()) == ["previous_revision"]
    annotation = f"spec.template.metadata.annotations[{RESTARTED}]"
    assert actions(changed(fields=[annotation]).plan()) == ["previous_revision"]
    remade = changed()
    remade.objects[0]["metadata"]["creationTimestamp"] = ts(12)
    assert actions(remade.plan()) == ["previous_revision"]


def test_a_change_of_another_kind_does_not_explain_an_image_that_cannot_be_pulled() -> None:
    plan = one_change(deployment(), lambda d: container_of(d).update(command=["serve"]), "image_pull")
    plan.incident["cause"].update(rule="image_pull.not_found", change_id=None)
    assert plan.plan().candidates == ()


def test_the_planned_maintenance_of_a_node_is_not_undone() -> None:
    old = memory_node("worker-2")
    old["metadata"]["resourceVersion"] = "7"
    cordon = record("update", old, new := edited(old, lambda n: n["spec"].update(unschedulable=True)))
    document = incident("unschedulable", "apps/Deployment/shop/web", cause=cordon, linked=[cordon])
    free = world(document, [cordon], new).plan()
    assert only(free).title == "Undo the change to Node worker-2 (cordoned)"
    assert only(free).refusal == "Nodes are never changed"
    maintenance = {"node": "worker-2", "change_id": cordon.id, "since": ts(10)}
    planned = world({**document, "maintenance": maintenance}, [cordon], new).plan()
    assert planned.candidates == ()
    assert "planned maintenance of the node worker-2" in why(planned, "rollback_change")


def test_a_later_change_of_the_same_field_stops_the_rollback() -> None:
    made = s14()
    container_of(made.objects[0])["image"] = "kind-registry:5000/s14-web:v3"
    assert "no longer holds the recorded value" in why(made.plan(), "rollback_change")


def test_two_linked_changes_compete_and_the_likely_cause_comes_first() -> None:
    """A cluster-wide network incident after changes to the DNS and to kube-proxy."""
    dns = s5()
    old = configmap("kube-proxy", {"config.conf": "mode: iptables\n"}, "kube-system")
    new = edited(old, lambda c: c["data"].update({"config.conf": "mode: ipvs\n"}), seconds=25)
    proxy = record("update", old, new)
    dns.objects.append(new)
    dns.changes.insert(0, proxy.document())
    dns.incident["linked_changes"].append(proxy.id)
    first, second = ranked(dns.plan())
    assert "ConfigMap kube-system/coredns" in first.title  # the cause, though the other one is newer
    assert "ConfigMap kube-system/kube-proxy" in second.title
    dns.incident["cause"]["change_id"] = None
    assert "kube-proxy" in ranked(dns.plan())[0].title  # then the newest


# ---------------------------------------------------------------- previous_revision


def test_a_version_that_never_got_ready_is_replaced_by_the_last_one_that_did() -> None:
    made = s8()
    candidate = only(made.plan())
    _, earlier, newest = made.objects[:3]
    assert candidate.previous_revision is not None
    assert candidate.replaces is not None
    assert candidate.previous_revision.uid == earlier["metadata"]["uid"]
    assert candidate.replaces.replica_set == newest["metadata"]["name"]
    assert candidate.operations is None
    assert candidate.title == "Go back to revision 1 of Deployment s8/s8-web"
    assert (
        candidate.effect.detail
        == "3 of its pods are ready now, but only applying it shows whether the app recovers"
    )
    shown = {entry.path: entry for entry in candidate.diff}
    assert (shown[f"{CONTAINER}/readinessProbe/httpGet/port"].after, candidate.restarts_pods) == (8080, True)
    assert shown[f"{CONTAINER}/env"].hidden  # nobody can tell which env value differs


def broken_app(**fields: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Two versions of an app; the second one asks for another command and stops at once."""
    old = deployment("web", "shop", **fields)
    return old, edited(old, lambda d: container_of(d).update(command=["serve", "--wrong"]))


def unlinked(old: dict[str, Any], new: dict[str, Any], **options: Any) -> World:
    """The same, with an incident that no recorded change explains."""
    return world(incident("crash_loop", key_of(new)), [], *rollout(old, new, **options), memory_node())


def test_only_a_version_that_never_worked_is_taken_back() -> None:
    old, new = broken_app()
    assert "previous_revision" in actions(unlinked(old, new, ready=[3, 0]).plan())
    worked_before = unlinked(old, new, ready=[0, 0], done=True).plan()
    assert actions(worked_before) == ["restart_workload"]
    assert worked_before.dropped == ()


def test_an_earlier_version_must_have_worked() -> None:
    old, new = broken_app()
    plan = unlinked(old, new, ready=[0, 0]).plan()
    assert why(plan, "previous_revision") == "no earlier version is known to have had a ready pod"
    third = edited(new, lambda d: container_of(d).update(command=["serve", "--worse"]))
    skipping = unlinked(old, new, ready=[0, 0])
    skipping.objects[:] = [*rollout(old, new, third, ready=[2, 0, 0]), memory_node()]
    assert "Go back to revision 1 of" in ranked(skipping.plan())[0].title  # not to the broken second one


def test_the_strategy_recreate_stops_the_old_pods_first() -> None:
    """Nothing of the old version runs any more, but the app was available until the new one came."""
    old, new = broken_app()
    made = unlinked(old, new, ready=[0, 0])
    available = made.objects[0]["status"]["conditions"][0]
    available.update(status="False", lastTransitionTime=ts(-20))  # the new version came at 10 s
    candidate = ranked(made.plan())[0]
    assert candidate.action == "previous_revision"
    assert candidate.effect.detail.startswith("its pods were ready before the new version came")
    available.update(lastTransitionTime=ts(-500))
    assert "previous_revision" not in actions(made.plan())


def test_a_restart_makes_no_earlier_version() -> None:
    old = deployment("web", "shop")

    def restart(d: dict[str, Any]) -> None:
        d["spec"]["template"]["metadata"]["annotations"] = {RESTARTED: ts(10)}

    new = edited(old, restart)
    plan = unlinked(old, new, ready=[3, 0]).plan()
    assert why(plan, "previous_revision") == "the earlier version differs only in the time of its restart"
    # With a hidden value changed at the same time, the earlier version is another one.
    both = edited(new, lambda d: container_of(d).update(env=[{"name": "MODE", "value": "other"}]))
    change = record("update", old, both)
    document = incident("crash_loop", key_of(both), cause=change, linked=[change])
    made = world(document, [change], *rollout(old, both, ready=[3, 0]))
    assert actions(made.plan()) == ["previous_revision"]


def test_a_version_that_could_not_come_back_is_not_offered() -> None:
    old, new = broken_app()
    made = unlinked(old, new, ready=[3, 0])
    made.objects[0]["spec"]["revisionHistoryLimit"] = 0
    assert "keeps no old versions" in why(made.plan(), "previous_revision")
    moved = unlinked(old, new, ready=[3, 0])
    container_of(moved.objects[0])["command"] = ["serve", "--third"]
    assert "has changed again" in why(moved.plan(), "previous_revision")


def test_the_same_version_is_not_offered_twice() -> None:
    """S14: the rollback of the image and the previous revision give the same pod template."""
    plan = s14().plan()
    assert (actions(plan), plan.dropped) == (["rollback_change"], ())


def test_a_new_version_competes_with_more_memory() -> None:
    """A new version was killed for its memory: take it back, or give it more."""
    old = oom_app("64Mi")
    old["status"].update(readyReplicas=1, availableReplicas=1)
    new = edited(old, lambda d: container_of(d).update(image="kind-registry:5000/s7-mem:v2"))
    made = world(
        incident("oom", key_of(new)), [], *rollout(old, new, ready=[1, 0]), killed_pod(new), memory_node()
    )
    assert actions(made.plan()) == ["previous_revision"] + ["raise_memory_limit"] * 3


# ---------------------------------------------------------------- restart_workload


def test_a_restart_is_offered_when_no_change_explains_it() -> None:
    app = deployment("web", "shop")
    plan = world(incident("probe_failure", key_of(app)), [], app).plan()
    candidate = only(plan)
    path = "/spec/template/metadata/annotations"
    assert candidate.operations == (
        {"op": "test", "path": path},
        {"op": "add", "path": path, "value": {RESTARTED: ts(0)}},
    )
    assert "helps only when the app got stuck" in candidate.effect.detail
    app["spec"]["template"]["metadata"]["annotations"] = {RESTARTED: ts(-600)}
    again = only(world(incident("probe_failure", key_of(app)), [], app).plan())
    assert again.operations is not None
    assert [op["op"] for op in again.operations] == ["test", "replace"]
    assert again.undo_summary.startswith("Puts the old restart time back")
    assert again.refusal is None  # a time may be stored, unlike other annotations


@pytest.mark.parametrize("type_", ["image_pull", "config_error", "unschedulable", "oom", "unknown"])
def test_a_restart_does_not_help_other_incidents(type_: str) -> None:
    app = deployment("web", "shop")
    rule = "image_pull.other" if type_ == "image_pull" else type_
    plan = world(incident(type_, key_of(app), rule=rule), [], app).plan()
    assert plan.to_dict() == {"plan_hash": None, "candidates": [], "dropped": []}


def test_a_linked_change_stops_the_restart() -> None:
    assert why(s8().plan(), "restart_workload").startswith("a linked change explains the incident")


def test_going_back_competes_with_a_restart() -> None:
    old, new = broken_app()
    assert actions(unlinked(old, new, ready=[3, 0]).plan()) == ["previous_revision", "restart_workload"]


# ---------------------------------------------------------------- raise_memory_limit


def limits(plan: Plan) -> list[str]:
    path = f"{CONTAINER}/resources/limits/memory"
    return [e.after for c in ranked(plan) for e in c.diff if e.path == path]


def test_the_limit_that_was_hit_is_raised_in_three_steps() -> None:
    plan = s7().plan()
    assert limits(plan) == ["128Mi", "256Mi", "512Mi"]
    first = ranked(plan)[0]
    path = f"{CONTAINER}/resources/limits/memory"
    assert first.operations == (
        {"op": "test", "path": path, "value": "64Mi"},
        {"op": "replace", "path": path, "value": "128Mi"},
    )
    assert first.title.endswith("(this treats the symptom, not the change that caused it)")
    assert (first.hold_s, first.wait_s) == (300, 900)


@pytest.mark.parametrize(
    ("limit", "steps"),
    [
        ("1Gi", ["2Gi", "4Gi"]),
        ("1.5Gi", ["3Gi", "6Gi"]),
        ("100M", ["200M", "400M", "800M"]),
        ("67108864", ["134217728", "268435456", "536870912"]),
    ],
)
def test_the_unit_of_the_limit_stays_and_a_node_must_have_room(limit: str, steps: list[str]) -> None:
    plan = s7(app=oom_app(limit), memory="7Gi").plan()
    assert limits(plan) == steps
    if len(steps) == 2:
        assert why(plan, "raise_memory_limit") == "the node worker, where the pods can run, offers only 7Gi"


def test_a_missing_request_is_written_down() -> None:
    """Without a request Kubernetes takes the limit as one, so a higher limit alone would ask for more."""
    first = ranked(s7(app=oom_app(request=None)).plan())[0]
    assert {e.path: e.after for e in first.diff} == {
        f"{CONTAINER}/resources/limits/memory": "128Mi",
        f"{CONTAINER}/resources/requests": {"memory": "64Mi"},
    }


def test_the_limit_of_the_killed_pod_counts() -> None:
    """The limit came from a default of the namespace, or it was raised after the pod was killed."""
    app = oom_app(limit=None)
    made = s7(app=app)
    made.objects[2] = killed_pod(app, limit="50Mi")
    assert ranked(made.plan())[0].undo_summary == "Removes the memory limit"
    raised = oom_app("256Mi")
    made = s7(app=raised)
    made.objects[2] = killed_pod(raised, limit="64Mi")
    assert limits(made.plan()) == ["512Mi"]


def test_other_incidents_get_no_more_memory() -> None:
    made = s7()
    made.incident.update(
        type="crash_loop", cause={"rule": "crash_loop", "change_id": None, "confidence": 0.5}
    )
    assert actions(made.plan()) == ["restart_workload"]


def test_a_lowered_limit_competes_with_a_raise() -> None:
    old = oom_app("160Mi")
    new = edited(old, lambda d: container_of(d)["resources"]["limits"].update(memory="24Mi"))
    change = record("update", old, new)
    document = incident("oom", key_of(new), cause=change, linked=[change])
    made = world(document, [change], *rollout(new, ready=[0], done=True), killed_pod(new), memory_node())
    rollback, *raised = ranked(made.plan())
    assert (rollback.action, limits(made.plan())) == ("rollback_change", ["160Mi", "48Mi", "96Mi", "192Mi"])
    assert all("symptom" not in c.title for c in raised)  # this change is about the limit itself


def test_a_replica_set_of_another_deployment_does_not_count() -> None:
    made = s8()
    other = deployment("other", "s8")
    stranger = replica_set(other, 9, ready=1, made=ts(20))
    made.objects.append(copy.deepcopy(stranger))
    assert only(made.plan()).title.startswith("Go back to revision 1 of Deployment s8/s8-web")


# ---------------------------------------------------------------- after a fix was tried and undone


def undone_fix(ready_now: int = 0) -> World:
    """A limit of 64Mi was raised to 128Mi by a fix, the pod was killed again, and the fix was undone.
    Going back makes the first ReplicaSet the current one again: it keeps its creation time, gets the
    newest revision number, and lists the old one in `revision-history`."""
    app = oom_app("64Mi")
    fixed = edited(app, lambda d: container_of(d)["resources"]["limits"].update(memory="128Mi"))
    now, first, second = rollout(app, fixed, ready=[0, ready_now])
    now["spec"]["template"] = copy.deepcopy(app["spec"]["template"])
    now["metadata"]["annotations"] = {REVISION: "3"}
    now["status"]["conditions"][0].update(status="False", lastTransitionTime=ts(200))
    first["metadata"].update(creationTimestamp=ts(0), annotations={REVISION: "3", HISTORY: "1"})
    second["metadata"].update(creationTimestamp=ts(128), annotations={REVISION: "2"})
    killed = killed_pod(app), killed_pod(fixed)
    killed[1]["metadata"]["name"] += "-fixed"
    return world(incident("oom", key_of(app)), [], now, first, second, *killed, memory_node())


def test_the_title_names_the_limit_that_is_there_now() -> None:
    plan = undone_fix().plan()
    assert limits(plan) == ["256Mi", "512Mi", "1024Mi"]
    first = next(c for c in ranked(plan) if c.action == "raise_memory_limit")
    assert first.title == (
        "Raise the memory limit of the container web in Deployment s7/s7-mem from 64Mi to 256Mi"
        " (a pod was killed at 128Mi)"
    )
    assert first.operations is not None
    assert first.operations[0]["value"] == "64Mi"


def test_a_reused_replica_set_does_not_tell_when_it_came() -> None:
    """Its creation time is that of its first use, so an undone fix would look like a version that
    worked before this one came."""
    plan = undone_fix().plan()
    assert "previous_revision" not in actions(plan)
    assert why(plan, "previous_revision") == "no earlier version is known to have had a ready pod"
    # A pod that is ready now needs no such time.
    assert "previous_revision" in actions(undone_fix(ready_now=1).plan())


def by_the_fixer(old: dict[str, Any], limit: str, seconds: float) -> dict[str, Any]:
    new = edited(old, lambda d: container_of(d)["resources"]["limits"].update(memory=limit))
    new["metadata"]["managedFields"] = [mf(FIELD_MANAGER, ts(seconds))]
    return new


@pytest.mark.parametrize("undone", [False, True], ids=["a fix", "its undo"])
def test_a_change_by_kubepulse_is_not_undone(undone: bool) -> None:
    """The record does not say whether it was a fix or its undo, and undoing the undo would bring back
    what did not work."""
    app = oom_app("64Mi")
    fixed = by_the_fixer(app, "128Mi", 10)
    old, new = (fixed, by_the_fixer(fixed, "64Mi", 20)) if undone else (app, fixed)
    change = record("update", old, new)
    linked = link(
        views([change]),
        entity_kind="workload",
        entity_key=key_of(new),
        incident_type="oom",
        open_times=[T0 + timedelta(seconds=60)],
        lookback=timedelta(minutes=30),
    )
    assert [c.id for c in linked] == [change.id]
    assert (change.manager, change.actor) == (FIELD_MANAGER, "user")
    document = incident("oom", key_of(new), cause=change, linked=[change])
    plan = world(document, [change], new, killed_pod(new), memory_node()).plan()
    assert "rollback_change" not in actions(plan)
    assert why(plan, "rollback_change").startswith("KubePulse made this change")


def test_the_creation_of_the_app_is_no_change_that_raised_its_need() -> None:
    app = oom_app("64Mi")
    made = record("create", None, app)
    document = incident("oom", key_of(app), cause=made, linked=[made])
    plan = world(document, [made], app, killed_pod(app), memory_node()).plan()
    raised = [c for c in ranked(plan) if c.action == "raise_memory_limit"]
    assert len(raised) == 3
    assert all("symptom" not in c.title for c in raised)


# ---------------------------------------------------------------- between the undo and the next kill


def gap(*refs: str, app: dict[str, Any] | None = None) -> World:
    """S7 while the killed pod is gone and the new one has not been killed. `refs` are the incident's
    triggers."""
    made = s7(app=app)
    made.objects[:] = [o for o in made.objects if o["kind"] != "Pod"]
    made.incident["triggers"] = [{"kind": "reason", "ref": ref, "ts": ts(30)} for ref in refs]
    return made


def two_containers() -> dict[str, Any]:
    app = oom_app("64Mi")
    second = copy.deepcopy(container_of(app))
    second["name"] = "side"
    app["spec"]["template"]["spec"]["containers"].append(second)
    return app


def test_an_open_incident_says_enough_while_no_killed_pod_is_left() -> None:
    plan = gap("/Pod/s7/s7-mem-1#web:OOMKilled").plan()
    assert limits(plan) == ["128Mi", "256Mi", "512Mi"]
    assert "was killed" not in ranked(plan)[0].title  # nobody knows at which limit
    assert limits(gap().plan()) == ["128Mi", "256Mi", "512Mi"]  # one container: it can only be that one


def test_the_trigger_names_the_container() -> None:
    plan = gap("/Pod/s7/s7-mem-1#side:OOMKilled", app=two_containers()).plan()
    assert [c.title.split(" container ")[1].split()[0] for c in ranked(plan)] == ["side"] * 3


def test_a_container_that_cannot_be_told_is_not_guessed() -> None:
    plan = gap("/Pod/s7/s7-mem-1#web:CrashLoopBackOff", app=two_containers()).plan()
    assert "raise_memory_limit" not in actions(plan)
    assert why(plan, "raise_memory_limit") == (
        "no killed pod is left, and which of the containers web, side was killed cannot be told"
    )


def test_without_a_limit_and_a_pod_there_is_nothing_to_start_from() -> None:
    plan = gap("/Pod/s7/s7-mem-1#web:OOMKilled", app=oom_app(None)).plan()
    assert why(plan, "raise_memory_limit") == (
        "no killed pod is left, and the container web has no memory limit, so there is nothing to start from"
    )


# ---------------------------------------------------------------- what was tried and undone


def undone(plan: Plan, action: str, index: int = 0, **changes: Any) -> dict[str, Any]:
    """The record of a fix that made this change of the plan and undid it."""
    candidate = [c for c in ranked(plan) if c.action == action][index]
    record = {
        "state": "undone",
        "candidates": [candidate.to_dict()],
        "approval": {"candidate_id": candidate.id},
        "verification": {"started_at": ts(100), "detail": "A new pod fails.", "signals": []},
        "undo": {"reason": "does_not_work"},
    }
    return {**record, **changes}


BECAUSE = f"KubePulse made this change at {ts(100)} and undid it because it did not work: A new pod fails."


def test_a_limit_that_did_not_help_counts_as_hit() -> None:
    made = gap()
    tried = tried_changes([undone(made.plan(), "raise_memory_limit")])
    plan = made.plan(tried=tried)
    assert limits(plan) == ["256Mi", "512Mi", "1024Mi"]
    assert why(plan, "raise_memory_limit") == BECAUSE
    assert ranked(plan)[0].title.startswith(
        "Raise the memory limit of the container web in Deployment s7/s7-mem from 64Mi to 256Mi"
        " (128Mi was tried and did not help)"
    )
    # With the second step tried, the first makes no sense either.
    plan = made.plan(tried=tried_changes([undone(made.plan(), "raise_memory_limit", 1)]))
    assert limits(plan) == ["512Mi", "1024Mi", "2048Mi"]


def test_a_limit_for_which_there_was_no_room_is_only_not_offered_again() -> None:
    made = gap()
    signals = [{"name": "new_pods_scheduled", "result": "not_met"}]
    verification = {"started_at": ts(100), "detail": "A new pod fails.", "signals": signals}
    tried = tried_changes([undone(made.plan(), "raise_memory_limit", 1, verification=verification)])
    assert limits(made.plan(tried=tried)) == ["128Mi", "512Mi"]


@pytest.mark.parametrize("reason", ["cannot_tell", "no_verdict", "requested"])
def test_only_a_fix_that_did_not_work_rules_a_change_out(reason: str) -> None:
    made = gap()
    record = undone(made.plan(), "raise_memory_limit", undo={"reason": reason})
    assert tried_changes([record]) == ()
    assert tried_changes([undone(made.plan(), "raise_memory_limit", state="fixed")]) == ()


@pytest.mark.parametrize(
    ("world_of", "action"),
    [(s14, "rollback_change"), (s8, "previous_revision"), (lambda: restarted(), "restart_workload")],
)
def test_a_change_that_did_not_work_is_not_offered_again(world_of: Any, action: str) -> None:
    made = world_of()
    plan = made.plan(tried=tried_changes([undone(made.plan(), action)]))
    assert action not in actions(plan)
    assert why(plan, action) == BECAUSE


def restarted() -> World:
    app = deployment("web", "shop")
    return world(incident("probe_failure", key_of(app)), [], app)


def test_the_same_change_of_another_object_is_offered() -> None:
    made = s14()
    record = undone(made.plan(), "rollback_change")
    record["candidates"][0]["target"]["uid"] = "uid-of-an-earlier-object"
    assert actions(made.plan(tried=tried_changes([record]))) == ["rollback_change"]

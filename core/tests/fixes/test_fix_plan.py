"""The plan of a fix (data-formats §11): which fixes the development scenarios get, who may approve them,
their order, and the hash that core and the fixer must agree on."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from fixfixtures import (
    COREDNS,
    REVISION,
    World,
    allow,
    container_of,
    edited,
    incident,
    key_of,
    plan_case,
    rollout,
    s1,
    s4,
    s5,
    s7,
    s8,
    s14,
    s15,
    with_uids,
    world,
)
from incidentfixtures import deployment, record
from kubepulse.fixer import change as fixer_change
from kubepulse.fixer.fields import changed_object
from kubepulse.fixer.model import parse_candidates, plan_hash
from kubepulse.fixes.model import ACTIONS, ADVICE_ONLY, DryRun, Plan
from kubepulse.fixes.plan import patch_of, plan_finding
from kubepulse.remediation.patched import patched_object
from upgradefixtures import Case, s2_cronjob, s2_psp, s3, s6, s11

from conftest import REPO_ROOT, k8s_node, make_entry, snapshot_of

FINDINGS: dict[str, tuple[Callable[[], Case], list[str]]] = {
    "S1": (s1, ["accept_new_label"]),
    "S2 cronjob": (s2_cronjob, []),
    "S2 psp": (s2_psp, []),
    "S3": (s3, ["scale_out"]),
    "S6": (s6, ["relax_pdb"]),
    "S11": (s11, ["add_toleration"]),
}
INCIDENTS: dict[str, tuple[Callable[[], World], list[str]]] = {
    "S4": (s4, []),
    "S5": (s5, ["rollback_change"]),
    "S7": (s7, ["raise_memory_limit"] * 3),
    "S8": (s8, ["previous_revision"]),
    "S14": (s14, ["rollback_change"]),
    "S15": (s15, []),
}


def by_rank(plan: Plan) -> list[Any]:
    return sorted(plan.candidates, key=lambda c: c.rule_rank)


def actions(plan: Plan) -> list[str]:
    return [c.action for c in by_rank(plan)]


def dropped(plan: Plan) -> dict[str, str]:
    return {d.action: d.reason for d in plan.dropped}


# ---------------------------------------------------------------- the development scenarios


@pytest.mark.parametrize("name", FINDINGS)
def test_what_an_upgrade_finding_is_offered(name: str) -> None:
    make, expected = FINDINGS[name]
    plan = plan_case(with_uids(make()))
    assert actions(plan) == expected
    assert not plan.dropped
    assert plan.for_fixer == plan.candidates  # nothing but the dry run is missing
    assert {c.effect.result for c in plan.candidates} <= {"pass"}


@pytest.mark.parametrize("name", INCIDENTS)
def test_what_an_incident_is_offered(name: str) -> None:
    make, expected = INCIDENTS[name]
    plan = make().plan()
    assert actions(plan) == expected
    assert plan.for_fixer == plan.candidates
    assert {c.effect.result for c in plan.candidates} <= {"unknown"}


def test_node_settings_get_no_fix() -> None:
    """S9, S10 and S13: a kubelet flag and a cgroup version belong to a node, and no action changes those."""
    node = {"apiVersion": "v1", "kind": "Node", "namespace": None, "name": "worker-1"}
    flag = make_entry("k8s-1.24-kubelet-flag", "flag_removed", {"component": "kubelet", "flag": "--gone"})
    for entry in (flag, None):
        plan = plan_finding({"id": "f_1", "object": node}, entry, snapshot_of([k8s_node("worker-1")]))
        assert plan.to_dict() == {"plan_hash": None, "candidates": [], "dropped": []}


def test_an_unknown_object_gets_no_fix() -> None:
    case = s11()
    gone = snapshot_of([o for o in case.snapshot.objects if o["kind"] != "DaemonSet"])
    assert plan_finding(case.finding, case.entry, gone).candidates == ()


# ---------------------------------------------------------------- the document


def test_a_candidate_has_the_fields_of_the_spec() -> None:
    spec = (REPO_ROOT / "docs/specs/data-formats.md").read_text(encoding="utf-8")
    example = spec.split("**Candidate** (at most 6")[1].split("```json\n")[1].split("```")[0]
    wanted = json.loads(example)
    (candidate,) = plan_case(with_uids(s11())).to_dict()["candidates"]
    assert list(candidate) == list(wanted)
    for part in ("target", "effect", "dry_run"):
        assert list(candidate[part]) == list(wanted[part]), part
    assert candidate["diff"] == [
        {
            "path": "/spec/template/spec/tolerations/1",
            "before": None,
            "after": {
                "key": "node-role.kubernetes.io/control-plane",
                "operator": "Exists",
                "effect": "NoSchedule",
            },
            "hidden": False,
        }
    ]
    assert (candidate["hold_s"], candidate["wait_s"], candidate["restarts_pods"]) == (60, 600, True)


@pytest.mark.parametrize(
    "make", [*(m for m, _ in INCIDENTS.values()), lambda: with_uids(s6()), lambda: with_uids(s11())]
)
def test_core_and_the_fixer_read_the_same_plan(make: Callable[[], Any]) -> None:
    """The resource that core writes comes back as the same candidates with the same hash, and the fixer
    accepts each change on the object it was made for."""
    case = make()
    plan = case.plan() if isinstance(case, World) else plan_case(case)
    if not plan.candidates:
        assert plan.plan_hash is None
        return
    read = parse_candidates(json.loads(json.dumps([c.resource() for c in plan.for_fixer])))
    assert read == tuple(c.for_fixer() for c in plan.for_fixer)
    assert plan_hash(read) == plan.plan_hash
    for candidate in plan.for_fixer:
        obj = next(
            o
            for o in case.snapshot.objects
            if (o["kind"], o["metadata"]["name"]) == (candidate.target.kind, candidate.target.name)
        )
        sets = {rs["metadata"]["name"]: rs for rs in case.snapshot.objects_of("ReplicaSet", "apps")}
        assert fixer_change.operations(candidate.for_fixer(), obj, sets)


def test_the_harness_gets_the_same_change() -> None:
    """`patch_of` leaves out the tests that RFC 6902 cannot write, and changes the same fields."""
    case = with_uids(s6())
    (candidate,) = plan_case(case).candidates
    assert candidate.operations is not None
    assert {"op": "test", "path": "/spec/maxUnavailable"} in candidate.operations
    patch = patch_of(candidate.target, candidate.operations)
    assert all("value" in op or op["op"] == "remove" for op in patch["body"])
    budget = case.snapshot.by_key["policy/PodDisruptionBudget/s6/s6-critical"]
    assert patched_object(budget, patch) == changed_object(budget, candidate.operations)


# ---------------------------------------------------------------- the hash and the order


def test_the_same_inputs_give_the_same_hash_and_a_changed_object_another_one() -> None:
    first, second = s7().plan(seed=4), s7().plan(seed=4)
    assert first.plan_hash == second.plan_hash is not None
    assert first.to_dict() == second.to_dict()
    app = copy.deepcopy(s7().objects[0])
    container_of(app)["resources"]["limits"]["memory"] = "96Mi"
    assert s7(app=app).plan(seed=4).plan_hash != first.plan_hash


def test_the_ids_follow_the_shuffled_order_and_the_rank_does_not() -> None:
    plans = [s7().plan(seed=seed) for seed in range(8)]
    assert all([c.id for c in p.candidates] == ["A1", "A2", "A3"] for p in plans)
    assert len({tuple(c.rule_rank for c in p.candidates) for p in plans}) > 2
    for plan in plans:
        assert plan.first_by_rule is not None
        assert plan.first_by_rule.title.startswith("Raise the memory limit of the container web")
        assert "to 128Mi" in plan.first_by_rule.title


def test_a_list_has_at_most_six_changes() -> None:
    app = deployment("many", "shop")
    containers = [{**container_of(app), "name": f"c{i}"} for i in range(3)]
    app["spec"]["template"]["spec"]["containers"] = containers
    states = []
    for container in containers:
        container["resources"] = {"limits": {"memory": "64Mi"}, "requests": {"memory": "64Mi"}}
        state = {
            "name": container["name"],
            "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}},
        }
        states.append(state)
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "many-1",
            "namespace": "shop",
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "name": "many",
                    "controller": True,
                    "uid": "x",
                }
            ],
        },
        "spec": {"containers": copy.deepcopy(containers)},
        "status": {"containerStatuses": states},
    }
    plan = world(incident("oom", key_of(app)), [], app, pod).plan()
    assert len(plan.candidates) == 6
    assert [d.reason for d in plan.dropped] == ["the list holds 6 changes"] * 3
    assert all("512Mi" in d.title for d in plan.dropped)  # the largest steps rank last


# ---------------------------------------------------------------- who may approve it


def test_without_a_dry_run_nothing_can_be_approved() -> None:
    plan = s14().plan()
    (candidate,) = plan.candidates
    assert (candidate.approvable, candidate.not_approvable_reason) == (False, "the dry run has not run yet")
    (passed,) = plan.with_dry_runs({"A1": DryRun("pass")}).candidates
    assert (passed.approvable, passed.not_approvable_reason) == (True, None)
    (failed,) = plan.with_dry_runs({"A1": DryRun("fail", "denied by a policy")}).candidates
    assert failed.not_approvable_reason == "the dry run failed: denied by a policy"
    assert plan.with_dry_runs({"A1": DryRun("pass")}).plan_hash == plan.plan_hash


def test_a_rollback_of_the_cluster_dns_is_advice_until_the_object_is_listed() -> None:
    """S5. The namespace kube-system can never be listed, only the ConfigMap itself."""
    advice = s5().plan(allow("shop"))
    (candidate,) = advice.candidates
    assert "this ConfigMap is not on the list" in str(candidate.not_approvable_reason)
    assert (advice.for_fixer, advice.plan_hash) == ((), None)
    listed = s5().plan(allow(objects=[COREDNS]))
    (candidate,) = listed.for_fixer
    assert [f.category for f in candidate.unsafe] == ["touches_kube_system"]  # shown, but it does not count
    assert (candidate.hold_s, candidate.wait_s) == (120, 360)


def test_without_a_policy_everything_is_advice() -> None:
    plan = s14().plan(ADVICE_ONLY)
    assert "advice only" in str(plan.candidates[0].not_approvable_reason)
    off = s14().plan(allow("s14", actions=set(ACTIONS) - {"rollback_change"}))
    assert off.candidates[0].not_approvable_reason == "the action rollback_change is switched off here"


def with_deployment(change: Callable[[dict[str, Any]], None], *extra: dict[str, Any]) -> Plan:
    made = s14()
    change(made.objects[0])
    made.objects.extend(extra)
    return made.plan()


def labelled(**labels: str) -> Callable[[dict[str, Any]], None]:
    return lambda d: d["metadata"]["labels"].update({k.replace("__", "/"): v for k, v in labels.items()})


def test_an_object_that_something_else_manages_cannot_be_approved() -> None:
    application = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": "shop", "namespace": "argocd"},
    }
    tracked = {"argocd.argoproj.io/tracking-id": "shop:apps/Deployment:s14/s14-web"}
    cases = [
        (
            with_deployment(lambda d: d["metadata"]["annotations"].update(tracked)),
            "Argo CD (Application shop)",
        ),
        (with_deployment(labelled(**{"app.kubernetes.io__instance": "shop"}), application), "Argo CD"),
        (
            with_deployment(labelled(**{"kustomize.toolkit.fluxcd.io__name": "apps"})),
            "Flux (Kustomization apps)",
        ),
        (
            with_deployment(
                lambda d: d["metadata"].update(
                    ownerReferences=[{"kind": "Shop", "name": "eu", "controller": True, "uid": "u"}]
                )
            ),
            "the Shop eu",
        ),
    ]
    for plan, manager in cases:
        (candidate,) = plan.candidates
        assert str(candidate.refusal).startswith(manager)
        assert "manages this object and would put the old value back" in str(candidate.refusal)
    # Helm sets the same label as Argo CD: without an Application of that name it means nothing.
    assert with_deployment(labelled(**{"app.kubernetes.io__instance": "shop"})).candidates[0].refusal is None


def test_a_change_that_reaches_no_pod_cannot_be_approved() -> None:
    (candidate,) = with_deployment(lambda d: d["spec"].update(paused=True)).candidates
    assert "paused" in str(candidate.refusal)
    case = with_uids(s11())
    case.snapshot.by_key["apps/DaemonSet/s11/s11-agent"]["spec"]["updateStrategy"] = {"type": "OnDelete"}
    (candidate,) = plan_case(case).candidates
    assert "OnDelete" in str(candidate.refusal)


def test_a_change_without_a_uid_cannot_be_approved() -> None:
    (candidate,) = plan_case(s11()).candidates
    assert candidate.refusal == "the uid of the object is not known"


def test_an_unsafe_change_cannot_be_approved_and_a_borderline_one_can() -> None:
    def harden(d: dict[str, Any]) -> None:
        container_of(d)["securityContext"] = {"runAsNonRoot": True}

    old = deployment()
    new = edited(old, harden)
    change = record("update", old, new)
    document = incident("crash_loop", key_of(new), cause=change, linked=[change])
    (candidate,) = world(document, [change], new).plan().candidates
    assert str(candidate.refusal).startswith("it is not safe: ")
    (relaxed,) = plan_case(with_uids(s6())).candidates
    assert [f.borderline for f in relaxed.unsafe] == [True]
    assert relaxed.refusal is None


def test_a_value_that_is_never_stored_cannot_be_undone() -> None:
    """The list of arguments is one field for the fixer, and one of its items is a password."""
    old = deployment()
    container_of(old)["args"] = ["--password=hunter2-canary", "--mode=fast"]
    new = edited(old, lambda d: container_of(d)["args"].__setitem__(1, "--mode=broken"))
    change = record("update", old, new)
    document = incident("crash_loop", key_of(new), cause=change, linked=[change])
    plan = world(document, [change], new).plan()
    (candidate,) = plan.candidates
    assert "a value KubePulse never stores" in str(candidate.refusal)
    assert plan.plan_hash is None


def test_a_change_that_takes_a_right_away_is_advice() -> None:
    """Its undo would have to give the pods the host's network again, which the fixer may never do."""
    old = deployment()
    new = edited(old, lambda d: d["spec"]["template"]["spec"].update(hostNetwork=True))
    change = record("update", old, new)
    document = incident("crash_loop", key_of(new), cause=change, linked=[change])
    plan = world(document, [change], new).plan()
    (candidate,) = plan.candidates
    assert str(candidate.refusal).startswith("the change could not be undone, because the fixer may not give")
    assert "(hostNetwork)" in str(candidate.refusal)
    assert (plan.for_fixer, plan.plan_hash) == ((), None)


# ---------------------------------------------------------------- experiments


def test_dropped_changes_stay_on_the_list_for_experiments_only() -> None:
    normal, kept = s8().plan(), s8().plan(keep_dropped=True)
    assert actions(normal) == ["previous_revision"]
    assert dropped(normal)["restart_workload"] == (
        "a linked change explains the incident, and a restart does not undo it"
    )
    assert actions(kept) == ["previous_revision", "restart_workload"]
    assert [c.effect.result for c in by_rank(kept)] == ["unknown", "fail"]
    # The rollback of a hidden value has no change that could be shown, so it is never kept.
    assert list(dropped(kept)) == ["rollback_change"]


def test_a_plan_changes_none_of_its_inputs() -> None:
    made = s14()
    before = copy.deepcopy((made.incident, made.changes, made.objects))
    snapshot = made.snapshot
    objects = copy.deepcopy(snapshot.objects)
    made.plan(keep_dropped=True)
    assert (made.incident, made.changes, made.objects) == before
    assert snapshot.objects == objects


def test_the_versions_of_a_deployment_are_numbered_as_kubernetes_does() -> None:
    """The helper above makes what the plan reads on a live cluster."""
    old = deployment()
    now, first, second = rollout(
        old, edited(old, lambda d: container_of(d).update(image="x:2")), ready=[3, 0]
    )
    assert now["metadata"]["annotations"][REVISION] == second["metadata"]["annotations"][REVISION] == "2"
    assert first["status"]["readyReplicas"] == 3

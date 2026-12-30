"""What a plan shows of a change, and what it offers again (data-formats §11): every field that changes,
no value KubePulse never stores, no change that did not work, and nothing a StatefulSet would not roll."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from typing import Any

import pytest

from fixfixtures import (
    World,
    container_of,
    edited,
    incident,
    key_of,
    killed_pod,
    memory_node,
    oom_app,
    rollout,
    world,
)
from incidentfixtures import deployment, record, ts
from kubepulse.fixes.model import Candidate, Plan
from kubepulse.fixes.plan import tried_changes

POD = "/spec/template/spec"
ENV = [{"name": "TOKEN_A", "value": "first"}]


def only(plan: Plan, action: str) -> Candidate:
    (candidate,) = [c for c in plan.candidates if c.action == action]
    return candidate


def why(plan: Plan, action: str) -> str:
    (reason,) = [d.reason for d in plan.dropped if d.action == action]
    return reason


def versions(old: dict[str, Any], change: Any) -> World:
    """Two versions of an app, the second one broken and no recorded change to explain it."""
    new = edited(old, change)
    return world(incident("crash_loop", key_of(new)), [], *rollout(old, new, ready=[3, 0]), memory_node())


def shown(made: World) -> dict[str, Any]:
    return {entry.path: entry for entry in only(made.plan(), "previous_revision").diff}


# ---------------------------------------------------------------- every field that changes


def test_a_change_of_env_from_does_not_stand_for_env() -> None:
    old = deployment("web", "shop", env=copy.deepcopy(ENV))
    made = versions(old, lambda d: container_of(d).update(envFrom=[{"configMapRef": {"name": "x"}}]))
    diff = shown(made)
    assert f"{POD}/containers/0/envFrom" in diff
    assert diff[f"{POD}/containers/0/env"].hidden


def test_an_added_env_entry_does_not_hide_that_another_may_differ() -> None:
    old = deployment("web", "shop", env=copy.deepcopy(ENV))
    made = versions(old, lambda d: container_of(d)["env"].append({"name": "MODE", "value": "x"}))
    diff = shown(made)
    assert f"{POD}/containers/0/env/1" in diff
    assert diff[f"{POD}/containers/0/env"].hidden


def test_a_container_that_comes_or_goes_is_shown_with_the_image_change() -> None:
    old = deployment("web", "shop", env=copy.deepcopy(ENV))
    side = {"name": "side", "image": "example/side:1", "env": copy.deepcopy(ENV)}
    old["spec"]["template"]["spec"]["containers"].append(side)

    def change(d: dict[str, Any]) -> None:
        del d["spec"]["template"]["spec"]["containers"][1]
        container_of(d)["image"] = "example/web:broken"

    diff = shown(versions(old, change))
    entry = diff[f"{POD}/containers"]
    assert not entry.hidden
    assert [c["name"] for c in entry.before] == ["web"]
    assert [c["name"] for c in entry.after] == ["web", "side"]
    assert entry.before[0]["image"] == "example/web:broken"
    assert entry.after[1] == {**side, "env": [{"name": "TOKEN_A", "value": "<redacted>"}]}
    assert diff[f"{POD}/containers/0/env"].hidden
    assert "first" not in json.dumps([e.to_dict() for e in diff.values()])


# ---------------------------------------------------------------- annotation values


def annotated(value: str) -> Any:
    def change(d: dict[str, Any]) -> None:
        d["spec"]["template"]["metadata"]["annotations"] = {"vendor.example/key": value}

    return change


@pytest.mark.parametrize("had_one", [True, False], ids=["changed", "added"])
def test_the_values_of_annotations_are_never_shown(had_one: bool) -> None:
    old = deployment("web", "shop")
    if had_one:
        annotated("s3cr3t-old-value")(old)

    def change(d: dict[str, Any]) -> None:
        annotated("s3cr3t-new-value")(d)
        container_of(d)["image"] = "example/web:broken"

    made = versions(old, change)
    prepared = made.prepare()
    said = json.dumps(prepared.plan.to_dict()) + json.dumps(prepared.evidence.stored())
    said += " ".join(str(m["content"]) for m in prepared.pick().messages)
    assert "s3cr3t" not in said
    path = "/spec/template/metadata/annotations/vendor.example~1key"
    entry = shown(made)[path]
    assert (entry.before, entry.after, entry.hidden) == ("<redacted>", "<redacted>", True)


# ---------------------------------------------------------------- what did not work


def tried(plan: Plan, action: str) -> Any:
    candidate = only(plan, action)
    record_ = {
        "state": "undone",
        "candidates": [candidate.to_dict()],
        "approval": {"candidate_id": candidate.id},
        "verification": {"started_at": ts(100), "detail": "A new pod fails.", "signals": []},
        "undo": {"reason": "does_not_work"},
    }
    return tried_changes([record_])


BECAUSE = f"KubePulse made this change at {ts(100)} and undid it because it did not work: A new pod fails."


def broken_image() -> tuple[World, World]:
    """A broken image, once with the change that explains it and once without."""
    old = deployment("web", "shop")
    new = edited(old, lambda d: container_of(d).update(image="example/web:broken"))
    change = record("update", old, new)
    objects = [*rollout(old, new, ready=[3, 0]), memory_node()]
    linked = incident("crash_loop", key_of(new), cause=change, linked=[change])
    return (
        world(linked, [change], *objects),
        world(incident("crash_loop", key_of(new)), [], *copy.deepcopy(objects)),
    )


def test_a_rollback_that_did_not_work_is_not_offered_as_the_previous_revision() -> None:
    linked, _ = broken_image()
    before = tried(linked.plan(), "rollback_change")
    linked.objects[0]["metadata"]["generation"] += 2  # the fix and its undo
    assert "generation" in why(linked.plan(), "rollback_change")
    plan = linked.plan(tried=before)
    assert [c.action for c in plan.candidates] == []
    assert why(plan, "rollback_change") == BECAUSE
    assert why(plan, "previous_revision") == BECAUSE


def test_a_previous_revision_that_did_not_work_is_not_offered_as_a_rollback() -> None:
    linked, alone = broken_image()
    before = tried(alone.plan(), "previous_revision")
    assert only(linked.plan(), "rollback_change")
    plan = linked.plan(tried=before)
    assert [c.action for c in plan.candidates] == []
    assert why(plan, "rollback_change") == BECAUSE


def test_a_change_that_leads_elsewhere_is_still_offered() -> None:
    linked, _ = broken_image()
    before = tried(linked.plan(), "rollback_change")
    writes = tuple(
        {**op, "value": "example/web:other"} if op["op"] == "replace" else op for op in before[0].operations
    )
    assert only(linked.plan(tried=(replace(before[0], operations=writes),)), "rollback_change")


# ---------------------------------------------------------------- StatefulSets


def stateful(*, ready: bool = False, **spec: Any) -> World:
    app = oom_app("64Mi")
    app["kind"] = "StatefulSet"
    app["spec"].update(spec)
    member = killed_pod(app)
    member["metadata"]["name"] = "s7-mem-0"
    member["metadata"]["ownerReferences"] = [
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "name": "s7-mem",
            "controller": True,
            "uid": app["metadata"]["uid"],
        }
    ]
    if ready:
        member["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
    return world(incident("oom", key_of(app)), [], app, member, memory_node())


def test_a_stateful_set_with_a_broken_pod_would_not_roll_the_change_out() -> None:
    candidate = only_first(stateful().plan())
    assert candidate.refusal == (
        "a StatefulSet replaces its pods one after the other and waits for each to be ready, so this "
        "change would not reach them: make it yourself and then delete the pod s7-mem-0"
    )
    assert not candidate.approvable


@pytest.mark.parametrize(
    "made",
    [stateful(ready=True), stateful(podManagementPolicy="Parallel")],
    ids=["every pod ready", "parallel"],
)
def test_a_stateful_set_that_rolls_the_change_out_is_not_affected(made: World) -> None:
    assert only_first(made.plan()).refusal is None


def only_first(plan: Plan) -> Candidate:
    return min(plan.candidates, key=lambda c: c.rule_rank)

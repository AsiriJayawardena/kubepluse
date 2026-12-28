"""Both kinds of change through the same functions: what is sent, stored, compared and put back."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from kubepulse.fixer import change
from kubepulse.fixer.fields import FIX, OLD, OTHER, UNKNOWN, CannotChangeError
from kubepulse.fixer.model import Applied, Candidate, Revision, Target
from kubepulse.remediation.gitops.jsonpatch import apply

IMAGE = "/spec/template/spec/containers/0/image"
NOTE = "/spec/template/metadata/annotations/note"
RESTART = "/spec/template/metadata/annotations/kubectl.kubernetes.io~1restartedAt"
HIDDEN = "hunter2hunter2"


def template(image: str, **more: Any) -> dict[str, Any]:
    env = [{"name": "PASSWORD", "value": HIDDEN}]
    annotations = {"note": "call the night shift"}
    return {
        "metadata": {"labels": {"app": "web"}, "annotations": annotations},
        "spec": {"containers": [{"name": "web", "image": image, "env": env, **more}]},
    }


def deployment(image: str = "web:2") -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "uid": "d-1", "resourceVersion": "7"},
        "spec": {"replicas": 2, "template": template(image)},
    }


def replica_set(name: str, image: str) -> dict[str, Any]:
    owner = {"uid": "d-1", "controller": True}
    pod = template(image)
    pod["metadata"]["labels"]["pod-template-hash"] = name
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": {"name": name, "namespace": "shop", "uid": f"uid-{name}", "ownerReferences": [owner]},
        "spec": {"replicas": 0, "template": pod},
    }


SETS = {"web-a": replica_set("web-a", "web:1"), "web-b": replica_set("web-b", "web:2")}
PLAN = Candidate(
    "A1",
    "rollback_change",
    Target("apps/v1", "Deployment", "shop", "web", "d-1"),
    ({"op": "test", "path": IMAGE, "value": "web:2"}, {"op": "replace", "path": IMAGE, "value": "web:1"}),
    None,
    None,
    60,
    600,
)
REVISION = replace(
    PLAN,
    action="previous_revision",
    operations=None,
    previous_revision=Revision("web-a", "uid-web-a"),
    replaces=Revision("web-b", "uid-web-b"),
)
WRITTEN = Applied("A1", datetime(2026, 12, 27, tzinfo=UTC), None, (), None, None, 0)


def written(candidate: Candidate, undo: dict[str, Any]) -> Applied:
    if candidate.operations is None:
        revision = undo["undoRevision"]
        return replace(WRITTEN, undo_revision=Revision(revision["replicaSet"], revision["uid"]))
    return replace(WRITTEN, undo_operations=tuple(undo["undoOperations"]))


@pytest.mark.parametrize("candidate", [PLAN, REVISION], ids=["operations", "previous_revision"])
def test_there_and_back(candidate: Candidate) -> None:
    before = deployment()
    sent = change.operations(candidate, before, SETS)
    after = apply(before, sent)
    applied = written(candidate, change.undo_of(candidate, before, after, SETS))

    def states(obj: dict[str, Any]) -> list[str]:
        return [state for _, state in change.holds(candidate, applied, obj, SETS)]

    assert states(after) == [FIX]
    assert states(before) == [OLD]
    assert states(deployment("web:3")) == [OTHER]
    undone = apply(after, change.restoring(candidate, applied, after, SETS))
    assert undone == before


def test_an_undo_never_holds_a_pod_template() -> None:
    before = deployment()
    after = apply(before, change.operations(REVISION, before, SETS))
    undo = change.undo_of(REVISION, before, after, SETS)
    assert undo == {"undoRevision": {"replicaSet": "web-b", "uid": "uid-web-b"}}
    applied = written(REVISION, undo)
    assert change.remaining(REVISION, applied, after, SETS) == [
        {"path": "/spec/template", "now": "ReplicaSet web-a", "before": "ReplicaSet web-b"}
    ]


def test_a_webhook_that_changes_the_template_is_found_before_the_write() -> None:
    before = deployment()
    after = apply(before, change.operations(REVISION, before, SETS))
    after["spec"]["template"]["spec"]["priorityClassName"] = "injected"
    with pytest.raises(CannotChangeError, match="webhook changes the pod template"):
        change.undo_of(REVISION, before, after, SETS)


def plan(*operations: dict[str, Any]) -> Candidate:
    return replace(PLAN, operations=operations)


@pytest.mark.parametrize("kind", ["operations", "previous_revision"])
def test_a_change_that_takes_a_right_away_is_refused(kind: str) -> None:
    """The undo would have to give it back, and the admission policy never lets the fixer do that."""
    where = "/spec/template/spec/containers/0/securityContext"
    given: Any = {"privileged": True}
    before, sets = deployment(), copy.deepcopy(SETS)
    for obj in (before, sets["web-b"]):
        obj["spec"]["template"]["spec"]["containers"][0]["securityContext"] = given
    candidate = plan({"op": "remove", "path": where}) if kind == "operations" else REVISION
    after = apply(before, change.operations(candidate, before, sets))
    with pytest.raises(CannotChangeError) as caught:
        change.undo_of(candidate, before, after, sets)
    assert str(caught.value) == (
        "the change could not be undone, because the fixer may not make a container privileged (web)"
    )
    # The other way round the API server decides, and the undo only takes the right away again.
    given_back = plan({"op": "add", "path": where, "value": given})
    assert change.undo_of(given_back, after, before, sets)["undoOperations"]


@pytest.mark.parametrize(
    ("operation", "stored"),
    [
        ({"op": "replace", "path": NOTE, "value": "x"}, False),
        ({"op": "remove", "path": NOTE}, False),
        ({"op": "add", "path": "/spec/template/spec/containers/0/env/-", "value": {"name": "A"}}, False),
        ({"op": "add", "path": "/spec/template/spec/containers/0/args", "value": [f"-p={HIDDEN}"]}, True),
        ({"op": "add", "path": RESTART, "value": "2026-12-27T09:00:00Z"}, True),
        ({"op": "replace", "path": IMAGE, "value": "web:1"}, True),
    ],
)
def test_a_change_whose_old_value_may_not_be_stored_is_refused(operation: Any, stored: bool) -> None:
    before = deployment()
    after = apply(before, [operation])
    if stored:
        undo = change.undo_of(plan(operation), before, after, {})
        assert HIDDEN not in repr(undo) or operation["path"].endswith("args"), "only what the plan holds"
        return
    with pytest.raises(CannotChangeError, match="a value KubePulse never stores") as caught:
        change.undo_of(plan(operation), before, after, {})
    assert "night shift" not in str(caught.value)


def test_a_value_that_a_webhook_puts_in_place_of_the_plans_is_not_stored_when_it_must_be_hidden() -> None:
    operation = {"op": "add", "path": "/spec/template/spec/containers/0/args", "value": ["-v"]}
    before = deployment()
    after = apply(before, [{**operation, "value": ["-v", f"--password={HIDDEN}"]}])
    with pytest.raises(CannotChangeError, match="never stores"):
        change.undo_of(plan(operation), before, after, {})


def test_a_change_that_changes_nothing_is_none() -> None:
    same = plan({"op": "replace", "path": IMAGE, "value": "web:2"})
    with pytest.raises(CannotChangeError, match="would change nothing"):
        change.operations(same, deployment(), {})
    with pytest.raises(CannotChangeError, match="would change nothing"):  # a webhook takes it out again
        change.undo_of(PLAN, deployment(), deployment(), {})


def test_an_undo_without_its_replicaset_says_so() -> None:
    applied = replace(WRITTEN, undo_revision=REVISION.replaces)
    running = deployment("web:1")
    for sets, says in (
        ({**SETS, "web-b": None}, "web-b is gone, and the old pod template"),
        ({**SETS, "web-b": {**SETS["web-b"], "metadata": {"uid": "new"}}}, "web-b is gone"),
        ({**SETS, "web-a": None}, "web-a is gone, so nobody can tell"),
    ):
        with pytest.raises(CannotChangeError, match=says):
            change.restoring(REVISION, applied, running, sets)
    assert change.holds(REVISION, applied, running, {**SETS, "web-a": None})[0][1] == UNKNOWN
    with pytest.raises(CannotChangeError, match="of the undo is gone"):
        change.restoring(REVISION, WRITTEN, running, SETS)


def test_what_remains_after_a_failed_undo_is_short_and_only_the_fixs() -> None:
    before = deployment()
    long = "x" * 500
    operations = (
        {"op": "replace", "path": IMAGE, "value": long},
        {"op": "replace", "path": "/spec/replicas", "value": 5},
        {"op": "add", "path": "/spec/minReadySeconds", "value": 9},
    )
    after = apply(before, operations)
    applied = written(plan(*operations), change.undo_of(plan(*operations), before, after, {}))
    now = copy.deepcopy(after)
    now["spec"]["replicas"] = 7  # someone else's, so not listed
    listed = {entry["path"]: entry for entry in change.remaining(plan(*operations), applied, now, {})}
    assert listed[IMAGE] == {"path": IMAGE, "now": "x" * 199 + "…", "before": "web:2"}
    assert listed["/spec/minReadySeconds"] == {"path": "/spec/minReadySeconds", "now": "9"}
    assert set(listed) == {IMAGE, "/spec/minReadySeconds"}
    # Without the object, everything the fix wrote is listed: nobody can say that it is gone.
    assert len(change.remaining(plan(*operations), applied, None, {})) == 3


def test_the_fields_another_program_changed() -> None:
    found = [(["a"], FIX), (["b"], OLD), (["c"], OTHER), (["d"], UNKNOWN)]
    assert change.changed_by_others(found, undoing=False) == [["b"], ["c"]]
    assert change.changed_by_others(found, undoing=True) == [["c"]]


def test_messages_hide_the_values_of_every_object_involved() -> None:
    other = copy.deepcopy(SETS["web-a"])
    other["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] = "an older password"
    texts = change.hidden_texts(deployment(), {"web-a": other, "web-b": None})
    assert {HIDDEN, "an older password", "call the night shift"} <= texts

"""`previous_revision`: a Deployment gets the pod template of an earlier ReplicaSet back."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kubepulse.fixer.fields import FIX, OLD, OTHER, UNKNOWN, CannotChangeError
from kubepulse.fixer.model import Candidate, Revision, Target
from kubepulse.fixer.revision import new_template, runs, state, template_of


def template(image: str, **labels: str) -> dict[str, Any]:
    return {
        "metadata": {"labels": {"app": "web", **labels}, "creationTimestamp": None},
        "spec": {"containers": [{"name": "web", "image": image}]},
    }


def replica_set(name: str, image: str, *, uid: str = "", owner: str = "d-1") -> dict[str, Any]:
    owners = [{"kind": "Deployment", "name": "web", "uid": owner, "controller": True}]
    return {
        "kind": "ReplicaSet",
        "metadata": {"name": name, "uid": uid or f"uid-{name}", "ownerReferences": owners},
        "spec": {"template": template(image, **{"pod-template-hash": name.rpartition("-")[2]})},
    }


OLD_SET = replica_set("web-aaa", "web:1")
NEW_SET = replica_set("web-bbb", "web:2")
SETS = {"web-aaa": OLD_SET, "web-bbb": NEW_SET}


def deployment(image: str = "web:2", **spec: Any) -> dict[str, Any]:
    running = {"replicas": 1, "template": template(image), **spec}
    return {"kind": "Deployment", "metadata": {"name": "web", "uid": "d-1"}, "spec": running}


def candidate(previous: Revision | None = None, replaces: Revision | None = None) -> Candidate:
    return Candidate(
        id="A1",
        action="previous_revision",
        target=Target("apps/v1", "Deployment", "shop", "web", "d-1"),
        operations=None,
        previous_revision=previous or Revision("web-aaa", "uid-web-aaa"),
        replaces=replaces or Revision("web-bbb", "uid-web-bbb"),
        hold_s=120,
        wait_s=600,
    )


def test_the_template_comes_from_the_replicaset_without_its_hash_label() -> None:
    before = copy.deepcopy(SETS)
    found = new_template(deployment(), candidate(), SETS)
    assert found == template("web:1")
    assert before == SETS, "the ReplicaSets that were read stay as they are"


def test_a_null_and_an_absent_field_are_the_same_template() -> None:
    running = deployment()
    del running["spec"]["template"]["metadata"]["creationTimestamp"]
    assert runs(running, NEW_SET)
    assert not runs(running, OLD_SET)
    assert template_of(NEW_SET)["metadata"]["labels"] == {"app": "web"}


@pytest.mark.parametrize(
    ("running", "plan", "sets", "reason"),
    [
        (deployment(), candidate(), {**SETS, "web-aaa": None}, "web-aaa of the plan no longer exists"),
        (deployment(), candidate(Revision("web-aaa", "x")), SETS, "web-aaa of the plan no longer exists"),
        (deployment(), candidate(None, Revision("web-bbb", "x")), SETS, "web-bbb of the plan no longer"),
        (deployment(), candidate(), {**SETS, "web-bbb": None}, "web-bbb of the plan no longer exists"),
        (
            deployment(),
            candidate(),
            {**SETS, "web-aaa": replica_set("web-aaa", "web:1", owner="d-2")},
            "web-aaa does not belong to this Deployment",
        ),
        (deployment("web:3"), candidate(), SETS, "runs another version than when the plan was made"),
        (
            deployment(),
            candidate(),
            {**SETS, "web-aaa": replica_set("web-aaa", "web:2")},
            "runs that version already",
        ),
        (deployment(revisionHistoryLimit=0), candidate(), SETS, "keeps no old ReplicaSets"),
        ({**deployment(), "kind": "StatefulSet"}, candidate(), SETS, "only a Deployment"),
    ],
)
def test_when_the_plan_no_longer_fits(
    running: dict[str, Any], plan: Candidate, sets: dict[str, Any], reason: str
) -> None:
    with pytest.raises(CannotChangeError, match=reason) as caught:
        new_template(running, plan, sets)
    assert "web:" not in str(caught.value), "a refusal quotes no template value"


@pytest.mark.parametrize(
    ("running", "fix", "old", "expected"),
    [
        ("web:1", OLD_SET, NEW_SET, FIX),
        ("web:2", OLD_SET, NEW_SET, OLD),
        ("web:2", None, NEW_SET, OLD),
        ("web:3", OLD_SET, NEW_SET, OTHER),
        ("web:3", OLD_SET, None, OTHER),
        ("web:1", None, NEW_SET, UNKNOWN),  # its ReplicaSet is gone, so nobody can tell
        ("web:3", None, None, UNKNOWN),
    ],
)
def test_what_the_deployment_runs_after_the_write(running: str, fix: Any, old: Any, expected: str) -> None:
    assert state(deployment(running), fix, old) == expected

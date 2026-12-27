"""The RemediationFix as the fixer reads it, and the plan hash that core and the fixer must agree on."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest
import yaml

from kubepulse.fixer.model import BadFix, parse_candidates, parse_fix, parse_time, plan_hash

from conftest import REPO_ROOT

EXAMPLES = REPO_ROOT / "charts" / "kubepulse" / "tests" / "crs" / "valid" / "examples.yaml"

ROLLBACK: dict[str, Any] = {
    "id": "A1",
    "action": "rollback_change",
    "target": {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "namespace": "shop",
        "name": "web",
        "uid": "u-1",
    },
    "operations": [
        {"op": "test", "path": "/spec/template/spec/containers/0/image", "value": "web:2"},
        {"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "web:1"},
        {"op": "test", "path": "/spec/minReadySeconds", "value": None},
    ],
    "holdSeconds": 120,
    "waitSeconds": 600,
}
REVISION: dict[str, Any] = {
    "id": "A2",
    "action": "previous_revision",
    "target": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "wéb", "uid": "u-1"},
    "previousRevision": {
        "replicaSet": "web-1",
        "uid": "r-1",
        "replaces": {"replicaSet": "web-2", "uid": "r-2"},
    },
    "holdSeconds": 0,
    "waitSeconds": 60,
}


def hash_of(*candidates: dict[str, Any]) -> str:
    return plan_hash(parse_candidates(list(candidates)))


def test_the_plan_hash_is_the_one_the_spec_describes() -> None:
    """data-formats §11, `plan_hash`, written out by hand: core must be able to rely on every detail."""
    document = [
        {
            "action": "rollback_change",
            "hold_s": 120,
            "id": "A1",
            "operations": [
                {"op": "test", "path": "/spec/template/spec/containers/0/image", "value": "web:2"},
                {"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "web:1"},
                {"op": "test", "path": "/spec/minReadySeconds"},  # a null value is left out
            ],
            "previous_revision": None,
            "target": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "name": "web",
                "namespace": "shop",
                "uid": "u-1",
            },
            "wait_s": 600,
        },
        {
            "action": "previous_revision",
            "hold_s": 0,
            "id": "A2",
            "operations": None,
            "previous_revision": {
                "replaces": {"replica_set": "web-2", "uid": "r-2"},
                "replica_set": "web-1",
                "uid": "r-1",
            },
            "target": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "name": "wéb",
                "namespace": None,
                "uid": "u-1",
            },
            "wait_s": 60,
        },
    ]
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert hash_of(ROLLBACK, REVISION) == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_api_server_does_not_change_the_hash() -> None:
    """It drops nulls, orders keys its own way and stores 1.0 as 1."""
    sent = copy.deepcopy(ROLLBACK)
    sent["operations"].append({"op": "add", "path": "/spec/x", "value": {"b": 1.0, "a": [2.0, 0.5]}})
    stored = copy.deepcopy(sent)
    del stored["operations"][2]["value"]
    stored["operations"][3]["value"] = {"a": [2, 0.5], "b": 1}
    assert hash_of(sent) == hash_of(dict(reversed(stored.items())))


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("id",), "A3"),
        (("target", "uid"), "u-9"),
        (("target", "namespace"), "other"),
        (("operations", 1, "value"), "web:0"),
        (("operations", 1, "path"), "/spec/template/spec/containers/1/image"),
        (("holdSeconds",), 121),
        (("waitSeconds",), 601),
    ],
)
def test_every_part_of_a_candidate_changes_the_hash(path: tuple[Any, ...], value: Any) -> None:
    changed = copy.deepcopy(ROLLBACK)
    node = changed
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    assert hash_of(changed) != hash_of(ROLLBACK)


def test_the_order_and_both_replica_sets_are_part_of_the_hash() -> None:
    assert hash_of(ROLLBACK, REVISION) != hash_of(REVISION, ROLLBACK)
    changed = copy.deepcopy(REVISION)
    changed["previousRevision"]["replaces"]["uid"] = "r-9"
    assert hash_of(changed) != hash_of(REVISION)


@pytest.mark.parametrize(
    "broken",
    [
        {"operations": None},  # neither
        {"previousRevision": REVISION["previousRevision"]},  # both
        {"action": "previous_revision"},
        {"target": {**ROLLBACK["target"], "uid": ""}},
        {"holdSeconds": True},
        {"waitSeconds": "600"},
    ],
)
def test_a_candidate_that_makes_no_sense_is_no_plan(broken: dict[str, Any]) -> None:
    candidate = {k: v for k, v in {**ROLLBACK, **broken}.items() if v is not None}
    with pytest.raises(BadFix):
        parse_candidates([candidate])


def test_two_candidates_never_share_an_id() -> None:
    with pytest.raises(BadFix, match="same id"):
        parse_candidates([ROLLBACK, {**REVISION, "id": "A1"}])
    with pytest.raises(BadFix):
        parse_candidates([])


def test_times_without_a_time_zone_are_not_guessed() -> None:
    assert parse_time("2026-12-27T11:30:00+02:00") == datetime(2026, 12, 27, 9, 30, tzinfo=UTC)
    for value in ("2026-12-27T09:30:00", "yesterday", None, 5):
        with pytest.raises(BadFix):
            parse_time(value)


def test_the_examples_of_the_chart_can_be_read() -> None:
    documents = [d for d in yaml.safe_load_all(EXAMPLES.read_text("utf-8")) if d["kind"] == "RemediationFix"]
    for document in documents:
        document["metadata"].update({"uid": "u", "resourceVersion": "1"})
    watched, failed = (parse_fix(d) for d in documents)
    assert watched.phase == "Verifying"
    assert watched.applied is not None
    assert len(watched.applied.undo_operations) == 2
    assert failed.candidates[1].target.namespace == ""
    assert failed.applied is not None
    assert failed.applied.undo_revision == failed.candidates[0].replaces
    assert (failed.undo_requests, failed.undo_answers) == (1, 1)


def resource(**parts: Any) -> dict[str, Any]:
    spec = {
        "trigger": {"type": "finding", "id": "f_1"},
        "planHash": "0" * 64,
        "expiresAt": "2026-12-27T10:00:00Z",
        "candidates": [ROLLBACK, REVISION],
        "withdrawn": False,
        **parts.pop("spec", {}),
    }
    return {"metadata": {"name": "fx-1", "uid": "u", "resourceVersion": "1"}, "spec": spec, **parts}


def test_a_new_object_has_no_status_yet() -> None:
    fix = parse_fix(resource())
    assert (fix.phase, dict(fix.checks), fix.applied, fix.approval) == ("Pending", {}, None, None)


def test_a_watched_change_must_say_when_its_undo_is_due() -> None:
    approval = {"candidateId": "A1", "planHash": "0" * 64, "at": "2026-12-27T09:00:00Z", "by": "token"}
    applied = {"candidateId": "A1", "intentAt": "2026-12-27T09:00:05Z"}
    for phase, says in (("Applying", None), ("Undoing", None), ("Verifying", "when the undo is due")):
        obj = resource(spec={"approval": approval}, status={"phase": phase, "applied": applied})
        if says is None:
            assert parse_fix(obj).phase == phase
        else:
            with pytest.raises(BadFix, match=says):
                parse_fix(obj)
    with pytest.raises(BadFix, match=r"status\.applied is missing"):
        parse_fix(resource(spec={"approval": approval}, status={"phase": "Undoing"}))


def test_a_change_nobody_approved_is_not_believed() -> None:
    """Whoever writes only the status cannot make the fixer undo something it never did."""
    approval = {"candidateId": "A1", "planHash": "0" * 64, "at": "2026-12-27T09:00:00Z", "by": "token"}
    applied = {"candidateId": "A1", "intentAt": "2026-12-27T09:00:05Z"}
    fix = parse_fix(resource(spec={"approval": approval}, status={"applied": applied}))
    assert fix.applied is not None
    for spec, status in (
        ({}, applied),
        ({"approval": {**approval, "candidateId": "A2"}}, applied),
        ({"approval": {**approval, "candidateId": "A6"}}, {**applied, "candidateId": "A6"}),
    ):
        with pytest.raises(BadFix, match="not about the approved candidate"):
            parse_fix(resource(spec=spec, status={"applied": status}))

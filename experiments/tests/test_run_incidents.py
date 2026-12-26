"""The rules that turn findings into labels in the held-out incident study (PREREG E1.10)."""

from __future__ import annotations

from typing import Any

import pytest

from experiments.common.normalize import Unit
from experiments.e1.run_incidents import candidates, label_of, trigger_keys


def _incident(category: str | None) -> dict[str, Any]:
    return {
        "trigger": {"objects": ["apps/Deployment/web/api", "/Node//node-1"], "category": category},
        "if_not_detected": {"label": "kb_gap", "check_kind": "default_changed", "reason": "r"},
    }


def _unit(category: str, kind: str, namespace: str, name: str) -> Unit:
    return Unit("H99", "kubepulse", "snapshot", category, "1.25", kind, namespace, name)


def test_trigger_keys_drop_the_group_and_keep_cluster_scope() -> None:
    assert trigger_keys(["apps/Deployment/web/api", "/Node//node-1"]) == {
        ("Deployment", "web", "api"),
        ("Node", "", "node-1"),
    }


def test_a_candidate_needs_the_object_and_the_category() -> None:
    hit = _unit("default_changed", "Deployment", "web", "api")
    other_category = _unit("api_removed", "Deployment", "web", "api")
    other_object = _unit("default_changed", "Deployment", "web", "worker")
    found, on_trigger = candidates([hit, other_category, other_object], _incident("default_changed"))
    assert found == [hit]
    assert on_trigger == [hit, other_category]


def test_any_category_is_a_candidate_when_none_is_declared() -> None:
    units = [_unit("api_removed", "Node", "", "node-1"), _unit("readiness", "Pod", "web", "x")]
    assert candidates(units, _incident(None))[0] == units[:1]


@pytest.mark.parametrize(
    ("found", "reviewed", "label"),
    [
        (False, None, "kb_gap"),
        (True, None, "review"),
        (True, "detected", "detected"),
        (True, "missed", "kb_gap"),
        (False, "detected", "kb_gap"),
    ],
)
def test_label(found: bool, reviewed: str | None, label: str) -> None:
    units = [_unit("default_changed", "Deployment", "web", "api")] if found else []
    assert label_of(_incident("default_changed"), units, reviewed) == label

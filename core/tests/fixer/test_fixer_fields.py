"""The undo of single fields (crds.md "RemediationFix", rules 4 to 6).

`stored` plays the API server: a `test` for null passes when the key is absent (github.com/evanphx/
json-patch v4, which the API server uses, does that), and a typed API drops nulls and empty maps and lists.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kubepulse.fixer.fields import (
    FIX,
    OLD,
    OTHER,
    CannotChangeError,
    changed_object,
    from_operations,
    restore,
    to_operations,
    to_send,
    touched,
)
from kubepulse.remediation.gitops.jsonpatch import apply, parse_pointer, resolve

POD = "/spec/template/spec"
MASTER = {"key": "node-role.kubernetes.io/master", "operator": "Exists", "effect": "NoSchedule"}
CONTROL_PLANE = {"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"}


def workload(**pod: Any) -> dict[str, Any]:
    spec = {
        "nodeSelector": {"disk": "ssd"},
        "tolerations": [MASTER],
        "containers": [
            {"name": "web", "image": "web:2", "resources": {"limits": {"memory": "64Mi"}}},
            {"name": "log", "image": "log:1"},
        ],
        **pod,
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "resourceVersion": "7"},
        "spec": {"replicas": 3, "template": {"metadata": {"labels": {"app": "web"}}, "spec": spec}},
    }


def _compact(value: Any) -> Any:
    if isinstance(value, dict):
        kept = {k: _compact(v) for k, v in value.items()}
        return {k: v for k, v in kept.items() if v not in (None, {}, [])}
    return [_compact(v) for v in value] if isinstance(value, list) else value


def stored(obj: dict[str, Any], operations: list[dict[str, Any]]) -> dict[str, Any]:
    def passes(step: dict[str, Any]) -> bool:
        *parent, key = parse_pointer(step["path"])
        return step["op"] == "test" and step["value"] is None and key not in resolve(obj, parent)

    out = _compact(apply(obj, [o for o in operations if not passes(o)]))
    assert isinstance(out, dict)
    return out


def op(name: str, path: str, *value: Any) -> dict[str, Any]:
    return {"op": name, "path": path, **({"value": value[0]} if value else {})}


# Each case: the operations of a plan, and the fields they touch with (value of the fix, old value).
CASES: dict[str, tuple[list[dict[str, Any]], dict[str, tuple[Any, Any]]]] = {
    "a scalar in a named container": (
        [
            op("test", f"{POD}/containers/0/image", "web:2"),
            op("replace", f"{POD}/containers/0/image", "web:1"),
        ],
        {f"{POD}/containers/0/image": ("web:1", "web:2")},
    ),
    "one more list item": (
        [op("add", f"{POD}/tolerations/-", CONTROL_PLANE)],
        {f"{POD}/tolerations": ([MASTER, CONTROL_PLANE], [MASTER])},
    ),
    "a value inside an unnamed list item": (
        [op("replace", f"{POD}/tolerations/0/effect", "NoExecute")],
        {f"{POD}/tolerations": ([{**MASTER, "effect": "NoExecute"}], [MASTER])},
    ),
    "the last list item": (
        [op("remove", f"{POD}/tolerations/0")],
        {f"{POD}/tolerations": (None, [MASTER])},
    ),
    "a new map": (
        [
            op("add", "/spec/template/metadata/annotations", {}),
            op("add", "/spec/template/metadata/annotations/a", "1"),
            op("add", "/spec/template/metadata/annotations/b", "2"),
        ],
        {"/spec/template/metadata/annotations": ({"a": "1", "b": "2"}, None)},
    ),
    "a new key in a map": (
        [op("add", f"{POD}/nodeSelector/zone", "a")],
        {f"{POD}/nodeSelector/zone": ("a", None)},
    ),
    "the last key of a map, which then disappears": (
        [op("remove", f"{POD}/nodeSelector/disk")],
        {f"{POD}/nodeSelector": (None, {"disk": "ssd"})},
    ),
    "a removed field": (
        [op("remove", "/spec/replicas")],
        {"/spec/replicas": (None, 3)},
    ),
    "a removed container": (
        [op("remove", f"{POD}/containers/1"), op("replace", f"{POD}/containers/0/image", "web:1")],
        {
            f"{POD}/containers": (
                [{**workload()["spec"]["template"]["spec"]["containers"][0], "image": "web:1"}],
                workload()["spec"]["template"]["spec"]["containers"],
            )
        },
    ),
    "a renamed container": (
        [op("replace", f"{POD}/containers/1/name", "logs")],
        {
            f"{POD}/containers": (
                [workload()["spec"]["template"]["spec"]["containers"][0], {"name": "logs", "image": "log:1"}],
                workload()["spec"]["template"]["spec"]["containers"],
            )
        },
    ),
    "two fields, one inside the other": (
        [
            op("add", f"{POD}/containers/0/resources/requests", {"memory": "32Mi"}),
            op("remove", f"{POD}/containers/0/resources"),
        ],
        {f"{POD}/containers/0/resources": (None, {"limits": {"memory": "64Mi"}})},
    ),
    "a label with a slash": (
        [op("add", "/metadata/labels", {"app.kubernetes.io/name": "web"})],
        {"/metadata/labels": ({"app.kubernetes.io/name": "web"}, None)},
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_the_fields_a_change_touches_and_the_way_back(name: str) -> None:
    operations, expected = CASES[name]
    before = workload()
    planned = changed_object(before, operations)
    after = stored(before, to_send(operations))
    assert _compact(planned) == after

    fields = touched(before, after, operations)
    assert {f.path: (f.fix, f.old) for f in fields} == expected
    assert [f.state(before) for f in fields] == [OLD] * len(fields)
    assert [f.state(after) for f in fields] == [FIX] * len(fields)

    # The undo gives the first object back, computed on the live object or by hand from the status.
    undo = to_operations(fields)
    assert stored(after, restore(after, fields)) == before
    assert stored(after, undo) == before
    # A restart loses nothing: the stored operations say everything.
    assert from_operations(undo) == fields
    # The undo changes nothing twice, and nothing before the fix was there.
    assert restore(before, fields) == []


def test_the_values_are_the_ones_the_api_server_stores() -> None:
    """`1024Mi` in the plan is `1Gi` in the object. The undo must recognise that value."""
    operations = [op("replace", f"{POD}/containers/0/resources/limits/memory", "1024Mi")]
    before = workload()
    after = changed_object(before, operations)
    after["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"] = "1Gi"
    (field,) = touched(before, after, operations)
    assert (field.fix, field.old) == ("1Gi", "64Mi")
    assert field.state(after) == FIX


def test_a_change_that_changes_nothing_touches_nothing() -> None:
    before = workload()
    operations = [op("replace", f"{POD}/containers/0/image", "web:2")]
    assert touched(before, changed_object(before, operations), operations) == ()


def test_a_container_is_found_again_by_its_name() -> None:
    """Someone else adds a sidecar in front: the fix's field moved, and it is still the fix's."""
    operations = [op("replace", f"{POD}/containers/0/image", "web:1")]
    before = workload()
    after = stored(before, operations)
    fields = touched(before, after, operations)
    after["spec"]["template"]["spec"]["containers"].insert(0, {"name": "proxy", "image": "proxy:1"})
    assert fields[0].state(after) == FIX
    assert restore(after, fields) == [op("replace", f"{POD}/containers/1/image", "web:2")]
    # By hand the stored operations refuse, instead of changing the sidecar.
    with pytest.raises(ValueError, match="test failed"):
        apply(after, to_operations(fields))

    del after["spec"]["template"]["spec"]["containers"][1]
    assert fields[0].state(after) == OTHER
    assert restore(after, fields) == []


def test_only_fields_that_still_hold_the_fixs_value_come_back() -> None:
    operations = [
        op("replace", f"{POD}/containers/0/image", "web:1"),
        op("replace", f"{POD}/containers/1/image", "log:0"),
        op("replace", "/spec/replicas", 5),
    ]
    before = workload()
    after = stored(before, operations)
    fields = touched(before, after, operations)
    after["spec"]["template"]["spec"]["containers"][0]["image"] = "web:3"  # someone else
    after["spec"]["replicas"] = 3  # someone put the old value back
    assert sorted((f.path, f.state(after)) for f in fields) == [
        ("/spec/replicas", OLD),
        (f"{POD}/containers/0/image", OTHER),
        (f"{POD}/containers/1/image", FIX),
    ]
    assert restore(after, fields) == [op("replace", f"{POD}/containers/1/image", "log:1")]


def test_a_removed_key_whose_map_is_gone_too_is_not_the_fixs_work() -> None:
    before = workload(nodeSelector={"disk": "ssd", "zone": "a"})
    operations = [op("remove", f"{POD}/nodeSelector/disk")]
    after = stored(before, operations)
    (field,) = touched(before, after, operations)
    assert field.state(after) == FIX
    del after["spec"]["template"]["spec"]["nodeSelector"]
    assert field.state(after) == OTHER  # nothing to put the key into


# ---------------------------------------------------------------- when a plan does not fit


@pytest.mark.parametrize(
    ("operation", "says"),
    [
        (op("test", f"{POD}/containers/0/image", "web:9"), "containers/0/image has changed since the plan"),
        (op("test", f"{POD}/nodeSelector", None), "nodeSelector has changed since the plan"),
        (op("replace", f"{POD}/hostname", "x"), "no longer fits"),
        (op("remove", f"{POD}/tolerations/4"), "no longer fits"),
        (op("add", "/status/replicas", 3), "not a field the fixer may change"),
        (op("remove", "/metadata/finalizers"), "not a field the fixer may change"),
        (op("add", "/metadata/ownerReferences/-", {}), "not a field the fixer may change"),
        (op("replace", "/metadata/name", "x"), "not a field the fixer may change"),
        (op("add", "/metadata", {}), "not a field the fixer may change"),
        (op("test", "/", None), "not a field the fixer may change"),
        (op("replace", "/webhooks/0", {}), "not a field the fixer may change"),
    ],
)
def test_a_plan_that_does_not_fit_is_refused_without_quoting_a_value(
    operation: dict[str, Any], says: str
) -> None:
    before = workload()
    untouched = copy.deepcopy(before)
    with pytest.raises(CannotChangeError, match=says) as caught:
        changed_object(before, [operation])
    assert "web:2" not in str(caught.value)
    assert before == untouched


def test_an_undo_cannot_leave_these_fields_either() -> None:
    """Whoever can write the status of a RemediationFix does not get to change anything else with it."""
    for path in ("/metadata/finalizers", "/metadata/ownerReferences", "/status/phase", "/rules/0"):
        with pytest.raises(CannotChangeError, match="not a field the fixer may change"):
            from_operations([op("test", path, None), op("add", path, ["x"])])


def test_an_absent_field_passes_a_test_for_null() -> None:
    operations = [op("test", f"{POD}/hostname", None), op("add", f"{POD}/hostname", "web")]
    assert changed_object(workload(), operations)["spec"]["template"]["spec"]["hostname"] == "web"
    # The API server may have dropped the null on the way.
    assert changed_object(workload(), [op("test", f"{POD}/hostname")])


def test_only_the_changing_operations_are_sent() -> None:
    assert to_send(
        [op("test", "/spec/a", 1), op("replace", "/spec/a", 2), op("remove", "/spec/b"), op("add", "/spec/c")]
    ) == [op("replace", "/spec/a", 2), op("remove", "/spec/b"), op("add", "/spec/c", None)]

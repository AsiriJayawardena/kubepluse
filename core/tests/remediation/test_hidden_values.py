"""A patch that replaces or removes a whole map or list drops the entries whose values the model could not
see: the `effect` step refuses it and names them (data-formats §6, "Effect", rule 3)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from test_hidden_annotations import CANARY, SECCOMP, seccomp_case

from incidentfixtures import deployment, reduced, ts
from kubepulse.fixer.privacy import RESTARTED_AT
from kubepulse.remediation.effect import Effect, check_finding, check_incident
from kubepulse.remediation.hidden import dropped, hidden_texts

WEB = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}
KEY = "vendor.example/key"
ON_OBJECT = "/metadata/annotations"
ON_TEMPLATE = "/spec/template/metadata/annotations"
SECRET = "canary-hidden-value"  # noqa: S105 - a test value


def pointer(base: str, key: str) -> str:
    return f"{base}/{key.replace('/', '~1')}"


def op(name: str, path: str, value: Any = None, **more: Any) -> dict[str, Any]:
    return {"op": name, "path": path, **({} if value is None else {"value": value}), **more}


def patch(body: Any, target: dict[str, Any] = WEB, fmt: str | None = None) -> dict[str, Any]:
    return {
        "format": fmt or ("json-patch" if isinstance(body, list) else "strategic-merge"),
        "target": dict(target),
        "body": copy.deepcopy(body),
    }


# ---------------------------------------------------------------- annotations, for a finding about one


def ask(body: Any) -> Effect:
    case = seccomp_case()
    found = check_finding(case.finding, case.entry, case.snapshot, patch(body))
    assert CANARY not in found.detail
    return found


TEMPLATE = {"annotations": {SECCOMP: None}}


@pytest.mark.parametrize(
    ("body", "where"),
    [
        pytest.param([op("remove", ON_OBJECT)], ON_OBJECT, id="remove-the-map"),
        pytest.param([op("replace", ON_TEMPLATE, {"a": "b"})], ON_TEMPLATE, id="replace-the-map"),
        pytest.param([op("add", ON_TEMPLATE, {"a": "b"})], ON_TEMPLATE, id="add-over-the-map"),
        pytest.param(
            [op("replace", "/spec/template/metadata", {"labels": {"app": "web"}})],
            ON_TEMPLATE,
            id="replace-what-holds-the-map",
        ),
        pytest.param(
            [op("remove", ON_TEMPLATE), op("add", ON_TEMPLATE, {"a": "b"})], ON_TEMPLATE, id="in-two-steps"
        ),
        pytest.param({"metadata": {"annotations": None}}, ON_OBJECT, id="merge-null"),
        pytest.param(
            {"spec": {"template": {"metadata": {"annotations": {"$patch": "replace", "a": "b"}}}}},
            ON_TEMPLATE,
            id="merge-replace",
        ),
        pytest.param({"metadata": {"$retainKeys": ["name", "namespace"]}}, ON_OBJECT, id="merge-retain"),
    ],
)
def test_a_patch_that_drops_annotations_it_cannot_see_is_refused(body: Any, where: str) -> None:
    found = ask(body)
    assert found.result == "fail"
    # The key and the place, never the value. What the question showed (the finding's own annotation, the
    # restart time) is the model's to change.
    assert found.detail == (
        f"the patch would drop {KEY} from {where}, and KubePulse hides the values: "
        "it must change single entries instead"
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param([op("remove", pointer(ON_TEMPLATE, SECCOMP))], id="remove-the-finding's"),
        pytest.param([op("remove", pointer(ON_TEMPLATE, KEY))], id="remove-a-hidden-one-by-key"),
        pytest.param([op("replace", pointer(ON_TEMPLATE, KEY), "new")], id="replace-one-by-key"),
        pytest.param([op("add", pointer(ON_TEMPLATE, "a"), "b")], id="add-one"),
        pytest.param(
            [op("move", pointer(ON_TEMPLATE, "new"), **{"from": pointer(ON_TEMPLATE, KEY)})], id="rename-one"
        ),
        pytest.param({"spec": {"template": {"metadata": {"annotations": {KEY: None}}}}}, id="merge-one-key"),
        pytest.param({"spec": {"template": {"metadata": TEMPLATE}}}, id="merge-the-finding's"),
        pytest.param({"metadata": {"annotations": {"a": "b"}}}, id="merge-adds"),
    ],
)
def test_one_annotation_by_its_key_stays_fine(body: Any) -> None:
    assert "would drop" not in ask(body).detail


def test_the_restart_time_is_shown_so_it_may_go() -> None:
    app = deployment("web", "shop")
    app["spec"]["template"]["metadata"]["annotations"] = {RESTARTED_AT: ts(0)}
    after = copy.deepcopy(app)
    del after["spec"]["template"]["metadata"]["annotations"]
    assert dropped(app, patch([op("remove", ON_TEMPLATE)]), after) == {}


# ---------------------------------------------------------------- environment, arguments, headers, data


def app() -> dict[str, Any]:
    """A workload with every kind of hidden value, as core holds it."""
    raw = deployment("web", "shop")
    raw["spec"]["template"]["spec"]["containers"] = [
        {
            "name": "web",
            "image": "app:1",
            "env": [
                {"name": "MODE", "value": SECRET},
                {"name": "LEVEL", "value": SECRET},
                {"name": "NODE", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}},
            ],
            "args": ["--port", "80", "--db-password", SECRET, f"--api-token={SECRET}"],
            "livenessProbe": {
                "httpGet": {
                    "path": "/",
                    "port": 80,
                    "httpHeaders": [{"name": "Authorization", "value": SECRET}, {"name": "X", "value": "1"}],
                }
            },
        },
        {"name": "side", "image": "side:1", "env": [{"name": "MODE", "value": SECRET}]},
    ]
    return reduced(raw)


def about(
    body: Any, obj: dict[str, Any] | None = None, target: dict[str, Any] = WEB, **kwargs: Any
) -> Effect:
    obj = obj or app()
    group = target["apiVersion"].rpartition("/")[0]
    key = f"{group}/{target['kind']}/{target['namespace'] or ''}/{target['name']}"
    found = check_incident(patch(body, target), objects={key: obj}, **kwargs)
    assert SECRET not in found.detail
    return found


FIRST = "/spec/template/spec/containers/0"


def merge(container: dict[str, Any]) -> dict[str, Any]:
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


@pytest.mark.parametrize(
    ("body", "names", "where"),
    [
        ([op("replace", f"{FIRST}/env", [{"name": "NEW", "value": "1"}])], "LEVEL and MODE", f"{FIRST}/env"),
        ([op("remove", f"{FIRST}/env")], "LEVEL and MODE", f"{FIRST}/env"),
        ([op("replace", FIRST, {"name": "web", "image": "app:2"})], "LEVEL and MODE", f"{FIRST}/env"),
        (merge({"name": "web", "env": None}), "LEVEL and MODE", f"{FIRST}/env"),
        (merge({"name": "web", "env": [{"$patch": "replace"}]}), "LEVEL and MODE", f"{FIRST}/env"),
        (
            [op("replace", f"{FIRST}/args", ["--port", "81"])],
            "--api-token and --db-password",
            f"{FIRST}/args",
        ),
        (merge({"name": "web", "args": ["--port", "81"]}), "--api-token and --db-password", f"{FIRST}/args"),
        (
            [op("replace", f"{FIRST}/livenessProbe/httpGet/httpHeaders", [])],
            "Authorization",
            f"{FIRST}/livenessProbe/httpGet/httpHeaders",
        ),
    ],
)
def test_the_same_for_every_place_with_hidden_values(body: Any, names: str, where: str) -> None:
    found = about(body)
    assert found.result == "fail"
    assert found.detail.startswith(f"the patch would drop {names} from {where}"), found.detail


@pytest.mark.parametrize(
    "body",
    [
        pytest.param([op("remove", f"{FIRST}/env/0")], id="one-variable-by-number"),
        pytest.param([op("remove", f"{FIRST}/env/0"), op("remove", f"{FIRST}/env/0")], id="two-by-number"),
        pytest.param(
            [
                op(
                    "replace",
                    f"{FIRST}/env/0",
                    {"name": "MODE", "valueFrom": {"fieldRef": {"fieldPath": "x"}}},
                )
            ],
            id="one-variable-from-elsewhere",
        ),
        pytest.param(
            merge({"name": "web", "env": [{"name": "MODE", "$patch": "delete"}]}), id="merge-delete"
        ),
        pytest.param(merge({"name": "web", "image": "app:2"}), id="another-field"),
        pytest.param([op("remove", f"{FIRST}/args/2"), op("remove", f"{FIRST}/args/2")], id="flag-and-value"),
        pytest.param([op("add", f"{FIRST}/args/0", "--new")], id="another-argument"),
        pytest.param([op("remove", "/spec/template/spec/containers/1")], id="a-whole-container"),
        pytest.param(
            [op("remove", "/spec/template/spec/containers/1"), op("replace", f"{FIRST}/image", "app:2")],
            id="a-whole-container-and-more",
        ),
        pytest.param([op("remove", f"{FIRST}/livenessProbe/httpGet/httpHeaders/0")], id="one-header"),
    ],
)
def test_a_single_entry_or_a_whole_container_is_the_models_decision(body: Any) -> None:
    found = about(body)
    assert "would drop" not in found.detail, found.detail
    assert found.result != "fail", found.detail


CONFIG = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "shop", "name": "settings"}


CONFIG_MAP = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {"name": "settings", "namespace": "shop"},
}


def test_the_keys_of_a_config_map() -> None:
    obj = reduced({**CONFIG_MAP, "data": {"mode": SECRET, "level": SECRET}})
    assert SECRET not in json.dumps(obj)
    for body in ([op("replace", "/data", {"mode": "fast"})], [op("remove", "/data")], {"data": None}):
        found = about(body, obj, CONFIG, evidence=["fast"])
        assert found.result == "fail"
        assert "from /data, and KubePulse hides the values" in found.detail
    for one in (
        [op("replace", "/data/mode", "fast")],
        {"data": {"mode": "fast"}},
        [op("remove", "/data/mode")],
    ):
        assert about(one, obj, CONFIG, evidence=["fast"]).result == "unknown"


def test_taking_one_hidden_key_out_of_a_config_map_is_a_change() -> None:
    """It used to read "the patch changes nothing": the list of hidden key names brought the key back."""
    obj = reduced({**CONFIG_MAP, "data": {"mode": SECRET, "level": SECRET}})
    assert about([op("remove", "/data/mode")], obj, CONFIG).result == "unknown"
    assert about({"data": {"mode": None}}, obj, CONFIG).result == "unknown"


def test_a_custom_resource_whose_lists_a_merge_replaces_whole() -> None:
    target = {"apiVersion": "acme.example/v1", "kind": "Probe", "namespace": "shop", "name": "p"}
    obj = {
        "apiVersion": "acme.example/v1",
        "kind": "Probe",
        "metadata": {"name": "p", "namespace": "shop", "annotations": {KEY: SECRET}},
        "spec": {"headers": [{"name": "Authorization", "value": SECRET}, {"name": "X", "value": "1"}]},
    }
    found = about({"spec": {"headers": [{"name": "X", "value": "2"}]}}, obj, target)
    assert found.result == "fail"
    assert "would drop Authorization from /spec/headers" in found.detail


def test_two_places_at_once_and_many_names() -> None:
    obj = app()
    obj["metadata"]["annotations"] = {f"vendor.example/k{n}": SECRET for n in range(8)}
    found = about([op("remove", ON_OBJECT), op("remove", f"{FIRST}/env")], obj)
    assert (
        "vendor.example/k4 and 3 more from /metadata/annotations (and more in 1 other place)" in found.detail
    )


def test_a_rollback_that_kubepulse_computed_is_not_a_guess() -> None:
    """A recorded change added the whole map: taking it away again restores what was there."""
    obj = app()
    obj["metadata"]["annotations"] = {KEY: SECRET}
    assert about([op("remove", ON_OBJECT)], obj).result == "fail"
    assert about([op("remove", ON_OBJECT)], obj, computed=True).result == "unknown"


def test_hidden_texts_are_the_values_a_question_does_not_show() -> None:
    raw = app()
    raw["metadata"]["annotations"] = {KEY: SECRET + "-a", RESTARTED_AT: ts(0)}
    found = hidden_texts([raw])
    assert {SECRET, f"{SECRET}-a", f"--api-token={SECRET}"} <= found
    assert ts(0) not in found
    assert "80" not in found
    assert hidden_texts([raw], frozenset({KEY})) == found - {f"{SECRET}-a"}


def test_no_input_is_changed() -> None:
    obj, body = app(), [op("remove", f"{FIRST}/env")]
    before = json.dumps([obj, body])
    about(body, obj)
    assert json.dumps([obj, body]) == before

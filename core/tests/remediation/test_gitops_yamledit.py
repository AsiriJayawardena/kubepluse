"""Pull-request mode: the patch applied to one document of a YAML file (api.md "Pull requests",
"Editing the file").

Edits keep comments, quoting, key order, indentation style and the other documents byte for byte;
the fallback rewrites one document and says so; a patch that does not apply is refused.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from kubepulse.remediation.gitops.jsonpatch import PatchError, apply, json_equal, primitives, strategic_ops
from kubepulse.remediation.gitops.yamledit import (
    Match,
    YamlEditError,
    apply_patch,
    find_documents,
    load_documents,
)

from remediationfixtures import CONTROL_PLANE_SELECTOR

BGP = {
    "apiVersion": "crd.projectcalico.org/v1",
    "kind": "BGPPeer",
    "name": "peer-with-route-reflectors",
    "namespace": None,
}
WEB = {"apiVersion": "apps/v1", "kind": "Deployment", "name": "web", "namespace": "shop"}

S1_FILE = """\
# Calico peering for the route reflectors (network team)
apiVersion: crd.projectcalico.org/v1
kind: BGPPeer
metadata:
  name: peer-with-route-reflectors   # do not rename: referenced by runbooks
spec:
  # Route reflectors are the control-plane nodes
  peerSelector: has(node-role.kubernetes.io/master)
  nodeSelector: all()
"""

MULTI = """\
---
# first document: a ConfigMap that must not change
apiVersion: v1
kind: ConfigMap
metadata:
  name: web-config
  namespace: shop
data:
  key: "value"   # quoted on purpose
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  labels: {}
spec:
  replicas: 3   # three for the PDB
  template:
    spec:
      # keep on linux
      nodeSelector:
        kubernetes.io/os: linux
      containers:
      - name: web   # main container
        image: "registry.example/web:1.2"
        resources:
          limits:
            cpu: 100m
      - name: sidecar
        image: busybox
---
# trailing document
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: shop
"""


def edit(text: str, target: dict[str, Any], ops: list[dict[str, Any]]) -> tuple[str, bool]:
    matches = find_documents(load_documents(text), target)
    assert len(matches) == 1
    result = apply_patch(text, matches[0], ops)
    return result.text, result.kept_formatting


def changed_lines(before: str, after: str) -> list[tuple[str, str]]:
    a, b = before.splitlines(), after.splitlines()
    assert len(a) == len(b)
    return [(x, y) for x, y in zip(a, b, strict=True) if x != y]


# ---------------------------------------------------------------- S1 and comments


def test_s1_selector_is_replaced_in_place_with_every_comment_kept() -> None:
    after, kept = edit(
        S1_FILE, BGP, [{"op": "replace", "path": "/spec/peerSelector", "value": CONTROL_PLANE_SELECTOR}]
    )
    assert kept
    assert changed_lines(S1_FILE, after) == [
        (
            "  peerSelector: has(node-role.kubernetes.io/master)",
            "  peerSelector: has(node-role.kubernetes.io/control-plane)",
        )
    ]
    assert yaml.safe_load(after)["spec"]["peerSelector"] == CONTROL_PLANE_SELECTOR


def test_other_documents_stay_byte_for_byte() -> None:
    ops = [{"op": "replace", "path": "/spec/replicas", "value": 4}]
    after, kept = edit(MULTI, WEB, ops)
    assert kept
    assert changed_lines(MULTI, after) == [
        ("  replicas: 3   # three for the PDB", "  replicas: 4   # three for the PDB")
    ]
    first, last = MULTI.split("---")[1], MULTI.split("---")[3]
    assert first in after
    assert last in after


def test_quoting_style_is_kept_for_replaced_strings() -> None:
    after, _ = edit(
        MULTI,
        WEB,
        [
            {
                "op": "replace",
                "path": "/spec/template/spec/containers/0/image",
                "value": "registry.example/web:1.3",
            }
        ],
    )
    assert '        image: "registry.example/web:1.3"' in after


def test_adds_removes_and_list_items_keep_kubectl_style_and_comments() -> None:
    ops = [
        {
            "op": "add",
            "path": "/spec/template/spec/tolerations",
            "value": [
                {"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"}
            ],
        },
        {
            "op": "add",
            "path": "/spec/template/spec/containers/-",
            "value": {"name": "exporter", "image": "exporter:1"},
        },
        {"op": "remove", "path": "/spec/template/spec/containers/1"},
        {"op": "add", "path": "/metadata/labels/app", "value": "web"},
        {"op": "add", "path": "/spec/template/spec/containers/0/resources/limits/memory", "value": "128Mi"},
    ]
    after, kept = edit(MULTI, WEB, ops)
    assert kept
    for comment in (
        "# first document",
        "# quoted on purpose",
        "# three for the PDB",
        "# keep on linux",
        "# main container",
        "# trailing document",
    ):
        assert comment in after
    assert (
        "      tolerations:\n      - key: node-role.kubernetes.io/control-plane\n        operator: Exists\n"
        in after
    )
    assert "      - name: exporter\n        image: exporter:1\n" in after
    assert "sidecar" not in after
    assert "  labels:\n    app: web\n" in after  # an empty flow map becomes a block
    assert "            cpu: 100m\n            memory: 128Mi\n" in after
    expected = apply(load_documents(MULTI)[1], ops)
    assert json_equal(load_documents(after)[1], expected)


def test_indented_sequences_are_detected_and_followed() -> None:
    text = (
        "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\nspec:\n  template:\n    spec:\n"
        "      containers:\n        - name: web\n          image: x\n"
    )
    after, kept = edit(
        text,
        {**WEB, "namespace": None},
        [
            {
                "op": "add",
                "path": "/spec/template/spec/tolerations",
                "value": [{"key": "k", "operator": "Exists"}],
            }
        ],
    )
    assert kept
    assert "      tolerations:\n        - key: k\n          operator: Exists\n" in after


def test_insert_before_an_item_and_remove_a_first_key_of_an_item() -> None:
    ops = [
        {
            "op": "add",
            "path": "/spec/template/spec/containers/0",
            "value": {"name": "init-like", "image": "i:1"},
        },
        {"op": "remove", "path": "/spec/template/spec/containers/1/resources"},
    ]
    after, kept = edit(MULTI, WEB, ops)
    assert kept
    containers = load_documents(after)[1]["spec"]["template"]["spec"]["containers"]
    assert [c["name"] for c in containers] == ["init-like", "web", "sidecar"]
    assert "resources" not in containers[1]


def test_removing_the_only_key_leaves_an_empty_map() -> None:
    after, _ = edit(
        MULTI, WEB, [{"op": "remove", "path": "/spec/template/spec/nodeSelector/kubernetes.io~1os"}]
    )
    assert load_documents(after)[1]["spec"]["template"]["spec"]["nodeSelector"] == {}
    assert "# keep on linux" in after


def test_flow_collections_keep_their_style() -> None:
    text = (
        "apiVersion: v1\nkind: Service\nmetadata:\n  name: web\n  labels: {app: web, tier: front}  # flow\n"
    )
    after, kept = edit(
        text,
        {"apiVersion": "v1", "kind": "Service", "name": "web"},
        [{"op": "add", "path": "/metadata/labels/team", "value": "a"}],
    )
    assert kept
    assert "  labels: {app: web, tier: front, team: a}  # flow\n" in after


def test_crlf_and_bom_are_kept() -> None:
    text = "\ufeff" + S1_FILE.replace("\n", "\r\n")
    after, kept = edit(
        text, BGP, [{"op": "replace", "path": "/spec/peerSelector", "value": CONTROL_PLANE_SELECTOR}]
    )
    assert kept
    assert after.startswith("\ufeff# Calico")
    assert "\r\n" in after
    assert "\n" not in after.replace("\r\n", "")


def test_anchors_fall_back_to_a_rewrite_of_that_document_only() -> None:
    first = "# keep me\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: a  # a comment\ndata:\n  x: '1'\n"
    text = (
        first
        + "---\n# other\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: b\n"
        + "  annotations: &d\n    x: '1'\ndata: *d\n"
    )
    after, kept = edit(
        text,
        {"apiVersion": "v1", "kind": "ConfigMap", "name": "b"},
        [{"op": "add", "path": "/metadata/labels", "value": {"a": "b"}}],
    )
    assert not kept
    assert after.startswith(first + "---\n")
    docs = load_documents(after)
    assert docs[1]["metadata"]["labels"] == {"a": "b"}
    assert docs[1]["data"] == {"x": "1"}


def test_list_documents_are_searched() -> None:
    text = (
        "apiVersion: v1\nkind: List\nitems:\n"
        "- apiVersion: v1\n  kind: Service\n  metadata:\n    name: other\n"
        "- apiVersion: v1\n  kind: Service\n  metadata:\n    name: web  # this one\n    namespace: shop\n"
    )
    [match] = find_documents(
        load_documents(text), {"apiVersion": "v1", "kind": "Service", "name": "web", "namespace": "shop"}
    )
    assert match == Match(0, ("items", "1"))
    result = apply_patch(text, match, [{"op": "add", "path": "/metadata/labels", "value": {"app": "web"}}])
    assert result.kept_formatting
    assert "# this one" in result.text
    assert load_documents(result.text)[0]["items"][1]["metadata"]["labels"] == {"app": "web"}


# ---------------------------------------------------------------- matching


def test_documents_match_on_kind_group_name_and_namespace() -> None:
    docs = load_documents(MULTI)
    assert find_documents(docs, WEB) == [Match(1)]  # no namespace in the file: Kustomize sets it
    assert find_documents(docs, {**WEB, "namespace": "other"}) == [Match(1)]
    assert find_documents(docs, {**WEB, "apiVersion": "extensions/v1beta1"}) == []
    assert (
        find_documents(docs, {"apiVersion": "v1", "kind": "Service", "name": "web", "namespace": "other"})
        == []
    )
    assert find_documents(
        docs, {"apiVersion": "v1", "kind": "Service", "name": "web", "namespace": "shop"}
    ) == [Match(2)]


# ---------------------------------------------------------------- refusals


def test_a_failed_test_op_or_a_missing_path_is_refused() -> None:
    match = Match(0)
    with pytest.raises(PatchError, match="test failed"):
        apply_patch(
            S1_FILE,
            match,
            [
                {"op": "test", "path": "/spec/peerSelector", "value": "x"},
                {"op": "replace", "path": "/spec/peerSelector", "value": "y"},
            ],
        )
    with pytest.raises(PatchError, match="does not exist"):
        apply_patch(S1_FILE, match, [{"op": "replace", "path": "/spec/asNumber", "value": 64512}])


def test_a_patch_that_changes_nothing_is_refused() -> None:
    with pytest.raises(YamlEditError, match="already has this change"):
        apply_patch(S1_FILE, Match(0), [{"op": "replace", "path": "/spec/nodeSelector", "value": "all()"}])


def test_invalid_yaml_is_refused() -> None:
    with pytest.raises(YamlEditError, match="not valid YAML"):
        load_documents("a: [1, 2\n")


# ---------------------------------------------------------------- JSON patch and strategic merge


def test_json_patch_semantics() -> None:
    doc = {"a": {"b": [1, 2]}, "c": True}
    assert apply(doc, [{"op": "add", "path": "/a/b/1", "value": 9}])["a"]["b"] == [1, 9, 2]
    assert apply(doc, [{"op": "move", "from": "/c", "path": "/a/d"}]) == {"a": {"b": [1, 2], "d": True}}
    assert apply(doc, [{"op": "copy", "from": "/a/b", "path": "/e"}])["e"] == [1, 2]
    with pytest.raises(PatchError):
        apply(doc, [{"op": "test", "path": "/c", "value": 1}])  # true is not 1 in JSON
    assert doc == {"a": {"b": [1, 2]}, "c": True}  # the input is never changed
    assert primitives(
        doc, [{"op": "move", "from": "/c", "path": "/d"}, {"op": "test", "path": "/d", "value": True}]
    ) == [
        {"op": "remove", "path": "/c"},
        {"op": "add", "path": "/d", "value": True},
    ]


def test_strategic_merge_maps_become_operations_and_object_lists_are_refused() -> None:
    doc = {"spec": {"template": {"spec": {"nodeSelector": {"a": "1", "b": "2"}}}}}
    ops = strategic_ops(
        doc, {"spec": {"template": {"spec": {"nodeSelector": {"a": None, "c": "3"}, "hostNetwork": False}}}}
    )
    assert ops == [
        {"op": "remove", "path": "/spec/template/spec/nodeSelector/a"},
        {"op": "add", "path": "/spec/template/spec/nodeSelector/c", "value": "3"},
        {"op": "add", "path": "/spec/template/spec/hostNetwork", "value": False},
    ]
    with pytest.raises(PatchError, match="merge keys"):
        strategic_ops(doc, {"spec": {"template": {"spec": {"containers": [{"name": "x"}]}}}})
    with pytest.raises(PatchError, match="directive"):
        strategic_ops(doc, {"spec": {"$patch": "replace"}})
    assert strategic_ops(doc, {"spec": {"template": {"spec": {"nodeSelector": {"a": "1"}}}}}) == []

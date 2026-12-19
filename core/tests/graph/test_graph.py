"""Context graph: edges, label index, adapters, Calico de-dup, copy-on-write node view, paths, diff."""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.graph.adapters import NameSelection, adapter_for
from kubepulse.graph.graph import ContextGraph
from kubepulse.graph.model import NodeState, NodeView
from kubepulse.graph.paths import PathError, get_path, parse_path, resolve
from kubepulse.graph.selectors import Taint
from kubepulse.snapshot.diff import diff_snapshots, json_patch

from conftest import CONTROL_PLANE, MASTER, bgppeer, cp_node, k8s_node, snapshot_of, workload


def graph_of(objects: list[dict[str, Any]]) -> ContextGraph:
    return ContextGraph(snapshot_of(objects))


# ======================================================================= edges


class TestEdges:
    def test_selects_edges_for_bgppeer(self) -> None:
        g = graph_of([cp_node(), k8s_node("w-1"), bgppeer("rr", f"has({MASTER})")])
        edges = {(e.field, e.node) for e in g.selects()}
        assert edges == {
            ("spec.nodeSelector", "cp-1"),
            ("spec.nodeSelector", "w-1"),
            ("spec.peerSelector", "cp-1"),
        }

    def test_bgppeer_node_field_and_missing_peer_selector(self) -> None:
        peer = {
            "apiVersion": "crd.projectcalico.org/v1",
            "kind": "BGPPeer",
            "metadata": {"name": "tor"},
            "spec": {"node": "w-1", "peerIP": "10.0.0.1", "asNumber": 64512},
        }
        g = graph_of([cp_node(), k8s_node("w-1"), peer])
        assert [(b.field.field, b.selection) for b in g.bindings] == [("spec.node", NameSelection("w-1"))]
        assert [e.node for e in g.selects()] == ["w-1"]

    def test_ippool_default_node_selector_is_all(self) -> None:
        pool = {
            "apiVersion": "crd.projectcalico.org/v1",
            "kind": "IPPool",
            "metadata": {"name": "p"},
            "spec": {},
        }
        g = graph_of([cp_node(), k8s_node("w-1"), pool])
        assert sorted(e.node for e in g.selects()) == ["cp-1", "w-1"]

    def test_schedulable_on_includes_taints_and_daemonset_defaults(self) -> None:
        nodes = [
            cp_node(),
            k8s_node("w-1", taints=[{"key": "node.kubernetes.io/unschedulable", "effect": "NoSchedule"}]),
            k8s_node("w-2", taints=[{"key": "x", "effect": "PreferNoSchedule"}]),
        ]
        g = graph_of([*nodes, workload("DaemonSet", "ds", {}), workload("Deployment", "dep", {})])
        by_name = {w.ref.name: w for w in g.workloads}
        assert g.schedulable_on(by_name["ds"]) == ("w-1", "w-2")
        assert g.schedulable_on(by_name["dep"]) == ("w-2",)

    def test_schedulable_on_combines_selector_affinity_and_taints(self) -> None:
        spec = {
            "nodeSelector": {"zone": "a"},
            "tolerations": [{"key": MASTER, "operator": "Exists"}],
            "affinity": {
                "nodeAffinity": {
                    "requiredDuringSchedulingIgnoredDuringExecution": {
                        "nodeSelectorTerms": [
                            {"matchExpressions": [{"key": CONTROL_PLANE, "operator": "Exists"}]}
                        ]
                    }
                }
            },
        }
        cp_a = cp_node("cp-a")
        cp_a["metadata"]["labels"]["zone"] = "a"
        g = graph_of(
            [cp_a, cp_node("cp-b"), k8s_node("w-a", {"zone": "a"}), workload("Deployment", "d", spec)]
        )
        assert g.schedulable_on(g.workloads[0]) == ("cp-a",)

    def test_owns_runs_on_backs(self) -> None:
        objects = [
            k8s_node("w-1"),
            workload("Deployment", "web", {}),
            workload("ReplicaSet", "web-1", {}, owner=("apps/v1", "Deployment", "web")),
            workload("Pod", "web-1-a", {"nodeName": "w-1"}, owner=("apps/v1", "ReplicaSet", "web-1")),
            workload("Pod", "mirror", {"nodeName": "w-1"}, owner=("v1", "Node", "w-1")),
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "web", "namespace": "default"},
                "spec": {"selector": {"app": "web"}},
            },
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "ext", "namespace": "default"},
                "spec": {},
            },
        ]
        objects[3]["metadata"]["labels"] = {"app": "web"}
        g = graph_of(objects)
        assert ("apps/Deployment/default/web", "apps/ReplicaSet/default/web-1") in g.owns
        assert ("apps/ReplicaSet/default/web-1", "/Pod/default/web-1-a") in g.owns
        assert ("/Node//w-1", "/Pod/default/mirror") in g.owns
        assert g.runs_on == {"/Pod/default/mirror": "w-1", "/Pod/default/web-1-a": "w-1"}
        assert g.backs == [("/Service/default/web", "/Pod/default/web-1-a")]
        assert g.controller_chain("/Pod/default/web-1-a") == [
            "apps/ReplicaSet/default/web-1",
            "apps/Deployment/default/web",
        ]
        roots = {w.ref.name: w.root for w in g.workloads}
        assert roots == {"web": True, "web-1": False, "web-1-a": False, "mirror": False}

    def test_label_index(self) -> None:
        objects = [
            cp_node(),
            bgppeer("rr", f"has({MASTER}) || zone == 'a'"),
            workload("DaemonSet", "ds", {"nodeSelector": {MASTER: ""}}),
        ]
        g = graph_of(objects)
        assert sorted((b.ref.name, b.field.field) for b in g.label_index[MASTER]) == [
            ("ds", "spec.template.spec.nodeSelector"),
            ("rr", "spec.peerSelector"),
        ]
        assert [b.ref.name for b in g.label_index["zone"]] == ["rr"]
        assert "kubernetes.io/hostname" not in g.label_index

    def test_calico_dedup_keeps_crd_object(self) -> None:
        g = graph_of([bgppeer("rr", "all()", group="projectcalico.org/v3"), bgppeer("rr", "all()")])
        assert [b.ref.api_version for b in g.bindings if b.field.field == "spec.peerSelector"] == [
            "crd.projectcalico.org/v1"
        ]
        assert [r.api_version for r in g.calico_duplicates] == ["projectcalico.org/v3"]

    def test_adapter_registry(self) -> None:
        for group in ("crd.projectcalico.org", "projectcalico.org"):
            assert adapter_for(group, "BGPPeer").criticality == "network-control-plane"  # type: ignore[union-attr]
            assert adapter_for(group, "IPPool").criticality == "network-control-plane"  # type: ignore[union-attr]
        assert adapter_for("apps", "DaemonSet").pod_spec_path == "spec.template.spec"  # type: ignore[union-attr]
        assert adapter_for("example.com", "Thing") is None

    def test_invalid_taint_and_tolerations_are_errors(self) -> None:
        node = k8s_node("w-1", taints=[{"key": "x", "effect": "Sometimes"}])
        bad = workload("Deployment", "d", {"tolerations": [{"key": 1}]})
        g = graph_of([node, bad])
        assert sorted((e.error, e.field) for e in g.sorted_errors()) == [
            ("unparsed_selector", "spec.taints"),
            ("unparsed_selector", "spec.template.spec.tolerations"),
        ]


# ======================================================================= copy-on-write node view


class TestNodeView:
    def test_without_label_is_copy_on_write(self) -> None:
        base = NodeView.of([NodeState.from_object(cp_node()), NodeState.from_object(k8s_node("w-1"))])
        after = base.without_label(MASTER, ["cp-1"])
        assert MASTER in base.get("cp-1").labels  # type: ignore[union-attr]
        assert MASTER not in after.get("cp-1").labels  # type: ignore[union-attr]
        assert after.changed == frozenset({"cp-1"})
        assert after.get("w-1") is base.get("w-1")  # unchanged nodes are shared

    def test_with_taint_and_back(self) -> None:
        base = NodeView.of([NodeState.from_object(k8s_node("w-1"))])
        taint = Taint(CONTROL_PLANE, "NoSchedule")
        tainted = base.with_taint(taint, ["w-1", "missing"])
        assert tainted.get("w-1").taints == (taint,)  # type: ignore[union-attr]
        assert base.get("w-1").taints == ()  # type: ignore[union-attr]
        relabelled = tainted.with_label("x", "1", ["w-1"]).without_label("x", ["w-1"])
        assert relabelled.changed == frozenset({"w-1"})
        assert base.without_label("nope", ["w-1"]).changed == frozenset()

    def test_with_taint_replaces_same_key_and_effect(self) -> None:
        node = NodeState.from_object(
            k8s_node("w-1", taints=[{"key": "k", "value": "a", "effect": "NoSchedule"}])
        )
        assert node.with_taint(Taint("k", "NoSchedule", "b")).taints == (Taint("k", "NoSchedule", "b"),)


# ======================================================================= paths


class TestPaths:
    def test_parse(self) -> None:
        assert parse_path("spec.containers[].image") == (
            ("key", "spec"),
            ("key", "containers"),
            ("list", ""),
            ("key", "image"),
        )
        assert parse_path('metadata.annotations["a.b/c"]') == (
            ("key", "metadata"),
            ("key", "annotations"),
            ("key", "a.b/c"),
        )
        assert parse_path("metadata.annotations.['x']")[-1] == ("key", "x")

    @pytest.mark.parametrize("path", ["", ".a", "a.", "a..b", "[]", "a.[]", 'a["b', "a b"])
    def test_invalid(self, path: str) -> None:
        with pytest.raises(PathError):
            parse_path(path)

    def test_resolve_present_absent_and_lists(self) -> None:
        obj = {"spec": {"containers": [{"image": "a"}, {"name": "b"}], "empty": []}}
        slots = resolve(obj, "spec.containers[].image")
        assert [(s.path, s.present, s.value) for s in slots] == [
            ("spec.containers[0].image", True, "a"),
            ("spec.containers[1].image", False, None),
        ]
        assert resolve(obj, "spec.empty[].x") == []
        assert resolve(obj, "spec.missing[].x") == []
        assert [(s.path, s.present) for s in resolve(obj, "spec.strategy.type")] == [
            ("spec.strategy.type", False)
        ]
        assert resolve({"spec": "scalar"}, "spec.x") == []
        assert get_path(obj, "spec.containers") == obj["spec"]["containers"]
        assert resolve({"a": {"b.c": 1}}, 'a["b.c"]')[0].path == 'a["b.c"]'


# ======================================================================= diff


class TestDiff:
    def test_json_patch(self) -> None:
        old = {"a": 1, "b": {"c": [1, 2]}, "d/e": "x", "gone": True}
        new = {"a": 1, "b": {"c": [1, 3]}, "d/e": "y", "new": None}
        assert json_patch(old, new) == [
            {"op": "replace", "path": "/b/c", "value": [1, 3]},
            {"op": "replace", "path": "/d~1e", "value": "y"},
            {"op": "remove", "path": "/gone"},
            {"op": "add", "path": "/new", "value": None},
        ]
        assert json_patch(1, True) == [{"op": "replace", "path": "", "value": True}]

    def test_diff_snapshots(self) -> None:
        before_cp = cp_node()
        before_cp["metadata"]["resourceVersion"] = "1"
        before_cp["status"] = {"conditions": [{"type": "Ready", "lastHeartbeatTime": "t1"}]}
        after_cp = cp_node()
        del after_cp["metadata"]["labels"][MASTER]
        after_cp["metadata"]["resourceVersion"] = "2"
        after_cp["status"] = {"conditions": [{"type": "Ready", "lastHeartbeatTime": "t2"}]}
        a = snapshot_of([before_cp, k8s_node("gone")])
        b = snapshot_of([after_cp, k8s_node("new")])
        doc = diff_snapshots(a, b)
        assert doc["from"] == a.id
        assert doc["to"] == b.id
        assert doc["added"] == ["/Node//new"]
        assert doc["removed"] == ["/Node//gone"]
        assert doc["changed"] == [
            {
                "key": "/Node//cp-1",
                "patch": [{"op": "remove", "path": "/metadata/labels/node-role.kubernetes.io~1master"}],
            }
        ]
        with_status = diff_snapshots(a, b, include_status=True)
        assert len(with_status["changed"][0]["patch"]) == 2

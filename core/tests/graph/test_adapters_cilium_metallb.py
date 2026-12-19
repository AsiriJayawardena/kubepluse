"""Cilium and MetalLB adapters: fields, empty-selector semantics, label removal and severity.

Facts: `kb/addons/README.md` "Adapter facts" (Cilium v1.19.0, BGPPeeringPolicy v1.18.0, MetalLB
v0.16.2) plus the upstream files cited in `kubepulse/graph/adapters.py`.
"""

from __future__ import annotations

from typing import Any

import pytest

from kubepulse.graph.adapters import adapter_for
from kubepulse.graph.graph import ContextGraph
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.analyzer import AnalysisResult, analyze

from conftest import CONTROL_PLANE, MASTER, cp_node, k8s_node, make_entry, snapshot_of

T = "2026-12-12T00:00:00Z"
HOSTNAME = "kubernetes.io/hostname"
WORKERS = [k8s_node("worker-1"), k8s_node("worker-2")]
ON_MASTER: dict[str, Any] = {"matchLabels": {MASTER: ""}}
ON_CONTROL_PLANE: dict[str, Any] = {"matchLabels": {CONTROL_PLANE: ""}}


def cilium(kind: str, name: str, spec: dict[str, Any], version: str = "v2") -> dict[str, Any]:
    return {"apiVersion": f"cilium.io/{version}", "kind": kind, "metadata": {"name": name}, "spec": spec}


def cnp(name: str, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "cilium.io/v2",
        "kind": "CiliumNetworkPolicy",
        "metadata": {"name": name, "namespace": "default"},
        **body,
    }


def ccnp(name: str, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "cilium.io/v2",
        "kind": "CiliumClusterwideNetworkPolicy",
        "metadata": {"name": name},
        **body,
    }


def metallb(kind: str, name: str, spec: dict[str, Any], version: str = "v1beta1") -> dict[str, Any]:
    return {
        "apiVersion": f"metallb.io/{version}",
        "kind": kind,
        "metadata": {"name": name, "namespace": "metallb-system"},
        "spec": spec,
    }


def peering_policy(node_selector: dict[str, Any] | None) -> dict[str, Any]:
    spec: dict[str, Any] = {"virtualRouters": [{"localASN": 64512, "neighbors": []}]}
    if node_selector is not None:
        spec["nodeSelector"] = node_selector
    return cilium("CiliumBGPPeeringPolicy", "rr", spec, version="v2alpha1")


def label_entry(severity: str = "high", **params: Any) -> KBEntry:
    base = {"label_key": MASTER, "nodes_losing_label": CONTROL_PLANE, "replacement_label_key": CONTROL_PLANE}
    return make_entry(
        "k8s-1.24-test-master-label", "selector_depends_on_label", {**base, **params}, severity=severity
    )


def run(objects: list[dict[str, Any]], *entries: KBEntry) -> AnalysisResult:
    return analyze(snapshot_of(objects), list(entries or (label_entry(),)), target="1.24", generated_at=T)


def findings(objects: list[dict[str, Any]], *entries: KBEntry) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = run(objects, *entries).to_dict()["findings"]
    return out


def errors(objects: list[dict[str, Any]]) -> list[tuple[str, str, str | None]]:
    return [(e["error"], e["object"]["kind"], e.get("field")) for e in run(objects).to_dict()["errors"]]


def selected(objects: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Field -> selected nodes, for every binding in the graph."""
    graph = ContextGraph(snapshot_of(objects))
    out: dict[str, list[str]] = {}
    for binding in graph.bindings:
        out[binding.field.field] = list(graph.selected_nodes(binding))
    return out


ALL = ["cp-1", "worker-1", "worker-2"]


# ======================================================================= registry


@pytest.mark.parametrize(
    ("group", "kind", "criticality"),
    [
        ("cilium.io", "CiliumBGPPeeringPolicy", "network-control-plane"),
        ("cilium.io", "CiliumBGPClusterConfig", "network-control-plane"),
        ("cilium.io", "CiliumEgressGatewayPolicy", "network"),
        ("cilium.io", "CiliumL2AnnouncementPolicy", "network"),
        ("cilium.io", "CiliumClusterwideNetworkPolicy", "network"),
        ("cilium.io", "CiliumNetworkPolicy", "network"),
        ("metallb.io", "L2Advertisement", "network"),
        ("metallb.io", "BGPAdvertisement", "network"),
        ("metallb.io", "BGPPeer", "network-control-plane"),
    ],
)
def test_registry(group: str, kind: str, criticality: str) -> None:
    adapter = adapter_for(group, kind)
    assert adapter is not None
    assert adapter.criticality == criticality
    assert adapter.groups == (group,)


@pytest.mark.parametrize(
    ("group", "kind"),
    [
        ("cilium.io", "CiliumLoadBalancerIPPool"),  # selects Services
        ("cilium.io", "CiliumBGPAdvertisement"),  # selects advertised objects
        ("cilium.io", "CiliumBGPNodeConfigOverride"),  # by name, no selector
        ("projectcalico.org", "L2Advertisement"),
        ("metallb.io", "IPAddressPool"),
    ],
)
def test_no_adapter_for_non_node_selecting_kinds(group: str, kind: str) -> None:
    assert adapter_for(group, kind) is None


def test_calico_and_metallb_bgppeer_do_not_collide() -> None:
    calico = adapter_for("crd.projectcalico.org", "BGPPeer")
    metal = adapter_for("metallb.io", "BGPPeer")
    assert calico is not None
    assert metal is not None
    assert calico.name != metal.name


# ======================================================================= CiliumBGPPeeringPolicy


class TestCiliumBGPPeeringPolicy:
    @pytest.mark.parametrize("node_selector", [None, {}])
    def test_nil_or_empty_selects_all_nodes(self, node_selector: dict[str, Any] | None) -> None:
        assert selected([cp_node(), *WORKERS, peering_policy(node_selector)]) == {"spec.nodeSelector": ALL}

    def test_field_and_language(self) -> None:
        graph = ContextGraph(snapshot_of([cp_node(), peering_policy(ON_MASTER)]))
        [binding] = graph.bindings
        assert binding.field.field == "spec.nodeSelector"
        assert binding.field.language == "kubernetes-label-selector"
        assert binding.field.text == f"{MASTER}="
        assert graph.label_index[MASTER] == (binding,)

    def test_selection_empties_is_critical(self) -> None:
        [f] = findings([cp_node(), *WORKERS, peering_policy(ON_MASTER)])
        assert f["object"]["kind"] == "CiliumBGPPeeringPolicy"
        assert f["object"]["apiVersion"] == "cilium.io/v2alpha1"
        assert f["severity"] == "critical"
        assert f["evidence"]["before"] == ["cp-1"]
        assert f["evidence"]["after"] == []
        assert f["evidence"]["criticality"] == "network-control-plane"
        assert f["evidence"]["selector_language"] == "kubernetes-label-selector"

    def test_selection_shrinks_is_one_level_lower(self) -> None:
        entry = label_entry(nodes_losing_label=f"{HOSTNAME}=cp-1")
        objects = [cp_node("cp-1"), cp_node("cp-2"), *WORKERS, peering_policy(ON_MASTER)]
        [f] = findings(objects, entry)
        assert f["evidence"]["before"] == ["cp-1", "cp-2"]
        assert f["evidence"]["after"] == ["cp-2"]
        assert f["severity"] == "medium"

    def test_selection_grows_is_info(self) -> None:
        workers_only = {"matchExpressions": [{"key": MASTER, "operator": "DoesNotExist"}]}
        [f] = findings([cp_node(), *WORKERS, peering_policy(workers_only)])
        assert f["evidence"]["nodes_gained"] == ["cp-1"]
        assert f["severity"] == "info"

    def test_new_label_selector_no_finding(self) -> None:
        assert findings([cp_node(), *WORKERS, peering_policy(ON_CONTROL_PLANE)]) == []

    def test_service_selector_is_not_a_node_selector(self) -> None:
        policy = peering_policy(ON_CONTROL_PLANE)
        policy["spec"]["virtualRouters"][0]["serviceSelector"] = ON_MASTER
        assert selected([cp_node(), policy]) == {"spec.nodeSelector": ["cp-1"]}
        assert findings([cp_node(), *WORKERS, policy]) == []

    def test_invalid_selector_is_an_error(self) -> None:
        bad = {"matchExpressions": [{"key": MASTER, "operator": "Gt", "values": ["1"]}]}
        assert errors([cp_node(), peering_policy(bad)]) == [
            ("unparsed_selector", "CiliumBGPPeeringPolicy", "spec.nodeSelector")
        ]


# ======================================================================= CiliumBGPClusterConfig


class TestCiliumBGPClusterConfig:
    @pytest.mark.parametrize("spec", [{}, {"nodeSelector": None}, {"nodeSelector": {}}])
    def test_nil_or_empty_selects_all_nodes(self, spec: dict[str, Any]) -> None:
        config = cilium("CiliumBGPClusterConfig", "bgp", {**spec, "bgpInstances": []})
        assert selected([cp_node(), *WORKERS, config]) == {"spec.nodeSelector": ALL}

    def test_selection_empties_is_critical(self) -> None:
        config = cilium("CiliumBGPClusterConfig", "bgp", {"nodeSelector": ON_MASTER, "bgpInstances": []})
        [f] = findings([cp_node(), *WORKERS, config])
        assert (f["field"], f["severity"]) == ("spec.nodeSelector", "critical")


# ======================================================================= CiliumEgressGatewayPolicy


def egress(spec: dict[str, Any]) -> dict[str, Any]:
    base: dict[str, Any] = {
        "selectors": [{"podSelector": {"matchLabels": {"app": "x"}}}],
        "destinationCIDRs": ["0.0.0.0/0"],
    }
    return cilium("CiliumEgressGatewayPolicy", "egress", {**base, **spec})


class TestCiliumEgressGatewayPolicy:
    def test_gateway_node_selector(self) -> None:
        policy = egress({"egressGateway": {"nodeSelector": ON_MASTER}})
        assert selected([cp_node(), *WORKERS, policy]) == {"spec.egressGateway.nodeSelector": ["cp-1"]}
        [f] = findings([cp_node(), *WORKERS, policy])
        # A policy, not control-plane connectivity: the entry's severity, never raised to critical.
        assert (f["field"], f["severity"]) == ("spec.egressGateway.nodeSelector", "high")
        assert f["evidence"]["criticality"] == "network"

    def test_egress_gateways_override_egress_gateway(self) -> None:
        policy = egress(
            {
                "egressGateway": {"nodeSelector": ON_MASTER},
                "egressGateways": [{"nodeSelector": ON_CONTROL_PLANE}, {"nodeSelector": ON_MASTER}],
            }
        )
        assert selected([cp_node(), *WORKERS, policy]) == {
            "spec.egressGateways[0].nodeSelector": ["cp-1"],
            "spec.egressGateways[1].nodeSelector": ["cp-1"],
        }
        assert [f["field"] for f in findings([cp_node(), *WORKERS, policy])] == [
            "spec.egressGateways[1].nodeSelector"
        ]

    def test_gateway_selector_follows_standard_semantics(self) -> None:
        # "This field follows standard label selector semantics": {} selects every node.
        policy = egress({"egressGateway": {"nodeSelector": {}}})
        assert selected([cp_node(), *WORKERS, policy]) == {"spec.egressGateway.nodeSelector": ALL}

    def test_source_node_selector(self) -> None:
        policy = egress({"egressGateway": {"nodeSelector": {"matchLabels": {HOSTNAME: "worker-1"}}}})
        policy["spec"]["selectors"] = [
            {"podSelector": {}, "nodeSelector": ON_MASTER},
            {"podSelector": {"matchLabels": {"app": "y"}}},
        ]
        assert selected([cp_node(), *WORKERS, policy]) == {
            "spec.egressGateway.nodeSelector": ["worker-1"],
            "spec.selectors[0].nodeSelector": ["cp-1"],
        }
        [f] = findings([cp_node(), *WORKERS, policy])
        assert f["field"] == "spec.selectors[0].nodeSelector"


# ======================================================================= CiliumL2AnnouncementPolicy


class TestCiliumL2AnnouncementPolicy:
    def test_nil_node_selector_selects_all_nodes(self) -> None:
        policy = cilium("CiliumL2AnnouncementPolicy", "l2", {"loadBalancerIPs": True}, version="v2alpha1")
        assert selected([cp_node(), *WORKERS, policy]) == {"spec.nodeSelector": ALL}

    def test_docs_example_does_not_exist_grows(self) -> None:
        # The Cilium docs example: control-plane DoesNotExist. Not the master key: no finding.
        no_cp = {"matchExpressions": [{"key": CONTROL_PLANE, "operator": "DoesNotExist"}]}
        policy = cilium("CiliumL2AnnouncementPolicy", "l2", {"nodeSelector": no_cp}, version="v2alpha1")
        assert selected([cp_node(), *WORKERS, policy]) == {"spec.nodeSelector": ["worker-1", "worker-2"]}
        assert findings([cp_node(), *WORKERS, policy]) == []

    def test_selection_empties_is_entry_severity(self) -> None:
        policy = cilium(
            "CiliumL2AnnouncementPolicy",
            "l2",
            {"nodeSelector": ON_MASTER, "serviceSelector": ON_MASTER},
            version="v2alpha1",
        )
        [f] = findings([cp_node(), *WORKERS, policy])
        assert (f["field"], f["severity"]) == ("spec.nodeSelector", "high")


# ======================================================================= Cilium network policies


class TestCiliumClusterwideNetworkPolicy:
    def test_spec_and_specs_node_selectors(self) -> None:
        policy = ccnp(
            "host",
            {
                "spec": {"nodeSelector": ON_MASTER, "ingress": []},
                "specs": [
                    {"endpointSelector": ON_MASTER},  # selects endpoints, not nodes
                    {"nodeSelector": {"matchLabels": {f"any:{MASTER}": ""}}},
                ],
            },
        )
        assert selected([cp_node(), *WORKERS, policy]) == {
            "spec.nodeSelector": ["cp-1"],
            "specs[1].nodeSelector": ["cp-1"],
        }
        out = findings([cp_node(), *WORKERS, policy])
        assert [(f["field"], f["severity"]) for f in out] == [
            ("spec.nodeSelector", "high"),
            ("specs[1].nodeSelector", "high"),
        ]
        assert out[0]["evidence"]["selector_language"] == "cilium-endpoint-selector"

    def test_endpoint_policy_has_no_node_binding(self) -> None:
        policy = ccnp("pods", {"spec": {"endpointSelector": ON_MASTER}})
        assert selected([cp_node(), policy]) == {}
        assert errors([cp_node(), policy]) == []

    def test_empty_node_selector_selects_all_nodes(self) -> None:
        policy = ccnp("all-hosts", {"spec": {"nodeSelector": {}}})
        assert selected([cp_node(), *WORKERS, policy]) == {"spec.nodeSelector": ALL}

    def test_unverified_source_prefix_is_an_error(self) -> None:
        policy = ccnp("host", {"spec": {"nodeSelector": {"matchLabels": {f"k8s:{MASTER}": ""}}}})
        assert errors([cp_node(), policy]) == [
            ("unparsed_selector", "CiliumClusterwideNetworkPolicy", "spec.nodeSelector")
        ]


class TestCiliumNetworkPolicy:
    def test_node_selector_is_rejected_by_cilium(self) -> None:
        policy = cnp("bad", {"spec": {"nodeSelector": ON_MASTER}, "specs": [{"nodeSelector": ON_MASTER}]})
        assert findings([cp_node(), *WORKERS, policy]) == []
        assert errors([cp_node(), policy]) == [
            ("unparsed_selector", "CiliumNetworkPolicy", "spec.nodeSelector"),
            ("unparsed_selector", "CiliumNetworkPolicy", "specs[0].nodeSelector"),
        ]
        detail = run([cp_node(), policy]).to_dict()["errors"][0]["detail"]
        assert "rule cannot have NodeSelector" in detail

    def test_endpoint_policy_is_silent(self) -> None:
        policy = cnp("ok", {"spec": {"endpointSelector": ON_MASTER}})
        assert errors([cp_node(), policy]) == []
        assert findings([cp_node(), *WORKERS, policy]) == []


# ======================================================================= Cilium service selectors


class TestCiliumServiceSelectors:
    def test_lb_ipam_pool_service_selector_gives_no_node_finding(self) -> None:
        pool = cilium(
            "CiliumLoadBalancerIPPool",
            "pool",
            {
                "blocks": [{"cidr": "10.0.10.0/24"}],
                "serviceSelector": {"matchLabels": {"io.kubernetes.service.namespace": "kube-system"}},
            },
        )
        on_master = cilium("CiliumLoadBalancerIPPool", "pool2", {"serviceSelector": ON_MASTER})
        assert findings([cp_node(), *WORKERS, pool, on_master]) == []
        assert errors([cp_node(), pool, on_master]) == []

    def test_bgp_advertisement_selector_gives_no_node_finding(self) -> None:
        advert = cilium(
            "CiliumBGPAdvertisement",
            "ads",
            {"advertisements": [{"advertisementType": "Service", "selector": ON_MASTER}]},
        )
        assert findings([cp_node(), *WORKERS, advert]) == []
        assert errors([cp_node(), advert]) == []


# ======================================================================= MetalLB


METALLB_KINDS = [
    ("L2Advertisement", "v1beta1", "high"),
    ("BGPAdvertisement", "v1beta1", "high"),
    ("BGPPeer", "v1beta2", "critical"),
    ("BGPPeer", "v1beta1", "critical"),
]


class TestMetalLB:
    @pytest.mark.parametrize(("kind", "version", "_severity"), METALLB_KINDS)
    @pytest.mark.parametrize("spec", [{}, {"nodeSelectors": []}, {"nodeSelectors": None}])
    def test_absent_or_empty_selects_all_nodes(
        self, kind: str, version: str, _severity: str, spec: dict[str, Any]
    ) -> None:
        obj = metallb(kind, "x", spec, version)
        assert selected([cp_node(), *WORKERS, obj]) == {"spec.nodeSelectors": ALL}

    @pytest.mark.parametrize(("kind", "version", "severity"), METALLB_KINDS)
    def test_selection_empties(self, kind: str, version: str, severity: str) -> None:
        obj = metallb(kind, "x", {"nodeSelectors": [ON_MASTER]}, version)
        [f] = findings([cp_node(), *WORKERS, obj])
        assert f["object"]["apiVersion"] == f"metallb.io/{version}"
        assert f["field"] == "spec.nodeSelectors"
        assert f["evidence"]["selector_language"] == "kubernetes-label-selector-list"
        assert f["evidence"]["before"] == ["cp-1"]
        assert f["evidence"]["after"] == []
        assert f["severity"] == severity

    @pytest.mark.parametrize(("kind", "version", "_severity"), METALLB_KINDS)
    def test_old_or_new_label_no_finding(self, kind: str, version: str, _severity: str) -> None:
        # Regression must-pass: OR across entries keeps the node after the rename.
        obj = metallb(kind, "x", {"nodeSelectors": [ON_MASTER, ON_CONTROL_PLANE]}, version)
        assert findings([cp_node(), *WORKERS, obj]) == []

    def test_and_within_an_entry(self) -> None:
        entry = {
            "matchLabels": {HOSTNAME: "cp-1"},
            "matchExpressions": [{"key": MASTER, "operator": "Exists"}],
        }
        obj = metallb("BGPPeer", "x", {"nodeSelectors": [entry]}, "v1beta2")
        [f] = findings([cp_node(), *WORKERS, obj])
        assert f["evidence"]["after"] == []

    def test_selection_shrinks_is_one_level_lower(self) -> None:
        obj = metallb(
            "BGPPeer",
            "x",
            {"nodeSelectors": [ON_MASTER, {"matchLabels": {HOSTNAME: "cp-2"}}]},
            "v1beta2",
        )
        [f] = findings([cp_node("cp-1"), cp_node("cp-2"), *WORKERS, obj])
        assert f["evidence"]["before"] == ["cp-1", "cp-2"]
        assert f["evidence"]["after"] == ["cp-2"]
        assert f["severity"] == "medium"

    def test_advertisement_and_peer_selectors_are_separate(self) -> None:
        advert = metallb("BGPAdvertisement", "adv", {"nodeSelectors": [ON_CONTROL_PLANE]})
        peer = metallb("BGPPeer", "peer", {"nodeSelectors": [ON_MASTER]}, "v1beta2")
        out = findings([cp_node(), *WORKERS, advert, peer])
        assert [(f["object"]["kind"], f["severity"]) for f in out] == [("BGPPeer", "critical")]

    def test_other_selectors_are_not_node_selectors(self) -> None:
        l2 = metallb(
            "L2Advertisement",
            "l2",
            {
                "ipAddressPoolSelectors": [ON_MASTER],
                "serviceSelectors": [ON_MASTER],
                "preferredNodeSelectors": [{"weight": 50, "preference": ON_MASTER}],
            },
        )
        assert selected([cp_node(), *WORKERS, l2]) == {"spec.nodeSelectors": ALL}
        assert findings([cp_node(), *WORKERS, l2]) == []

    @pytest.mark.parametrize(
        "node_selectors",
        [ON_MASTER, "zone=a", [{"matchExpressions": [{"key": MASTER, "operator": "Gt", "values": ["1"]}]}]],
    )
    def test_invalid_node_selectors_are_errors(self, node_selectors: Any) -> None:
        obj = metallb("BGPPeer", "x", {"nodeSelectors": node_selectors}, "v1beta2")
        assert errors([cp_node(), obj]) == [("unparsed_selector", "BGPPeer", "spec.nodeSelectors")]

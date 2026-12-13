"""Adapter registry: which fields of which kinds select nodes, in which selector language, how critical.

Each adapter declares its API groups (served and stored), kind, criticality and an extractor that
returns `FieldSelection`s (field path, parsed selector). A field that cannot be parsed yields a
`SelectorError`, which the graph records as an `unparsed_selector` error.

- Calico BGPPeer (network-control-plane): `spec.nodeSelector` (absent: `spec.node`, else all
  nodes) and `spec.peerSelector`.
- Calico IPPool (network-control-plane): `spec.nodeSelector` (absent: `all()`).
- Cilium (`cilium.io`): BGP peering and cluster configs (network-control-plane), egress gateway,
  L2 announcement and clusterwide host policies (network); see the Cilium section below.
- MetalLB (`metallb.io`): `L2Advertisement`, `BGPAdvertisement` (network) and `BGPPeer`
  (network-control-plane) `spec.nodeSelectors`; see the MetalLB section below.
- Core workloads (workload; severity rules elevate kube-system): pod spec `nodeSelector` and
  required node affinity; tolerations feed `schedulable_on`.

Only fields that select nodes are adapted. Fields that select Services, pools or advertised objects
(Cilium `serviceSelector`, `CiliumBGPAdvertisement` selectors, `CiliumLoadBalancerIPPool`, MetalLB
`serviceSelectors` and `ipAddressPoolSelectors`) are left out, so they can never produce node
findings. Soft preferences (MetalLB `preferredNodeSelectors`) are left out like preferred node
affinity: they never make a node ineligible.

Calico semantics: the BGPPeer and IPPool field docs in the Calico CRDs (`crd.projectcalico.org/v1`,
`libcalico-go/lib/apis/v3/bgppeer.go` and `ippool.go`): "If this is not set, and no nodeSelector is
specified, then this BGP peer selects all nodes in the cluster"; an IPPool `nodeSelector` defaults
to `all()`. An absent or empty `peerSelector` means the peer is given by `peerIP`, so no nodes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from kubepulse.graph.selectors import (
    EVERYTHING,
    LabelSelector,
    NodeLike,
    NodeSelection,
    SelectorError,
    cilium_endpoint_selector_from_dict,
    label_selector_from_dict,
    label_selector_from_map,
    label_selector_list_from_list,
    node_affinity_from_dict,
    parse_calico_selector,
    required_affinity_of,
)

Criticality = Literal["network-control-plane", "network", "storage", "workload"]
Language = Literal[
    "calico",
    "cilium-endpoint-selector",
    "kubernetes-label-selector",
    "kubernetes-label-selector-list",
    "kubernetes-map",
    "kubernetes-node-affinity",
    "node-name",
]

CALICO_GROUPS: Final = ("crd.projectcalico.org", "projectcalico.org")
CALICO_STORAGE_GROUP: Final = "crd.projectcalico.org"
CILIUM_GROUP: Final = "cilium.io"
METALLB_GROUP: Final = "metallb.io"


@dataclass(frozen=True)
class NameSelection:
    """Selects one node by name (Calico BGPPeer `spec.node`)."""

    node: str

    @property
    def text(self) -> str:
        return f"node == {self.node!r}"

    def keys(self) -> frozenset[str]:
        return frozenset()

    def matches_node(self, node: NodeLike) -> bool:
        return node.name == self.node


@dataclass(frozen=True)
class FieldSelection:
    """One selector field of one object: path, language and the parsed selector (or its parse error)."""

    field: str
    language: Language
    selects: Literal["nodes", "workloads"]
    raw: Any
    selection: NodeSelection | None
    error: str | None = None

    @property
    def text(self) -> str:
        if self.selection is not None:
            return self.selection.text
        return str(self.raw)


Extractor = Callable[[Mapping[str, Any]], list[FieldSelection]]


@dataclass(frozen=True)
class Adapter:
    name: str
    groups: tuple[str, ...]
    kind: str
    criticality: Criticality
    extract: Extractor
    pod_spec_path: str | None = None  # core workloads only


# ---------------------------------------------------------------- Calico


def _calico_field(field: str, raw: Any) -> FieldSelection:
    try:
        selection: NodeSelection = parse_calico_selector(raw)
    except SelectorError as exc:
        return FieldSelection(field, "calico", "nodes", raw, None, str(exc))
    return FieldSelection(field, "calico", "nodes", raw, selection)


def _bgppeer(obj: Mapping[str, Any]) -> list[FieldSelection]:
    spec = obj.get("spec") or {}
    out: list[FieldSelection] = []
    node_selector = spec.get("nodeSelector")
    if isinstance(node_selector, str) and node_selector.strip():
        out.append(_calico_field("spec.nodeSelector", node_selector))
    elif isinstance(spec.get("node"), str) and spec["node"]:
        out.append(
            FieldSelection("spec.node", "node-name", "nodes", spec["node"], NameSelection(spec["node"]))
        )
    else:
        out.append(_calico_field("spec.nodeSelector", "all()"))
    peer_selector = spec.get("peerSelector")
    if isinstance(peer_selector, str) and peer_selector.strip():
        out.append(_calico_field("spec.peerSelector", peer_selector))
    elif peer_selector is not None and not isinstance(peer_selector, str):
        out.append(
            FieldSelection("spec.peerSelector", "calico", "nodes", peer_selector, None, "not a string")
        )
    return out


def _ippool(obj: Mapping[str, Any]) -> list[FieldSelection]:
    spec = obj.get("spec") or {}
    node_selector = spec.get("nodeSelector")
    if isinstance(node_selector, str) and node_selector.strip():
        return [_calico_field("spec.nodeSelector", node_selector)]
    return [_calico_field("spec.nodeSelector", "all()")]


# ---------------------------------------------------------------- Kubernetes LabelSelector fields


def _spec(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    spec = obj.get("spec")
    return spec if isinstance(spec, Mapping) else {}


def _label_selector_field(field: str, raw: Any, *, nil_selects_all: bool) -> FieldSelection:
    """A `*metav1.LabelSelector` or `*slimv1.LabelSelector` field. `{}` selects every node; nil
    selects every node when the CRD says so (`nil_selects_all`), else nothing (standard semantics)."""
    language: Language = "kubernetes-label-selector"
    if raw is None and nil_selects_all:
        return FieldSelection(field, language, "nodes", raw, EVERYTHING)
    try:
        selection: LabelSelector = label_selector_from_dict(raw)
    except SelectorError as exc:
        return FieldSelection(field, language, "nodes", raw, None, str(exc))
    return FieldSelection(field, language, "nodes", raw, selection)


def _not_a_list(field: str, raw: Any, language: Language) -> FieldSelection:
    return FieldSelection(field, language, "nodes", raw, None, f"{field.rsplit('.', 1)[0]} must be a list")


# ---------------------------------------------------------------- Cilium
#
# Facts: `kb/addons/README.md` "Adapter facts" (Cilium source at v1.19.0; CiliumBGPPeeringPolicy at
# v1.18.0, the last tag with its type file). Group `cilium.io`; the apiVersion is read from each
# object, never hard-coded.
#
# Criticality:
# - CiliumBGPPeeringPolicy and CiliumBGPClusterConfig: network-control-plane. They decide which nodes
#   run BGP sessions (S1's mechanism); an empty selection withdraws the routes those nodes announce.
# - CiliumEgressGatewayPolicy, CiliumL2AnnouncementPolicy, CiliumClusterwideNetworkPolicy: network.
#   They pick gateway nodes, announcing nodes and host-policy targets for some traffic, not the
#   cluster's routing control plane, so an empty selection keeps the entry's severity.


def _cilium_node_selector_all_when_nil(obj: Mapping[str, Any]) -> list[FieldSelection]:
    """`spec.nodeSelector` of CiliumBGPPeeringPolicy ("If empty / nil this policy applies to all
    nodes."), CiliumBGPClusterConfig ("If empty / nil this config applies to all nodes.") and
    CiliumL2AnnouncementPolicy ("If nil this policy applies to all nodes."). `serviceSelector` and
    `virtualRouters[].serviceSelector` select Services and are not adapted."""
    return [_label_selector_field("spec.nodeSelector", _spec(obj).get("nodeSelector"), nil_selects_all=True)]


def _cilium_egress_gateway(obj: Mapping[str, Any]) -> list[FieldSelection]:
    """CiliumEgressGatewayPolicy (cegp_types.go at v1.19.0).

    - Gateway nodes: `spec.egressGateways[].nodeSelector`, or `spec.egressGateway.nodeSelector` when
      that list is empty ("If this field has any entries the contents of the egressGateway field
      will be ignored."). "This field follows standard label selector semantics." The gateway is the
      first selected node by name; the selection reported here is every candidate.
    - Source pods by node: `spec.selectors[].nodeSelector` when present ("if present but empty, it
      selects all nodes"); absent means no restriction by node, so there is nothing to evaluate.
    """
    spec = _spec(obj)
    language: Language = "kubernetes-label-selector"
    out: list[FieldSelection] = []
    gateways = spec.get("egressGateways")
    if gateways is not None and not isinstance(gateways, list):
        out.append(_not_a_list("spec.egressGateways.nodeSelector", gateways, language))
    elif gateways:
        for i, gateway in enumerate(gateways):
            raw = gateway.get("nodeSelector") if isinstance(gateway, Mapping) else None
            field = f"spec.egressGateways[{i}].nodeSelector"
            out.append(_label_selector_field(field, raw, nil_selects_all=False))
    else:
        gateway = spec.get("egressGateway")
        if isinstance(gateway, Mapping):
            raw = gateway.get("nodeSelector")
            out.append(_label_selector_field("spec.egressGateway.nodeSelector", raw, nil_selects_all=False))
    rules = spec.get("selectors")
    if rules is not None and not isinstance(rules, list):
        out.append(_not_a_list("spec.selectors.nodeSelector", rules, language))
    elif rules:
        for i, rule in enumerate(rules):
            if isinstance(rule, Mapping) and rule.get("nodeSelector") is not None:
                field = f"spec.selectors[{i}].nodeSelector"
                out.append(_label_selector_field(field, rule["nodeSelector"], nil_selects_all=False))
    return out


def _cilium_policy_rules(obj: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """(path, rule) for `spec` (one rule) and each `specs[]` rule of a Cilium network policy."""
    rules: list[tuple[str, Mapping[str, Any]]] = []
    spec = obj.get("spec")
    if isinstance(spec, Mapping):
        rules.append(("spec", spec))
    specs = obj.get("specs")
    if isinstance(specs, list):
        rules.extend((f"specs[{i}]", rule) for i, rule in enumerate(specs) if isinstance(rule, Mapping))
    return rules


def _cilium_clusterwide_policy(obj: Mapping[str, Any]) -> list[FieldSelection]:
    """CiliumClusterwideNetworkPolicy host policies: `spec.nodeSelector` and `specs[].nodeSelector`.

    "NodeSelector selects all nodes which should be subject to this rule." (pkg/policy/api/rule.go).
    A rule without `nodeSelector` is an endpoint policy (`endpointSelector` picks pods) and has no
    node binding; `Rule.Sanitize` in pkg/policy/api/rule_validation.go at v1.19.0 makes a rule a host
    policy exactly when "r.NodeSelector.LabelSelector != nil".
    """
    language: Language = "cilium-endpoint-selector"
    out: list[FieldSelection] = []
    for path, rule in _cilium_policy_rules(obj):
        raw = rule.get("nodeSelector")
        if raw is None:
            continue
        field = f"{path}.nodeSelector"
        try:
            selection: NodeSelection = cilium_endpoint_selector_from_dict(raw)
        except SelectorError as exc:
            out.append(FieldSelection(field, language, "nodes", raw, None, str(exc)))
            continue
        out.append(FieldSelection(field, language, "nodes", raw, selection))
    return out


CNP_NODE_SELECTOR_REJECTED: Final = (
    'Cilium rejects this rule ("Invalid CiliumNetworkPolicy spec: rule cannot have NodeSelector", '
    "pkg/k8s/apis/cilium.io/v2/cnp_types.go at v1.19.0); nodeSelector is valid only in a "
    "CiliumClusterwideNetworkPolicy"
)


def _cilium_namespaced_policy(obj: Mapping[str, Any]) -> list[FieldSelection]:
    """CiliumNetworkPolicy has no valid `nodeSelector`: report any as an error, never evaluate it."""
    return [
        FieldSelection(
            f"{path}.nodeSelector",
            "cilium-endpoint-selector",
            "nodes",
            rule["nodeSelector"],
            None,
            CNP_NODE_SELECTOR_REJECTED,
        )
        for path, rule in _cilium_policy_rules(obj)
        if rule.get("nodeSelector") is not None
    ]


# ---------------------------------------------------------------- MetalLB
#
# Facts: `kb/addons/README.md` "Adapter facts" (MetalLB v0.16.2). Group `metallb.io`, namespaced.
# `spec.nodeSelectors` is `[]metav1.LabelSelector` on L2Advertisement, BGPAdvertisement and BGPPeer
# v1beta2. BGPPeer v1beta1 (deprecated) uses MetalLB's own `NodeSelector` with the same JSON shape:
# `MatchLabels map[string]string` (`matchLabels`) and `MatchExpressions []MatchExpression`
# (`matchExpressions`, each `key`, `operator`, `values`), per
# https://raw.githubusercontent.com/metallb/metallb/v0.16.2/api/v1beta1/bgppeer_types.go.
# Semantics (OR across entries, AND within one, empty means every node): `LabelSelectorList`.
#
# Criticality:
# - BGPPeer: network-control-plane. It decides which speakers open a BGP session to the router
#   ("Only connect to this peer on nodes that match one of these" selectors); an empty selection
#   drops every session to that router and withdraws every LoadBalancer route announced through it,
#   the S1 mechanism applied to Service traffic.
# - L2Advertisement, BGPAdvertisement: network. They decide which nodes announce one set of pools
#   ("nodeSelectors is a hard filter: nodes outside the selector cannot announce at all."), which
#   is announcement policy for those Services, not session control.


def _metallb_node_selectors(obj: Mapping[str, Any]) -> list[FieldSelection]:
    field = "spec.nodeSelectors"
    language: Language = "kubernetes-label-selector-list"
    raw = _spec(obj).get("nodeSelectors")
    try:
        selection: NodeSelection = label_selector_list_from_list(raw)
    except SelectorError as exc:
        return [FieldSelection(field, language, "nodes", raw, None, str(exc))]
    return [FieldSelection(field, language, "nodes", raw, selection)]


# ---------------------------------------------------------------- core workloads

# Where each workload kind keeps its pod spec.
POD_SPEC_PATHS: Final[Mapping[tuple[str, str], str]] = {
    ("", "Pod"): "spec",
    ("", "ReplicationController"): "spec.template.spec",
    ("apps", "Deployment"): "spec.template.spec",
    ("apps", "DaemonSet"): "spec.template.spec",
    ("apps", "StatefulSet"): "spec.template.spec",
    ("apps", "ReplicaSet"): "spec.template.spec",
    ("batch", "Job"): "spec.template.spec",
    ("batch", "CronJob"): "spec.jobTemplate.spec.template.spec",
}


def pod_spec_of(obj: Mapping[str, Any], path: str) -> Mapping[str, Any] | None:
    value: Any = obj
    for part in path.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value if isinstance(value, Mapping) else None


def _workload_extractor(path: str) -> Extractor:
    def extract(obj: Mapping[str, Any]) -> list[FieldSelection]:
        spec = pod_spec_of(obj, path)
        if spec is None:
            return []
        out: list[FieldSelection] = []
        raw_selector = spec.get("nodeSelector")
        if raw_selector:
            field = f"{path}.nodeSelector"
            try:
                out.append(
                    FieldSelection(
                        field, "kubernetes-map", "nodes", raw_selector, label_selector_from_map(raw_selector)
                    )
                )
            except SelectorError as exc:
                out.append(FieldSelection(field, "kubernetes-map", "nodes", raw_selector, None, str(exc)))
        required = required_affinity_of(spec)
        if required is not None:
            field = f"{path}.affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution"
            try:
                out.append(
                    FieldSelection(
                        field,
                        "kubernetes-node-affinity",
                        "nodes",
                        required,
                        node_affinity_from_dict(required),
                    )
                )
            except SelectorError as exc:
                out.append(
                    FieldSelection(field, "kubernetes-node-affinity", "nodes", required, None, str(exc))
                )
        return out

    return extract


# ---------------------------------------------------------------- registry


def _build_registry() -> dict[tuple[str, str], Adapter]:
    adapters: list[Adapter] = []
    for group in CALICO_GROUPS:
        adapters.append(Adapter("calico-bgppeer", (group,), "BGPPeer", "network-control-plane", _bgppeer))
        adapters.append(Adapter("calico-ippool", (group,), "IPPool", "network-control-plane", _ippool))
    cilium: list[tuple[str, str, Criticality, Extractor]] = [
        (
            "cilium-bgppeeringpolicy",
            "CiliumBGPPeeringPolicy",
            "network-control-plane",
            _cilium_node_selector_all_when_nil,
        ),
        (
            "cilium-bgpclusterconfig",
            "CiliumBGPClusterConfig",
            "network-control-plane",
            _cilium_node_selector_all_when_nil,
        ),
        ("cilium-egressgatewaypolicy", "CiliumEgressGatewayPolicy", "network", _cilium_egress_gateway),
        (
            "cilium-l2announcementpolicy",
            "CiliumL2AnnouncementPolicy",
            "network",
            _cilium_node_selector_all_when_nil,
        ),
        (
            "cilium-clusterwidenetworkpolicy",
            "CiliumClusterwideNetworkPolicy",
            "network",
            _cilium_clusterwide_policy,
        ),
        ("cilium-networkpolicy", "CiliumNetworkPolicy", "network", _cilium_namespaced_policy),
    ]
    for name, kind, criticality, extract in cilium:
        adapters.append(Adapter(name, (CILIUM_GROUP,), kind, criticality, extract))
    metallb: list[tuple[str, Criticality]] = [
        ("L2Advertisement", "network"),
        ("BGPAdvertisement", "network"),
        ("BGPPeer", "network-control-plane"),
    ]
    for kind, criticality in metallb:
        adapters.append(
            Adapter(f"metallb-{kind.lower()}", (METALLB_GROUP,), kind, criticality, _metallb_node_selectors)
        )
    for (group, kind), path in POD_SPEC_PATHS.items():
        adapters.append(
            Adapter(f"workload-{kind.lower()}", (group,), kind, "workload", _workload_extractor(path), path)
        )
    return {(group, a.kind): a for a in adapters for group in a.groups}


REGISTRY: Final[Mapping[tuple[str, str], Adapter]] = _build_registry()

# Kinds that select nodes but have no adapter yet (graph-model skill: confirm against the pinned
# versions first), for example other Cilium or MetalLB kinds not listed above. Their objects produce
# `unknown_adapter` errors so they are never silently ignored.
PENDING_NODE_SELECTOR_FIELDS: Final = ("spec.nodeSelector", "spec.nodeSelectors")


def adapter_for(group: str, kind: str) -> Adapter | None:
    return REGISTRY.get((group, kind))

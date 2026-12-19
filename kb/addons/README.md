# Add-on KB entries

Entries here are `component_version` compatibility matrices (`addon-<component>-kubernetes-version-compatibility`) and add-on `node_requirement` entries (`addon-<component>-kernel-minimum`). The sweep, and the projects that got no entry, are in `kb/inventory/addons.md`.

All entries are `draft`. Retrieval date for everything below: 2026-12-12.

## Adapter facts

For the CRD adapters in `core/kubepulse/graph/` (slice 3). Every fact below comes from a file opened on 2026-12-12 at the pinned version named in its heading, with a quote of at most 300 characters. A fact that could not be sourced is listed under "UNVERIFIED" at the end; do not build on it without checking.

"Selects nodes" and "selects services" name what the field picks. The selector type is given as the Go type in the CRD source.

### Cilium (pinned: source at tag `v1.19.0`, docs v1.19; BGPPeeringPolicy at tag `v1.18.0`)

Group for all kinds: `cilium.io`. Selector type for every field listed below: `slimv1.LabelSelector` (Cilium's own `slim` copy of the Kubernetes LabelSelector type: `matchLabels` and `matchExpressions`), except the policy `nodeSelector`, which is an `EndpointSelector`.

| Kind | apiVersion (at v1.19.0) | Scope | Field path | Selects | Empty or absent selector |
|---|---|---|---|---|---|
| `CiliumClusterwideNetworkPolicy` | `cilium.io/v2` | Cluster | `spec.nodeSelector`, `specs[].nodeSelector` | nodes (host policy) | see below |
| `CiliumNetworkPolicy` | `cilium.io/v2` | Namespaced | none: `nodeSelector` is rejected | n/a | n/a |
| `CiliumBGPPeeringPolicy` | `cilium.io/v2alpha1` (up to v1.18; no type file at v1.19.0) | Cluster | `spec.nodeSelector`; `spec.virtualRouters[].serviceSelector` | nodes; services | nodeSelector nil or empty: all nodes; serviceSelector nil or empty: no services |
| `CiliumBGPClusterConfig` | `cilium.io/v2` | Cluster | `spec.nodeSelector` | nodes | nil or empty: all nodes |
| `CiliumBGPAdvertisement` | `cilium.io/v2` | Cluster | `spec.advertisements[].selector` | objects of `advertisementType` (for example Services); not nodes | for types other than PodCIDR, if not specified no objects are selected |
| `CiliumLoadBalancerIPPool` | `cilium.io/v2` (storage version); `cilium.io/v2alpha1` marked deprecated | Cluster | `spec.serviceSelector` | services | absent: the pool serves any service |
| `CiliumEgressGatewayPolicy` | `cilium.io/v2` | Cluster | `spec.egressGateway.nodeSelector` and `spec.egressGateways[].nodeSelector` (the gateway nodes); `spec.selectors[].nodeSelector` (restricts the source pods by the node they run on) | nodes | see below |
| `CiliumL2AnnouncementPolicy` | `cilium.io/v2alpha1` | Cluster | `spec.nodeSelector`; `spec.serviceSelector` | nodes (candidates to announce); services | nil: all nodes; nil: all services |

#### CiliumClusterwideNetworkPolicy and CiliumNetworkPolicy `nodeSelector`

- Source: `https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/policy/api/rule.go`. Quote: "NodeSelector selects all nodes which should be subject to this rule." and, in the same comment, "Can only be used in CiliumClusterwideNetworkPolicies."
- Source: `https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/k8s/apis/cilium.io/v2/cnp_types.go`. Quote: "Invalid CiliumNetworkPolicy spec: rule cannot have NodeSelector". The parser raises this for `spec.nodeSelector` and for every `specs[]` entry, so a namespaced `CiliumNetworkPolicy` never carries a valid `nodeSelector`.
- `spec` is a single rule and `specs` a list of rules (`cnp_types.go` and `ccnp_types.go`, JSON names `spec` and `specs`); the same rule type carries `nodeSelector`, so both paths are valid on a `CiliumClusterwideNetworkPolicy`.
- Semantics: the type is `EndpointSelector`. Source: `.../pkg/policy/api/selector.go`. Quote: "EndpointSelector is a wrapper for k8s LabelSelector." The rule comment also says `endpointSelector` and `nodeSelector` "cannot be both empty and are mutually exclusive". **Correction (2026-12-13):** this earlier read that an empty `nodeSelector` is not "select all nodes" is wrong. At v1.19.0, `pkg/policy/api/rule_validation.go` makes a rule a host policy when "r.NodeSelector.LabelSelector != nil", and `pkg/policy/api/selector.go` says "IsWildcard returns true if the endpoint selector selects all endpoints" for a non-nil selector with no requirements. So `nodeSelector: {}` selects every node, and only an absent `nodeSelector` gives no node binding. "Empty" in the rule comment means absent (nil). The analyzer adapter follows the source.
- What it selects: host policy. Source: `https://docs.cilium.io/en/v1.19/security/host-firewall/`. Quote: "Host Policies match on node labels using a Node Selector to identify the nodes to which the policies applies." The example there uses `nodeSelector: matchLabels: node-access: ssh`.

#### CiliumBGPPeeringPolicy (deprecated, last seen at v1.18.0) and CiliumBGPClusterConfig (replacement)

- `CiliumBGPPeeringPolicy`: source `https://raw.githubusercontent.com/cilium/cilium/v1.18.0/pkg/k8s/apis/cilium.io/v2alpha1/bgpp_types.go`. `spec.nodeSelector` is `*slimv1.LabelSelector`. Quote: "If empty / nil this policy applies to all nodes." `spec.virtualRouters[].serviceSelector` (type `CiliumBGPVirtualRouter`) is a `*slimv1.LabelSelector` selecting load-balancer services. Quote: "If empty / nil no services will be announced."
- Deprecation, same file. Quote: "cilium.io/v2alpha1 CiliumBGPPeeringPolicy is deprecated; use cilium.io/v2 CRDs (CiliumBGPClusterConfig, CiliumBGPPeerConfig, CiliumBGPAdvertisement, CiliumBGPNodeConfigOverride) to configure BGP."
- Docs for v1: `https://docs.cilium.io/en/v1.18/network/bgp-control-plane/bgp-control-plane-v1/`. Quote: "A CiliumBGPPeeringPolicy can be applied to one or more nodes based on its nodeSelector field." The same page says only one policy can apply to a node; with several matching, "Cilium clears all BGP sessions until only one policy matches the node."
- `CiliumBGPClusterConfig`: source `https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/k8s/apis/cilium.io/v2/bgp_cluster_types.go`. `spec.nodeSelector` is `*slimv1.LabelSelector`. Quote: "If empty / nil this config applies to all nodes." Docs: `https://docs.cilium.io/en/v1.19/network/bgp-control-plane/bgp-control-plane-configuration/`; the page's example uses `nodeSelector: matchLabels: rack: rack0`.
- `CiliumBGPAdvertisement` (same tag, `bgp_advert_types.go`): `spec.advertisements[].selector`. Quote: "Selector is a label selector to select objects of the type specified by AdvertisementType." It does not select nodes. `CiliumBGPNodeConfigOverride` selects by object name, not by a selector (its comment: the names in CiliumBGPNodeConfigOverride and CiliumBGPNodeConfig must match exactly); it has no `nodeSelector`.
- The `CiliumBGPPeeringPolicy` type file exists at v1.16.0, v1.17.0 and v1.18.0 and does not exist at tag v1.19.0 (HTTP 404, and absent from the v1.19.0 file tree). That it was removed in 1.19 is inferred from that, not from release notes (UNVERIFIED below).

#### CiliumLoadBalancerIPPool `spec.serviceSelector`

- Source: `https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/k8s/apis/cilium.io/v2/lbipam_types.go`. `*slimv1.LabelSelector`. Quote: "ServiceSelector selects a set of services which are eligible to receive IPs from this". The `v2alpha1` file at the same tag carries the same field and `+kubebuilder:deprecatedversion`; `v2` carries `+kubebuilder:storageversion`; scope is Cluster.
- Docs: `https://docs.cilium.io/en/v1.19/network/lb-ipam/`. Quote: "The pool will allocate to any service if no service selector is specified."
- Special keys, same page. Quote: "There are a few special purpose selector fields which don’t match on labels but instead on other metadata like" `.meta.name` or `.meta.namespace`. The table there maps `io.kubernetes.service.namespace` to `.meta.namespace` and `io.kubernetes.service.name` to `.meta.name`. An adapter must treat these two keys as the Service's namespace and name, not as labels.

#### CiliumEgressGatewayPolicy

- Source: `https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/k8s/apis/cilium.io/v2/cegp_types.go` (`cilium.io/v2`, storage version, scope Cluster).
- `spec.egressGateway.nodeSelector` (required in `egressGateway`) and `spec.egressGateways[].nodeSelector`: `*slimv1.LabelSelector`. Quote: "This field follows standard label selector semantics." If `egressGateways` has any entries, `egressGateway` is ignored (field comment). Several matching nodes: "In case multiple nodes are selected, only the first one in the" lexical order of node names is used.
- `spec.selectors[]` (type `EgressRule`) holds `namespaceSelector`, `podSelector` and `nodeSelector`, all `*slimv1.LabelSelector`. Its comments: "if present but empty, it selects all pods." and "if present but empty, it selects all nodes." (the latter on `nodeSelector`, which selects pods by the node they run on).
- Docs: `https://docs.cilium.io/en/v1.19/network/egress-gateway/egress-gateway/`. Quote: "nodeSelector cannot be used alone, it must be used together with podSelector".

#### CiliumL2AnnouncementPolicy

- Source: `https://raw.githubusercontent.com/cilium/cilium/v1.19.0/pkg/k8s/apis/cilium.io/v2alpha1/l2announcement_types.go` (`cilium.io/v2alpha1`, scope Cluster; no `v2` file at this tag). `spec.nodeSelector` is `*slimv1.LabelSelector`. Quote: "If nil this policy applies to all nodes." `spec.serviceSelector` is `*slimv1.LabelSelector`. Quote: "If nil this policy applies to all services."
- Docs: `https://docs.cilium.io/en/v1.19/network/l2-announcements/`. Quote: "The node selector field is a label selector which determines which nodes are candidates to announce the services from." The page's example selects `node-role.kubernetes.io/control-plane` with `operator: DoesNotExist` in `matchExpressions`.
- The page lists the same special service-selector keys as LB IPAM (`io.kubernetes.service.namespace`, `io.kubernetes.service.name`).

### MetalLB (pinned: source at tag `v0.16.2`, the latest release on 2026-12-12; docs at metallb.io as served that day)

Group for all kinds: `metallb.io`. All three kinds are namespaced (no cluster-scope marker in the type files; every docs example sets `namespace: metallb-system`). Selector type: `metav1.LabelSelector` (Kubernetes standard) in a **list**; the field names are plural.

| Kind | apiVersion | Field path | Selects |
|---|---|---|---|
| `L2Advertisement` | `metallb.io/v1beta1` | `spec.nodeSelectors[]` (hard filter); `spec.preferredNodeSelectors[].preference` (soft preference, weight 1-100); also `spec.ipAddressPoolSelectors[]` (pools) and `spec.serviceSelectors[]` (services) | nodes |
| `BGPAdvertisement` | `metallb.io/v1beta1` | `spec.nodeSelectors[]`; also `spec.ipAddressPoolSelectors[]` (pools) | nodes |
| `BGPPeer` | `metallb.io/v1beta2` (storage version); `metallb.io/v1beta1` is deprecated | `spec.nodeSelectors[]` | nodes |

- `L2Advertisement` source: `https://raw.githubusercontent.com/metallb/metallb/v0.16.2/api/v1beta1/l2advertisement_types.go`. `NodeSelectors []metav1.LabelSelector` (JSON `nodeSelectors`). Quote: "NodeSelectors allows to limit the nodes to announce as next hops for the LoadBalancer IP." The comment's second sentence, "When empty, all the nodes having  are announced as next hops.", is garbled in the source (a word is missing); read it as: empty means all nodes (the garbling is the source's, UNVERIFIED below). `PreferredNodeSelectors` comment: "Nodes matching these selectors receive a higher score"; "Preferences only apply to nodes already eligible under the advertisement's NodeSelectors."
- Docs `https://metallb.io/configuration/_advanced_l2_configuration/`. Quote: "nodeSelectors is a hard filter: nodes outside the selector cannot announce at all." The page's example lists two entries (`kubernetes.io/hostname: NodeA` and `kubernetes.io/hostname: NodeB`) and concludes: "In this way, all the IPs coming from first-pool will be reachable only via NodeA and NodeB". Two entries each selecting a different node therefore make both nodes eligible: the entries combine as OR, and within one entry `matchLabels` and `matchExpressions` combine as AND (standard LabelSelector).
- `BGPAdvertisement` source: `.../api/v1beta1/bgpadvertisement_types.go`. `NodeSelectors []metav1.LabelSelector`, with the same comment as `L2Advertisement`. Docs `https://metallb.io/configuration/_advanced_bgp_configuration/`: the page's example uses two `nodeSelectors` entries with `kubernetes.io/hostname: NodeA` and `NodeB`, and says the service "is announced only from NodeA and NodeB" (text as served; the sentence reads "In this example, the service is announced only from NodeA and NodeB.").
- `BGPPeer` source: `.../api/v1beta2/bgppeer_types.go`. `NodeSelectors []metav1.LabelSelector`. Quote: "Only connect to this peer on nodes that match one of these" selectors. "One of" confirms OR across entries. The docs example (`_advanced_bgp_configuration/`) combines `matchLabels` and `matchExpressions` in one entry and adds a second entry with `kubernetes.io/hostname In [hostA, hostB]`.
- `BGPPeer` v1beta1: `.../api/v1beta1/bgppeer_types.go` marks the version deprecated. Quote: "v1beta1 is deprecated, please use v1beta2". Its `nodeSelectors` is `[]NodeSelector`, MetalLB's own type with `matchLabels` (a map) and, per the file, a match-expressions list; the exact fields of that type were not read in full.
- The docs state that the `BGPAdvertisement` node selector "is orthogonal to the BGP peer node selector" (text as served): `BGPAdvertisement.spec.nodeSelectors` decides which nodes announce a pool's IPs, `BGPPeer.spec.nodeSelectors` decides which nodes peer with a router. An adapter needs both.

### CoreDNS (no compatibility matrix; opened 2026-12-15)

No `addon-coredns-kubernetes-version-compatibility` entry exists, on purpose. No primary source states which CoreDNS versions are supported for a Kubernetes minor, and the one table that maps the two says it is not that.
- Source: `https://raw.githubusercontent.com/coredns/deployment/master/kubernetes/CoreDNS-k8s_version.md`. Quote: "This table should not be read as a recommendation for what version of CoreDNS to currently use per each Kubernetes release, especially for older k8s releases in this table." The table's column is "CoreDNS version installed by kubeadm"; it stops at Kubernetes v1.33.
- A `component_version` row would have to say "supported", and the kubeadm default is a shipped version, not a support range (`kb/inventory/addons.md` reached the same decision on 2026-12-12). Writing it as one would flag every other CoreDNS version, newer ones included. A web search for an upstream CoreDNS or Kubernetes compatibility page found none; only vendor pages (EKS, ACK, Tencent), which are secondary and per-platform.
- The only CoreDNS entry is `addon-coredns-kubernetes-wildcard-queries-removed` (`manual`, no fixtures).

CoreDNS version that kubeadm installs, `CoreDNSVersion` in `cmd/kubeadm/app/constants/constants.go` at `https://raw.githubusercontent.com/kubernetes/kubernetes/vX.Y.0/...`, read at every tag v1.24.0 to v1.37.0 on 2026-12-15:

| Kubernetes | 1.24 | 1.25 | 1.26 | 1.27 | 1.28 | 1.29 | 1.30 | 1.31 | 1.32 | 1.33 | 1.34 | 1.35 | 1.36 | 1.37 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| CoreDNS | v1.8.6 | v1.9.3 | v1.9.3 | v1.10.1 | v1.10.1 | v1.11.1 | v1.11.1 | v1.11.1 | v1.11.3 | v1.12.0 | v1.12.1 | v1.13.1 | v1.14.2 | v1.14.6 |

- The 1.37 value is new since `kb/inventory/addons.md`, which stopped at 1.36. The `coredns/deployment` table lists v1.11.3 for 1.31 where the tag has v1.11.1; the tag was used here.
- **Disagreement to resolve:** `CHANGELOG-1.35.md` says "Upgraded CoreDNS to v1.12.4" and "Upgraded `CoreDNS` to `v1.12.3`", yet the v1.35.0 tag holds v1.13.1. `kb/inventory/1.35.csv` follows the changelog. Not investigated further (a later cherry-pick or a changelog gap would explain it; neither was checked).

Adapter and detect facts, from `cmd/kubeadm/app/constants/constants.go`, `.../images/images.go` and `.../phases/addons/dns/manifests.go` at v1.36.0:
- Deployment `coredns` in `kube-system` (`CoreDNSDeploymentName = "coredns"`); container `coredns`; ConfigMap `coredns` (`CoreDNSConfigMap = "coredns"`) with key `Corefile`, mounted from `/etc/coredns/Corefile` (manifest: `args: [ "-conf", "/etc/coredns/Corefile" ]`).
- Image: `GetDNSImage` builds `<repository>/coredns` when the repository is the default, giving `registry.k8s.io/coredns/coredns:vX.Y.Z`. Comment in the file: "Handle the renaming of the official image from "registry.k8s.io/coredns" to "registry.k8s.io/coredns/coredns". A `detect` block would use `name: coredns`, container `coredns` and an image regex such as `coredns/coredns:v?(?P<version>\d+\.\d+\.\d+)`; the regex was not tested against a fixture because no entry uses it. The pre-1.24 image names (`k8s.gcr.io/coredns`) were not opened.
- The `coredns` ConfigMap is kept in snapshots (`CONFIGMAP_ALLOWLIST` in `core/kubepulse/snapshot/formats.py`), so a `config_value` check on `data.Corefile` is possible in principle. No Corefile check was written (next point).

Corefile removals, from `https://raw.githubusercontent.com/coredns/corefile-migration/master/migration/plugins.go` and `versions.go` (the library kubeadm uses to migrate the Corefile; opened 2026-12-15):
- It marks `upstream` and `resyncperiod` of the `kubernetes` plugin deprecated, then ignored, then removed, and the `transfer` option removed (the `proxy` plugin as well). All of that is already gone from the `plugins_1_8_3` set, which uses the final `kubernetes` option list ("v8"). Every later set up to 1.15.0 uses the same "v8" list, so the library lists no Corefile option or plugin removal for any CoreDNS version kubeadm installs from 1.24 to 1.37.
- A Corefile check would therefore need a cluster whose CoreDNS is older than 1.8.3 on a Kubernetes 1.24 or later target, and a check kind that reads the CoreDNS image and the Corefile together does not exist. Not written. kubeadm migrates the Corefile itself on upgrade, so for kubeadm clusters the effect is handled upstream.
- `kb/inventory/1.32.csv` records the one kubeadm Corefile default change in the window (cache `disable success` and `denial`); it is informational.

Other CoreDNS release-note items read (notes `coredns-1.8.7.md` to `coredns-1.15.0.md` on master, grep for remove, deprecat, breaking, no longer, ignored): CoreDNS 1.11.0 drops watching `Endpoint` and `EndpointSlice` v1beta ("since all supported K8s versions now use Endpointslice"), which affects Kubernetes before 1.21 only; the rest are plugin-internal removals (`edns`, `bind`, `header` syntax, metrics) with no Kubernetes-upgrade link. Not entered.

### UNVERIFIED (do not build on these without checking)

- CoreDNS: the pre-1.24 image names, whether Helm- or vendor-installed CoreDNS uses another Deployment name or label, the CoreDNS 1.9.0 blog post and PR #5019 (wildcard removal), and whether the `kubernetes` plugin README at 1.9.0 still describes wildcards (the grep for "wildcard" found only an unrelated line there). The `coredns/corefile-migration` library lists only plugins in the default Kubernetes deployment, so its silence on other plugins is not evidence.

- Label-key source prefixes. Cilium turns Kubernetes labels into Cilium labels with a source (`k8s:`, `any:`, `reserved:`). Whether those prefixes are accepted or required inside `matchLabels` keys of a `nodeSelector` (the host-policy example uses plain keys such as `node-access`) was not checked. Treat node selectors as plain Kubernetes label keys until verified.
- What `slimv1.LabelSelector` differs in from `metav1.LabelSelector` beyond being a trimmed copy; only the Go type name was read, not its definition. The standard semantics are stated in source or docs only for `CiliumEgressGatewayPolicy` ("standard label selector semantics") and `CiliumL2AnnouncementPolicy` ("a label selector", linking to the Kubernetes labels page).
- Empty (`{}`) versus absent (nil) selector for `CiliumBGPClusterConfig`, `CiliumLoadBalancerIPPool` and `CiliumClusterwideNetworkPolicy`: comments say "empty / nil" or "nil" in different places. Only the cases quoted above are sourced.
- That `CiliumBGPPeeringPolicy` was removed in Cilium 1.19 (only inferred from the missing type file at `v1.19.0`).
- MetalLB `NodeSelectors` empty-selector wording (the garbled source comment above) and the exact field list of the v1beta1 `NodeSelector` type.
- Whether `CiliumEgressGatewayPolicy`, `CiliumL2AnnouncementPolicy` or `CiliumLoadBalancerIPPool` exist at other `apiVersion`s in older Cilium releases than those pinned. Slice 3 targets whatever the snapshot's CRDs serve; read `apiVersion` from the object, do not hard-code it.
- Calico is not covered here; see the Calico adapter note in `docs/specs/data-formats.md` §1 (decision of 2026-12-12).

## Ecosystem sections added 2026-12-19 (Phase 1 "Ecosystems")

Retrieval date for these entries: 2026-12-19. All are `draft`. The sweep, including the projects that got no entry (AWS EBS CSI driver, GCE PD CSI driver, Gatekeeper) and the reasons, is in `kb/inventory/addons.md`.

| Directory | Entries | Check kinds |
|---|---|---|
| `flannel/` | `addon-flannel-br-netfilter-no-longer-checked-by-kubeadm` | `manual` |
| `longhorn/` | `addon-longhorn-kubernetes-version-compatibility` | `component_version` (DaemonSet `longhorn-manager`) |
| `nvidia-gpu-operator/` | `addon-nvidia-gpu-operator-kubernetes-version-compatibility`, `addon-nvidia-gpu-operator-containerd-1-7-minimum`, `addon-nvidia-gpu-operator-containerd-2-0-minimum`, `addon-nvidia-gpu-operator-driver-container-needs-running-kernel-packages`, `addon-nvidia-device-plugin-driver-and-runtime-prerequisites` | `component_version` (Deployment `gpu-operator`), `node_requirement` x2, `manual` x2 |

Gatekeeper's fail-closed webhook and Longhorn's drain-blocking PDB are covered by the generic `readiness-webhook-fail-closed` and `readiness-pdb-blocks-drain` rules, which already cite both projects. The in-tree-to-CSI removals for AWS EBS (1.27) and GCE PD (1.28) are covered by the `k8s-1.27-*` and `k8s-1.28-*` entries.


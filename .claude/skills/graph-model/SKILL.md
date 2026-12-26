---
name: graph-model
description: Semantics and implementation rules for KubePulse's pre-change analyzer - snapshot loading (files, fixtures, manifests, Helm releases), the context graph and its computed edges, Kubernetes and CRD selector semantics, the adapter registry (Calico, Cilium, MetalLB, workloads, webhooks), counterfactual evaluation of the 12 check kinds, readiness-rule logic, severity rules, finding identity and the CLI contract. Use when implementing or changing core/kubepulse/{snapshot,graph,kb,prechange} or interpreting analyzer output.
---

# Analyzer model

- Contracts: `docs/specs/data-formats.md` §1 (snapshot), §2 (NodeFacts), §3 (KB), §4 (Finding)
- Selector edge cases and required tests: `references/selector-semantics.md`

## Loading

- **Snapshot directory or fixture directory:** both load into the same in-memory model. The object key is `group/kind/namespace/name`, without the API version.
- **Current version:** the minor from `meta.server_version`, or `meta.current_version` for fixtures. Node-level checks also use each node's kubelet minor.
- **`--from-manifests DIR`:** every YAML or JSON document becomes an object. The API version comes from the manifest itself (for `api_removed`), and nodes come from an optional `--nodes-from <snapshot>`.
- **Helm releases (opt-in):** `helm-releases.jsonl` adds manifest identities that only `api_removed` uses.

## Graph

- **Vertices:** objects and Nodes.
- **Computed edges:**

| Edge | Meaning |
|---|---|
| `selects(obj → node)` | Field path, selector text, adapter |
| `schedulable_on(workload → node)` | nodeSelector ∧ required affinity ∧ every NoSchedule/NoExecute taint tolerated (DaemonSet default tolerations included) |
| `owns` | ownerReferences |
| `runs_on` | Pod → Node, via `spec.nodeName` |
| `backs(service → pod)` | Service selector → Pods; used by the webhook and PDB rules |
| `intercepts(webhook → resource)` | Webhook rules, namespace and object selectors, failure policy |

**Index:** label key → `[(object, field, parsed selector)]`.

## Counterfactual evaluation (the core algorithm)

For each entry triggered by the current → target transition, or `any_upgrade`:

1. Build the predicted post-change state on a copy-on-write view: remove a label, add a taint, mark node requirements, or (for readiness rules) simulate draining every node in turn.
2. Re-evaluate the affected relation for each candidate object.
3. Emit a finding only when the relation changes (a selection empties or shrinks, a workload loses schedulable nodes, a drain becomes impossible) or a predicate holds.

**Regression must-pass.** A selector accepting the old **or** the new label produces no finding.

## Check-kind notes

| Kind | Implementation notes |
|---|---|
| `selector_depends_on_label` | Use the label index. Evaluate before and after node sets per selector field |
| `toleration_missing_for_taint` | Only workloads that are `schedulable_on` affected nodes **now**. `nodes_with_taint` narrows the affected nodes to those carrying that taint today. Report the nodes lost |
| `api_removed` | Match the reduced managedFields apiVersions, the last-applied apiVersion, manifest apiVersions and Helm manifest identities. Report one finding per object per removed GVK |
| `field_removed`, `default_changed` | Dot paths with `[]` for lists. `path_mode: pod_spec` resolves the path under each kind's pod spec; the finding's `field` is the full path from the object root. `fires_when: absent` means the object relies on the default |
| `flag_removed` | Node facts (`static_pods[].flags`, `kubelet.flags`) plus kube-proxy DaemonSet args; flags match by name. The finding names the Node (kubelet), the mirror Pod or else the Node (static pods), or the DaemonSet (kube-proxy). Without facts, emit an `errors[]` entry `missing_facts` per node instead of guessing. `kubelet.flag_files` (which env file and variable each kubelet flag came from; data-formats §2) is read only when the entry sets `flag_source` (`kubeadm_flags_env` or `not_kubeadm_flags_env`; unknown provenance, a flag set in both places and a repeated kubeadm assignment count as the latter) |
| `node_requirement` | Read Node status or node facts. With `parse: runtime_version`, filter by `runtime`. Predicate typing per data-formats §3.2 (render booleans and numbers as JSON text; `semver_*` parse both sides). Optional `when_absent` (node facts only): the value for a leaf absent under a present parent, because `kubelet.config` is the config file as written; a null or absent parent stays `missing_facts`, and the finding carries `evidence.default_used`. Optional `unless{field, operator, value, when_absent?}`: a second fact on the same node, evaluated only where `at_risk_when` holds; when it holds the node is exempt and listed in `coverage.not_evaluated` (`exempt: ...`); when it cannot be read the node stays at risk and a `missing_facts` error is recorded. Params are parsed by `prechange/nodereq.py` (shared with KB validation) |
| `config_value` | Supports `data.<key>\|yaml.<path>`; an absent path is no finding |
| `component_version` | Detect workloads with `image_regex` (named group `version`). Missing target row: `info` "unknown compatibility" |
| `pdb_blocks_drain` | Disruptions allowed = 0 (`status.disruptionsAllowed`, else computed from `minAvailable`/`maxUnavailable` against Ready selected pods), for pods on drainable nodes, ignoring `ignore_namespaces`. The finding names the PDB and lists the blocked nodes |
| `webhook_blocks_on_failure` | `failurePolicy: Fail` (the v1 default), intercepts CREATE/UPDATE on pods or core resources in `namespaces_at_risk` (namespaceSelector evaluated against Namespace labels), backed by an in-cluster Service with fewer than `min_ready_backends` Ready pods or all on one node. Ready state comes from Pod status, because Endpoints are not in snapshots. `clientConfig.url` webhooks are not evaluated |
| `manual` | Never fires; counted in coverage. `fixtures` optional |

Readiness kinds (`any_upgrade` entries) run only with `--include-readiness`, in the service, and always in `kb validate`. The exact rules are in `docs/specs/data-formats.md` §3.2.

**Never fail silently.** Each case has its own place in the output:

| Case | Where it goes |
|---|---|
| A selector or taint that doesn't parse | `errors[]` with `unparsed_selector` |
| A value that can't be compared (bad semver, a non-scalar, bad embedded YAML, an image the regex doesn't match, a digest-only image) | `errors[]` with `unparsed_value` |
| Absent node facts | `errors[]` with `missing_facts` |
| An object the check saw but can't judge (a webhook reached by URL, or with a missing or selector-less Service) | `coverage.not_evaluated[]` |

**Where things live:**
- **Check registry:** `prechange/checks/__init__.py` `CHECKS`. A new kind is one module plus one line there, and a test asserts that `CHECKS` ∪ `manual` equals the schema's kind enum.
- **Shared code:** `prechange/semver.py` (versions and ranges) and `prechange/predicates.py`.
- **Manifest input (ADR-0008):** never-collected kinds other than Secret are kept as their identity only.

## Adapter registry

Calico objects can appear twice: as `projectcalico.org/v3` (Calico API server) and as `crd.projectcalico.org/v1` (CRD storage). The adapter de-duplicates by (kind, namespace, name) and keeps the CRD object (`docs/specs/data-formats.md` §1).

Each adapter declares its API groups (served and stored), kind, `(field path, selector language, selects: nodes|workloads)` entries, and a criticality.

| Kind | Fields | Criticality |
|---|---|---|
| Calico `BGPPeer` | `spec.nodeSelector`, `spec.peerSelector` → nodes (Calico grammar) | network-control-plane |
| Calico `IPPool` | `spec.nodeSelector` → nodes | network-control-plane |
| Calico `GlobalNetworkPolicy` | `spec.selector` → workloads (later) | network |
| Cilium `CiliumBGPPeeringPolicy`, `CiliumBGPClusterConfig` | `spec.nodeSelector` → nodes (LabelSelector; nil or `{}` = all nodes) | network-control-plane |
| Cilium `CiliumEgressGatewayPolicy` | `spec.egressGateways[i].nodeSelector`, else `spec.egressGateway.nodeSelector` (standard: nil = none); `spec.selectors[i].nodeSelector` when present | network |
| Cilium `CiliumL2AnnouncementPolicy` | `spec.nodeSelector` → nodes (nil = all nodes) | network |
| Cilium `CiliumClusterwideNetworkPolicy` | `spec.nodeSelector`, `specs[i].nodeSelector` when present (EndpointSelector: plain and `any:` keys are node label keys; other sources → `unparsed_selector`; `{}` = all) | network |
| Cilium `CiliumNetworkPolicy` | none: a `nodeSelector` is rejected by Cilium → `unparsed_selector` | network |
| Cilium service selectors (`serviceSelector`, `CiliumLoadBalancerIPPool`, `CiliumBGPAdvertisement`) | not adapted: they select Services, never nodes | n/a |
| MetalLB `L2Advertisement`, `BGPAdvertisement` | `spec.nodeSelectors` (list of LabelSelectors: OR across entries, AND within; empty or absent = all nodes). Not `preferredNodeSelectors`, `serviceSelectors`, `ipAddressPoolSelectors` | network |
| MetalLB `BGPPeer` (v1beta2; v1beta1 has the same JSON shape) | `spec.nodeSelectors`, same semantics; separate from the advertisement selectors | network-control-plane |
| Core workloads | nodeSelector, required affinity, tolerations | workload; elevated in `kube-system` |

Every adapter ships positive and negative fixtures.

## Severity rules (implement exactly; document changes here)

- Start from `entry.severity`.
- `selector_depends_on_label`: if the selection becomes **empty** and the adapter is `network-control-plane`, use `critical`. If the selection shrinks but stays non-empty, go one level lower. If it grows (`NotIn` cases), use `info`.
- `toleration_missing_for_taint`: `kube-system`, network or storage criticality goes up one level, capped at `high`.
- Readiness rules: `high` when they block a drain of a control-plane node; otherwise the entry's severity.
- Clamp between `info` and `critical`.

## CLI contract

```
kubepulse analyze --snapshot DIR | --from-manifests DIR [--nodes-from DIR] --target 1.NN
                 [--current 1.NN] [--kb kb/] [--schema FILE] [--include-readiness]
                 [--out findings.json] [--format json|md]
kubepulse diff A B [--format json|md] [--include-status]
kubepulse kb validate DIR [--schema FILE] [--output text|json]   # 0 ok, 1 problems, 2 usage
kubepulse snapshot --context CTX --out DIR [--include-helm-releases]
```

Exit codes: 0 when there are no findings at `high` or above; 3 when there are; 2 for a usage or input error.

## Tests

- Tests live in `core/tests/snapshot/`, `graph/`, `kb/`, `prechange/` and `cli/` (`kubepulse analyze`/`diff`). Shared builders are in `conftest.py` (`make_entry`, `snapshot_of`, `k8s_node`, ...) and `kbhelpers.py` (`write_entry`, `facts`, `snap`).
- While working: `make test-core-affected`. A change under `kubepulse/graph/` also runs `incidents`, `kb`, `prechange` and `remediation`; one under `kubepulse/snapshot/` reaches nearly every folder, because everything reads snapshots. At handoff: the affected tests plus ruff, format and mypy; the full suite (`cd core && uv run pytest -q`) runs once before a commit. The 5,000-object benchmark is marked `slow`.
- Every KB fixture runs as a parametrized case.
- Every selector rule has unit tests.
- Every adapter has fixtures.
- A benchmark covers a 5,000-object synthetic snapshot.
- A determinism test analyzes twice and compares hashes.

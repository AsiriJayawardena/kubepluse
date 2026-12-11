# Selector semantics and required test cases

Each bullet needs at least one unit test. The semantics must match upstream. When unsure, read the upstream source (`k8s.io/apimachinery/pkg/labels`, `k8s.io/component-helpers/scheduling/corev1`, Calico `libcalico-go/lib/selector`) and cite the file in a code comment.

## Kubernetes label selectors

- `matchLabels` and `matchExpressions` are ANDed.
- Operators: `In`, `NotIn`, `Exists`, `DoesNotExist`. String form: `a=b`, `a==b`, `a!=b`, `a in (x,y)`, `a notin (x,y)`, `a`, `!a`.
- `NotIn` and `!=` match objects that **lack** the key.
- The empty selector `{}` matches everything. A missing selector means "all nodes" for nodeSelector; other fields differ, so handle and test each field.
- Values may be empty strings. Keys may carry a DNS-subdomain prefix, as in `node-role.kubernetes.io/master`.

## nodeSelector and node affinity

- `spec.nodeSelector`: equality requirements, ANDed.
- `requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms` are **ORed**; `matchExpressions` inside a term are ANDed.
- Operators: `In`, `NotIn`, `Exists`, `DoesNotExist`, `Gt`, `Lt` (integers). `matchFields` supports `metadata.name` only.
- Preferred affinity never restricts scheduling, so it never produces a finding.
- nodeSelector and required affinity are combined with AND.

## Taints and tolerations

- A toleration with `operator: Exists` and an empty `key` tolerates every taint.
- `Equal` (the default) needs the key and value to match; `Exists` ignores the value. An empty `effect` matches every effect.
- `NoSchedule` and `NoExecute` block scheduling; `PreferNoSchedule` does not.
- The DaemonSet controller adds default tolerations: `node.kubernetes.io/not-ready` and `unreachable` (NoExecute), and `disk-pressure`, `memory-pressure`, `pid-pressure`, `unschedulable`, plus `network-unavailable` for hostNetwork pods (NoSchedule). It adds no control-plane taints. Confirm this list against the DaemonSet controller for each snapshot version.

## Calico selector grammar (subset; extend under test)

- `all()`, `global()`, `has(k)`, `!has(k)`
- `k == 'v'`, `k != 'v'`, `k in {'a','b'}`, `k not in {'a','b'}`
- `&&`, `||`, `!`, parentheses
- Values in single or double quotes. Keys may contain `/`, `.`, `-` and `_`.
- Anything unknown becomes an `unparsed_selector` error, never a silent false.

## Webhooks

- Evaluate `rules` (operations, apiGroups, apiVersions, resources, scope).
- Apply `namespaceSelector` and `objectSelector` (Kubernetes label selectors).
- Read `failurePolicy` (the default for `admissionregistration.k8s.io/v1` is `Fail`; confirm it).
- Follow the backend chain: `clientConfig.service` → Service → ready endpoints (from Pods via `backs`, since Endpoints aren't in snapshots) → nodes.

## Must-pass regression cases

1. `has(node-role.kubernetes.io/master)` after removing the label from all control-plane nodes: the selection becomes empty, which is critical for a BGPPeer.
2. `has(node-role.kubernetes.io/master) || has(node-role.kubernetes.io/control-plane)`: unchanged, so no finding.
3. nodeSelector `node-role.kubernetes.io/master: ""` on a DaemonSet: control-plane nodes are lost, so a finding.
4. Affinity term A (master Exists) ORed with term B (control-plane Exists): unchanged, so no finding.
5. `NotIn [master]`: the selection grows, so `info`.
6. A toleration with an empty key and `Exists`, against the new control-plane taint: tolerated, so no finding.
7. A master toleration with `effect: NoExecute` only, against a new `NoSchedule` taint: not tolerated, so a finding.
8. containerd `1.7.24`, `1.7.0-rc.1` and `2.0.0` against `semver_lt 2.0.0`: at risk, at risk, safe. A CRI-O node with `runtime: containerd` is not evaluated.
9. Version ordering `1.9` < `1.10` < `1.24`: compare numerically.
10. A PDB with `minAvailable: 1` and 1 ready replica: drain blocked. With 2 ready replicas: not blocked.
11. A webhook with `failurePolicy: Ignore`: never fires `webhook_blocks_on_failure`.

# KubePulse Helm chart

KubePulse models a cluster's configuration and runtime behaviour and warns about risk, especially
risk introduced by version upgrades. The project overview is in the repository `README.md` and
`AGENTS.md`.

- **Values contract:** `docs/specs/config.md`. **CRDs:** `docs/specs/crds.md`. **Data path:** ADR-0004.
- **Chart version** `0.1.0`, **app version** `0.0.0-dev`, Kubernetes `>= 1.23`.

## Status: Phase 0 skeleton

| Installed now | Arrives with Phase 2 (when the images exist) |
|---|---|
| CRDs `UpgradeAssessment`, `RolloutMonitor`, `NodeFacts`, `NodeReport` | core Deployment and Service (API, UI, `/readyz`), PVC |
| Namespaces `kubepulse-system` and `kubepulse-agent` with Pod Security labels | agent DaemonSet (agent and otelcol) and its otelcol ConfigMap |
| ServiceAccounts; enumerated, least-privilege RBAC for core and agent | canary DaemonSet (and optional headless Service) |
| PriorityClass `kubepulse-agent-critical` | VictoriaMetrics single-node and kube-state-metrics (bundled mode) |
| ConfigMap `kubepulse-system/kubepulse-core-config` (the core configuration) | NetworkPolicies (`security.networkPolicies`) and the NodeFacts/NodeReport admission policy (`security.admissionPolicy`) |
| Render guards and a strict values schema | dry-run RBAC plus its admission guard (`remediation.validation.dryRun`, Phase 3) |

Every value in `docs/specs/config.md` is accepted and validated today, so a configuration written
now keeps working when the workloads arrive. With the defaults, `helm install kubepulse
charts/kubepulse` installs cleanly on kind: nothing pulls an image yet.

## Install, upgrade, uninstall

```bash
# kind sandbox (testbed): make testbed-up PROFILE=default && make install CONTEXT=kind-kubepulse-default
helm install kubepulse charts/kubepulse --namespace default            # any cluster
helm install kubepulse charts/kubepulse -n default -f charts/kubepulse/ci/kind-values.yaml
```

Cloud clusters are read-only by default. An install there needs the user's explicit approval, a
disposable `kubepulse-*` cluster and a written teardown command (AGENTS.md, Cluster safety).

### Namespaces

The chart **creates and owns** `kubepulse-system` (restricted Pod Security) and `kubepulse-agent`
(privileged Pod Security; only rendered when the agent or the canary is enabled). Their names are
fixed (ADR-0007), so there is one KubePulse installation per cluster.

The **Helm release namespace is separate**: it only holds Helm's release record. Use a namespace
that already exists, such as `default`, and **do not use `--create-namespace`**:

- Helm stores the release record before it creates the chart's objects, so the release namespace
  must exist first. If it were `kubepulse-system`, `--create-namespace` would create that namespace
  without Pod Security labels and the chart could not adopt it (Helm ownership error).
- A namespace made by `--create-namespace` is not deleted by `helm uninstall`, which would leave an
  orphan. With the record in `default`, uninstall removes every namespace the chart created.
- The chart **fails to render** when the release namespace is `kubepulse-system` or `kubepulse-agent`.

`hack/install.sh` (behind `make install` and `make uninstall`) follows this decision: release
record in `default`, no `--create-namespace`, `--kube-context` pinned to a sandbox context.

### Upgrade

```bash
kubectl apply --server-side -f charts/kubepulse/crds/     # Helm never upgrades crds/
helm upgrade kubepulse charts/kubepulse --namespace default [-f your-values.yaml]
```

An upgrade keeps data: namespaces, the PVC (Phase 2) and every custom resource stay in place. CI
checks this on kind (`hack/smoke-chart.sh`): an `UpgradeAssessment` created before the upgrade
still exists after it, with the same uid.

### Uninstall

```bash
helm uninstall kubepulse --namespace default
```

This deletes both namespaces **and everything in them**, including the SQLite PVC with the
findings from Phase 2. Back up first if you want to keep findings. Afterwards, no cluster-scoped
object of the release remains except the CRDs (checked in CI).

### CRDs

| Kind | Short name | Scope | Written by |
|---|---|---|---|
| `UpgradeAssessment` | `ua` | Cluster | users, UI, CLI (`spec`); core (`status`) |
| `RolloutMonitor` | `rmon` | Cluster | users, UI or core (`spec`); core (`status`) |
| `NodeFacts` | `nf` | Cluster | the agent on that node (`status`) |
| `NodeReport` | `nr` | Cluster | the agent on that node (`status`) |

All four are in the category `kubepulse` (`kubectl get kubepulse`), use group
`kubepulse.example.io/v1alpha1` (a placeholder until a real domain exists), have structural schemas
and a status subresource. `spec.targetVersion` must match `^1\.[0-9]{1,2}$`.

Helm installs `crds/` on the first install only, never upgrades them and **never deletes them**.
After `helm uninstall` the CRDs and every remaining custom resource stay. To remove them too:

```bash
kubectl delete crd -l app.kubernetes.io/part-of=kubepulse   # deletes all KubePulse custom resources
```

## Configuration

- `values.yaml` mirrors every key and default in `docs/specs/config.md`. `values.schema.json`
  rejects unknown keys at every level, so a typo fails at `helm install` rather than at core start-up
  (core also refuses unknown keys). `hack/check-chart.sh` fails when the values and the spec drift.
- **Core configuration contract.** The chart renders the complete values tree into
  `kubepulse-system/kubepulse-core-config`, key `config.yaml`, mounted at `/etc/kubepulse/config.yaml`.
  Core's settings model can therefore mirror `docs/specs/config.md` one to one.
- **Secrets by name only.** Every `*Secret` value (`apiKeySecret`, `tokenSecret`, `dsnSecret`,
  `peersTokenSecret`) names a Secret that the kubelet mounts into the pod as a file. The chart never
  reads Secrets and never renders them.
- `intelligence.runtime.detectors[].params` is the only free-form map; core's detector registry
  validates its keys.
- Extra schema rules: `core.watch.excludeResources` must contain `secrets`; `agent.otelcol.queueDir`
  must stay under `/var/lib/kubepulse`; `dashboard.auth.mode: token` needs `tokenSecret`;
  `core.storage.type: postgres` needs `dsnSecret`; `kb.source: configMap|git` needs its location.

### Images

`global.imageRegistry` defaults to the placeholder `ghcr.io/kubepulse`. The image name is not final
(ADR-0007): confirm or change the name before any public release. KubePulse images are published
from Phase 2. `canary.image: ""` means `<global.imageRegistry>/kubepulse-canary:<appVersion>`.

The OpenTelemetry Collector is pinned by tag and multi-arch index digest
(`otel/opentelemetry-collector-contrib:0.166.0@sha256:3e18fe04…`, includes linux/amd64 and
linux/arm64). Pin KubePulse's own images by digest once they exist (ADR-0006).

## Render guards

The chart refuses to render, with a message that starts with `kubepulse:`, when:

| Condition | Why |
|---|---|
| `dashboard.ingress.enabled` with `dashboard.auth.mode: none` | `none` is read-only and meant for `kubectl port-forward` only |
| `remediation.validation.dryRun` without `admissionregistration.k8s.io/v1` `ValidatingAdmissionPolicy` (Kubernetes 1.30+) | RBAC cannot limit a verb to dry-run; without the policy the dry-run-only guard is unenforceable |
| `remediation.mode: pull-request` without `gitops.repo` and `gitops.tokenSecret` | PR mode has nowhere to go |
| `collection.mode: existing-prometheus` without `prometheusUrl` | core has nothing to query |
| release namespace `kubepulse-system` or `kubepulse-agent` | see [Namespaces](#namespaces) |

`helm template` does not know the cluster's API kinds; add
`--api-versions admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy` to render the dry-run
option offline.

## Security

### RBAC (enumerated, least privilege)

No identity can read Secrets, no rule uses a wildcard, and no binding references a built-in role.
`hack/check-chart.sh` checks the rendered RBAC of every values file and variant.

| Identity | Grants |
|---|---|
| `kubepulse-core` (ClusterRole) | `get`, `list`, `watch` on an enumerated list: core workloads and config (`pods`, `nodes`, `namespaces`, `services`, `configmaps`, `serviceaccounts`, PVs and PVCs, quotas and limits, replication controllers), `apps`, `batch`, PDBs, HPAs, `networking.k8s.io`, storage classes and CSI drivers, priority and runtime classes, webhooks and admission policies, CRDs, API services, Events (`""` and `events.k8s.io`); adapter groups `crd.projectcalico.org`, `projectcalico.org`, `operator.tigera.io`, `cilium.io` and `metallb.io` (kinds enumerated). Full access to `upgradeassessments` and `rolloutmonitors` and their status; read-only `nodefacts` and `nodereports` |
| `kubepulse-core` (Role, `kubepulse-system`) | `create` Leases; `get`, `update`, `patch` the Lease `kubepulse-core-leader` (leader election) |
| `kubepulse-core` (Role, `kubepulse-agent`) | `get`, `list`, `watch` Leases (agent heartbeats; silent nodes) |
| `kubepulse-agent` (ClusterRole) | `get`, `list`, `watch` nodes; `get` `nodes/stats` (otelcol kubeletstats, only when `agent.otelcol.enabled`); `get`, `create`, `update`, `patch` `nodefacts`, `nodereports` and their status |
| `kubepulse-agent` (Role, `kubepulse-agent`) | `get`, `create`, `update`, `patch` Leases (heartbeat `kubepulse-agent-<node>`); `get`, `list`, `watch` pods (canary discovery, only when `canary.enabled`) |
| `kubepulse-canary` | none: no bindings, no token |

ServiceAccounts set `automountServiceAccountToken: false`; from Phase 2 the core and agent pods
opt in explicitly and the canary never does.

- **Helm releases.** `core.snapshots.includeHelmReleases` would need read access to release Secrets.
  The chart never grants it, so in-cluster core cannot decode Helm releases. Decode them with the
  CLI and your own credentials (`kubepulse snapshot`), which keeps manifest identities only.
- **Own-node writes.** RBAC cannot restrict an agent to the `NodeFacts` and `NodeReport` named after
  its node. The ValidatingAdmissionPolicy that does (`docs/specs/crds.md`, Hardening) is rendered
  with the agent DaemonSet in Phase 2, where the cluster supports it. Until then no pod runs as the
  agent ServiceAccount.

### Pod Security and host access

| Namespace | Enforce | Why |
|---|---|---|
| `kubepulse-system` | `restricted` (audit and warn `restricted`) | core and UI: non-root, read-only root filesystem, all capabilities dropped, seccomp `RuntimeDefault` |
| `kubepulse-agent` | `privileged` | the agent needs hostNetwork and hostPath, which no lower level admits |

**Agent trade-off (ADR-0004).** The agent runs with `hostNetwork: true` so that its control channel
(heartbeat Lease, `NodeReport`, `NodeFacts`) reaches the API server over the node network and keeps
working when the pod network (CNI) fails, which is the failure KubePulse must report. It also lets
the agent probe remote canary pods through the node's routing table, the path that broke in the
Reddit incident. The cost: the agent shares the node's network namespace, and its namespace must
run the privileged Pod Security level. The mitigations: the agent and canary are isolated in their
own namespace; no container sets `privileged: true`, adds capabilities or mounts the CRI or Docker
socket; host mounts are read-only except `/var/lib/kubepulse`; and the agent's RBAC is the short
list above.

Host paths the agent pod mounts (Phase 2, `docs/specs/agent-protocol.md`):

| Host path | Mode | Container | Why |
|---|---|---|---|
| `/sys/fs/cgroup` | read-only | agent | cgroup version (`NodeFacts.cgroup`) |
| `/var/lib/kubelet/config.yaml` | read-only | agent | kubelet configuration facts |
| `/etc/kubernetes/manifests` | read-only | agent | static-pod images and flags (key, cert and token values are redacted) |
| `/var/log/pods` | read-only | agent | log-template mining; raw lines never leave the node |
| `/etc/cni/net.d` | read-only | agent | CNI configuration file names and MTU |
| `/proc/sys/kernel/random/boot_id` | read-only | agent | reboot detection (upgrade window) |
| `/var/lib/kubepulse` | read-write | agent, otelcol | Drain state and the otelcol persistent queue |
| `/` at `/hostfs` | read-only | otelcol | the `hostmetrics` receiver (`root_path: /hostfs`) |

Runtime, kernel and OS versions come from the Node object through the API, so the CRI socket is
never mounted.

**Core trade-off.** `core.hostNetwork: true` (off by default) keeps core's API watches alive on
clusters where pod-to-API-server traffic also breaks during a CNI failure. No Pod Security level
below `privileged` admits hostNetwork, so the chart then sets `kubepulse-system` to enforce
`privileged` while audit and warn stay `restricted`, keeping violations visible. Prefer the default
unless your CNI loses the SNAT path to the API server.

**NetworkPolicies** (Phase 2) restrict core and UI ingress and the metrics store's ingress. Some
CNIs do not enforce NetworkPolicies for hostNetwork traffic, so they cannot constrain the agent.

## Platform limits

| Platform | Values and limits |
|---|---|
| kind | `ci/kind-values.yaml`: small resources, SQLite, bundled metrics, one core replica. Every testbed profile |
| GKE Standard | `ci/gke-values.yaml`. The managed control plane hides control-plane nodes: no static-pod facts, scenarios S1 and S11 do not apply |
| GKE Autopilot | `agent.enabled=false`, `canary.enabled=false`: Autopilot rejects hostNetwork and allows hostPath only under `/var/log/`. API-level analysis and kube-state-metrics features still work; node-level checks report `unknown`. Check current GKE docs |
| EKS (node groups) | `ci/eks-values.yaml`. Needs a working StorageClass for the SQLite PVC (the file assumes the EBS CSI driver and a `gp3` class); check `kubectl get storageclass` on your cluster. Managed control plane as for GKE |
| EKS Fargate | Fargate profiles do not run DaemonSets: `agent.enabled=false`, `canary.enabled=false`. Check current AWS docs |
| AKS | Defaults. Managed control plane as for GKE. Not yet tested |
| OpenShift | Untested. The agent needs a SecurityContextConstraints that admits hostNetwork and the hostPath mounts above; Pod Security labels alone are not enough |
| Managed control planes (all) | No control-plane nodes are visible, so static-pod and kubelet facts for them are `null`, and checks that need them report `unknown` |

## Known gaps (tracked for Phase 2)

- `core.replicas` defaults to 2 (spec), but SQLite lives on a ReadWriteOnce PVC that two pods on
  different nodes cannot share. The `ci/` values use 1; Phase 2 must settle replicas with SQLite.
- `security.networkPolicies` and `security.admissionPolicy` default to `true` but render nothing
  until Phase 2.

## Development

```bash
bash hack/check-chart.sh                       # make test-chart: lint, kubeconform, RBAC, guards, schema
python hack/gen-crd-schemas.py                 # after editing crds/: regenerate schemas/
python hack/gen-crd-schemas.py --crd-meta-schema   # also regenerate the CustomResourceDefinition schema
```

- `schemas/` holds JSON schemas generated from `crds/` for kubeconform
  (`-schema-location 'charts/kubepulse/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'`),
  plus a strict `CustomResourceDefinition` schema derived from the Kubernetes v1.37.4 OpenAPI
  document, because kubeconform's default catalogue has none. `--check` fails when they are stale.
- `tests/crs/` holds valid custom resources (the `crds.md` examples) and invalid ones;
  `tests/crds/invalid/` holds broken CRDs. `hack/check-chart.sh` validates all of them.
- `ci/*.yaml` are values files; each is linted, rendered and validated.
- Neither `schemas/` nor `tests/` is packaged (`.helmignore`).

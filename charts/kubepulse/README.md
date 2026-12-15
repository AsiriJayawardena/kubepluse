# KubePulse Helm chart

KubePulse models a cluster's configuration and runtime behaviour and warns about risk, especially
risk introduced by version upgrades. The project overview is in the repository `README.md` and
`AGENTS.md`.

- **Values contract:** `docs/specs/config.md`. **CRDs:** `docs/specs/crds.md`. **Data path:** ADR-0004.
- **Chart version** `0.1.0`, **app version** `0.0.0-dev`, Kubernetes `>= 1.23`.

## Status: Phase 2, slice 1

| Installed now | Arrives later in Phase 2 |
|---|---|
| CRDs `UpgradeAssessment`, `RolloutMonitor`, `NodeFacts`, `NodeReport` | otelcol sidecar and its ConfigMap (`agent.otelcol` is accepted and validated, not yet rendered) |
| Namespaces `kubepulse-system` and `kubepulse-agent` with Pod Security labels | VictoriaMetrics single-node and kube-state-metrics (bundled mode) |
| ServiceAccounts; enumerated, least-privilege RBAC for core and agent | the NodeFacts/NodeReport admission policy (`security.admissionPolicy`) |
| PriorityClass `kubepulse-agent-critical` | the dashboard bundle (served by core) and ingress |
| ConfigMap `kubepulse-system/kubepulse-core-config` (the core configuration) | dry-run RBAC plus its admission guard (`remediation.validation.dryRun`, Phase 3) |
| core Deployment, Service (8080 API, 8081 metrics) and SQLite PVC | |
| NetworkPolicy `kubepulse-core`: default-deny ingress for the core pod (`security.networkPolicies`) | |
| agent DaemonSet (hostNetwork) and canary DaemonSet (pod network) | |
| Render guards and a strict values schema | |

Every value in `docs/specs/config.md` is accepted and validated, so a configuration written now
keeps working when the remaining workloads arrive. The images are not published yet: build them and
load them into kind with `make images CONTEXT=kind-kubepulse-default` (`hack/images.sh`), then
`make install CONTEXT=kind-kubepulse-default`. `ci/kind-values.yaml` points the chart at those local
images (`global.imageRegistry: kubepulse.local`, `images.pullPolicy: Never`).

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
(ADR-0007): confirm or change the name before any public release. KubePulse images are not
published yet.

The chart-only top-level key `images` (documented in `docs/specs/config.md`, "Chart-only values";
not passed to core) selects them: `<global.imageRegistry>/<images.<c>.name>:<tag>[@<digest>]`, with
the tag defaulting to the chart `appVersion`. Set `images.<c>.digest` to pin an image by digest.
`canary.image`, when set, overrides `images.canary`. `images.pullPolicy` applies to all three.

The OpenTelemetry Collector is pinned by tag and multi-arch index digest
(`otel/opentelemetry-collector-contrib:0.166.0@sha256:3e18fe04…`, includes linux/amd64 and
linux/arm64). The Dockerfiles pin their base images by digest (`core/Dockerfile`,
`agent/Dockerfile`); pin KubePulse's own images by digest once they are published (ADR-0006).

### Core

- One Deployment (`kubepulse-core`), a ClusterIP Service (`8080` API and `/healthz`, `/readyz`;
  `8081` metrics) and, with `core.storage.type: sqlite`, a ReadWriteOnce PVC `kubepulse-core-data`
  (`core.storage.sqlite.size`, `storageClass`). Container: UID 65532, read-only root filesystem,
  capabilities dropped, seccomp `RuntimeDefault`; writable paths are the PVC and `/tmp`.
- **Replicas and SQLite.** SQLite has one writer, so with `core.storage.type: sqlite` the chart runs
  **one** replica with the `Recreate` strategy whatever `core.replicas` says (the spec default is 2).
  More than one replica needs Postgres (not available in core yet).
- The pod rolls when `kubepulse-core-config` changes (checksum annotation).
- Mounts a `dashboard.auth.tokenSecret` Secret (key `token`) at `/etc/kubepulse/auth` in token mode.
  Other `*Secret` values (provider key, Git token, Postgres DSN) are not mounted yet: core has no
  reader for them in this slice.
- Core logs `list forbidden` warnings for API resources the chart deliberately does not grant
  (for example Roles, ClusterRoles, CertificateSigningRequests, FlowSchemas). Least privilege is
  enumerated; those resources are simply absent from the snapshot.

## Render guards

The chart refuses to render, with a message that starts with `kubepulse:`, when:

| Condition | Why |
|---|---|
| `dashboard.ingress.enabled` with `dashboard.auth.mode: none` | `none` is read-only and meant for `kubectl port-forward` only |
| `remediation.validation.dryRun` without `admissionregistration.k8s.io/v1` `ValidatingAdmissionPolicy` (Kubernetes 1.30+) | RBAC cannot limit a verb to dry-run; without the policy the dry-run-only guard is unenforceable |
| `remediation.mode: pull-request` without `gitops.repo` and `gitops.tokenSecret` | PR mode has nowhere to go |
| `collection.mode: existing-prometheus` without `prometheusUrl` | core has nothing to query |
| `core.hostNetwork: true` with `dashboard.auth.mode: none` | core listens on every interface, so on the host network the unauthenticated API would be served on every node IP, outside NetworkPolicy |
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
| `kubepulse-agent` (ClusterRole) | `get`, `list`, `watch` nodes; `get` `nodes/stats` (otelcol kubeletstats, only when `agent.otelcol.enabled`, default off until the sidecar ships); `get`, `create`, `update`, `patch` `nodefacts`, `nodereports` and their status |
| `kubepulse-agent` (Role, `kubepulse-agent`) | `get`, `create`, `update`, `patch` Leases (heartbeat `kubepulse-agent-<node>`); `get`, `list`, `watch` pods (canary discovery, only when `canary.enabled`) |
| `kubepulse-canary` | none: no bindings, no token |

ServiceAccounts set `automountServiceAccountToken: false`; the core and agent pods opt in
explicitly (`automountServiceAccountToken: true`) and the canary never does.

- **Helm releases.** `core.snapshots.includeHelmReleases` would need read access to release Secrets.
  The chart never grants it, so in-cluster core cannot decode Helm releases. Decode them with the
  CLI and your own credentials (`kubepulse snapshot`), which keeps manifest identities only.
- **Own-node writes.** RBAC cannot restrict an agent to the `NodeFacts` and `NodeReport` named after
  its node. The ValidatingAdmissionPolicy that does (`docs/specs/crds.md`, Hardening) is **not
  rendered yet** (later in Phase 2): until then any agent pod can write another node's `NodeFacts`
  and `NodeReport`. Treat the agent namespace as trusted.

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

**The agent runs as root (UID 0)**, with `allowPrivilegeEscalation: false`, a read-only root
filesystem and **every capability dropped**. This is the one exception to "non-root" (AGENTS.md
rule 17): on kubeadm and kind nodes `/etc/cni/net.d` is mode 0700 and `/var/log/pods` 0750, both
root-owned, and static-pod manifests are typically 0600. The owner of a file needs no capability to
read it, so root without capabilities reads exactly those files and nothing else. The canary runs as
UID 65532, on the pod network, with no API access and no token.

Host paths the agent pod mounts (`docs/specs/agent-protocol.md`). Each is mounted at its host path
under `/host`, and single files use hostPath type `File`, directories `Directory`:

| Host path | Mode | Container | Why |
|---|---|---|---|
| `/sys/fs/cgroup` | read-only | agent | cgroup version (`NodeFacts.cgroup`) |
| `/var/lib/kubelet/config.yaml` | read-only | agent | kubelet configuration facts (`agent.facts.readKubeletConfig`); absent on EKS and GKE, where the cloud presets set it `false` |
| `/var/lib/kubelet/kubeadm-flags.env` | read-only | agent | kubelet flags on kubeadm (`hostPaths.kubeadmFlagsEnv`; set `false` where the file does not exist) |
| `/etc/default/kubelet` | read-only | agent | `KUBELET_EXTRA_ARGS` on Debian-family nodes (`hostPaths.etcDefaultKubelet`; set `false` where absent) |
| `/etc/kubernetes/manifests` | read-only | agent | static-pod images and flags (key, cert and token values are redacted) (`agent.facts.readStaticPods`) |
| `/var/log/pods` | read-only | agent | log-template mining; raw lines never leave the node. Mounted only when `agent.logTemplates.enabled` (default `false` until log mining ships) |
| `/etc/cni/net.d` | read-only | agent | CNI configuration file names and MTU |
| `/proc/sys/kernel/random/boot_id` | read-only | agent | reboot detection (upgrade window) |
| `/var/lib/kubepulse` | read-write | agent | upgrade-window state (`window.json`), Drain state, and later the otelcol persistent queue; `DirectoryOrCreate` |
| `/` at `/hostfs` | read-only | otelcol | the `hostmetrics` receiver (`root_path: /hostfs`); rendered with the otelcol sidecar |

With `canary.peersTokenSecret` set (for CNIs that rewrite the agent's source address on its way to
the canary), the kubelet also mounts that Secret, key `token`, read-only at `/etc/kubepulse/peers`
in both the agent and the canary. It is a Secret volume, not a hostPath, and no RBAC rule reads it.

`hack/check-chart.sh` fails when a rendered workload is privileged, adds a capability, has a
writable root filesystem, mounts a hostPath read-write other than `/var/lib/kubepulse`, mounts a
container-runtime socket, or mounts `/` or `/var/lib/kubelet` themselves (their listed files and
subdirectories are fine). The otelcol sidecar's `/` at `/hostfs` will need an explicit exception in
that check when it ships. The cloud presets are also checked to mount none of the files above that
do not exist there.

Runtime, kernel and OS versions come from the Node object through the API, so the CRI socket is
never mounted.

**Core trade-off.** `core.hostNetwork: true` (off by default) keeps core's API watches alive on
clusters where pod-to-API-server traffic also breaks during a CNI failure. No Pod Security level
below `privileged` admits hostNetwork, so the chart then sets `kubepulse-system` to enforce
`privileged` while audit and warn stay `restricted`, keeping violations visible. Prefer the default
unless your CNI loses the SNAT path to the API server.

**NetworkPolicies** (`security.networkPolicies`, default `true`). Auth mode `none` serves cluster
state without credentials, and core listens on all pod interfaces, so any pod could otherwise read
it through the ClusterIP Service. The chart renders `kubepulse-core` in `kubepulse-system`: a
default-deny-ingress policy for the core pod. It allows the kubelet's probes (node-originated
traffic, which the common CNIs permit without a rule) and, only when `dashboard.ingress.enabled`
(which needs token or oidc auth), TCP 8080 from any namespace, because the ingress controller's
namespace is unknown to the chart; narrow it with your own policy. `kubectl port-forward` is not
subject to NetworkPolicy. The metrics port 8081 is not opened yet (the bundled VictoriaMetrics rule
arrives with that stack), and egress is not restricted. Enforcement needs a CNI that implements
NetworkPolicy (kind's kindnet does from v0.24; Calico, Cilium and the cloud CNIs do). Some CNIs do
not enforce policies for hostNetwork pods, so `core.hostNetwork` with auth `none` fails to render
and the agent is not constrained. Turn the policy off with `security.networkPolicies=false`.

## Platform limits

**Operating system and architecture.** The core Deployment and the agent and canary DaemonSets set `nodeSelector: {kubernetes.io/os: linux}` (a fixed value; the chart has no nodeSelector value), so they never land on Windows nodes, and `hack/chart_checks.py` asserts it. The core, agent and canary images are **linux/amd64 only** for now. On arm64 nodes (Graviton, Ampere, Apple-silicon kind) the pods fail with `exec format error`; multi-arch builds are still to do. The chart does not set a `kubernetes.io/arch` selector, so on a mixed-architecture cluster the pods can still be scheduled onto arm64 nodes and fail there.

| Platform | Values and limits |
|---|---|
| kind | `ci/kind-values.yaml`: small resources, SQLite, bundled metrics, one core replica. Every testbed profile |
| GKE Standard | `ci/gke-values.yaml` (turns off `hostPaths.*` and `agent.facts.readKubeletConfig`: the kubelet configuration is not at `/var/lib/kubelet/config.yaml` on COS; the preset's comments cite the source and mark what is UNVERIFIED). The managed control plane hides control-plane nodes: no static-pod facts, scenarios S1 and S11 do not apply |
| GKE Autopilot | `agent.enabled=false`, `canary.enabled=false`: Autopilot rejects hostNetwork and allows hostPath only under `/var/log/`. API-level analysis and kube-state-metrics features still work; node-level checks report `unknown`. Check current GKE docs |
| EKS (node groups) | `ci/eks-values.yaml` (turns off `hostPaths.*` and `agent.facts.readKubeletConfig`: on AL2023 the kubelet configuration is `/etc/kubernetes/kubelet/config.json`; Bottlerocket and AL2 paths are UNVERIFIED). Needs a working StorageClass for the SQLite PVC (the file assumes the EBS CSI driver and a `gp3` class); check `kubectl get storageclass` on your cluster. Managed control plane as for GKE |
| EKS Fargate | Fargate profiles do not run DaemonSets: `agent.enabled=false`, `canary.enabled=false`. Check current AWS docs |
| AKS | Defaults. Managed control plane as for GKE. Not yet tested |
| OpenShift | Untested. The agent needs a SecurityContextConstraints that admits hostNetwork and the hostPath mounts above; Pod Security labels alone are not enough |
| Managed control planes (all) | No control-plane nodes are visible, so static-pod and kubelet facts for them are `null`, and checks that need them report `unknown` |

## Known gaps (tracked for Phase 2)

- `security.admissionPolicy` defaults to `true` but renders nothing yet, so any agent can write
  another node's NodeFacts and NodeReport. `security.networkPolicies` renders the core policy only;
  the metrics store and agent policies come with the bundled stack.
- The otelcol sidecar, VictoriaMetrics and kube-state-metrics are not rendered yet, so the data
  channel is not running and core reports `metrics_store: checked: false`.
- Single-node SQLite means core is not highly available (see Core).

## Supply chain

Images are built from base images pinned by digest (`golang:1.23.12-bookworm`, distroless static,
`python:3.12-slim`); uv is copied from `ghcr.io/astral-sh/uv` pinned by digest. The CI smoke job
generates one SPDX SBOM per image with syft (v1.57.2), uploads them as the `sbom` artifact, and
scans each with grype (v0.122.1), both downloaded by version and SHA-256. The job fails only on
critical findings that have a fix available (`--only-fixed --fail-on critical`); other findings
are printed in the log. Image signing is not done yet.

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

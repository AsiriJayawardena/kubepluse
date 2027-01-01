# KubePulse Helm chart

KubePulse models a cluster's configuration and runtime behaviour and warns about risk, especially
risk introduced by version upgrades. The project overview is in the repository `README.md` and
`AGENTS.md`.

- **Values contract:** `docs/specs/config.md`. **CRDs:** `docs/specs/crds.md`. **Data path:** ADR-0004.
- **Chart version** `0.2.0`, **app version** `0.0.0-dev`, Kubernetes `>= 1.23`.

## Status: Phase 2, slice 2b

| Installed now | Arrives later |
|---|---|
| CRDs `UpgradeAssessment`, `RolloutMonitor`, `NodeFacts`, `NodeReport`, `RemediationFix` (used only by approved fixes, ADR-0011) | the NodeFacts/NodeReport admission policy (`security.admissionPolicy`) |
| Namespaces `kubepulse-system` and `kubepulse-agent` with Pod Security labels | the dashboard ingress |
| ServiceAccounts; enumerated, least-privilege RBAC for core, agent and kube-state-metrics | dry-run RBAC plus its admission guard (`remediation.validation.dryRun`, Phase 3) |
| PriorityClass `kubepulse-agent-critical` | a canary NetworkPolicy |
| ConfigMap `kubepulse-system/kubepulse-core-config` (the core configuration) | |
| core Deployment, Service (8080 API, 8081 metrics) and SQLite PVC; LLM key and dashboard token mounts | |
| agent DaemonSet (hostNetwork) with the otelcol sidecar (`agent.otelcol.enabled`), canary DaemonSet (pod network) | |
| bundled metrics stack (`collection.mode: bundled`): VictoriaMetrics single-node (StatefulSet, PVC, Service `kubepulse-vm`) and kube-state-metrics | |
| in-cluster model (`remediation.localModel.enabled`, default off): llama.cpp server, PVC, Service `kubepulse-llm`, generated key, NetworkPolicy ([In-cluster model](#in-cluster-model)) | |
| approved fixes (`remediation.fix.enabled`, default off): Deployment `kubepulse-fixer`, its permissions and NetworkPolicy, two admission policies ([Approved fixes](#approved-fixes)) | |
| NetworkPolicies for core, VictoriaMetrics and kube-state-metrics (`security.networkPolicies`) | |
| Render guards and a strict values schema | |

Every value in `docs/specs/config.md` is accepted and validated. The KubePulse images are not
published yet: build them and load them into kind with `make images CONTEXT=kind-kubepulse-default`
(`hack/images.sh`), then `make install CONTEXT=kind-kubepulse-default`. `ci/kind-values.yaml` points
the chart at those local images (`global.imageRegistry: kubepulse.local`, `images.pullPolicy: Never`)
(the sidecar and VictoriaMetrics auth are on by default, so the file only sets what differs).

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

Apply the CRDs first on every upgrade, not only when you know they changed. An agent newer than its `NodeFacts` CRD writes status fields the API server prunes, for example `status.kubelet.flag_files` (added 2026-12-25). Each collection then differs from what the object holds, so the agent rewrites the status every `agent.facts.intervalMinutes`, and core sees those fields as unknown.

An upgrade keeps data: namespaces, the core PVC `kubepulse-core-data`, the metrics PVC
`kubepulse-vm-data` and every custom resource stay in place. CI checks this on kind
(`hack/smoke-chart.sh`): an `UpgradeAssessment` created before the upgrade still exists after it,
and both PVCs keep their uid.

### Uninstall

```bash
helm uninstall kubepulse --namespace default
```

This deletes both namespaces **and everything in them**, including the SQLite PVC with the
findings and the VictoriaMetrics PVC with the metrics. Back up first if you want to keep them.
With approved fixes on, first let the last fix end ([Pause and turn off](#pause-and-turn-off)).
Afterwards, no cluster-scoped object of the release remains except the CRDs (checked in CI). The
otelcol write-ahead log stays on each node under `/var/lib/kubepulse` (a hostPath; empty unless
the store was unreachable at the time).

### CRDs

| Kind | Short name | Scope | Written by |
|---|---|---|---|
| `UpgradeAssessment` | `ua` | Cluster | users, UI, CLI (`spec`); core (`status`) |
| `RolloutMonitor` | `rmon` | Cluster | users, UI or core (`spec`); core (`status`) |
| `NodeFacts` | `nf` | Cluster | the agent on that node (`status`) |
| `NodeReport` | `nr` | Cluster | the agent on that node (`status`) |
| `RemediationFix` | `rfix` | Namespaced (`kubepulse-system`) | core (`spec`); the fixer (`status`). None exist while approved fixes are off (ADR-0011) |

All five are in the category `kubepulse` (`kubectl get kubepulse`), use group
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
- **Core configuration contract.** The chart renders the complete values tree, minus the chart-only
  keys `images`, `hostPaths` and `platform`, into `kubepulse-system/kubepulse-core-config`, key
  `config.yaml`, mounted at `/etc/kubepulse/config.yaml`. Core's settings model can therefore mirror
  `docs/specs/config.md` one to one. One value is derived: in bundled mode
  `collection.prometheusUrl` (which must be left empty in the values) is rendered as
  `http://kubepulse-vm.kubepulse-system.svc:8428`, so core always queries `collection.prometheusUrl`.
- **Secrets by name only.** Every `*Secret` value (`apiKeySecret`, `tokenSecret`, `dsnSecret`,
  `peersTokenSecret`) names a Secret that the kubelet mounts into the pod as a file. The chart never
  reads Secrets and never renders them.
- `intelligence.runtime.detectors[].params` is the only free-form map; core's detector registry
  validates its keys.
- Extra schema rules: `core.watch.excludeResources` must contain `secrets`; `agent.otelcol.queueDir`
  must stay under `/var/lib/kubepulse`; `dashboard.auth.mode: token` needs `tokenSecret`;
  `core.storage.type: postgres` needs `dsnSecret`; `kb.source: configMap|git` needs its location;
  `collection.mode: bundled` needs `prometheusUrl` and `remoteWriteUrl` empty (the chart derives them).

### Images

`global.imageRegistry` defaults to the placeholder `ghcr.io/kubepulse`. The image name is not final
(ADR-0007): confirm or change the name before any public release. KubePulse images are not
published yet.

The chart-only top-level key `images` (documented in `docs/specs/config.md`, "Chart-only values";
not passed to core) selects them: `<global.imageRegistry>/<images.<c>.name>:<tag>[@<digest>]`, with
the tag defaulting to the chart `appVersion`. Set `images.<c>.digest` to pin an image by digest.
`canary.image`, when set, overrides `images.canary`. `images.pullPolicy` applies to all three.

Third-party images are pinned by tag and multi-arch index digest (each index includes linux/amd64
and linux/arm64), pulled `IfNotPresent` whatever `images.pullPolicy` says, and checked by
`hack/check-chart.sh` (`chart_checks.py pinned-images`):

| Image | Value | Reference | linux/amd64 size (compressed) |
|---|---|---|---|
| OpenTelemetry Collector contrib | `agent.otelcol.image` | `otel/opentelemetry-collector-contrib:0.166.0@sha256:3e18fe04181de50bdd72e23ad4a4d6214b54351e63d496f1c58127cc4541ad7f` | 116 MB, pulled on every node |
| VictoriaMetrics single-node (`-scratch`: no shell) | `images.victoriametrics` | `docker.io/victoriametrics/victoria-metrics:v1.158.0-scratch@sha256:9f41a91a12e6e71405f6312110a2e1c624be056bc0438de351b86b3a8afaa93d` | 15 MB |
| kube-state-metrics | `images.kubeStateMetrics` | `registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.21.0@sha256:f087de8d12aa88c73469aaec9e72371c299bab95ee662144ba7a31ce848b0b47` | 20 MB |

The digests were read with `docker buildx imagetools inspect` (no pull). VictoriaMetrics LTS lines
are Enterprise-only, so the chart pins the latest open-source release. The Dockerfiles pin their
base images by digest (`core/Dockerfile`, `agent/Dockerfile`); pin KubePulse's own images by
digest once they are published (ADR-0006).

### Core

- One Deployment (`kubepulse-core`), a ClusterIP Service (`8080` API and `/healthz`, `/readyz`;
  `8081` metrics) and, with `core.storage.type: sqlite`, a ReadWriteOnce PVC `kubepulse-core-data`
  (`core.storage.sqlite.size`, `storageClass`). Container: UID 65532, read-only root filesystem,
  capabilities dropped, seccomp `RuntimeDefault`; writable paths are the PVC and `/tmp`.
- **Replicas and SQLite.** SQLite has one writer, so with `core.storage.type: sqlite` the chart runs
  **one** replica with the `Recreate` strategy. `core.replicas` defaults to 1, and the chart
  **refuses to render** SQLite with `core.replicas` above 1 (no silent override). More than one
  replica needs `core.storage.type: postgres`.
- The pod rolls when `kubepulse-core-config` changes (checksum annotation).
- Mounts a `dashboard.auth.tokenSecret` Secret (key `token`) at `/etc/kubepulse/auth` in token
  mode, and a `remediation.provider.apiKeySecret` Secret (key `apiKey`) at `/etc/kubepulse/llm`
  whenever that value is set (see [AI provider](#ai-provider)). Both are read-only Secret volumes,
  mode 0440, without `subPath`, so the kubelet refreshes a rotated value. The paths are the
  defaults of core's `--token-file` and `--llm-api-key-file` (`docs/specs/config.md`, "Runtime
  options"); the chart passes no flags and relies on those defaults. The Git token and the
  Postgres DSN are not mounted yet: core has no reader for them.
- Core logs `list forbidden` warnings for API resources the chart deliberately does not grant
  (for example Roles, ClusterRoles, CertificateSigningRequests, FlowSchemas). Least privilege is
  enumerated; those resources are simply absent from the snapshot.

## Metrics stack (collection)

ADR-0004: the agent's data channel and a reused metrics store; KubePulse builds no TSDB.

### Bundled mode (`collection.mode: bundled`, the default)

| Object (namespace `kubepulse-system`) | What |
|---|---|
| StatefulSet and Service `kubepulse-vm` | VictoriaMetrics single-node, one replica, `-retentionPeriod` from `collection.bundled.victoriametrics.retention`, resources from values (requests = limits). UID 65532, read-only root filesystem, no token. Probes on `/health` |
| PVC `kubepulse-vm-data` | `collection.bundled.victoriametrics.storage`, the cluster's default StorageClass. A separate object rather than a `volumeClaimTemplate`, so changing the size is an ordinary PVC update (expansion where the StorageClass allows it) |
| ConfigMap `kubepulse-vm-scrape` | `-promscrape.config`: kube-state-metrics (`honor_labels`), core's `:8081/metrics` and, with approved fixes, the fixer's, every 15 s, static targets through their Services (no API access for VictoriaMetrics) |
| Deployment, Service, ClusterRole(Binding) `kubepulse-kube-state-metrics` | `collection.bundled.kubeStateMetrics.enabled`; see [RBAC](#rbac-enumerated-least-privilege). Resources are fixed in the chart (requests 50m/128Mi, limits 200m/256Mi) |

- **Core queries** `http://kubepulse-vm.kubepulse-system.svc:8428` (PromQL at `/api/v1/query` and
  `/api/v1/query_range`); the chart renders this URL into core's config as `collection.prometheusUrl`.
- **Agents remote-write** to `http://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write`, by the
  Service's ClusterIP with `collection.storeAddress.mode: auto` (the default; see
  [Remote-write address](#remote-write-address-collectionstoreaddress) below), by the DNS name with `dns`.
- `ci/kind-values.yaml` uses 2 days of retention, 2Gi of storage and 100m/256Mi.
- **Every `resources` block accepts `cpuLimit`** (core, agent, otelcol, canary, VictoriaMetrics):
  the CPU request stays `cpu`, the limit becomes `cpuLimit` when set. Memory is always request = limit.
- **Authentication (`platform.metricsAuth.enabled`, default `true`).** Port 8428 accepts remote
  write, queries and admin calls, so a pod that reaches it could write fake `kubepulse_*` series that
  feed the dashboard and the runtime detectors, read every series, or delete data. Two layers:
  the NetworkPolicy (below), and, when enabled, HTTP basic auth on every endpoint
  (`-httpAuth.username`/`-httpAuth.password`) plus auth keys on the admin endpoints
  (`-deleteAuthKey`, `-snapshotAuthKey`, `-forceMergeAuthKey`, `-forceFlushAuthKey`, `-reloadAuthKey`,
  `-configAuthKey`, `-flagsAuthKey`, `-pprofAuthKey`, `-metricsAuthKey`, `-search.resetCacheAuthKey`;
  names checked against the v1.158.0 documentation). The credentials are a random Secret
  `kubepulse-vm-auth` that the chart generates (also in `kubepulse-agent` for the sidecars), kept
  across `helm upgrade` through `lookup`, and handed to the containers as environment variables
  (VictoriaMetrics expands `%{ENV}` in its flags itself), so no value appears in a manifest argument.
  otelcol authenticates through the `basicauth` extension. Core reads the credentials from the
  mounted Secret through `--metrics-auth-dir` (`docs/specs/config.md`).
  Probes switch to TCP, because `httpGet` cannot carry the credentials. To read the password:
  `kubectl -n kubepulse-system get secret kubepulse-vm-auth` (decode it yourself; the chart and its
  checks never print it). With the in-cluster model on, the chart also renders
  `kubepulse-llm-key` (below); these are the only two Secrets it renders. helm uninstall removes them.

### Existing Prometheus (`collection.mode: existing-prometheus`)

VictoriaMetrics and kube-state-metrics are not rendered (`collection.bundled.*` is ignored).
Core queries `collection.prometheusUrl` (required). kube-state-metrics is assumed to run already,
scraped by your Prometheus. The agents' sidecars remote-write to `collection.remoteWriteUrl`;
Prometheus needs its remote-write receiver on (`--web.enable-remote-write-receiver`). Remote-write
authentication is not supported yet. **Without `remoteWriteUrl`** the sidecar instead exposes a
scrape endpoint on the pod IP (the node IP on the host network), port 9471: add a scrape job for
the agent pods' `otel-metrics` port. Then nothing is buffered: data from a store or network outage
is lost, which weakens the runtime detectors.

### Data channel: the otelcol sidecar (`agent.otelcol.enabled`)

The sidecar (`templates/agent-otelcol-config.yaml`) was written and checked against the pinned
collector, contrib 0.166.0, and runs as shown on kind:

| Part | Configuration |
|---|---|
| Receivers | `prometheus` scraping the agent at `127.0.0.1:9469` every 15 s (plus the collector's own metrics at `127.0.0.1:9470`); `kubelet_stats` every 30 s, groups `node` and `pod`, with the agent's ServiceAccount (`nodes/stats` get) |
| Processors | `memory_limiter` (80% of `resources.memory`, what the container reserves; `GOMEMLIMIT` is set to 80% too), `resource` (`node` = this node; `namespace` and `pod` from the kubelet stats), `batch` |
| Exporter | `prometheus_remote_write` with `retry_on_failure` and its write-ahead log at `agent.otelcol.queueDir`; endpoint `${file:/run/kubepulse/otelcol/remote-write-url}` with the bundled store and `collection.storeAddress.mode: auto`, the literal URL otherwise |
| Extensions | `health_check` at `127.0.0.1:13133` (the probes) |
| Resources | `agent.otelcol.resources`: request 100m CPU, 256Mi memory; limits 500m CPU (`cpuLimit`), 512Mi memory (`memoryLimit`) |

- **Resources and QoS.** The memory limit is 512Mi because the pages of the 413 MB `otelcol-contrib` binary count against it. On kind the sidecar uses about 440 MiB: 390 MiB are the binary's pages and 50 MiB its own data (2026-12-28). With less room it reads its program from the disk again and again. At 128Mi a cold start after a Docker restart (the same as a node reboot) never answered its startup probe (2026-12-24). At 256Mi it usually settled, but one of three sidecars kept reading 85 MB/s, enough to make etcd on the same disk time out (2026-12-28).
  - The pages are cache: the node takes them back when it needs memory. So the chart reserves 256Mi and raises only the limit. The collector's own data stays within 80% of the 256Mi, whatever the limit is.
  - The 500m CPU limit lets a cold start through.
  - The CPU request stays 100m, so the agent pod is **Burstable**, not Guaranteed. On a node short of memory, Burstable pods are evicted before Guaranteed ones; the agent's PriorityClass (`agent.priorityClass`) keeps it ahead of ordinary workloads.
  - To keep it Guaranteed, set `cpuLimit` equal to `cpu`, for example 200m for both, and expect slower cold starts.
  - A slim collector build would shrink the binary and this budget (agent-protocol.md, "Lifecycle and budgets").

- **Buffering.** The pinned collector's remote-write exporter does not support `sending_queue`,
  so the `file_storage` extension cannot back it. Its write-ahead log on the agent's
  `/var/lib/kubepulse` hostPath is the persistent queue: data written while the store is
  unreachable is sent when it is back. Checked on kind: with VictoriaMetrics scaled to zero for
  168 s, the log grew to about 400 KiB on a node and the probe series came back without the gap.
  The log has **no size cap**, so `agent.otelcol.queueSizeMiB` is not enforced; it grows with the
  length of the outage (about 8 MiB per hour per node on the kind testbed).
- **Names and labels.** `translation_strategy: UnderscoreEscapingWithoutSuffixes`: the agent's
  names are kept (`kubepulse_probe_success_ratio`, `kubepulse_probe_latency_seconds_bucket`,
  `kubepulse_upgrade_window`), and kubelet stats have no unit suffix (`k8s_node_cpu_usage`,
  `k8s_node_memory_working_set`, `k8s_pod_memory_working_set`, ...). Every series carries `node`;
  kubelet pod series also `namespace` and `pod`. `target_info` and scope labels are off, so a
  collector upgrade does not create new series.
- **Kubelet TLS** (`platform.kubeletTls`). The receiver verifies the kubelet's serving certificate;
  `insecureSkipVerify` exists but is never a default and no CI values file sets it. With `caFile: ""`
  it uses the cluster CA, which works where the cluster CA signs kubelet serving certificates
  (`serverTLSBootstrap`; UNVERIFIED per cloud). kubeadm and kind kubelets serve a self-signed
  certificate that names only the host name: `ci/kind-values.yaml` sets
  `caFile: /var/lib/kubelet/pki/kubelet.crt` (that file holds the certificate and its own CA; the
  key is never mounted) and `endpointHost: nodeName`. The endpoint uses an IPv4 host IP literal
  with `endpointHost: hostIP`; IPv6-only nodes need `nodeName`.
- **No hostmetrics.** The collector runs as root (it must write the log on the root-owned
  `/var/lib/kubepulse`; a non-root container cannot create it there without `CAP_CHOWN`). Mounting
  the host root at `/hostfs` for `hostmetrics` would let a root container read every root-owned
  file on the node, including kubelet and control-plane keys and mounted Secrets, so the chart does
  not mount it. `kubelet_stats` gives node CPU, memory, filesystem and network; load average and
  paging are not collected.
- **Ports.** The health (13133) and self-metrics (9470) ports are on the node's loopback and are
  not declared as container ports, so they cannot block scheduling next to another host-network
  collector. A collector that already uses those ports on a node makes the sidecar fail its
  listener (visible in its log).

#### Remote-write address (`collection.storeAddress`)

With the store's DNS name as the endpoint, a broken cluster DNS stops the data channel once the
sidecar's connections close: in scenario S5 on kind the sidecars logged `no such host` and queued
for the whole outage, so kubelet stats and the agents' own series stalled. With the bundled store
and `collection.storeAddress.mode: auto` (the default) the chart avoids DNS here:

- The agent pod gets an **init container `store-endpoint`** (the agent image, running
  `kubepulse-agent resolve-remote-write` as UID 65532 with the agent's resources; see
  [Pod Security and host access](#pod-security-and-host-access)). Once per pod start it reads the
  Service `kubepulse-vm` through the API server, which the pod reaches by address, and writes the
  remote-write URL with the host replaced by the Service's ClusterIP into a memory emptyDir
  (`/run/kubepulse/otelcol/remote-write-url`, 1Mi limit). otelcol reads it as its endpoint; basic
  auth is unchanged. The network path is the same as before: the DNS name resolved to that ClusterIP.
- **Only the bundled store's own URL is rewritten**: plain `http`, with a host that names the
  Service (`kubepulse-vm.kubepulse-system.svc`, optionally with the cluster domain). An `https` URL
  or any other host stays as it is.
- **Transient errors are retried** for up to 10 s (timeouts, refused connections, 429, 5xx; 250 ms
  backoff doubling to 2 s), which covers a node that has just rebooted and whose kube-proxy has not
  written its rules yet. **Anything else keeps the DNS URL** (headless Service, port not served,
  403, a missing Service, or errors lasting the whole 10 s), and the init container always exits 0,
  also after a panic, so it never stops the agent and its heartbeat from starting. Its log line says
  `mode` (`service` or `dns`), `attempts` and, for `dns`, the reason. If it cannot write the file at
  all, the otelcol sidecar fails to start (its log names the missing file) while the agent keeps
  running.
- **RBAC:** a Role `kubepulse-agent` in `kubepulse-system` with `get` on that one Service
  (`resourceNames: [kubepulse-vm]`), bound to the agent ServiceAccount.
- **Visibility:** `kubepulse_agent_remote_write_address{node,mode}` is 1 for the mode the pod
  started with. The agent re-reads the Service every 10 minutes (one cached read per node).
- **Recreating the store Service needs an agent restart.** A ClusterIP never changes while its
  Service exists, but a Service deleted and created again (for example `kubectl delete service`
  followed by `helm upgrade`, which leaves the agent pods running) usually gets a new one, and the
  sidecars keep writing to the old address, queueing in their write-ahead log.
  `kubepulse_agent_remote_write_address_stale` turns 1 and the agent logs a warning; then restart
  the agents, and the queued data replays:
  `kubectl -n kubepulse-agent rollout restart daemonset/kubepulse-agent`. The same metric is 1 on
  a pod that started with the DNS URL (the API server was unreachable at that moment) while the
  Service is usable now; a restart moves it to the ClusterIP.

With `collection.storeAddress.mode: dns`, or with an existing Prometheus, none of this renders: no
init container, no Role, the literal URL, and no extra API calls.

## AI provider

KubePulse talks to any OpenAI-compatible endpoint (`remediation.provider`); the chart bundles no
model server. Everything sent passes the redaction layer and is audited (AGENTS.md, rules 14 and
16). Core's egress NetworkPolicy opens the port of `baseUrl` (see [NetworkPolicies](#security)).

**Hosted provider.** Create the Secret yourself, in `kubepulse-system`, with the key `apiKey`. The
chart only references it and never reads or renders it; the kubelet mounts it read-only at
`/etc/kubepulse/llm/apiKey`, where core reads it. The chart creates `kubepulse-system`, so create
the Secret after the first install, then upgrade with the provider values:

```bash
kubectl -n kubepulse-system create secret generic kubepulse-llm --from-file=apiKey=/dev/stdin   # paste the key, then Ctrl-D
helm upgrade kubepulse charts/kubepulse -n default --reuse-values \
  --set remediation.provider.baseUrl=https://api.openai.com/v1 \
  --set remediation.provider.model=<model id> \
  --set remediation.provider.apiKeySecret=kubepulse-llm
```

With `apiKeySecret` set, core refuses to start without the file (unless `remediation.mode` is
`none`), and sends the key only to `baseUrl`. The settings view shows where data goes. The file
path is core's `--llm-api-key-file` default (`docs/specs/config.md`, "Runtime options"), which the
chart's mount matches; `hack/check-chart.sh` asserts the mount (`chart_checks.py llm-key`).

**Local model server.** No key is needed (`apiKeySecret: ""`). Point `baseUrl` at the server's
OpenAI-compatible path and set `model` to a model it has loaded:

| Server | `baseUrl` |
|---|---|
| Ollama (on a host or in the cluster) | `http://<host>:11434/v1` |
| LM Studio (its local server) | `http://<host>:1234/v1` |
| vLLM | `http://<host>:8000/v1` |

The default `http://ollama.kubepulse-system.svc:11434/v1` assumes an Ollama Service you run in
`kubepulse-system` yourself. A server on your workstation is reached from kind through the Docker
host address (for example `host.docker.internal` on Docker Desktop), and the server must listen on
an address the cluster can reach, not only on `127.0.0.1`.

**When cluster DNS fails.** Core reaches the provider the way it reaches the metrics store. With
`remediation.provider.address.mode: auto` (the default), a `baseUrl` that names an in-cluster Service
goes to the Service's ClusterIP from core's own cache, so it needs no DNS. For any other host core
resolves the name and reuses the last good answer for up to `maxStaleMinutes` (30) while resolution
fails, which helps only when core used the provider within that time. `mode: dns` always uses DNS. The
`Host` header, the TLS server name and the certificate check stay the URL's host (`docs/specs/config.md`,
"Reaching the model provider").

### Log patterns in the questions

When an application crashes, the reason is often only in its log. The model does not see logs unless you turn
on both of these:

```yaml
agent:
  logTemplates:
    enabled: true      # the agents read container logs on the node and mask them
remediation:
  grounding:
    logPatterns: true  # the last patterns before a restart go into the questions
```

A question about an incident ("Explain with AI" and the pick of a fix) then has what a container of it logged
last before it restarted: at most three patterns each, such as `password authentication failed for user <*>`.
Raw log lines stay on the node. The patterns pass the redaction layer a second time, and the audit log keeps
what was sent.

- **Both are off by default.** Masking is not perfect: the name of a customer that looks like an ordinary word
  stays readable. With a hosted model the patterns leave the cluster. With the in-cluster model they do not.
- **`logPatterns` without `agent.logTemplates.enabled` has no effect.** The chart renders, and the notes after the
  install and core's log say so. It is harmless, and somebody who has to stop the reading of logs in a hurry can
  do that with one value.
- **Only here.** The dashboard cannot turn it on (`docs/specs/config.md`, "Runtime overrides").
- **It changes only what the model reads.** Code still works out the possible fixes, no rule and no check reads
  a log, and a person approves each change.

## In-cluster model

`remediation.localModel.enabled=true` runs a small language model inside the cluster, so "Suggest a
fix" works with no hosted provider, no key to manage, no per-call cost and no internet at run time
(the download aside). It is **off by default** and chart-only (core never sees the key
`remediation.localModel`; `docs/specs/config.md`, "Chart-only values").

```bash
helm upgrade --install kubepulse charts/kubepulse -n default --set remediation.localModel.enabled=true
kubectl -n kubepulse-system logs deploy/kubepulse-llm -c fetch-model -f    # the first start downloads the model
```

**What it renders** (`templates/localmodel.yaml`; all in `kubepulse-system`):

| Object | Detail |
|---|---|
| Deployment `kubepulse-llm` | One replica, Recreate. llama.cpp's `llama-server` (`images.localModel`: `ghcr.io/ggml-org/llama.cpp:server-b13360@sha256:7a29ee87...`, CPU, MIT licence, about 316 MB compressed). Non-root UID 65532, read-only root filesystem, no capabilities, seccomp `RuntimeDefault`, no ServiceAccount token. Flags: `--model`, `--alias`, `--host 0.0.0.0`, `--port 8080` (the binary's default is 9931), `--ctx-size`, `--parallel 1`, `--cache-ram 0` and `--load-mode none` ("Memory while it runs" below), `--api-key-file`. Startup, readiness and liveness probes on `/health`. Prefers core's node ("During a network failure" below) |
| Init container `fetch-model` | The same image (it carries `curl` and `sha256sum`, so no second image is pinned). Downloads the pinned URL into the PVC when the file is missing or its SHA-256 differs, verifies the SHA-256 of the download, and **fails on a mismatch**. A present, verified file is never downloaded again |
| PVC `kubepulse-llm-models` | `storage.size` (what the preset needs: 5Gi, `large` 10Gi): the model file. Kept by `helm upgrade`; deleted when you disable the option or uninstall (the model is downloaded again on the next enable) |
| Service `kubepulse-llm` | Port 8080 |
| Secret `kubepulse-llm-key` | Key `apiKey`, random, kept across `helm upgrade` by `lookup` (`helm template` renders a fresh one, for linting only). Mounted into the server (`--api-key-file`) and into core at `/etc/kubepulse/llm/apiKey`. Core sends it only to the Service URL. Rotate it by deleting the Secret and running `helm upgrade`: core re-reads the file when it changes, and the server, which reads the key only at start, is restarted by the pod's `checksum/llm-key` annotation. With GitOps tools that render with `helm template` (Argo CD, Flux with post-rendering), `lookup` returns nothing, so every sync generates a new key and restarts the server. Create the Secret yourself in that case |
| NetworkPolicy `kubepulse-llm` | Ingress: TCP 8080 only from core. Egress: DNS and TCP 443 to any address (the download; NetworkPolicy matches addresses and ports, never host names, so it cannot be limited to Hugging Face, and it stays open after the download) |

Core is wired automatically: `remediation.provider` is rendered as `baseUrl:
http://kubepulse-llm.kubepulse-system.svc:8080/v1`, `model: <alias>` and the generated key. Core allows
a key over plain http for `*.svc` hosts, and redaction still applies (and may be turned off only for
cluster-local providers). Leave `baseUrl`, `model`, `apiKeySecret` and `timeoutSeconds` of the provider at
their defaults: any other value is a render error.

**During a network failure.** That is when someone needs an explanation, so core depends on neither
cluster DNS nor, where possible, the network between nodes to reach its model:

- Core connects to the Service's ClusterIP from its own cache (`remediation.provider.address`).
- The pod prefers core's node (a preferred pod affinity), because traffic inside a node survives when
  the routes between nodes are gone. One way only: core prefers the metrics store and never the model,
  or a large model could pull core away from the store.

The placement is a preference, not a guarantee. The scheduler decides it once, when it places the pod,
from the core pod that runs at that moment. The model server ends up on another node when core's node
lacks the memory, when its volume belongs to another node (node-local storage, or a disk in another
zone), when it is placed before core, or when core moves later. Check it with
`kubectl -n kubepulse-system get pods -o wide -l 'app.kubernetes.io/component in (core,llm)'`. To place it
again, delete its pod; with node-local storage turn the option off and on again, which downloads the model
again.

**Models.** Pinned by Hugging Face repository commit and SHA-256 (values checked 2026-12-16 against
the registry, `large` 2026-12-28; the init container recomputes the checksum of what it downloads).

| `preset` | Model file | Size | Licence | Use |
|---|---|---|---|---|
| `tiny` | Qwen2.5-0.5B-Instruct q4_k_m | 491 MB | Apache-2.0 | Very small nodes. Expect weak grounded fixes |
| `default` | Qwen2.5-1.5B-Instruct q4_k_m | 1.12 GB | Apache-2.0 | The default |
| `better` | Qwen2.5-1.5B-Instruct q8_0 | 1.89 GB | Apache-2.0 | More precise, more memory and time |
| `large` | Qwen2.5-7B-Instruct q4_k_m (bartowski's conversion: Qwen's own file comes in two parts) | 4.68 GB | Apache-2.0 | Better answers, 3 to 5 minutes each on 4 vCPUs. Needs a node with 5.5 GiB of free memory ("The large preset" below) |

**Why there is no 3B preset.** Qwen2.5-3B-Instruct is under the **Qwen Research License**, which
allows research or evaluation use only ("Non-Commercial"). A preset would put a non-commercial model
one flag away from a production install, so it is not offered. You may still name any GGUF file with
`remediation.localModel.custom` (`url` over https, `sha256` required, `alias`); **you** are then
responsible for its licence.

**Disk and memory.** The model file (above) lives on the PVC, and the image adds about 316 MB in each
node that runs it (about 1.5 GB for the default preset in a kind node). The server needs at least the
model's size in memory plus the context cache. The three small presets ask for 3Gi, as request and as limit;
`large` requests 5632Mi and may use 7Gi. All ask for 1 CPU with no CPU limit. The request is never below
real use, on purpose: the scheduler could then pick a node that does not have the memory, and the server is
killed there under pressure. The other side of that: the pod stays `Pending` while no node has that much
memory that other pods have not requested.
Set `resources.memory` to change the amount; the limit follows, unless you set `resources.memoryLimit` too.
`kubectl top pod -l app.kubernetes.io/component=llm` shows the use. On an 8 GB laptop running kind, use
`tiny` if the node comes under memory pressure.

**Memory while it runs.** Two flags keep it flat.

The server runs with `--cache-ram 0`, so it keeps no old prompts in memory. llama.cpp's own default keeps up
to 8192 MiB of them
([server README, `--cache-ram`](https://github.com/ggml-org/llama.cpp/blob/b13360/tools/server/README.md)),
more than the pod's whole limit. Measured without the flag on 2026-12-27 (default preset): each new prompt
of 4,000 tokens added about 110 MiB, from 1.05 GiB after the first to 2.45 GiB after the fourteenth, and the
server was killed (OOMKilled) while it read its 20th different prompt. The price of the flag: only the last
prompt is kept, so asking an earlier question again takes as long as a new one.

It also runs with `--load-mode none`, so the model is in the server's own memory and not memory-mapped from
the volume. Near the limit the kernel drops mapped pages, and the server then reads them from the disk again
for every word: it hangs instead of failing. With the flag, a limit that is too low shows at the start.

| Memory with both flags (2026-12-27, 4 vCPUs, `contextSize` 12288) | At the start | After each of 3 new prompts of 4,000 tokens | Peak |
|---|---|---|---|
| `default` | 1.44 GiB | 1.51 GiB | 1.51 GiB |
| `large` | 5.09 GiB | 5.24 GiB | 5.43 GiB |

**Measured (one sample).** First live run of `hack/smoke-localmodel.sh` on 2026-12-20, build `f489f27`,
with `contextSize` 12288: kind on a Windows laptop (Docker Desktop, 8 CPUs, 7.7 GiB), CPU only, preset
`default`. These are single measurements, not benchmarks; your hardware and network will differ.

| What | Measured |
|---|---|
| Model download and SHA-256 check (1.04 GB) | 8.5 min (about 2 MB/s) |
| llama.cpp image pull | 4 min 49 s |
| Server | Runs as UID 65532, ready with 0 restarts; a request without the key gets 401 |
| Memory (llama-server working set, idle after load, `contextSize` 12288) | 1,612 MiB |
| One "Suggest a fix", request to completion (includes first-request warm-up) | 175 s |

**Development check with two models.** 2026-12-26, on an Azure VM (Standard_D4as_v6: 4 vCPUs, 16 GiB, no
GPU) with kind inside and `contextSize` 12288. These are development measurements, not guarantees.

| Model | One "Explain with AI" answer (7 answers each) |
|---|---|
| `default` (1.5B q4_k_m) | 48 to 100 s |
| Qwen2.5-7B-Instruct q4_k_m (the file of `large`) | 169 to 299 s |

**The large preset** brings its own memory and volume size. Set the time an answer may take yourself:

```yaml
remediation:
  localModel:
    enabled: true
    preset: large
    timeoutSeconds: 900        # answers took 3 to 5 minutes on 4 vCPUs, and a full pack takes longer
```

- **Memory:** one node must have 5632Mi that no other pod has requested. The chart refuses a limit of 5Gi or
  less, because the server is killed at that limit while it starts.
- **Volume:** 10Gi, because the file has 4.36 GiB and the files of earlier presets stay on the volume. A volume
  that already exists grows only when its StorageClass allows expansion (kind's does not), and `helm upgrade`
  fails otherwise. Turn the option off first, which deletes the volume, or set `storage.size` to the size it has
  when the file fits.
- **Start:** the server may take 30 minutes to read the file before Kubernetes restarts it, which is enough for
  a volume that reads 2.6 MB/s. The first start also downloads 4.68 GB before that.

A model of your own (`custom`) needs `url` with the commit in it, `sha256`, `alias` and `resources.memory`, and
`storage.size` when its file does not fit into 5Gi. It must be one file, not a split model.

**Context size and timeout.** Core sends up to `remediation.grounding.maxContextTokens` (6000) tokens
of evidence plus instructions and asks for `remediation.provider.maxTokens` (1500) in the answer, so
the default `contextSize` is 12288 (4096 was too small). With `remediation.suggest.secondTry: reason` (default
`"off"`, in quotes) core asks once more when a check stops the model's patch, and sends the first answer along.
`NOTES.txt` then counts the answer twice and warns when `contextSize` is below that sum, and a suggestion with a
second try takes about twice as long. A 175 s answer is longer than core's default provider timeout (120 s), so the chart renders
`remediation.localModel.timeoutSeconds` (default 300) as core's `remediation.provider.timeoutSeconds`.
Setting `remediation.provider.timeoutSeconds` to anything but 120 while the local model is on is a
render error: set `remediation.localModel.timeoutSeconds` instead.

**Quality.** In that run the model's answer was rejected at the schema step of the validation chain
("the manifest's apiVersion and kind differ from patch.target"). The chain worked as designed and
nothing was shown as a fix. Expect this: a 1.5B model's patches may often fail validation, because
schema-constrained JSON (`response_format` `json_schema`) guarantees valid JSON, not a correct fix. A
larger model (`custom`) or a hosted provider is the alternative when you need more usable suggestions.
No tokens-per-second figure from a primary source exists for these models; the times above are the only
ones here.

Not yet checked: the `better` and `tiny` presets, other hardware, and on a cluster, whether the pod lands
on core's node and whether core still reaches it there without cluster DNS or without the routes between
nodes.
Run `bash hack/smoke-localmodel.sh kind-kubepulse-default` (sandbox only; it downloads about 1.4 GB).

**Switching to a hosted provider** (for example `gpt-4o-mini`): turn the option off and use the
[AI provider](#ai-provider) values; the PVC and the model are deleted with it.

```bash
helm upgrade kubepulse charts/kubepulse -n default --reuse-values \
  --set remediation.localModel.enabled=false \
  --set remediation.provider.baseUrl=https://api.openai.com/v1 \
  --set remediation.provider.model=gpt-4o-mini \
  --set remediation.provider.apiKeySecret=kubepulse-llm-hosted   # a Secret you create, key apiKey
```

## Pull-request mode

`remediation.mode: pull-request` adds an "Open pull request" action to suggestions that passed
validation (`POST /api/v1/remediations/{id}/pull-request`, docs/specs/api.md "Pull requests"). Core
finds the object's manifest in your GitOps repository, edits only the changed lines of that file, and
opens a pull request (GitHub) or merge request (GitLab) from the branch `kubepulse/fix-<id>`. It
never applies anything to the cluster, never pushes to the base branch and never merges: you review
and merge, and your GitOps tool syncs. Suggestions flagged unsafe, a whole-manifest suggestion, or a
patch that writes a credential-looking value are refused.

1. Create a token scoped to the one repository. GitHub: a fine-grained personal access token (or a
   GitHub App installation token) with Contents and Pull requests read and write. GitLab: a project
   access token with the `api` scope and the Developer role.
2. Store it in a Secret with the key `token` in `kubepulse-system` (the chart never creates or reads
   it; core reads the mounted file `/etc/kubepulse/gitops/token` and re-reads it when you rotate it):

   ```bash
   kubectl -n kubepulse-system create secret generic kubepulse-git --from-file=token=./git-token
   ```

3. Set the values and upgrade:

   ```bash
   helm upgrade kubepulse charts/kubepulse -n default --reuse-values \
     --set remediation.mode=pull-request \
     --set remediation.gitops.provider=github \
     --set remediation.gitops.repo=https://github.com/acme/gitops \
     --set remediation.gitops.baseBranch=main \
     --set remediation.gitops.tokenSecret=kubepulse-git
   ```

**Where the file is.** Core follows Argo CD tracking metadata (the `argocd.argoproj.io/tracking-id`
annotation or the `app.kubernetes.io/instance` label, then the Application's source path), then Flux
(the `kustomize.toolkit.fluxcd.io/name` labels, then the Kustomization's path), and searches that
directory for the one document that declares the object. Add `pathMapping` rules for repositories
without either, or as a fallback:

```yaml
remediation:
  gitops:
    pathMapping:
      - match: {kind: BGPPeer}
        path: network/calico/            # a directory: searched for the document
      - match: {kind: Deployment, namespace: shop, name_regex: "^web"}
        path: "apps/{namespace}/{name}.yaml"
```

Helm charts and Kustomize patches outside the searched path cannot be edited; core refuses with the
reason and the places it looked.

**What the chart adds in this mode.**

- A read-only mount of the token Secret (key `token`) at `/etc/kubepulse/gitops/token`.
- Read-only (`get`, `list`, `watch`) access for core to Argo CD `applications`, Flux `kustomizations`
  and `gitrepositories`, so it can follow tracking metadata. Core reduces them on ingest: inline
  Helm values, parameters, plugin env, patches and Flux substitute values are dropped and
  credentials are stripped from repository URLs before anything reaches its cache or snapshots.
- Egress to the Git host's port (the `remediation.gitops.repo` URL's port). On 443 (an https URL
  without a port, or `owner/repo`) nothing is added: core may already reach TCP 443 on every address
  for the API server. Another port (`https://git.example.com:8443/...`) is opened to every address
  except the link-local ranges. The Git host's address is not known to the chart, and a
  NetworkPolicy cannot name a host: narrow it with an egress proxy or a CNI-specific policy (for
  example Cilium `toFQDNs`).

Every Git host request is written to the audit log (`GET /api/v1/audit`, actions `gitops.*`) with
the repository, branch, file and pull request URL, never the token. Titles and descriptions pass
the redaction layer; the commit itself carries the real change.

## Approved fixes

With `remediation.fix.enabled`, KubePulse can carry out a fix after a person approved exactly that change
(ADR-0011; every key is in `docs/specs/config.md`, "Approved fixes"). It is off by default. Off means that
the chart installs nothing that can write to a workload, and `hack/check-chart.sh` checks that in every render.

1. Core computes the possible fixes for a finding or an incident. Each is one small change to one object,
   never free text from a model. The fixer sends each one to the API server as a dry run.
2. A person reads the exact change in the dashboard and approves it. The approval is for this change only.
3. The fixer makes the change, and core watches the workload. When the change does not work, or when nobody
   can tell, the fixer puts the old values back.

The fixer is a program of its own, the Deployment `kubepulse-fixer`. It runs core's image under its own
ServiceAccount, with one replica that asks for 50m CPU and 64Mi and is limited to 500m and 256Mi. Core itself
gets no permission on a workload.

### Turn it on

- **Kubernetes 1.30 or newer.** Two admission policies hold the fixer to your list, and they need
  ValidatingAdmissionPolicy v1.
- **Token auth or OIDC** (`dashboard.auth.mode`). With `none`, anybody who reaches the dashboard could approve.
- **A list of what may be changed.** There is no default. The namespaces must exist before you install,
  because the chart puts a Role in each of them.
- **The CRDs of this chart version**, when you upgrade ([Upgrade](#upgrade)).

```yaml
dashboard:
  auth: {mode: token, tokenSecret: kubepulse-dashboard-token}
remediation:
  fix:
    enabled: true
    namespaces: [shop, web]
    objects:
      - {apiVersion: v1, kind: ConfigMap, namespace: kube-system, name: coredns}
      - {apiVersion: crd.projectcalico.org/v1, kind: BGPPeer, name: my-peer}
      - {apiVersion: example.com/v1, kind: Widget, namespace: shop, name: blue, resource: widgets}
```

| Key | What the fixer may change |
|---|---|
| `namespaces` | Every Deployment, StatefulSet, DaemonSet and PodDisruptionBudget in these namespaces |
| `objects` | One object by its name, in a system namespace too. Leave `namespace` out when the object has none. Add `resource`, the plural name that `kubectl api-resources` prints, for a kind the chart does not know: the render tells you when it is missing |

Never possible, whatever you list: Secrets, RBAC objects, Nodes, webhook configurations and admission
policies, CustomResourceDefinitions, APIServices, KubePulse's own resources and namespaces, and whole system
namespaces ([Render guards](#render-guards)).

With the bundled metrics store, the fixer's metrics (`kubepulse_fixer_*`) are collected. For an existing
Prometheus, add a scrape job for `kubepulse-fixer.kubepulse-system.svc:8081` and a NetworkPolicy that lets
your Prometheus in.

### What the permission means

Changing a pod template is as strong as running code as that workload. Whoever controls the fixer could start
any image with the ServiceAccount of a listed workload, and could read every Secret and ConfigMap of its
namespace, because a pod template can mount them. **List only namespaces where you would give a person that
right.**

Four things hold the fixer to your list, also when it has a bug or somebody steals its token:

- **Its flags.** The chart writes them from these values. Nothing in the cluster can add to them.
- **Its permissions:** `get` and `patch` on what you list ([RBAC](#rbac-enumerated-least-privilege)). It can
  delete nothing, and create nothing but its Lease.
- **The policy `kubepulse-fixer-guard`.** The API server refuses every write of the fixer outside the list, even
  if somebody gives its ServiceAccount more rights. It also refuses a pod template that gains another
  ServiceAccount, the host's network, PID, IPC or user namespace, a `hostPath` volume, a privileged container,
  privilege escalation or an added capability. That closes the usual ways from a pod to its node. Before every
  change the fixer checks that this policy is at work: it asks for something only this policy refuses. When
  nothing refuses it, the fixer changes nothing, and its `/readyz` says why.
- **The NetworkPolicy.** The fixer can talk to the API server and to nobody else.

The policy `kubepulse-fix-approval` guards the approvals: only core writes a `RemediationFix`, and only the
fixer its status. So nobody can approve with `kubectl`, not even a cluster admin. An admin can still delete the
policies. They protect against mistakes and stolen tokens, not against the owner of the cluster.
`docs/specs/crds.md`, "Admission policies", has the exact rules.

Know these limits:

- The policies do not judge an image, a command, or a `capabilities.drop` that goes away. Going back to an
  earlier revision needs all three.
- The fixer cannot give back what the guard refuses. So a fix that takes such a right away, like the return to a
  revision without `hostNetwork`, could not be undone. It is shown as advice, and nobody can approve it.

### Pause and turn off

- **Pause** in the dashboard, or with `remediation.fix.paused: true`. New plans and approvals stop at once, and
  waiting ones are withdrawn. A fix that is being watched still finishes, undo included.
- **Turn off** in this order: pause; wait until `kubectl -n kubepulse-system get remediationfixes` shows no fix
  in the phase `Applying`, `Verifying` or `Undoing`; then set `enabled: false`, or uninstall. Without the fixer,
  nothing undoes a change any more. When it is turned on again, a change that nobody confirmed is undone, and one
  whose failed undo a person has acknowledged stays.
- **When the fixer does not come back** after a change (its node is lost, its image cannot be pulled), core says
  so after 5 minutes: the fix is `undo_failed`, with the command to undo it by hand. A fixer that comes back later
  finishes what was decided.

`hack/smoke-fixer.sh` tests all of this on a kind cluster: both policies, the permissions, and one fix from the
plan to the undo. `hack/smoke-approve.sh` tests the whole way, with core: it breaks its own apps, approves the fix
over the API, and checks that a good one stays and that a bad one is undone, also without core.

## Dashboard token auth on kind

```bash
bash hack/install.sh install kind-kubepulse-default --dashboard-token   # make install CONTEXT=... DASHBOARD_TOKEN=1
```

On a sandbox context only, this creates the Secret `kubepulse-system/kubepulse-dashboard-token` (key
`token`, 32 random bytes as URL-safe base64) unless it exists, and installs with
`dashboard.auth.mode=token`. The token goes from Python's `secrets` module through a pipe into
`kubectl create -f -`; the script never prints, logs or stores it and never reads it back. It
prints the command you can run yourself to read it. Send the token as `Authorization: Bearer
<token>`, never in a URL. Pass the flag on every later install to stay in token mode.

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
| `remediation.localModel.enabled` with `remediation.mode: none`, or with a `remediation.provider.baseUrl`, `model` or `apiKeySecret` other than the chart defaults | the chart renders the provider itself; a different value would be silently overridden |
| `remediation.localModel.custom.url` without `remediation.localModel.resources.memory` (or `memoryLimit`) | the chart knows what its presets need, not what your model needs; too little memory would only show at the first question |
| `remediation.fix.enabled` without `admissionregistration.k8s.io/v1` `ValidatingAdmissionPolicy` (Kubernetes 1.30+) | two policies hold the fixer to your list; there is no fixer without them |
| `remediation.fix.enabled` with `dashboard.auth.mode: none` | an approval needs a person who can be named |
| `remediation.fix.enabled` with neither `namespaces` nor `objects` | the fixer may change what you list and nothing else |
| `remediation.fix.namespaces` with `kube-system`, `kube-public`, `kube-node-lease`, `kubepulse-system` or `kubepulse-agent` | list the single objects you mean; KubePulse never changes itself |
| `remediation.fix.objects` with a Secret, an RBAC object, a Node, a webhook configuration, an admission policy, a CustomResourceDefinition, an APIService, a KubePulse resource, or anything in KubePulse's namespaces | these decide who may do what in the cluster |
| `remediation.fix.objects` with a kind the chart does not know and no `resource`, or with a `resource` or `namespace` that does not fit the kind | a permission needs the right plural name, and one without a namespace would be for that name in every namespace |

`helm template` does not know the cluster's API kinds; add
`--api-versions admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy` to render the dry-run
option or approved fixes offline.

## Security

### RBAC (enumerated, least privilege)

No identity can read Secrets, no rule uses a wildcard, and no binding references a built-in role.
`hack/check-chart.sh` checks the rendered RBAC of every values file and variant. It compares every
permission to write with a fixed list, one for approved fixes off and one for on.

| Identity | Grants |
|---|---|
| `kubepulse-core` (ClusterRole) | `get`, `list`, `watch` on an enumerated list: core workloads and config (`pods`, `nodes`, `namespaces`, `services`, `configmaps`, `serviceaccounts`, PVs and PVCs, quotas and limits, replication controllers), `apps`, `batch`, PDBs, HPAs, `networking.k8s.io`, storage classes and CSI drivers, priority and runtime classes, webhooks and admission policies, CRDs, API services, Events (`""` and `events.k8s.io`); adapter groups `crd.projectcalico.org`, `projectcalico.org`, `operator.tigera.io`, `cilium.io` and `metallb.io` (kinds enumerated). Full access to `upgradeassessments` and `rolloutmonitors` and their status; read-only `nodefacts` and `nodereports`. With `remediation.mode: pull-request` only: read-only Argo CD `applications`, Flux `kustomizations` and `gitrepositories` (Pull-request mode) |
| `kubepulse-core` (Role, `kubepulse-system`) | `create` Leases; `get`, `update`, `patch` the Lease `kubepulse-core-leader` (leader election) |
| `kubepulse-core` (Role, `kubepulse-agent`) | `get`, `list`, `watch` Leases (agent heartbeats; silent nodes) |
| `kubepulse-agent` (ClusterRole) | `get`, `list`, `watch` nodes; `get` `nodes/stats` (the otelcol `kubelet_stats` receiver, only when `agent.otelcol.enabled`); `get`, `create`, `update`, `patch` `nodefacts`, `nodereports` and their status |
| `kubepulse-agent` (Role, `kubepulse-agent`) | `get`, `create`, `update`, `patch` Leases (heartbeat `kubepulse-agent-<node>`); `get`, `list`, `watch` pods (canary discovery, only when `canary.enabled`) |
| `kubepulse-agent` (Role, `kubepulse-system`) | `get` on the one Service `kubepulse-vm` (`resourceNames`), for the remote-write address; only with the bundled store, `collection.storeAddress.mode: auto` and `agent.otelcol.enabled` ([Remote-write address](#remote-write-address-collectionstoreaddress)) |
| `kubepulse-kube-state-metrics` (ClusterRole; bundled) | `list`, `watch` only, on exactly the collectors in its `--resources` flag (both come from one list in `_helpers.tpl`): nodes, pods, and the daemon sets, stateful sets and deployments that own them. Only what the series catalogue and the detector features use (`kube_pod_info`, `kube_pod_container_status_restarts_total`, and `kube_pod_container_status_last_terminated_reason` for `oom_kills_rate`; all from the pods collector); add a resource only together with the series that needs it. **Not** `secrets` (kube-state-metrics enables that collector by default; the chart sets `--resources` explicitly and adds `--metric-denylist=kube_secret_.*`) and not `configmaps`. `chart_checks.py ksm` enforces all of this |
| `kubepulse-core` (Role `kubepulse-core-fixes`, `kubepulse-system`; approved fixes only) | `get`, `list`, `watch`, `create`, `patch`, `delete` `remediationfixes`, KubePulse's own resource, but not their status; `get` the Lease `kubepulse-fixer` |
| `kubepulse-fixer` (Role, `kubepulse-system`; approved fixes only) | `list` `remediationfixes`; `patch` `remediationfixes/status`; `create` Leases; `get`, `update` the Lease `kubepulse-fixer` |
| `kubepulse-fixer` (Role `kubepulse-fixer-workloads` in each of `remediation.fix.namespaces`) | `get`, `patch` `deployments`, `statefulsets`, `daemonsets`, `poddisruptionbudgets`; `get` `replicasets` ([what this means](#what-the-permission-means)) |
| `kubepulse-fixer` (Role `kubepulse-fixer-objects` in the namespace of each of `remediation.fix.objects`; a ClusterRole for objects without a namespace) | `get`, `patch` that one object (`resourceNames`); `get` `replicasets` where a Deployment is listed |
| `kubepulse-vm` (VictoriaMetrics) | none: no bindings, no token |
| `kubepulse-canary` | none: no bindings, no token |

ServiceAccounts set `automountServiceAccountToken: false`; the core, agent, kube-state-metrics and
fixer pods opt in explicitly (`automountServiceAccountToken: true`); the canary and VictoriaMetrics never do.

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
| `kubepulse-system` | `restricted` (audit and warn `restricted`) | core, UI and fixer: non-root, read-only root filesystem, all capabilities dropped, seccomp `RuntimeDefault` |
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

**The agent pod's init container `store-endpoint` runs as UID 65532** (`runAsNonRoot: true`, read-only
root filesystem, every capability dropped, no privilege escalation): it reads no host file, only the
ServiceAccount token and its memory emptyDir
([Remote-write address](#remote-write-address-collectionstoreaddress)). The token stays readable
without an `fsGroup`: the kubelet narrows a projected token to mode `0600` only when every container
of the pod runs as the same user or an `fsGroup` is set, and here the users differ (65532; 0 for the
agent and otelcol), so it keeps the default `0644`. The memory emptyDir is a tmpfs with the usual
`1777` root, so 65532 can write its file there.

**The otelcol sidecar also runs as root** under the same constraints (no capabilities, no
privilege escalation, read-only root filesystem): its write-ahead log lives on the root-owned
`/var/lib/kubepulse` hostPath, and a non-root container cannot create a directory there without
`CAP_CHOWN`. Because it runs as root it gets no host root (`/hostfs`) mount: see
[Data channel](#data-channel-the-otelcol-sidecar-agentotelcolenabled).

Host paths the agent pod mounts (`docs/specs/agent-protocol.md`). Each is mounted at its host path
under `/host`, and single files use hostPath type `File`, directories `Directory`:

| Host path | Mode | Container | Why |
|---|---|---|---|
| `/sys/fs/cgroup` | read-only | agent | cgroup version (`NodeFacts.cgroup`) |
| `/var/lib/kubelet/config.yaml` | read-only | agent | kubelet configuration facts (`agent.facts.readKubeletConfig`); absent on EKS and GKE, where the cloud presets set it `false` |
| `/var/lib/kubelet/kubeadm-flags.env` | read-only | agent | kubelet flags on kubeadm (`hostPaths.kubeadmFlagsEnv`; set `false` where the file does not exist) |
| `/etc/default/kubelet` | read-only | agent | `KUBELET_EXTRA_ARGS` on Debian-family nodes (`hostPaths.etcDefaultKubelet`; set `false` where absent) |
| `/etc/kubernetes/manifests` | read-only | agent | static-pod images and flags (key, cert and token values are redacted) (`agent.facts.readStaticPods`) |
| `/var/log/pods` | read-only | agent | log-template mining; raw lines never leave the node. Mounted only when `agent.logTemplates.enabled` (default `false`; one read-only mount per entry of `agent.logTemplates.paths`, which must be under `/var/log`). The agent never follows symlinks out of the mounted paths. Masked patterns reach a model only with `remediation.grounding.logPatterns` ([Log patterns in the questions](#log-patterns-in-the-questions)) |
| `/etc/cni/net.d` | read-only | agent | CNI configuration file names and MTU |
| `/proc/sys/kernel/random/boot_id` | read-only | agent | reboot detection (upgrade window) |
| `/var/lib/kubepulse` | read-write | agent, otelcol | upgrade-window state (`window.json`), Drain state, and the otelcol write-ahead log under `agent.otelcol.queueDir`; `DirectoryOrCreate` |
| `platform.kubeletTls.caFile` (kind: `/var/lib/kubelet/pki/kubelet.crt`) at `/etc/kubepulse/kubelet-ca/ca.crt` | read-only | otelcol | the CA that verifies the kubelet's serving certificate; a public certificate, never the key. Only when that value is set |

The host root (`/` at `/hostfs`, for `hostmetrics`) is deliberately not mounted.

With `canary.peersTokenSecret` set (for CNIs that rewrite the agent's source address on its way to
the canary), the kubelet also mounts that Secret, key `token`, read-only at `/etc/kubepulse/peers`
in both the agent and the canary. It is a Secret volume, not a hostPath, and no RBAC rule reads it.

`hack/check-chart.sh` fails when a rendered workload is privileged, adds a capability, has a
writable root filesystem, mounts a hostPath read-write other than `/var/lib/kubepulse`, mounts a
container-runtime socket, or mounts `/` or `/var/lib/kubelet` themselves (their listed files and
subdirectories are fine). `chart_checks.py otelcol` also fails on a `/hostfs` mount. The cloud
presets are also checked to mount none of the files above that do not exist there.

Runtime, kernel and OS versions come from the Node object through the API, so the CRI socket is
never mounted.

**Core trade-off.** `core.hostNetwork: true` (off by default) keeps core's API watches alive on
clusters where pod-to-API-server traffic also breaks during a CNI failure. No Pod Security level
below `privileged` admits hostNetwork, so the chart then sets `kubepulse-system` to enforce
`privileged` while audit and warn stay `restricted`, keeping violations visible. Prefer the default
unless your CNI loses the SNAT path to the API server.

**NetworkPolicies** (`security.networkPolicies`, default `true`; all in `kubepulse-system`;
`templates/networkpolicies.yaml`, checked by `chart_checks.py netpols`):

| Policy | Ingress | Egress |
|---|---|---|
| `kubepulse-core` | Default deny. Allowed: the kubelet's probes (node-originated traffic, which the common CNIs permit without a rule); TCP 8080 from any namespace only with `dashboard.ingress.enabled` (which needs token or oidc auth; the ingress controller's namespace is unknown to the chart, so narrow it with your own policy); TCP 8081 from VictoriaMetrics (bundled) | DNS (53/UDP and TCP, any address, so node-local DNS caches work); the API server (TCP 443 and 6443, any address); VictoriaMetrics pods on 8428 (bundled) or the port of `prometheusUrl`; the LLM provider's port from `remediation.provider.baseUrl` (when `remediation.mode` is not `none` or `incidents.explain` is not `off`; 443 for an https provider); the Git host's port in PR mode (from `remediation.gitops.repo`; 443, already open, for an https URL without a port or `owner/repo`); the KB git URL's port; 5432 for Postgres. With the in-cluster model on, the provider rule is instead TCP 8080 to the `kubepulse-llm` pods only |
| `kubepulse-llm` (in-cluster model) | TCP 8080 only from core | DNS; TCP 443 to any address (the model download; NetworkPolicy cannot name Hugging Face) |
| `kubepulse-vm` (bundled) | TCP 8428 only from core, the agent pods (when off the host network), and `platform.nodeCidrs` | DNS; kube-state-metrics 8080; core 8081; the fixer 8081 |
| `kubepulse-kube-state-metrics` (bundled) | TCP 8080 only from VictoriaMetrics | The API server (443, 6443) |
| `kubepulse-fixer` (approved fixes) | TCP 8081 only from the bundled VictoriaMetrics; nobody with an existing Prometheus | The API server (443, 6443). No DNS |

- **Why core egress is by port.** Kubernetes NetworkPolicy matches IP addresses and ports, never
  host names. The API server's address is not known to the chart, so TCP 443 and 6443 are one rule
  with no `to` (the metadata services serve on port 80, so an except would protect nothing there).
  Egress to Prometheus, the provider, the Git host, the KB git URL and Postgres can only be
  narrowed to the port, with two peers in one rule: `namespaceSelector: {}` (every pod in every
  namespace) and an `ipBlock` for any address except the link-local ranges (`169.254.0.0/16`,
  `fe80::/10`, `fd00:ec2::254/128`), so a base URL without a port cannot reach the cloud metadata
  service. Both peers are needed. The Kubernetes NetworkPolicy documentation says of `ipBlock`:
  "These should be cluster-external IPs, since Pod IPs are ephemeral and unpredictable"
  (kubernetes.io/docs/concepts/services-networking/network-policies/), and whether an `ipBlock`
  matches pod or node IPs depends on the CNI. Cilium by default does not, so without the
  `namespaceSelector` peer an in-cluster Prometheus, LLM (Ollama), Postgres or git server would be
  unreachable there, while kindnet and Calico would hide the bug. A self-managed API server on the
  host network is covered by the no-`to` rule. DNS stays open to any address (node-local
  DNS caches sit on a link-local address). To
  restrict by host name, use an egress proxy or a CNI-specific policy (for example Cilium's
  `toFQDNs` or Calico's domain-based rules).
- **Agents and VictoriaMetrics.** The agents run on the host network, so their remote write
  reaches VictoriaMetrics from node addresses, which a podSelector cannot match. List the node
  ranges in `platform.nodeCidrs`. With `[]`, the otelcol sidecar and `agent.hostNetwork` the policy
  would have to admit port 8428 from **any** address, so the chart **refuses to render** unless
  `platform.metricsAuth.enabled` is set. Without the sidecar nothing remote-writes, and the
  policy admits core and the agent pods only. `ci/kind-values.yaml` sets `172.16.0.0/12` (Docker's default
  bridge pools, where kind nodes get their addresses).
- **No agent or canary policy.** The agent is on the host network, outside NetworkPolicy on most
  CNIs, so its egress is not restricted and needs no rule. A canary policy is not written yet.
- Enforcement needs a CNI that implements NetworkPolicy (kind's kindnet does from v0.24; Calico,
  Cilium and the cloud CNIs do). Some CNIs do not enforce policies for host-network pods at all,
  so `core.hostNetwork` with auth `none` fails to render. `kubectl port-forward` is not subject to
  NetworkPolicy. Turn the policies off with `security.networkPolicies=false`.

## Platform limits

**Core and the bundled metrics store share a node when they can.** Both pods carry a preferred pod affinity to the other's node (`collection.mode: bundled`), because core has to read the store while the pod network between nodes is down (ADR-0004, item 6). It is a preference: neither pod waits for room there. The in-cluster model server prefers core's node the same way, but core does not prefer the model's ([In-cluster model](#in-cluster-model)). An existing Prometheus gets no affinity, so core cannot score windows from it during such a failure; they are scored late, after the network is back.

**Operating system and architecture.** Every workload (core, agent and canary, VictoriaMetrics, kube-state-metrics) sets `nodeSelector: {kubernetes.io/os: linux}` (a fixed value; the chart has no nodeSelector value), so none lands on Windows nodes, and `hack/chart_checks.py` asserts it. The third-party images are multi-arch. The core, agent and canary images are **linux/amd64 only** for now. On arm64 nodes (Graviton, Ampere, Apple-silicon kind) the pods fail with `exec format error`; multi-arch builds are still to do. The chart does not set a `kubernetes.io/arch` selector, so on a mixed-architecture cluster the pods can still be scheduled onto arm64 nodes and fail there.

| Platform | Values and limits |
|---|---|
| kind | `ci/kind-values.yaml`: small resources, SQLite, bundled metrics with the otelcol sidecar, one core replica, `platform.nodeCidrs: [172.16.0.0/12]` and the kubelet's own CA file. Every testbed profile. With Podman instead of Docker, the node addresses are elsewhere: override `platform.nodeCidrs` |
| Cloud (all), otelcol | The sidecar is on by default. Whether the cluster CA signs kubelet serving certificates is UNVERIFIED per provider; if `kubelet_stats` logs certificate errors, set `platform.kubeletTls.caFile` to the CA file on the node (AKS: `/etc/kubernetes/certs/kubeletserver.crt`, per the receiver's README; UNVERIFIED here). Optionally set `platform.nodeCidrs` to the node subnets (defence in depth next to the VictoriaMetrics basic auth). The VictoriaMetrics PVC uses the default StorageClass |
| GKE Standard | `ci/gke-values.yaml` (turns off `hostPaths.*` and `agent.facts.readKubeletConfig`: the kubelet configuration is not at `/var/lib/kubelet/config.yaml` on COS; the preset's comments cite the source and mark what is UNVERIFIED). The managed control plane hides control-plane nodes: no static-pod facts, scenarios S1 and S11 do not apply |
| GKE Autopilot | `agent.enabled=false`, `canary.enabled=false`: Autopilot rejects hostNetwork and allows hostPath only under `/var/log/`. API-level analysis and kube-state-metrics features still work; node-level checks report `unknown`. Check current GKE docs |
| EKS (node groups) | `ci/eks-values.yaml` (turns off `hostPaths.*` and `agent.facts.readKubeletConfig`: on AL2023 the kubelet configuration is `/etc/kubernetes/kubelet/config.json`; Bottlerocket and AL2 paths are UNVERIFIED). Needs a working StorageClass for the SQLite PVC (the file assumes the EBS CSI driver and a `gp3` class); check `kubectl get storageclass` on your cluster. Managed control plane as for GKE |
| EKS Fargate | Fargate profiles do not run DaemonSets: `agent.enabled=false`, `canary.enabled=false`. Check current AWS docs |
| AKS | Defaults. Managed control plane as for GKE. Not yet tested |
| OpenShift | Untested. The agent needs a SecurityContextConstraints that admits hostNetwork and the hostPath mounts above; Pod Security labels alone are not enough |
| Managed control planes (all) | No control-plane nodes are visible, so static-pod and kubelet facts for them are `null`, and checks that need them report `unknown` |

## Known gaps (tracked for Phase 2)

- `security.admissionPolicy` defaults to `true` but renders nothing yet, so any agent can write
  another node's NodeFacts and NodeReport. There is no canary NetworkPolicy yet.
- `agent.otelcol.enabled` defaults to `true`, so every agent pod gets a second (root) container, and
  `kubelet_stats` needs the kubelet's serving certificate to verify (cluster CA by default; whether each
  cloud's kubelets use it is UNVERIFIED, see Platform limits). Set it `false` for API-only installs.
- The otelcol write-ahead log has no size cap (`queueSizeMiB` is not enforced); see Data channel.
- kube-state-metrics resources are fixed in the chart; large clusters need more memory. The
  VictoriaMetrics PVC has no StorageClass value (it uses the default class).
- `platform.nodeCidrs: []` with the otelcol sidecar is refused unless `platform.metricsAuth.enabled` (the default).
- Core is scraped through its Service, so with more than one core replica the scrapes alternate
  between pods.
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
bash hack/smoke-fixer.sh kind-kubepulse-default    # after editing fixer.yaml or fixer-policies.yaml; uninstalls at the end
bash hack/smoke-approve.sh kind-kubepulse-default  # approved fixes from end to end, about 75 minutes; uninstalls at the end
```

- `schemas/` holds JSON schemas generated from `crds/` for kubeconform
  (`-schema-location 'charts/kubepulse/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'`),
  plus a strict `CustomResourceDefinition` schema derived from the Kubernetes v1.37.4 OpenAPI
  document, because kubeconform's default catalogue has none. `--check` fails when they are stale.
- `tests/crs/` holds valid custom resources (the `crds.md` examples) and invalid ones;
  `tests/crds/invalid/` holds broken CRDs. `hack/check-chart.sh` validates all of them.
- `ci/*.yaml` are values files; each is linted, rendered and validated.
- Neither `schemas/` nor `tests/` is packaged (`.helmignore`).

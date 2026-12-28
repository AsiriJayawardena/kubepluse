---
name: collection-stack
description: How KubePulse collects runtime data without building a TSDB - the otelcol sidecar (prometheus receiver, kubelet_stats, prometheus_remote_write with its write-ahead log), bundled VictoriaMetrics and kube-state-metrics, existing-Prometheus mode, metric names and labels, and the feature-availability check. Use when touching agent.otelcol, collection.*, the metrics stack templates or the PromQL feature catalogue.
---

# Collection stack

The decision is ADR-0004, the contract is `docs/specs/agent-protocol.md` ("Channels"), and the values are `docs/specs/config.md` under `collection`, `agent.otelcol` and the chart-only `platform` and `images`. We don't build a TSDB. The chart README ("Metrics stack") is the user-facing description.

## otelcol sidecar (agent pod; `agent.otelcol.enabled`, default true)

Pinned: `otel/opentelemetry-collector-contrib:0.166.0` by index digest. Template: `charts/kubepulse/templates/agent-otelcol-config.yaml`. Every key there was checked against that version's READMEs and sources (tag `v0.166.0`); re-check them when the pin moves.

| Part | Configuration | Notes |
|---|---|---|
| Receivers | `prometheus` scraping `127.0.0.1:9469` (the agent, which re-exports the local canary) every 15 s, and the collector's own metrics at `127.0.0.1:9470` | `$` in a scrape config must be written `$$` |
| | `kubelet_stats` (renamed from `kubeletstats` in 0.152.0) every 30 s, `auth_type: serviceAccount`, `metric_groups: [node, pod]` | RBAC: `nodes/stats` get. TLS from `platform.kubeletTls`: cluster CA by default, or a CA file on the node (kind/kubeadm: `/var/lib/kubelet/pki/kubelet.crt` with `endpointHost: nodeName`). Never default to `insecure_skip_verify` |
| Processors | `memory_limiter` (first; 80%/20% of `resources.memory`, the request, plus `GOMEMLIMIT` at 80% of it; the limit above it is for the binary's own pages), `resource` (`node=${env:NODE_NAME}`; `namespace`, `pod` from the kubelet resource attributes), `batch` | |
| Exporter | `prometheus_remote_write` (the old name `prometheusremotewrite` is a deprecated alias) with `retry_on_failure` and `wal.directory: <queueDir>` | **No `sending_queue`**: this exporter does not support it, so `file_storage` cannot back it. The WAL is the persistent queue, has no size cap (`queueSizeMiB` not enforced), and `truncate_frequency` (5 s) bounds the delivery delay |
| Extension | `health_check` at `127.0.0.1:13133` | |
| Telemetry | `service.telemetry.metrics.readers` pull exporter at `127.0.0.1:9470` | The default `localhost:8888` would collide with other host-network collectors |

- **Names and labels** (`translation_strategy: UnderscoreEscapingWithoutSuffixes`, `resource_constant_labels.included: [node, namespace, pod]`, `target_info` and scope labels off): `kubepulse_*` names as scraped; kubelet stats as `k8s_node_cpu_usage`, `k8s_node_memory_working_set`, `k8s_pod_memory_working_set`, ... (no unit suffix). Every series has `node`. The agent's own `node` label and the promoted resource `node` do not collide (verified: no `a;a` values).
- **No hostmetrics.** The container runs as root (the WAL is on the root-owned `/var/lib/kubepulse`), so the chart does not mount the host root at `/hostfs`: that would expose every root-owned node file. `kubelet_stats` covers node CPU, memory, filesystem and network.
- **Ports** are not declared as container ports (host network): they must not block scheduling.
- Validate the config with the pinned binary (`otelcol-contrib validate --config`) when you change it; on kind the sidecar fails fast on an unknown key.

## Bundled mode (`collection.mode: bundled`)

- **VictoriaMetrics single-node** (`images.victoriametrics`, `-scratch` variant): StatefulSet and Service `kubepulse-vm`, PVC `kubepulse-vm-data` (a separate object, not a `volumeClaimTemplate`), `-retentionPeriod` from values. Remote write at `/api/v1/write`; PromQL (MetricsQL is a superset) at `/api/v1/query` and `/api/v1/query_range`. Scrapes kube-state-metrics and core's `:8081/metrics` through `-promscrape.config` (ConfigMap `kubepulse-vm-scrape`, static targets).
- **kube-state-metrics** (`images.kubeStateMetrics`): `--resources` and its ClusterRole come from one list (`kubepulse.ksmResources`); never `secrets` or `configmaps`; list and watch only. `hack/chart_checks.py ksm` enforces it.
- Core queries `http://kubepulse-vm.kubepulse-system.svc:8428`: the chart renders it into core's config as `collection.prometheusUrl` (which must be empty in the values). Agents remote-write to the same Service: with `collection.storeAddress.mode: auto` (the default) the `store-endpoint` init container looks up its ClusterIP through the API server and otelcol reads `endpoint: ${file:/run/kubepulse/otelcol/remote-write-url}`, so cluster DNS is not on the path (agent-protocol.md "Remote-write address"); with `dns`, or an existing Prometheus, the URL stays literal.
- Auth (`platform.metricsAuth.enabled`, default true): VictoriaMetrics `-httpAuth.*` and admin auth keys from the generated Secret `kubepulse-vm-auth` (env vars, `%{ENV}` expansion); otelcol uses the `basicauth/vm` extension; core gets `--metrics-auth-dir`. Probes are TCP. The chart refuses to render otelcol with `nodeCidrs: []` and auth off.
- NetworkPolicy: 8428 only from core, agent pods and `platform.nodeCidrs` (the host-network agents' source addresses; `[]` = any address, hence the auth).

## Existing-Prometheus mode (`collection.mode: existing-prometheus`)

- No VictoriaMetrics or kube-state-metrics. Core queries `collection.prometheusUrl` (required).
- Agents remote-write to `collection.remoteWriteUrl`; Prometheus needs `--web.enable-remote-write-receiver`. Without a URL, otelcol exposes a `prometheus` exporter on `<pod IP>:9471` instead, and buffering and replay are lost; the README says so plainly.
- kube-state-metrics is assumed present. Core verifies the metric names at start-up.

## Verified on kind (`hack/smoke-chart.sh`, section 1c)

Probe series for every node, a kube-state-metrics series, and every name in core's catalogue (`core/kubepulse/service/series.py`). `kube_pod_container_status_restarts_total` has no `node` label (kube-state-metrics puts `node` on `kube_pod_info` only): join on `namespace, pod`. Replay: with the store scaled to zero for 168 s the gap filled in afterwards.

## Feature-availability check (core: start-up, every minute until the data is there, then hourly)

- For each feature in core's catalogue, run a cheap instant query. Mark each feature available, missing or partial.
- Detectors skip missing features. The settings view and the `/api/v1/overview` agents block show them, and E2 reports feature coverage per setup.

## Events

Core collects Events through its informer and Events store, not the collection stack, because they expire quickly in the API server.

## Optional sources (only if E2 shows a gap)

eBPF network metrics from an existing tool (for example Cilium Hubble metrics, or another eBPF agent) in existing-Prometheus mode. Map them into features in core's catalogue; never build eBPF code in KubePulse.

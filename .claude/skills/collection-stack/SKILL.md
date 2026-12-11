---
name: collection-stack
description: How KubePulse reuses existing telemetry - the OpenTelemetry Collector sidecar config (receivers, processors, persistent-queue remote write), bundled VictoriaMetrics single-node with scraping, kube-state-metrics, existing-Prometheus mode, the feature-availability check, Events via core informers, and optional eBPF sources. Use when configuring or changing collection, the metrics store wiring, or feature queries.
---

# Collection stack

The decision is ADR-0004, the contract is `docs/specs/agent-protocol.md`, and the values are `docs/specs/config.md` under `collection` and `agent.otelcol`. We don't build a TSDB.

## otelcol sidecar (agent pod)

| Part | Configuration | Notes |
|---|---|---|
| Receivers | `prometheus` scraping `127.0.0.1:9469/metrics` (the agent, which re-exports the local canary) | 15 s interval |
| | `hostmetrics` (cpu, memory, load, filesystem, network, paging) with `root_path: /hostfs` | Needs a read-only hostPath `/` → `/hostfs`; document the trade-off |
| | `kubeletstats` at `https://${env:NODE_IP}:10250` with `auth_type: serviceAccount` | RBAC: `nodes/stats` get. Prefer the kubelet CA; never default to `insecure_skip_verify` |
| Processors | `memory_limiter`, `resource` (adds `node=${env:NODE_NAME}`), `batch` | |
| Exporter | `prometheusremotewrite` to the metrics store, `sending_queue` with persistent storage, `retry_on_failure` | Extensions: `file_storage` (`agent.otelcol.queueDir`), `health_check` |

- Pin the collector version, and check every key against that version's docs. Run `otelcol validate --config` in CI.
- Keep the config template in `charts/kubepulse/templates/agent-otelcol-config.yaml`, rendered from values.

## Bundled mode (`collection.mode: bundled`)

- **VictoriaMetrics single-node:** a Deployment with a PVC and `-retentionPeriod` from values. It accepts remote write at `/api/v1/write` and serves PromQL (MetricsQL is a superset) at `/api/v1/query` and `/api/v1/query_range`. It scrapes kube-state-metrics and core's `:8081/metrics` through `-promscrape.config`.
- **kube-state-metrics:** bundled Deployment, scraped by VictoriaMetrics.
- Core queries `http://kubepulse-vm:8428`. Agents remote-write to the same Service.

## Existing-Prometheus mode (`collection.mode: existing-prometheus`)

- Core queries `collection.prometheusUrl`.
- Agents remote-write to `collection.remoteWriteUrl`. Prometheus needs its remote-write receiver enabled. Without a URL, otelcol falls back to exposing a scrape endpoint, and buffering and replay are lost; the docs say so plainly.
- kube-state-metrics is assumed present. Core verifies the metric names at start-up.

## Feature-availability check (core, start-up and hourly)

- For each feature in `core/kubepulse/runtime/features.yaml`, run a cheap instant query. Mark each feature available, missing or partial.
- Detectors skip missing features. The settings view and the `/api/v1/overview` agents block show them, and E2 reports feature coverage per setup.

## Events

Core collects Events through its informer and Events store, not the collection stack, because they expire quickly in the API server.

## Optional sources (only if E2 shows a gap)

eBPF network metrics from an existing tool (for example Cilium Hubble metrics, or another eBPF agent) in existing-Prometheus mode. Map them into features through `features.yaml`; never build eBPF code in KubePulse.

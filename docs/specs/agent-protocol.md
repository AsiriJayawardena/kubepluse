# Spec: node agent, canary and data paths

The decision record is ADR-0004. This file is the contract the Go code and the chart must follow.

## Pod layout (`kubepulse-agent` DaemonSet, namespace `kubepulse-agent`)

| Container | Image | Role | Ports |
|---|---|---|---|
| `agent` | `kubepulse-agent` (Go, distroless, static) | Node facts, probes of the local canary and remote canaries, log-template mining, heartbeat, `NodeReport` and `NodeFacts` | `127.0.0.1:9469` serves `/metrics`, `/healthz` (liveness), `/readyz` (readiness: configuration valid, listener up, not shutting down) |
| `otelcol` | OpenTelemetry Collector contrib (pinned) or a slim OCB build | Scrapes the agent; host and kubelet stats; remote write with a persistent queue | `127.0.0.1:13133` health |

Pod settings:
- `hostNetwork: true` and `dnsPolicy: ClusterFirstWithHostNet`.
- Priority class from `agent.priorityClass`.
- Tolerations for all `NoSchedule` and `NoExecute` taints when `tolerateControlPlane` is set.
- `updateStrategy.rollingUpdate.maxUnavailable: 10%`.

Read-only hostPath mounts:
- `/sys/fs/cgroup`
- `/var/lib/kubelet/config.yaml`
- `/etc/kubernetes/manifests`
- `/var/log/pods`
- `/etc/cni/net.d`
- `/proc/sys/kernel/random/boot_id`

Read-write hostPath mount: `/var/lib/kubepulse` (Drain state and the otelcol queue).

The `otelcol` container also mounts the host root `/` **read-only** at `/hostfs`, which the `hostmetrics` receiver needs (`root_path: /hostfs`). The chart README documents this trade-off.

Kernel version, OS image and container runtime version come from Node `status.nodeInfo` through the API. The agent never mounts the CRI socket.

## Channels

| Channel | Path | Survives pod-network (CNI) failure? | Content |
|---|---|---|---|
| Control | agent → API server, over the node network | **yes**: the API server is reachable over the node network | Lease heartbeat, `NodeReport` status, `NodeFacts` status |
| Data | agent `/metrics` → otelcol (localhost scrape) → `prometheusremotewrite` → metrics store | **buffered**: the remote write fails, the on-disk queue grows, and it replays when connectivity returns | Probe metrics, log-template counts, hostmetrics, kubeletstats |
| Canary | canary pods ↔ canary pods (pod network); agent → local canary (node-local veth) | n/a: this channel measures the failure | pod-to-pod, DNS and large-payload results |

The otelcol exporter must use `sending_queue` with persistent storage (the `file_storage` extension at `agent.otelcol.queueDir`) and `retry_on_failure` enabled. Before relying on it, check the exact config keys against the pinned collector version.

## Canary (`kubepulse-canary` DaemonSet, namespace `kubepulse-agent`, pod network)

- Listens on `canary.port` (8080). Serves `GET /ok` (2 bytes) and `GET /large` (`agent.probes.largePayload.bytes`).
- The canary has **no API access**. Its peer list arrives by `PUT /peers` from the local agent, with body `{"peers": ["10.244.1.5", ...]}`. The agent sends it every 30 s and whenever the canary pods change.
  - IP literals only, at most 5,000, and the list is replaced atomically.
  - Accepted only from its own node's host IP (`status.hostIP` through the downward API). Check this on every CNI in the matrix. Where a CNI rewrites the source address, set `canary.peersTokenSecret`: the canary then requires that bearer token instead, and the Secret is mounted into both pods.
  - Until the first PUT, the canary uses the headless Service when `canary.headlessService` is set, and otherwise probes nothing.
  - **`PUT /peers` contract** (implemented in Phase 0, `agent/internal/canary`):
    - Body: `Content-Type: application/json` only. Unknown fields and trailing data are rejected, and the body is capped at 512 KiB.
    - Peers: IP literals only. Unspecified, loopback and multicast addresses, and IPv6 addresses with a zone, are rejected. The list is deduplicated and sorted, then swapped in atomically.
    - With no token configured, the TCP source must equal `HOST_IP`; `X-Forwarded-For` is ignored.
    - With `canary.peersTokenSecret` set, `Authorization: Bearer <token>` is required **instead of** the source check. The comparison is constant-time. Tokens have at least 16 visible ASCII characters.
    - Responses: `204` accepted; `401` missing or wrong token; `403` wrong source address; `415` not JSON; `400` invalid content; `413` body too large. Error bodies never echo request content.
- Every `crossNode.intervalSeconds`, it probes every peer, runs a DNS lookup of `dns.names`, and fetches `/large` from one random peer.
- It exposes the results on `/metrics` on its pod IP. Only the **local** agent scrapes it, through the node-local veth, which keeps working when cross-node routes are gone.

The agent also probes **remote canary pod IPs from the host network**. That tests the node routing table, which is the path that broke in the Reddit incident.

## Metrics (Prometheus naming; all prefixed `kubepulse_`)

| Metric | Type | Labels |
|---|---|---|
| `kubepulse_probe_success_ratio` | gauge | `node`, `probe` (`cross_node_pod`, `cross_node_host`, `dns`, `large_payload`), `source` (`canary`, `agent`) |
| `kubepulse_probe_latency_seconds` | histogram | `node`, `probe` |
| `kubepulse_logtpl_events_total` | counter | `node`, `namespace`, `container`, `template_id`, `level` (`error`, `warn`, `info`, `unknown`) |
| `kubepulse_logtpl_new_templates_total` | counter | `node`, `namespace`, `container` |
| `kubepulse_upgrade_window` | gauge (0/1) | `node`, `reason` |
| `kubepulse_agent_queue_bytes` | gauge | `node` |
| `kubepulse_agent_heartbeat_failures_total` | counter | `node` |
| `kubepulse_agent_dropped_log_lines_total` | counter | `node`, `reason` (`rate_cap`, `parse_error`) |
| `kubepulse_agent_build_info` | gauge | `version`, `commit` |
| `kubepulse_canary_build_info` | gauge | `version`, `commit` |
| `kubepulse_canary_peers` | gauge | none (number of peers in the current list) |
| `kubepulse_canary_peer_updates_total` | counter | `result` (`accepted`, `unauthorized`, `forbidden`, `invalid`) |

## Process configuration (flags and environment)

Flags win over environment variables, which win over defaults. An invalid configuration exits with code 2 and lists every error. The chart sets these variables, and `NODE_NAME`, `POD_NAMESPACE` and `HOST_IP` come from the downward API.

| Binary | Variable | Default | Bounds |
|---|---|---|---|
| agent | `NODE_NAME` | required | at most 237 characters, so `kubepulse-agent-<node>` fits a 253-character name |
| agent | `POD_NAMESPACE` | `kubepulse-agent` | |
| agent | `KUBEPULSE_HEARTBEAT_SECONDS` | 10 (`agent.heartbeatSeconds`) | 1–300 |
| agent | `KUBEPULSE_REPORT_SECONDS` | 60 (`agent.reportSeconds`) | 10–3600, and at least the heartbeat |
| agent | `KUBEPULSE_METRICS_ADDR` | `127.0.0.1:9469` | |
| canary | `KUBEPULSE_CANARY_PORT` | 8080 (`canary.port`) | |
| canary | `KUBEPULSE_LARGE_PAYLOAD_BYTES` | 65536 (`agent.probes.largePayload.bytes`) | 1 B – 1 MiB |
| canary | `HOST_IP` | from `status.hostIP` | required unless a token file is set |
| canary | `KUBEPULSE_PEERS_TOKEN_FILE` | unset | the Secret from `canary.peersTokenSecret`, mounted as a file |
| both | `KUBEPULSE_LOG_LEVEL` | `info` | |

The agent listens on `127.0.0.1` on the host network, so its kubelet probes need `httpGet.host: 127.0.0.1`.

Template text is exported separately and redacted: core fetches it through the `NodeReport` status, which carries at most 50 new templates per period. Raw log lines never leave the node.

## Log templates (Drain)

- Tail CRI-format files under `/var/log/pods/<ns>_<pod>_<uid>/<container>/*.log`. Handle rotation and truncation.
- Mask before mining: IPs, hostnames, UUIDs, numbers, emails, tokens (`agent.logTemplates.redact`).
- Use one Drain tree per (namespace, container) with depth and similarity threshold from config, and cap templates per container (LRU).
- Persist the trees to `/var/lib/kubepulse/drain/` every 5 minutes and on shutdown, so template IDs survive restarts.
- Level detection: a JSON `level` field if present, else a regex on common level tokens, else `unknown`.

## Upgrade window marking

The agent sets `upgradeWindow.active=true` and `kubepulse_upgrade_window=1` when any of these happens:
- the node is cordoned (`spec.unschedulable`)
- the kubelet version or `boot_id` changed in the last 15 minutes
- a static-pod image changed (control-plane nodes)

It clears the window 10 minutes after none of these conditions hold. Core combines these signals with its node informer to build the `RolloutContext` (data-formats §5).

## Lifecycle and budgets

- Start-up order: heartbeat, then facts, then probes, then log mining. A failed sub-system never blocks the heartbeat.
- During a drain, DaemonSet pods normally keep running. On a reboot or kubelet restart the agent restarts and resumes from `/var/lib/kubepulse`.
- Budget: the agent stays under 100m CPU and 128Mi at p95 on a 30-pod node, and otelcol under 100m and 128Mi. `make overhead` measures both, and E2 reports them.
- API-server load: N nodes × (1 Lease renewal every 10 s, plus 1 `NodeReport` update every 60 s). Document the measured request rate.

## Failure behaviour

| Failure | Agent behaviour | What core sees |
|---|---|---|
| Pod network broken | Canary ratios fall; host-path probes fall; remote write queues | `NodeReport` probes drop (control channel), then the data replays later |
| API server unreachable from the node | Keeps probing and buffering; retries Lease renewal with backoff | Lease ages out, node marked **silent** (a finding) |
| Metrics store down | Queue grows up to `queueSizeMiB`, then the oldest data is dropped and counted | `dataChannel.droppedTotal` |
| Agent crash loop | n/a | Lease missing; node silent; pod status via informer |

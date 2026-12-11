# Spec: node agent, canary and data paths

The decision record is ADR-0004. This file is the contract the Go code and the chart must follow.

## Pod layout (`kubepulse-agent` DaemonSet, namespace `kubepulse-agent`)

| Container | Image | Role | Ports |
|---|---|---|---|
| `agent` | `kubepulse-agent` (Go, distroless, static) | Node facts, probes of the local canary and remote canaries, log-template mining, heartbeat, `NodeReport` and `NodeFacts` | `127.0.0.1:9469` serves `/metrics`, `/healthz` |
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

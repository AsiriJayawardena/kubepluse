# Spec: node agent, canary and data paths

The decision record is ADR-0004. This file is the contract the Go code and the chart must follow.

## Pod layout (`kubepulse-agent` DaemonSet, namespace `kubepulse-agent`)

| Container | Image | Role | Ports |
|---|---|---|---|
| `agent` | `kubepulse-agent` (Go, distroless, static) | Node facts, probes of the local canary and remote canaries, log-template mining, heartbeat, `NodeReport` and `NodeFacts` | `127.0.0.1:9469` serves `/metrics`, `/healthz` (startup, up to 5 minutes, then liveness), `/readyz` (readiness: configuration valid, listener up, first heartbeat attempt finished (successful or not), not shutting down) |
| `otelcol` | OpenTelemetry Collector contrib (pinned; `agent.otelcol.image`) or a slim OCB build | Scrapes the agent; kubelet stats; remote write with an on-disk write-ahead log (`agent.otelcol.enabled`) | `127.0.0.1:13133` health (startup probe up to 5 minutes, then liveness and readiness), `127.0.0.1:9470` its own metrics (neither declared as a container port, so they cannot block scheduling next to another host-network collector); `<pod IP>:9471` scrape endpoint only in existing-Prometheus mode without `remoteWriteUrl` |
| `store-endpoint` (init container) | `kubepulse-agent`, running `kubepulse-agent resolve-remote-write` | Only with the bundled store, `collection.storeAddress.mode: auto` (the default) and the otelcol sidecar: writes the URL otelcol remote-writes to, by the store Service's ClusterIP when it can (Channels, "Remote-write address") | none; no probes |

Pod settings:
- `hostNetwork: true` and `dnsPolicy: ClusterFirstWithHostNet`.
- Priority class from `agent.priorityClass`.
- Tolerations for all `NoSchedule` and `NoExecute` taints when `tolerateControlPlane` is set.
- `updateStrategy.rollingUpdate.maxUnavailable: 10%`.

Read-only hostPath mounts. In the `agent` container each is mounted at its host path under `KUBEPULSE_HOST_ROOT` (default `/host`), so `/etc/cni/net.d` is at `/host/etc/cni/net.d`:
- `/sys/fs/cgroup`
- `/var/lib/kubelet/config.yaml`
- `/var/lib/kubelet/kubeadm-flags.env` (kubeadm; kubelet flags)
- `/etc/default/kubelet` (optional; `KUBELET_EXTRA_ARGS` on some distributions)
- `/etc/kubernetes/manifests`
- `/var/log/pods`
- `/etc/cni/net.d`
- `/proc/sys/kernel/random/boot_id`

Single files use hostPath `type: File` and directories `type: Directory`. Never leave the type empty or use a `*OrCreate` type: with an empty type the runtime creates a missing source path on the host as a directory, which is a write to node files and would break a later `kubeadm join` that expects `kubeadm-flags.env` to be a file. A path that does not exist on a distribution is turned off in values; the fact it feeds is then `null` (unknown). The agent never mounts `/var/lib/kubelet` as a whole, because pod volumes, including projected tokens, live under it.

Read-write hostPath mount: `/var/lib/kubepulse` (upgrade-window state, Drain state and the otelcol queue).

When `canary.peersTokenSecret` is set, that Secret is also mounted read-only into the `agent` container at `/etc/kubepulse/peers/token` (a Secret volume, not a hostPath), and `KUBEPULSE_PEERS_TOKEN_FILE` points at it.

The `otelcol` container mounts the read-write `/var/lib/kubepulse` (its write-ahead log under `agent.otelcol.queueDir`) and, when `platform.kubeletTls.caFile` is set, that CA file read-only (type `File`; config.md, Chart-only values). It runs as root with every capability dropped, `allowPrivilegeEscalation: false` and a read-only root filesystem, like the agent: `/var/lib/kubepulse` is root-owned and a non-root container cannot create the log directory there without `CAP_CHOWN`. Because it runs as root it does **not** mount the host root at `/hostfs`, which would let it read every root-owned file on the node (kubelet and control-plane keys, mounted Secrets). The `hostmetrics` receiver is therefore not configured; `kubelet_stats` gives node CPU, memory, filesystem and network instead, and load average and paging are not collected.

With the `store-endpoint` init container the pod also has an emptyDir `otelcol-endpoint` (`medium: Memory`, `sizeLimit: 1Mi`) at `/run/kubepulse/otelcol`, holding the one file `remote-write-url`. It is mounted read-write in `store-endpoint` and read-only in `otelcol` (its exporter endpoint) and `agent` (the address metrics). `store-endpoint` has the agent's securityContext (root, every capability dropped, no privilege escalation, read-only root filesystem) and resources, and no mount besides that emptyDir and the ServiceAccount token. It is not a hostPath: nothing is written to the node.

Kernel version, OS image, container runtime version and kubelet version come from Node `status.nodeInfo` through the API. The agent never mounts the CRI socket. `kernel_modules` comes from the agent container's own `/proc/modules`, which lists the host kernel's modules because the kernel is shared; it needs no mount.

## Control-channel writes

| Object | When | Requests |
|---|---|---|
| Lease `kubepulse-agent-<node>` (namespace `POD_NAMESPACE`) | Every `heartbeatSeconds`, or the effective interval of large-cluster mode (see "Large-cluster mode"); each wait is drawn from [0.9, 1.0] × the interval, so a renewal is never late and agents started together spread out. On failure: retry after 1 s, doubling, capped at the interval | 1 update per renewal (the last Lease returned is updated in place). A conflict or a missing Lease costs one extra get, and a create |
| `NodeFacts` `<node>` (cluster-scoped) | A check every minute: one Node get with `resourceVersion=0` (served from the API server's watch cache), a local `boot_id` read, and a stat of the static-pod manifests (names, sizes, modification times; no read). A full collection at start, every `agent.facts.intervalMinutes`, and when the check sees `boot_id`, the kubelet version or the static-pod manifests change. Each check also feeds the upgrade window (cordon, kubelet version, `boot_id`, static-pod images), so nothing is read twice | Status written only when the content, everything except `collected_at`, differs from what the object holds. After a restart the agent reads the object once and compares |
| `NodeReport` `<node>` (cluster-scoped) | Compared with the last report written every `heartbeatSeconds`. Written on a significant change (`docs/specs/crds.md`), at most once per `heartbeatSeconds`, and otherwise when the last write is `reportSeconds` old. In large-cluster mode both intervals are the scaled ones ("Large-cluster mode") | 1 server-side apply of the status per write |

- The heartbeat uses its own client and rate limiter (QPS 2, burst 4). Everything else shares one client at QPS 5, burst 10. Built-in types use protobuf; the custom resources use JSON.
- The Lease's `holderIdentity` is the node name and `leaseDurationSeconds` is 3 × the effective heartbeat interval (`heartbeatSeconds` unless large-cluster mode scales it), the age at which core marks the node silent. The annotation `kubepulse.example.io/heartbeat-seconds` carries the effective interval in whole seconds. Both are written on every renewal. The Lease is created with an owner reference to its Node when the agent can read the Node, so it is garbage-collected with the node.
- `NodeFacts` and `NodeReport` are created (metadata only, with an owner reference to the Node) and then written with server-side apply of the `status` subresource, field manager `kubepulse-agent`, `force: true`. The agent is the only writer of these statuses, so fields it stops sending are removed.
- Expected steady load per node with the defaults: 0.1 Lease updates/s, about 0.017 cached Node reads/s, at most 0.017 `NodeReport` writes/s on a quiet node, and `NodeFacts` writes only on change. Above 900 nodes, large-cluster mode keeps the cluster-wide Lease rate at `agent.largeCluster.maxLeaseWritesPerSecond` instead ("Large-cluster mode").

## Channels

| Channel | Path | Survives pod-network (CNI) failure? | Content |
|---|---|---|---|
| Control | agent → API server, over the node network | **yes**: the API server is reachable over the node network | Lease heartbeat, `NodeReport` status, `NodeFacts` status |
| Data | agent `/metrics` → otelcol (localhost scrape) → `prometheus_remote_write` → metrics store | **buffered**: the remote write fails, the on-disk write-ahead log grows, and it replays when connectivity returns | Probe metrics, log-template counts, kubelet stats |
| Canary | canary pods ↔ canary pods (pod network); agent → local canary (node-local veth) | n/a: this channel measures the failure | pod-to-pod, DNS and large-payload results |

The otelcol exporter must buffer on disk at `agent.otelcol.queueDir` and have `retry_on_failure` enabled. Checked against the pinned collector (contrib 0.166.0; `charts/kubepulse/templates/agent-otelcol-config.yaml`):

- The `prometheus_remote_write` exporter does **not** support `sending_queue` ("the exporter doesn't support `sending_queue` but provides `remote_write_queue`"), so the `file_storage` extension cannot back it. Persistence is the exporter's write-ahead log, `wal.directory: <queueDir>`. A batch the endpoint does not accept stays in the log and is sent again; a batch it rejects as malformed (HTTP 400, 409, 413, 422) is dropped and counted in `otelcol_exporter_prometheusremotewrite_wal_send_failed_batches`.
- The log has no size cap in this version, so `queueSizeMiB` is not enforced: during a store outage it grows with the outage (about 8 MiB per hour per node measured on a three-node kind cluster with the bundled stack). `kubepulse_agent_queue_bytes` is the place to report its size.
- `wal.truncate_frequency` (5 s) is also how often the reader flushes when traffic is low, so it bounds the delay before data reaches the store.
- Component types are the 0.166.0 names `kubelet_stats` and `prometheus_remote_write` (the old names are deprecated aliases).
- Metric names: `translation_strategy: UnderscoreEscapingWithoutSuffixes`, so the agent's `kubepulse_*` names are kept as scraped and kubelet stats have no unit suffix (`k8s_node_memory_working_set`). Labels: every series gets `node` (this node), and kubelet pod series also get `namespace` and `pod`; `target_info` and scope labels are off.

Verified on kind (Phase 2 slice 2b): with the bundled store scaled to zero for 168 s, the 15 s probe series came back with 9 to 10 samples in that window, and the log drained afterwards.

**Remote-write address** (`collection.storeAddress`; config.md, "Reaching the metrics store"). With the store's DNS name in the endpoint, a cluster DNS outage stops the data channel once the sidecar's connections close: on kind during S5 (2026-12-23) otelcol logged `lookup kubepulse-vm.kubepulse-system.svc on 10.96.0.10:53: no such host` and queued, so kubelet stats and the agent's own series stalled for the whole outage. With the bundled store, `collection.storeAddress.mode: auto` (the default) and the otelcol sidecar on, the sidecar writes to the Service's ClusterIP instead:

- **Resolved once per pod start** by the init container `store-endpoint`: `kubepulse-agent resolve-remote-write --namespace=kubepulse-system --service=kubepulse-vm --url=http://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write --out=/run/kubepulse/otelcol/remote-write-url --timeout=10s`. It makes one `get` of the Service (`resourceVersion=0`, served from the API server's watch cache) through the API server, which it reaches at `KUBERNETES_SERVICE_HOST`, an address, so no DNS is involved. RBAC: the Role `kubepulse-agent` in `kubepulse-system`, `get` on `services` with `resourceNames: [kubepulse-vm]`.
- **The rule.** A Service that is not `ExternalName`, whose `spec.clusterIP` is an IP address (not `None`), and that has a port equal to the URL's port (the explicit port, else 80 for http and 443 for https) over TCP: the URL with its host replaced by that address (IPv6 in brackets), keeping scheme, port, path and query. Mode `service`. Anything else writes the URL as given, mode `dns`, with a reason: `headless`, `external_name`, `no_cluster_ip`, `port_not_served`, `service_not_found`, `forbidden`, `unauthorized`, `timeout` (no answer within `--timeout`, also when the request never returns), `canceled`, `api_error`, `no_api_client` (no in-cluster configuration), `invalid_url` or `invalid_arguments`. Core applies the same rule to its own queries.
- **The file** holds the URL alone, without a trailing newline. It is written to a temporary file in the same directory and renamed, so a reader sees the whole URL or no file.
- **Always exit 0**, so a lookup problem never blocks the pod: the `agent` container, and with it the heartbeat, starts whatever the lookup gave. If the file cannot be written at all, otelcol cannot resolve its configuration and fails to start, and the init container's log says why; the control channel is unaffected.
- **Logging.** One `info` line, `msg="remote-write address resolved"`, with `mode`, the Service's namespace and name, and for `dns` the `reason`. The address appears only at `debug`; the URL is never logged.
- **otelcol** reads `endpoint: ${file:/run/kubepulse/otelcol/remote-write-url}` through the collector's `file` confmap provider (contrib 0.166.0 ships `go.opentelemetry.io/collector/confmap/provider/fileprovider` v1.72.0, as `otelcol-contrib components` lists it). Basic auth (`basicauth/vm`) is unchanged. Only the host changes: the bundled store is plain HTTP, so the `Host` header carries the address, which VictoriaMetrics ignores.
- **The network path does not change.** The DNS name resolved to this same ClusterIP, so the host-network sidecar already connected to it, through the service proxy's handling of traffic the node itself originates (in S5 the same sidecar reached the kube-dns ClusterIP `10.96.0.10` from the host network). NetworkPolicy matches the same packets as before.
- **A recreated Service.** A ClusterIP is fixed for the Service's lifetime, but a Service deleted and created again usually gets a new one, and the file keeps the old address until the agent pods restart. The agent checks for this (below) and says to restart them.
- **The agent process.** With `KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE` it reads the file at start and exports `kubepulse_agent_remote_write_address{node,mode}`: 1 for the file's mode (`service` when its host is an IP address, else `dns`) and 0 for the other; neither when the file is missing or unreadable (logged once). With `KUBEPULSE_REMOTE_WRITE_SERVICE` as well, it gets the Service again every 10 minutes (each wait drawn from [0.9, 1.1] × 10 min; `resourceVersion=0`; 10 s timeout) and applies the rule above to the file's port. `kubepulse_agent_remote_write_address_stale` is 1 when the result differs from the file: another ClusterIP; the Service gone, headless or not serving the port while the file holds an address; or a usable ClusterIP while the file holds the DNS URL (the lookup failed at pod start). It is 0 otherwise, and 0 until the first check. A failed lookup other than not found keeps the last value and logs its reason once. The change to 1 logs a `warn` line saying to restart the agent pods (`kubectl -n kubepulse-agent rollout restart daemonset/kubepulse-agent`); addresses only at `debug`. Load: one cached read per agent every 10 minutes.
- **Otherwise** (`collection.storeAddress.mode: dns`, existing-Prometheus mode, or the sidecar off): no init container, no emptyDir, no Role, no address variables, the literal URL as before, neither metric, and no extra API calls.

## Canary (`kubepulse-canary` DaemonSet, namespace `kubepulse-agent`, pod network)

- Listens on `canary.port` (8080). Serves `GET /ok` (2 bytes) and `GET /large` (`agent.probes.largePayload.bytes`).
- The canary has **no API access**. Its peer list arrives by `PUT /peers` from the local agent, with body `{"peers": ["10.244.1.5", ...]}`. The agent sends it every 30 s and whenever the canary pods change.
  - IP literals only, at most 5,000, and the list is replaced atomically.
  - Accepted only from its own node's host IP (`status.hostIP` through the downward API). Check this on every CNI in the matrix. **The agent sources the push from that IP:** it is on hostNetwork and dials the canary's pod IP, and the kernel would otherwise choose the pod-network gateway address of the node as the source, which the canary refuses (403). The agent binds the connection's local address to `HOST_IP` (`status.hostIP`, required when the canary is enabled and no token file is set). If binding fails (address not assignable), it falls back to the default source address, logs once at warn level and counts it in `kubepulse_agent_peer_source_fallback_total`. Where a CNI rewrites the source address, set `canary.peersTokenSecret`: the canary then requires that bearer token instead, and the Secret is mounted into both pods.
  - Until the first PUT, the canary uses the headless Service when `canary.headlessService` is set, and otherwise probes nothing. (The headless-Service fallback is not built yet; until it is, the canary probes no peers before the first PUT, and the DNS probe still runs.)
- **Agent side of discovery** (`agent/internal/peers`):
  - The agent watches the pods in `POD_NAMESPACE` matching `KUBEPULSE_CANARY_SELECTOR` with one informer, keeping only name, labels, node, phase, pod IP, the `Ready` condition and timestamps of each pod (5,000 full Pods would not fit the memory budget). RBAC: `pods` `get`, `list`, `watch` in that namespace only.
  - **Local canary:** the pod with `spec.nodeName` equal to `NODE_NAME`, phase `Running`, a pod IP and no deletion timestamp; the newest when a rollout briefly leaves two.
  - **Remote canaries:** pods on other nodes with phase `Running`, `Ready=True`, no deletion timestamp, and a primary `status.podIP` that is a unicast IP literal without a zone (dual-stack clusters: the primary family only). `Ready` drops on a node that went `NotReady`, so a node reboot during an upgrade does not read as a network failure on every other node; the local kubelet's readiness check does not cross the pod network, so a CNI failure keeps canaries `Ready`. Duplicates and the local canary's own IP are removed, and the list is sorted.
  - **More than 5,000 remote canaries:** each node keeps the 5,000 that rank lowest by an FNV-64a hash of (node name, IP): a stable subset that differs per node, so that together the nodes still cover every canary. This cap applies only with large-cluster mode off: while the mode is on, the zone-aware sample replaces both the full list and the cap at the same point ("Large-cluster mode", "Sampled canary peers").
  - **Sending:** only after the informer has synced and when a local canary exists. A failed push is retried on the 30 s cadence, indefinitely; the agent never gives up (a change still pushes at once, within the 1 s gap). Pod events are coalesced for 1 s, and two PUTs are at least 1 s apart. An empty list is sent too (the canary then probes no peers). Timeout 5 s, no proxy, no redirects.
  - **Token:** with `KUBEPULSE_PEERS_TOKEN_FILE` set, the agent reads the file before every PUT (so a rotated Secret is picked up), applies the canary's token rules and sends `Authorization: Bearer <token>`. When the file is unreadable or the token invalid, nothing is sent and the result is `error`; the agent keeps running.
  - **Results** (`kubepulse_agent_peer_updates_total{result}`): `accepted` (204 or 200), `unauthorized` (401), `forbidden` (403: the CNI may rewrite the source address, so set `canary.peersTokenSecret`), `invalid` (400), `too_large` (413), `unsupported_media_type` (415), `unreachable` (no response), `error` (any other status, or no usable token). A change of result is logged at warn level with a hint; repeats are logged at debug level.
  - **`PUT /peers` contract** (implemented in Phase 0, `agent/internal/canary`):
    - Body: `Content-Type: application/json` only. Unknown fields and trailing data are rejected, and the body is capped at 512 KiB.
    - Peers: IP literals only. Unspecified, loopback and multicast addresses, and IPv6 addresses with a zone, are rejected. The list is deduplicated and sorted, then swapped in atomically.
    - With no token configured, the TCP source must equal `HOST_IP`; `X-Forwarded-For` is ignored.
    - With `canary.peersTokenSecret` set, `Authorization: Bearer <token>` is required **instead of** the source check. The comparison is constant-time. Tokens have at least 16 visible ASCII characters.
    - Responses: `204` accepted; `401` missing or wrong token; `403` wrong source address; `415` not JSON; `400` invalid content; `413` body too large. Error bodies never echo request content.
- Every `crossNode.intervalSeconds`, it probes every peer in its list (in large-cluster mode the list is the agent's sample), runs a DNS lookup of `dns.names`, and fetches `/large` from one random peer.
- It exposes the results on `/metrics` on its pod IP. Only the **local** agent scrapes it, through the node-local veth, which keeps working when cross-node routes are gone.

The agent also probes **remote canary pod IPs from the host network**. That tests the node routing table, which is the path that broke in the Reddit incident.

**Probe rounds** (the canary's pod-to-pod probes and the agent's host probes follow the same rules; `agent/internal/probes`):
- A round starts every `crossNode.intervalSeconds`; a round that overruns starts the next one at once. The timeout of one probe is `min(crossNode.timeoutMs, interval)`.
- At most 32 probes are in flight. Every probe opens a new TCP connection (no keep-alive, no proxy, no redirects), so each one exercises the route to its peer.
- A probe succeeds on HTTP 200 with the expected body within the timeout: `/ok` at most 64 bytes, `/large` exactly `largePayload.bytes`; a DNS lookup succeeds with at least one address.
- **Round deadline:** no probe starts later than `max(interval − timeout, interval / 2)` into the round, so a round with thousands of unreachable peers still ends within about one interval. Peers not started are skipped, not counted as failures, and the next round starts where this one stopped, so successive rounds cover every peer.
- **Ratio:** successes ÷ probes started in the last round. A probe with nothing to start (no peers yet, or disabled) has no ratio: the series is absent and the `NodeReport` field is omitted.
- **Latency** (`kubepulse_probe_latency_seconds`): successful probes only, time to the end of the body, buckets 1 ms to 5 s (`0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5`).
- **Canary:** `cross_node_pod` is `GET /ok` on every peer; `dns` resolves every name in `dns.names` through the pod's resolver (cluster DNS; names are used as given, so the search domains apply unless a name ends in `.`); `large_payload` fetches `/large` from one random peer, so its ratio is 0 or 1. The canary labels its series with `NODE_NAME` (downward API) and `source="canary"`.
- **Agent:** `cross_node_host` is `GET /ok` on every remote canary of the list it sends to its canary (all of them, or the sample in large-cluster mode) from the host network (`source="agent"`), when `crossNode.enabled`. Each round the agent also scrapes the local canary's `/metrics` (same timeout, body capped at 1 MiB) and re-exports only its `cross_node_pod`, `dns` and `large_payload` series, with the agent's own `node` label and `source="canary"`. When the scrape fails or there is no local canary, those series are absent until it recovers, and the `NodeReport` ratios they feed are omitted. The `NodeReport` `crossNodeSuccess` additionally needs the canary's `cross_node_pod` series (see `crds.md`).

**Probe failures** (visibility only; the ratio semantics above are unchanged, and no sample is exported for a probe with nothing attempted):
- **Counters.** `kubepulse_probe_attempts_total{node,probe,source}` counts probes started; `kubepulse_probe_failures_total{node,probe,source,reason}` counts the failed ones. `reason` is one of a fixed set: `timeout` (deadline exceeded or a network timeout, including a DNS timeout), `dns` (a resolver answer such as NXDOMAIN, or no address), `refused` (connection refused), `http_status` (status other than 200), `other` (everything else, including a wrong body size). Every reason is exposed at 0 for each enabled probe, so the first failure is an increase. No peer address or name is ever a label value. The canary exposes its own series (`source="canary"`); the agent re-exports them with its `node` label, like the ratios, and adds `source="agent"` series for `cross_node_host`. Counters reset when the process restarts, which PromQL `rate`/`increase` handle.
- **Logs.** Each round that had failures writes at most one structured `warn` line per probe kind and reason, and at most one every 60 s for the same probe and reason. The line (`msg="probe failures"`) carries `probe`, `source`, `reason`, `failed`, `attempted`, `ok`, `skipped`, `round_ms`, `timeout_ms`, `suppressed` (failures of that probe and reason since the previous line that were not logged), and a `sample_target` (a peer address; peer identity is allowed in log fields) and `sample_error` for the first failure. The error text goes through the log-template masker's credential class and is cut at 256 characters.

## Metrics (Prometheus naming; all prefixed `kubepulse_`)

| Metric | Type | Labels |
|---|---|---|
| `kubepulse_probe_success_ratio` | gauge | `node`, `probe` (`cross_node_pod`, `cross_node_host`, `dns`, `large_payload`), `source` (`canary`, `agent`) |
| `kubepulse_probe_latency_seconds` | histogram | `node`, `probe` |
| `kubepulse_probe_attempts_total` | counter | `node`, `probe`, `source` |
| `kubepulse_probe_failures_total` | counter | `node`, `probe`, `source`, `reason` (`timeout`, `dns`, `refused`, `http_status`, `other`) |
| `kubepulse_logtpl_events_total` | counter | `node`, `namespace`, `container`, `template_id`, `level` (`error`, `warn`, `info`, `unknown`) |
| `kubepulse_logtpl_new_templates_total` | counter | `node`, `namespace`, `container` |
| `kubepulse_upgrade_window` | gauge (0/1) | `node`, `reason` (`cordoned`, `kubelet-version-changed`, `boot-id-changed`, `static-pod-image-changed`) |
| `kubepulse_agent_queue_bytes` | gauge | `node` |
| `kubepulse_agent_heartbeat_failures_total` | counter | `node` |
| `kubepulse_agent_dropped_log_lines_total` | counter | `node`, `reason` (`rate_cap`, `parse_error`) |
| `kubepulse_agent_peer_updates_total` | counter | `node`, `result` (`accepted`, `unauthorized`, `forbidden`, `invalid`, `too_large`, `unsupported_media_type`, `unreachable`, `error`) |
| `kubepulse_agent_peer_source_fallback_total` | counter | `node` |
| `kubepulse_agent_large_cluster` | gauge (0/1) | `node` |
| `kubepulse_agent_cluster_nodes` | gauge | `node` (absent until the canary informer has synced, and with the canary off) |
| `kubepulse_agent_heartbeat_interval_seconds` | gauge | `node` (the effective interval) |
| `kubepulse_agent_peers` | gauge | `node`, `set` (`remote`, `selected`; `same_zone` and `cross_zone` in large-cluster mode only) |
| `kubepulse_agent_peer_coverage` | gauge | `node` |
| `kubepulse_agent_remote_write_address` | gauge (0/1) | `node`, `mode` (`service`, `dns`; only with `KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE`: the bundled store and `collection.storeAddress.mode: auto`) |
| `kubepulse_agent_remote_write_address_stale` | gauge (0/1) | `node` (only with `KUBEPULSE_REMOTE_WRITE_SERVICE` as well; 1 = restart the agent pods) |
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
| agent | `KUBEPULSE_HOST_ROOT` | `/host` | a clean absolute path; where the read-only hostPaths are mounted |
| agent | `KUBEPULSE_FACTS_INTERVAL_MINUTES` | 10 (`agent.facts.intervalMinutes`) | 1–1440 |
| agent | `KUBEPULSE_FACTS_READ_KUBELET_CONFIG` | `true` (`agent.facts.readKubeletConfig`) | boolean; `false` makes `kubelet.config` and `kubelet.flags` null |
| agent | `KUBEPULSE_FACTS_READ_STATIC_PODS` | `true` (`agent.facts.readStaticPods`) | boolean; `false` makes `static_pods` null |
| agent | `KUBEPULSE_STATE_DIR` | `/var/lib/kubepulse` | a clean absolute path; the read-write hostPath. Holds `window.json` (upgrade-window state). When it is not writable the agent keeps the state in memory and logs a warning |
| agent | `KUBEPULSE_CANARY_ENABLED` | `true` (`canary.enabled`) | boolean; `false` turns off canary discovery, `PUT /peers` and the probes (the chart then grants no `pods` access) |
| agent | `KUBEPULSE_CANARY_SELECTOR` | `app.kubernetes.io/name=kubepulse,app.kubernetes.io/component=canary` | a non-empty label selector; the chart adds `app.kubernetes.io/instance=<release>` |
| both | `KUBEPULSE_CANARY_PORT` | 8080 (`canary.port`) | 1–65535 |
| both | `KUBEPULSE_PROBE_CROSS_NODE_ENABLED` | `true` (`agent.probes.crossNode.enabled`) | boolean; agent: host probes (the local canary is still scraped); canary: pod-to-pod probes |
| both | `KUBEPULSE_PROBE_INTERVAL_SECONDS` | 15 (`agent.probes.crossNode.intervalSeconds`) | 1–3600 (the chart schema's bounds) |
| both | `KUBEPULSE_PROBE_TIMEOUT_MS` | 2000 (`agent.probes.crossNode.timeoutMs`) | 1–60000; a timeout longer than the interval is capped at the interval rather than rejected, so every value the chart accepts starts the agent |
| canary | `NODE_NAME` | from `spec.nodeName`; optional | labels the canary's probe series (the agent re-exports them with its own) |
| canary | `KUBEPULSE_PROBE_DNS_ENABLED` | `true` (`agent.probes.dns.enabled`) | boolean |
| canary | `KUBEPULSE_PROBE_DNS_NAMES` | `kubernetes.default.svc.cluster.local` (`agent.probes.dns.names`) | comma-separated; at most 32 names of at most 253 characters; at least one when the DNS probe is on |
| canary | `KUBEPULSE_PROBE_LARGE_PAYLOAD_ENABLED` | `true` (`agent.probes.largePayload.enabled`) | boolean |
| canary | `KUBEPULSE_LARGE_PAYLOAD_BYTES` | 65536 (`agent.probes.largePayload.bytes`) | 1 B – 1 MiB |
| canary | `HOST_IP` | from `status.hostIP` | required unless a token file is set |
| agent | `HOST_IP` | from `status.hostIP` | required while the canary is enabled unless a token file is set; an IP literal; the source address of `PUT /peers` |
| both | `KUBEPULSE_PEERS_TOKEN_FILE` | unset | the Secret from `canary.peersTokenSecret`, mounted as a file. Canary: read at start, invalid is a configuration error. Agent: a clean absolute path; read before every `PUT /peers`, and a missing or invalid token only stops the PUT |
| agent | `KUBEPULSE_LOGTPL_ENABLED` | `false` (`agent.logTemplates.enabled`) | boolean; `true` starts log mining. The chart mounts the log paths only when it is true |
| agent | `KUBEPULSE_LOGTPL_PATHS` | `/var/log/pods` (`agent.logTemplates.paths`) | comma-separated clean absolute **host** paths under `/var/log`, 1–8 (the chart schema enforces the same); the agent reads each under `KUBEPULSE_HOST_ROOT`, and the chart mounts each read-only |
| agent | `KUBEPULSE_LOGTPL_MAX_TEMPLATES_PER_CONTAINER` | 500 (`agent.logTemplates.maxTemplatesPerContainer`) | at least 1; the total over all containers is also capped at 10,000 |
| agent | `KUBEPULSE_LOGTPL_SIMILARITY_THRESHOLD` | 0.5 (`agent.logTemplates.similarityThreshold`) | above 0 and at most 1 (Drain `sim_th`) |
| agent | `KUBEPULSE_LOGTPL_DEPTH` | 4 (`agent.logTemplates.depth`) | 3–16 (Drain parse-tree depth) |
| agent | `KUBEPULSE_LOGTPL_REDACT` | `ips,hostnames,uuids,numbers,emails,tokens` (`agent.logTemplates.redact`) | comma-separated subset of those six; a class left out is **not masked**, and the agent logs a warning naming it |
| agent | `KUBEPULSE_LOGTPL_MAX_LINES_PER_SECOND` | 1000 (`agent.logTemplates.maxLinesPerSecond`) | 1–1,000,000; the per-node cap (see "Log templates") |
| agent | `KUBEPULSE_LOGTPL_MAX_OPEN_FILES` | 256 (`agent.logTemplates.maxOpenFiles`) | 1–4096 |
| agent | `KUBEPULSE_LARGE_CLUSTER` | `auto` (`agent.largeCluster.mode`) | `auto`, `on` or `off` ("Large-cluster mode") |
| agent | `KUBEPULSE_LARGE_CLUSTER_AUTO_THRESHOLD_NODES` | 500 (`agent.largeCluster.autoThresholdNodes`) | 10–100,000; `auto` turns the mode on at this many nodes and off below 90% of it |
| agent | `KUBEPULSE_LARGE_CLUSTER_MAX_LEASE_WRITES_PER_SECOND` | 100 (`agent.largeCluster.maxLeaseWritesPerSecond`) | 1–10,000; the cluster-wide heartbeat renewal rate the scaled interval keeps to |
| agent | `KUBEPULSE_LARGE_CLUSTER_SAME_ZONE_PEERS` | 16 (`agent.largeCluster.sameZonePeers`) | 1–256 |
| agent | `KUBEPULSE_LARGE_CLUSTER_CROSS_ZONE_PEERS` | 16 (`agent.largeCluster.crossZonePeers`) | 1–256 |
| agent | `KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE` | unset | a clean absolute path: the file `store-endpoint` writes (`/run/kubepulse/otelcol/remote-write-url`). The chart sets it only with the bundled store and `collection.storeAddress.mode: auto`; unset, the address metrics are not exported (Channels, "Remote-write address") |
| agent | `KUBEPULSE_REMOTE_WRITE_SERVICE` | unset | `<namespace>/<name>` of the store's Service, both DNS-1123 labels (`kubepulse-system/kubepulse-vm`); needs the address file. Set, the agent checks the Service every 10 minutes |
| both | `KUBEPULSE_LOG_LEVEL` | `info` | |

**Subcommand** `kubepulse-agent resolve-remote-write` (the `store-endpoint` init container; Channels, "Remote-write address"). Flags only, no environment variables: `--namespace`, `--service`, `--url` and `--out` (all required), `--timeout` (default `10s`, positive) and `--log-level` (default `info`). `-h` prints the usage. It exits 0 in every case, also on invalid arguments, which it logs (and then, when `--url` and `--out` are known, writes the URL as given). Any other first argument runs the agent as before.

The agent listens on `127.0.0.1` on the host network, so its kubelet probes need `httpGet.host: 127.0.0.1`.

Template text is exported separately and redacted: core fetches it through the `NodeReport` status, which carries at most 50 new templates per period. Raw log lines never leave the node.

## Log templates (Drain)

- Tail CRI-format files under `/var/log/pods/<ns>_<pod>_<uid>/<container>/*.log`. Handle rotation and truncation.
- Mask before mining: IPs, hostnames, UUIDs, numbers, emails, tokens (`agent.logTemplates.redact`).
- Use one Drain tree per (namespace, container) with depth and similarity threshold from config, and cap templates per container (LRU).
- Persist the trees to `/var/lib/kubepulse/drain/` every 5 minutes and on shutdown, so template IDs survive restarts.
- Level detection: a JSON `level` field if present, else a regex on common level tokens, else `unknown`.

Rules (`agent/internal/logtpl`):
- **Tailing.** Every 5 s the agent lists the configured roots (`<root>/<ns>_<pod>_<uid>/<container>/`) and tails the highest-numbered `<restartCount>.log` of each container directory; rotated files (`0.log.<timestamp>`, `.gz`) are never read. It polls every open file once a second and follows rotation by file identity: after a rename it reads the old file to its end, then the new file from its start. A file that shrinks is read again from its start. Files seen in the first scan after start-up, and files of 64 KiB or more seen later, are read **from their end** (history is not replayed); a younger file seen later is read from its start. Offsets are kept in memory only, so lines written while the agent was down are not mined. Partial CRI lines (`P`) are joined (at most 64 KiB; the rest of a longer line is cut), and a line that is not CRI (`<timestamp> <stream> <P|F> <message>`) is dropped as `parse_error`.
- **Confinement.** The agent reads only regular files two directory levels below a configured root. A symlink, at any level, is never followed or opened (directory entries are checked with `lstat`, and files are opened with `O_NOFOLLOW`); names that are not `<ns>_<pod>_<uid>` are ignored. At most `maxOpenFiles` files are open: containers beyond that are skipped and a warning is logged once per scan cycle.
- **Rate cap.** At most `maxLinesPerSecond` lines per second are mined for the whole node (a token bucket with a burst of one second). Lines over the cap are dropped before masking and counted in `kubepulse_agent_dropped_log_lines_total{reason="rate_cap"}`. Files are read in rounds of 64 KiB each, so one noisy container cannot starve the others. A message is cut at 4 KiB before masking, and a line has at most 128 tokens.
- **Masking.** Runs before a line reaches a Drain tree and always on the whole message, so a template can never contain a value the enabled masks match. Placeholders: `<IP>` (IPv4, IPv6, with or without a port or prefix), `<HOST>` (FQDNs with at least two dots, or one dot and a well-known suffix such as `.io`, `.com`, `.local`, `.internal`, `.svc`; and this node's own name), `<UUID>`, `<EMAIL>`, `<TOKEN>` (JWTs, `Bearer` and `Basic` credentials, credentials in URLs, the value after `password`, `secret`, `token`, `api_key`, `authorization` and similar keys, AWS access key ids, hex strings of 16 or more characters, and long mixed letter-and-digit strings), `<NUM>` (integers, decimals and versions, and hex literals), `<ID>` (words of 8 or more letters and digits mixed). Credential masks run on the whole line before the per-word masks, and each has a negative test (ordinary prose stays readable):
  - `--<flag> <value>` and `--<flag>=<value>` for a flag whose name has a sensitive segment (`password`, `passwd`, `passphrase`, `pwd`, `pass`, `secret(s)`, `token(s)`, `api-key`, `apikey(s)`, `apikeyfile`, `access-key`, `secret-key`, `client-secret`, `credential(s)`, `private-key`, `key(s)`, `keyfile`, with or without a prefix or suffix such as `--db-password-x`). The value is masked even when the flag ends in `-file`, as in core's redaction (a path loses nothing as a template). A value that starts with `-` is the next flag and stays; so does a flag with no value.
  - Prose: `password is X`, `token was X`, `secret set to X` mask `X` unless it is a common word (`required`, `expired`, `invalid`, ...). Without a verb, `password X` and `token X` mask `X` only when it mixes letters and digits or has punctuation such as `!@#$`, so "token bucket refilled" and "password policy updated" stay.
  - `-u user:pass`, `--user user:pass` and `--proxy-user user:pass` (an all-digit part, as in `docker run -u 1000:1000`, stays), `scheme://user:pass@host`, and `user:pass@host`.
  - `Authorization: Basic <b64>` (also `Bearer`, `Digest`, `Negotiate`, and `Proxy-Authorization`): the credential is masked whatever its characters. A bare `Basic <b64>` is masked only when it mixes letters and digits or ends in `=`; a bare `Bearer <word>` always.

  Masks are not reversible and are never logged.
- **Drain.** The He et al. algorithm as in Drain3 (token count, then the first `depth - 2` tokens, `<*>` for variable tokens, a token containing a digit routes to the wildcard child, at most 100 children per node), so the same lines give the same clusters. Each template has a **stable id**: the first 12 hex characters of SHA-256 over `namespace`, `container` and the first text of the template; it does not change when the template later generalises, and it is the same after a restart or after the template was evicted and created again. Templates are evicted least recently used first when a container passes `maxTemplatesPerContainer`, or when all containers together pass 10,000. There are at most 256 trees; the least recently active tree is dropped beyond that, and a tree idle for 7 days is deleted with its file.
- **Persistence.** `<state dir>/drain/<tree key>.json`, one file per tree, written every 5 minutes (only trees that changed) and on shutdown, atomically (temporary file, `fsync`, rename). Only template tokens, ids, line counts and first-seen times are stored, never log lines; a file that cannot be read is ignored and removed. A template restored at start-up does not count as new. When the directory is not writable the agent keeps working in memory and warns once.
- **Levels.** In order: a JSON `level`, `severity` or `lvl` field (strings, or the numeric levels of pino and bunyan); a logfmt `level=`, `lvl=` or `severity=`; a klog prefix (`I`, `W`, `E`, `F` and four digits); an upper-case token (`ERROR`, `WARN`, `INFO`, ...) or a bracketed token in the first 128 bytes; otherwise `unknown`. `fatal`, `panic` and `critical` count as `error`; `debug`, `trace` and `notice` as `info`.
- **Cardinality.** `kubepulse_logtpl_events_total` has one series per live template and level, and the series of an evicted template disappears. The worst case is `min(containers x maxTemplatesPerContainer, 10000)` templates times the (at most four) levels seen on each, so 40,000 series; typical nodes are two orders of magnitude lower. `kubepulse_logtpl_new_templates_total` has one series per (namespace, container). Lower `maxTemplatesPerContainer` to reduce the worst case. Memory is bounded the same way (about 1 KiB per template, so at most about 10 MiB for templates).
- **NodeReport.** `logTemplates.newTemplates5m`, `errorRate5m` and up to 50 templates created in the last 5 minutes (`crds.md`). Template text leaves the node only here.

## Upgrade window marking

The agent sets `upgradeWindow.active=true` and `kubepulse_upgrade_window=1` when any of these happens:
- the node is cordoned (`spec.unschedulable`)
- the kubelet version or `boot_id` changed in the last 15 minutes
- a static-pod image changed (control-plane nodes)

It clears the window 10 minutes after none of these conditions hold. Core combines these signals with its node informer to build the `RolloutContext` (data-formats §5).

Rules (`agent/internal/window`):
- **Reasons:** `cordoned` holds while the Node is cordoned. `kubelet-version-changed`, `boot-id-changed` and `static-pod-image-changed` each hold for 15 minutes after the change was observed; a second change extends the hold.
- **Inputs:** the facts publisher's per-minute check (see "Control-channel writes"): `spec.unschedulable` and `status.nodeInfo.kubeletVersion` from the Node it reads anyway, the `boot_id` it reads anyway, and the static-pod images (`component=image`) of its latest collection. A manifest change triggers that collection at the next check. An unknown input (empty version, unreadable `boot_id`, static pods off) is skipped, never read as a change. Changes are therefore seen within about a minute.
- **Listing and clearing:** a reason stays listed until 10 minutes after it stopped holding; the window is active while any reason is listed, so it clears 10 minutes after none holds. `reasons` are the listed reasons, in the order above.
- **`since`:** when the window became active. Overlapping reasons keep one window and its start; a reason that begins after the window cleared opens a new one. `since` is omitted and `reasons` is `[]` while inactive.
- **Metric:** `kubepulse_upgrade_window{node,reason}` has one series per reason, 1 while it is listed and 0 otherwise, so `max by (node)` equals `upgradeWindow.active`.
- **Restarts:** the last inputs, the reason times and `since` are kept in `KUBEPULSE_STATE_DIR/window.json` (written on change, atomically, never containing more than the inputs above) and reloaded at start, so a reboot while the agent was down is still compared with the `boot_id` seen before, and an open window survives an agent restart. A file of another node or format version is ignored.
- **Reporting:** a window change asks the reporter to compare at once, and the change is significant (`docs/specs/crds.md`). Before the first check of this process and without a saved state, the `NodeReport` omits `upgradeWindow`.

## Large-cluster mode

**Sizing.** The upstream guidance at writing: "Kubernetes v1.38 supports clusters with up to 5,000 nodes. More specifically, Kubernetes is designed to accommodate configurations that meet all of the following criteria: No more than 110 pods per node; No more than 5,000 nodes; No more than 150,000 total pods; No more than 300,000 total containers" (https://kubernetes.io/docs/setup/best-practices/cluster-large/, retrieved 2026-12-20; the page renders the criteria as a list). The mode is sized for 5,000 nodes and stays correct to 10,000. It changes four things and nothing else: the heartbeat interval, the `NodeReport` max age, the canary peers (a sample instead of the full mesh), and three agent metrics. Code: `agent/internal/largecluster` and `agent/internal/peers` (`sample.go`, `zones.go`).

**Node count.** N is the number of nodes running a canary pod that is not being deleted (any phase), this node included, as the agent's canary informer sees it. It costs no request and no RBAC beyond canary discovery. Each agent decides from its own view; views agree up to the informer's lag. Without the canary (`canary.enabled: false`) there is no N: `auto` never turns the mode on, and `on` keeps `heartbeatSeconds` (set it from the formula below yourself) and has no peers to sample.

**Mode** (`agent.largeCluster.mode`): `off` keeps the behaviour above everywhere; `on` turns the mode on from the start; `auto` (the default) turns it on when N reaches `autoThresholdNodes` (default 500) and off again when N falls below 90% of it, so a cluster hovering at the threshold does not flip between the full mesh and the sample. Why 500 (an engineering choice, not a measurement; the scale scenario of the roadmap measures it):
- In the full mesh every node opens N − 1 connections per probe round on each of two paths (agent host probes and canary pod probes) and answers as many. Per node that grows with N, and cluster-wide with N². At 500 nodes and the default 15 s interval it is about 67 new outbound connections a second per node, plus as many inbound, each leaving a connection-tracking entry behind it for a while (an estimate from the round rules, not measured). The canary's CPU limit (50m, sized on a three-node kind cluster where it peaked at about 17m) does not grow with N; the sample's cost does not either.
- With the default write budget the heartbeat formula below first moves above 900 nodes, so at 500 the mode changes the probing only; the heartbeat follows the formula without a jump.

**Heartbeat interval.** While the mode is on, the effective interval is

H(N) = min(300 s, max(`heartbeatSeconds`, ⌈N ÷ (0.9 × R)⌉ s)), with R = `agent.largeCluster.maxLeaseWritesPerSecond` (default 100).

Every wait is drawn from [0.9, 1.0] × H (unchanged jitter), so N agents renew at most N ÷ (0.9 × H) ≤ R times a second cluster-wide, up to the 300 s cap (about 27,000 nodes at R = 100). The budget is a fixed rate instead of a per-node one, so the agents' share of the API server stops growing with the cluster. The agent's requests fall in the default `workload-low` priority level, which the upstream API Priority and Fairness page describes as "for requests from any other service account, which will typically include all requests from controllers running in Pods" (https://kubernetes.io/docs/concepts/cluster-administration/flow-control/, retrieved 2026-12-20), so the budget also bounds what the agents take from those controllers. R = 100 is an engineering default, not measured. With `heartbeatSeconds` 10 and `reportSeconds` 60 (`agent/internal/largecluster` tests):

| Nodes | Mode (`auto`) | H | Silent after (3 H) | Renewals per second, mean / worst | `NodeReport` max age, log templates off / on |
|---|---|---|---|---|---|
| 10 | off | 10 s | 30 s | 1.1 / 1.1 | 60 s / 60 s |
| 500 | on | 10 s | 30 s | 52.6 / 55.6 | 60 s / 60 s |
| 5,000 | on | 56 s | 168 s | 94.0 / 99.2 | 336 s / 240 s |
| 10,000 | on | 112 s | 336 s | 94.0 / 99.2 | 672 s / 240 s |

**Telling core the interval.** Every renewal writes `spec.leaseDurationSeconds` = 3 × H and the annotation `kubepulse.example.io/heartbeat-seconds: "<H>"`. A renewal reads H once and uses it both for what it writes and for the wait that follows, so the Lease always states the silence threshold that holds until the next renewal: a longer interval applies only after a renewal has announced it, and a shorter one applies after the wait already announced. Core must take each node's silence threshold from its Lease (`leaseDurationSeconds`, falling back to 3 × `agent.heartbeatSeconds` when it is absent), not from its own configuration; with a fixed 3 × `heartbeatSeconds`, core would mark every node silent once H grows past `heartbeatSeconds`.

**`NodeReport`.** The rule of `crds.md` is unchanged: a significant change is written at once, at most once per check interval, and an unchanged report is rewritten at the max age. In the mode the check interval is H, and the max age is max(`reportSeconds`, H, min(⌈`reportSeconds` × H ÷ `heartbeatSeconds`⌉, cap)), where the cap is 3,600 s, or 240 s while `agent.logTemplates.enabled` (a template is listed for 5 minutes, so a write at least every 4 minutes carries every template). Quiet nodes then write at most 0.9 × R × `heartbeatSeconds` ÷ `reportSeconds` (15 with the defaults) times a second cluster-wide; with log templates on, the 240 s cap makes it N ÷ 240 instead (about 21 at 5,000 nodes, 42 at 10,000). Changing nodes write at most once per node per H, which is at most about R a second even if every node changes at every check. A change on every node at once (scenario S1) still writes up to N reports within about one probe interval, because the first significant write is not delayed; the API server's priority and fairness queues absorb that burst (not measured). The significance rules stay as they are: with the sample, one failing peer moves a ratio by 1 ÷ (sample size), 1/32 with the defaults, far below the 0.2 threshold, so a single flapping peer is not significant.

**Sampled canary peers.** While the mode is on, the remote list (what the agent probes from the host network and sends to its canary with `PUT /peers`, so both paths probe the same peers) is a sample instead of every canary; the 5,000 cap does not apply.
- **Ring.** Each node with a Ready remote canary has one place on a hash ring (its newest Ready canary when a rollout briefly leaves two): FNV-64a over `kubepulse-peer-ring\0` and the node name, then the splitmix64 finalizer; ties go by name. A place depends on the node name only, so an agent restart, or a canary restarting with a new IP, changes nothing.
- **Walk.** A node walks the ring clockwise from its own place (whether or not its own canary is on the ring) and takes the first `sameZonePeers` (default 16) nodes in its own zone and the first `crossZonePeers` (default 16) nodes outside it. A class with fewer members than its quota is taken whole and leaves the rest of the budget (`sameZonePeers + crossZonePeers`) to the other class. When the node's own zone is unknown, all peers are one class and the whole budget goes to the first ring neighbours.
- **Zones.** A node's zone is its Node label `topology.kubernetes.io/zone`, which upstream lists as "Used on: Node, PersistentVolume" and describes as: "On Node: The kubelet or the external cloud-controller-manager populates this with the information from the cloud provider. This will be set only if you are using a cloud provider." (https://kubernetes.io/docs/reference/labels-annotations-taints/, retrieved 2026-12-20). Canary pods do not carry it, and a Node informer in every agent would deliver every Node update in the cluster to every agent. So, while the mode is on, each agent reads at start and then every 30 minutes (each wait drawn from [0.9, 1.0] of that) its own Node (a get with `resourceVersion=0`) and the names of the Nodes in its zone: `GET /api/v1/nodes?labelSelector=topology.kubernetes.io/zone=<zone>&resourceVersion=0&includeObject=None` with `Accept: application/json;as=Table;v=v1;g=meta.k8s.io`, the server-side table form, so the answer holds rows of printed columns and no Node objects. RBAC: `nodes` `get` and `list`, which the agent's ClusterRole already has. A failed reading keeps the last membership and is retried after 1 minute, doubling up to 30 minutes. Nothing is read while the mode is off. At 5,000 nodes in three zones a reading is about 1,700 rows, and all agents together make about 3 readings a second (an estimate). An agent knows only which nodes share its zone, so the cross-zone part follows the ring across all other zones, in proportion to their size, rather than a quota per zone. A node that joins this zone counts as cross-zone until the next reading. A node without the label (no cloud provider, nobody set it) samples without zones.
- **Coverage.** Let K = min(`sameZonePeers`, `crossZonePeers`). Take a node q and the node p that is j places after q on the ring, j ≤ K. However q classifies the j − 1 nodes between them, at most j − 1 are in p's class, so p is at most the j-th of its class on q's walk, and j ≤ K ≤ that class's quota (or the class is taken whole). So **every node is probed by each of the K nodes before it on the ring: at least K others**, whatever zones each agent knows or gets wrong, as long as the agents see the same set of Ready canaries (they do, up to the informer's lag). `peers/sample_test.go` checks it on simulated clusters of 1,000 and 5,000 nodes (equal zones, a 1% zone, a three-node zone, no zone labels), with agents that know no zone or a stale membership, and on 400 random small clusters.
- **Churn.** A node joining or leaving moves a walk by at most one place, so it changes about `sameZonePeers + crossZonePeers` samples by one peer each. In the 5,000-node test, 1% of the nodes leaving and 1% joining changed 1.7% of the sample entries (2,745 of 158,400) and left 2,803 of the 4,950 surviving samples untouched (at most 4 peers changed in one sample).
- **Re-sampling.** On every recomputation of the canary informer (pod events coalesced for 1 s) and when a zone reading changes the membership; `PUT /peers` sends the new list as before.
- **Bounded.** At most `sameZonePeers + crossZonePeers` peers (at most 512) per node per round, instead of N − 1. The probe-round rules ("Probe rounds") are unchanged.
- **Ratios.** Unchanged per probe kind: successes ÷ probes started in the last round, over the sampled list; `large_payload` still fetches from one random peer of the list. A ratio's granularity is 1 ÷ the sample size.

**Metrics** (none has a per-peer label): `kubepulse_agent_large_cluster` (0 or 1), `kubepulse_agent_cluster_nodes` (N), `kubepulse_agent_heartbeat_interval_seconds` (H), `kubepulse_agent_peers{set}` (`remote`: usable remote canaries; `selected`: the list probed; `same_zone` and `cross_zone`: the sample by zone relation, in the mode only) and `kubepulse_agent_peer_coverage`: the fewest other nodes that probe each node by construction, which is every remote canary in the full mesh, K (or every remote node, if fewer) in the sample, and 0 for the hash-capped list, which promises none.

**Not solved here.** Each agent still watches every canary pod (one informer per agent over N canaries, trimmed after receipt): a rollout of the canary DaemonSet delivers each canary pod update to every agent, so its watch traffic grows with N². Candidates for a later slice are a watch on the EndpointSlices of a headless canary Service, which also carry each endpoint's `zone` and `nodeName` (https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/: "nodeName - The name of the Node this endpoint is on. zone - The zone this endpoint is in."), or a peer assignment published by core. Core's side of the mode (per-Lease silence threshold, metadata-only or field-trimmed informers, per-cohort aggregation) is tracked in the roadmap.

## Lifecycle and budgets

- Start-up order: heartbeat, then facts, then probes, then log mining. In detail: heartbeat, facts, upgrade window, report, canary discovery (`peers`), the zone reader of large-cluster mode (`peers-zones`, unless the mode is `off`; it reads nothing while the mode is not on), `PUT /peers`, probes, the remote-write address check (`store-address`, only with `KUBEPULSE_REMOTE_WRITE_SERVICE`), then log mining. A failed sub-system never blocks the heartbeat; neither does the `store-endpoint` init container, which always exits 0 within its timeout. Each sub-system runs in its own goroutine; one that panics or returns early is logged and restarted after 5 s. The canary's prober is restarted the same way, so its `/ok` keeps answering.
- During a drain, DaemonSet pods normally keep running. On a reboot or kubelet restart the agent restarts and resumes from `/var/lib/kubepulse`.
- Budget: the agent stays under 100m CPU and 128Mi at p95 on a 30-pod node, and otelcol under 100m and 128Mi. `make overhead` measures both, and E2 reports them.
- API-server load: N nodes × (1 Lease renewal every 10 s, plus 1 `NodeReport` update every 60 s), and above 900 nodes in large-cluster mode at most `maxLeaseWritesPerSecond` renewals a second cluster-wide ("Large-cluster mode"). Document the measured request rate.

## Failure behaviour

| Failure | Agent behaviour | What core sees |
|---|---|---|
| Pod network broken | Canary ratios fall; host-path probes fall; remote write queues | `NodeReport` probes drop (control channel); core scores the probe features from them while the store has no samples (data-formats §5, "NodeReport fallback"); the data replays later |
| Cluster DNS broken | The canary's `dns` ratio falls. With the bundled store and `collection.storeAddress.mode: auto`, otelcol keeps writing to the store Service's ClusterIP (Channels, "Remote-write address"); with a DNS-named endpoint (`mode: dns`, an existing Prometheus, or the `dns` fallback at pod start) it cannot resolve the name once its connections close, and queues. The `NodeReport` is still written (the API server is reached by address) | The store answers core (config.md, "Reaching the metrics store"). With the ClusterIP it has fresh samples; otherwise core scores the probe features from the `NodeReport`s while the store has none (data-formats §5, "NodeReport fallback"), and the queued data replays later |
| API server unreachable from the node | Keeps probing and buffering; retries Lease renewal with backoff | Lease ages out, node marked **silent** (a finding) |
| Metrics store down | The otelcol write-ahead log grows (no cap in the pinned collector; see Channels) and replays when the store is back | A gap that fills in after recovery; `dataChannel.droppedTotal` counts only batches the store rejected |
| Agent crash loop | n/a | Lease missing; node silent; pod status via informer |

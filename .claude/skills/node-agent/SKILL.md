---
name: node-agent
description: How to build KubePulse's Go node agent and canary - module layout, the heartbeat Lease, NodeFacts collection without the CRI socket, NodeReport updates, host-network and canary probes, peer distribution to the local canary, CRI log tailing with masking and Drain template mining, upgrade-window marking, metrics, resource budgets and tests. Use when working in agent/.
---

# Node agent and canary (Go)

The contract is `docs/specs/agent-protocol.md`, with formats in `docs/specs/crds.md` and data-formats §2. The data-path decision is ADR-0004.

## Layout

```
agent/
  cmd/kubepulse-agent/main.go     flags/env → config; start sub-systems; signal handling
  cmd/kubepulse-canary/main.go    flags/env → canary server; signal handling
  internal/canary/               /ok, /large, PUT /peers (source-IP or token rule), /metrics; peer, DNS and large-payload probing
  internal/config/               env + flags (NODE_NAME, POD_NAMESPACE from the downward API; names and bounds in the spec's "Process configuration")
  internal/health/               liveness (/healthz) and readiness (/readyz) handlers shared by both binaries
  internal/httpserv/             hardened http.Server (timeouts, header limits, graceful shutdown)
  internal/version/              version and commit set by -ldflags, exported as *_build_info
  internal/heartbeat/            Lease kubepulse-agent-<node>
  internal/facts/                NodeFacts collectors
  internal/report/               NodeReport status writer (server-side apply, field manager "kubepulse-agent")
  internal/probes/               host → remote canary probes; local canary scrape
  internal/peers/                canary pod informer (local vs remote), PUT /peers to the local canary
  internal/logtpl/               tailer, masker, Drain, persistence, counters
  internal/window/               upgrade-window state machine
  internal/metrics/              stdlib text exposition; Spec() must equal the spec's Metrics table (spec_test.go enforces it)
  internal/kube/                 client-go setup, rate limits, retries
  internal/storeaddr/            remote-write address: Resolve + WriteFile (subcommand), Watcher (address and stale metrics)
  cmd/kubepulse-agent/resolve.go subcommand `resolve-remote-write` (the store-endpoint init container) and the dispatch
```

## Sub-systems

| Sub-system | How |
|---|---|
| Heartbeat | Renew the Lease every `heartbeatSeconds` (in large-cluster mode the effective interval, read once per renewal and written as `leaseDurationSeconds` = 3 × it plus the `kubepulse.example.io/heartbeat-seconds` annotation before it is waited) with a separate client and rate limiter. Never wait on other sub-systems. On failure, retry with backoff and expose `kubepulse_agent_heartbeat_failures_total` |
| Large-cluster mode | `internal/largecluster` (mode, node count from the canary informer, hysteresis, heartbeat and report formulas, metrics); `peers/sample.go` (hash ring, same-zone and cross-zone walks, coverage ≥ min(quotas)); `peers/zones.go` (own zone plus a Table-form list of the zone's Node names every 30 min, only while the mode is on). Contract: `agent-protocol.md`, "Large-cluster mode" |
| Facts | cgroup: `stat -f /sys/fs/cgroup` (`cgroup2fs` → v2). Runtime: **from Node `status.nodeInfo.containerRuntimeVersion`** via the API, so no CRI socket mount is needed (mounting it would be root-equivalent). Kernel and OS: from Node `status.nodeInfo.kernelVersion` and `osImage`, so no extra mount. Kubelet config: `/var/lib/kubelet/config.yaml`; flags: `KUBELET_KUBEADM_ARGS` and `KUBELET_EXTRA_ARGS` in `/var/lib/kubelet/kubeadm-flags.env` (kubeadm), then `/etc/default/kubelet` (document other distributions as `null`). `kubelet.flag_files` keeps one `{file, var, flags}` item per assignment (node path, never `/host/...`; each assignment normalized on its own); `kubelet.flags` is their concatenation, and both are null together (more than 16 items: `flag_files` null only, the CRD bound). Static pods: parse `/etc/kubernetes/manifests/*.yaml` for image and command flags, redacting key and token paths. CNI: file names in `/etc/cni/net.d`, MTU from the conflist when present. Boot ID: `/proc/sys/kernel/random/boot_id` |
| Report | Every `reportSeconds`, or on significant change (a probe ratio moving more than 0.2, a window change). Includes up to 50 new redacted templates per period |
| Probes | Targets come from the peers informer. HTTP GET `/ok` on each **remote** canary's pod IP and `canary.port` (8080 by default) from the host network (`cross_node_host`; tests node routes and tunnels). Scrape the **local** canary's `/metrics` over the node-local veth each round and re-export only its `cross_node_pod`, `dns` and `large_payload` series with the agent's `node` and `source="canary"`. The canary, not the agent, does pod-to-pod `/ok`, DNS (through the pod's resolver) and `/large`. Shared round rules (32 in flight, new connection per probe, round deadline, rotating offset) are in `agent-protocol.md`, "Probe rounds". `crossNodeSuccess` = min(host, pod). Failures are counted in `kubepulse_probe_attempts_total` and `kubepulse_probe_failures_total{reason}` (fixed reasons, `internal/probes/failures.go`, the `Tracker`) and logged at most once per probe and reason every 60 s with a suppressed count; ratio semantics are unchanged |
| Peers | One informer on the canary pods in `POD_NAMESPACE` (`KUBEPULSE_CANARY_SELECTOR`, objects trimmed), split into the **local** canary (`spec.nodeName == <self>`) and **Ready** remote ones; in large-cluster mode a zone-aware sample (`sameZonePeers` + `crossZonePeers`), otherwise every one, and above 5,000 a per-node hash-ranked subset. Every 30 s and on change (coalesced 1 s), `PUT /peers` to the local canary (contract and source-IP or token rule in `docs/specs/agent-protocol.md`; token file re-read before each PUT). The canary therefore needs no API access and no DNS for discovery |
| Log templates | Tail CRI-format lines (`<ts> <stream> <P/F> <msg>`; join partial `P` lines) under `/var/log/pods`, following rotation by inode. Mask with ordered regexes (IPv4/IPv6, UUID, hex ids, emails, JWT-like tokens, hostnames/FQDNs, numbers) before mining. Run one Drain tree per (namespace, container), with depth and similarity threshold from config. Cap templates with LRU eviction and persist trees to `/var/lib/kubepulse/drain/` |
| Window | Inputs: Node `spec.unschedulable`, kubelet version, boot ID, static-pod images, all from the facts publisher's per-minute check (`facts.Observation`), never read twice. Active while any input changed in the last 15 min or the node is cordoned; each reason stays listed 10 min after it stops holding. State persisted in `/var/lib/kubepulse/window.json` |
| Remote-write address | Bundled store with `collection.storeAddress.mode: auto` only (contract: `agent-protocol.md`, Channels, "Remote-write address"). The init container `store-endpoint` (UID 65532) runs `kubepulse-agent resolve-remote-write`. Only a plain-`http` URL whose host names that Service (`<svc>.<ns>.svc[.<domain>]`, else `tls`/`host_mismatch` with no API call) is rewritten. A `get` of the store's Service (resourceVersion 0; transient errors (timeouts, network, 429, 5xx) retried with 250 ms → 2 s backoff until `--timeout`; 404/403/401/other 4xx and answers about the Service final; a request that hangs is abandoned; panics recovered) gives the URL with its host replaced by a ClusterIP that serves the URL's port over TCP, else the DNS URL with a fixed reason; written atomically without a newline; **always exit 0**, also after a panic, so the heartbeat is never blocked. The agent (`KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE`, `KUBEPULSE_REMOTE_WRITE_SERVICE`) exports `kubepulse_agent_remote_write_address{node,mode}` and, every 10 min ±10%, `kubepulse_agent_remote_write_address_stale{node}` (the rule applied again differs from the file: restart the agent pods). Addresses only at debug; the URL never in logs |

## Drain notes

Drain (He et al., ICWS 2017) is a fixed-depth parse tree:
1. Route by token count, then by the first tokens. Tokens with digits route to a wildcard child.
2. Within a leaf, pick the template with the best token similarity ≥ threshold.
3. On a match, merge tokens into `<*>`; otherwise create a new template.

Keep template ids stable as `hash(namespace, container, first template text)`, and keep an id map when templates merge.

## Budgets and safety

- Agent at p95 ≤ 100m CPU and ≤ 128Mi on a 30-pod node. Tail with bounded buffers; lines above a rate cap are dropped and counted in `kubepulse_agent_dropped_log_lines_total`.
- Read-only mounts everywhere except `/var/lib/kubepulse`. No privileged mode, no added capabilities, `readOnlyRootFilesystem: true`, non-root where the file permissions allow it (document any exception).
- The agent uses client-go QPS 5 / burst 10.

## Tests

- **Table tests:** masker, CRI parser and the window state machine.
- **Drain:** golden tests against Drain3 output on LogHub samples (record their versions).
- **Fake client-go:** heartbeat, report and facts publishing (`internal/kube/kubetest` has a dynamic fake whose status apply replaces the status, as a forced apply does).
- **Redaction parity:** `internal/facts/redact.go` ports `core/kubepulse/snapshot/nodefacts.py`. Change both together, and add the case to `internal/facts/testdata/redaction-cases.json`, which Go (`redact_test.go`) and Python (`core/tests/testbed/test_agent_nodefacts_parity.py`) both check. The golden record `testdata/golden/nodefacts-cp-v2.json` is hand-written; the Go test compares the collector's output with it and the Python test parses it.
- **Fake clock:** intervals and windows.
- **Remote-write address:** `internal/storeaddr` table tests against a fake clientset (ClusterIP with path and query, IPv6 brackets, host and tls prechecks, headless, port mismatch, 403, 429/5xx/refused until the deadline, a reactor that fails twice then succeeds, a hanging request, a panicking request, a missing Service), the backoff sequence, the atomic write, the stale check on a fake clock; `cmd/kubepulse-agent/resolve_test.go` for exit 0 in every case and the dispatch leaving the default run alone.
- **Probes:** an `httptest` canary.
- **e2e on kind:** every node shows a fresh Lease, NodeFacts and NodeReport; probe metrics reach the metrics store; kill and restore remote write and see the data replayed.
- **Overhead:** `make overhead` records `kubectl top` and cAdvisor series for 30 min under a 30-pod load.

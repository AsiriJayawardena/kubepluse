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
```

## Sub-systems

| Sub-system | How |
|---|---|
| Heartbeat | Renew the Lease every `heartbeatSeconds` with a separate client and rate limiter. Never wait on other sub-systems. On failure, retry with backoff and expose `kubepulse_agent_heartbeat_failures_total` |
| Facts | cgroup: `stat -f /sys/fs/cgroup` (`cgroup2fs` → v2). Runtime: **from Node `status.nodeInfo.containerRuntimeVersion`** via the API, so no CRI socket mount is needed (mounting it would be root-equivalent). Kernel and OS: from Node `status.nodeInfo.kernelVersion` and `osImage`, so no extra mount. Kubelet config: `/var/lib/kubelet/config.yaml`; flags: `/var/lib/kubelet/kubeadm-flags.env` (kubeadm; document other distributions as `null`). Static pods: parse `/etc/kubernetes/manifests/*.yaml` for image and command flags, redacting key and token paths. CNI: file names in `/etc/cni/net.d`, MTU from the conflist when present. Boot ID: `/proc/sys/kernel/random/boot_id` |
| Report | Every `reportSeconds`, or on significant change (a probe ratio moving more than 0.2, a window change). Includes up to 50 new redacted templates per period |
| Probes | Watch canary pods in `kubepulse-agent` (label selector), split into the **local** canary (`spec.nodeName == <self>`) and **remote** ones. HTTP GET `/ok` on each canary's pod IP and `canary.port` (8080 by default) from the host network (tests node routes and tunnels), and `/large` for the MTU probe. Resolve DNS through the cluster DNS Service IP from the kubelet config (`clusterDNS`). Scrape the local canary's `/metrics` over the node-local veth and re-export it with `source="canary"` |
| Peers | Every 30 s and on change, `PUT /peers` to the local canary with the remote canary IPs (contract and source-IP or token rule in `docs/specs/agent-protocol.md`). The canary therefore needs no API access and no DNS for discovery |
| Log templates | Tail CRI-format lines (`<ts> <stream> <P/F> <msg>`; join partial `P` lines) under `/var/log/pods`, following rotation by inode. Mask with ordered regexes (IPv4/IPv6, UUID, hex ids, emails, JWT-like tokens, hostnames/FQDNs, numbers) before mining. Run one Drain tree per (namespace, container), with depth and similarity threshold from config. Cap templates with LRU eviction and persist trees to `/var/lib/kubepulse/drain/` |
| Window | Inputs: Node `spec.unschedulable`, kubelet version, boot ID, static-pod image hashes. Active while any input changed in the last 15 min or the node is cordoned; cleared 10 min after |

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
- **Redaction parity:** `internal/facts/redact.go` ports `core/kubepulse/snapshot/nodefacts.py`. Change both together, and add the case to `internal/facts/testdata/redaction-cases.json`, which Go (`redact_test.go`) and Python (`core/tests/test_agent_nodefacts_parity.py`) both check. The golden record `testdata/golden/nodefacts-cp-v2.json` is hand-written; the Go test compares the collector's output with it and the Python test parses it.
- **Fake clock:** intervals and windows.
- **Probes:** an `httptest` canary.
- **e2e on kind:** every node shows a fresh Lease, NodeFacts and NodeReport; probe metrics reach the metrics store; kill and restore remote write and see the data replayed.
- **Overhead:** `make overhead` records `kubectl top` and cAdvisor series for 30 min under a 30-pod load.

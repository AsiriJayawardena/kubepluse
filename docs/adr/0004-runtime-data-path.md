# ADR-0004: Runtime data path and failure-aware design

- **Status:** accepted, 2026-12-11

## Context

Design v0.1 §6.3 asks for agents that keep reporting when the CNI breaks: hostNetwork, local buffering, "silence is a signal", upgrade tolerance, priority and limits. The design review found two gaps:

1. **Where the reports go.** A hostNetwork agent that reports to a Service backed by pods on the pod network loses its path during a CNI failure anyway.
2. **What the agent can see.** An agent on the host network cannot see pod-network health on its own.

## Decision

1. **Two channels from every node.**
   - The **control channel** goes agent → API server over the node network: a heartbeat Lease plus `NodeReport` and `NodeFacts` status. It survives pod-network failure.
   - The **data channel** carries metrics, through an OpenTelemetry Collector sidecar that remote-writes to the metrics store with a persistent on-disk queue. It buffers during outages and replays afterwards.
2. **Probes that measure the failure.** A tiny `kubepulse-canary` DaemonSet runs on the pod network. The agent probes remote canary pod IPs from the host network (node routing, as in the Reddit failure). Canaries probe each other pod-to-pod, check DNS, and fetch a large payload (MTU). The local agent scrapes its local canary through the node-local veth.
3. **Silence is a finding.** A heartbeat Lease older than 3× its interval marks the node silent.
4. **Upgrade awareness.** The agent marks upgrade windows (cordon, kubelet version change, boot ID change, static-pod image change). Core builds the rollout context from these marks plus its node informer.
5. **Reuse collection.** The OpenTelemetry Collector contrib sidecar handles hostmetrics, kubeletstats, scraping and the persistent queue. kube-state-metrics provides object state. VictoriaMetrics single-node is the bundled store, because it accepts remote write and answers PromQL. Alternatively, use an existing Prometheus (query URL plus remote-write URL). Core watches Events through its informers and stores them, since Events expire quickly. No new TSDB is built.
6. **Core during CNI failure.** Core talks to the API server through `natOutgoing`/SNAT on most CNIs. `core.hostNetwork: true` is an opt-in for clusters where that path also breaks. The trade-off is documented.
   *Amended 2026-12-26:* core also has to read the metrics store. In the first live S1 run (Azure, kind) core and the bundled store were on different nodes, so when the pod network failed every detection window was skipped for as long as the outage lasted, while all four `NodeReport`s said cross-node traffic was at 0. With the bundled store, core and VictoriaMetrics now prefer the same node (a soft pod affinity in both directions): traffic within a node survives, and the NodeReport fallback fills the probe features of the other nodes. An existing Prometheus stays exposed to this failure, and so does a cluster where the scheduler could not place the two together.
   *Amended 2026-12-27:* the in-cluster model server (`remediation.localModel`) prefers core's node in the same way, but in one direction only. Core does not prefer the model server, because a large model could then pull core away from the store. Core connects to both by the Service's ClusterIP, so neither needs cluster DNS (config.md, "Reaching the metrics store" and "Reaching the model provider").
7. **Budgets.** Agent and otelcol each stay at or below 100m CPU and 128Mi memory per node. API-server load is at most one Lease renewal per 10 s plus one `NodeReport` update per 60 s per node. Both are measured in E2.

## Consequences

- The agent pod has two containers. Its namespace runs the privileged Pod Security level (hostNetwork plus read-only hostPath), isolated from core and the UI, which run the restricted level.
- On GKE Autopilot, EKS Fargate and similar platforms the agent and canary are disabled. API-level analysis and kube-state-metrics-based features still work, and node-level checks report `unknown`.
- Contracts: `docs/specs/agent-protocol.md`, `docs/specs/crds.md`.

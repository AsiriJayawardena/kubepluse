# S15: node outage (everyday incident)

Spec: `docs/specs/scenarios.md` (S15). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`. This scenario tests agent heartbeats, canary probes and incidents (ADR-0009; data-formats section 9), outside RQ1 to RQ4.

## What it reproduces

The worker `<cluster>-worker2` runs one replica of the 2-replica Deployment `s15/s15-web`. `docker stop` stops the node container: its kubelet, KubePulse agent and canary go silent together. About 40 s later the node lifecycle controller marks the node Ready=Unknown and its pods Ready=False. KubePulse should open one `node_down` incident on `/Node//<cluster>-worker2` (rule `node_down.unreachable`: Ready Unknown and the agent silent), list the s15-web pod among the affected pods, open no incidents for the pods themselves, and resolve the incident `incidents.resolveAfterMinutes` after the node is back.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh default`; KubePulse ready (installed by the run only on a cluster it created); an agent ready on every node and none silent; no open `node_down` incident; worker2 running and schedulable (undoes an interrupted run); applies `manifests/s15.yaml` and makes sure one pod is on worker2; waits for `verify.sh` healthy |
| `inject.sh` | Checks that `<cluster>-worker2` is a node of this kind cluster (`kind get nodes --name` and the `io.x-k8s.kind.cluster` label), then `docker stop` |
| `control.sh` | `kc cordon`, `kc drain --ignore-daemonsets --delete-emptydir-data`, wait 60 s, `kc uncordon` on the same worker |
| `verify.sh` | Node Ready plus the readiness of its s15-web pod. Impacted when the node is not Ready and none of its s15-web pods is ready |
| `collect.sh DIR` | Nodes, pods, agent Leases, NodeReports, Events, the agents' probe metrics (`docker exec <node> curl 127.0.0.1:9469/metrics`), core metrics. Before the action it starts the incident watcher; after the window it runs the ground-truth check (`kpcore.py check --scenario S15`) while the node is still down |
| `recover.sh` | Fault run: `docker start` (after the same check), waits for Ready and a healthy workload (`recover` event), then waits for the incident to resolve and amends `ground-truth.json` |
| `cleanup.sh` | Starts the node if it is still stopped, uncordons it if needed, waits for every node Ready, deletes `s15`. Deletes the cluster only if this run created it |

```bash
bash scenarios/run.sh scenarios/S15-node-outage --check
# On kubepulse-default (KubePulse installed): --reuse-cluster, so the runs are not reportable.
bash scenarios/run.sh scenarios/S15-node-outage --reuse-cluster --run-id dev-control-1 --control
bash scenarios/run.sh scenarios/S15-node-outage --reuse-cluster --run-id dev-fault-1
```

A fault run takes about 20 minutes: the incident resolves `resolveAfterMinutes` (10) after the node is back. API-level checks need `KUBEPULSE_DASHBOARD_TOKEN`, exported by you (the command is in `../S14-bad-image/README.md`); without it they are recorded as `skipped`.

## How it is observed

- **T_detect:** `kpcore.py watch` (started by `collect.sh` before the action) appends a `detect` event when the incident opens: `opened_at` from the API with the token, otherwise `/readyz` `checks.incidents.last_evaluation_at` at the first poll where `kubepulse_core_incidents_open{type="node_down"}` rose.
- **Agent silent:** the first watcher sample where `kubepulse_core_agents{state="silent"}` rose, and the agent Lease's last `renewTime` plus 3 heartbeats; with the token also the incident's `agent_silent:<node>` trigger.
- **Peer probes:** the agents on the running nodes, read with `docker exec ... curl` while worker2 is still down. VictoriaMetrics runs on worker2 on `kubepulse-default`, so the metrics store cannot be used for this.
- **Resolution:** `recover.sh` polls the API incident state (token) or the `node_down` open count (metrics) after the node is Ready.

## Runs

See the table at the end (filled in from the run directories).

## Known gaps and deviations from reality

- **Not reportable.** The runs reuse `kubepulse-default` (`--reuse-cluster`). The 3 fault and 3 control runs on fresh clusters are not done; `setup.sh`'s install path for a fresh cluster has not been run.
- **`docker stop` is an orderly shutdown**, not a power cut: kind node images set `STOPSIGNAL SIGRTMIN+3`, so systemd stops the services first (within docker's 10 s timeout). No graceful node shutdown is configured, so the kubelet does not report it and the control plane sees the same silence. `docker kill` would be closer to a power cut.
- **Drain flag.** The control adds `--delete-emptydir-data` to the spec's `kubectl drain --ignore-daemonsets`: the bundled VictoriaMetrics pod on worker2 has an emptyDir and the drain refuses it otherwise.
- **Metrics store on the stopped node.** On `kubepulse-default` VictoriaMetrics runs on worker2 (local-path volume), so the outage also stops the metrics store: detector windows are skipped and probe-based detections cannot join the incident. In the control, the drain leaves the VictoriaMetrics pod Pending until the uncordon.
- **Without the token** the incident check is by type only, "the pods open no incidents of their own" becomes "no other type's open count rose", and the cause rule and affected pods are `skipped`.
- **Eviction is not exercised.** `recover.sh` starts the node about 4 to 5 minutes after the stop, normally before the 300 s NotReady toleration evicts its pods.
- **No network partition variant.** The `node_down.kubelet` and `node_down.not_ready` rules (agent still reporting) are not covered.

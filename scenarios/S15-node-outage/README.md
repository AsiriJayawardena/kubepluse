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
- **Peer probes:** the agents' own `kubepulse_probe_success_ratio` on the running nodes, read with `docker exec ... curl` on every watcher poll (`kpcore.py watch --agent-cluster`); the check passes when each running node shows a ratio below 1 at some point after inject. VictoriaMetrics runs on worker2 on `kubepulse-default`, so the metrics store cannot be used for this. The agents drop a peer once its canary is not Ready, so the drop lasts about a minute ("Findings", a).
- **Resolution:** `recover.sh` polls the API incident state (token) or the `node_down` open count (metrics) after the node is Ready.

## Runs

All on `kubepulse-default` with `--reuse-cluster` (not reportable), `git_dirty: true`. `dev-control-1` on 2026-12-19 at git_sha 353349e, `dev-fault-1` at e1f39f9, `token-*` on 2026-12-20 at 51c5d5f. `token-*` runs had `KUBEPULSE_DASHBOARD_TOKEN` exported from a file the user wrote; each run directory was grepped for the token's first 8 characters afterwards and is clean.

| Run directory | Mode | Token | `pass` (impact) | `ground_truth` | T_detect − T_inject | Notes |
|---|---|---|---|---|---|---|
| `results/scenarios/S15-node-outage/dev-control-1` | control | no | true | partial | none | no `node_down`; cordon/uncordon records skipped (no token). An `unschedulable` incident opened at 17:31:13 (see "Findings", b) |
| `results/scenarios/S15-node-outage/dev-fault-1` | fault | no | true (60 s) | fail | 157.6 s (metrics) | agent silent 34 s after inject (Lease + 3 heartbeats: 32 s); no other type rose; resolved 611 s after the node was Ready (bound 630 s). `peer_probes_fail` failed: that version of the check read the probe ratios once, at the end of the window, after the peer had been dropped (see "Findings", a). The check now samples them on every watcher poll |
| `results/scenarios/S15-node-outage/token-control-1` | control | yes | true | pass | none | API: no `node_down` incident; 4 Node change records (cordoned by `kubectl.exe`/user; uncordoned attributed to `kube-controller-manager`/controller, see "Findings", c). `unschedulable` incident on `apps/StatefulSet/kubepulse-system/kubepulse-vm` at 01:45:19 again (not required, reported) |
| `results/scenarios/S15-node-outage/token-fault-1` | fault | yes | true (49 s) | **pass** | 150.1 s (API `opened_at`) | `i_934931c2dfe2d3f5`: `node_down` on `/Node//kubepulse-default-worker2`, rule `node_down.unreachable` (0.8), severity high, opened `agent_silent` start (01:50:05, 30 s after inject) + 120 s. Ready=Unknown at 01:50:17, pods Ready=False 01:50:18-19; `affected.pod_keys` lists all 6 pods on the node, s15-web included; no incident in namespace s15. Peer probes below 1 from +10.7 s to +65.5 s. Resolved 606 s after the node was Ready again (API; bound 630 s) |
| `results/scenarios/S15-node-outage/fix-control-1` | control | yes | true | **pass** | none | git_sha 9dde901, after the incident fixes. Every check passed: no `node_down` incident, no other incident (so no false `unschedulable` incident during the drain, finding b), cordon and uncordon change records present |
| `results/scenarios/S15-node-outage/fix-fault-1` | fault | yes | true | **fail** (as recorded; see finding d) | not recorded (the check looked only for incidents opened after inject) | git_sha 9dde901. Incident `i_2a41638bb5d14a54` was opened at 10:51 by an unrelated Holt-Winters detection on worker2; the stop (10:57:33) escalated it to `node_down` (`node_down.unreachable`, all 6 pods affected, triggers `agent_silent` 10:57:57 and node `Ready=Unknown` 10:58:08); it resolved 604 s after the restore. `incident_opened`, `cause_rule` and `affected_pods` failed on the old check. The run directory is not edited. With the current check this evidence is case `escalated`, T_detect a lower bound of 10:58:08 (+35 s); a rerun is needed to record it |

## Findings from the runs

**a. The other nodes' probes fail only until the stopped node is marked NotReady.** The agents build their peer list from the canary pods (an informer on the pods in `kubepulse-agent` with the canary selector, not Endpoints), keeping only pods with `Ready=True` (`agent/internal/peers/watcher.go`; `docs/specs/agent-protocol.md`, "Remote canaries": "`Ready` drops on a node that went `NotReady`, so a node reboot during an upgrade does not read as a network failure on every other node"). The node lifecycle controller marks the node Ready=Unknown 40 s after its last status (v1.31 default) and sets its pods' Ready to False; the agents then drop that canary and push the shorter list to their canaries. Measured in `token-fault-1` (watcher samples every ~6 s): `cross_node_host` on the running nodes was 0.5 from +10 to +53 s after the stop and back to 1.0 at +59 s; `cross_node_pod` was 0.5 from +28 s and back to 1.0 at +71 s on `worker`. The implementation follows the agent spec; the S15 ground truth item ("The other nodes' cross-node probes to its canary fail") holds only for that first minute. The two specs need reconciling by the author; the scenario's ground truth text is unchanged. Unexplained: single `cross_node_pod=0.0` samples at +119 s (control-plane) and +145 s (worker), each on the one remaining peer.

**b. The planned drain opens an `unschedulable` incident on KubePulse's own VictoriaMetrics.** On `kubepulse-default` the bundled VictoriaMetrics (`StatefulSet kubepulse-vm`, one replica) uses a local-path volume whose PV (`pvc-06cff840...`, class `standard`) has node affinity to worker2. The drain evicts `kubepulse-vm-0`; the StatefulSet re-creates it, and it cannot run anywhere while worker2 is cordoned. It is genuinely unschedulable: not anti-affinity, capacity or a taint on the other nodes, but the volume's node affinity plus the cordon (the scheduler's message lists only worker2, "1 node(s) were unschedulable"). In `dev-control-1` (core's Events store): Killing at 17:28:36, re-created and FailedScheduling (count 1) at 17:28:57, Scheduled at 17:29:58 when the node was uncordoned: **Pending for 61 s**. The incident (`i_66b3e3727e60a85c`, opened 17:31:13, severity critical: 0 of 1 available) opened although the Pending lasted only 61 s, because an `Unhealthy` Event row on the same pod key (readiness "connection refused" while VictoriaMetrics restarts; the row has grown since 2026-12-18 because StatefulSet pods keep their name) stayed active from 17:28:58, and Event signals stay active for `openAfterSeconds` after their last occurrence; `unschedulable` ranks above `probe_failure`, so it set the type. So the metrics store really was unavailable for about 2 minutes, but the type and likely cause point at the 61 s of Pending. Its likely trigger is the **uncordon** (the nearest Node record before opening), which is what ended the problem. `token-control-1` reproduced it (01:45:19, severity medium).

**c. The uncordon is attributed to the controller.** The `kubectl uncordon` change record has manager `kube-controller-manager` and actor `controller` (the cordon has `kubectl.exe`, `user`). Likely cause: removing `spec.unschedulable` drops kubectl's managedFields entry, so data-formats §8 falls back to the entry with the newest time. The default `actor=user,unknown` filter of `/changes` and the timeline therefore hides the user's uncordon.

**d. An incident already open on the node can turn into the outage incident.** Incidents merge by entity, so if an unrelated incident is open on the node when it stops (in `fix-fault-1`, a detection-opened one), the outage raises that same incident to `node_down` instead of opening a new one. The incident checks (`kpcore.py`, `s15_pick_incident`) now accept either case and record which applied (`ground_truth` evidence `incident_case`, `first_fault_trigger_ts`):
- `opened`: the incident on `/Node//<node>` opened or re-opened at or after inject. T_detect is its `opened_at`.
- `escalated`: it was open before inject, its type is `node_down` at the end, and it has a fault trigger stamped after inject (`agent_silent:<node key>` or `<node key>#Ready=Unknown|False`). T_detect is the first watcher poll that saw its type become `node_down` (`kpcore.py watch` records `escalated: true`); if the watcher missed it, the later of the first `agent_silent` and node Ready trigger stamps, which is a lower bound. The API exposes no type-change time, so the value is approximate (a poll interval of about 6 s plus the 15 s evaluation), and the check detail says so.

An unrelated open incident passes nothing: a different entity, a type other than `node_down`, or no fault trigger after inject all fail the check. The cost is that the scenario no longer proves the incident was opened by the outage; the detection that opened the earlier incident is reported by the run as it is, not hidden.

## Known gaps and deviations from reality

- **Not reportable.** The runs reuse `kubepulse-default` (`--reuse-cluster`). The 3 fault and 3 control runs on fresh clusters are not done; `setup.sh`'s install path for a fresh cluster has not been run.
- **`docker stop` is an orderly shutdown**, not a power cut: kind node images set `STOPSIGNAL SIGRTMIN+3`, so systemd stops the services first (within docker's 10 s timeout). No graceful node shutdown is configured, so the kubelet does not report it and the control plane sees the same silence. `docker kill` would be closer to a power cut.
- **Drain flag.** The control adds `--delete-emptydir-data` to the spec's `kubectl drain --ignore-daemonsets`: the bundled VictoriaMetrics pod on worker2 has an emptyDir and the drain refuses it otherwise.
- **Metrics store on the stopped node.** On `kubepulse-default` VictoriaMetrics runs on worker2 (local-path volume), so the outage also stops the metrics store: detector windows are skipped and probe-based detections cannot join the incident. In the control, the drain leaves the VictoriaMetrics pod Pending until the uncordon.
- **Without the token** the incident check is by type only, "the pods open no incidents of their own" becomes "no other type's open count rose", and the cause rule and affected pods are `skipped`.
- **Eviction is not exercised.** `recover.sh` starts the node about 4 to 5 minutes after the stop, normally before the 300 s NotReady toleration evicts its pods.
- **No network partition variant.** The `node_down.kubelet` and `node_down.not_ready` rules (agent still reporting) are not covered.

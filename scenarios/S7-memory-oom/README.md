# S7: memory pressure and OOM kills

Spec: `docs/specs/scenarios.md` (S7). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`. Phase 2 (runtime detectors; incident checks).

## What it reproduces

Mechanism (a) of the spec: a container that allocates past its 64Mi limit and crash-loops with OOMKilled. Mechanism (b), node MemoryPressure through a high `evictionHard`, needs a kind config at cluster creation and is not built.

How it works:

- Deployment `s7/s7-mem` (1 replica, busybox) holds `target_mib` MiB in an awk string, under a 64Mi memory request and limit.
- `target_mib` comes from ConfigMap `s7-alloc`, which the container re-reads every 5 s once the kubelet syncs the volume.
- The fault raises it to 256: the memory cgroup's OOM killer stops the allocator, the container exits OOMKilled, restarts, reads 256 again and crash-loops with back-off.
- The pressure stays inside namespace `s7`, behind the container's limit. KubePulse and the control plane are not starved.

Expected (`scenario.yaml`):

- **Baseline:** a baseline-mode detection on the pod's node with `pod_restart_rate`.
- **Rules:** the spec's rule detection is **expected to miss in v1**. The `rules` detector has no rule on restarts or OOM kills, and `oom_kills_rate` is not in feature catalogue v1. It is kept and reported, not removed.
- **Incident:** an `oom` incident on `apps/Deployment/s7/s7-mem`, rule `oom`, whose likely trigger is the ConfigMap change (a referenced ConfigMap is one of the `oom` row's change kinds).
- **Attribution:** nothing attributed to an upgrade. No rollout runs, and every detection must carry `rollout_id` null.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh`; checks KubePulse, the metrics store and that no rollout is watched. It waits until 2 x resolveAfterMinutes + 60 s have passed since the last S7 fault on this cluster, and until no incident is open on the entity. Then it recreates namespace `s7` (8 MiB target) and waits for verify healthy |
| `inject.sh` | `kubectl patch configmap s7-alloc` with `target_mib` 256 |
| `control.sh` | The same patch with 12 (still under the limit) |
| `verify.sh` | Pod and node status: impacted while a container has a current OOMKilled termination (finished in the last 180 s, or waiting in CrashLoopBackOff after it), or its node has MemoryPressure |
| `collect.sh DIR` | The workload, pods, ConfigMap, Events, logs (current and previous), node conditions and core metrics. Before the action it starts the runtime watcher; after the window it runs `kpruntime.py check --scenario S7` |
| `recover.sh` | Fault runs: `target_mib` back to 8, then waits for verify healthy (`recover` event; up to 10 minutes because of the back-off) |
| `cleanup.sh` | Deletes namespace `s7` |

## How to run

```bash
bash scenarios/run.sh scenarios/S7-memory-oom --check
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S7-memory-oom --reuse-cluster --run-id token-fault-2
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S7-memory-oom --reuse-cluster --run-id token-control-2 --control
grep -rqF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/scenarios/S7-memory-oom/token-fault-2 && echo LEAK || echo clean
```

## How detection is observed

- The runtime watcher records new detections (baseline mode with `pod_restart_rate`, `oom_kills_rate` or `container_restarts_max` is `expected`), incidents (the `oom` incident on the entity is `expected`), any rollout, and core's metrics.
- **T_detect** is the earlier of the incident's `opened_at` and the first baseline detection with `pod_restart_rate`, `oom_kills_rate` or `container_restarts_max` (its `evaluated_at` when it is late, data-formats §5). **Lead time** = T_impact − T_detect.

## Runs

All runs on `kubepulse-default` (recreated 2026-12-22), with `--reuse-cluster`, so they are **not reportable**. `KUBEPULSE_DASHBOARD_TOKEN` was set from the user's token file, and each run directory was grepped for the token's first 8 characters afterwards: clean. The `-1` runs (2026-12-22) used the build before the OOM and restart rules; the `-2` runs (2026-12-23) used the build with them, with pod-churn node detections joining the workload incident (data-formats §9 Grouping) and the store reached by Service IP (chart revision 3).

| Run directory | Mode | `pass` (impact) | `ground_truth` | T_detect − T_inject | Lead time | Notes |
|---|---|---|---|---|---|---|
| `results/scenarios/S7-memory-oom/token-control-1` | control | true (no impact) | **pass** | none | none | The pod (on worker2) moved from 8 to 12 MiB ("s7: holding 12 MiB"). No OOM, no incident on the entity, 0 detections in the window, no rollout. Unrelated: a `probe_failure` incident on the canary DaemonSet |
| `results/scenarios/S7-memory-oom/token-fault-1` | fault | true (66 s) | **fail** (baseline and rules detections missing) | 181.4 s (incident `opened_at`) | −116.3 s | The incident part passes; see below |
| `results/scenarios/S7-memory-oom/token-fault-2` | fault | true (55 s) | **pass** | 106.0 s (`rules` detection, window 06:58:00) | −51.1 s | One incident only, the workload's, with the node detections among its triggers; see below |
| `results/scenarios/S7-memory-oom/token-control-2` | control | true (no impact) | **pass** | none | none | No OOM, no incident, nothing tied to a rollout. Two `agent_silent` detections on worker2 (07:29, 07:30) and one on worker came from host starvation, not the scenario (see below) |

**token-fault-1.** T_inject 2026-12-22T11:17:17.599Z, T_impact 11:18:22.731Z (OOMKilled, after the kubelet synced the ConfigMap volume), T_detect 11:20:19Z.

- **Passed:** `fault_state` (exit 137, reason OOMKilled, 6 restarts by the end of the window, CrashLoopBackOff), `incident_opened`, `cause_rule`, `linked_change` and `not_attributed_to_upgrade`.
- **The incident:** `i_a7665f853d166b53`, type `oom` on `apps/Deployment/s7/s7-mem`, severity `critical` (none available). Likely cause: "The container exceeded its memory limit: container alloc exited with code 137. Likely trigger: change c_1a8b6221fd15555c at 2026-12-22T11:17:18Z by kubectl-patch (configmap keys: ~target_mib)". That is the injected ConfigMap change, actor `user`, as `cause.change_id` at confidence 0.9.
- **Not attributed to an upgrade:** no rollout, `rollouts_active` 0 in 58 samples, `during_rollout` null.
- **Failed: `baseline_detection`.** No detection on worker2 in 600 s. The node's `pod_restarts` series (restarts per 5 minutes) went 2, 4, 4, 5, 5, 3, 2, 2, 1, from 11:19 to 11:27, so `pod_restart_rate` stayed around 1 to 2 restarts per minute. Against its 0.5 noise floor that is about 2 to 3σ, below Holt-Winters' `investigate` level (4σ for two windows), and short-lived because of the back-off. Node memory stayed flat at about 625 MB: a 64Mi container does not move `memory_pressure`.
- **Failed: `rules_detection`**, as expected (no OOM or restart rule in v1).
- **Recovery:** the target went back to 8 and verify was healthy (`recover` event 11:29:24).

**token-fault-2 (2026-12-23, after the fix).** T_inject 06:56:14.005Z, T_impact 06:57:08.886Z (OOMKilled), T_detect 06:58:00Z (window end; scored at 06:58:33, not late).

- **Every check passes:** `fault_state` (exit 137, OOMKilled, 6 restarts, CrashLoopBackOff), `incident_opened`, `cause_rule`, `linked_change`, `baseline_detection`, `rules_detection` and `not_attributed_to_upgrade`.
- **Detections:** 7 `rules` detections on worker2, one per window from 06:58 to 07:05 except 07:03, each with `oom_kills_rate` (risk 0.64 to 0.72; at 06:59 also `container_restarts_max`). Holt-Winters raised nothing. None was late: the store was reachable in 58 of 58 samples, through the Service IP (`checks.metrics_store.address.mode` `service`).
- **One incident:** `i_9edba16039b8e693`, type `oom` on `apps/Deployment/s7/s7-mem`, severity `critical`, opened 06:58:48 (154 s after inject, at the first incident evaluation after the first detection was scored). Its triggers are the BackOff Event, the `OOMKilled` and `CrashLoopBackOff` reasons, and the detections `d_80a9a258fc918150` (06:58) and `d_5a75db3c5d6c2e47` (07:04). Likely trigger: the injected ConfigMap change (`c_c1eabc521d10f95f`, kubectl-patch), confidence 0.9. There is no `unknown` incident on the node: the node's OOM detections joined the workload incident.
- **Recovery:** `recover` event 07:08:43.

**token-control-2.** Every check passes. Around 07:23 every agent pod's otelcol sidecar was stopped at the same moment (exit 143), and from 07:29 to 07:30 the agent on worker2 could not reach the API server (requests cancelled, client-side throttling) or its local canary, so its heartbeat lapsed and kubelet restarted it. The cluster was starved by the host, not by the scenario, and the `agent_silent` detections were correct.

**Finding (token-fault-1, fixed 2026-12-23).** KubePulse's runtime detectors cannot see a single crash-looping, OOM-killed container. The signal is per node (`pod_restart_rate`), it is diluted by back-off, and `oom_kills_rate` is not in catalogue v1. The incident engine catches it within 3 minutes and names the right trigger. A workload-level restart or OOM feature, or `oom_kills_rate` from kube-state-metrics once verified, would give the detectors a signal. Reported, not tuned away (the scenario keeps one container).

A fault run must check:

1. `pass` (impact) within 300 s.
2. `fault_state`: an OOMKilled termination.
3. `incident_opened`, `cause_rule` and `linked_change`: an `oom` incident within 420 s, and `cause.change_id` the ConfigMap change.
4. `baseline_detection`: a baseline detection with `pod_restart_rate`, `oom_kills_rate` or `container_restarts_max` on the pod's node.
5. `rules_detection`: the rules detector's OOM rule (`oom_kills_rate > 0`) or restart rule (`container_restarts_max >= 3`) fires (since 2026-12-23).
6. Only one incident for the failure: the workload's, with the node detections among its triggers (no `unknown` incident on the node).
7. `not_attributed_to_upgrade`.
8. Recovery, a clean leak check, and core's and the nodes' memory unaffected.

A control run must check: no impact, `no_oom`, `no_incident`, `not_attributed_to_upgrade`, and a clean leak check.

## Deviations from reality and known gaps

- **The jump is instant:** the allocation goes straight to the new target. A gradual leak is not modelled.
- **Weak node signal for Holt-Winters.** `pod_restart_rate` is a node feature with a noise floor of 0.5 restarts per minute. One container in back-off restarts about once a minute at first, then less, so Holt-Winters stays quiet (as in both fault runs). The rules detector's `oom_kills_rate` and `container_restarts_max` rules carry the detection since 2026-12-23; the restart threshold (3) is UNVERIFIED.
- **Not reportable yet.** The runs reuse `kubepulse-default` (`--reuse-cluster`). The 3 + 3 runs on fresh clusters are not done.

## Offline checks (2026-12-22)

- `run.sh --check` passes, and shellcheck 0.10.0 (`-x -s bash -S warning`) is clean.
- The allocator script ran in a throwaway container of the pinned busybox image with a 64 MiB memory limit (`docker run --memory 64m`). It held 8 MiB (about 12 MiB used), moved to 12 MiB (about 16 MiB used), and at 256 MiB the OOM killer ended it: exit 137, `OOMKilled=true`. The container was removed afterwards.

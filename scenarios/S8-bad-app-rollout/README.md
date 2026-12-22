# S8: bad application rollout (attribution)

Spec: `docs/specs/scenarios.md` (S8). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`. Phase 2 (runtime attribution, E2; incident checks).

## What it reproduces

Deployment `s8/s8-web` (3 replicas, healthy v1, busybox httpd) is updated to v2. v2's readiness probe points at port 8081, where nothing listens. The new pods run but never become ready, and the rolling update stalls at 2 of 3 available (maxUnavailable 1).

This is the attribution test. KubePulse should:

- report the stall;
- link it to the **application** rollout, the Deployment change, in the incident and the timeline;
- attribute nothing to a cluster upgrade: no RolloutMonitor recommendation, no detection tied to a rollout.

In v1 no runtime detector scores workloads (data-formats §5: node and cluster entities), so the KubePulse signal is the `probe_failure` incident on `apps/Deployment/s8/s8-web`. Its likely trigger should be the v2 change, because probes and ports are in the `probe_failure` row's change kinds.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh`; checks KubePulse and that no rollout is watched. It waits until no incident is open on the entity, and until 2 x resolveAfterMinutes + 60 s have passed since the last S8 fault on this cluster, so the incident opens new instead of re-opening. Then it recreates namespace `s8` (Service, Deployment v1) and waits for verify healthy |
| `inject.sh` | `kubectl apply` of the v2 Deployment (rendered from `manifests/s8-deployment.yaml.tmpl` by `lib-s8.sh`) |
| `control.sh` | `kubectl apply` of v1.1: the same object and call, probe on the right port |
| `verify.sh` | Deployment and ReplicaSet status: impacted when available < desired and the newest ReplicaSet is at least 120 s old |
| `collect.sh DIR` | The workload, Events, rollout history, RolloutMonitors and core metrics. Before the action it starts the runtime watcher; after the window it runs `kpruntime.py check --scenario S8` |
| `recover.sh` | Fault runs: `kubectl rollout undo` (the operator's fix), then waits for verify healthy (`recover` event) |
| `cleanup.sh` | Deletes namespace `s8` |

## How to run

```bash
bash scenarios/run.sh scenarios/S8-bad-app-rollout --check
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S8-bad-app-rollout --reuse-cluster --run-id token-control-1 --control
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S8-bad-app-rollout --reuse-cluster --run-id token-fault-1
grep -rqF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/scenarios/S8-bad-app-rollout/token-fault-1 && echo LEAK || echo clean
```

Run the control first: a control right after a fault waits out the re-open gap (about 21 minutes).

## How detection is observed

- The runtime watcher records new incidents (the `probe_failure` incident on the entity is `expected`), all new runtime detections, any watched rollout and its recommendation, and core's metrics.
- **T_detect** is the incident's `opened_at`. **Lead time** = T_impact − T_detect. T_impact comes 120 s after the rollout starts by construction, and the incident needs `openAfterSeconds` (120 s) of signal, so the lead time is near zero or negative.

## Runs

Both runs on `kubepulse-default` (recreated 2026-12-22, KubePulse from the working tree at HEAD `0066e3a` plus the uncommitted S4–S8 files), with `--reuse-cluster`, so they are **not reportable**. Both had `KUBEPULSE_DASHBOARD_TOKEN` set from the user's token file, and each run directory was grepped for the token's first 8 characters afterwards: clean.

| Run directory | Mode | `pass` (impact) | `ground_truth` | T_detect − T_inject | Lead time | Notes |
|---|---|---|---|---|---|---|
| `results/scenarios/S8-bad-app-rollout/token-control-1` | control | true (no impact) | **pass** | none | none | Rollout completed (3/3). No incident on the entity. 0 rollouts Watching, `rollouts_active` 0 in 37 samples, no tied detection. Unrelated in the window: a `network` incident on `cluster` and an `unknown` one on worker2, left over from the cluster's restart a few minutes earlier. Metrics-store ping ok in 32/37 samples |
| `results/scenarios/S8-bad-app-rollout/token-fault-1` | fault | true (125 s) | **pass** | 125.8 s (incident `opened_at`) | −0.8 s | See below |

**token-fault-1.** T_inject 2026-12-22T04:58:52.240Z, T_impact 05:00:57.233Z, T_detect 05:00:58Z.

- **Incident:** `i_875ce2c9f4609fd5`, type `probe_failure` on `apps/Deployment/s8/s8-web`, severity `medium` (2 of 3 available), 2 affected pods.
- **Cause:** rule `probe_failure` at confidence 0.6, the higher value used when a trigger change is linked. `cause.change_id` is `c_b639119a4054a54f`, the v2 apply (`kubectl-client-side-apply`, actor `user`). Its fields are the version label, `env[APP_VERSION]` and `readinessProbe.httpGet.port`.
- **Likely cause text:** "Probe failing: Readiness probe failed: Get "http://10.244.1.12:8081/index.html": dial tcp ...: connection refused. Likely trigger: change c_b639119a4054a54f ... (env web: ~APP_VERSION; readinessProbe web changed)".
- **Timeline:** the incident's own timeline holds the change, and `GET /timeline` shows the incident and the change, with no rollout step.
- **Attribution:** no runtime detection at all in the 420 s window. No rollout Watching, `rollouts_active` 0 in 40 samples, `during_rollout` null.
- **Recovery:** `rollout undo` made verify healthy 12 s later (`recover` event).

A fault run must check:

1. `pass` (impact) within 300 s.
2. `fault_state`: available < desired, and Unhealthy readiness Events.
3. `incident_opened`, `cause_rule` and `linked_change`: a `probe_failure` incident within 360 s, rule `probe_failure`, and `cause.change_id` the v2 change.
4. `timeline_links_app_rollout`: the incident's timeline holds the change; `GET /timeline` shows the incident and the change, and no rollout step.
5. `not_attributed_to_upgrade`: no Watching rollout, no recommendation, every detection in the window untied, and `during_rollout` null.
6. Informational: node detections in the window (none expected).
7. Recovery and a clean leak check.

A control run must check: no impact, the rollout completes, `no_incident`, `not_attributed_to_upgrade`, and a clean leak check.

## Deviations from reality and known gaps

- **maxUnavailable 1** instead of the default 25% (0 of 3). The spec's verify ("available below desired") needs it; with the default, the stalled rollout keeps 3 available.
- **"A detection exists"** is met by the incident, not by a runtime detector: no detector scores workloads in v1.
- **The stronger attribution test is not built:** the same bad rollout during a cluster upgrade, with a rollout context to stay out of.
- **Not reportable yet.** The runs reuse `kubepulse-default` (`--reuse-cluster`). The 3 + 3 runs on fresh clusters are not done.

# S4: CNI MTU mismatch on the upgraded node (cohort mode)

Spec: `docs/specs/scenarios.md` (S4). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`. Phase 2 (runtime detectors, RQ2).

## What it reproduces

During a node-by-node upgrade, the node that has been upgraded comes back with a pod network whose MTU does not fit the path. Packets above 1200 bytes that enter its pods from other nodes disappear without an ICMP "fragmentation needed": the PMTUD black hole of RFC 2923. Small requests work; large transfers into that node hang. This models a new node image with a different MTU during a node-pool upgrade.

KubePulse should catch it in **cohort mode**:

- The upgraded node's `probe_large_payload_success` falls while the pending nodes' stays.
- Cohort mode (`did`) names that node, tied to the rollout.
- The rollout's recommendation rises on cohort-mode evidence alone.

| Part | Real or fault-equivalent | How |
|---|---|---|
| The rollout | real (a patch upgrade of one kubelet) | `setup.sh` creates RolloutMonitor `s4-<run id>`, then on `<cluster>-worker2`: `kubectl cordon`, the pinned v1.31.4 kubelet binary swapped in and the kubelet restarted, `kubectl uncordon`. Each step is emitted as `step_start`/`step_end`. Core builds the context from the kubelet versions it watches: upgraded `[worker2]`, pending `[control-plane, worker]` |
| The MTU mismatch | fault-equivalent | `inject.sh` adds iptables raw-table rules on worker2 that drop packets longer than 1200 bytes entering the probe pods there (the KubePulse canary and `s4-probe`) from the other nodes. Traffic leaving the node is untouched. The equivalence argument and its sources (RFC 2923, Calico's MTU page, the iptables `length` match) are in `scenario.yaml` |

The fault comes after a settle wait of (stepHorizonWindows + 1) x windowSeconds after the uncordon: 16 minutes at the defaults. After that, baseline-mode detections on worker2 are no longer tied to its upgrade step (data-formats §5, "Attribution"), so only cohort mode can raise the recommendation. That makes "cohort mode, not baseline, carried it" testable.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh`; checks KubePulse (installs it on a cluster the run created); undoes an interrupted S4 run; checks no rollout is watched and the metrics store is up; deploys `s4-probe`; downloads and sha256-checks the kubelet (`.cache/kubelet/`); creates the RolloutMonitor; runs the upgrade steps; waits out the settle; checks the cohorts (status counts, and names with the token) and that verify is healthy. Writes `artifacts/s4-setup.json` |
| `inject.sh` | One `docker exec` on worker2 inserting the drop rules (after `kp_node_container_check`: the guard hook does not cover docker) |
| `control.sh` | The same rule on every node's probe pods, **without a target**: it counts the same packets and drops none. This is the spec's "same MTU on every node" |
| `verify.sh` | Every `s4-probe` pod fetches `/small` and `/large` (64 KiB, full body checked) from the pods on the other nodes through `kubectl exec`. The metric is the large-fetch ratio of pairs whose client is on worker2. Impacted below 0.5 while small fetches stay at or above 0.9 |
| `collect.sh DIR` | Nodes, the RolloutMonitor, every node's S4 rule counters, the agents' probe metrics and core metrics. Before the action it starts the runtime watcher (`scenarios/lib/kpruntime.py watch`); after the window it runs `kpruntime.py check --scenario S4`, which writes `<run>/ground-truth.json` |
| `recover.sh` | Fault runs: removes the drop rules, waits for verify healthy (`recover` event), records the rollout |
| `cleanup.sh` | Removes the rules on every node; puts the original kubelet back while the monitor still watches (the version change stays inside that rollout); uncordons; waits one window; deletes the S4 RolloutMonitors (their rollouts end `Aborted`, `MonitorDeleted`) and namespace `s4`. Deletes the cluster instead when the run created it |
| `lib-s4.sh` | Rule, probe-IP and kubelet-restore helpers. They act only through the `kc` and `kp_node_exec` functions their callers pass in |

## How to run

```bash
bash scenarios/run.sh scenarios/S4-cni-mtu-mismatch --check
# On kubepulse-default with KubePulse installed: --reuse-cluster, so the runs are not reportable.
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S4-cni-mtu-mismatch --reuse-cluster --run-id dev-fault-1
KUBEPULSE_DASHBOARD_TOKEN="$(cat ~/.kubepulse/dashboard-token)" bash scenarios/run.sh scenarios/S4-cni-mtu-mismatch --reuse-cluster --run-id dev-control-1 --control
# Leak check, without printing the token:
grep -rqF -- "$(head -c 8 ~/.kubepulse/dashboard-token)" results/scenarios/S4-cni-mtu-mismatch/dev-fault-1 && echo LEAK || echo clean
```

Each run takes about 45 minutes: setup with the 16-minute settle, a 15-minute detection window, then recovery and cleanup with the kubelet restore. Without the token, only core's metrics and `/readyz` are read, and the API-level items are recorded as `skipped`.

## How detection is observed

- The watcher polls every 10 s through its own port-forward. It reads `GET /detections` (from 10 minutes before it started; what the first poll lists is the baseline), `GET /rollouts?phase=Watching` with the recommendation, `GET /incidents`, `/readyz` (detector loop, metrics store) and core's metrics. It appends a `detect` event per new detection and incident, marked `expected` for cohort-mode detections on worker2 with `probe_large_payload_success`.
- **T_detect** is the `ts` (window end) of the first matching cohort detection, or its `evaluated_at` when it is late (scored after the metrics store came back, data-formats §5). **T_impact** is the runner's `impact` event. **Lead time** = T_impact − T_detect: negative when verify saw the impact first, which is expected here because impact is immediate and cohort mode needs several windows.
- `ground-truth.json` adds the rollout's recommendation history after inject and the mode behind every reason.

## Runs

Runs on `kubepulse-default` (recreated 2026-12-22), with `--reuse-cluster`, so they are **not reportable**. `KUBEPULSE_DASHBOARD_TOKEN` was set from the user's token file, and each run directory was grepped for the token's first 8 characters afterwards: clean.

| Run directory | Mode | `pass` (impact) | `ground_truth` | T_detect − T_inject | Lead time | Notes |
|---|---|---|---|---|---|---|
| `results/scenarios/S4-cni-mtu-mismatch/token-control-1` | control | true (no impact) | **pass** | none | none | Rollout `r_4f87708e2087`: upgraded `[worker2]` (v1.31.4), pending `[control-plane, worker]`. Core derived `node_cordon`, `node_drain`, `node_upgrade` and `node_uncordon` on worker2 itself. No cohort detection in 900 s; recommendation `continue` in all 14 windows after the action. The counting rules matched 173 large inbound packets (2.1 MB) and dropped none. Cleanup: v1.31.2 back, no rule, no monitor |
| `results/scenarios/S4-cni-mtu-mismatch/token-fault-1` | fault | true (23 s) | **fail** (scenario precondition, see below) | none | none | Rollout `r_7c501670ac88`. The drop rules dropped 231 packets. `rules` fired on worker2 every window from 10:04 to 10:17 (risk 1.0, `rollout_id` null), but no cohort detection appeared, and the recommendation stayed `continue` (risk 0.0) in all windows |
| `results/scenarios/S4-cni-mtu-mismatch/token-fault-2` | fault | true (22 s) | **pass** | 240.6 s (`did`, cohort) | −218.6 s | The rerun with the reference-history precondition (31 of 30 windows). See below. `result.json` was rebuilt from the run's records, see below |

**token-fault-2.** T_inject 2026-12-22T10:42:59.377Z, T_impact 10:43:21.376Z, T_detect 10:47:00Z.

- **Rollout:** `r_c5705771eca2`, 1.31.2 → 1.31.4, upgraded `[worker2]`, pending `[control-plane, worker]`. The drop rules dropped 234 packets.
- **Cohort mode singled out worker2:** 11 `did` detections on it with `probe_large_payload_success`, the first at window 10:47:00, each at risk 0.8062 and tied to the rollout (`step_id` `s_aae54380d7`, its upgrade step). None named another node.
- **Recommendation:** `continue` at inject; **`pause`** from window 10:48:00 (risk 0.8062, after `raiseWindows` 2), still `pause` at the end. Every reason of all 10 raised windows is a cohort-mode detection: **cohort mode, not baseline, carried it.**
- **Baseline mode stayed untied:** 27 baseline detections on worker2 (`rules` `probe_large_payload_success < 0.5` at risk 1.0, and others), all with `rollout_id` null, because the fault came after `stepHorizonWindows`. No step-mode detection.
- **Incidents in the window** (all with `during_rollout` `r_c5705771eca2`): `network` on `cluster` (10:44:48), `unknown` on worker2 (10:45:03), and `probe_failure` on the agent DaemonSet (10:45:18).
- **Recovery:** the drop rules were removed and verify was healthy again (`recover` event 10:58:52). Cleanup restored v1.31.2, and left no rule, monitor or node state.
- **`result.json` was rebuilt.** The runner logged `could not encode result.json`: it passed the 38.5 KB `ground-truth.json` as a command-line argument, over the Windows limit (32,767 characters). `scenarios/run.sh` now merges the file through stdin (tested with a 45 KB document). This run's `result.json` was rebuilt from its `runner.log` (result line `pass=true impact_observed=true impact_expected=true`), `events.jsonl`, `verify.jsonl` and `ground-truth.json`, and carries a `rebuilt` field saying so.

**Why token-fault-1 missed: too little reference history, a scenario precondition gap.**

- **The store's history started late.** The testbed had been suspended until about 09:38 (kube-controller-manager, kube-scheduler and kube-state-metrics restarted at 09:38:44). The store's `probe_success:large_payload` series starts at 09:39:00 on every node.
- **The rollout started too soon.** setup.sh created the RolloutMonitor at 09:42, and the rollout started at 09:42:10. Its reference period (09:12:10, 09:42:10] therefore held 4 points per node. Cohort mode needs at least 5 (data-formats §5), and no node had them, so it computed no deltas.
- **The fault itself worked.** worker2's feature was 0.00 from 10:04 to 10:18, and `rules` saw it.
- **The fix is in setup, not in the ground truth.** setup.sh had waited for history only on a cluster the run created. It now waits, on every cluster, until each node has at least preWindows − 2 windows of large-payload history (`kpruntime.py history`; `scenario.yaml` precondition). The fault was rerun once as `token-fault-2`.
- **Noise in the window.** Two `probe_failure` incidents (the worker's canary liveness and the agents' readiness, both timeouts) first opened at 09:40:18, after the resume, and re-opened at 10:05:48. They are not caused by worker2's drop rule.

A fault run must check:

1. Setup: the rollout of `s4-<run id>` is `Watching`, with cohorts upgraded `[<cluster>-worker2]` and pending the other two nodes (`artifacts/s4-rollout-before.json`), and the recommendation is `continue` before the action.
2. Steps: `events.jsonl` has `step_start`/`step_end` for `node_cordon`, `node_upgrade` (exit 0) and `node_uncordon` on worker2. The node reports `v1.31.4` (`artifacts/pre/nodes.txt`).
3. `pass` (impact): verify impacted within 180 s, with large fetches into worker2 below 0.5 and small fetches at or above 0.9.
4. `fault_state`: the DROP rules on worker2 have dropped packets (`artifacts/post/s4-rules-<node>.txt`).
5. `cohort_detection`: a `did` (or `isolation-forest`) cohort detection on worker2 with `probe_large_payload_success`, tied to the rollout, within 900 s. Report its T_detect and the lead time.
6. `singles_out_node`: no cohort detection on another node.
7. `recommendation_raised` and `carried_by_cohort`: the action rises to `investigate` or `pause`, and every reason is a cohort-mode detection. Report the highest action, when it rose, and the reason modes.
8. Informational: baseline detections on worker2 (rules `< 0.5`, holt-winters) are reported with `rollout_id` null, and no step-mode detection appears.
9. Recovery: `recover` event after the rules go. Cleanup: kubelet back on v1.31.2, node schedulable, monitor gone, no rule left.
10. Leak check clean.

A control run must check:

1. The same setup items as above.
2. `pass`: no impact.
3. `no_cohort_detection`: no cohort detection in 900 s.
4. `recommendation_continue`: the action stays `continue`.
5. The counting rules show matched packets and drop none.
6. Leak check clean.

## Deviations from reality and known gaps

- **Testbed.** The spec's testbed is `calico-rr` (Calico IPIP, full mesh). The runs use the `default` profile (kindnet), where KubePulse is installed and the laptop holds one cluster. On Calico the rule would match after IPIP decapsulation (`tunl0`, `S4_PROFILE=calico-rr`); that path is untested.
- **The MTU change is emulated at the IP layer**, not by a smaller interface MTU. On kind, veth MTU checks skip GSO packets, so a real veth MTU change loses packets less predictably. The `iptables-extensions` man page describes the length match as the layer-3 payload, so the threshold may be off by the 20-byte IP header. That does not matter here: probe packets are either far below 1200 bytes or full-size segments.
- **Only the probe pods are affected** (the canary and `s4-probe`). In a real mismatch, every pod started with the new MTU is affected, including KubePulse's own VictoriaMetrics if it runs on that worker. The observer is kept intact on purpose; how KubePulse behaves when its own data path is hit is not tested here.
- **In-place upgrade, no drain.** One existing worker gets a newer kubelet; no node is replaced. The drain is skipped because VictoriaMetrics (local-path volume) may run on that worker. The kubelet is 2 patch releases newer than the API server (same minor version). The skew policy states "kubelet must not be newer than kube-apiserver" with per-minor examples, so this is literally outside it. The kubelet swap is the upgrade-replay skill's optional spike and must work on 3 of 3 attempts to be kept.
- **The live service has no explicit step events.** Cohort membership comes only from kubelet versions; replays can mark a node upgraded with an explicit `node_upgrade` event, the service cannot (`service/rollouts.py` passes only stored steps). So "marking nodes upgraded through labels" is not possible, and S4 changes the kubelet.
- **Lasting store record.** Each run leaves an `Aborted` (`MonitorDeleted`) rollout in core's store. A later auto-detected 1.31.2 → 1.31.4 rollout on that cluster is then ignored as its continuation (data-formats §5). S4 runs use their own monitor each time and are not affected.
- **Fault timing.** The fault comes after the settle so that cohort mode is isolated. The variant where the bad MTU arrives with the upgrade, so baseline detections are tied too, is not built.
- **Real-upgrade validation** (a Tier 3 node-pool upgrade) is pending.
- **Not reportable yet.** Reported runs need 3 + 3 runs on fresh clusters. On a fresh cluster, setup installs KubePulse and waits 6 windows for probe history; that path has not run.

## Offline checks (2026-12-21, 2026-12-22)

- `bash scenarios/run.sh scenarios/S4-cni-mtu-mismatch --check` passes, and shellcheck 0.10.0 (`-x -s bash -S warning`) is clean.
- `kpruntime.py selftest` covers the detection filters, the recommendation summary ("carried by"), the iptables counter parsing and the lead time.
- The in-pod probe snippet (`timeout`, `wget -T`, full-body `wc -c`) ran in a throwaway container of the pinned busybox image.
- The kubelet v1.31.4 sha256 values were fetched from dl.k8s.io on 2026-12-21.

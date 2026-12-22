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
- **T_detect** is the `ts` (window end) of the first matching cohort detection. **T_impact** is the runner's `impact` event. **Lead time** = T_impact − T_detect: negative when verify saw the impact first, which is expected here because impact is immediate and cohort mode needs several windows.
- `ground-truth.json` adds the rollout's recommendation history after inject and the mode behind every reason.

## Runs

None yet. The testbed was removed by the user on 2026-12-21 before any S4 run started, and was recreated on 2026-12-22.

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

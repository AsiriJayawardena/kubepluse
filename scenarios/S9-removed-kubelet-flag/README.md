# S9: removed kubelet flag (Tier 2)

> **Fault and control passed on Azure** (`fault-2` on 2026-12-24 and `control-1` on 2026-12-25, fresh VMs, reportable; see "Runs"). The fixes found on the first runs are recorded in `testbed/NOTES.md` ("Tier 2 on Azure").

## What it reproduces

A worker's kubelet runs with `--register-schedulable=true`, added to `KUBELET_KUBEADM_ARGS` in `/var/lib/kubelet/kubeadm-flags.env`. Kubelet 1.33 accepts the flag with a deprecation warning. Kubelet 1.34 removed it (CHANGELOG-1.34, PR #122384). A real kubeadm upgrade from v1.33.13 to v1.34.13 replaces the worker's kubelet, the new kubelet refuses the unknown flag at start, and the node goes NotReady.

- **KB entry:** `k8s-1.34-kubelet-register-schedulable-flag-removed` (`flag_removed`, high, verified at `kb-v1`). Its note asks for the failure mode to be confirmed, and S9 is that confirmation.
- **Ground truth** (`scenario.yaml`): a pre-change finding on `Node/kubepulse-t2-s9-w1`, field `kubelet.flags`, taken from node facts collected over SSH. Impact: the worker is NotReady after its kubelet upgrade.
- **Control:** the same edit of the same file and the same restart, with `--v=2`, which kubelet 1.34 still accepts. Then the same upgrade.

## How to run

You need the Tier 2 prerequisites in `testbed/vm/README.md`:
- a VM provider;
- `kubepulse-t2-*` added to `.claude/sandbox-contexts` (by you, not by an agent);
- on Azure, `az login`, `T2_ALLOW_CIDR`, a pinned image version and a budget.

```bash
bash scenarios/run.sh scenarios/S9-removed-kubelet-flag --check              # offline contract check
T2_PROVIDER=azure bash testbed/vm/azure-preflight.sh --scenario scenarios/S9-removed-kubelet-flag   # read-only, Azure only
T2_PROVIDER=azure bash scenarios/run.sh scenarios/S9-removed-kubelet-flag            # fault
T2_PROVIDER=azure bash scenarios/run.sh scenarios/S9-removed-kubelet-flag --control  # control
```

`scenarios/run.sh` hands the run to `scenarios/run-t2.sh`. Before anything is created, the runner prints the teardown command and writes it to `results/tier2/S9-removed-kubelet-flag/<run-id>/teardown.txt`. It deletes everything at the end unless you pass `--keep-cluster`, and on Azure it confirms the deletion (`teardown.json`).

Order of a run:
1. `setup.sh` runs `testbed/vm/create.sh` and `cluster-init.sh`: a 1.33.13 cluster with 1 control plane and 1 worker, and Calico v3.31.7 (VXLAN on Azure).
2. `inject.sh` or `control.sh` applies the latent change.
3. The runner waits until the cluster is healthy, then takes `snapshot-pre/` with node facts over SSH and runs `kubepulse analyze --target 1.34`.
4. The real upgrade runs (`testbed/vm/upgrade.sh`, with step events). `verify.sh` is polled throughout and for 300 s after the last step.
5. The runner runs `collect.sh`, takes `snapshot-post/`, writes `result.json` and tears down.

Expected cost on Azure: 2 x Standard_B2s for about 1 to 1.5 h a run, so 2 to 3 VM-hours, about 0.15 USD at the prices of 2026-12-24 (the preflight prints them).

## Output

The run directory is `results/tier2/S9-removed-kubelet-flag/<run-id>/`. It holds:
- `manifest.json`: provider, region, size, image URN, versions, `cni_mode` and the teardown command;
- `teardown.txt` and `teardown.json`;
- `events.jsonl`, `verify.jsonl` and `findings.json`;
- `snapshot-pre/` and `snapshot-post/`, with `nodefacts.jsonl`;
- `evidence/<NN>-<step>-<node>-nodes.tsv`, after every step;
- `artifacts/pre/` and `artifacts/post/`. `kubelet-failure.json` there holds the first journal line matching `S9_FAILURE_PATTERN`; the folders also hold `kubelet-journal.txt`, `kubelet-systemd.txt` and `kubeadm-flags-names.txt`;
- `result.json`.

After the first run, copy the real kubelet log line into `scenario.yaml` (`fault.real_upgrade_validation`) and set its status.

## Known gaps

- One worker only. In a real cluster every node with the flag would fail in turn as the rollout reached it.
- The flag is written by a script. In a real cluster it would come from config management or kubeadm `extraArgs`.
- `kubeadm upgrade node` 1.34 rewrites `kubeadm-flags.env` once, to move `--container-runtime-endpoint` into the instance config, and keeps the other flags (`postupgrade.go` at v1.34.13). If it dropped the flag, the fault would not reproduce. `kubeadm-flags-names.txt` and the snapshot-post node facts show what happened.
- Node facts come over SSH (`testbed/vm/nodefacts.sh`), not from the KubePulse agent, which is not installed on the VMs.
- `T2_NAME` is fixed to `s9`, because the expected finding names the node.

## Runs

All on Azure `southindia`: 2 × `Standard_D2als_v6` (2 vCPU, 4 GiB, NVMe disk controller), image `Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:22.04.202612120`, Calico v3.31.7 in VXLAN mode. Each run deleted its resource group at the end; teardown was confirmed every time, and no `kubepulse-t2-*` group was left. The three runs together used about 1.5 VM-hours, roughly 0.20 USD.

| Run | Mode | Fresh | Pre-change | Impact | Notes |
|---|---|---|---|---|---|
| `results/tier2/S9-removed-kubelet-flag/first-fault` | fault | yes | not run | none | `setup_failed`: `az consumption budget create` (preview) was rejected on this Pay-As-You-Go subscription. The script stopped **before any VM was created**, and the empty group was deleted. Fixed: the budget now uses the Budgets REST API with alerts to the Owner role |
| `results/tier2/S9-removed-kubelet-flag/fault-1` | fault | yes | **matched** (`k8s-1.34-kubelet-register-schedulable-flag-removed` on `Node/kubepulse-t2-s9-w1`) | none | `upgrade_failed`: the control plane upgraded to v1.34.13, then `kubectl uncordon` hit the API server while it restarted ("connection forcibly closed"). The worker was never upgraded. Fixed in `testbed/vm/upgrade.sh` (`api_ready` after control-plane restarts, `kc_retry` for drain and uncordon). Not reportable |
| `results/tier2/S9-removed-kubelet-flag/fault-2` | fault | yes | **matched** (same finding) | **yes**, 360 s after the upgrade started | **pass, reportable** |
| `results/tier2/S9-removed-kubelet-flag/control-1` | control | yes | **clean**: 2 findings, none high (`k8s-1.34-kubelet-cgroup-driver-config-deprecated`, low, on both nodes) | none | **pass, reportable** (2026-12-25). The same upgrade with `--v=2` instead of the removed flag: no false alarm, and both nodes upgraded to v1.34.13 and stayed Ready |

**fault-2, 2026-12-24.** Setup (VMs, kubeadm v1.33.13, Calico) took 15:13–15:20 UTC. The flag was set on the worker, and the pre-change snapshot and analysis came next.

- **Pre-change analysis:** 3 findings, including the expected `k8s-1.34-kubelet-register-schedulable-flag-removed` on `Node/kubepulse-t2-s9-w1` (from node facts collected over SSH).
- **On v1.33.13:** the kubelet only warned: `Flag --register-schedulable has been deprecated, will be removed in a future version`.
- **The real upgrade** (official kubeadm flow, 15:21–15:26): `cp_upgrade`, then drain, kubelet upgrade and uncordon of the control plane, then the same for the worker.
- **After the worker's kubelet restart:** `kubelet[7870]: E1224 15:26:02 ... "command failed" err="failed to parse kubelet flag: unknown flag: --register-schedulable"`. kubeadm v1.34.13 kept the flag in `kubeadm-flags.env`. The kubelet restarted in a loop, and the worker went NotReady. Verify reported impact at 15:27:05, 360 s after the upgrade started.
- **The predicted log line matched the real one.** `scenario.yaml` `fault.real_upgrade_validation` is `validated`.

# S10: clean upgrade, the false-positive control (Tier 2)

> **Ran on Azure, 2026-12-25** (see "Runs"): a clean real upgrade with no impact; the pre-change analysis raised one critical false positive per node. Originally built offline on 2026-12-24. Everything here was checked offline only (`bash scenarios/run.sh scenarios/S10-clean-upgrade --check`, `bash testbed/tests/run.sh` with fake `az`, `ssh`, `scp` and `kubectl`). Expect to fix things on the first run, and record every fix in `testbed/NOTES.md`.

## What it reproduces

A real kubeadm upgrade from v1.34.13 to v1.35.12 with nothing wrong in it. The cluster has 1 control plane and 2 workers, Calico v3.31.7, and standard workloads:
- `s10-web`: a Deployment with 3 replicas, a Service, and a PDB with `maxUnavailable: 1`;
- the S1 probe DaemonSet on every node.

Nothing should break. The analyzer should raise no high-or-above finding that the upgrade does not bear out. S10 feeds the false-positive rate of E1.

- **Ground truth** (`scenario.yaml`): no expected findings, and no high-or-above finding. Both modes are checked like a control run (`PRECHANGE_MATCH=control`). There should be no impact during the upgrade or in the 300 s after it.
- **Runtime part: not run.** The "no pause recommendation" half needs KubePulse on the VMs. Moving the core image (about 1 GB) and the agent images to cloud VMs needs its own plan. The ground truth records it as `status: not_run` with the reason.
- **Fault and control are the same experiment.** `inject.sh` and `control.sh` are documented no-ops.

## How to run

The prerequisites are in `testbed/vm/README.md`.

```bash
bash scenarios/run.sh scenarios/S10-clean-upgrade --check
T2_PROVIDER=azure bash testbed/vm/azure-preflight.sh --scenario scenarios/S10-clean-upgrade   # read-only
T2_PROVIDER=azure bash scenarios/run.sh scenarios/S10-clean-upgrade --control
```

Expected cost on Azure: 3 x Standard_B2s for about 1.5 h a run, so about 4.5 VM-hours, or about 0.30 USD at the prices of 2026-12-24.

## Output

The run directory is `results/tier2/S10-clean-upgrade/<run-id>/`. It has the same layout as S9. `artifacts/post/kubeadm-flags-names-<vm>.txt` shows whether kubeadm 1.35 removed `--pod-infra-container-image` from each node's flags file.

## Expected analyzer behaviour (a prediction, not ground truth)

kubeadm 1.34 writes `--pod-infra-container-image` into every node's `kubeadm-flags.env` (`flags.go` at v1.34.13). The analyzer is therefore expected to raise `k8s-1.35-kubelet-pod-infra-container-image-flag-removed` (critical) on all three nodes. kubeadm 1.35 "will attempt to remove the flag" during upgrade (CHANGELOG-1.35, PR #133778), so on this flow nothing should break.

If both happen, the run records `unexpected_high`. Report it as a false positive for E1, and leave the decision to the author: should the KB entry model kubeadm's cleanup? It is deliberately not listed in `control.expected_findings`.

## Known gaps

- **Not run yet.**
- The runtime part (KubePulse on the VMs) is not run; see above.
- On Azure, Calico runs VXLAN without BGP, not the BGP mesh in the spec, because Azure does not carry IP-in-IP. Multipass runs the BGP + IPIP mesh. The manifest records `cni_mode`.
- The workloads are small: one web Deployment and a probe DaemonSet. There are no StatefulSets, volumes, webhooks or ingress.
- `T2_NAME` is fixed to `s10`.

## Runs

All on Azure `southindia`, `Standard_D2als_v6` VMs (NVMe), image `22.04.202612120`, Calico v3.31.7 (VXLAN), 2026-12-25. Each run deleted its resource group at the end (teardown confirmed). 1 control plane and 2 workers.

| Run | Mode | Fresh | Pre-change | Impact | Notes |
|---|---|---|---|---|---|
| `results/tier2/S10-clean-upgrade/control-1` | control | yes | `unexpected_high`: `k8s-1.35-kubelet-pod-infra-container-image-flag-removed` (critical) on all 3 nodes | none | **pass, reportable** for impact: all nodes upgraded to v1.35.12 and stayed Ready. The 3 critical findings were **false positives**: kubeadm removed the flag during the upgrade (below). The post-upgrade observation took 2 h 44 min instead of 5 min because the host laptop slept during the run (one verify call spanned 07:20 to 10:00 UTC); the VMs kept running, about 0.95 USD extra |

**The false positive.** The pre-change analysis flagged `--pod-infra-container-image` (removed from the kubelet in 1.35) as critical on every node. The node facts show the flag on all 3 nodes before the upgrade (kubeadm 1.34 writes it into `kubeadm-flags.env`) and on none after it. kubeadm 1.35 removed it during `kubeadm upgrade`, as CHANGELOG-1.35 says (PR #133778), and every kubelet 1.35 started.

**Fixed in `kb-v1.1` (2026-12-26).** The critical entry now covers only flags set outside kubeadm's own assignment, or of unknown source. A flag that is only in kubeadm's assignment gives a low finding (`k8s-1.35-kubelet-pod-infra-container-image-flag-kubeadm-cleanup`), which `kb-v1.2` raises to medium: a kubelet replaced before `kubeadm upgrade` has run on the node does not start. This run was recorded at `kb-v1`, and E1 scores it at `kb-v1`. Its snapshots predate `kubelet.flag_files`, so analysing them with `kb-v1.1` still gives the critical finding, with the source `unknown`; a new run is needed to show the fix on a real upgrade.

- The entry is right for clusters whose kubelet flags are not managed by kubeadm, and wrong for kubeadm-managed ones.
- **The KB is frozen at `kb-v1`.** Changing the entry (for example, skipping it, or lowering its severity, when the flag comes from `kubeadm-flags.env` and kubeadm will clean it) needs a new KB version. That is the author's decision.
- For E1 this is a measured precision problem, reported, not tuned away.

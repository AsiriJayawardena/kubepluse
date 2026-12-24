# S10: clean upgrade, the false-positive control (Tier 2)

> **Built, never run** (2026-12-24). Everything here was checked offline only (`bash scenarios/run.sh scenarios/S10-clean-upgrade --check`, `bash testbed/tests/run.sh` with fake `az`, `ssh`, `scp` and `kubectl`). Expect to fix things on the first run, and record every fix in `testbed/NOTES.md`.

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

| Run | Mode | Fresh | Pre-change | Impact | Notes |
|---|---|---|---|---|---|
| none yet | | | | | |

# S13: cgroup v1 before 1.35 (Tier 2)

> **Ran on Azure, 2026-12-25** (see "Runs"): the pre-change finding matched; the fault's real upgrade was blocked earlier than expected, by kubeadm's preflight. Originally built offline on 2026-12-24. Everything here was checked offline only (`bash scenarios/run.sh scenarios/S13-cgroup-v1 --check`, `bash testbed/tests/run.sh` with fake `az`, `ssh`, `scp` and `kubectl`). Expect to fix things on the first run, and record every fix in `testbed/NOTES.md`.

## What it reproduces

A worker is rebooted with `systemd.unified_cgroup_hierarchy=0`, so systemd mounts the legacy (v1) cgroup hierarchy. Kubelet 1.34 still starts there. Kubernetes 1.35 sets `failCgroupV1` to true by default, so after a real kubeadm upgrade from v1.34.13 to v1.35.12 the worker's kubelet should not start and the node should go NotReady.

- **KB entry:** `k8s-1.35-cgroup-v1-unsupported` (`node_requirement`, critical, verified at `kb-v1`).
- **Ground truth** (`scenario.yaml`): a pre-change finding on `Node/kubepulse-t2-s13-w1`, field `cgroup.version`, from node facts over SSH. The node facts read `/sys/fs/cgroup` as `tmpfs`, which means v1. Impact: the worker is NotReady after its kubelet upgrade.
- **Control:** the same GRUB drop-in, `update-grub`, reboot and wait, with `systemd.unified_cgroup_hierarchy=1` (cgroup v2, Ubuntu 22.04's default). Then the same upgrade.

## The GRUB edit (Ubuntu 22.04, systemd 249)

`inject.sh` (in `lib-s13.sh`) writes `/etc/default/grub.d/99-kubepulse-cgroup.cfg`:

```
# kubepulse S13 (scenarios/S13-cgroup-v1): cgroup hierarchy from the next boot on
GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX systemd.unified_cgroup_hierarchy=0"
```

It then:
1. runs `update-grub`, and checks that the parameter is in `/boot/grub/grub.cfg`;
2. reboots with `systemd-run --on-active=3 /bin/systemctl reboot`;
3. waits for a new boot id, and checks that `/sys/fs/cgroup` is `tmpfs`.

`grub-mkconfig` sources `/etc/default/grub.d/*.cfg` after `/etc/default/grub`, so the drop-in appends to whatever the image sets.

The Ubuntu jammy man page for systemd 249 says the parameter falls back "to hybrid or full legacy cgroup hierarchy". Without `systemd.legacy_systemd_cgroup_controller` the result is the hybrid layout, with a v2 tree for systemd at `/sys/fs/cgroup/unified`. `artifacts/pre/cgroup-mode.json` records which layout booted. The kubelet decides by `/sys/fs/cgroup`'s file-system type, so both layouts count as v1.

## How to run

The prerequisites are in `testbed/vm/README.md`.

```bash
bash scenarios/run.sh scenarios/S13-cgroup-v1 --check
T2_PROVIDER=azure bash testbed/vm/azure-preflight.sh --scenario scenarios/S13-cgroup-v1   # read-only
T2_PROVIDER=azure bash scenarios/run.sh scenarios/S13-cgroup-v1              # fault
T2_PROVIDER=azure bash scenarios/run.sh scenarios/S13-cgroup-v1 --control    # control
# Variant: skip kubeadm's own cgroup v1 preflight on the worker, so the kubelet 1.35 itself meets cgroup v1
T2_PROVIDER=azure S13_IGNORE_PREFLIGHT=1 bash scenarios/run.sh scenarios/S13-cgroup-v1 --run-id fault-ignorepreflight-1
```

`S13_IGNORE_PREFLIGHT=1` passes `--ignore-preflight-errors=SystemVerification` to the worker's `kubeadm upgrade node` (through `T2_KUBEADM_UPGRADE_NODE_ARGS`, `testbed/vm/README.md`). The manifest records it as `kubeadm_upgrade_node_args`. Runs without it keep kubeadm's check, as a real operator would meet it.

Expected cost on Azure: 2 x Standard_B2s for about 1.5 h a run, about 3 VM-hours, or about 0.20 USD at the prices of 2026-12-24.

## Output

The run directory is `results/tier2/S13-cgroup-v1/<run-id>/`, laid out as in S9. In addition, `artifacts/pre|post/` holds:
- `cgroup-mode.json`;
- `grub-dropin.txt`;
- `kubelet-config-failcgroupv1.txt`, which shows whether kubeadm 1.35 wrote `failCgroupV1` into the worker's kubelet config.

After the first run, copy the real kubelet log line and the `kubeadm upgrade node` preflight output (`logs/steps.log`) into `scenario.yaml` (`fault.real_upgrade_validation`).

## Known gaps

- **Not run yet.** The kubelet's refusal line is unknown: the check was not found in the v1.35.12 sources read on 2026-12-24, so `S13_FAILURE_PATTERN` is broad.
- **`kubeadm upgrade node` preflight.** CHANGELOG-1.35 says SystemVerification "throws an error if cgroups v1 is detected and the detected `kubelet` version is `v1.35` or newer", and warns for older kubelets. The recipe upgrades kubeadm and runs `kubeadm upgrade node` before it replaces the kubelet, so a warning is expected. If kubeadm stops the step instead, the upgrade step fails and the run says so. Either outcome is evidence, but it is a different failure from "the kubelet does not start".
- **Two flags could fail the kubelet.** As in S10, `--pod-infra-container-image` is in the flags file from kubeadm 1.34, and kubeadm 1.35 should remove it during upgrade. If it did not, kubelet 1.35 would fail on the flag too, in both modes. `kubelet-failure.json` and the control run tell the two causes apart.
- **The Azure image's GRUB setup is unverified.** It is assumed that `update-grub` writes `/boot/grub/grub.cfg` and that a gen2 (UEFI) VM boots it.
- `inject.sh` and `control.sh` wait for the reboot, unlike Tier 1 inject scripts.
- `T2_NAME` is fixed to `s13`.

## Runs

All on Azure `southindia`, `Standard_D2als_v6` VMs (NVMe), image `22.04.202612120`, Calico v3.31.7 (VXLAN), 2026-12-25. Each run deleted its resource group at the end (teardown confirmed).

| Run | Mode | Fresh | Pre-change | Impact | Notes |
|---|---|---|---|---|---|
| `results/tier2/S13-cgroup-v1/fault-1` | fault | yes | **matched**: `k8s-1.35-cgroup-v1-unsupported` (critical) on `Node/kubepulse-t2-s13-w1`; also the `pod-infra-container-image` false positive on both nodes (see below) | none (by the impact check) | **not passed**: `upgrade_failed`. The control plane upgraded to v1.35.12. On the cgroup v1 worker, kubeadm v1.35.12's `upgrade node` preflight stopped the upgrade (quoted below), so the node stayed on v1.34.13, Ready, and the impact check (kubelet 1.35 failing) never fired |
| `results/tier2/S13-cgroup-v1/control-1` | control | yes | `unexpected_high`: `k8s-1.35-kubelet-pod-infra-container-image-flag-removed` (critical) on both nodes; no cgroup finding | none | **pass, reportable** for impact: both nodes upgraded to v1.35.12 on cgroup v2. The two critical findings were false positives (below) |

**What the real upgrade showed (fault-1).** The prediction was right, but the failure came earlier than the ground truth expected. kubeadm itself refused to upgrade the cgroup v1 node, before kubelet 1.35 was installed:

```
[ERROR SystemVerification]: cgroups v1 support is deprecated and will be removed in a future release. Please migrate to cgroups v2. To explicitly enable cgroups v1 support for kubelet v1.35 or newer, you must set the kubelet configuration option 'FailCgroupV1' ...
[preflight] Some fatal errors occurred
```

The offline note ("the kubeadm 1.35 SystemVerification preflight errors on cgroup v1 only when the detected kubelet is 1.35 or newer, and warns otherwise", from CHANGELOG-1.35) did not match `upgrade node` here: the worker still ran kubelet v1.34.13 when the preflight failed.

- **Ground truth not changed.** `scenario.yaml` expects "kubelet 1.35 does not start by default"; what happened is "kubeadm refuses the node upgrade". Whether that counts as validating the entry, and whether to add a variant run with `--ignore-preflight-errors=SystemVerification` to reach the kubelet, is the author's decision. `fault.real_upgrade_validation.status` stays `pending`, with the observation recorded.
- **False positive in both runs:** see S10's README. kubeadm v1.35 removed `--pod-infra-container-image` from every node's `kubeadm-flags.env` during the upgrade (node facts before and after), so the critical finding does not apply to kubeadm-managed clusters.

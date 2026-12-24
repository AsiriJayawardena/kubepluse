# S13: cgroup v1 before 1.35 (Tier 2)

> **Built, never run** (2026-12-24). Everything here was checked offline only (`bash scenarios/run.sh scenarios/S13-cgroup-v1 --check`, `bash testbed/tests/run.sh` with fake `az`, `ssh`, `scp` and `kubectl`). Expect to fix things on the first run, and record every fix in `testbed/NOTES.md`.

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
```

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

| Run | Mode | Fresh | Pre-change | Impact | Notes |
|---|---|---|---|---|---|
| none yet | | | | | |

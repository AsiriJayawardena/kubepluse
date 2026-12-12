# Tier 2: kubeadm on Multipass VMs

> **UNTESTED.** These scripts were written in Phase 0 (2026-12-12) on a machine without a VM host, and none of them has run. Expect to fix things on the first run, and record every fix in `testbed/NOTES.md`.

## Teardown (read this first)

```bash
bash testbed/vm/down.sh                  # deletes and purges kubepulse-t2-s1-cp, -w1, -w2 and the private kubeconfig
T2_NAME=<name> bash testbed/vm/down.sh   # if you created them with another T2_NAME
multipass list                           # confirm nothing named kubepulse-t2-* is left
```

`down.sh` only deletes VMs named `kubepulse-t2-*` and never talks to the Kubernetes API, so it works even when the other scripts refuse to run.

## Purpose

This recipe runs one real kubeadm upgrade, **1.23.17 → 1.24.17**, with the same Calico configuration as S1. It validates S1's fault-equivalent injection (ADR-0003; `scenarios/S1-reddit-rr/scenario.yaml`, `fault.real_upgrade_validation`). After every upgrade step it records:

- node labels and taints
- BIRD routes per VM (`ip route show proto bird | wc -l`)
- the S1 cross-node probe ratio

The expected result is that the `node-role.kubernetes.io/master` label disappears during `kubeadm upgrade apply`, the BIRD routes drop to 0, and the probe reports impact.

The same VMs and scripts are the starting point for S9, S10 (clean upgrade), S12 validation and S13.

## Before you start

1. **Allow the context (you, not an agent).** The VM cluster's kubectl context is `kubepulse-t2-<T2_NAME>` (default `kubepulse-t2-s1`). It does not match the default sandbox pattern `kind-kubepulse-*`, so `create.sh`, `cluster-init.sh` and `upgrade.sh` refuse to run until you allow it. Either add the line `kubepulse-t2-*` to `.claude/sandbox-contexts` (only the user edits that file), or export `KUBEPULSE_SANDBOX_CONTEXTS='kubepulse-t2-*'` in your own shell.
2. **Resources.** Install Multipass. You need about 8 GiB of RAM for the VMs: 1 control plane (2 vCPU, 4 GiB) and 2 workers (2 vCPU, 2 GiB), each with a 20 GiB disk. Settings are in `vm.env`.
3. **Architecture.** The node tooling is pinned for **amd64** only. `node-prep.sh` refuses arm64 VMs (Apple silicon) until arm64 checksums are added to `vm.env`.
4. **Pod CIDR.** On macOS, Multipass VMs use `192.168.64.0/24`, which overlaps the S1 pod CIDR `192.168.0.0/16`. Run with `T2_POD_CIDR=10.244.0.0/16` there. On Windows (Hyper-V Default Switch, usually `172.x`) and Linux the default should be fine. This advice is unverified.

## Run

```bash
bash testbed/vm/create.sh         # 3 VMs; containerd, crictl, CNI plugins, kubelet unit; Kubernetes v1.23.17 binaries
bash testbed/vm/cluster-init.sh   # kubeadm init/join, Calico v3.25.2 (BGP + IPIP), S1 precondition, wait for healthy probes
bash testbed/vm/upgrade.sh        # kubeadm upgrade to v1.24.17 with step events and evidence
bash testbed/vm/down.sh           # teardown
```

## What each script does

| Script | Runs where | What it does |
|---|---|---|
| `vm.env` | sourced | Names, sizes, versions and pins: Kubernetes `v1.23.17` → `v1.24.17`, Calico `v3.25.2`, crictl `v1.23.0`, CNI plugins `v1.1.1`, kubernetes/release templates `v0.16.2` |
| `lib-vm.sh` | sourced | `load_vm_env`, `vm_sh`, `vm_prep`, `t2_kc` (kubectl with the private kubeconfig, pinned context, sandbox check), `t2_calicoctl`, `t2_bird_routes` |
| `create.sh` | host | `multipass launch`, copies `node-prep.sh` in, runs `base` and `binaries v1.23.17 kubeadm kubelet kubectl` |
| `node-prep.sh` | inside each VM, as root | **base:** `apt install containerd conntrack socat ebtables ethtool`, `overlay` and `br_netfilter`, sysctls, swap off, containerd `SystemdCgroup = true`, crictl, CNI plugins, the kubelet unit and the kubeadm drop-in from `kubernetes/release` (`cmd/krel/templates/latest/...`, with `/usr/bin` rewritten to `/usr/local/bin`, as on the kubeadm install page). **binaries:** kubeadm, kubelet and kubectl from `https://dl.k8s.io/release/<v>/bin/linux/<arch>/`, each checked against its published `.sha256` |
| `cluster-init.sh` | host | `kubeadm init --kubernetes-version v1.23.17 --pod-network-cidr …`, `kubeadm join` for the workers, the admin kubeconfig copied to `.cache/vm/<prefix>/kubeconfig` (mode 600, context renamed, never printed), tigera-operator and the S1 Installation (`testbed/assets/calico/installation-bgp-ipip.yaml`), then the S1 precondition from `scenarios/S1-reddit-rr/manifests/` |
| `upgrade.sh` | host | The official kubeadm flow, with `step_start` and `step_end` events around every step (below) |
| `down.sh` | host | Teardown |

Upgrade steps, in order. The step kinds come from `docs/specs/data-formats.md` §5.

| # | Step kind | Node | Actions |
|---|---|---|---|
| 1 | `cp_upgrade` | control plane | kubeadm `v1.24.17` binary; `kubeadm upgrade plan` (saved to `kubeadm-upgrade-plan.txt`); `kubeadm upgrade apply -y v1.24.17` |
| 2 | `node_drain` | control plane | `kubectl drain --ignore-daemonsets --delete-emptydir-data --timeout=300s` |
| 3 | `node_upgrade` | control plane | kubelet and kubectl `v1.24.17`; `systemctl daemon-reload && systemctl restart kubelet` |
| 4 | `node_uncordon` | control plane | `kubectl uncordon` |
| 5–7 | `node_drain`, `node_upgrade`, `node_uncordon` | each worker | drain; kubeadm `v1.24.17` and `kubeadm upgrade node`; kubelet and kubectl, then restart; uncordon |

## Output

`results/tier2/S1-reddit-rr/<run-id>/` contains:

- `manifest.json`
- `events.jsonl`: `step_start` and `step_end`, plus `impact` or `no_impact`
- `verify.jsonl`: one probe line after every step
- `evidence/<NN>-<step>-<node>.json` and `evidence/<NN>-<step>-<node>-nodes.tsv`
- `kubeadm-upgrade-plan.txt`
- `snapshot-pre/` and `snapshot-post/`: through `testbed/snapshot.py`; node facts over SSH are not collected yet

Copy the result into `scenarios/S1-reddit-rr/scenario.yaml`: set `fault.real_upgrade_validation.status` to `validated` or `failed` and add the run directory.

## Known gaps and unverified points

- None of these scripts has run (see the top of this file).
- `apt install containerd` takes whatever Ubuntu 22.04 ships on the day. It is not pinned; the version is recorded only in `snapshot-pre` node info.
- kubelet 1.23 on Ubuntu 22.04 runs on cgroup v2 with the systemd driver. This should work, but it is unverified here.
- Draining while S1's pod network is broken may be slow. Pods that need the network may not become Ready on other nodes. The drain timeout is 300 s, and a failed step stops the run (then tear down).
- The S1 probe in Tier 2 uses the same code as Tier 1 (`scenarios/S1-reddit-rr/lib-probe.sh`), but through `t2_kc`.

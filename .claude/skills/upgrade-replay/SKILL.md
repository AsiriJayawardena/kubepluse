---
name: upgrade-replay
description: How to perform or emulate Kubernetes upgrades for KubePulse experiments - fault-equivalent injection on kind (Tier 1), real kubeadm upgrades on VMs (Tier 2, including the 1.23 to 1.24 S1 validation, S9, S10, S12, S13), and managed-cloud runs (Tier 3 GKE/EKS/AKS, including node-pool upgrades for cohort mode) with budget and teardown rules. Use when a scenario needs a real upgrade, when validating an equivalence claim, or before touching any cloud cluster.
---

# Upgrade replay

## Tiers (ADR-0003)

| Tier | Where | Real upgrade? | Use for | Cost |
|---|---|---|---|---|
| 0 | Fixtures and synthetic signals | no | Unit tests | free |
| 1 | kind | no (fault-equivalent) | Most runs, all repetitions | free |
| 2 | kubeadm on local or cloud VMs | yes | Equivalence validation (S1, S11); S9, S10, S12 validation, S13 | low |
| 3 | Managed cloud | yes, provider-driven | Read-only scans, portability, node-pool upgrades (cohort mode), overhead at scale | money and time |

## Fault-equivalence table

| Change | What the real upgrade does | Tier 1 injection | Validate in |
|---|---|---|---|
| kubeadm 1.24 removes the master label | Removes `node-role.kubernetes.io/master` from control-plane nodes (KEP-2067) | `kc label nodes -l node-role.kubernetes.io/control-plane node-role.kubernetes.io/master-` | Tier 2 (S1) |
| kubeadm 1.24 adds the control-plane taint | Adds `node-role.kubernetes.io/control-plane:NoSchedule` | `kc taint nodes -l node-role.kubernetes.io/control-plane node-role.kubernetes.io/control-plane:NoSchedule` | Tier 2 (S11) |
| API removal | The API server stops serving the group/version | A second kind cluster at the target version plus `kubectl apply --dry-run=server` of the old manifests | Tier 1 at the target version (S2) |
| Removed kubelet flag | The kubelet refuses to start | Not injectable on kind | Tier 2 (S9) |
| containerd 1.x on 1.39 (retargeted from 1.36; enforcement was deferred three times, see scenarios.md S12) | The kubelet requires containerd ≥ 2.0 | Not injectable (the node image bundles the runtime) | Tier 2 (S12) |
| cgroup v1 on 1.35 | The kubelet does not start by default | Not injectable (kind inherits the host's cgroup mode) | Tier 2 (S13) |
| Node-pool image change (MTU, runtime) | New nodes differ from old ones | A per-node change on one kind worker (S4) | Tier 3 node pool |

## Tier 2: kubeadm on VMs

- **VMs:** Multipass, Lima or Vagrant with libvirt, or small cloud VMs (then apply the Tier 3 budget rules). Use 1 control plane (2 vCPU / 4 GiB) and 2 workers (2 vCPU / 2 GiB). Scripts go in `testbed/vm/`.
- **Packages:** the community repositories at pkgs.k8s.io carry Kubernetes v1.24 and newer; the legacy Google-hosted repositories are frozen and gone. For a 1.23 start, install `kubeadm`, `kubelet` and `kubectl` from `https://dl.k8s.io/release/v1.23.17/bin/linux/amd64/<binary>`, plus the kubelet systemd unit and kubeadm drop-in from the kubernetes/release templates. Check both statements on the day and record them in `testbed/NOTES.md`.
- **CNI:** the same Calico install as S1 (reuse `scenarios/S1-reddit-rr/manifests/`).
- **Upgrade procedure** (official kubeadm flow). Emit `step_start` and `step_end` events (step kind, node) into `events.jsonl` around every step; step-mode detection (E2) needs them.
  1. First control plane: upgrade the kubeadm binary, run `kubeadm upgrade plan` (save the output), `kubeadm upgrade apply v1.N.x`, drain, upgrade kubelet and kubectl, restart the kubelet, uncordon.
  2. Other control planes: `kubeadm upgrade node`, then the kubelet as above.
  3. Workers, one at a time: drain, `kubeadm upgrade node`, kubelet, uncordon.
- **Evidence for equivalence claims:** after every step, record node labels and taints and BIRD route counts (`ip route show proto bird | wc -l` per VM).
- **Snapshots:** `python3 testbed/snapshot.py --context <ctx> --out …`. Collect node facts over SSH (`multipass exec <vm> -- …`) into `nodefacts.jsonl`, or let the KubePulse agent publish `NodeFacts` once Phase 2 exists.
- **Teardown:** `multipass delete --purge <vm>…`, or the equivalent for your tool.

**Optional spike (time-box: 1 day).** A kubeadm upgrade inside kind node containers: copy the new binaries in, run `kubeadm upgrade apply`, swap the kubelet and restart it with `systemctl`. kind does not support this. Keep it only if it works on 3 of 3 attempts.

## Tier 3: managed cloud

Checklist, all required before creating or changing anything:

- [ ] The user approved this specific action in the current conversation.
- [ ] The cluster is named `kubepulse-*`, in a dedicated project, account or resource group where possible.
- [ ] Cost controls are in place: a budget alert, spot or preemptible nodes, the smallest node size that fits, a single zone.
- [ ] The teardown command is written into the run directory **before** creation.
- [ ] The user has added the context to `.claude/sandbox-contexts`. Agents never do this.
- [ ] Everything is recorded: provider, region, control-plane and node-pool versions, node image, timestamps.

Experiments that belong in Tier 3:

| Experiment | What to do |
|---|---|
| Read-only scans | Snapshot and analyze existing clusters. Cheap; gives a real-world false-positive rate. Anonymize before sharing |
| Node-pool upgrades | Surge or blue-green node-pool upgrades are the natural cohort setting. Run S4-like or S8-like faults during one, and record node replacement steps from the node informer |
| Overhead | Agent, otelcol and core resource use, plus API-server request rate, on realistically sized nodes |

Provider facts:

- Managed control planes hide control-plane nodes, so S1 and S11 do not apply.
- Upgrades are one-way, so do repetitions on kind.
- GKE Autopilot rejects hostNetwork and allows hostPath only under `/var/log/`. Run with `agent.enabled=false` there, and use GKE Standard for agent tests.
- EKS Fargate does not run DaemonSets (check current AWS docs).

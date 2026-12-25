# Tier 2: kubeadm on VMs (Multipass or Azure)

> **UNTESTED against real VMs.** The Multipass recipe was written in Phase 0 (2026-12-12) and the Azure provider on 2026-12-24, both on a machine without a VM host and without Azure access. Neither has run. Only offline checks passed: `bash testbed/tests/run.sh`, with fake `az`, `ssh`, `scp`, `ssh-keygen`, `multipass` and `kubectl`, and `bash scenarios/run.sh <dir> --check`. Expect to fix things on the first run, and record every fix in `testbed/NOTES.md`.

The recipe runs real kubeadm upgrades. `T2_PROVIDER` in `vm.env` selects where:
- `multipass` (the default): local VMs;
- `azure`: billable cloud VMs.

Uses:
- the S1 equivalence validation: 1.23.17 → 1.24.17, Multipass only, because it needs IP-in-IP;
- the Tier 2 scenarios S9 (removed kubelet flag), S10 (clean upgrade) and S13 (cgroup v1), on either provider.

## Teardown (read this first)

```bash
# Multipass: deletes and purges kubepulse-t2-<name>-* VMs, then the private kubeconfig
T2_NAME=<name> bash testbed/vm/down.sh
multipass list                                     # confirm nothing named kubepulse-t2-* is left

# Azure: deletes the resource group kubepulse-t2-<name> and everything in it, waits, confirms
T2_PROVIDER=azure T2_NAME=<name> bash testbed/vm/down.sh
# or directly, as written into every run directory's teardown.txt before anything is created:
az group delete --name kubepulse-t2-<name> --yes
# confirm that nothing is left:
az group list --query "[?starts_with(name,'kubepulse-t2-')].name" -o tsv
```

- `<name>` is `T2_NAME`: `s9`, `s10` or `s13` for the scenarios, and `s1` by default.
- `down.sh` never talks to the Kubernetes API, so it works even when the other scripts refuse to run.
- It deletes only VMs and resource groups named `kubepulse-t2-*`.
- On Azure, every create path writes the exact `az group delete` command to `teardown.txt` and prints it before the first resource exists. The scenario runner tears down at the end of every run, unless you pass `--keep-cluster`, and records the confirmation in `teardown.json`.

## Before you start (both providers)

1. **Allow the context (you, not an agent).** The VM cluster's kubectl context is `kubepulse-t2-<T2_NAME>`. It does not match the default sandbox pattern `kind-kubepulse-*`, so `create.sh`, `cluster-init.sh`, `upgrade.sh` and the scenario runner refuse to run until you allow it. Either add the line `kubepulse-t2-*` to `.claude/sandbox-contexts` (only the user edits that file), or export `KUBEPULSE_SANDBOX_CONTEXTS='kubepulse-t2-*'` in your own shell.
2. **Architecture.** The node tooling is pinned for **amd64** only. `node-prep.sh` refuses arm64 VMs, such as Apple silicon under Multipass, until arm64 checksums are added.
3. **Pins.**
   - Kubernetes binaries: `k8s-binaries.sha256`, copied from the `.sha256` files that dl.k8s.io publishes. `node-prep.sh` also compares them with the published files on the day.
   - Calico manifests: `testbed/assets/calico/checksums.sha256`.
   - crictl and CNI plugins: in `vm.env`, or in the scenario's `scenario.env`.

## Multipass

**Resources.** Install Multipass. You need about 8 GiB of RAM: 1 control plane (2 vCPU, 4 GiB) and 2 workers (2 vCPU, 2 GiB), each with a 20 GiB disk.

**Pod CIDR.** On macOS, Multipass VMs use `192.168.64.0/24`, which overlaps the S1 pod CIDR `192.168.0.0/16`. Run with `T2_POD_CIDR=10.244.0.0/16` there. On Windows (Hyper-V Default Switch, usually `172.x`) and on Linux the default should be fine. This advice is unverified.

```bash
bash testbed/vm/create.sh         # 3 VMs; containerd, crictl, CNI plugins, kubelet unit; Kubernetes v1.23.17 binaries
bash testbed/vm/cluster-init.sh   # kubeadm init/join, Calico v3.25.2 (BGP + IPIP), the S1 precondition, wait for healthy probes
bash testbed/vm/upgrade.sh        # kubeadm upgrade to v1.24.17 with step events and evidence
bash testbed/vm/down.sh           # teardown
```

The scripts default to S1 (`--scenario scenarios/S1-reddit-rr`). The S1 hooks (`scenarios/S1-reddit-rr/lib-t2.sh`) refuse to run on Azure.

## Azure

### Teardown (read this first)

```bash
T2_PROVIDER=azure T2_NAME=<name> bash testbed/vm/down.sh      # deletes kubepulse-t2-<name>, waits, confirms
az group delete --name kubepulse-t2-<name> --yes              # the same, by hand (also in <run>/teardown.txt)
az group list --query "[?starts_with(name,'kubepulse-t2-')].name" -o tsv   # must print nothing
```

Everything lives in **one resource group**, `kubepulse-t2-<T2_NAME>`: VMs, disks, NICs, public IPs, NSG, VNet and budget. Deleting the group removes all of it. VMs also shut down daily at `T2_AUTOSHUTDOWN_UTC`, which defaults to now + `T2_TTL_HOURS` (4 h), so a forgotten cluster stops costing compute. Its disks and public IPs still cost a little until you delete the group.

### Prerequisites (only you can do these)

1. **`az login` with MFA.** The scripts never sign in for you. They check only whether the CLI is signed in (yes or no) and never print account, subscription or tenant details.
2. **`T2_ALLOW_CIDR`.** Set it to your own public IPv4 address as a /32, for example `export T2_ALLOW_CIDR=203.0.113.7/32`.
   - It is the only source the NSG lets reach SSH (22) and the API server (6443).
   - The scripts refuse to run without it. They check that it is an IPv4 CIDR with zero host bits and a prefix of /16 or longer.
   - They never look your address up, and they never print or record it. The manifest keeps only the prefix length.
3. **Add `kubepulse-t2-*` to `.claude/sandbox-contexts`** (see "Before you start").
4. **Budget approval.**
   - `create.sh` creates a monthly cost budget of `T2_BUDGET_USD` (default 10 USD) on the resource group, with no e-mail alert; add one in the portal if you want notifications.
   - If your subscription type does not allow budgets from the CLI, `create.sh` stops before any VM exists and says so. Then set a budget in the portal (Cost Management > Budgets) and rerun with `T2_BUDGET_OK=1`.
   - Approve the region and the cost estimate that the preflight prints.

### Read-only preflight

```bash
T2_PROVIDER=azure bash testbed/vm/azure-preflight.sh --scenario scenarios/S9-removed-kubelet-flag
```

It creates nothing. It prints:
- whether you are signed in;
- whether `T2_ALLOW_CIDR` is valid;
- the **newest Ubuntu 22.04 LTS gen2 image version**: pin it with `export T2_AZURE_IMAGE_VERSION=<version>`, because the scripts refuse an unpinned image;
- whether `Standard_B2s` is offered to your subscription in the region;
- vCPU usage against quota;
- any existing `kubepulse-t2-*` groups;
- the pay-as-you-go price from the public Azure Retail Prices API.

### What gets created (`lib-azure.sh`)

| Resource | Settings |
|---|---|
| Resource group `kubepulse-t2-<name>` | `T2_AZURE_LOCATION` (default `southeastasia`); tags `purpose=kubepulse-tier2`, `expires=<UTC>` |
| Budget `kubepulse-t2-<name>-budget` | monthly, `T2_BUDGET_USD` (default 10) |
| NSG `kubepulse-t2-<name>-nsg` | inbound TCP 22 and 6443 from `T2_ALLOW_CIDR` only; attached to the subnet and to every NIC (`--nsg`, `--nsg-rule NONE`) |
| VNet and subnet | `10.240.0.0/16`, `10.240.0.0/24`; no overlap with the pod CIDR `192.168.0.0/16` or the service CIDR `10.96.0.0/12` |
| One VM per node | `T2_AZURE_SIZE` (default `Standard_B2s`), image `Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:<T2_AZURE_IMAGE_VERSION>`, admin user `azureuser`, SSH key only, 30 GiB Standard SSD, a Standard static public IP, daily auto-shutdown |

- **Public IPs.** Every VM gets one, workers included. For the API released after 2026-03-31, new VNets default to private subnets, whose VMs "need an explicit outbound method to reach public endpoints". Workers need outbound access for apt, dl.k8s.io and image pulls. A public IP on the NIC is such a method, and it is cheaper than a NAT gateway. It also avoids a jump host. Source: learn.microsoft.com, "Default outbound access in Azure", retrieved 2026-12-24.
- **SSH.**
  - The key is per cluster: `.cache/vm/kubepulse-t2-<name>/id_ed25519`, mode 600, gitignored, never printed. Its comment is the cluster prefix, not your user name.
  - SSH and scp use `.cache/vm/<prefix>/ssh_config` (`-F`), so your `~/.ssh/config` and your keys are not used.
  - Scripts go over stdin to `sudo bash -s`, so a join token never appears in a process list.
- **Cluster access.**
  - `kubeadm init` adds `--apiserver-cert-extra-sans <control-plane public IP>`.
  - The private kubeconfig (`.cache/vm/<prefix>/kubeconfig`) is rewritten to `https://<public IP>:6443`. It is never printed.
  - Workers join over the private IPs.
- **CNI.** Calico runs with VXLAN and no BGP (`testbed/assets/calico/installation-vxlan.yaml`). Azure does not carry IP-in-IP: "VXLAN is supported in some environments where IP in IP is not (for example, Azure)" (docs.tigera.io/calico/3.31/networking/configuring/vxlan-ipip). The run manifest records `cni_mode`. S1 needs BGP + IPIP and therefore stays on Multipass.

### Run a scenario on Azure

```bash
export T2_PROVIDER=azure T2_ALLOW_CIDR=<your public IPv4>/32 T2_AZURE_IMAGE_VERSION=<from the preflight>
bash scenarios/run.sh scenarios/S9-removed-kubelet-flag --check        # offline
bash testbed/vm/azure-preflight.sh --scenario scenarios/S9-removed-kubelet-flag
bash scenarios/run.sh scenarios/S9-removed-kubelet-flag                # fault (prints the teardown first)
bash scenarios/run.sh scenarios/S9-removed-kubelet-flag --control      # control
az group list --query "[?starts_with(name,'kubepulse-t2-')].name" -o tsv   # nothing left
```

Costs, from the Azure Retail Prices API on 2026-12-24, Linux pay-as-you-go in `southeastasia`:
- Standard_B2s: 0.0528 USD/h;
- a Standard static public IP: 0.005 USD/h;
- a 32 GiB Standard SSD: 2.40 USD/month.

That is about 0.061 USD per VM-hour. A run of S9 or S13 (2 VMs) takes about 1 to 1.5 h, so 2 to 3 VM-hours, about 0.12 to 0.18 USD. A run of S10 (3 VMs) is about 4.5 VM-hours, about 0.30 USD.

## Output

`upgrade.sh` run by itself writes `results/tier2/<scenario>/<run-id>/`. The scenario runner `scenarios/run-t2.sh` writes the same directory and adds a few files. The directory holds:
- `manifest.json`: provider, region, size, image URN, versions, `cni_mode`, the teardown command and the git SHA;
- `teardown.txt`, and `teardown.json` from the runner;
- `events.jsonl`: `step_start` and `step_end` around every upgrade step, plus `inject`, `impact`, `no_impact` and `recover` from the runner;
- `verify.jsonl`;
- `evidence/<NN>-<step>-<node>-nodes.tsv` after every step: node versions, Ready, unschedulable, labels and taints. The scenario's `t2_evidence` hook adds its own, for example S1's BIRD routes and probe;
- `kubeadm-upgrade-plan.txt` and `logs/steps.log`;
- `snapshot-pre/` and `snapshot-post/`, with node facts over SSH (`nodefacts.sh`, source `vm-ssh`);
- from the runner: `findings.json`, `artifacts/pre/`, `artifacts/post/` and `result.json`.

## What each script does

| Script | Runs where | What it does |
|---|---|---|
| `vm.env` | sourced | Provider, names, sizes, versions and pins. A scenario's `scenario.env` is sourced first and wins (`K8S_FROM`, `K8S_TO`, `T2_NAME`, `T2_WORKERS`, `CALICO_VERSION`, crictl) |
| `lib-vm.sh` | sourced | `load_vm_env`; the provider-neutral `vm_launch`, `vm_exists`, `vm_sh`, `vm_prep`, `vm_copy`, `vm_ip`, `vm_public_ip`, `vm_delete`; `t2_kc`; the Multipass provider; `t2_write_teardown`; node facts and verify helpers |
| `lib-azure.sh` | sourced | The Azure provider: static checks, resource group, budget, NSG, VNet, VMs, auto-shutdown, SSH config, teardown |
| `create.sh` | host | Static checks, then the teardown command, then the provider's resources and the VMs; copies `node-prep.sh` in and runs `base` and the `K8S_FROM` binaries |
| `node-prep.sh` | inside each VM, as root | **base:** waits for cloud-init and the dpkg lock; installs containerd (then `apt-mark hold`), conntrack, socat, ebtables and ethtool; `overlay` and `br_netfilter`, sysctls, swap off, containerd `SystemdCgroup = true`; crictl; CNI plugins; the kubelet unit and kubeadm drop-in from `kubernetes/release`. **binaries:** kubeadm, kubelet and kubectl from dl.k8s.io, checked against the pins |
| `cluster-init.sh` | host | `kubeadm init` (Azure: with the public IP in the certificate), the private kubeconfig, `kubeadm join`, the Calico operator (and its CRDs from 3.30 on) and the provider's Installation, then the scenario's `t2_precondition` hook |
| `upgrade.sh` | host | The official kubeadm flow `K8S_FROM` → `K8S_TO`, with step events and per-step evidence; `--steps-only` for the runner |
| `nodefacts.sh` | host | Node facts over SSH: runs `nodefacts-remote.sh` (read-only) in each VM and pipes it into `nodefacts.py`, which redacts like the agent; for `testbed/snapshot.py --nodefacts-file` |
| `azure-preflight.sh` | host | Read-only checks and prices for Azure |
| `down.sh` | host | Teardown |

Upgrade steps, in order. The step kinds come from `docs/specs/data-formats.md` §5.

| # | Step kind | Node | Actions |
|---|---|---|---|
| 1 | `cp_upgrade` | control plane | kubeadm `K8S_TO` binary; `kubeadm upgrade plan` (saved to `kubeadm-upgrade-plan.txt`); `kubeadm upgrade apply -y K8S_TO` |
| 2 | `node_drain` | control plane | `kubectl drain --ignore-daemonsets --delete-emptydir-data --timeout=300s` |
| 3 | `node_upgrade` | control plane | kubelet and kubectl `K8S_TO`; `systemctl daemon-reload && systemctl restart kubelet` |
| 4 | `node_uncordon` | control plane | `kubectl uncordon` |
| 5–7 | `node_drain`, `node_upgrade`, `node_uncordon` | each worker | drain; kubeadm `K8S_TO` and `kubeadm upgrade node`; kubelet and kubectl, then restart; uncordon |

`T2_KUBEADM_UPGRADE_NODE_ARGS` adds arguments to each worker's `kubeadm upgrade node`. Only a scenario variant sets it: S13 with `S13_IGNORE_PREFLIGHT=1` sets `--ignore-preflight-errors=SystemVerification`. `upgrade.sh` accepts only letters, digits, spaces and `= , . _ -` in it, because it goes into a remote shell command, and the run manifest records it as `kubeadm_upgrade_node_args`.

## Known gaps and unverified points

- None of these scripts has run against a VM or Azure (see the top of this file).
- containerd comes from Ubuntu 22.04's apt on the day, and is not pinned to a version. It is held for the run, and node facts record it.
- **Azure, unverified:**
  - the newest image version, and that `Standard_B2s` is offered and within quota in `southeastasia` (the preflight checks these);
  - that `az consumption budget create` with `--resource-group` works on this subscription type;
  - that the per-VM NSG (`--nsg` with `--nsg-rule NONE`) replaces the default SSH-from-anywhere rule;
  - that Trusted Launch, the CLI's default for gen2 images, does not get in the way of the S13 GRUB edit;
  - that Git Bash's ssh accepts the key file on NTFS. OpenSSH skips its permission check on file systems without POSIX permissions.
- Draining while S1's pod network is broken may be slow. The drain timeout is 300 s, and a failed step stops the run, after which the runner tears down.
- S10's runtime part (KubePulse on the VMs) is not built.

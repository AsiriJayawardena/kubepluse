# Testbed notes: workarounds, pins and unverified facts

Every workaround and every fact that is not verified yet goes here, with a date and versions (`kind-testbed` skill). Newest entries first within each section.

## Status on 2026-12-12 (Phase 0)

- **Nothing has run against a cluster yet.** The Docker daemon on the development machine was down, and the current kubectl context (`kind-flavourfleet`) is not a sandbox. Everything here was written and checked statically: `bash testbed/tests/run.sh`, `bash testbed/doctor.sh`, and `bash scenarios/run.sh <dir> --check`.
- Development machine:
  - Windows 11 Home 10.0.26200, Git Bash (GNU bash 5.2.37, MINGW64)
  - kind v0.25.0 (go1.23.4) on PATH, plus `bin/kind-v0.20.0.exe` from `make tools`
  - kubectl v1.32.0, Docker CLI 27.3.1 (daemon down), helm v3.19.2, Python 3.12.0 (PyYAML 6.0.3, jsonschema 4.26.0)
  - no shellcheck, so `make test-testbed` skipped that step
- `doctor.sh` reported 1.4 GiB of free host memory at the time. A Calico cluster needs about 6 GiB.

## Workarounds

### Windows / Git Bash (2026-12-12)

| Problem | Workaround | Where |
|---|---|---|
| `python3` is the Microsoft Store stub (exit 9009 or 49, "Python was not found") | `lib.sh` probes `$PYTHON`, `python3`, `python` and `py` for a working 3.8+ interpreter and exports it as `KP_PY` | `lib.sh` (`_kp_resolve_python`) |
| Windows curl (Schannel) fails when the certificate revocation server is unreachable | `--ssl-no-revoke`, added only when `uname -s` is MINGW, MSYS or CYGWIN | `lib.sh` (`kp_curl`) |
| Git Bash rewrites arguments that look like POSIX paths (`/var/run/calico/bird.ctl` became `C:/Program Files/Git/var/...`) when calling native programs | `lib.sh` exports `MSYS_NO_PATHCONV=1` and `MSYS2_ARG_CONV_EXCL='*'`. `KP_ROOT` is a mixed path (`C:/Users/...`) from `cygpath -m`. Other host paths go through `kp_native_path` | `lib.sh` |
| Native Python writes CRLF to stdout on Windows | `kpjson.py` writes UTF-8 bytes with LF; shell callers also `tr -d '\r'` output from native programs (kubectl, docker, kind) | `kpjson.py`, all scripts |
| A bare `python -c` with embedded paths does not get path conversion | Paths are always passed as arguments, never embedded in code; helpers run with `-I` (isolated mode) | `lib.sh` (`kp_py`) |
| `[ -e bin/kind-v0.20.0 ]` is true in Git Bash when only `bin/kind-v0.20.0.exe` exists | Harmless: running the name without `.exe` also works. `kind_bin` adds `.exe` only when needed | `lib.sh` (`kind_bin`) |
| `chmod 600` has no effect on NTFS | The private kubeconfigs in `.cache/kind/<cluster>/kubeconfig` and `.cache/vm/<prefix>/kubeconfig` are protected only by the user-profile ACL, `.gitignore` (`.cache/`) and the Claude Code deny rule `Read(.cache/**/kubeconfig*)`. The test suite skips the mode check on Windows | `lib.sh` (`cluster_kubeconfig`) |
| The repository path contains a space (`C:/Users/<user name>/...`) | Every path is quoted. `KUBEPULSE_CLI` must not contain paths with spaces. The runner calls `uv run` from inside `core/` rather than passing `--project <path>` | `scenarios/run.sh` |

### Docker Desktop (2026-12-12)

- **cgroup mode and memory.** On Docker Desktop, kind nodes share the Docker VM's kernel, so what matters is the VM's cgroup mode and memory, not the host's. `doctor.sh` reads both from `docker info` (`CgroupVersion`, `MemTotal`). It also warns when the host's free memory is below 6 GiB.
- **inotify limits.** `docker info` does not report them. `doctor.sh` reads them from a running `kubepulse-*` kind node container (`docker exec`, read-only) and otherwise skips the check with instructions. **UNVERIFIED:** the suggested way to raise them on Docker Desktop, `docker run --rm --privileged --pid=host busybox:1.36.1 sysctl -w fs.inotify.max_user_watches=524288 fs.inotify.max_user_instances=512`. The setting resets when Docker Desktop restarts.
- **Subnet overlap.** Docker Desktop's internal network defaults to `192.168.65.0/24`, which lies inside the S1 pod CIDR `192.168.0.0/16` (required by `docs/specs/scenarios.md`). Calico allocates `/26` blocks from the whole pool, so a block can land in that range. Pod-to-pod traffic still follows the more specific BIRD routes, but traffic from such pods to Docker Desktop services (DNS, `host.docker.internal`) may misroute. Watch for this on the first run. If it bites, change Docker Desktop's subnet rather than the scenario.

### kind and Calico choices (2026-12-12)

- **Current context.** `kind create cluster` and `kind export kubeconfig` switch the user's current kubectl context. `up.sh` switches it back to the previous one. Scripts always pass `--context`, so the current context never matters to them.
- **tigera-operator install.** It is installed with `kubectl apply --server-side --force-conflicts`. The Calico docs use `kubectl create -f`, because the CRD bundle is too large for client-side apply's last-applied annotation. Server-side apply avoids that annotation and, unlike `create`, is idempotent when a cluster is reused.
- **No Calico API server.** No `APIServer` CR is created. calicoctl talks to the Kubernetes datastore directly (`DATASTORE_TYPE=kubernetes`), so snapshots see Calico objects as `crd.projectcalico.org/v1`, which is what S1's ground truth names.
- **Address autodetection.** `nodeAddressAutodetectionV4: firstFound: true`. There is one NIC per node on kind (`eth0`) and on the Tier 2 VMs, and interface names differ between hypervisors, so the choice is not pinned to `eth0`.
- **kind version.** A profile that sets `REQUIRED_KIND_VERSION` uses `bin/kind-<version>` automatically when `make tools` installed it, so `make testbed-up PROFILE=calico-rr-v1-23` needs no `KIND_BIN`.
- **Fresh clusters.** The runner refuses to start when the profile's cluster already exists, because reported runs need a fresh cluster. `--reuse-cluster` exists for development and marks the run `reportable: false`.
- **S1 probe.** The probe code lives in `scenarios/S1-reddit-rr/lib-probe.sh` and is shared by `verify.sh` (kind) and `testbed/vm/upgrade.sh` (Tier 2).

## Pins and their sources (fetched 2026-12-12)

| Item | Pin | Source |
|---|---|---|
| kind for `calico-rr-v1-23` | v0.20.0 | `hack/tools.sh` (checked against the release's `.sha256sum`) |
| Node image, `calico-rr-v1-23` | `kindest/node:v1.23.17@sha256:59c989ff8a517a93127d4a536e7014d28e235fb3529d9fba91b3951d461edfdb` | kind v0.20.0 release notes, https://github.com/kubernetes-sigs/kind/releases/tag/v0.20.0 ("please use these **exact** images ... including the digest") |
| kind for `default` and `calico-rr` | v0.25.0 | the installed binary |
| Node image, `default` and `calico-rr` | `kindest/node:v1.31.2@sha256:18fbefc20a7113353c7b75b5c869d7145a6abd6269154825872dc59c1329912e` | kind v0.25.0 release notes (the default image of that release) |
| Calico for 1.23 | v3.25.2 (newest v3.25 tag), operator `quay.io/tigera/operator:v1.29.6` | GitHub tags; release `metadata.yaml` |
| Calico for 1.31 | v3.29.7 (newest v3.29 tag) | GitHub tags |
| calicoctl binaries | sha256 per OS and arch in `assets/calico/checksums.sha256` | each release's published `SHA256SUMS` |
| tigera-operator.yaml | sha256 in `assets/calico/checksums.sha256` | **computed locally** from `raw.githubusercontent.com/projectcalico/calico/<v>/manifests/tigera-operator.yaml`; Calico does not publish this hash |
| Probe image | `busybox:1.36.1@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662` (multi-arch index) | Docker Hub tag API, `hub.docker.com/v2/repositories/library/busybox/tags/1.36.1` |
| Tier 2: crictl v1.23.0 (amd64) | `b754f83c80acdc75f93aba191ff269da6be45d0fc2d3f4079704e7d1424f1ca8` | the release's `.tar.gz.sha256` |
| Tier 2: CNI plugins v1.1.1 (amd64) | `b275772da4026d2161bf8a8b41ed4786754c8a93ebfb6564006d5da7f23831e5` | the release's `.tgz.sha256` |
| Tier 2: kubelet unit and kubeadm drop-in | kubernetes/release `v0.16.2`; sha256 `ccc966ce…` and `46458e5b…` (full values in `vm/vm.env`) | `RELEASE_VERSION="v0.16.2"` on https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/install-kubeadm/; sha256 computed locally |

**Not pinned:**
- The Calico component images (`calico/node:v3.25.2` and others) that the operator deploys are referenced by tag, not digest.
- Tier 2 containerd (Ubuntu apt; held for a run with `apt-mark hold`, its version is in the node facts) and the Ubuntu 22.04 Multipass image.
- Tier 2 Kubernetes binaries: until 2026-12-24 they were checked only against the `.sha256` files that dl.k8s.io serves next to them, which catches corruption but not a compromised origin. They are pinned now (`vm/k8s-binaries.sha256`, see "Tier 2 on Azure" below).

## Verified facts (2026-12-12)

- **kubeadm 1.24 removes the master label on upgrade.** CHANGELOG-1.24 (https://github.com/kubernetes/kubernetes/blob/master/CHANGELOG/CHANGELOG-1.24.md, PR #107533): "For clusters that are being upgraded to 1.24 with `kubeadm upgrade apply`, the command will remove the label `node-role.kubernetes.io/master` from existing control plane nodes." The same entry says the upgrade also adds the `node-role.kubernetes.io/control-plane:NoSchedule` taint (S11).
- **KEP-2067** (https://github.com/kubernetes/enhancements/blob/master/keps/sig-cluster-lifecycle/kubeadm/2067-rename-master-label-taint/README.md): "Second stage:\n- Remove the \"master\" label and announce it to the users." Its implementation history includes "2022-01-10 - KEP marked as implementable for 1.24 (stage 2)".
- **Kubernetes packages.**
  - `https://pkgs.k8s.io/core:/stable:/v1.24/deb/Release` returns 200 (after a redirect); the `v1.23` path returns 403. So 1.23 is not on pkgs.k8s.io, and Tier 2 starts from binaries.
  - `https://dl.k8s.io/release/v1.23.17/bin/linux/amd64/kubeadm.sha256` and `.../v1.24.17/.../kubelet.sha256` exist.
  - The kubeadm install page says: "The legacy package repositories (apt.kubernetes.io and yum.kubernetes.io) have been deprecated and frozen starting from September 13, 2023."
- **Calico support.** Calico v3.25 is tested against Kubernetes v1.23–v1.28 (https://docs.tigera.io/calico/3.25/getting-started/kubernetes/requirements). Calico v3.29 is tested against v1.29–v1.32 (`.../3.29/...`).
- **Installation fields.** The Installation CRD in tigera-operator v3.25.2 has `calicoNetwork.bgp`, `ipPools[].encapsulation` (with an `IPIP` enum value), `ipPools[].natOutgoing` and `nodeAddressAutodetectionV4.firstFound`.

## Tier 2 on Azure, and the 1.33 to 1.35 pins (2026-12-24)

Written offline for S9, S10 and S13 (plan: real-upgrade tests on Azure VMs). Checked against fakes first (`testbed/tests/run.sh`, section 7). **S9 then ran on Azure on 2026-12-24 and passed** (`results/tier2/S9-removed-kubelet-flag/fault-2`; see that scenario's README).

**Fixes found on the first Azure runs (2026-12-24):**
- **VM size and region.** On this Pay-As-You-Go subscription, `Standard_B2s`, B2ms, B2as_v2, D2s_v5 and D2as_v5 were `NotAvailableForSubscription`, or their family quota was 0, in every region tried. `Standard_D2als_v6` (2 vCPU, 4 GiB) in `southindia` had a 10 vCPU quota, at 0.113 USD/h. `vm.env` defaults to it.
- **NVMe.** The v6 sizes support only NVMe disk controllers, so `az vm create` gets `--disk-controller-type NVMe` (`T2_AZURE_DISK_CONTROLLER`).
- **Preflight.** `az vm list-skus` downloads the whole catalogue (over 10 minutes here), matches `--size` by prefix, and an empty answer from a failed call read as "not offered". The preflight now uses one location-filtered resource-SKU REST call with an exact name match, and reports "COULD NOT CHECK" when it fails. It also shows the size's own quota family.
- **Budget.** `az consumption budget create --resource-group` (preview) was rejected ("please use filter interface with 2019-05-01-preview version"). The budget now goes through the Budgets REST API (2023-05-01) with alerts to the subscription's Owner role at 80% actual and 100% forecast, so no e-mail address is stored. It falls back to no alerts if roles alone are refused.
- **Laptop sleep (2026-12-25, S10 control-1).** The host slept during a run: one verify call spanned 07:20 to 10:00 UTC, and the 3 VMs kept running (about 0.95 USD extra). The run resumed and tore down normally; auto-shutdown would have capped it at 4 h. Before long Tier 2 batches, keep the host awake (for example `powercfg /change standby-timeout-ac 0` while plugged in, restored afterwards).
- **kubeadm 1.35 and cgroup v1 (2026-12-25, S13 fault-1).** `kubeadm upgrade node` v1.35.12 failed its SystemVerification preflight on the cgroup v1 worker while that node still ran kubelet v1.34.13. The changelog-based expectation above ("warns otherwise") did not hold for `upgrade node`.
- **S13 variant: skipping kubeadm's cgroup check (2026-12-25, `fault-ignorepreflight-1`).** `upgrade.sh` now passes `T2_KUBEADM_UPGRADE_NODE_ARGS` to each worker's `kubeadm upgrade node`; S13 sets `--ignore-preflight-errors=SystemVerification` when `S13_IGNORE_PREFLIGHT=1`. kubeadm then printed the check as a warning and completed without writing `failCgroupV1`, and kubelet v1.35.12 refused to start ("kubelet is configured to not run on a host using cgroup v1"). The worker went NotReady, and its Node object kept v1.34.13 because the new kubelet never registered. The run took about 23 minutes end to end, teardown included, with the host kept awake.
- **kubeadm 1.35 removes `--pod-infra-container-image` (confirmed, S10 and S13 controls).** The node facts before and after show it.
- **Upgrade race.** `kubectl uncordon` right after the control plane's kubelet restart hit the restarting API server ("connection forcibly closed"). `upgrade.sh` now waits for `/readyz` after `kubeadm upgrade apply` and after the control-plane kubelet restart, and retries drain and uncordon (`kc_retry`).

| Item | Pin | Source (fetched 2026-12-24) |
|---|---|---|
| Kubernetes binaries (kubeadm, kubelet, kubectl; amd64) for v1.23.17, v1.24.17, v1.33.13, v1.34.13, v1.35.12 | sha256 in `vm/k8s-binaries.sha256` | the `.sha256` files dl.k8s.io publishes next to each binary. `node-prep.sh` refuses a binary without a pin, and stops when the pin differs from the published file on the day |
| Newest patches | 1.33.13, 1.34.13, 1.35.12 | `https://dl.k8s.io/release/stable-1.NN.txt` |
| Calico for 1.33 to 1.35 | v3.31.7, operator `quay.io/tigera/operator:v1.40.15` | GitHub tags (`git/matching-refs/tags/v3.31.`); v3.31 is tested with 1.32, 1.33, 1.34 and 1.35 (docs.tigera.io/calico/3.31/getting-started/kubernetes/requirements) |
| `tigera-operator-v3.31.7.yaml`, `operator-crds-v3.31.7.yaml` | sha256 in `assets/calico/checksums.sha256` | **computed locally** from raw.githubusercontent.com. From 3.30 on, the operator CRDs ship separately ("kubectl create -f .../operator-crds.yaml", 3.31 on-premises install page); `cluster-init.sh` applies them when they are pinned |
| crictl v1.34.0 (amd64), in the S9, S10 and S13 `scenario.env` | `a8ff2a3edb37a98daf3aba7c3b284fe0aa5bff24166d896ab9ef64c8913c9f51` | the release's `.tar.gz.sha256` |
| Azure image | `Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2`, version `22.04.202612120` (used for S9 on 2026-12-24) | the read-only `vm/azure-preflight.sh` (`T2_AZURE_IMAGE_VERSION`); the scripts refuse empty and `latest` |
| Azure prices, `southeastasia`, Linux pay-as-you-go | Standard_B2s 0.0528 USD/h; Standard static public IP 0.005 USD/h; E4 Standard SSD 2.40 USD/month | Azure Retail Prices API (`prices.azure.com/api/retail/prices`) |
| Azure prices, `southindia`, Linux pay-as-you-go | Standard_D2als_v6 0.113 USD/h (the size used) | Azure Retail Prices API |

**Facts checked in the sources (2026-12-24):**
- `--register-schedulable` is defined and deprecated in kubelet v1.33.13 (`cmd/kubelet/app/options/options.go`), absent in v1.34.13, and CHANGELOG-1.34 says it was removed. Kubelet v1.34.13 returns "failed to parse kubelet flag" on an unknown flag (`cmd/kubelet/app/server.go`).
- On upgrade, kubeadm v1.34.13 (NodeLocalCRISocket, beta and on by default in `cmd/kubeadm/app/features/features.go`) rewrites `kubeadm-flags.env` without `--container-runtime-endpoint` and keeps the other flags (`cmd/kubeadm/app/phases/upgrade/postupgrade.go`).
- kubeadm v1.34.13 writes `--pod-infra-container-image` (`cmd/kubeadm/app/phases/kubelet/flags.go`); v1.35.12 does not. CHANGELOG-1.35 says kubeadm removes the flag from `kubeadm-flags.env` during upgrade (PR #133778).
- CHANGELOG-1.35: the kubeadm 1.35 SystemVerification preflight errors on cgroup v1 only when the detected kubelet is 1.35 or newer, and warns otherwise.
- Ubuntu jammy ships systemd 249.11; its `systemd(1)` documents `systemd.unified_cgroup_hierarchy`.
- Azure: "For the API released after March 31, 2026, new virtual networks default to using private subnets" (learn.microsoft.com, default outbound access). That is why every Tier 2 VM gets its own public IP.

**Design notes:**
- On Azure, everything lives in one resource group `kubepulse-t2-<name>`, so that one `az group delete` removes all of it. The teardown command is written before the first resource exists.
- Azure CLI errors are shown only after `kp_redact_ids` removes GUIDs, e-mail addresses and `/subscriptions/<id>` paths, and they are never stored.
- The scripts never print or record `T2_ALLOW_CIDR`. The manifest keeps its prefix length only.
- Node facts over SSH read the host's own versions (`uname -r`, `/etc/os-release`, `kubelet --version`, `containerd --version`). The agent reads node status instead. During S9 and S13 the host's versions are the ones that matter, because the new kubelet never reports.

## UNVERIFIED (check on the first run, then move the item up with the date)

1. kindest/node v1.23.17 boots under kind v0.20.0 on Docker Desktop (WSL 2 backend, cgroup v2) on this machine. If it does not, fall back to Tier 2 or the `calico-rr` profile (`S1_PROFILE=calico-rr`), and say which one the paper used.
2. Calico v3.25.2 on kind becomes Available with this Installation and no extra Felix settings (for example rp_filter or `ignoreLooseRPF`). If not, record the Calico issue and the setting used.
3. The calico-node image contains `birdcl`, and the BIRD socket is `/var/run/calico/bird.ctl` (used by `setup.sh` and `collect.sh`). If either is wrong, setup only warns, but the BGP session evidence is lost.
4. `calicoctl get node <n> -o yaml` shows `ipv4Address` once the node registers, and `routeReflectorClusterID: 244.0.0.1` after the patch (`setup.sh` greps for both).
5. busybox 1.36.1 has the `timeout` applet with the positional `timeout SECS PROG` syntax, `wget -T` bounds the connect, and `httpd` serves the ConfigMap's symlinked files while running as uid 65534.
6. After the label removal, BIRD drops the sessions and withdraws the routes within seconds, so impact comes well within the 300 s window. With graceful restart, stale routes could linger for up to 120 s; that is still within the window.
7. `docker ps --filter 'name=^kubepulse-'` treats `^` as an anchor (`doctor.sh`).
8. All of `testbed/vm/`, including the advice to use `T2_POD_CIDR=10.244.0.0/16` on macOS.
9. Azure, all of `vm/lib-azure.sh`, never run against Azure:
   - `az consumption budget create --resource-group` on this subscription type (preview command group);
   - that `--nsg <existing> --nsg-rule NONE` attaches the NSG without adding an SSH-from-anywhere rule;
   - that Trusted Launch, the CLI default for gen2 images, allows the S13 GRUB edit;
   - that `az vm show --show-details --query privateIps|publicIps -o tsv` prints one address each;
   - that Git Bash's ssh accepts the key on NTFS (OpenSSH skips the permission check without POSIX permissions);
   - that cloud-init finishes before `apt-get` (`cloud-init status --wait`, plus `DPkg::Lock::Timeout=600`).
10. Calico v3.31.7 with VXLAN and `bgp: Disabled` becomes Available on Azure VMs with no extra Felix settings.
11. S9's kubelet log line ("failed to parse kubelet flag: unknown flag: --register-schedulable" is predicted); S13's kubelet log line (unknown); whether kubeadm 1.35 writes `failCgroupV1` into a cgroup v1 node's kubelet config.
12. That `update-grub` on Azure's and Multipass's Ubuntu 22.04 images writes `/boot/grub/grub.cfg`, and that `systemd.unified_cgroup_hierarchy=0` gives `/sys/fs/cgroup` as `tmpfs` after the reboot.

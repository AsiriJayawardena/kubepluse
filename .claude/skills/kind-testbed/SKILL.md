---
name: kind-testbed
description: How to build and use KubePulse's local kind testbed - the testbed/ file contract (lib.sh helpers, up/down/doctor, profiles default, calico-rr and calico-rr-v1-23, the snapshot tool), pinning rules, installing KubePulse itself on kind, and troubleshooting. Use before running any scenario, when a testbed command fails, or when adding or pinning a profile.
---

# kind testbed (Tier 1)

## What `testbed/` contains (built in Phase 0)

| File | Contract |
|---|---|
| `lib.sh` | Sourced helpers, portable to macOS bash 3.2 (listed below) |
| `doctor.sh` | Checks the prerequisites listed below; exits 1 on a hard miss |
| `up.sh <profile>` | Create or reuse the cluster, install the profile's CNI, wait for Ready nodes, write `results/testbed/<cluster>.json` (kind version, node image, server version, CNI and version) |
| `image-cache.sh up\|down` | Optional download cache for Docker Hub on kind's network, for runs that make many clusters (Docker Hub limits pulls per address). `export KP_IMAGE_CACHE=kubepulse-image-cache:5000` makes `up.sh` use it for new clusters. The images are the same; `results/testbed/<cluster>.json` records it as `image_cache` |
| `down.sh <profile>` | Delete the profile's cluster; refuses anything not named `kubepulse-*` |
| `profiles/<name>.env` | `KIND_CONFIG`, `KIND_IMAGE` (pin `@sha256` for experiments), `CNI` (`default` or `calico`), `CALICO_VERSION`, optional `REQUIRED_KIND_VERSION` and `CLUSTER_NAME` |
| `assets/kind-default.yaml` | 1 control plane + 2 workers |
| `assets/kind-calico.yaml` | `disableDefaultCNI: true`, `podSubnet: 192.168.0.0/16`, 1 control plane + 3 workers |
| `assets/calico/installation-bgp-ipip.yaml` | tigera-operator Installation with `bgp: Enabled` and an IPIP pool, `natOutgoing: Enabled` |
| `snapshot.py` | `docs/specs/data-formats.md` §1 via kubectl; `--context`, `--kind-cluster` (node facts via `docker exec`), `--out` |
| `vm/` | Tier 2 recipes (`upgrade-replay` skill) |
| `NOTES.md` | Every workaround, with the date and versions |

The `lib.sh` helpers:

| Helper | What it does |
|---|---|
| `log`, `die`, `require_cmd` | Logging, fatal exit, prerequisite check |
| `utc_now` | Python-based millisecond UTC timestamp |
| `sandbox_patterns`, `is_sandbox_context`, `require_sandbox_context [ctx]` | Read and enforce `.claude/sandbox-contexts` |
| `load_profile <name>` | Sets `CLUSTER_NAME=kubepulse-<name>` and `KCTX=kind-$CLUSTER_NAME`; refuses non-`kubepulse-` names |
| `kc` | `kubectl --context "$KCTX"` |
| `check_kind_version` | Enforces `REQUIRED_KIND_VERSION` |
| `cluster_kubeconfig` | Private single-cluster kubeconfig under `.cache/`, mode 600 |
| `ensure_calicoctl <version>`, `calicoctl_k` | Pinned calicoctl, and calicoctl against the profile's cluster |
| `kind_nodes` | The cluster's node containers |
| `wait_until <timeout> <interval> <cmd…>` | Retry until success or timeout |
| `emit_event <file> <event> [k=v…]` | Append to `events.jsonl` |
| `write_manifest <file> [k=v…]` | Write a run manifest |

`doctor.sh` checks: docker and its daemon, kind, kubectl, python3 with pyyaml and jsonschema, curl, git, helm (warning only), the host cgroup mode, inotify limits (`fs.inotify.max_user_watches` ≥ 524288, `max_user_instances` ≥ 512) and at least 6 GiB of free memory.

A tested implementation of `lib.sh`, `up.sh`, `down.sh`, `doctor.sh`, `snapshot.py`, the profiles and S1 is in the earlier `sentinel-agent-kit.zip`. Reuse it, or write your own to this contract. The reused code uses the old name: rename `sentinel` to `kubepulse` throughout (cluster names `sentinel-<profile>` become `kubepulse-<profile>`, giving contexts `kind-kubepulse-<profile>`) before the first run.

## Profiles

| Profile | Cluster (context `kind-<cluster>`) | Nodes | CNI | Use |
|---|---|---|---|---|
| `default` | `kubepulse-default` | 1 control plane + 2 workers | kindnet | Analyzer and service development; S2, S3, S5–S8, S11 |
| `calico-rr` | `kubepulse-calico-rr` | 1 control plane + 3 workers | Calico BGP + IPIP | S1 on current Kubernetes; S4 |
| `calico-rr-v1-23` | `kubepulse-calico-rr-v1-23` | 1 control plane + 3 workers | Calico 3.25 | S1 replay at 1.23 → 1.24 |

Add a profile rather than editing scripts.

## Rules

1. Cluster names start with `kubepulse-`. `lib.sh` and the guard hook both enforce this.
2. Scripts use `kc`, never bare `kubectl`.
3. Pin for experiments: the node image digest (from the kind release notes), the kind binary version and `CALICO_VERSION`. `up.sh` warns when a digest is missing.
4. Run one Calico cluster at a time on a laptop (about 6 GiB each).
5. Snapshots never include Secrets. Never use `--keep-env` for data that leaves your machine.
6. Tear down what you create.

## Old Kubernetes (1.23 / 1.24)

- Node images are tied to the kind release that built them. `calico-rr-v1-23` needs kind v0.20.0:
  `curl -Lo bin/kind-v0.20.0 https://kind.sigs.k8s.io/dl/v0.20.0/kind-$(uname -s | tr '[:upper:]' '[:lower:]')-amd64 && chmod +x bin/kind-v0.20.0`
  then `KIND_BIN=bin/kind-v0.20.0 make testbed-up PROFILE=calico-rr-v1-23`.
- If the old image will not boot on your kernel or Docker, record that in `NOTES.md`. Fall back to Tier 2, or to `calico-rr` on current versions, and say which one you used in the paper.
- kind cannot upgrade a cluster in place. For real upgrades, use the `upgrade-replay` skill.

## Installing KubePulse on kind

```bash
make testbed-up PROFILE=default
make images                                   # build and `kind load docker-image` into kubepulse-default
make install CONTEXT=kind-kubepulse-default    # helm upgrade --install with charts/kubepulse/ci/kind-values.yaml
kubectl --context kind-kubepulse-default -n kubepulse-system port-forward svc/kubepulse-core 8080:8080
curl -s localhost:8080/readyz
```

## Troubleshooting

| Symptom | What to do |
|---|---|
| "too many open files" or kubelet crash loops | Raise the inotify limits (`make doctor` prints the commands) |
| `calico-node` not Ready after 15 min | Run `kc -n calico-system get pods`, `kc get tigerastatus`, `kc -n calico-system logs ds/calico-node -c calico-node --tail=200`. Rate-limited image pulls: `docker pull` the image, then `kind load docker-image <img> --name <cluster>`. Search the Calico issues for the exact error before changing config, and record workarounds |
| Nodes NotReady on a Calico profile | Check `kc get installation default -o yaml` |
| `kind create` fails with the 1.23 image | Wrong kind binary; see `REQUIRED_KIND_VERSION` |
| Docker Desktop | Allocate at least 6 GiB. Old images may be amd64-only on Apple silicon, in which case use Tier 2 |
| KubePulse pods Pending on kind | Check the PriorityClass and resource requests in `ci/kind-values.yaml` |
| `etcdserver: request timed out`, restarts everywhere, high load on an idle cluster | Something keeps the disk busy. Compare `read_bytes` in `/proc/<pid>/io` twice. A program whose memory limit is smaller than its own file plus its data reads that file again and again (`workingset_refault_file` in its cgroup's `memory.stat` grows). kindnet's 50Mi limit did this (100 MB/s per node); `testbed/up.sh` raises it to 200Mi for the kind CNI |

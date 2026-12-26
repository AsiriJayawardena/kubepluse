# S1: Reddit replay (route reflectors selected by a removed label)

Spec: `docs/specs/scenarios.md` (S1). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`.

## What it reproduces

In Reddit's March 2023 Pi-Day outage, Calico route reflectors were selected by the node label `node-role.kubernetes.io/master`. The 1.23 → 1.24 upgrade removed that label, BGP peering collapsed and pod networking failed cluster-wide.

S1 builds the same dependency on kind:

1. The control-plane node carries `node-role.kubernetes.io/master=""`. kubeadm 1.23 sets it; setup sets it again so S1 also works on newer profiles.
2. The node is a route reflector: its Calico node has `routeReflectorClusterID: 244.0.0.1`.
3. `BGPPeer/peer-with-route-reflectors` makes every node peer with `has(node-role.kubernetes.io/master)`, and the node-to-node mesh is off.
4. The probe DaemonSet `kubepulse-probe/probe` serves HTTP on every node.

The fault removes the label, as `kubeadm upgrade apply` to 1.24 does. The peer selector then matches no node, every BGP session closes, the BIRD routes to remote pod blocks disappear and cross-node pod traffic stops. The control adds and then removes an unused label on the same nodes.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh calico-rr-v1-23`, then steps 1–4 in that order, then waits until `verify.sh` is healthy. Idempotent |
| `inject.sh` | `kc label nodes -l node-role.kubernetes.io/control-plane node-role.kubernetes.io/master-` (one state change, no waiting) |
| `control.sh` | Adds `kubepulse.example.io/noop=1` to the same nodes, waits `CONTROL_HOLD_S` (5 s), removes it |
| `verify.sh` | Each probe pod `wget`s every probe pod on another node through `kubectl exec`. Prints one JSON line with `cross_node_http_success_ratio`: healthy ≥ 0.9 (exit 0), impacted < 0.5 (exit 10), degraded otherwise (exit 11), probe error (exit 2) |
| `collect.sh DIR` | BIRD routes per node (`docker exec <node> ip route show proto bird`), `birdcl show protocols` per calico-node, node labels and taints, Calico BGP objects |
| `cleanup.sh` | `testbed/down.sh` for the profile |

## Live variant: watched by KubePulse during a real control-plane upgrade

`S1_LIVE=1` runs the same fault while an installed KubePulse watches (step mode, E2). Spec: `docs/specs/scenarios.md`, S1 "Live variant".

1. `setup.sh` builds the same route-reflector dependency on profile `calico-rr` (Kubernetes v1.31.2). It puts kubeadm v1.31.4 (pinned sha256) into the control-plane node and pulls the images. Then it installs KubePulse, warms it up for `KP_WARMUP_S`, waits for a full reference period and creates a RolloutMonitor.
2. `steps.sh` runs `kubeadm upgrade apply v1.31.4` in the control-plane node. The static pods are really replaced and the API server really restarts.
3. When kubeadm has finished, the runner starts the unchanged `inject.sh` or `control.sh`. kubeadm 1.24 removes the label at the same point of `upgrade apply`.
4. `collect.sh` runs the watcher and the ground-truth check (`scenarios/lib/kpruntime.py check --scenario S1`), which writes `ground-truth.json`.

```bash
export KUBEPULSE_DASHBOARD_TOKEN=...   # any random string: the install uses it, the checks read the API with it
S1_LIVE=1 KP_WARMUP_S=14400 bash scenarios/run.sh scenarios/S1-reddit-rr --with-kubepulse [--control]
```

It always needs a fresh cluster (4 nodes plus KubePulse: plan for 12 GB of memory).

## How to run

Prerequisites: `make doctor` passes, `make tools` has installed `bin/kind-v0.20.0`, Docker has at least 6 GiB, and no other Calico cluster is running.

```bash
# Check the directory contract (no cluster)
bash scenarios/run.sh scenarios/S1-reddit-rr --check

# Fault run and control run, each on a fresh cluster (the runner creates and deletes it)
make scenario S=S1-reddit-rr
make scenario S=S1-reddit-rr ARGS=--control

# Investigate a failed run: keep the cluster, look, then delete it yourself
make scenario S=S1-reddit-rr ARGS="--keep-cluster --run-id debug-1"
make testbed-down PROFILE=calico-rr-v1-23

# S1 on current Kubernetes (calico-rr profile, Calico v3.29.7) instead of the 1.23 replay
S1_PROFILE=calico-rr make scenario S=S1-reddit-rr
```

Each run writes `results/scenarios/S1-reddit-rr/<run-id>/` (`docs/specs/data-formats.md` §7): `manifest.json`, `events.jsonl`, `verify.jsonl`, `snapshot-pre/`, `snapshot-post/`, `findings.json` (once `kubepulse analyze` exists), `artifacts/pre/` and `artifacts/post/` (the BIRD route counts are in `bird-routes.json`), `logs/`, and `result.json`.

## Runs

A scenario is done when 3 fault and 3 control runs pass on fresh clusters.

| Run directory (`results/scenarios/S1-reddit-rr/`) | Mode | Pass | Impact latency | Notes |
|---|---|---|---|---|
| `20261212T123448Z-fault` | fault | yes | 13 s | reportable; before `kubepulse analyze` existed |
| `20261212T124808Z-control` | control | yes | no impact | reportable; before `kubepulse analyze` existed |
| `20261212T134325Z-fault` | fault | yes | 13 s | reportable; pre-change finding matched |
| `20261212T135345Z-control` | control | yes | no impact | reportable; pre-change finding matched |

The live variant has not run yet.

## Known gaps and deviations from reality

- **Reconstruction.** Reddit's exact selector expressions are not public. One route reflector (the single control-plane node) stands in for their reflector set.
- **Fault-equivalent, not a real upgrade.** The injection removes only the label. A real `kubeadm upgrade apply` to 1.24 also adds the `node-role.kubernetes.io/control-plane:NoSchedule` taint (S11), restarts the control-plane static pods, upgrades the kubelets, and drains and uncordons nodes. The equivalence claim and its sources are in `scenario.yaml`; the Tier 2 validation (`testbed/vm/`) is **pending**.
- **Instant label removal.** In a real upgrade the label disappears in the middle of `kubeadm upgrade apply`. In Tier 1 it is one API call, so step alignment is with the `inject` event.
- **Recovery is not modelled.** Reddit needed a restore from backup. S1 does not try to recover; it keeps probing for `POST_IMPACT_OBSERVE_S` (30 s) after impact to record that the impact persists.
- **kind networking.** Nodes are containers on one Docker bridge, so BGP runs between containers and IPIP tunnels cross a bridge rather than a routed network. On Docker Desktop, the pod CIDR `192.168.0.0/16` overlaps Docker Desktop's internal `192.168.65.0/24` (`testbed/NOTES.md`).
- **Probe coverage.** `verify.sh` measures pod-to-pod HTTP between the probe pods only (12 pairs on 4 nodes). It does not measure Services, DNS or traffic leaving the cluster.
- **Unverified details** (to confirm on the first run; listed in `testbed/NOTES.md`): `birdcl` exists in the calico-node image; the busybox `timeout` applet bounds `wget` connects; BIRD withdraws routes within seconds after the peer is removed.
- **Live variant.** The upgrade is a patch upgrade (v1.31.2 to v1.31.4), not 1.23 to 1.24, and the label is removed by `inject.sh` after kubeadm's last tasks, a few seconds later than kubeadm 1.24 would. The kubelets are not upgraded: the operator stops when the network breaks.

# S11: control-plane taint added by kubeadm 1.24

Spec: `docs/specs/scenarios.md` (S11). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`.

## What it reproduces

`kubeadm upgrade apply` to 1.24 adds the taint `node-role.kubernetes.io/control-plane:NoSchedule` to existing control-plane nodes. A DaemonSet that tolerates only the legacy `node-role.kubernetes.io/master` taint keeps running on the control plane until its pods are recreated; after that the control-plane pod never comes back.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh default-v1-23` (kind v0.20.0, Kubernetes 1.23.17, kindnet, 1 control plane + 2 workers), checks the control-plane node carries the master taint, applies `manifests/s11.yaml` (DaemonSet `s11` / `s11-agent`), waits for `verify.sh` healthy |
| `inject.sh` | `kc taint nodes -l node-role.kubernetes.io/control-plane node-role.kubernetes.io/control-plane:NoSchedule`, then `kc -n s11 rollout restart ds/s11-agent` |
| `control.sh` | Patches the DaemonSet with a toleration for the new taint and waits for the rollout, then the same taint and restart |
| `verify.sh` | Nodes with a ready `s11-agent` pod / all nodes. Healthy at 1.0; impacted when a control-plane node has no pod and the DaemonSet rollout has settled with fewer pods wanted than nodes; degraded otherwise |
| `collect.sh DIR` | Node labels and taints, the DaemonSet, pods, events |

```bash
bash scenarios/run.sh scenarios/S11-control-plane-taint --check
bash scenarios/run.sh scenarios/S11-control-plane-taint --run-id fault-1
bash scenarios/run.sh scenarios/S11-control-plane-taint --run-id control-1 --control
# or: make scenario S=S11-control-plane-taint [ARGS=--control]
```

## Runs

One fault run and one control run, each on a fresh cluster, run on 2026-12-13. The 3 + 3 repetitions the skill asks for are **not done** (Phase 1 slice 3 asked for one of each).

| Run directory | Mode | Pass | Pre-change match | Notes |
|---|---|---|---|---|
| `results/scenarios/S11-control-plane-taint/fault-1` | fault | true | matched: `k8s-1.24-kubeadm-control-plane-taint-added` on `DaemonSet/s11-agent` (7 findings in all) | impact observed 27 s after the action |
| `results/scenarios/S11-control-plane-taint/control-1` | control | true | clean (7 findings, none at high or above) | no impact within 120 s |
| `results/scenarios/S11-control-plane-taint/fault-2` | fault | true | matched: `k8s-1.24-kubeadm-control-plane-taint-added` on `DaemonSet/s11-agent` (7 findings) | re-run at git_sha 800d64a, `git_dirty: true`; impact observed 26 s after the action |
| `results/scenarios/S11-control-plane-taint/control-2` | control | true | clean (7 findings, none at high or above) | re-run at git_sha 800d64a, `git_dirty: true`; no impact |

## Provenance

- Manifests: `fault-2` and `control-2` have `git_sha` 800d64a with `git_dirty: true`; `fault-1` and `control-1` have `git_sha` 1f81958 with `git_dirty: true`. No run was made on a clean tree.
- `kb_tag` is null in every run because the KB is not frozen yet (`kb-v1` pending).

## Known gaps and deviations from reality

- **Fault-equivalent, not a real upgrade.** Equivalence claim and sources are in `scenario.yaml`; the Tier 2 validation (`testbed/vm/`, kubeadm 1.23.17 to 1.24.x) is **pending**.
- **The kind control-plane node already carries the master taint** (`node-role.kubernetes.io/master:NoSchedule`, seen in the setup log), so setup adds nothing. No deviation was needed for the KB entry's `nodes_with_taint`.
- **Two state changes.** The spec's fault is a taint plus a rollout restart. The restart stands in for the next pod recreation; the taint alone evicts nothing.
- **Control analysis precedes the action.** The pre-change findings in a control run describe the same precondition as the fault run, so the finding is expected there too. It is medium, so the control has nothing at high or above; `scenario.yaml` lists it under `control.expected_findings` for completeness.
- **No runtime detection** is expected: the DaemonSet silently shrinks, with no failing signal.
- The 1.24.1 refinement (only nodes that still carry the master taint) is not exercised; the cluster is at 1.23.

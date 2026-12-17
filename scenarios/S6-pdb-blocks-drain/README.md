# S6: a PodDisruptionBudget blocks a node drain

Spec: `docs/specs/scenarios.md` (S6). Ground truth: `scenario.yaml`. Runner and directory contract: `.claude/skills/fault-scenario/SKILL.md`.

## What it reproduces

A single-replica Deployment (`s6/s6-critical`) is pinned to one worker and protected by a PodDisruptionBudget with `minAvailable: 1`, which allows 0 disruptions. Draining that worker, as a rolling node upgrade does, cannot evict the pod: the API server refuses the eviction, `kubectl drain` retries, and the node stays cordoned.

| Script | What it does |
|---|---|
| `setup.sh` | `testbed/up.sh scn-default` (kind v0.25.0, Kubernetes 1.31.2, kindnet, 1 control plane + 2 workers). Labels the first worker `kubepulse.example.io/s6-pinned=true` and the second `s6-free=true`, applies `manifests/s6.yaml`, waits for `verify.sh` healthy |
| `inject.sh` | `kc drain <pinned worker> --ignore-daemonsets --timeout=300s`, started in the background; its output goes to `logs/drain.log` of the run |
| `control.sh` | The same drain on the free worker (no protected pod), then `kc uncordon` |
| `verify.sh` | Seconds the pod's node has been cordoned with the pod still on it (from the `node.kubernetes.io/unschedulable` taint's `timeAdded`). Healthy at 0, degraded below 120 s, impacted from 120 s |
| `collect.sh DIR` | Nodes, taints, pods, the PDB, events and a copy of `drain.log` |

The analysis runs with `--include-readiness` (`ANALYZE_ARGS` in `scenario.env`).

```bash
bash scenarios/run.sh scenarios/S6-pdb-blocks-drain --check
bash scenarios/run.sh scenarios/S6-pdb-blocks-drain --run-id fault-1
bash scenarios/run.sh scenarios/S6-pdb-blocks-drain --run-id control-1 --control
```

## Runs

One fault run and one control run on fresh clusters, 2026-12-13. The 3 + 3 repetitions the skill asks for are **not done**. The cluster is `kubepulse-scn-default`, not `kubepulse-default`: the runner needs a cluster it can create and delete.

| Run directory | Mode | Pass | Pre-change match | Notes |
|---|---|---|---|---|
| `results/scenarios/S6-pdb-blocks-drain/fault-1` | fault | true | matched: `readiness-pdb-blocks-drain` on `PodDisruptionBudget/s6-critical` | impact observed when the cordon reached 120 s |
| `results/scenarios/S6-pdb-blocks-drain/control-1` | control | true | clean (1 finding, none at high or above) | no impact |
| `results/scenarios/S6-pdb-blocks-drain/fault-2` | fault | true | matched: `readiness-pdb-blocks-drain` on `PodDisruptionBudget/s6-critical` | re-run at git_sha 800d64a, `git_dirty: true`, on 2026-12-16; impact observed 138 s after the action |
| `results/scenarios/S6-pdb-blocks-drain/control-2` | control | true | clean (1 finding, none at high or above) | re-run at git_sha 800d64a, `git_dirty: true`; no impact |
| `results/scenarios/S6-pdb-blocks-drain/dev-fault-1` | fault | true | matched | development run on `kubepulse-default` with `--keep-cluster`; not a reported run (it left that cluster behind) |

## Provenance

- Manifests: `fault-2` and `control-2` have `git_sha` 800d64a with `git_dirty: true`; `fault-1` and `control-1` have `git_sha` 1f81958 with `git_dirty: true`. No run was made on a clean tree.
- `kb_tag` is null in every run because the KB is not frozen yet (`kb-v1` pending).

## Known gaps and deviations from reality

- **No Events for refused evictions.** The spec says "eviction-failure events", but `kubectl drain` writes none to the cluster. The evidence is `logs/drain.log` (the "Cannot evict pod ... disruption budget" lines, counted in `verify.jsonl`), and `verify.sh` gates on the cordon age and the pod still running.
- **The fault is a plain drain**, not a node upgrade. Managed node-pool upgrades have their own timeouts and surge behaviour (`scenario.yaml`).
- **The rollout-monitor recommendation** (`investigate`, "drain blocked") is Phase 2 and not covered.
- **Control analysis precedes the action**, so the PDB finding is in the control's analysis too. It is medium, so the control has nothing at high or above.
- **The drain keeps running after impact** until its 300 s timeout or until the cluster is deleted at cleanup.

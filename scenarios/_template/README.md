# Scenario template

Copy this directory to `scenarios/S<N>-<slug>/`. The contract is in `.claude/skills/fault-scenario/SKILL.md`; what each scenario reproduces is in `docs/specs/scenarios.md`.

| File | Required | Contract |
|---|---|---|
| `scenario.yaml` | yes | Ground truth, written first. `scenarios/run.sh <dir> --check` validates its shape |
| `scenario.env` | yes | `SCENARIO_ID`, `PROFILE`, `TARGET_VERSION`, `IMPACT_TIMEOUT_S`, `POLL_INTERVAL_S`, `EXPECT_IMPACT`, thresholds |
| `setup.sh` | yes | `testbed/up.sh`, the precondition, then wait until `verify.sh` exits 0. Idempotent |
| `inject.sh` | yes | Exactly one state change, no waiting |
| `control.sh` | yes | A benign action of the same shape |
| `verify.sh` | yes | One probe, one JSON line; exit 0 healthy, 10 impacted, 11 degraded, anything else an error. Must keep working while the fault is active |
| `collect.sh` | no | Evidence into `$1` (the runner calls it before and after the action) |
| `cleanup.sh` | no | Defaults to `testbed/down.sh $PROFILE` |
| `steps.sh` | rollout scenarios | Rename `steps.sh.example`. Emits `step_start` and `step_end` |
| `manifests/` | no | YAML used by setup |
| `README.md` | yes | What it reproduces, how to run, the run directories, known gaps |

Every script that touches a cluster sources `testbed/lib.sh`, then the scenario's `scenario.env`, calls `load_profile "$PROFILE"` and `require_sandbox_context "$KCTX"`, and uses `kc`, never bare `kubectl`. `testbed/tests/run.sh` checks this statically. Shared code that other scripts source goes in `lib-*.sh`; it must act on a cluster only through a kubectl function passed in by its caller (see `S1-reddit-rr/lib-probe.sh`).

## Done means

- 3 fault runs and 3 control runs pass on fresh clusters, and their run directories are listed in the README.
- `scenario.yaml` ground truth matches the runs. Misses are reported, never fixed by editing the scenario.
- The README lists the known gaps.

## Runs

| Run directory | Mode | Pass | Notes |
|---|---|---|---|

## Known gaps

- TODO

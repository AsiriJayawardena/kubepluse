---
name: fault-scenario
description: Contract and procedure for KubePulse fault scenarios - the scenarios/ID-slug directory layout (scenario.yaml ground truth, scenario.env, setup, inject, control, verify, collect, cleanup), the runner timeline and events, rollout-step events for runtime detection, the sandbox harness for remediation (apply patch, re-inject, verify), and how to add or validate a scenario. Use when building, changing, running or interpreting any scenario S1-S15.
---

# Fault scenarios

**What** each scenario reproduces, and its ground truth, is in `docs/specs/scenarios.md`. This skill is **how** to build and run one. Artifact formats are in `docs/specs/data-formats.md` §7.

## Directory contract

| File | Required | Contract |
|---|---|---|
| `scenario.yaml` | yes | id, name, summary, category, detection modes, testbed (profile, tier), versions, fault (method, action, equivalence claim, real-upgrade validation), ground truth (pre-change `expected_findings`, runtime impact metric and window, expected detections), control, references, notes |
| `scenario.env` | yes | `SCENARIO_ID`, `PROFILE`, `TARGET_VERSION`, `IMPACT_TIMEOUT_S`, `POLL_INTERVAL_S`, `EXPECT_IMPACT`, thresholds. Use `${VAR:-default}` where overrides make sense |
| `setup.sh` | yes | `testbed/up.sh`, install the precondition, wait until `verify.sh` exits 0. Idempotent |
| `inject.sh` | yes | Exactly one state change: the fault. No waiting. A documented no-op is allowed for pre-change-only scenarios |
| `control.sh` | yes | A benign action of the same shape: same objects, same API calls |
| `verify.sh` | yes | One probe; prints one JSON line. Exits 0 healthy, 10 impacted, 11 degraded; anything else is a probe error |
| `collect.sh` | no | Evidence into the directory passed as `$1` |
| `recover.sh` | no | Runs after `collect.sh` (post): restores the fault and observes recovery (S15 restarts its node and waits for the incident to resolve; S14 applies a computed rollback). May emit `recover` and `remediation_applied` and amend `ground-truth.json`. `cleanup.sh` still runs and must be idempotent |
| `cleanup.sh` | no | Defaults to `testbed/down.sh $PROFILE` |
| `steps.sh` | runtime scenarios that model a rollout | Performs rollout steps (cordon, drain, upgrade-equivalent, uncordon) and emits `step_start` and `step_end` events. Normally it starts together with the action. When `scenario.env` sets `ACTION_ON_EVENT`, the runner starts it first and holds the action until it emits that event (at most `ACTION_WAIT_S`), so the action falls inside a step (S1 live) |
| `manifests/` | no | YAML used by setup |
| `README.md` | yes | What it reproduces, how to run, known gaps |

Every mutating script sources `testbed/lib.sh`, calls `load_profile` and `require_sandbox_context`, and uses `kc`.

**Vantage point.** `verify.sh` probes the data path the fault breaks, from a place the fault does not break. For example, `kubectl exec` (API server → kubelet) can run in-pod probes while the pod network is down.

## Runner timeline (`scenarios/run.sh <dir> [--control] [--keep-cluster] [--run-id ID] [--with-kubepulse] [--baselines]`)

1. `setup` → `manifest.json` → `snapshot-pre/`
2. With `--baselines`: Pluto, kubent and kubepug against the live cluster
3. `kubepulse analyze` if the CLI is on PATH, or the in-cluster analysis when run with `--with-kubepulse`
4. Baseline verify
5. `steps.sh` (if present) running concurrently with the fault or control action, or, with `ACTION_ON_EVENT`, started first
6. Poll `verify.sh` until impact or timeout
7. `collect.sh` → `recover.sh` (if present) → `snapshot-post/` → copy detections from core (`--with-kubepulse`) → `result.json` → cleanup

Scenario-specific ground truth that the impact check cannot express (the incident checks of S14 and S15) goes into `<run>/ground-truth.json`, written by the scenario (`scenarios/lib/kpcore.py`); `result.json` embeds it as `ground_truth`, next to `pass`, which stays the impact check.

Events go into `events.jsonl`: `setup_start`, `setup_done`, `snapshot_pre`, `analyze_*`, `step_start`, `step_end`, `inject`, `detect` (copied from core detections), `impact` or `no_impact`, `recover`.

## Remediation harness (Phase 3; `scenarios/remediate.sh <dir> <suggestion.json>`)

1. Run setup on a fresh cluster.
2. Apply the suggested patch (only in this sandbox cluster).
3. Run `verify.sh`. The cluster must still be healthy.
4. Run `inject.sh`, which re-injects the original fault.
5. Poll `verify.sh` for `IMPACT_TIMEOUT_S`.
6. Record `{applied, healthy_after_apply, survived_fault}` in the run's `result.json`.

"Correct" means it survived the fault. This is E3's primary metric.

## Writing a new scenario

1. **Start from the inventory or catalogue.** Name the KB entry or readiness rule, or the runtime detection, that the scenario exercises.
2. Write `scenario.yaml` before the scripts: ground truth comes before code.
3. Write the equivalence claim with a source. Plan the Tier 2 validation if a paper depends on the claim.
4. Make `verify.sh` survive the fault.
5. The control touches the same objects harmlessly.
6. Run the fault and the control 3 times each on fresh clusters, and record the run directories in the README.

## Do not

- Change a scenario so that the analyzer or a detector passes. Report misses instead.
- Reuse a cluster between reported runs.
- Hard-code context names. Use `KCTX`.

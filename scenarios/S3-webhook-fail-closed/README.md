# S3: admission webhook with failurePolicy Fail, backend unavailable (pre-change part)

Spec: `docs/specs/scenarios.md` (S3). Ground truth: `scenario.yaml`. Runner: `.claude/skills/fault-scenario/SKILL.md`.

## What it reproduces

A ValidatingWebhookConfiguration intercepts pod CREATE in every namespace with `failurePolicy: Fail`. Its single-replica backend is the only thing that can admit pods. When the backend goes away (here scaled to 0; in an upgrade, its node is drained) the API server rejects every pod creation. Profile `scn-default` (kind v0.25.0, Kubernetes 1.31.2, kindnet, 1 control plane + 2 workers).

`verify.sh` makes 3 server-side dry-run pod creations and is impacted when all are rejected with a webhook error. Run: `bash scenarios/run.sh scenarios/S3-webhook-fail-closed --run-id fault-N [--control]`.

## Runs

| Run directory | Mode | Pass | Pre-change match | Notes |
|---|---|---|---|---|
| `results/scenarios/S3-webhook-fail-closed/fault-1` | fault | true | matched: `readiness-webhook-fail-closed` on `ValidatingWebhookConfiguration/s3-fail-closed` | 2026-12-13, earlier code |
| `results/scenarios/S3-webhook-fail-closed/control-1` | control | true | clean | 2026-12-13, earlier code |
| `results/scenarios/S3-webhook-fail-closed/fault-2` | fault | true | matched (same finding) | git_sha c7226d3 (git_dirty false), 2026-12-17; impact 12 s after the action |
| `results/scenarios/S3-webhook-fail-closed/control-2` | control | true | clean (1 finding, none at high or above) | git_sha c7226d3 (git_dirty false). **Not reportable**: see "Record corrections" below |

## Record corrections and provenance

- **`control-2` is not reportable.** The kube context vanished at 18:52:31Z, the last verify probe errored, and `result.json` had `errors: ["snapshot_post_failed"]` and `final_state: "error"` but still said `reportable: true`. On 2026-12-17 its `result.json` was edited by hand to `reportable: false` with a `not_reportable_reason`. The run directory is kept. The runner now sets this itself (`scenarios/run.sh`, `not_reportable_reason`). **The S3 control needs a rerun on a clean tree** (a new `control-N` on a fresh cluster).
- The `-2` runs were earlier labelled "HEAD 800d64a"; their manifests say `git_sha` c7226d3 with `git_dirty: false`, which is what the table now shows. `fault-1` and `control-1` have `git_dirty: true` (git_sha bcaf7d1).
- `kb_tag` is null in every run because the KB is not frozen yet (`kb-v1` pending).

## Known gaps

- 1 reportable fault at c7226d3 and no reportable control there (`control-2` is not reportable); plus one pair from before on a dirty tree. The 3 + 3 repetitions are **not done**.
- Pre-change and server-side impact only; the runtime detection is Phase 2.
- Fault-equivalent: the backend is scaled to 0 instead of being drained during a real upgrade.
- Readiness rules are off by default in `kubepulse analyze`; the runner passes `--include-readiness`.

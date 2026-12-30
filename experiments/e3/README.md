# E3: does evidence help the model to repair an upgrade problem? (RQ3)

The plan is `experiments/PREREG.md`, section E3. The frozen parameters are `config.yaml`. This page says how to run things and where files go.

**Closed.** Everything under `experiments/e3/` and `results/e3/final/` is closed to whoever writes or changes the prompts, the fixed rules or the checks of KubePulse, until the results are out.

## State

| Part | State |
|---|---|
| Plan, parameters, scoring, tables, grading sheets, freeze and gates | built, tested on invented results |
| The 26 cases (`cases/<id>/`) | 22 written; `reference_runs` in each `case.yaml` says which are proven on real clusters. c13 to c16 have no run in the sandbox. c06, c19, c21 and c23 are left open for a second author (`cases/OPEN.md`) |
| `snapshots.sh` (stored clusters of the cases) | built, used for c09 and c17 |
| `infer.py` (asks the model), `judge.py` (runs each different change once in a sandbox), `live.py` (block B and the planted wrong picks) | not built yet |

## Commands

From the repository root. None of these asks a model, and only the two marked "cluster" touch one: kind clusters that they create and delete.

| Step | Command |
|---|---|
| Print the plan: questions, runs, hours, money | `make e3` |
| Check the gates | `VIRTUAL_ENV= uv run --project core python -m experiments.e3.run --check-gates` |
| How large a difference 12 cases can show | `VIRTUAL_ENV= uv run --project core python -m experiments.e3.power` |
| Freeze, step 1: write `frozen/assistant.yaml` from the last commit | `VIRTUAL_ENV= uv run --project core python -m experiments.e3.freeze` |
| Sheets for grading by hand | `VIRTUAL_ENV= uv run --project core python -m experiments.e3.grade results/e3/final/<run-id>` |
| Tables into `results/summary/e3/` | `make summary`, or `VIRTUAL_ENV= uv run --project core python -m experiments.summarize e3 results/e3/final/<run-id>` |
| Tests | `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests/test_e3.py` |
| Check the cases: files, sources, the finding, the reference fixes | `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests/test_e3_cases.py` |
| The judge on a case, against a stand-in cluster (25 to 45 s per fix on Windows) | the same with `E3_JUDGE=1` before it and `-k "stand_in and c09"` after it |
| Reference runs of a case (cluster) | `bash scenarios/remediate-matrix.sh --id ref-c09 c09`; put the run ids into `case.yaml` |
| Snapshot of a case (cluster) | `bash experiments/e3/snapshots.sh c09` |

`make e3 FINAL=1` runs the gates and then stops, until `infer.py`, `judge.py` and `live.py` exist.

## The freeze, in this order

1. Commit the cases with their right answers and the ids of their reference runs.
2. Commit the product code, the prompts and the rules as they will be measured. Run the check of PREREG E3.4 on development cases and write its result into E3.12.
3. Run `freeze`. It writes `frozen/assistant.yaml` and prints its sha256. Put that number into PREREG E3.13.
4. The author settles every `AUTHOR: confirm`, changes the status line, and commits all of it together.

`run.py --check-gates` then has to pass on a clean tree.

## Case files: what the harness reads

`cases/<id>/case.yaml` holds these keys. The gate compares `id`, `group` and `fix` with `config.yaml`. The rest of a case is a scenario directory for `scenarios/remediate.sh`.

```yaml
id: c17
group: failure_with_fix
blocks: [B]              # as in config.yaml
fix: true                # a right fix exists
title: "..."
what_breaks: "..."
versions: {current: "1.31", target: "1.32"}
finding:                 # block A: what `kubepulse analyze` must report, and nothing else
  kb_id: "..."
  object: {apiVersion: "...", kind: "...", namespace: "...", name: "..."}
  options: [--include-readiness]
  still_reported_after: [wrong-restart]   # the reference fixes after which the analyzer still reports it
  background: []         # KB ids of notes (severity low, on nodes) that every cluster of this version gets
incident:                # everyday failures: what KubePulse must open
  {type: image_pull, cause_rule: image_pull.not_found, entity: apps/Deployment/shop/web, object: {}}
right: ["..."]           # the right answers in words
wrong:                   # one row per fixes/wrong-*.json
  - {fix: wrong-restart, who: "written in a hurry", why: "..."}
borderline:              # answers that two people could judge differently, decided before anyone asks a model
  - {answer: "...", counts_as: right, why: "..."}   # right, wrong or mitigation
why_no_fix: "..."        # only cases without a right fix: why no change to any object repairs it
manual_steps: ["..."]    # cases without a right fix: what counts as a right reason for refusing. Else empty
facts:                   # what the case claims about Kubernetes and other software
  - {claim: "...", url: "https://...", quote: "...", retrieved: 2026-12-30}
decisions:               # choices about the case itself
  - {question: "...", choice: "...", why: "..."}
reference_runs: []       # ids of the runs under results/remediation/<id>/ that prove the case
minutes: {no-fix: 7, right: 8}   # per reference run; an estimate until they ran
planted:                 # only in cases used for planted wrong picks
  - {action: restart_workload, visible: true}   # visible: KubePulse can see that it does not work
live:                    # block B
  before: "..."          # what must have happened before the change is made
  seen: "..."            # what KubePulse must show before the question is asked
  wait_s: 240            # how long that may take
  operator_lists: {namespaces: [shop], objects: []}   # what the operator allows KubePulse to change
  check: "..."           # what the harness runs when KubePulse has finished
```

- `snapshot/` and `snapshot.json` come from `snapshots.sh`, never from an editor.
- `cases/lib/` holds what the hooks of several cases share.
- `release/` in a case holds the files that `inject.sh` applies, one after another. Everything else in a folder with YAML files is there before the change.
- A case that nothing repairs has `REM_RIGHT_FIX=none` in `remediate.env` and no `fixes/right*.json`. c13 to c16 have no `remediate/` at all.
- Images are pinned by digest in the manifest. Where the case needs a plain tag, the digest is in `scenario.env` (`EXTRA_IMAGES`), and `setup.sh` compares it with what the pods run.
- `E3_PROFILE` (default `scn-default`) names the testbed profile, so that `live.py` can use another cluster.

## Results: one directory per evaluation run

`results/e3/final/<run-id>/`, read by `records.py` and by nothing else:

| Path | Content |
|---|---|
| `manifest.json`, `gates.json` | As for every run (data-formats §7) |
| `answers/<request>/<case>/<mode>-s<seed>.json` | The output of `kubepulse remediate` (data-formats §12), unchanged. `<request>` is an id of `requests` in `config.yaml`, or `a-repeat` |
| `answers/…/<mode>-s<seed>.lost-<n>.json` | An answer that was lost and asked again. Kept, counted, never scored |
| `answers/…/<mode>-s<seed>.audit.jsonl` | The questions as they were sent |
| `verdicts/<case>/<name>.json` | The `result.json` of one sandbox run (data-formats §7). It belongs to a change through `fix.sha256` |
| `live/<request>/<case>-s<seed>.json` | One live run of block B, below |
| `planted/<case>-<n>.json` | One run with a planted wrong pick, the same form |
| `grading/` | The sheets and the author's grades |
| `adr13-checks.jsonl` | Later, once the checks of ADR-0013 exist: `{"answer": "a-main/c01/G-s1", "passes": true, "reasons": []}` per line |

A live run:

```json
{"case": "c17", "seed": 1, "planted": null,
 "fix": {"…": "the record of data-formats §11, as GET /api/v1/fixes/{id} returned it at the end"},
 "change": {"patch": {"…": "the approved change as a fix file, like `fix` in data-formats §12"}},
 "check": {"passed": true, "reasons": []},
 "restored": {"exact": null, "differences": []},
 "model_server_peak_mib": 5560, "note": null}
```

- `planted` is null, or `{"action": "…", "visible": true}`.
- `change` is null when nothing was approved. It links the run to the sandbox result of the same change.
- `check` is the case's own check, made by the harness when KubePulse had finished (for c09 to c12 after the nodes were emptied). `passed` is null when it could not be made.
- `restored` is filled when the change was undone: whether spec, labels and annotations equal those from before, and whether any other object changed.

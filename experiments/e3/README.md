# E3: does evidence help the model to repair an upgrade problem? (RQ3)

The plan is `experiments/PREREG.md`, section E3. The frozen parameters are `config.yaml`. This page says how to run things and where files go.

**Closed.** Everything under `experiments/e3/` and `results/e3/final/` is closed to whoever writes or changes the prompts, the fixed rules or the checks of KubePulse, until the results are out.

## State

| Part | State |
|---|---|
| Plan, parameters, scoring, tables, grading sheets, freeze and gates | built, tested on invented results |
| `infer.py` (asks the model), `judge.py` (tries each different change once in a sandbox) | built; the whole chain ran on the development problems, on 2026-12-31 with the real model and real clusters (63 questions, 20 sandbox runs, id `dev-rehearsal`) |
| `live.py`, `livecluster.py` (block B and the planted wrong picks) | built; rehearsed on real clusters on 2026-12-31: 3 live runs and a planted wrong pick that was undone exactly |
| The 26 cases (`cases/<id>/`) | written; `reference_runs` in each `case.yaml` says which are proven on real clusters. c13 to c16 have no run in the sandbox |

## Commands

From the repository root. "Cluster" means kind clusters that the command creates and deletes.

| Step | Command | Touches |
|---|---|---|
| Print the plan: questions, runs, hours, money | `make e3` | nothing |
| Check the gates; prints the commands of the evaluation when they pass | `make e3 GATES=1` | nothing |
| How large a difference 12 cases can show | `VIRTUAL_ENV= uv run --project core python -m experiments.e3.power` | nothing |
| Freeze, step 1: write `frozen/assistant.yaml` from the last commit | `VIRTUAL_ENV= uv run --project core python -m experiments.e3.freeze` | nothing |
| Ask the questions that need no cluster | `… python -m experiments.e3.infer --run-id ID --models DIR [--cpus 0-7]` | the model |
| Try the changes | `… python -m experiments.e3.judge --run-id ID --lanes 5` (`--plan` only lists them) | cluster |
| Block B, live | `… python -m experiments.e3.live --run-id ID --models DIR [--case c17]` | cluster, the model |
| The planted wrong picks | `… python -m experiments.e3.live --run-id ID --planted --lanes 3` | cluster |
| Sheets for grading by hand | `… python -m experiments.e3.grade results/e3/final/ID` | nothing |
| The added test (PREREG E3, amendment of 2027-01-02, B): asks 80 questions, about 1.7 h | `… python -m experiments.e3.infer --run-id after-DATE --models DIR`, then `… python -m experiments.e3.judge --run-id after-DATE --lanes 4` | a model server, then kind clusters |
| Its tables into `results/summary/e3-added/` | `… python -m experiments.e3.after.compare results/e3/after/after-DATE results/e3/final/ID` | nothing |
| Tables into `results/summary/e3/` | `make summary`, or `… python -m experiments.summarize e3 results/e3/final/ID` | nothing |
| Tests | `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests/test_e3.py experiments/tests/test_e3_run.py` | nothing |
| The judge with the real runner on a stand-in cluster (1 minute) | the same with `E3_JUDGE=1` before it and `-k real_runner` after it | nothing |
| Check the cases: files, sources, the finding, the reference fixes | `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests/test_e3_cases.py` | nothing |
| The judge on a case, against a stand-in cluster (25 to 45 s per fix on Windows) | the same with `E3_JUDGE=1` before it and `-k "stand_in and c09"` after it | nothing |
| Reference runs of a case | `bash scenarios/remediate-matrix.sh --id ref-c09 c09`; put the run ids into `case.yaml` | cluster |
| Judge all reference runs again and write `cases/reference-runs.jsonl` (a test and the freeze gate read it) | `… python -m experiments.e3.reference DIR [DIR …]`; DIR holds the run directories | nothing |
| Snapshot of a case | `bash experiments/e3/snapshots.sh c09` | cluster |

`…` stands for `VIRTUAL_ENV= uv run --project core`.

**Run ids.** `e3-…` is the evaluation: every gate has to pass, and there is no way around them. There is one such id; the gates refuse a second. `dev-…` is a development run: it uses `dev/config.yaml` and the problems S1 to S14 of `dev/cases/`, never an evaluation case, and is never scored.

**Stopping.** Every program goes on where it stopped, with the same id. `infer` and `judge` can be stopped at any time. `live` ends after the run that is under way (Ctrl+C once), because a question that was asked live is never asked again.

## On the machine

One `Standard_D8as_v6` (8 CPUs, 32 GiB) with Ubuntu, Docker, and 128 GB of disk. It has to have, before the first command:

1. This repository at the freeze commit, with a clean tree, and `uv sync` done in `core/`.
2. `kubectl`, `helm`, and the `kind` versions that the testbed profiles name (`REQUIRED_KIND_VERSION`). `make doctor` says what is missing, and `make tools` installs the pinned ones.
3. The model file in one folder, under the name in `config.yaml` (4.7 GB). Every program checks its sha256.
4. The download cache for Docker Hub: `bash testbed/image-cache.sh up` and `export KP_IMAGE_CACHE=kubepulse-image-cache:5000`.
5. Nothing else that runs. A cluster named `kubepulse-…-fix1` that is there already stops `live` and `judge`.

**The order:** `live` first, because the offline questions of block B repeat what was asked there. Then `infer`, `live --planted`, `judge`. `live` and `judge` never run at the same time: both use the cluster names of lane 1, so that a change that names a node also fits the cluster in which it is tried.

**A rehearsal comes first,** before the freeze: the same commands with `--run-id dev-rehearsal`. It asks about 6 upgrade problems and 3 live ones, which takes about 3 hours.

## The freeze, in this order

1. Commit the cases with their right answers and the ids of their reference runs.
2. Commit the product code, the prompts, the rules and the programs here as they will be used. (The check of PREREG E3.4 is done; its result is in E3.12.) Run the rehearsal, and commit what it made necessary.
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
                         # with several entries of one action: `title`, an expression that only the wanted one fits
                         # `app_first: true`: the app is there before KubePulse is installed (amendment of 2027-01-02)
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
| `answers/…/<mode>-s<seed>.lost-<n>.json`, `….interrupted-<n>.*` | An answer that was lost, or during which the program was stopped, and that was asked again. Kept, counted, never scored |
| `answers/…/<mode>-s<seed>.audit.jsonl` | The questions as they were sent |
| `changes/<case>/<hash>.json` | Each different change as a fix file, as the sandbox got it |
| `verdicts/<case>/<hash>-<n>.json` | The `result.json` of one sandbox run (data-formats §7). It belongs to a change through `fix.sha256`. `<hash>-unusable.json`: the runner could not send the change, so there was no run |
| `live/<request>/<case>-s<seed>.json` | One live run of block B, below |
| `live/<request>/<case>-s<seed>.failed-<n>.json` | A live run that failed before the question was asked |
| `live/asked/<case>/` | What the first live run of the case asked about: `question.json`, `snapshot/`, `incident.json`. The offline questions of block B use it |
| `planted/<case>-<action>-<kind>-<n>.json` | One run with a planted wrong pick, the same form |
| `sessions.jsonl`, `logs/`, `live-logs/` | Every start of a program with the machine and the commit; what the scripts said |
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
- `approved_because` says why the script approved or did not. `not_seen: true`: KubePulse did not report the problem in time, so nobody was asked. `minutes` is the whole run.
- `note` is filled when something broke after the question. Such a run is never repeated.

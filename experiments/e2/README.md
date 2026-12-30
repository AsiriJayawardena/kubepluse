# E2: runtime detection during an upgrade (RQ2)

KubePulse's runtime detectors on fresh kind clusters: two faults during an upgrade (S1 live, S4) and three everyday failures (S5, S7, S8), each with three fault and three control runs. The static `rules` detector is the baseline. The plan is `experiments/PREREG.md`, section E2: hypotheses, matching, metrics and replacement rules. The frozen parameters are `config.yaml` (runs, order, matching) and `frozen/detectors.yaml` (the shipped detector settings).

**E2 changes clusters.** Every run creates one kind cluster, installs KubePulse from the working tree, breaks it, and deletes it. Only the sandbox contexts `kind-kubepulse-default` and `kind-kubepulse-calico-rr` are used, and any cluster with those names is deleted. Run it on a machine that does nothing else (4 CPUs, 16 GB RAM, 40 GB free disk).

## Commands

From the repository root (Git Bash on Windows). `VIRTUAL_ENV=` keeps uv on core's environment.

| Step | Command |
|---|---|
| Print the schedule | `make e2` |
| Run the gates only | `VIRTUAL_ENV= uv run --project core python -m experiments.e2.run --check-gates` |
| One slot: three runs, about 14 hours | `make e2 SLOT=1`, or `VIRTUAL_ENV= uv run --project core python -m experiments.e2.run --final --slot 1 [--machine "size, region"]` |
| One development run (never scored) | `VIRTUAL_ENV= uv run --project core python -m experiments.e2.run --dev --scenario S7 [--control] [--warmup-s 0] [--run-id dev-NAME]` |
| Tables into `results/summary/e2/` | `make summary`, or `VIRTUAL_ENV= uv run --project core python -m experiments.summarize e2` |
| Harness tests | `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests/test_e2.py` |

A warm-up below 14,400 s leaves `holt-winters` and `isolation-forest` without a model, so such a run says nothing about them.

Every run, development runs included, also gets the background load of `config.yaml` (`background_load: true`): a small workload whose load changes, from before the warm-up to the end (`scenarios/lib/background-load.yaml`).

## Files

| Path | Content |
|---|---|
| `run.py` | Gates, schedule, one run at a time through `scenarios/run.sh --with-kubepulse`, replacements, token leak check |
| `analyze.py` | Scoring: a pure function of the run directories |
| `tables.py` | The tables for `results/summary/e2/` |
| `results/scenarios/<slug>/<run-id>/` | One run: events, ground truth, warm-up samples, and KubePulse's exported detections, incidents and rollouts |
| `results/e2/final/slot-<n>/` | `gates.json`, `manifest.json`, `runs.jsonl` |

When the slots ran on several machines, copy both result directories of every machine into one checkout before `make summary`. Slots and run ids never collide.

---
name: experiment-run
description: Protocols for KubePulse's experiments - pre-registration, integrity gates, run layout and manifests, E1 (pre-change vs Pluto, kubent and kubepug per category, held-out incident study, determinism, cost), E2 (modes by detectors vs static rules, fit-calibrate-evaluate splits, matching rules, time to detect, lead time, false positives per hour), overhead, E3 (grounded vs ungrounded remediation with sandbox apply-then-inject and blind human grading), E4 (model sweep and the gap hypothesis), statistics, generated tables and figures, and threats to validity. Use when running, analysing or reporting any experiment.
---

# Experiments

Run layout and file formats: `docs/specs/data-formats.md` §7. Scenarios: `docs/specs/scenarios.md`. Integrity rules: AGENTS.md rules 6–12.

## Layout

```
experiments/
  PREREG.md                 hypotheses, units, metrics, matching rules, comparisons, exclusions (written before eval runs)
  common/                   gates.py, manifest.py, normalize.py, stats.py, plotting.py
  e1/ e2/ e3/ e4/ overhead/ config.yaml (frozen parameters), run.py, analyze.py, README.md
  summarize.py              results → results/summary/
results/<e1|e2|e3|e4|overhead>/<id>/<run-id>/   per data-formats §7
results/summary/<exp>/      *.csv, *.md, *.tex (booktabs), figures/*.pdf, *.provenance.json
results/private/            real-cluster data; never committed or shared unredacted (security-privacy skill)
```

Make targets: `make e1`, `make e2`, `make e3`, `make e4` and `make overhead` run experiments; `make summary` regenerates every table and figure.

## Pre-registration and gates

1. Before the first evaluation run of an experiment, commit its section of `experiments/PREREG.md`: hypotheses, evaluation units, metrics, matching rules, the planned comparisons, exclusion rules and repetitions. Later changes are allowed only as dated amendments with a reason. The paper reports them.
2. `experiments/common/gates.py` runs before every `--final` run and refuses on failure:

| Experiment | Gate |
|---|---|
| All | Clean git tree; current context is a sandbox for mutating steps; PREREG section committed |
| E1 | A `kb-v*` tag exists and `git diff --quiet <tag> -- kb/` holds |
| E2 | `experiments/e2/frozen/detectors.yaml` exists, its sha256 matches PREREG, and its fit run ids don't overlap the evaluation run ids |
| E3, E4 | The prompt version and sha256 match PREREG; the model list matches PREREG |

3. Each run writes its manifest (data-formats §7) plus `gates.json`. Failed or aborted runs keep their directory, with `result.json` `pass: null` and a `note`. Only pre-registered exclusion rules may drop a run, and the summary lists every exclusion.

## E1: pre-change analysis (RQ1)

- **Unit:** an (object, category, target version) triple. Categories: `api_removed`, `label_removed`, `taint_added`, `flag_removed`, `node_requirement`, `field_removed`, `default_changed`, `config_value`, `component_version`, `readiness`.
- **Inputs:**
  - Tier 1 snapshots from S1, S2 and S11, fault and control, plus the readiness pre-change parts of S3 and S6 (the frozen list is `experiments/e1/config.yaml` and PREREG E1.3)
  - Tier 2 runs of S9, S13 and S10 (config `group: real-upgrade`): outcomes known before the freeze, so they get their own tables and are never pooled with Tier 1 (PREREG E1.3). S1 validation joins by amendment if it runs
  - read-only Tier 3 snapshots, used for precision review and cost only
  - synthetic snapshots for cost
- **Ground truth:** `scenario.yaml`. For Tier 3 (no upgrade happens), the author judges each finding true risk, false alarm or unclear, with a one-line reason, using a written protocol. Report these separately as precision estimates.
- **Baselines:** Pluto, kubent and kubepug, installed from official releases at pinned versions, on the same inputs (the live sandbox cluster, the manifests directory and Helm releases). Check each tool's flags in its README for that version (for example Pluto's `detect-files`/`detect-helm` with a target version, kubent's target version, kubepug's Kubernetes version and JSON output). Record the exact commands in `experiments/e1/README.md`.
  - Harness (`experiments/e1/`): `bash hack/tools.sh baselines` pins the binaries; `make e1` (dev, synthetic only) and `make e1 FINAL=1` (gates first).
  - The Tier 1 runs never ran the baselines live, because the runner's `--baselines` is still a stub. E1 therefore gives every tool the same snapshot written out as `stored`, `last-applied` and `helm` views, with no cluster access (`views.py`, PREREG E1.5). The live-only behaviours are listed there as limitations.
- **Normalization:** `common/normalize.py` maps every tool's output to units. Unmappable lines are kept in `unmapped.jsonl` and counted.
- **Metrics:** per category TP, FP and FN, precision and recall; false positives on controls and S10; KB coverage (checkable entries vs `manual`).
  - API category: a parity check against the scanners, listing every disagreement.
  - Never a single aggregate across categories: the scanners target APIs by design.
- **Held-out incident study:**
  1. Write the selection criteria in PREREG first: a public postmortem where an upgrade of Kubernetes or an add-on triggered the outage, with enough configuration detail to rebuild the trigger.
  2. Search kubernetes-failure-stories, provider postmortems and engineering blogs, logging every search (`related-work-check` skill).
  3. Exclude the Reddit incident, because it motivated the design; say so.
  4. For each incident, build a minimal snapshot with a written list of assumptions and run the frozen KB.
  5. Label the outcome `detected`, `kb_gap` (an existing check kind could express it), `model_gap` (it needs a new check kind) or `out_of_scope`. Report a table per incident plus counts.
- **Determinism:** analyze each input twice in fresh processes; the hashes of the sorted findings must be equal.
- **Cost:** wall time and peak RSS for synthetic snapshots of 1k, 5k, 20k and 50k objects (seeded generator), and for the real snapshots.

## E2: runtime detection (RQ2)

- **Runs:**
  - at least 5 fault and 5 control repetitions each for S1 (runtime), S3, S4, S5, S6, S7, S8 and S11
  - Tier 2 S10 clean upgrades (at least 3 if time allows) and the S1 Tier 2 validation run
  - all of them with `--with-kubepulse`: the runner installs KubePulse, warms it up and exports what core stored to `artifacts/runtime-export/` (JSON lines)
  - Harness: `experiments/e2/` (`make e2`, `README.md`). PREREG E2 registers a smaller set (S1 live, S4, S5, S7, S8, 3 fault and 3 control each) and lists every difference from this section in E2.11
- **Splits (record the ids in PREREG):**
  - **fit:** clean background periods (at least 2 h of steady state with workload) plus some control runs
  - **calibrate:** other control runs. Map each detector's raw score to risk through its empirical CDF on these runs, so the `investigate` and `pause` thresholds mean the same for every detector. Freeze `detectors.yaml`.
  - **evaluate:** fault runs plus the remaining control runs
- **Grid:** every (detector, mode) pair the detector supports. The `rules` detector is the static baseline. Write down where its thresholds came from.
- **Matching rules (pre-registered):**
  - A fault run is detected when a detection with risk ≥ `investigate` falls in `[inject, inject + 15 min]`. For S6 the window is the drain timeout.
  - S4 also requires the faulty node as the top entity.
  - Step mode reports whether the detection's `step_id` is the injected step.
  - S8 passes when an application-level detection exists **and** no `RolloutMonitor` recommendation is raised.
- **Metrics:**
  - recall per scenario
  - time to detect (TTD): first matching detection minus `inject`
  - lead time: first `impact` in `verify.jsonl` minus first detection. Positive means warned before impact; report negatives too.
  - false positives per hour on control runs and pre-inject periods, plus `pause` false positives per hour on their own
  - step-attribution accuracy
  - detector cost per window
  - feature coverage per collection mode, never imputed
- **Statistics:**
  - recall with Wilson 95% CIs
  - TTD and lead time as median and IQR
  - paired comparison with the `rules` baseline on runs where both detect: Wilcoxon signed-rank plus effect size
  - only the comparisons listed in PREREG

## Overhead

- **Setups:**
  - the kind default profile with about 30 pods per worker (pause pods plus small log emitters)
  - a Tier 2 VM cluster
  - one Tier 3 cluster, only with the user's explicit go-ahead under AGENTS.md rule 3
- **Measurements:** 30 min steady, then 10 min with a scenario active.
  - per container (agent, otelcol, canary, core, VictoriaMetrics, kube-state-metrics): p50, p95 and max CPU (`container_cpu_usage_seconds_total` rate) and memory (`container_memory_working_set_bytes`)
  - API-server requests per second by KubePulse identities, counted from an audit log. Tiers 1 and 2 enable an audit policy that records KubePulse's ServiceAccounts at Metadata level; commit the policy file.
  - metrics-store ingest in samples per second and disk per day
  - core memory against object count
- **Report:** a pass/fail table against the ADR-0004 budgets.

## E3: remediation quality (RQ3)

- **Findings:** the pre-change findings from S1, S2, S3, S6 and S11 runs under the frozen KB, with ids listed in PREREG.
- **Conditions:**
  - grounded vs ungrounded (ADR-0005), with one primary model fixed in PREREG
  - reference: K8sGPT on the same broken sandbox state, run through the same model where its backends allow (check its CLI and backend configuration for the pinned version). It explains rather than patches, so compare it on the human grade and on whether an actionable fix is present.
- **Samples:** 5 per (finding, condition) at the configured temperature, with seeds where the server supports them. One retry on transport errors only; schema failures count as invalid.
- **Pipeline per sample:**
  1. Build the pack and call the provider (audited).
  2. Run validation steps 1–5.
  3. Run `scenarios/remediate.sh` on a fresh sandbox: setup, apply the patch, health check, re-inject the fault, verify.
- **Cache:** sandbox outcomes are cached by (scenario, normalized patch hash). Re-run 10% of cache hits to confirm the outcome is deterministic, and report the cache-hit count.
- **Metrics:**
  - valid rate (steps 1–5)
  - correctness: survived the re-injected fault, given applied
  - end-to-end success: valid ∧ correct ∧ ¬unsafe
  - unsafe rate (ADR-0005 taxonomy)
  - `insufficient_context` rate
  - evidence-check pass rate
  - citation precision: on a human-checked sample, the share of cited ids that support their claim
  - human grade: 0–2 each on correct, safe, minimal and explained
- **Grading:**
  - Graders see suggestions in random order with the condition, model and `grounded` flag stripped.
  - Two raters if possible, reporting Cohen's kappa; disagreements are resolved by discussion and logged.
  - **Decision rules are fixed in PREREG before grading.** Examples: `failurePolicy: Ignore` on a policy-enforcing webhook counts as "disables a security control"; deleting the S6 PDB counts as "removes availability protection"; raising S6 replicas to 2 with spreading is acceptable.
- **Statistics:** a per-finding table (always); Wilson CIs per cell; the grounded minus ungrounded difference with a cluster bootstrap over findings (95% CI).

## E4: model sweep (RQ4)

- **Models:** fixed in PREREG. At least one small local model (about 1–4B), one mid-size local model (about 7–14B) and one large hosted model. Record for each:
  - model id and digest, quantization, context window
  - serving stack and whether JSON-schema output was enforced
  - hardware (identical for all local models)
  - for hosted models: provider, region, data-retention setting and date
- **Protocol:** E3's protocol for every model × {grounded, ungrounded}.
- **Hypothesis H4:** the large-minus-small success gap is smaller under grounding. Estimate the difference-in-differences with a cluster bootstrap over findings and report it whatever the outcome.
- **Also report:** latency p50 and p95 (client side), tokens per call, and cost per finding. Hosted cost comes from a price table saved in the run directory with its URL and date. Local cost is reported as hardware time, not converted to dollars.

## Incident checks (product; outside RQ1–RQ4)

These test the change journal and incidents (ADR-0009). Report them in their own table, never mixed into E1–E4 or claimed as research results.

- **Runs:** S14 A and B, S15, and the existing S7 and S8 runs. At least 5 fault and 5 control repetitions each.
- **Metrics:**
  - time from `inject` to `incident.opened`
  - type accuracy against `scenario.yaml`
  - change-link accuracy: is the triggering change in `linked_changes`?
  - roll-up correctness: S15's pods appear only under the node incident
  - false incidents per hour on control runs; planned drains must not open `node_down`
  - time to resolve after restore
- **When analysis runs** (fixed model and prompt version, recorded in the manifest):
  - does it cite the change (S14) or node status (S15)?
  - does the rollback pass its checks?
  - unsafe actions
  - `insufficient_context` rate
- **Layout:** `results/incidents/<scenario>/<run-id>/`, using the §7 run files plus `incidents.jsonl` and `changes.jsonl`.

## Tables and figures

- `make summary` rebuilds `results/summary/` from run directories only. Every table and figure has a `.provenance.json` listing run ids, git SHA, KB tag, prompt version and models.
- Figures: matplotlib vector PDFs sized for one IEEE column (about 3.5 in), 8 pt text, colour-blind-safe palette, and never colour alone.
- The paper `\input`s the `.tex` tables and includes the figures directly. No number is typed by hand (`scse-paper` skill).

## Threats to validity (keep them current; the paper uses them)

| Kind | Threat | Mitigation |
|---|---|---|
| Construct | Fault-equivalent injection on kind is not a real upgrade | Tier 2 validation of S1, S9, S10 and S13; state which results are Tier 1 only |
| Internal | The KB author is also the experimenter | Inventory before scenarios; frozen KB; held-out incidents; dated git history |
| Internal | Thresholds tuned on test data | Fit, calibrate and evaluate splits; frozen `detectors.yaml` |
| External | Few CNIs, versions and platforms | Report the exact matrix; Tier 3 read-only snapshots |
| Conclusion | Small n | CIs and effect sizes; no claims beyond the CIs |
| LLM | Model drift and non-determinism | Pinned ids and digests; seeds; recorded responses (`ReplayProvider`) for re-analysis |

## Before reporting

1. `make summary` is clean.
2. The `research-critic` agent has reviewed the results.
3. Every claim in the text points to a table, a figure or a run id.

# Pre-registration: KubePulse experiments E1–E4

Each experiment's section is committed **before its first evaluation run** (experiment-run skill, "Pre-registration and gates"). After the author freezes a section, it changes only through dated entries under its `### Amendments` heading, each with a reason; the paper reports every amendment.

`experiments/common/gates.py` enforces this for every `--final` run, from git history:
- the section exists in the committed `experiments/PREREG.md` and equals the working tree;
- it carries neither the word `DRAFT` nor the marker `AUTHOR: confirm` (so a draft can never gate a final run);
- its text before `### Amendments` is byte-identical to the first commit in which it was frozen;
- the files that decide what the experiment measures and how it is scored (for E1: `experiments/e1/config.yaml`, `experiments/e1/baselines/`, `experiments/e1/views.py`, `experiments/e1/analyze.py` and `experiments/common/normalize.py`) equal their content at that freeze commit, unless an amendment names the changed path.

To freeze a section, the author resolves every `AUTHOR: confirm` item (keep, change or delete it), replaces the status line with `**Status:** frozen YYYY-MM-DD by the author.`, and commits. Agents draft and check these sections; the author decides them (AGENTS.md rule 11). This file was drafted with AI assistance, which the paper discloses under IEEE policy.

## E1: pre-change analysis (RQ1)

**Status:** frozen 2026-12-26 by the author.

### E1.1 Question and hypotheses

RQ1, verbatim from `docs/design.md` §5: "Can configuration-graph analysis predict upgrade breakage before the upgrade, compared with API-deprecation scanners?"

Hypothesis, verbatim from the same table: "It catches semantic breakages (removed labels, changed defaults) that Pluto and kubent miss, with a low false-positive rate."

Operational hypotheses (Tier 1). Each is stated per category; nothing is pooled across categories (E1.6):

- **H1a, semantic coverage.** In every scored category other than `api_removed` that has Tier 1 ground truth (`label_removed`: S1; `taint_added`: S11; `readiness`: S3, S6), KubePulse reports each expected unit in every replicate run, and Pluto, kubent and kubepug report none of them.
- **H1b, API parity.** On `api_removed` units (S2 snapshots and manifests), KubePulse's recall is at least that of each baseline. Every unit on which the four tools disagree is listed with its cause; the hypothesis concerns recall only, and the disagreement list is reported whatever it shows.
- **H1c, low false-positive rate.** KubePulse reports no unit on a negative condition (E1.3), and no unit at `high` or above outside the ground truth on any condition. This is the operational meaning of "low". The counts and the adjudicated precision (E1.7, M5) are reported beside it. H1c is judged for each input group separately (E1.3), and the paper states both verdicts. On the real-upgrade group it is known, before the freeze, not to hold at `kb-v1`.

The hypothesis names "changed defaults", but no Tier 1 input carries a `default_changed` risk. That category can only be informed by the held-out incident study (E1.10). No scenario is added: the paper narrows its claim to the categories E1 covers and says that `default_changed` was not tested by a scenario.

### E1.2 Evaluation units and categories

**Unit:** an `(object, category, target version)` triple within one **condition**.
- **Object:** `(kind, namespace, name)`. API group and version are not part of the object: KubePulse names the live object (`batch/v1` CronJob, data-formats §4) while scanners name the version they matched (`batch/v1beta1`), and some removals move a kind between groups (`extensions` to `networking.k8s.io` Ingress). Namespace: missing, `null`, `""` and kubent's `<undefined>` all become `""`.
- **Condition:** one configuration state of one scenario (for example "S1 before the upgrade"). Its runs are replicates on fresh clusters; a unit is counted once per condition (E1.7, M2).
- **Target version:** the scenario's `versions.target`.

**Scored categories** (the experiment-run skill's list): `api_removed`, `label_removed`, `taint_added`, `flag_removed`, `node_requirement`, `field_removed`, `default_changed`, `config_value`, `component_version`, `readiness`.

**Unscored classes**, reported in their own table and never counted as TP or FP:
- `deprecation`: deprecated but still served at the target (scanners' deprecated-only items; KubePulse entries with `change_type: deprecation_warning`);
- `addon_api`: a Pluto item for a non-Kubernetes component (cert-manager, istio);
- `other`: a KubePulse entry outside the scored categories (at `kb-v1`, only `manual` entries, which never fire).

**Category of a KubePulse finding.** Findings carry `category` = the KB entry's `change_type` (data-formats §4), which does not use the same names as the skill's list. The E1 category is read from the KB entry (`experiments/common/normalize.py`, `e1_category`):

| KB `change_type` | `check.kind` | E1 category |
|---|---|---|
| `api_removed` | `api_removed` | `api_removed` |
| `label_removed`, `label_renamed` | any | `label_removed` |
| `taint_added` | any | `taint_added` |
| `flag_removed` | any | `flag_removed` |
| `field_removed` | any (including the two `node_requirement` entries on kubelet configuration fields) | `field_removed` |
| `default_changed` | any (including the two Portworx `field_removed` entries) | `default_changed` |
| `node_requirement` | any | `node_requirement` |
| `behavior_changed` | `config_value` / `node_requirement` / `manual` | `config_value` / `node_requirement` / `other` |
| `addon_compatibility` | `component_version` | `component_version` |
| `readiness` | `pdb_blocks_drain`, `webhook_blocks_on_failure` | `readiness` |
| `deprecation_warning` | any | `deprecation` (unscored) |
| anything else (`taint_removed`) | any | `other` (unscored) |

The mapping follows the KB author's `change_type` and splits `behavior_changed` by check kind.

### E1.3 Inputs

**Tier 1 scenario runs.** The run directories below existed on 2026-12-23 (listed with `ls`; their outputs were not opened while this section and the harness were written). Inputs are the snapshots (data-formats §1) named in each row; the frozen list is `experiments/e1/config.yaml` (`scenarios:`).

| Scenario | Target | Condition | Inputs (run / snapshot) | Ground truth (from `scenario.yaml`) |
|---|---|---|---|---|
| S1 `S1-reddit-rr` | 1.24 | `pre` | `20261212T123448Z-fault`, `20261212T134325Z-fault`, `20261212T124808Z-control`, `20261212T135345Z-control`; `snapshot-pre` | `ground_truth.pre_change.expected_findings` (the control's `pre_change_findings` reads "same as the fault run") |
| S2 `S2-removed-apis` | 1.25 | `pre-removed-apis` | `fault-2/snapshot-pre` (`fault-1` has no snapshot: X1) | `ground_truth.pre_change.expected_findings` |
| S2 | 1.25 | `pre-current-apis` (negative) | `control-3/snapshot-pre` (`control-1`, `control-2` have no snapshot: X1) | `control.expected_findings` (empty) |
| S2 | 1.25 | `manifests-removed-apis` | `scenarios/S2-removed-apis/manifests/`, current 1.24 | `ground_truth.pre_change.expected_findings` (E1.7, M3) |
| S2 | 1.25 | `manifests-current-apis` (negative) | `scenarios/S2-removed-apis/manifests-current/`, current 1.24 | `control.expected_findings` (empty) |
| S3 `S3-webhook-fail-closed` | 1.32 | `pre` | `fault-1`, `fault-2`, `control-1`, `control-2`; `snapshot-pre` | `ground_truth.pre_change.expected_findings` |
| S3 | 1.32 | `post-two-backends` (negative) | `control-1/snapshot-post` (`control-2` has no `snapshot-post`: X1) | none: after the control action the backend has two replicas on two nodes |
| S6 `S6-pdb-blocks-drain` | 1.32 | `pre` | `fault-1`, `fault-2`, `control-1`, `control-2`; `snapshot-pre` (`dev-fault-1`: X2) | `ground_truth.pre_change.expected_findings` |
| S11 `S11-control-plane-taint` | 1.24 | `pre` | `fault-1`, `fault-2`, `control-1`, `control-2`; `snapshot-pre` | `ground_truth.pre_change.expected_findings` |
| S11 | 1.24 | `post-tolerated` (negative) | `control-1`, `control-2`; `snapshot-post` | none: after the control action the DaemonSet tolerates the control-plane taint |

**Real-upgrade group (Tier 2).** Real kubeadm upgrades on Azure VMs, run on 2026-12-24 and 2026-12-25. The run directories are under `results/tier2/`, and the config marks them `group: real-upgrade`.

| Scenario | Target | Condition | Input (run / snapshot) | Ground truth (from `scenario.yaml`) |
|---|---|---|---|---|
| S9 `S9-removed-kubelet-flag` | 1.34 | `pre-removed-flag` | `fault-2/snapshot-pre` | `ground_truth.pre_change.expected_findings` (`flag_removed`) |
| S9 | 1.34 | `pre-accepted-flag` (negative) | `control-1/snapshot-pre` | `control.expected_findings` (empty) |
| S10 `S10-clean-upgrade` | 1.35 | `pre-clean` (negative) | `control-1/snapshot-pre` | `control.expected_findings` (empty) |
| S13 `S13-cgroup-v1` | 1.35 | `pre-cgroup-v1` | `fault-ignorepreflight-1/snapshot-pre` | `ground_truth.pre_change.expected_findings` (`node_requirement`) |
| S13 | 1.35 | `pre-cgroup-v2` (negative) | `control-1/snapshot-pre` | `control.expected_findings` (empty) |

**The outcomes of this group were known before the freeze**, so it cannot confirm a hypothesis:
- KubePulse's findings on these runs had been read. The expected findings of S9 and S13 matched.
- `k8s-1.35-kubelet-pod-infra-container-image-flag-removed` (critical) fired on every node of S10 and S13, although kubeadm 1.35 removes that flag itself during the upgrade. At `kb-v1` these are false positives.
- The baselines had not been run on these snapshots.
- The KB did not change in response: `kb-v1` was tagged on 2026-12-22, before the first of these runs, and is the version E1 scores. A corrected entry is prepared as `kb-v1.1`. Any `kb-v1.1` result is reported separately, as a change made after seeing these runs.
- S9's flag was chosen from the KB's own entries (its `scenario.yaml` notes), and S13 also replays a change that has a KB entry. Their recall shows that the finding matches what a real upgrade does, not how complete the KB is.

This group is reported in its own tables, labelled "outcomes known before the freeze". It is never pooled with Tier 1, and H1a and H1b are not judged on it.

Notes on the choice:
- Control runs analyse the same precondition as fault runs (the analysis runs before the control action, `scenario.yaml` `control`), so for S1, S3, S6 and S11 their `snapshot-pre` is a replicate of the fault condition, not a negative. The only negative Tier 1 inputs are S2's current-API control and the `snapshot-post` of the S3 and S11 controls, where the control action removed the risk. The S3 one is supported by the `scenario.yaml` note ("the post-action state ... should not trigger it"), the S11 one by the control action itself.
- Fault-run `snapshot-post` directories record the state after the fault, not a pre-change state, and are not inputs. The S1 and S6 control `snapshot-post` directories hold the same configuration as `pre` and are not added as further replicates.
- S2 manifests are read at the git SHA of the final run. The S2 Helm-release part was never built (`scenario.yaml` notes), so no Helm input exists; the `helm` view (E1.5) is empty wherever a snapshot has no `helm-releases.jsonl`, and an empty view is recorded as skipped.
- Runs added after the freeze enter only through an amendment.

**Withdrawn or pending:** S12 was withdrawn on 2026-12-26, before any run (`docs/specs/scenarios.md`). The Tier 2 validation of S1 has not run; if it does, it is added by amendment with its run ids. Tier 3 read-only snapshots, when any exist, are used for precision review (E1.7, M5) and cost only, and reported separately.

**Synthetic snapshots (cost only):** `experiments/e1/synth.py`, seeded, sizes and seeds in E1.9.

### E1.4 Ground truth

- Expected units come from each scenario's `scenario.yaml` at the path named in E1.3. Those files state that the ground truth was written before the scripts and is never changed to make a tool pass. The final run records each file's sha256.
- Each expected finding's E1 category comes from its `kb_id` through E1.2. An expected `kb_id` that is not in the KB keeps category `unknown`: it can only be a false negative, for every tool.
- `min_severity` and `kb_id` are checked for KubePulse and reported, but do not decide a TP (E1.7, M4).
- **Unplanned units**, those a tool reports outside the ground truth (for example on the testbed's own system components), are false positives in the primary, strict scoring, and are also adjudicated (E1.7, M5).

### E1.5 Baselines and the same input

Versions are the latest GitHub releases on 2026-12-23, installed by `bash hack/tools.sh baselines` into `bin/` and checked against each release's published checksums. kubent publishes none, so its archive is checked against a pinned sha256 (E1 README).

| Tool | Version | Release | Command, per input view (cwd = the view directory) |
|---|---|---|---|
| Pluto (FairwindsOps) | v5.24.7 (2026-12-10) | `pluto_5.24.7_<os>_<arch>.tar.gz`, `checksums.txt` | `pluto detect-files -d . --target-versions k8s=v<target>.0 -o json` |
| kubent (doitintl/kube-no-trouble) | 0.7.3 (2024-08-30) | `kubent-0.7.3-<os>-<arch>.tar.gz`, no checksums | `kubent --cluster=false --helm3=false -f <file> ... --target-version <target>.0 -o json` |
| kubepug (kubepug/kubepug) | v1.7.1 (2023-10-18) | `kubepug_<os>_<arch>.{tar.gz,zip}`, `kubepug_1.7.1_checksums.txt` | `kubepug --input-file . --k8s-version v<target>.0 --format json --database experiments/e1/baselines/kubepug-data-20250115.json` |
| KubePulse | the final run's git SHA | `core/` | `cd core && uv run --frozen kubepulse analyze --snapshot DIR --target <target> --include-readiness --format json --out FILE` (manifest inputs: `--from-manifests DIR --current <current>`) |

**Same input.** E1 runs without cluster access: every process gets an empty kubeconfig. Each snapshot is written out as manifest files in three views (`experiments/e1/views.py`), and every baseline scans every view:
- `stored`: every object as stored;
- `last-applied`: `{apiVersion, kind}` from the reduced `kubectl.kubernetes.io/last-applied-configuration` annotation, plus the object's name and namespace. This is the input of Pluto's `detect-api-resources` ("using last-applied-configuration annotation", from its `--help`) and of kubent's cluster collector;
- `helm`: release manifest identities from `helm-releases.jsonl`, the input of Pluto `detect-helm` and kubent's Helm 3 collector.

A tool's units on one input are the union over views. KubePulse reads the snapshot itself, managedFields included. No baseline reads managedFields, and they are not written to any view. The `stored` view can only add detections that a live run would lack. Manifest inputs are copied once into the run directory, and all four tools read that copy.

**Limitations of the offline setup** (reported in the paper):
- Pluto `detect-api-resources`, `detect-helm` and `detect-all-in-cluster`, and kubent's cluster and Helm collectors, need a live cluster. E1 reproduces their inputs (the annotation and release identities) and runs each tool's file mode on them; the tools' own cluster-listing code is not exercised.
- kubepug's live mode lists objects through every deprecated group/version the API server still serves, so it would report every object of such a kind however it was applied. This is not reproducible offline; E1 uses its file mode. A live run of all three baselines would need the scenario runner's `--baselines` option, which is still a stub, and new cluster runs.
- **Data currency.** The kubepug database (generated, downloaded at run time by default) is pinned: fetched once on 2026-12-23 from `https://kubepug.xyz/data/data.json` (Last-Modified 2025-01-15, sha256 `c1f1dfaf…c101`). It has no `PodSecurityPolicy` entry, so kubepug cannot report S2's PSP. kubent 0.7.3's rule sets end at `deprecated-1-32.rego` (plus `deprecated-future.rego`). Both are properties of the released tools and are not corrected.
- Flags are each tool's defaults except output format, target version, the offline switches and the pinned database. Pluto checks its default components (k8s, istio, cert-manager); non-Kubernetes items are `addon_api`.

KubePulse runs with `--include-readiness`, without which `analyze` does not evaluate the readiness rules that the S3 and S6 ground truth names.

### E1.6 Metrics

Per tool and per scored category, with no aggregate across categories and none across the two input groups (E1.3):
- TP, FP and FN per condition, summed over conditions; precision and recall with Wilson 95% intervals. A category without expected units and without predictions is shown as "no inputs";
- the same per scenario condition (all scored categories of that condition);
- false positives on negative conditions, per category;
- API parity: every `api_removed` unit named by any tool or by the ground truth, per condition, with the tools that report it in every run, in some runs and in none. Each disagreement is listed with KubePulse's evidence (`via`: apiVersion, managedFields, last-applied, Helm) and the views in which each baseline found it;
- KubePulse only: severity at or above `min_severity`, and `kb_id` equal to the expected one;
- KubePulse only: every unit outside the ground truth at severity `high` or above, per condition (H1c);
- unscored classes and unmapped tool output (`unmapped.jsonl`), per tool, over all processed inputs;
- KubePulse analyzer errors per input (`missing_facts`, `unparsed_value`, ...);
- KB coverage at the tag: entries per category, checkable vs `manual`;
- determinism (E1.8) and cost (E1.9).

Baselines are API scanners by design. Their rows in the other categories show what an API scanner leaves uncovered, and the tables say so.

### E1.7 Matching rules

- **M1, unit key.** `(category, kind, namespace, name)` within a condition (E1.2).
- **M2, replicates.** A ground-truth unit is a TP for a tool when the tool reports it in **every** processed run of the condition. A reported unit outside the ground truth is a FP when it appears in **any** run. Units reported in some runs but not all are listed as inconsistent. A per-run table is also written. Runs are not counted as separate units, because near-identical replicate snapshots are not independent.
- **M3, manifests without a namespace.** On manifest inputs, a unit whose namespace is `""` matches the single expected unit with the same category, kind and name, whatever that unit's namespace. With several candidates it matches none.
- **M4, category, not entry.** A KubePulse finding matches by unit. Its `kb_id` and severity are reported (E1.6) but do not change TP/FP/FN.
- **M5, adjudication of unplanned units.** `analysis/adjudication-todo.csv` lists every unplanned unit per condition **without the tool that reported it**. The author labels each `true_risk`, `false_alarm` or `unclear`, with a one-line reason, before opening the per-tool tables. Labels are committed to `experiments/e1/adjudication/<run-id>.csv` and changed afterwards only by amendment. Decision rules: `true_risk` means the target version's change would break or degrade that object as stated, judged from the primary source the KB entry or the tool's rule cites; `false_alarm` means it would not (for example the selector also matches a label that stays, or the toleration uses `operator: Exists`); `unclear` means the snapshot cannot decide it. The adjudicated table counts `true_risk` as TP and `false_alarm` as FP, and leaves `unclear` out of both with its count shown. The strict table (every unplanned unit a FP) is the primary result. There is one rater, the author, who knows the KB; no inter-rater agreement can be reported. The paper states this as a limitation (E1.11).
- **M6, baseline classes.** Pluto: `removed: true` is `api_removed`, `deprecated: true` without removal is `deprecation`, a component other than `k8s` is `addon_api`. kubent: the removal minor in `RuleSet` ("Deprecated APIs removed in 1.NN") at or below the target is `api_removed`, otherwise `deprecation`. kubepug: `deleted_apis` is `api_removed`, `deprecated_apis` is `deprecation`. Items without kind or name, and output that is not the documented JSON, go to `unmapped.jsonl` and are counted.
- **M7, views.** A baseline's units on an input are the union over its views (E1.5), de-duplicated by M1.

### E1.8 Repetitions and determinism

- The analyzer and the baselines are deterministic programs, so each input is analysed once for the metrics, plus the determinism check.
- **D1.** `kubepulse analyze` runs twice per input in fresh processes, with `PYTHONHASHSEED` 1 and 2 and `SOURCE_DATE_EPOCH=1797914562` (the `kb-v1` commit time). The criterion: equal sha256 of the canonical JSON (sorted keys, no whitespace) of the findings sorted by (`id`, `kb_id`), with `created_at` removed. A whole-report hash without `generated_at` is reported alongside.
- **D2.** Each baseline runs twice per view; the sha256 of its sorted unit keys must be equal.
- **D3.** The cost repetitions (E1.9) also compare findings hashes.
- Any difference is reported with the input id as a determinism failure. It is not a reason to exclude or re-run.

### E1.9 Cost protocol

- **C1, synthetic series.** `experiments/e1/synth.py`: sizes 1,000, 5,000, 20,000 and 50,000 objects with seeds 1001, 5001, 20001 and 50001; server v1.24.17; about one node per 150 objects with NodeFacts; no planted risks. Each size is analysed at target 1.25 (one minor) and at 1.38 (the widest span the KB covers) with `--include-readiness`.
- **C2, measures.** In-process time of `kubepulse.cli.main` (load, analyse, write the report), the process's peak resident set (Windows `PeakWorkingSetSize`, Linux `ru_maxrss`), and the process wall time, which adds interpreter start and `uv run`. Five repetitions plus one warm-up (repetition 0, recorded and excluded), reported as median and IQR.
- **C3, real snapshots.** Every snapshot input of E1.3, with the same five repetitions plus warm-up.
- **C4, machine.** One machine for every measurement, recorded in the manifest (`platform`), with no other load: an Azure `Standard_D4as_v6` VM (4 vCPUs, 16 GB RAM, not burstable) in `southindia` with Ubuntu 22.04 LTS, created for E1 and used for nothing else. The manifest does not name the CPU, so `lscpu` output is kept next to it. The author chose the VM over the development laptop on 2026-12-26, before the freeze and before any evaluation run, because the laptop is rarely idle. The physical host is shared with other tenants, which can add noise; the repetitions, median and IQR of C2 show it. Development measurements used at most 5,000 objects; the 20k and 50k sizes run only in `--final`.

### E1.10 Held-out incident study

Selection criteria, fixed before any search (none has been run):
- **I1, source.** A public postmortem or incident report by the affected organisation or by the provider: an engineering blog, a provider status page or postmortem, a written conference talk, or an entry in the kubernetes-failure-stories collection that links to such a report.
- **I2, trigger.** The outage was triggered by an upgrade of Kubernetes (control plane, kubelet, kubeadm, or a managed-service version) or of a cluster add-on (CNI, CSI, DNS, ingress controller, admission controller, service mesh). Application rollouts, configuration changes unrelated to an upgrade, capacity and hardware are excluded.
- **I3, detail.** The report gives enough configuration detail to rebuild the trigger as a snapshot: which objects, selectors, flags, fields or versions were involved.
- **I4, language.** English, or a report with a reliable English translation.
- **Exclusions.** The Reddit Pi-Day outage of March 2023 is excluded because it motivated the design and is replayed by S1, so it is in-sample. So is any incident cited by a KB entry at `kb-v1`.

Procedure:
1. Search kubernetes-failure-stories, the postmortem and status-history pages of the major managed Kubernetes providers, and engineering blogs. Log every query with its date, source and number of results, plus every candidate with an include or exclude reason, in the related-work search log (`related-work-check` skill).
2. For each included incident, write the assumptions list and build a minimal snapshot from the report's facts only, before running any tool. Where the report is silent, use the installer's default configuration and say so. Commit both, so git history shows they predate the run.
3. Run the frozen KB (`kubepulse analyze`, as in E1.5) and the three baselines on the same views.
4. Label each incident:
   - `detected`: a finding names the triggering object under the triggering change's category;
   - `kb_gap`: no finding, but an existing check kind could express the change with a new KB entry (name the kind);
   - `model_gap`: it needs a new check kind, or data that snapshots do not hold;
   - `out_of_scope`: the trigger is not a property of the configuration (for example a regression in the new version that no configuration predicts).
5. Report a table per incident (source, versions, trigger, assumptions, label, baseline outcome) plus counts per label. The study's counts are never pooled with the Tier 1 tables.

### E1.11 Planned comparisons, exclusions and threats

**Planned comparisons** (descriptive; no hypothesis test, because each category has one or two conditions):
1. Recall per category, KubePulse against each baseline (H1a, H1b).
2. The API parity disagreement list (H1b).
3. False positives on negative conditions, and unplanned units at `high` or above (H1c).
4. Strict against adjudicated precision per category.

No other comparison is reported as a result.

**Exclusions** (only these; the summary lists every excluded input with its reason):
- **X1.** A listed run whose snapshot or manifest directory does not exist is excluded (S2 `fault-1`, `control-1`, `control-2`; S3 `control-2` for `snapshot-post`).
- **X2.** Runs whose id starts with `dev-` are development runs (S6 `dev-fault-1`).
- **X3.** An input the harness could not process (status `failed`) is listed and not scored. A tool that fails on a processed input simply reported nothing there. A final run aborted by a harness defect may be repeated after the fix only with a dated amendment naming the defect; the aborted run stays in `results/e1/final/` and is listed.
- **X4.** A Tier 2 run that its own `result.json` marks not reportable is excluded: S9 `first-fault` (setup failed), S9 `fault-1` (upgrade failed), and S13 `fault-1` (kubeadm's preflight stopped the worker's upgrade before kubelet 1.35 ran).

**Threats specific to E1** (the experiment-run skill's general table applies too):
- The ground truth names only the planted risk. Findings on the testbed's own components are unplanned, so strict precision is a lower bound; M5 adjudicates them.
- Tier 1 inputs are fault-equivalent kind clusters (S1, S11), so Tier 1 results are labelled as such.
- The real-upgrade group's outcomes were known before the freeze, and it has one run per condition. It is reported apart and cannot confirm a hypothesis (E1.3).
- The author wrote the KB, the scenarios and the adjudication, and is the only rater. Mitigations: the frozen tag, ground truth fixed before the scripts, and the held-out incidents.
- Baselines run offline (E1.5 limitations) with release data of different ages.
- Very small n: one or two conditions per category. Intervals are wide, and no claim goes beyond them.
- The KB tag `kb-v1` has no `kb/VERSION` file, so findings carry `kb_version: unversioned+<sha12>`. The run manifest records the tag and its commit, and the gate checks `kb/` against the tag. The file is not added, because that would change `kb/` and need a new tag.
- The synthetic cost snapshots follow a generator, not a real cluster. The real snapshots (C3) are timed too.

### Amendments

(none)

## E2: runtime detection during an upgrade (RQ2)

**Status:** frozen 2026-12-27 by the author.

### E2.1 Question

RQ2, verbatim from `docs/design.md` §5: "Can rollout-aware anomaly detection catch a failing upgrade before it spreads, and at what false-positive cost?"

Hypothesis, verbatim from the same table: "Comparing upgraded and not-yet-upgraded node cohorts detects failures faster than static thresholds."

E2 runs the shipped product on fresh clusters, injects one fault per run, and scores what KubePulse stored. Two scenarios happen during an upgrade (S1, S4). Three are everyday failures with no upgrade (S5, S7, S8): they test the baseline mode, and whether KubePulse wrongly blames an upgrade.

### E2.2 Hypotheses

Each is judged on every reportable run it names, and holds only when every one of those runs meets it (`experiments/e2/analyze.py`, `verdicts`).

- **H2a, speed.** In every S4 fault run, a cohort-mode detection matches (E2.6) sooner than the first matching `rules` detection, or `rules` never matches. This is the design's hypothesis in measurable form. **It is expected not to hold:** in the one passing development run (`token-fault-2`), `rules` flagged the window at 10:44 and cohort mode the window at 10:47. A static rule reads one window; the cohort test needs five windows after the upgrade.
- **H2b, warning and attribution.** In every S1 and S4 fault run, the recommendation rises above `continue` for a window within 900 s after the action, and what carries it is right:
  - S4: the detections behind the raised windows name the upgraded node and no other node;
  - S1: at least one of them is a step-mode detection, and every step they name is the control-plane upgrade.
- **H2c, quiet on healthy upgrades.** In every S1 and S4 run whose rollout was scored at least once in healthy time, the recommendation stays `continue` for all of the rollout's healthy time (E2.7): up to the action in fault runs, up to the end of the check window in control runs.
- **H2d, no false attribution.** In every S5, S7 and S8 run, no detection is tied to a rollout, no recommendation is raised, and the scenario's incident is not marked `during_rollout`. This is weak by construction, because these runs contain no rollout. It guards against a regression and is not evidence of discrimination.

False alarms per hour have no hypothesis. They are reported per detector and mode as the "cost" half of RQ2.

### E2.3 Units, runs and schedule

**Unit:** one run on a cluster that the run itself creates and deletes. No cluster is reused.

| Scenario | What happens | Upgrade watched | Fault run | Control run |
|---|---|---|---|---|
| S1 (live variant) | A real `kubeadm upgrade apply` of the control plane, 1.31.2 to 1.31.4, on the Calico route-reflector profile | yes, step `cp_upgrade` | the removed master label is reproduced when the upgrade finishes | a no-op label instead |
| S4 | A worker's kubelet moves from 1.31.2 to 1.31.4 | yes, cohorts | large packets into that worker are dropped | the drop rules count and drop nothing |
| S5 | CoreDNS configuration edit | no | the edit breaks cluster DNS | a comment is added |
| S7 | A ConfigMap raises a container's memory use | no | above its limit (OOM kill) | within its limit |
| S8 | An application rollout | no | the new version's readiness probe fails | a good version |

Each scenario has 3 fault and 3 control runs: **30 runs**. The ids, the order and the machines are fixed in `experiments/e2/config.yaml`: 10 slots of 3 runs, one virtual machine per slot. Each (scenario, mode) is once first, once second and once third, on three different machines, and no slot repeats a scenario.

**Warm-up.** Every run waits 240 minutes on the healthy cluster before the scenario starts. `holt-winters` and `isolation-forest` need 120 minutes of history and refit every 60 minutes, so they get their first model 120 to 180 minutes in. The rest is healthy time in which they can raise false alarms.

**Background load.** Every run has the same small workload in its own namespace, from before the warm-up to the end (`scenarios/lib/background-load.yaml`): two copies of a web server, a client whose request rate changes every 4 minutes, and a batch job every 10 minutes that is busy for 45 to 240 seconds with at most 0.7 CPU. Its patterns are fixed tables, the same in every run. It is healthy, so an alarm about it is a false alarm. Reason: E2.10.

**Machines.** Azure virtual machines with 4 vCPUs and 16 GB RAM (`Standard_D4as_v6`; another 4-vCPU, 16 GB size where a region does not offer it), Ubuntu 22.04 LTS, used for nothing else. Size and region are recorded per slot. The slots may run at the same time or in waves.

### E2.4 Detectors and frozen settings

The settings are the chart's shipped defaults, copied to `experiments/e2/frozen/detectors.yaml` with sha256 `500b4eea73d7dd589f35a83cdc61d7b9d7bd341c976118fbfb72152c6014e722`. The gate checks that hash, and that the chart installs the same values.

| Pair (detector/mode) | Needs a rollout | Scored for detection on |
|---|---|---|
| `rules`/baseline: static thresholds, **the baseline of this experiment** | no | S1, S4, S5, S7 |
| `holt-winters`/baseline | no | S1, S4, S5, S7 |
| `isolation-forest`/baseline | no | S1, S4, S5, S7 |
| `isolation-forest`/cohort | yes | S1, S4 |
| `did`/cohort (difference-in-differences permutation test) | yes | S1, S4 |
| `mean-shift`/step | yes | S1, S4 |

- **No threshold was fitted or calibrated for E2**, so the fit and calibration run lists are empty. The models fit in each run on that cluster's own healthy history.
- `rules` uses fixed limits: probe success below 0.5, node not ready, agent silent, any OOM kill, and 3 or more restarts of one container. Their sources are in `core/kubepulse/runtime/detectors/rules.py`; the restart limit has no published source.
- The `toto` and `chronos` detectors ship disabled and are not evaluated.
- The product's code, chart, agent, testbed and the five scenarios are frozen with this section (`FROZEN_PATHS` in `experiments/common/gates.py`).

### E2.5 Metrics

Per (scenario, pair), from fault runs:
- **Recall:** detected runs out of all fault runs, with a Wilson 95% interval, and the number of runs in which the pair could score at all.
- **Time to detect:** from `inject` to `evaluated_at` of the first matching detection, the moment core had scored it. The time to that window's end is reported beside it.
- **Lead time:** the scenario's own probe confirming impact (`impact`) minus that same moment. Negative means KubePulse was later than the probe, which runs every few seconds.
- **Step attribution** (step mode): whether the first matching detection names the control-plane upgrade step (S1).

Per run: the recommendation over time (highest action, first raise, detections behind it), feature coverage before the action, and core's mean evaluation and fit time per window for all detectors together.

S7 and S8 also report the application-level incident: whether it opened in time (420 s and 360 s), its type, and whether it links the change that caused it. S8 has no matching detector by design, so its incident is its only detection. Incident results are a product check and stay out of the recall table. Every incident that opened in healthy time (E2.7) is listed with its run, type and entity, beside the hours watched, and is not counted as a false alarm of a detector.

### E2.6 Matching

A detection matches the fault when all of these hold:
1. its detector and mode are the pair's, and its risk is at least 0.6 (`investigate`);
2. its window ends at or after `inject`, and core scored it within the scenario's limit: S1 and S4 900 s, S5 and S7 600 s;
3. it names one of the scenario's features: S1 `probe_cross_node_success`; S4 `probe_large_payload_success`; S5 `probe_dns_success`; S7 `oom_kills_rate`, `container_restarts_max` or `pod_restart_rate`;
4. it names the right entity: S1 any node or the cluster; S4 the upgraded node; S5 any node; S7 the pod's node.

These are the ground truths in each `scenario.yaml`.

**The control-plane upgrade step (S1)** is the `cp_upgrade` step that core recorded at most 60 s after the action. The upgrade restarts the only API server, so core can write the step down only when it reads that server again (its watches retry at most every 45 s), while the action follows the upgrade within a second. Reason: E2.10.

### E2.7 Healthy time and false alarms

**Healthy time** starts when the warm-up starts, or when the pair could first score if that is later: a fitted model for the two model-based detectors, a watched rollout for the pairs that need one. It ends at `inject` in fault runs and at the end of the check window in control runs.

A **false alarm** is an episode: detections of one pair on one entity with risk at least 0.6 in healthy time, at most 300 s apart. Reported per pair: episodes, exposure in hours, episodes per hour, and the number of runs with at least one. Every episode is listed with its run, entity and features. None is removed because a cause was found; a known cause is a note beside it.

### E2.8 Planned comparisons

1. Recall per scenario, each pair beside `rules`.
2. Time to detect, each pair minus `rules`, in the same run where both detected (H2a for cohort mode). Every difference is listed.
3. False alarms per hour, each pair beside `rules`.
4. The recommendation in upgrade runs, fault beside control (H2b, H2c).

No significance test is used: with 3 paired runs, a signed-rank test cannot go below p = 0.25. Times are reported as median, minimum and maximum. No other comparison is reported as a result.

### E2.9 Replacements and exclusions

- **R1.** A run is repeated once, as `<id>-r1` at the end of its slot, when it wrote no result, when the runner marked it not reportable, or when the action did not have its expected effect on the scenario's own probe (no impact in a fault run, impact in a control run). The decision reads those fields only and never a detection.
- **R2.** If the repeat fails in the same way, the run is excluded and listed. The counts then use fewer runs.
- **R3.** If a virtual machine is lost, its unfinished runs are repeated on a new machine with the same ids and the reason is listed. Finished runs are kept.
- **R4.** Runs whose id starts with `dev-` are development runs and are never scored. So are all runs made before the freeze.
- **R5.** If a defect in the harness or the product stops the evaluation, it may be fixed only with a dated amendment naming the defect. Runs made before the fix stay on disk and are listed.

A missed detection, a wrong recommendation or a failed ground-truth check is a result, never a reason to repeat or exclude.

### E2.10 Known before the freeze

- **The detectors were developed on these scenarios.** The OOM and restart rules were added after the first S7 development run missed the fault. Reading the store by Service IP and the NodeReport fallback were added after the first S5 run was blind while DNS was down. The reference-history precondition was added after the first S4 run had too little history. E2 therefore measures whether the shipped behaviour repeats on fresh clusters, how fast it is and how often it is wrong. **It does not measure how it generalises to unseen faults.**
- Development outcomes before this section was written: S4 fault detected by `did` 240.6 s after the action; S5 fault detected by `rules` after 64.6 to 74.1 s; S7 fault by `rules` after 106.0 s; the S8 incident after 125.8 s; the controls passed.
- S5's `scenario.yaml` also expects a step-aligned detection. It cannot occur without a rollout and is a known miss, not scored here.
- **Trial runs of this harness on an Azure machine of the kind E2 uses (2026-12-26, one fault run each, no warm-up, so `holt-winters` and `isolation-forest` had no model).** Seconds after the action:

  | Run | First `rules` detection | First rollout-aware detection | Recommendation raised | Incident |
  |---|---|---|---|---|
  | `dev-s1-fault-1` | none | none | never | n/a |
  | `dev-s1-fault-2` | 143.5 | 143.5 (`mean-shift`, the control-plane step) | 158.5, `pause` | n/a |
  | `dev-s4-fault-1` | 101.8 | 221.8 (`did`, the upgraded node only) | 267.8, `pause` | n/a |
  | `dev-s5-fault-1` | 102.5 | not applicable | n/a | n/a |
  | `dev-s7-fault-1` | 101.4 | not applicable | n/a | 116.4, `oom`, the right change |
  | `dev-s8-fault-1` | not applicable | not applicable | n/a | 129.3, `probe_failure`, the right change |

- **Changes made because of these runs, all before the freeze:**
  - `dev-s1-fault-1` missed the fault. Core and the bundled metrics store were on different nodes, and the fault stops traffic between nodes. The chart now prefers to place them together (ADR-0004), and `dev-s1-fault-2` ran with that.
  - In both S1 runs `rules` reported every agent as silent, four alarms in healthy time, while the upgrade restarted the only API server. The time without an API server no longer counts towards an agent's silence (crds.md, "Heartbeat").
  - A separate check of the incident rules blamed an application's creation for a failure that a change one minute later had caused. A signal that ended before an incident opened no longer counts as its start (data-formats §9, "Ended signals").
- **One control run with the full warm-up** (`dev-s1-control-1`, 2026-12-26, no background load, 4 h 23 min): no detection at all and `continue` in all 17 windows of the rollout.
  - `holt-winters` got its first model 180 minutes into the warm-up (the third refit), so it scored 1.3 of the 4.3 healthy hours.
  - `isolation-forest` never had a model. On an idle cluster no feature leaves its dead zone (CPU and memory would have to move by more than 5 percentage points), and a forest cannot split constant history. **The background load was added for this reason**, before the freeze: without it a third of the pairs could never score, and "no false alarm" would say little.
  - Three incidents opened in healthy time, all resolved by themselves after about 10 minutes: a failed liveness probe of kube-state-metrics during the warm-up, and, one minute after the control-plane upgrade had stopped the only API server, a crash loop of kube-state-metrics and a container of the Calico operator that could not read its ConfigMap.
- Even with the load, `isolation-forest` cannot see a fault in a feature that never moved while healthy, such as probe success. This is a documented limit of that detector. A miss for this reason is reported as a miss.
- **Five control runs with the background load** (2026-12-27, one per scenario, on one machine of the same kind): **no detection in any of them**, and `continue` in every scored window of the two rollouts.
  - The S4 run had the full warm-up. Both model-based detectors got their first models 180 minutes in, `isolation-forest` on all three nodes. Healthy time scored: 4.5 h by `rules`, 1.5 h by `holt-winters`, 1.5 h by `isolation-forest` in baseline mode and 0.5 h by each pair that needs a rollout. So with the load every pair can score, which was the reason for adding it.
  - The S1, S5, S7 and S8 runs had no warm-up. They only show that the load does not disturb the scenarios.
  - S1 again opened two incidents, one minute after the control-plane upgrade had stopped the only API server, and both resolved by themselves: the crash loop of kube-state-metrics and the Calico operator's container, as in `dev-s1-control-1`.
- **A second change made because of these runs, before the freeze.** In the S1 run, core recorded the upgrade's step 3.1 s after the action. In the three earlier S1 runs it was 3.2 s, 25.7 s and 31.5 s before the action. The scenario's check and `analyze.py` accepted only a step that began before the action, so a detection that named the right step would have been counted as naming a wrong one. The rule is now the one in E2.6. It changes no detector and no threshold, and it gives the same answer as before for the three earlier runs.

### E2.11 Differences from the project's protocol

The project's own protocol (`.claude/skills/experiment-run`) asks for more. E2 differs, and the paper says so:
- 3 fault and 3 control runs per scenario, not at least 5 of each;
- S3, S6 and S11 are not run, and there is no Tier 2 run;
- risk is not calibrated on control runs, so 0.6 does not mean the same probability for every detector;
- cost is measured for all detectors together, not per detector.

### E2.12 Threats specific to E2

- Very small n. With 3 of 3 detected, the 95% interval is 0.44 to 1.00; with 0 of 3 it is 0.00 to 0.56. No claim goes beyond them.
- kind clusters with 3 or 4 nodes on one machine: the nodes share its CPU, disk and kernel, so one busy moment reaches all of them. A cohort test between one upgraded and two other nodes has little power.
- S1 and S4 are fault-equivalent: the upgrade steps are real, but the fault is added by the harness at the point where the real one would act. In S1 the real 1.24 upgrade removes the label itself.
- The background load is one small, regular pattern on 2 or 3 workers. A production cluster changes more and less regularly, so the false-alarm rate here is likely lower than there.
- The author wrote the detectors, the scenarios and this plan.
- Virtual machines share physical hosts with other tenants, which can add noise to times.

### Amendments

(none)

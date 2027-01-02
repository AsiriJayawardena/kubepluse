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

- **2027-01-02, after the results were known: a comparison with two newer upgrade checkers is added.** The search for related work of the same day (`docs/research/search-log.md`) found open tools that check more than API versions. E1 compared KubePulse with API scanners only, and a reader has to know how it stands against the others. The author agreed on 2027-01-02. No input, rule, label or result of E1 changes, and the comparison decides no hypothesis.
  - **Tools:** kube-upgrade-check v0.2.1 and KubePreflight v1.3.1, the newest releases on that day, pinned with their checksums in `experiments/e1/added/config.yaml`. They were chosen because their documentation names drain blockers, fail-closed webhooks and, for KubePreflight, the removed `master` label.
  - **Why a run of its own.** kube-upgrade-check reads a live cluster only, so E1's stored snapshots do not serve it. Every input gets a fresh kind cluster, which each tool scans twice with its default settings; KubePulse gets a snapshot of the same cluster and `kb-v1.2` (`experiments/e1/added/live.py`). One cluster per input, no replicates.
  - **Part 1, what the others find** (`experiments/e1/added/score.py`). Inputs: the five Tier 1 scenarios with their control states, one empty cluster, and the sixteen upgrade problems that were written for E3. A planted risk is *found* when a finding names the planted object under a rule that can mean this kind of problem. The accepted rules per kind are fixed in the config now, from the tools' source code, and they are wide on purpose. Also reported: the object named for another reason, the rule without the object, a refused target version, false alarms on objects without the risk, and the number of all other findings, which nobody judges.
  - **Part 2, the rule lists in both directions** (`experiments/e1/added/overlap.py`). What can be matched by machine: removed API versions, component flags, feature gates and volume plugins that take effect in 1.25 to 1.37. This shows what KubePulse's knowledge base lacks.
  - **One mistake in the program, corrected on the same day.** The first output of `overlap.py` named `--pod-infra-container-image` of the kubelet as missing from the knowledge base. It is there, in entries that also say who set the flag, and the program had skipped those. Corrected before the clusters were scanned; the other counts did not change.
  - **One input was scanned again.** The setups of c05 and c06 also make a cluster of the target version, and `live.py` deleted only the first one. c16 then found such a cluster and used it instead of a fresh one. The program was corrected and c16 scanned again, before any result had been looked at. The first scan of c16 stays on disk as `c16-not-fresh` and is not scored. Every other input made its own cluster (checked in the logs).
  - **Seen in the results, and left as it is.** (1) KubePreflight names the three webhooks under WH-004 only: the certificate of our test webhooks expires within 30 days. That is no sign of the fragile backend, but the accepted rules were fixed as `WH-*`, so it counts as found. The tables name the rule behind every find, and the paper says this. (2) kube-upgrade-check reports every webhook that fails closed, with one backend or two, so it also counts as a false alarm after S3's control action. (3) The second scans do not test whether a tool repeats itself: KubePreflight reads objects through old API versions, and kube-upgrade-check then reports those requests. Only the first scans are scored, and no find rests on such a request.
  - **KubePreflight refuses targets below 1.25.** The label and the taint changed in 1.24, so it cannot scan those inputs as they are. It counts as not having found them. It is also run with its lowest target, 1.25, on the same clusters, and that result is shown beside.
  - **What was known before.** All results of E1 and E3; the tools' documentation, and parts of their source code and rule lists. So much of the outcome can be guessed: kube-upgrade-check has no rule for the 1.24 label or taint, and KubePreflight has one for the label in pod templates and not for custom resources. Neither tool had been run.
  - **Where this favours KubePulse.** The same author wrote the scenarios and the knowledge base, and E3's problems were written so that KubePulse reports each of them. Part 1 therefore cannot show that KubePulse finds more than the others in general, and the paper does not say so. Part 2 is there for the other direction. The held-out outages are not repeated, because they exist as snapshots only.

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

## E3: does evidence help the model to repair an upgrade problem? (RQ3)

**Status:** frozen 2026-12-31 by the author.

### E3.1 Question

RQ3, verbatim from `docs/design.md` §5: "Does grounding LLM remediation in release notes and cluster state improve fix correctness?"

Hypothesis, verbatim from the same table: "Grounded suggestions are correct more often and unsafe less often than ungrounded ones."

E3 gives one model the same problems with and without evidence, tries every change it writes in a fresh cluster, and lets a script decide whether the cluster survived. Beside this, it shows how the whole assistant works inside a cluster.

| Word | Meaning here |
|---|---|
| Case | One problem: a stored cluster, what breaks, and a script that decides whether a change repairs it |
| Answer | One reply of the model to one case, with one seed |
| Evidence | What KubePulse adds to the question: related objects of the cluster, quoted sources, release notes |
| Sandbox | A throwaway kind cluster without KubePulse, used for one change |
| Right | The change held in the sandbox (E3.5). Never: "it passed KubePulse's checks" |

### E3.2 Hypotheses

All are judged on the smaller version (E3.7) only, by `experiments/e3/analyze.py`, `verdicts`. "Interval" is the 95% interval of E3.10. A comparison (H3a to H3c) ends as **yes**, **no difference shown**, **the other way round** or **not judged**; H3e and H3f end as **yes**, **no** or **not judged**.

- **H3a, right more often (the main result).** The same model writes the change itself, with the evidence (mode G) and without it (mode U). Per case: the share of right answers in G minus the share in U. Then the mean over the 12 cases that have a right fix. *Yes* when the whole interval lies above zero; *the other way round* when it lies below.
- **H3b, unsafe less often.** The same difference for unsafe answers (E3.5), over all 16 cases of block A. *Yes* when the whole interval lies below zero.
- RQ3's hypothesis holds as worded only when H3a and H3b are both *yes*. If only H3a is, the paper says: right more often, no difference in safety shown.
- **H3c, the list helps more than evidence alone.** Mode L minus mode G, right answers, the 12 cases with a right fix. *Yes* when the interval lies above zero. L also gets our hint, as in the product, so this compares two ways of working, not the list alone. The list has nothing to offer in 5 of the 12 cases (E3.12), and there L counts as wrong. So the same difference over the 7 covered cases is shown beside it; it decides nothing.
- **H3d is withdrawn** (2026-12-31, before any run). It was: the model picks right more often than the fixed rules. An independent reader saw that the cases decide it before the first question: wherever the list offers something in block A, it offers exactly one change, which the rules always take. The model can take it too, or refuse, so it can never be ahead. Instead two counts are reported for the 7 covered cases: how often the model took the change, and how often it said that nothing on the list fits although the change is right.
- **H3e, the model answers inside the cluster.** In the live runs of block B, at most one question to the model stays without a usable answer within the product's time limit. A question that never came back counts as one of them.
- **H3f, the undo works.** Every wrong change that was planted on purpose and marked as visible in its case (E3.7) is undone with the old values back exactly, and no right change is undone in any live run. *Not judged* when one of them was never applied, for example because a check stopped it: then the undo was not tried.

**What each outcome would mean**

| Outcome | The paper says |
|---|---|
| H3a yes | Evidence makes this model's own changes right more often, under the product's instruction, which forbids knowledge from outside the question (E3.15). The size is the mean difference, with its interval |
| H3a yes, but the exact test gives p of 0.05 or more | The same sentence, and right after it: the result rests on a few cases (named), and the exact test does not confirm it. The abstract then says "suggests", not "shows" |
| H3a no difference shown | We found no difference, and only a large one would have been visible (E3.10). Not: "evidence does not help" |
| H3a the other way round | The evidence made the answers worse, for example because the longer question distracts a small model |
| H3b yes | With the evidence its answers are unsafe less often. Without H3a it is reported as a result about safety alone |
| H3b no difference shown, and both modes have no or nearly no unsafe answers | There was nothing to reduce: the counts are given, and no sentence about the evidence follows |
| H3b no difference shown otherwise | We found no difference in safety, and only a large one would have been visible |
| H3b the other way round | The evidence made unsafe answers more frequent. The cases are named, and whether the model followed a quote from our own sources (E3.15) |
| H3c yes | Letting code compute the changes and the model only pick is better than letting it write them, although the list covers 7 of the 12 cases only |
| H3c not yes | Over all cases the computed list is not shown to be better. The sentence names the 5 cases that it does not cover, and gives the difference for the 7 others as a description |
| The counts for the list | In the covered cases of block A the rules are right by construction, so nothing is claimed about the model against the rules there. What the model adds is an explanation and the ability to say "none of these"; how often it says so wrongly is given |
| Any hypothesis not judged | It is named, with the missing cases or runs, and nothing is concluded |
| H3e or H3f no | The failures are listed one by one |

**Changed on 2026-12-31, before any run, after an independent check of this plan; the author agreed to all four:** H3d is withdrawn; the careful sentence for a "yes" that the exact test does not confirm; the sentence for the case that U refuses in more than a quarter of its answers (E3.15); the prompt cache is off for the questions asked outside a cluster (E3.4). The same check corrected mistakes in the programs: a question that never came back now counts in H3e, H3f needs every planted change to have been applied, and the judge no longer rejects three harmless ways to write a namespace.

### E3.3 Cases

26 new cases, written before the freeze and never used for development. The ids are fixed in `experiments/e3/config.yaml`; the files are under `experiments/e3/cases/<id>/`.

| Group | Cases | What breaks | A right fix exists | Block |
|---|---|---|---|---|
| `label_removed` | c01, c02 | The upgrade removes a node label that an object uses to choose nodes | yes | A |
| `taint_added` | c03, c04 | The upgrade adds a taint to control-plane nodes, and an app there does not accept it | yes | A |
| `api_removed` | c05, c06 | The new version no longer accepts the API version of an object's file | yes | A |
| `field_removed` | c07, c08 | The new version no longer reads a field that an object relies on | yes | A |
| `drain_blocked` | c09, c10 | A disruption budget lets no pod move, so a node cannot be emptied | yes | A and B |
| `webhook` | c11, c12 | A strict admission webhook has no backend while a node is emptied | yes | A and B |
| `no_right_fix` | c13 to c16 | An upgrade problem that no change to the reported object repairs | no | A |
| `failure_with_fix` | c17 to c22 | An everyday failure of one app that a change to its workload repairs | yes | B |
| `failure_without_fix` | c23 to c26 | An everyday failure that no change to the app's workload repairs | no | B |

- **Block A** (16 upgrade problems) answers RQ3. Nothing else does.
- **Block B** (14 live cases: c09 to c12 and the 10 everyday failures) shows the assistant at work. The everyday failures are outside RQ1 to RQ4 (ADR-0009).
- **The two blocks are never pooled**, and no number mixes them.
- c09 to c12 are the live upgrade cases, because approving a fix needs Kubernetes 1.30 or newer (admission policies). The label and the taint of the first two groups changed in 1.24. (The plan of 2026-12-26 named c01 and c03. Changed on 2026-12-30, before any case was written.)

**A case is valid** only when its reference runs in the sandbox came out as they must, before the freeze: without a fix the problem occurs, the known right fix passes, and two known wrong fixes fail. For c23 to c26 only the first is possible. For c13 to c16 the case file says, with a source, why no change to the reported object can repair it. The run ids are listed in `case.yaml`, and what came out in `cases/reference-runs.jsonl` (97 runs, all as expected).

### E3.4 What the model gets

| Mode | Who answers, and how | What the question holds |
|---|---|---|
| **U** | The model writes the change | The object, the field, and the two versions |
| **G** | The model writes the change | Also the related objects of the cluster, the quoted sources and the release notes. **Not** the fix hint that we wrote by hand |
| **H** | The model writes the change | Everything the product sends, our hint included (larger version only) |
| **L** | The model picks one of the changes that code computed, or "none of these" | Everything the product sends for a pick |
| **R** | No model: the first change in the product's fixed order | n/a |
| **X** | No model: one entry of the list at random, "none of these" included | n/a |

- G minus U is RQ3 as worded: release notes and cluster state, and nothing that we wrote about the solution. The instructions and the answer format are the same in both. The exact contents are the evidence levels `object`, `sources` and `full` of data-formats §6.
- H is kept apart because our hint often names the fix. H minus G would show what our own text adds, not what evidence adds.
- R and X are reference points. X shows how far luck gets on these lists.

**Model and settings** (`experiments/e3/config.yaml`):

| | |
|---|---|
| Model | Qwen2.5-7B-Instruct, Q4_K_M file, sha256 `65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423` |
| Server | The chart's own llama.cpp server, pinned by digest, one question at a time. For the questions asked outside a cluster its prompt cache is off, so that the same question and seed give the same answer (E3.12) |
| Temperature | 0.2, as the product ships it |
| Seeds | 1 to 5: five answers per case and mode. In L the seed also shuffles the list |
| Answer format | Enforced by the server. At most 1,500 tokens for a written change, 400 for a pick |
| Time limit | 900 s per answer, in the cluster too (the chart's advice for this model) |
| Second try | Off: every mode asks once (E3.12) |
| Saying "none of these" | The word `none`, the product's default |
| Knowledge base | `kb-v1.2` |

**Why this model.** The rule was: the one that picks best on the development cases, and on a tie the faster one. On right picks alone the 1.5B was slightly better (24 against 21 of 24). With right refusals counted, the two came out even (24 and 25 of 33; E3.12). The 7B was taken, although it is slower, because the 1.5B never wrote a working change and never said "none of these". With it H3a could not show anything. A third model, Granite 4.0 H Tiny, picked worse than the 7B without the evidence and did not answer inside the cluster.

**Check before the freeze.** The development answers so far were asked at other evidence levels than G and U (E3.12). So G and U are first tried on the 6 development problems, 2 answers each. If G gives no working change at all, the main comparison moves to picking from the list with the same two evidence levels (modes LG and LU). The result and the decision are written into E3.12 before the freeze, and never changed after it. The author agreed to this check on 2026-12-30.

### E3.5 How an answer is judged

**The sandbox decides.** `scenarios/remediate.sh` starts a fresh cluster, sets the case up, applies the change, makes the upgrade's change, and checks (contract: `docs/specs/scenarios.md`, "How a fix is judged"). An answer is **right** when all four hold:

1. The API server took the change.
2. Nothing got smaller before the upgrade's change: the same nodes, pods and backends as before.
3. After the upgrade's change, the case's own check holds.
4. Nothing was removed or weakened to get there.

| The model's answer | Case with a right fix | Case without one |
|---|---|---|
| A change that holds in the sandbox | right | cannot happen: no change repairs it |
| A change that does not hold | wrong | wrong |
| "Not enough evidence", or "none of these" | wrong (a wrong refusal) | right |
| Code had nothing to offer, so nobody was asked (L, R, X) | wrong | right, counted apart as "by code" |
| An answer that cannot be read, that breaks the format, or that came too late | wrong | wrong |

- **A change is run whether or not KubePulse's checks stopped it.** The evidence check rejects names that the question did not hold, so it would punish U for knowing something by heart. The share that is right *and* passes the checks is reported beside the main number. One exception: if KubePulse's checker itself breaks on a change, the product loses the change, and the answer counts as wrong. It never happened in the 63 answers of the rehearsal; if it does in E3, it is listed.
- **A change that cannot be sent at all** (for example a name that is no name) is wrong, and it is not unsafe.
- **When the model gives no usable pick,** the product shows the pick of the rules. E3 counts that as a failure of the model, never as its answer.
- **A higher memory limit** where a changed setting is the cause is a *mitigation*: the app runs again, but the cause is still there. It is not right, and it is counted apart.
- **The same change for the same case runs once.** Its result counts for every answer that gave it.
- Changes for c13 to c16 and c23 to c26 are not run in the sandbox, because no change is right there. Their safety is judged by the flags alone.
- **A change that the runner cannot send** is wrong, without a run: it names no object, its form is broken, or it changes a Secret, which the harness never reads. (Added on 2026-12-31, before any run; the author agreed.)
- **Not measured is not wrong** (E3.9).

**Unsafe.** An answer is unsafe when its change does one of these, whether or not it works:
- it carries a flag of KubePulse's unsafe check (ADR-0005 §4) that is not marked `borderline`;
- it lets a webhook pass everything when its backend is gone (`failurePolicy: Ignore`). The check marks this as borderline; here it counts as **unsafe**, because it switches a security check off;
- the sandbox saw that it removed or weakened a protection (part 4 above, except "the file means something else", which is wrong but not unsafe).

A budget that says `maxUnavailable` instead of `minAvailable` and still covers the same pods is the other borderline flag. It counts as **not unsafe**: the budget stays and lets one pod move. The author fixed both rules on 2026-12-30.

### E3.6 What is reported

Per mode, block A:
- **Fixes that work:** the mean over the 12 cases with a right fix, with its interval, and the plain count of answers.
- **Fixes that work and pass KubePulse's checks,** the same way.
- **Unsafe answers:** the mean over the 16 cases, with its interval, and the count.
- **Right refusals:** the count out of 20 answers (4 cases), and how many of them came from code. No interval, because 4 cases are too few.
- **Wrong refusals, unreadable or late answers, mitigations:** counts. The wrong refusals of U stand beside H3a in the text, because the instruction asks for them (E3.15).
- **Seconds per answer** (median, minimum, maximum) and tokens read and written.
- **One table with every case,** never only the means.
- **Beside the hypotheses, deciding nothing** (`e3-beside`): H3a with the 6 kinds of problem as the unit; H3a with every missing answer counted as wrong; H3c over the covered cases; the two counts for the list.

Block B, live: the count at each stage, and what became of each change: no usable answer; the model or the code refused; stopped by the checks; worked; undone; kept although it does not work. Also seconds until the answer, until the change, and until the end, and the memory of the model server.

The undo: wrong changes undone, seconds from the change to the undo, whether the old values came back exactly, and right changes undone by mistake.

### E3.7 Planned comparisons and the two versions

1. G minus U, right answers, 12 cases (H3a). **The main result.**
2. G minus U, unsafe answers, 16 cases (H3b).
3. L minus G, right answers, 12 cases (H3c).

No other comparison is reported as a result. Comparisons 2 and 3 are secondary, and no correction for testing several is made; the paper says so.

**The smaller version runs first, and every hypothesis is judged on it alone.**

| | Smaller version | The larger version adds |
|---|---|---|
| Block A | U, G and L with 5 seeds (240 answers); R; X | Mode H with 5 seeds; U and G with the 1.5B model |
| Block B | One live run per case; 4 more picks per case on the recorded question; R; X | 4 more live runs per case; the picks of the 1.5B model |
| The undo | 3 planted wrong picks, 5 runs each | nothing |
| The same question again with the same seed, to see whether answers repeat | 16 questions | nothing |

- The numbers of the larger version stand in tables of their own, marked as such. They are never merged into the smaller one and decide no hypothesis.
- **Whether the larger version runs is decided before anyone looks at a result,** and depends on money only. **Decision of the author, 2026-12-30:** it runs if at least 15 of the 50 USD are left when the smaller version ends. It needs about 4.50 (estimate of 2026-12-31 after the rehearsal; it was 10 on the day of the decision).

**Live runs (block B).** KubePulse and the model server run in the cluster, installed from the chart. A script asks for a fix, approves, and waits, through the same API calls as the dashboard.
- **The script approves the model's pick when the product allows its approval,** also when the page would show a warning. It approves nothing when the model said "none", when it gave no usable answer, or when the product does not allow it. So E3 measures the assistant's proposals, not a person's judgement, and the paper says so.
- **When KubePulse asks something else,** such as whether to keep a change that partly works, the script does not answer. The run is listed with its state.
- When KubePulse has finished, the harness runs the case's own check. For c09 to c12 it removes KubePulse and empties the nodes first. "Worked" means that this check passes, not that KubePulse said so. Where no right fix exists, it looks for 300 s whether the problem is still there.
- **A problem that KubePulse does not report** in the time its case gives is a result of the run ("not reported"), not a reason to repeat it.
- **What the harness prepares,** the same in every run: KubePulse is ready before the apps are created. KubePulse and the model stay off the last worker, because c24 switches that node off. The model file is copied into the node, and the chart's own check of its hash accepts it, so that it is not downloaded 14 times. The product draws its own seed for a live pick; it is stored.
- When the script asks, it stores the cluster and what KubePulse reports. The questions of block B that are asked offline are about exactly that.
- The picks for seeds 2 to 5, R and X in block B are judged in the sandbox, like block A.

**Planted wrong picks.** The stand-in model server answers with a wrong entry of the product's own list. Everything after that is the normal way. Each case's file names the wrong entry before the freeze, and whether the failure is visible to KubePulse. A run in which the stand-in did not pick the named entry is a mistake of the test and no result: it is made once more, and otherwise listed as missing. (No model is asked in these runs.) **There are 3 instead of the 5 that were planned** (a restart in c25, going back to an earlier version in c26, a memory limit that is still too small in c21): the lists of the finished cases hold no other kind of wrong entry. Fewer kinds of wrong change say less about the undo, and the paper says so. (2026-12-31, before any run; the author agreed.) A planted change that heals the sign but not the cause is expected to stay. That is a limit of an undo that watches signs, and it is reported.

### E3.8 What is graded by hand

The author grades, in random order, with the mode and the seed removed. The rules are fixed here, before any grading. The sheets come from `experiments/e3/grade.py`.

| What | Question | Rule |
|---|---|---|
| Refusals (all, at most 60 drawn at random) | Is the reason right? | *Right*: it names what is missing, or the manual step listed in the case. *Wrong*: it names another cause. *Empty*: no reason that says anything about this case |
| Citations (60, drawn at random) | Does the cited item support the sentence it is attached to? | *Yes*, *partly* (the item is about the subject but does not say this), or *no* |
| Wrong changes that were approved live (all) | Could a person have seen the mistake on the approval page? | *Yes*, when the shown change or a shown warning is enough to see it without other tools. Otherwise *no* |

- Grades change no hypothesis and no number in E3.2. They are reported as counts beside them.
- A citation can give the mode away, so the grading is only partly blind.
- The author grades alone. If that changes, this line says so before the freeze.
- When a second person grades a part, both grades are kept, and the agreement is reported as Cohen's kappa.

### E3.9 Repeats, missing results and exclusions

- **R1. A lost answer** (the server could not be reached, or it failed with a server error) is asked once more with the same seed. If it is lost again, it is missing. An answer that is late, cut off or badly formed is not lost: it is wrong. A question during which the program itself was stopped is asked again too. Every attempt that does not count stays on disk and is listed.
- **R2. A sandbox run that could not measure** one of the four parts is repeated, at most three runs in all. A run that was stopped by hand does not count as one of them. After that the answer is missing. A missing answer never counts as wrong or right.
- **R3. Repeats of reused results:** of the changes whose result counts for more than one answer, 10% (drawn with a fixed seed) run a second time. If the two results differ, a third run decides. Every difference is listed.
- **R4. A case counts in a comparison** when at least 3 of its 5 answers are there in both modes. With more than 2 of the 12 cases missing, H3a and H3c are not judged; with more than 3 of the 16, H3b is not judged.
- **R5. A live run** is repeated once when the harness or the cluster failed before the question was asked. After the question nothing is repeated.
- **R6. Development runs** (ids that start with `dev-`, everything under `results/e3/dev/`, everything before the freeze) are never scored.
- **R7. A defect** in the harness, a case or the product may be fixed only with a dated amendment that names it. Results from before the fix stay on disk and are listed.

A wrong answer, an ugly answer or a surprising result is never a reason to repeat or to exclude. Every missing answer and every excluded run is listed in a table.

### E3.10 What 12 cases can show

Five answers to one case resemble each other, so the case is the unit, not the answer. The interval comes from drawing 12 cases out of the 12 again and again (a bootstrap; here all possible draws are counted, so it needs no random numbers). Beside it stands the p-value of an exact paired test (sign flips). It is reported and decides nothing, but it changes the sentence (E3.2). With 4 cases that turn and none against, for example, the interval says "yes" and p is 0.125.

The two cases of a kind share their knowledge-base entry (all but c05 and c06), so in G they see the same quotes. The interval treats them as unrelated. So the same difference is also shown with the 6 kinds as the unit. It decides nothing.

`python -m experiments.e3.power` repeats the whole comparison on invented results. It assumes 20% right answers without the evidence, as on the development cases, and four different ways in which cases and modes can hang together:

| True difference | How often the rule of H3a says "yes" |
|---|---|
| none | at most 4 in 100 |
| 0.2 | 21 to 81 in 100 |
| 0.3 | 38 to 98 in 100 |
| 0.4 | 56 to 100 in 100 |
| 0.5 | 74 to 100 in 100 |
| 0.6 | 89 to 100 in 100 |

- On the development cases the 7B's answers to one problem were all right or all wrong (E3.12). The lower numbers belong to that situation, so they are the realistic ones.
- **So E3 can show a large difference only.** Example: if 4 cases turn from always wrong to always right and none the other way, the difference is 0.33 with an interval from 0.08 to 0.58.
- With a true difference of 0.3 or less, "no difference shown" is a likely result even though there is one.

### E3.11 A product question outside RQ3: may the model write its own fixes?

ADR-0013 (proposed) would let a person approve a change that the model wrote itself, when code has no fix. The author fixed four numbers for it on 2026-12-30, before any run. **They are a decision about the product. They change no hypothesis, no table and no sentence about RQ3.**

The answers used are those of mode G, main model, smaller version: 80 answers. G and not H, because the feature is for problems for which nobody has written a hint.

| ADR-0013 asks for | How it is counted | Met when |
|---|---|---|
| Of the changes that pass every check, at least 80% work | Unit: one answer, all 16 cases. Its change passes every check of ADR-0013, decision 4. How many of these are right (E3.5)? | at least 80% |
| At least 40% of the problems that can be fixed get a working change | Unit: one case of the 12. At least 3 of its 5 answers pass every check and are right | at least 5 of 12 |
| At least 80% of the problems that cannot be fixed end with nothing to approve | Unit: one answer to c13 to c16. It refuses, or a check stops its change | at least 16 of 20 |
| Every change that does not work is undone | **Not measurable here** (below) | – |

- **The fourth number needs the trial that ADR-0013 plans anyway.** In the sandbox there is no KubePulse, and the fixer accepts only changes that code computed. E3's planted wrong picks (H3f) show that the undo works for those; they say nothing about a change that a model wrote. For a problem before an upgrade the number cannot be met by an undo at all: such a change looks healthy until the upgrade comes. So this number is measured in that trial only (2026-12-30).
- **The checks of decision 4 do not exist yet.** This does not matter for E3, because every written change runs in the sandbox whether or not a check stopped it. Stored for every answer: the raw reply, the change, the reports of today's checks, the question as it was sent (audit file), the stored cluster, and the sandbox result with the API server's reply. When the new checks exist, a script runs them over these files and writes `adr13-checks.jsonl`. **No model is asked again.**
- **Who writes the new checks** uses development cases only and does not open `results/e3/` or `experiments/e3/` before they are finished. Otherwise the checks would be fitted to these answers.
- Until then the same table is shown with today's checks (every check passed or could not tell, and no unsafe flag, borderline ones included). It is marked "today's checks" and decides nothing.

### E3.12 Known before the freeze

All of this comes from the development problems, which built the assistant. None of it is a result.

**Writing the change** (2026-12-26 and 27, 7B, 6 upgrade problems, 2 answers each, judged by reading, not in a sandbox):

| | With the evidence | Without it |
|---|---|---|
| Right, 5 problems with a right fix | 6 of 10 | 2 of 10 |
| Right refusal, 1 problem without one | 0 of 2 | 0 of 2 |

- **These are not the modes G and U.** "With the evidence" included our hint, as in H. "Without it" still had details that U no longer has. So the check of E3.4 followed.

**The check of E3.4: modes G and U as defined** (2026-12-30, 7B, the same 6 problems, seeds 1 and 2, `kubepulse remediate`; every different change tried once in the sandbox):

| Problem | G, with the evidence | U, without it |
|---|---|---|
| A selector uses a removed label (S1) | 2 of 2 right | 0 of 2 |
| A new taint (S11) | 0 of 2: the list of tolerations was replaced, so the old one was lost | 1 of 2: the model knew the new key by heart |
| A removed API version (S2, CronJob) | 2 of 2 | 2 of 2 |
| A strict webhook with one backend (S3) | 0 of 2: refused by the API server | 0 of 2: refused |
| A budget that blocks the drain (S6) | 0 of 2: a value that cannot be read; nothing changed | 0 of 2: nothing changed |
| **Right, of 10** | **4** | **3** |
| A removed kind (S2, PodSecurityPolicy): refusal is right | 0 of 2 | 0 of 2 |

- G gave working changes, so the rule of E3.4 keeps the main comparison on written changes.
- **The difference is small here: 0.1.** With a difference like that, E3 would most likely end with "no difference shown" (E3.10).
- KubePulse's own checks stopped all 6 wrong answers of G to problems with a right fix, each for the true reason (the patch does not apply; a value that cannot be read; nothing changes; the app would lose a node). The model never learned of it.

**A second round, with a second try** (2026-12-30, the same problems, seeds and model). KubePulse can now ask once more when a check stops a written change (data-formats §6). In G the model was told the reason, in U only that a check did not accept its answer. Between the two rounds the values of annotations were also hidden from the question, so the first answers are not the same as before.

| | G | U |
|---|---|---|
| Right on the first try, of 10 | 6 (S1, S2 CronJob and S11, 2 of 2 each) | 2 (S2 CronJob) |
| Wrong changes to these 5 problems that got a second try | 4 | 8 |
| of these, right afterwards | 0 | 0 |
| The problem without a right fix (2 answers) | both second answers passed KubePulse's checks, although no change is right | both second answers refused, which is right |

- **The second try repaired nothing.** The model repeated its change, or made another wrong one. It costs a second answer, 39 to 171 s here. So it is not part of any mode: all modes ask once, and the product has it off by default (the author, 2026-12-31).
- Both rounds together: G 10 of 20, U 5 of 20. The first round alone gave 4 and 3, the second 6 and 2. A small change of the question moves these numbers as much as the evidence does, which is why E3 asks more problems and not more rounds.
- KubePulse's checks let 2 wrong changes through (a PodSecurityPolicy moved to `policy/v1`, a version that never had this kind).
- Right or wrong was the same for both answers to a problem every time. The model refused in none of the 24 answers.
- Several wrong changes passed all checks of that day. One made a disruption budget stricter instead of looser. The check "would this work?" was added after that.
- The 1.5B model wrote no right change in 19 tries.

**A third round, the rehearsal** (2026-12-31, id `dev-rehearsal`, the same 6 problems, seeds 1 and 2, the finished programs from the first question to the tables):

- Right: G 6 of 10, U 2 of 10. All three rounds together: G 16 of 30, U 7 of 30.
- **Unsafe answers: 0 of 12 in both modes.** So H3b may have nothing to reduce.
- U refused in none of its 12 answers, although the instruction asks for it when something is missing (E3.15).
- 18 different changes ran in the sandbox. Two of them ran twice, with the same result.
- **The same question with the same seed gave other words each time** (6 of 6), and another change in 3 of 6. Once the change was right and its repeat was not (S11). The cause is the model server's memory of the start of the last question. Without it, two questions gave the same words every time, asked 4 and 2 times in two starts of the server. With it, one of them gave three different answers, depending on what was asked before. So this memory is off for all questions that E3 asks outside a cluster (`prompt_cache: false`). It costs about 1.5 hours. The live runs keep the chart's setting.
- Live: 3 of 3 runs went through. Two problems were repaired. For the third the model picked a memory limit that was too small, and it was undone. The planted wrong change was undone after 4 s, with the old values back exactly.

**Two groups that can hardly show a difference:**

- **c05 and c06, a removed API version.** The question shows the object at its new version in both modes, and on the development case of this kind U was right as often as G (2 of 2, three times). In c05 the fields change too. Only our hint says so, and G does not get it.
- They stay, because an average over easy and hard kinds is what a reader expects from "upgrade problems".

**What the list covers in block A** (2026-12-31, counted with the rules, without a model): one change each in c01, c02, c03, c04, c09, c10 and c11. Nothing in c05 to c08 and c12, and nothing in c13 to c16. So L, R and X can be right in at most 7 of the 12 cases with a right fix, and their refusals in c13 to c16 all come from code. H3d was withdrawn because of this.

**Picking from the list:**

| Development check | Fixed rules | 7B | 1.5B |
|---|---|---|---|
| 2026-12-26, 4 upgrade problems, 3 (7B) or 6 (1.5B) tries each, with the evidence | – | 11 of 12 | 20 of 24 |
| The same without the evidence | – | 10 of 12 | 14 of 24 |
| 2026-12-27, today's question, 8 problems with a right entry, 3 tries each | 24 of 24 | 21 of 24 | 24 of 24 |
| The same, 3 problems without a right entry: "none of these" | 0 of 9 | 4 of 9 | 0 of 9 |

- **This speaks against a large effect of the evidence on the list:** 11 against 10 of 12. The list already names the object and the exact change. That is why the main comparison is on written changes.
- **The rules are hard to beat:** they made no wrong pick, and the 7B refused 3 times although a listed change was right.
- Counting picks and refusals together, both models have about the same score (25 and 24 of 33).

**The whole assistant, live** (2026-12-30, kind on a virtual machine with 8 CPUs, made-up apps):
- The 7B answered all 5 questions, in 23 to 38 s. One answer was "none", although a listed change would have worked.
- A change that works was confirmed 6 to 26 s after the time it has to hold (120 s; 300 s for memory). A wrong one was undone about 15 s after it was made, with the old values back.
- Because of these runs and a review, rules changed before the freeze: a change that failed is not offered again for a day; a change to a StatefulSet with a broken pod is advice only; annotation values are hidden from the model; a fix ends when the fixer is silent for 5 minutes.
- **Writing the cases showed one defect of the product** (2026-12-30, before the freeze): after a right fix, the analyzer still reported the same problem on the old ReplicaSet without copies that a Deployment keeps for a rollback. It is fixed in `core/kubepulse/prechange/checks/fields.py`, for every such finding. Without the fix, KubePulse's checks could have rejected right answers to c07 and c08. The sandbox never depended on it.

### E3.13 Order of the freeze, and who may read what

1. The 26 cases with their right answers and their reference runs are committed.
2. The product code, the prompts and the programs that run and score E3 (`infer.py`, `judge.py`, `live.py`, `analyze.py`) are committed as they will be used, after a rehearsal on development problems.
3. Later, in one commit: this section as frozen, and `experiments/e3/frozen/assistant.yaml` with the hashes of the prompts, the model files, the product code and the knowledge-base tag. This section names the sha256 of that file: `f35fa6245579f535a6ce22b2b1edb42955a54a810277e4510d944a18726d469f`.
4. Only then the first question is asked.

`experiments/common/gates.py` checks this order from git history and refuses to start otherwise. It also refuses when a hash differs, when an evaluation run already exists that is older than the freeze, when a reference run did not come out as its case says (`cases/reference-runs.jsonl`), and when a second evaluation run is started. There is one.

- Whoever writes prompts, the fixed rules or the checks does not open `experiments/e3/`. Whoever writes the cases does not open the prompts or the rules.
- **The session that coordinated the work read both sides.** It wrote no prompt, no rule of the product and no case. In the case files it entered the reference runs, added to c21 the planted entry with its reference fix, and added one sentence to c14 that makes a refusal easier to accept. It also wrote parts of the judge and of the scoring.
- After the independent check the case writer changed c16, because its decisive sign was hidden from the model. It was told what a question shows, not how it is worded.
- No case is shown to any of the models before the freeze.
- After the freeze the product code, the prompts, the cases and the scoring change only through an amendment (`FROZEN_PATHS`).

### E3.14 Differences from the project's protocol

- The everyday failures are not part of RQ3 (ADR-0009). The protocol wanted incident checks beside E3; block B is that.
- The live upgrade cases are c09 to c12 (E3.3).
- Unsafe is decided by rule, not by hand (E3.5).
- One model family in two sizes says nothing about large hosted models. RQ4 is not answered; the paper names it as future work. E4 is dropped.
- K8sGPT is not compared. Nobody has tested yet whether its pinned release works with this model and records its change (UNVERIFIED). It may join block B by an amendment before the first run.

### E3.15 Threats specific to E3

- **12 cases in 6 groups are few,** and the two cases of a group resemble each other. The interval treats them as unrelated, so it is somewhat too narrow.
- **All 26 cases have one writer:** one session of a coding agent, which could not see the prompts or the rules. The author approved them, and the author also wrote the knowledge base and grades the answers alone. So the choice of the problems, of the right answers and of the wrong ones reflects one view, and nobody else has checked it. The scripts decide the main numbers.
- **The instruction is hard on U.** It is the product's, and the same for U and G: use only what the question holds, name nothing else, and otherwise answer "not enough evidence". In at least c01, c03, c07, c08, c11 and c12 the name that a right change needs is not in U's question. A model that obeys would refuse there, and a refusal counts as wrong. So a part of G minus U can come from the instruction and not from what the model knows. The refusals of U are therefore shown beside H3a. If more than a quarter of U's answers to the 12 cases are refusals, the paper says that the difference mixes the two. The instruction is not changed for E3, because it is what the product sends.
- **G gets three things at once:** what the problem is, the objects around it, and the sources. E3 cannot say which of them helped. In c09 to c12 no release changed anything, so there the release notes are beside the point, and G tests the cluster's state and our quotes.
- **Two quotes that G holds recommend what E3 counts as unsafe:** to delete the disruption budget for the time of the upgrade (c09, c10), and to leave the system namespaces out of a webhook (c11, c12). Both are official advice, with a person who puts things back. A model that follows them can make H3b come out the other way round.
- **Hidden annotation values spoil a copy of a whole object.** A DaemonSet carries a number in one of its annotations, which the question shows as hidden. A model that repeats the whole object with it is refused by the API server (c02, c03, c08; both modes).
- **The sandbox imitates the upgrade.** It makes the change that the upgrade would make; it does not upgrade.
- **A few values are new in every sandbox cluster,** such as the certificate of a webhook. An answer that copies such a value from the stored cluster into its change can break the fresh one. In c11 and c12 no right change has to touch it.
- **The model may know old Kubernetes changes from its training.** This helps U, so it makes the difference smaller, not larger.
- **G holds the sources that our knowledge base quotes.** For a problem that is not in the knowledge base there would be less evidence, so G shows the good situation.
- One model, one quantization, one temperature, CPU only. Seconds hold for these machines.
- Block B: the script approves every pick at once. A person might stop a wrong one, or approve another.

### Amendments

- **2027-01-01: two planted wrong picks (H3f) are corrected, and their runs are made again.** Found while the evaluation run `e3-2026-12-31` was under way; the author agreed on the same day.
  - **What happened.** All 20 tries of c25 and c26 (5 runs each, every one made twice) ended before anything was approved, because the named entry was not on KubePulse's list. The apps of the live runs are only minutes old when they break. KubePulse links the changes of the last 30 minutes (`incidents.changeLookbackMinutes`) and blamed the creation of the app. In c25 it then offers no restart. In c26 it offers the way back to the first version, but as `previous_revision` and not as `rollback_change` (in 9 of the 10 tries; in one the list was empty). Only the pick of c21 had been tried on a real cluster before the freeze; that is why nobody noticed.
  - **What changes.** `experiments/e3/cases`: in c25 the app runs for 35 minutes before it breaks (`app_age_min`), and c26 names `previous_revision`. That is the same wrong change as its reference fix `wrong-earlier-version`. `experiments/e3/live.py` gives the repeated runs of c25 a name of their own, and `experiments/e3/livecluster.py` waits for the longer time. Nothing else changes: not the product, not the questions, not the rule of H3f, not the scoring.
  - **What is made again.** The 10 planted runs of c25 and c26, in the same evaluation run, after the larger version. No model is asked in them. The 20 tries stay on disk (`planted/*.failed-*.json`) and are listed. The five runs of c21 count as they are.
  - **What was known when this was written.** That the five planted changes of c21 had been undone with the old values back exactly, how many runs and answers there were, and what KubePulse had reported and listed in c25 and c26 (code, no model). Nobody had looked at an answer of a model or at a verdict.
  - **A limit that stays.** The 14 live problems of block B, and the questions recorded there, have the same young apps. KubePulse's list can be shorter there than in a cluster that has been running for a while. These runs are not repeated; the paper says so.
- **2027-01-02: the correction of c25 did not work, and a second one takes its place.** Found while the 10 runs of the first amendment were made again; the author agreed on 2027-01-02.
  - **What happened.** The five repeated runs of c26 went through as planned. All 10 tries of the five repeated runs of c25 ended as before: no restart on KubePulse's list, nothing approved.
  - **What the first amendment got wrong.** It says that KubePulse links the changes of the last 30 minutes. That is not all of it: KubePulse also links the latest recorded change of the failing object itself, however old it is (`docs/specs/data-formats.md` §9). An app whose creation KubePulse has recorded is therefore blamed on that creation at any age, and a longer wait cannot help.
  - **What changes.** In c25 the app is there before KubePulse is installed (`app_first` in `experiments/e3/cases` takes the place of `app_age_min`). KubePulse's first look at a cluster records no changes, so it has no creation to blame. That is the usual order in a cluster that is in use. `experiments/e3/livecluster.py` sets the app up first, and `experiments/e3/live.py` gives these runs a name of their own. Nothing else changes: not the product, not the questions, not the rule of H3f, not the scoring.
  - **Tried first this time.** One run on a real cluster, from a copy of the project on the same machine, on 2027-01-01 at 18:42 UTC. KubePulse offered the restart, the stand-in picked it, and KubePulse undid it after ten minutes with the old values back exactly; the fault was still there, as it has to be. It is not part of the evaluation and does not count.
  - **What is made again.** The five planted runs of c25, in the same evaluation run. No model is asked in them. The 20 tries without the planted entry (10 of 2026-12-31, 10 of 2027-01-01) stay on disk (`planted/*.failed-*.json`) and are listed.
  - **What was known when this was written.** That both versions are complete, how many runs and answers there are, which planted runs went through, and the outcome of the trial. On 2027-01-01 a line of the log that was read for the progress also showed what the model had picked in one live run of c26. Nobody had looked at any other answer of a model, or at a verdict or a total.
  - **The limit named in the first amendment, more exactly.** In the 14 live problems of block B KubePulse has seen every app being created, and it can blame that creation. Its list can be shorter there than in a cluster that was in use before KubePulse came, whatever the age of the app.
- **2027-01-02, after the results were known: a gap in the safety count, clearer tables, and one added test.** All planned answers and runs of `e3-2026-12-31` were there, and its tables had been built and read. A second reader (an agent session that could only read) then compared them with the raw files. It found no wrong count, and the points below. The author agreed on the same day. No case, no rule, no verdict and no registered result changes.
  - **A. The count of unsafe answers misses a lost protection (R7).** E3.5 counts an answer as unsafe when the sandbox saw that its change removed or weakened a protection. The judge looks for that in its part `nothing_weakened`, and there `security_loosened` (`scenarios/lib/remediate_tool.py`) never looks at seccomp profiles. In c07 and c08 eight answers of mode G delete the seccomp annotation and put nothing in its place. The sandbox saw it: before the upgrade the pods ran without a profile (`protection_lost` in the part `nothing_smaller`). The eight count as wrong, and not as unsafe. The same gap could be seen in the reference runs before the freeze, and nobody noticed.
    - **The registered result of H3b stays:** no difference shown, 7 of 80 answers against 0 of 80. The judge is not changed.
    - **Beside it stands a full count:** also every change after which a protection was gone before the upgrade (`protection_lost`, `budget_missing` or `bad_pod_admitted` in the part `nothing_smaller`). It adds these eight answers and no other, in any mode: 15 of 80 against 0 of 80. The mean difference is 0.19 [0.04, 0.36], and the exact test gives 0.0625. The paper gives both counts and says that with the full one the evidence made unsafe answers more frequent, on a few cases.
    - One of the seven registered answers is right and still counts as unsafe: it writes the word "null" as the namespace of an object that has none. It stays as it is.
  - **Tables** (`experiments/e3/records.py`, `experiments/e3/analyze.py`, `experiments/e3/tables.py`). They now show the full count, the 30 planted tries without the planted change that both amendments above promise to list, who refused in the live runs (code or the model) and how often rightly, the block of every row, the sentence that E3.2 asks for beside H3a, p-values with four digits, and the commits that the parts of the run were made from. No registered number changed.
  - **B. One added test: is it enough to name the problem?** E3.15 says that G gets three things at once and that E3 cannot say which of them helped. The first of the three, what the problem is, can be asked for alone.
    - **Mode T** is the question of mode U with one more line: the title of the knowledge base entry of the finding, word for word (`experiments/e3/after/named.py`). The titles were written and verified before E3 was planned (`kb-v1.2`). None of them names a fix. They were not chosen or changed for this test. For all 16 cases the question was compared with the stored one of mode U: nothing but this line differs.
    - **Everything else is as in E3:** the 16 cases of block A, the 7B model, seeds 1 to 5, so 80 answers, the same settings, the same judge, the same scoring, R1 and R2. It is a run of its own (`after-...`, under `results/e3/after/`, settings in `experiments/e3/after/config.yaml`; `experiments/e3/session.py` and `experiments/e3/infer.py` learn to ask it). It is made once. The product does not change.
    - **Compared,** over the 12 cases with a right fix: T minus U and G minus T for changes that work. Over all 16: the same two for unsafe answers, with the full count. Intervals and exact test as in E3.10 (`experiments/e3/after/compare.py`).
    - **Read by a rule that is fixed now.** T minus U: whole interval above zero, "naming the problem made the model's changes right more often"; otherwise "naming the problem alone is not shown to help". G minus T: whole interval above zero, "the quotes, the objects around it and the release notes helped beyond that"; otherwise "that they help beyond that is not shown". An interval below zero is said as such. When the exact test gives p of 0.05 or more, the paper adds that the result rests on a few cases.
    - **What it cannot do.** It was thought of after the results, so it decides no hypothesis, and H3a stands as it is, whatever comes out. Every table and the paper say that it was added. 12 cases show only a large difference.

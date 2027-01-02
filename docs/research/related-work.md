# Related work (living document)

Rules are in the `related-work-check` skill. "Verified" means a source was opened on that date. It does not mean every capability of the tool was checked.

## Verified (sources opened 2026-12-11)

| Name | Type | What it does | Evidence | Overlap with KubePulse | Difference |
|---|---|---|---|---|---|
| Chkk | Commercial product | Kubernetes availability platform: Risk Ledger, Artifact Register, and an Upgrade Copilot that builds pre-verified upgrade plans; "Collective Learning" curates known failures | cloudnativenow.com/features/chkk-launches-platform-to-maximize-kubernetes-availability/ ; chkk.io | **High** for RQ1 (pre-upgrade risk) | Closed and not reproducible; method undocumented. KubePulse is an open method plus benchmark with counterfactual selector and taint semantics. Compare qualitatively only |
| Red Hat Insights "Upgrade Risks" | Product feature | Checklist of known upgrade risks for OpenShift fleets from remote-health data (operator conditions, alerts) | redhat.com/en/blog/red-hat-insights-upgrade-risks-red-hat-openshift | Medium | OpenShift-only and telemetry-driven |
| Provider pre-upgrade checks | Product features | Provider-side checks before upgrades; for example, CoreWeave CKS makes a cluster ineligible when deprecated APIs are in use | docs.coreweave.com/changelog/release-notes/cks-kubernetes-upgrade | Medium (API category) | Provider-specific and closed |
| Coroot | Open-source observability | eBPF metrics, logs and traces; SLO alerting; AI root-cause analysis; deployment tracking that detects app rollouts via kube-state-metrics and compares releases | docs.coroot.com/inspections/deployment-tracking ; coroot.com | Medium | Reactive and app-rollout focused; no documented pre-upgrade configuration analysis (recheck before the paper) |
| Gandalf (NSDI '20) | Paper (Microsoft Azure) | Safe-deployment analytics: correlates fault signals with ongoing rollouts (spatial and temporal correlation), ranks culprit rollouts, decides stop or proceed | usenix.org/conference/nsdi20/presentation/li | RQ2 prior art | Azure-internal, generic rollouts. KubePulse targets Kubernetes upgrades, is open, and adds pre-change analysis |
| SCWarn (ESEC/FSE '21) | Paper | Identifies bad software changes via multimodal anomaly detection; their study attributes about 50.4% of incidents at a large bank to bad changes | doi.org/10.1145/3468264.3468543 | RQ2 prior art; motivation statistic | Application changes, not infrastructure upgrades |
| AIOpsLab (MLSys '25) | Framework and paper | Deploys microservice environments, injects faults, generates workloads, exports telemetry, evaluates AI agents end to end; MIT licence | arxiv.org/abs/2501.06706 ; microsoft.com research page | RQ3/RQ4 evaluation harness | Not about upgrade risk |
| Toto and BOOM (Datadog) | Model and benchmark | 151M-parameter decoder-only time-series foundation model for observability (Apache-2.0); BOOM has 350M observations across 2,807 series | arxiv.org/abs/2505.14766 | Optional RQ2 detector | n/a |
| Reddit Pi-Day postmortem | Incident report | 1.23 → 1.24 upgrade; route reflectors selected via the master label; 314-minute outage; restore from backup | reddit.com/r/RedditEng/comments/11xx5o0/ | Motivation; S1 | n/a |
| KEP-2067 | Upstream design | Rename the kubeadm `master` label and taint to `control-plane` | github.com/kubernetes/enhancements (keps/sig-cluster-lifecycle/kubeadm/2067-rename-master-label-taint) | KB source | n/a |
| Kubernetes failure stories | Curated list | Public Kubernetes incident reports, including the Reddit outage | codeberg.org/hjacobs/kubernetes-failure-stories | Held-out incident study source | n/a |

## Verified (sources opened 2026-12-12)

Each row gives the URL, where in the source the quote sits, and a verbatim quote of under 25 words.

| Name | Type | What it does | Evidence | Overlap with KubePulse | Difference |
|---|---|---|---|---|---|
| ctest: Sun et al., "Testing Configuration Changes in Context to Prevent Production Failures" (OSDI '20) | Paper | Connects production configuration values to existing software tests ("ctests") so a configuration change is tested against the code it affects; generated from tests in five cloud systems | usenix.org/conference/osdi20/presentation/sun, abstract ¶2 s1: "We present ctests, a new type of tests for detecting failure-inducing configuration changes to prevent production failures." | RQ1 prior art (configuration-change risk before deployment) | Tests application configuration through unit tests of the system's own code. KubePulse analyses cluster-object configuration against version changes, with no test suite |
| Sieve: Sun et al., "Automatic Reliability Testing For Cluster Management Controllers" (OSDI '22) | Paper and tool | Perturbs a controller's view of cluster state and compares state evolution with and without perturbation to find safety and liveness bugs in Kubernetes controllers and operators | usenix.org/conference/osdi22/presentation/sun, abstract ¶2 s1: "We present Sieve, the first automatic reliability-testing tool for cluster-management controllers." | Low to medium (Kubernetes reliability; testing technique) | Finds bugs in controller code during development. KubePulse predicts and detects upgrade breakage in a running cluster's configuration |
| Chronos: Ansari et al., "Chronos: Learning the Language of Time Series" | Model and paper (arXiv 2403.07815, read v3 of 4 Nov 2024; no venue shown on the page) | Pretrained probabilistic forecasting: scales and quantizes values into tokens and trains T5-family language models on them | arxiv.org/abs/2403.07815v3, abstract s1: "We introduce Chronos, a simple yet effective framework for pretrained probabilistic time series models." | Optional RQ2 detector (forecast-residual anomaly scoring) | n/a (component, not a competing system) |
| ITBench: Jha et al., "ITBench: Evaluating AI Agents across Diverse Real-World IT Automation Tasks" | Framework and paper (arXiv 2502.05352, read v1 of 7 Feb 2025; no venue shown on the page) | Benchmarking framework for AI agents on SRE, CISO and FinOps tasks, with 94 initial real-world scenarios | arxiv.org/abs/2502.05352v1, abstract s3: "ITBench includes an initial set of 94 real-world scenarios, which can be easily extended by community contributions." | RQ3/RQ4 evaluation design (agent benchmarks on injected faults) | General IT automation, not upgrade risk. KubePulse validates fixes by re-injecting the scenario's fault |

## Verified (sources opened 2026-12-24)

Opened with WebFetch while drafting the SCSE paper. The first part adds a location and a verbatim quote (under 25 words) to rows of 2026-12-11 that had none; the second part adds new rows. Bibliographic details (authors, venue, pages) were read from the same pages, or from Crossref for SCWarn, whose ACM page refused the fetch (HTTP 403). The paper cites only these rows and the 2026-12-12 ones.

**Quotes for rows verified on 2026-12-11**

| Name | URL, location | Verbatim quote | Bibliographic details |
|---|---|---|---|
| Gandalf (NSDI '20) | usenix.org/conference/nsdi20/presentation/li, abstract | "The analysis result will decide whether a rollout is safe to proceed or should be stopped." | Li, Cheng, Hsieh, Dang, Huang, Singh, Yang, Lin, Wu, Levy, Chintalapati; NSDI '20, pp. 389–402 |
| SCWarn (ESEC/FSE '21) | api.crossref.org/works/10.1145/3468264.3468543, title (abstract not served) | "Identifying bad software changes via multimodal anomaly detection for online service systems" | Zhao, Chen, Yu, Wang, Li, Qiu, Xu, Zhang, Sui, Pei; ESEC/FSE 2021, pp. 527–539. The 50.4% statistic of the 2026-12-11 row is **not** re-checked (abstract not served): do not cite it |
| AIOpsLab | arxiv.org/abs/2501.06706 (v1, 12 Jan 2025), abstract | "not only deploys microservice cloud environments, injects faults, generates workloads, and exports telemetry data" | Chen, Shetty, Somashekar, Ma, Simmhan, Mace, Bansal, Wang, Rajmohan. The arXiv page shows no venue; the MLSys '25 venue of the 2026-12-11 row is not re-checked |
| Toto and BOOM | arxiv.org/abs/2505.14766 (v2, 4 Nov 2025; v1 20 May 2025), abstract | "We introduce Toto, a time series forecasting foundation model with 151 million parameters." | Cohen, Khwaja, Doubli, … , Talwalkar, Abou-Amal (19 authors). Title "This Time is Different: An Observability Perspective on Time Series Foundation Models" |
| Coroot deployment tracking | docs.coroot.com/inspections/deployment-tracking | "Coroot audits each application 30 minutes after its new version is deployed" | Repository github.com/coroot/coroot shows the Apache-2.0 licence |
| KEP-2067 | github.com/kubernetes/enhancements, keps/sig-cluster-lifecycle/kubeadm/2067-rename-master-label-taint/README.md, summary | "it should be renamed to `node-role.kubernetes.io/control-plane`." | The KEP gives 1.24 for removing the old label as an estimate ("Estimated 1.24, but may depend on user feedback") |
| Red Hat Insights Upgrade Risks | redhat.com/en/blog/red-hat-insights-upgrade-risks-red-hat-openshift (T. Dosek, 26 Apr 2023) | "will show you a checklist of known risks present in your cluster" | Data from clusters connected through OpenShift Remote Health monitoring |
| CoreWeave CKS pre-upgrade check | docs.coreweave.com/changelog/release-notes/cks-kubernetes-upgrade (31 Jul 2025) | "If a cluster uses Kubernetes APIs that are deprecated in the target version, the upgrade cannot proceed." | Provider release note |
| Chkk | chkk.io (home page, title "Chkk - Agentic Lifecycle Management Platform For Cloud Native") | "Generate IaC pull requests and validate safety before, during, and after every action." | Primary source replaces the secondary cloudnativenow.com article for capability wording; method still undocumented |
| Kubernetes failure stories | codeberg.org/hjacobs/kubernetes-failure-stories, README | "A compiled list of links to public failure stories related to Kubernetes." | Lists "You Broke Reddit: The Pi-Day Outage - Reddit - blog post 2023" (involved: Calico CNI, Upgrades, labels) |

**New rows**

| Name | Type | What it does | Evidence | Overlap with KubePulse | Difference |
|---|---|---|---|---|---|
| Pluto (FairwindsOps), v5.24.7 | Open-source CLI | Finds deprecated and removed Kubernetes apiVersions in files and Helm releases | github.com/FairwindsOps/pluto/blob/v5.24.7/README.md, first paragraph: "Pluto is a utility to help users find deprecated Kubernetes apiVersions in their code repositories and their helm releases." | E1 baseline (API category) | API versions only |
| kubent (doitintl/kube-no-trouble), 0.7.3 | Open-source CLI | Checks a cluster (or files) for deprecated API versions | github.com/doitintl/kube-no-trouble/blob/0.7.3/README.md, tagline: "Easily check your clusters for use of deprecated APIs" | E1 baseline (API category) | API versions only |
| kubepug, v1.7.1 | Open-source kubectl plugin | Checks a cluster or input files against generated API-deprecation data | raw.githubusercontent.com/kubepug/kubepug/v1.7.1/README.md, title and bullet 2: "Deprecations  AKA KubePug - Pre UpGrade (Checker)"; "Verifies the current Kubernetes cluster or input files checking whether exists objects in this deprecated API Versions" | E1 baseline (API category) | API versions only |
| K8sGPT | Open-source CLI (Apache-2.0) | LLM-assisted scanning and triage of cluster problems | github.com/k8sgpt-ai/k8sgpt, README first sentence: "`k8sgpt` is a tool for scanning your Kubernetes clusters, diagnosing, and triaging issues in simple English." Page links release v0.4.41 (pin before E3) | E3 reference; incidents (product) | Explains rather than validates patches; capability checked only at this level |

## Verified (sources opened 2026-12-26)

Methods the paper names. Bibliographic details from Crossref; the papers themselves were not opened, so cite them only as the origin of the method.

| Name | URL, location | Verbatim quote | Bibliographic details |
|---|---|---|---|
| Isolation Forest | api.crossref.org/works/10.1109/icdm.2008.17, title | "Isolation Forest" | Liu, Ting, Zhou; 2008 Eighth IEEE International Conference on Data Mining, pp. 413–422 |
| Holt-Winters | api.crossref.org/works/10.1287/mnsc.6.3.324, title | "Forecasting Sales by Exponentially Weighted Moving Averages" | Winters; Management Science 6(3), 1960, pp. 324–342 |
| BM25 | api.crossref.org/works/10.1561/1500000019, title | "The Probabilistic Relevance Framework: BM25 and Beyond" | Robertson, Zaragoza; Foundations and Trends in Information Retrieval 4(1–2), 2009, pp. 1–174 |

### Automated remediation and local models (RQ3)

Opened on 2026-12-26 while planning RQ3. Quotes are verbatim, under 25 words. The queries are in [`search-log.md`](search-log.md).

| Name | Type | What it does | Evidence | Overlap with KubePulse | Difference |
|---|---|---|---|---|---|
| K8sGPT operator, auto remediation (alpha) | Open-source operator, release v0.2.29 of 2026-08-13 | Applies one image replacement per registered workload policy through a `Mutation`, then watches the related result | raw.githubusercontent.com/k8sgpt-ai/k8sgpt-operator/main/AUTO_REMEDIATION.md (branch `main`, not a tag): "Rollback is not implemented. Deleting a Mutation does not revert a change already applied to the target resource."; not provided: "A human-approval or proposal-only mode." | Fixes workloads from inside the cluster; can use a local backend (LocalAI) | No approval, no undo, images only. The page says "Auto remediation is experimental and must not be relied on for production changes without independent review." |
| HolmesGPT | Open-source agent | Investigates alerts by calling read-only tools; an operator mode runs in the background and can open pull requests; a separate remediation server is optional | raw.githubusercontent.com/HolmesGPT/holmesgpt/master/README.md, "Data Privacy" part (branch `master`, not a tag): "By design, HolmesGPT has **read-only access** and respects RBAC permissions."; "New: Operator Mode" part, with the GitHub integration: "it can even open PRs to fix what it finds" | LLM investigation of incidents | The README names hosted providers (OpenAI, Anthropic, Azure, Bedrock, Gemini, "and more"); the core tool does not change the cluster |
| ARBITER: Habibi, Leon-Garcia | Paper, arXiv 2607.19182 (Jul 2026) | An LLM proposes typed actions; a deterministic validator and an operator approve them before execution | arxiv.org/abs/2607.19182: "still requires deterministic validation and operator approval before execution."; "rolls back if the action's rollback trigger fires inside the observation window." | Typed actions, approval, rollback in a watch window: the closest design to KubePulse's | Hosted Claude models |
| GuardedAct: Cai et al. | Paper, arXiv 2609.11264 (10 Sep 2026; PDF read) | Guards an LLM's recovery actions; 5 faults, 500 trials: 87.4% recovered, collateral damage 25.6% to 5.2%, 35% needed a person, 90% of rollbacks succeeded | arxiv.org/abs/2609.11264: "a frontier proprietary LLM (GPT-4-level)" | Guarded actions and rollback, measured | One large hosted model |
| KubeIntellect | Paper, arXiv 2509.02449 | LLM agents operate Kubernetes with a person in the loop | arxiv.org/abs/2509.02449, abstract: "supports natural language interaction across the full spectrum of Kubernetes API operations, including read, write, delete, exec"; "human-in-the-loop clarification" | Person in the loop | Hosted model |
| MicroRemed | Paper and benchmark, arXiv 2511.01166 | Runs the playbooks nine LLMs write for microservice faults | arxiv.org/abs/2511.01166: "even under the easiest level of the benchmark, ThinkRemed fails to reach 50% accuracy" | Judges a fix by executing it | Free-form playbooks; no approval |
| R2Act | Paper, arXiv 2607.04623 | 302 incidents; checks whether an agent's action really recovers the system | arxiv.org/abs/2607.04623: "recovery validity remains only 36.8%–60.3%" | Measures recovery, not plausibility | Benchmark, not a tool |
| TriFleetRCA | Paper, arXiv 2609.23766 | Root-cause analysis with a local 14B model on one GPU; four injected faults, 100 analyses | arxiv.org/abs/2609.23766 (v2), abstract: "a pipeline running entirely on one on-premise GPU"; "with Qwen2.5-14B-Instruct at temperature 0" | Local models | Recommends only; needs a GPU |
| MetaKube | Paper, arXiv 2603.23580 | Kubernetes diagnosis with a fine-tuned Qwen3-8B | arxiv.org/abs/2603.23580, abstract: "a locally-deployable 8B model enhanced through domain-specific post-training on our 7,000-sample Kubernetes Fault Resolution Dataset" | Small local model | Diagnosis only |
| Qwen2.5 Technical Report | Paper, arXiv 2412.15115 v2 | The model family of KubePulse's default in-cluster model | arxiv.org/abs/2412.15115: "sizes of 0.5B, 1.5B, 3B, 7B, 14B, 32B, and 72B parameters" | Component | n/a. The GGUF cards of the 1.5B and 7B Instruct models state "License: apache-2.0" |
| llama.cpp server | Open-source software (MIT) | Serves the in-cluster model on CPUs behind an OpenAI-compatible API | github.com/ggml-org/llama.cpp, server README: "Schema-constrained JSON response format" | Component | n/a |

Among these, none reports results for a small model on ordinary CPUs inside the cluster it repairs. That is an observation about this list, not a novelty claim: "first" or "only" needs the logged search of the `related-work-check` skill.

## Verified (sources opened 2027-01-02)

From the logged search of the same day ([`search-log.md`](search-log.md)). Papers: title and abstract. Tools: README or official documentation, branch `main` or `master` and not a tag. kube-upgrade-check v0.2.1 and KubePreflight v1.3.1 were run later the same day (PREREG E1, amendment of 2027-01-02; `results/summary/e1-added/`); the others were not.

### Upgrade checks (RQ1)

| Name | Type | What it does | Evidence | Overlap with KubePulse | Difference |
|---|---|---|---|---|---|
| kube-upgrade-check (Runtimez), v0.2.1, first release 2026-09-02 | Open-source kubectl plugin (Apache-2.0) | Removed APIs (97 rules), control-plane and kubelet settings (449), volume plugins, node runtime, add-on versions, and release-note rules (143) | github.com/runtimez-com/kube-upgrade-check, README, "What it checks": "Rules extracted from each Kubernetes changelog with the sentence they rest on" | **High**: quoted release-note rules, drain blockers, webhooks. More rules than our KB | The Kubernetes rule files cover 1.30 to 1.37 and hold no rule for the 1.24 label or taint (files read 2027-01-02). No effect on node selection described |
| KubePreflight, v1.3, created 2026-07-04 | Open-source CLI (Apache-2.0) | 31 checks: removed APIs, webhooks, disruption budgets, drain blockers, add-ons, skew, EKS insights | github.com/imneeteeshyadav98/kubepreflight, README, "What it checks", NODE-003: "Deprecated `node-role.kubernetes.io/master` scheduling label"; data source "Live and manifest workload pod templates" | **High**: finds the removed label in workloads | Warns that the label is used. Pod templates only, so not Calico's `BGPPeer`; no before and after |
| eksup | Open-source CLI (Apache-2.0) | Checks an EKS cluster before an upgrade: version skew, replicas, budgets, add-ons, retired features | github.com/clowdhaus/eksup, docs/info/checks.md, K8S004: "Missing PodDisruptionBudget" | Medium | EKS only |
| Shoalcheck | Commercial with an open scanner; CNCF landscape entry | Answers whether a node can be drained, a zone lost or a version reached | shoalcheck.com: "this model checks a subset of what the scheduler checks: it can say a change will stop, and it cannot promise one will succeed." | **High** in method: it works out which workloads no remaining node accepts | For a lost node or zone, not for labels and taints that an upgrade changes, as far as its pages say |
| mirops, created 2025-11-10 | Open-source operator (Apache-2.0) | Live dependency graph; optional upgrade analysis (add-ons, removed APIs, drain blockers); optional model; repairs after approval | github.com/miropshq/mirops, README: "AI reasoning that nudges the score, never the verdict, and `RemediationPlan` actions that run only after you approve them." | **High** for the combination | Hosted model keys; actions are restart, delete, scale and cordon (docs.mirops.com/operator/remediation: "Structural fixes … stay in your hands"). No undo and no evaluation described |
| Amazon EKS cluster insights | Provider feature | Scans every EKS cluster for upgrade problems | docs.aws.amazon.com/eks/latest/userguide/cluster-insights.html: "automatic, recurring checks against an Amazon EKS curated list of insights" | Medium | EKS only |
| GoNoGo (Fairwinds), alpha | Open-source CLI | Checks add-on upgrades against a specification that the user writes | github.com/FairwindsOps/gonogo, README: "GoNoGo is a utility to help users determine upgrade confidence around Kubernetes cluster addons." | Low to medium | Add-ons only |
| Zhang et al. (SOSP 2021) | Paper | 123 upgrade failures in 8 distributed systems; a tester and a static checker | doi.org/10.1145/3477132.3483577, abstract: "an in-depth study of 123 real-world upgrade failures" | Motivation | Data formats and code of the system itself, not the configuration around it |
| Chen et al. (ESEC/FSE 2020), cDep | Paper | Dependencies between configuration parameters in 16 systems | doi.org/10.1145/3368089.3409727, abstract: "We find and manually analyze 521 configuration dependencies." | Related method | Parameters of one software stack, not objects of a cluster |
| Zhang et al. (IEEE TSE 2026) | Paper | 719 configuration defects in Kubernetes scripts, 15 categories, 8 static tools | doi.org/10.1109/tse.2026.3659785, abstract: "We study 719 defects that we extract from 2,260 Kubernetes configuration scripts" | Background | Defects in general, not upgrades |
| Barros (preprint, Zenodo, 12 Dec 2026) | Preprint | How public Helm charts follow API removals | doi.org/10.5281/zenodo.25136604, abstract: "6.3% (95% CI 5.9-6.7) still emit an API that Kubernetes 1.35, the oldest maintained release, does not serve" | Motivation for RQ1 | API versions only; not peer-reviewed |

### Repairs by a language model (RQ3)

| Name | Type | What it does | Evidence | Overlap with KubePulse | Difference |
|---|---|---|---|---|---|
| KuTIE: Shaikh | Paper, arXiv 2607.25995 v2 (Jul 2026) | Measures whether live cluster context makes security patches right more often | abstract: "topology context raises topology-dependent patch correctness from 11.1% to 78.0%" | **High**: the same question as RQ3, with a larger effect | Security findings, not upgrades |
| Davineni, KubeAstra | Paper, arXiv 2609.00227 (Aug 2026) | The model names resource, field and value; code makes the edit | abstract: "The agent emits only a structured field-change intent" | **High**: code writes the change | The claim is the faithful edit; whether the change is right "is left to human PR review" |
| Wiesinger et al. (SEAMS 2026) | Paper | Self-healing in Kubernetes with small models on the operator's own hardware | doi.org/10.1145/3788550.3794882, abstract: "investigates the feasibility of using low-parameter, on-premise LLMs for self-healing" | **High**: small local models | The model acts and refines "based on cluster feedback until remediation execution and recovery are successful"; 15 runtime faults |
| OperAID: de Castro et al. (NetSoft 2026) | Paper | Judges repairs by running them on a 5G core in Kubernetes | doi.org/10.1109/netsoft70012.2026.11603505, abstract: "tool access increases average performance from 10.9 % to 61.1 %" | Judges by execution. **Speaks for letting a model ask for evidence**, which KubePulse does not do | Runtime faults |
| VeriOps-Agent: Zheng et al. (ICIPAI 2026) | Paper | An evidence gate decides whether a repair may run | doi.org/10.1109/icipai70034.2026.11605740, abstract: "reduces the wrong fix rate by approximately 50-55%" | Evidence and safety before action | Runs without a person above a threshold |
| KubeRepair: Liu et al. (AIEA 2026) | Paper | Patches for manifests, checked by policy and dry run | doi.org/10.1109/aiea70743.2026.11632831, abstract: "an 87.1% repair success rate" | Validation chain | Manifests, not a running cluster |
| Ghorab et al. (AIware 2026) | Paper | Repairs of security misconfigurations with more and more context | doi.org/10.1145/3805760.3814908, abstract: "contextual grounding significantly improves correction accuracy" | Same direction as RQ3 | Security misconfigurations |
| Kubernaut, created 2025-09-25 | Open-source platform (Apache-2.0) | An agent investigates, picks a workflow from a catalog, runs it and checks the result | github.com/jordigilh/kubernaut, README: "Selects and executes a workflow from a searchable catalog via Tekton Pipelines, Kubernetes Jobs, or Ansible (AWX/AAP), with optional human approval gates" | **High**: picking instead of writing, approval, a check afterwards | The catalog is written by people, not computed per problem; no undo in the README; no upgrade check |
| kubemend, 0.11.0 | Open-source agent | Diagnoses with read-only tools, proposes a pull request only | pypi.org/project/kubemend: "the model's claim of success is never trusted." | Checks the model's answer itself | Cannot write to the cluster at all |

## UNVERIFIED (from memory; open before citing)

- **API scanners:** Pluto, kubent and kubepug are verified above at their pinned tags (2026-12-24) for scope only. Their flags were checked from each version's `--help` in `experiments/e1/README.md`.
- **LLM operations tools:** kubectl-ai. (K8sGPT and HolmesGPT: verified above.)
- **Commercial AIOps:** Datadog Watchdog, Dynatrace Davis, Komodor, Causely.
- Netdata on-node machine-learning anomaly detection.
- Acto (SOSP 2023): reliability testing of Kubernetes operators.
- Automated canary analysis (Kayenta) and FUNNEL (assessing software changes).
- Log analysis: Drain, DeepLog, LogBERT, LogHub.

## Search log

Searches are recorded in [`search-log.md`](search-log.md): date, query, source, number of results, and which were relevant.

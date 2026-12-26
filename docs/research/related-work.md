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

## UNVERIFIED (from memory; open before citing)

- **API scanners:** Pluto, kubent and kubepug are verified above at their pinned tags (2026-12-24) for scope only. Their flags were checked from each version's `--help` in `experiments/e1/README.md`.
- **LLM operations tools:** HolmesGPT (Robusta), kubectl-ai. (K8sGPT: verified above.)
- **Commercial AIOps:** Datadog Watchdog, Dynatrace Davis, Komodor, Causely.
- Netdata on-node machine-learning anomaly detection.
- Zhang et al., "Understanding and Detecting Software Upgrade Failures in Distributed Systems", SOSP 2021.
- Chen et al., "Understanding and Discovering Software Configuration Dependencies in Cloud and Datacenter Systems", ESEC/FSE 2020.
- Acto (SOSP 2023): reliability testing of Kubernetes operators.
- Automated canary analysis (Kayenta) and FUNNEL (assessing software changes).
- Log analysis: Drain, DeepLog, LogBERT, LogHub.

## Search log

Searches are recorded in [`search-log.md`](search-log.md): date, query, source, number of results, and which were relevant.

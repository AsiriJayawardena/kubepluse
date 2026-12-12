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

## UNVERIFIED (from memory; open before citing)

- **API scanners:** Pluto (FairwindsOps), kubent (kube-no-trouble), kubepug. Open each README and confirm its flags and scope.
- **LLM operations tools:** K8sGPT, HolmesGPT (Robusta), kubectl-ai.
- **Commercial AIOps:** Datadog Watchdog, Dynatrace Davis, Komodor, Causely.
- Netdata on-node machine-learning anomaly detection.
- Zhang et al., "Understanding and Detecting Software Upgrade Failures in Distributed Systems", SOSP 2021.
- Chen et al., "Understanding and Discovering Software Configuration Dependencies in Cloud and Datacenter Systems", ESEC/FSE 2020.
- Acto (SOSP 2023): reliability testing of Kubernetes operators.
- Automated canary analysis (Kayenta) and FUNNEL (assessing software changes).
- Log analysis: Drain, DeepLog, LogBERT, LogHub.

## Search log

Start `docs/research/search-log.md` on the first literature search. Record the date, query, source, how many results were scanned, and which were relevant.

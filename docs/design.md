# Kubernetes Change-Risk Intelligence Plugin: Design and Research Document

*Name: KubePulse (formerly the working name KubePulse). Author: Asiri. Status: Draft v0.1, December 2026.*

## 1. Summary

KubePulse is an installable Kubernetes plugin that watches cluster activity, models both the cluster's configuration and its runtime behaviour, and warns about risk, especially risk introduced by changes such as version upgrades. It reuses existing technology for telemetry collection, adds its own ML-based risk detection, and uses an LLM only to suggest remediations. ML models and AI providers are swappable through configuration. It installs with Helm on any cluster (cloud or local), runs a lightweight agent on every node, and ships with a dashboard.

**Core claim:** most observability tools explain what is happening; few warn that a planned change is about to break something, and fewer still suggest a grounded fix. KubePulse targets that gap.

## 2. Motivation

In March 2023 Reddit upgraded a production cluster from Kubernetes 1.23 to 1.24 and suffered a long outage. As far as I recall from their public postmortem, Calico route reflectors were selected using the node label node-role.kubernetes.io/master, which was removed in 1.24. The route reflectors disappeared and pod networking broke. Non-prod did not reproduce the failure. (Verify every detail against the postmortem before citing it.)

Three lessons shape the design:

1. **Metrics alone would not have predicted it.** Nothing in runtime telemetry looked abnormal before the upgrade. The risk was a hidden dependency between a configuration selector and a removed label. Detecting this needs analysis of cluster configuration, not only time series.
2. **Metrics would have caught it early during the rollout.** Once the first upgraded node lost connectivity, runtime signals (packet loss, probe failures, pod restarts) changed sharply. A staged rollout with anomaly detection could have paused it.
3. **Observability can fail with the thing it observes.** If agents report over the pod network and the CNI breaks, the monitoring goes dark exactly when it is needed. The design must account for this (section 6.3).

## 3. Existing solutions and positioning

This table is from my own knowledge plus a quick check of the Coroot README. It must be verified in a proper literature and tool survey before claims go in a paper.

| Tool | What it does | Overlap with KubePulse | Gap relative to KubePulse |
| --- | --- | --- | --- |
| Coroot (open source) | eBPF-based metrics, logs, traces; service map; SLO alerting; AI-assisted root cause analysis; tracks every rollout and compares releases; Prometheus-compatible agents; installs into any Kubernetes cluster | High: node agents, dashboard, built-in insights | Reactive to runtime behaviour; no pre-upgrade configuration dependency analysis that I know of |
| Netdata | Per-node agent with on-node ML anomaly detection | Medium: per-node ML | Not focused on upgrade or change risk; verify details |
| Pluto, kubent, kubepug | Detect deprecated or removed Kubernetes APIs before upgrades | Medium: pre-upgrade checks | Static API checks; miss semantic changes such as removed labels and changed defaults |
| K8sGPT, kubectl-ai, Robusta/HolmesGPT | LLM-based diagnosis of existing problems | Medium: remediation suggestions | Reactive; no risk model or change analysis |
| Datadog Watchdog, Dynatrace Davis, Komodor, Causely | Commercial AIOps, anomaly detection, root cause | Medium to high | Proprietary; not reproducible for research; not self-hosted |
| Prometheus + Alertmanager + Grafana | The standard open-source baseline | Collection and dashboards | No intelligence beyond rules |

**Positioning.** KubePulse is not another dashboard. Its contribution is **change-risk intelligence**: (1) pre-change analysis of configuration dependencies, (2) rollout-aware runtime anomaly detection, (3) remediation grounded in release notes and cluster state, all evaluated on reproducible scenarios. The dashboard exists to present these findings. Coroot is the closest project, so read its documentation and code closely before committing to the novelty claim.

## 4. Goals and non-goals

**Goals**

- Install on any conformant cluster with one Helm command and a small values file.
- Run a lightweight agent on every node by default.
- Reuse existing collection technology (OpenTelemetry, kube-state-metrics, node-exporter) instead of rebuilding it.
- Detect upgrade and change risk before and during rollouts.
- Make ML detectors and LLM providers pluggable, including fully local models.
- Provide a dashboard for cluster health, upgrade readiness, and findings.
- Produce a reproducible evaluation (testbed, scenarios, metrics) suitable for a publication.

**Non-goals**

- Building a new time-series database, log store, or tracing backend.
- Autonomous remediation. By default KubePulse gives suggestions and pull requests only. With an optional feature, off by default, it also applies a fix after a person approved that exact change (ADR-0011).
- Replacing Prometheus, Grafana, or a full APM product.
- Training a large model from scratch.

## 5. Research questions and hypotheses

| ID | Question | Hypothesis |
| --- | --- | --- |
| RQ1 | Can configuration-graph analysis predict upgrade breakage before the upgrade, compared with API-deprecation scanners? | It catches semantic breakages (removed labels, changed defaults) that Pluto and kubent miss, with a low false-positive rate. |
| RQ2 | Can rollout-aware anomaly detection catch a failing upgrade before it spreads, and at what false-positive cost? | Comparing upgraded and not-yet-upgraded node cohorts detects failures faster than static thresholds. |
| RQ3 | Does grounding LLM remediation in release notes and cluster state improve fix correctness? | Grounded suggestions are correct more often and unsafe less often than ungrounded ones. |
| RQ4 | Do results hold across model choices, from small local models to large hosted ones? | Grounding narrows the gap between small and large models. |

## 6. Architecture

### 6.1 Layers

```
+--------------------------------------------------------------+
| Dashboard (UI) + API                                         |
+--------------------------------------------------------------+
| Remediation engine (LLM provider interface, validation)      |
+--------------------------------------------------------------+
| Intelligence: pre-change analyzer | runtime detectors (ML)   |
+--------------------------------------------------------------+
| Context graph (config + topology)  | Feature store           |
+--------------------------------------------------------------+
| Collection: node agents (DaemonSet) + existing exporters     |
+--------------------------------------------------------------+
| Kubernetes API server, kubelets, nodes                       |
+--------------------------------------------------------------+
```

### 6.2 Deployment topology

Running everything as a DaemonSet is tempting but wrong. Only node-local work belongs on every node.

| Component | Kind | Why |
| --- | --- | --- |
| kubepulse-agent | DaemonSet | Collects node and container metrics, extracts log patterns locally, runs node-local checks. One per node, tolerates control-plane taints. |
| kubepulse-core | Deployment (leader-elected, 1 to 2 replicas) | Watches the API server once, builds the context graph, runs analyzers and detectors, calls the LLM. Running this per node would multiply API server load and duplicate work. |
| kubepulse-ui | Deployment (or served by core) | Dashboard and API. |
| Metrics storage | Existing Prometheus or VictoriaMetrics, or a bundled small instance | Do not build a TSDB. |
| Findings store | SQLite for local setups, Postgres for larger ones | Findings, evidence, and suggestions. |

### 6.3 Failure-aware design

- **Agents report over the node network.** Use hostNetwork for the agent so reporting still works when the pod network (CNI) is broken.
- **Local buffering.** Agents buffer to local disk and replay when connectivity returns.
- **Silence is a signal.** A missing heartbeat from a node is itself a finding, not a gap to ignore.
- **Upgrade tolerance.** Nodes are drained during upgrades, so agent pods are evicted and recreated. The agent must tolerate this and mark upgrade windows in its data.
- **Priority and limits.** Set a high priority class and strict CPU and memory limits so the agent survives node pressure without causing it.

## 7. Component specifications

### 7.1 Collection layer

- OpenTelemetry Collector or a thin agent for metrics, logs, and optional traces.
- kube-state-metrics for desired versus actual object state.
- node-exporter and cAdvisor (via kubelet) for host and container resources.
- A Kubernetes event exporter, since Events expire quickly.
- Log handling: parse logs into templates (Drain-style) on the node and export counts per template per window, instead of shipping raw logs. This reduces volume and keeps sensitive text on the node.
- eBPF-based network visibility is optional and can come from an existing tool.
- Compatibility mode: if the cluster already runs Prometheus, KubePulse reads from it instead of deploying its own storage.

### 7.2 Context graph

Built from API server informers (read-only, excluding Secrets).

- **Nodes of the graph:** Node, Namespace, Pod, Deployment, DaemonSet, StatefulSet, Service, Ingress, NetworkPolicy, webhook configurations, and selected CRDs (for example CNI resources such as BGP peers and IP pools).
- **Edges:** selects (label or node selector to matched objects), runs-on, owns, routes-to, configures.
- **Snapshots:** versioned snapshots allow diffing before and after a change.
- The key capability is answering: which objects select on label X, field Y, or API Z?

### 7.3 Pre-change analyzer

- **Input:** current context graph, current version, target version.
- **Knowledge base:** a structured list of version changes (removed or renamed labels, removed flags, removed APIs, changed defaults, CNI/CSI compatibility notes), sourced from Kubernetes changelogs, the deprecation guide, and component release notes. Start with a hand-curated set. Later, LLM-assisted extraction with human review.
- **Logic:** for each knowledge-base entry, query the graph for affected objects. Example: entry says label node-role.kubernetes.io/master is removed in 1.24; query finds a CNI resource whose selector uses it; emit a high-severity finding with the evidence.
- **Output:** finding with severity, evidence, affected objects, confidence, and a link to the source note.

### 7.4 Runtime detectors

- **Features per node and workload:** restart rate, pending pods, node conditions, error and warning log template rates, new or rare log templates, probe failures, network drops and retransmits, DNS failures, API server and etcd latency, resource saturation.
- **Modes:**
  - *Baseline mode:* compare against the entity's own history (seasonality-aware).
  - *Cohort mode (rollout-aware):* during an upgrade, compare nodes already upgraded against those not yet upgraded. This needs less history and suits rare events.
- **Detectors (pluggable):** Holt-Winters baseline, Isolation Forest (for example via PyOD), a time-series foundation model such as Toto or Chronos used as a forecaster, and a simple rule baseline.
- **Output:** risk score with the contributing signals, so findings are explainable.

### 7.5 Remediation engine

- **Input:** finding, evidence, relevant graph neighbourhood, retrieved release notes.
- **Output (strict schema):** summary, probable cause, proposed change as a patch or diff, risk of applying it, rollback plan, and confidence.
- **Validation before display:** server-side dry-run, schema validation (kubeconform), and policy checks where available. Suggestions that fail validation are flagged or dropped.
- **Modes:** advise (show only) or pull-request (open a PR against a GitOps repository).
- **Approved fixes (optional, off by default, ADR-0011):** code computes a short list of possible changes, the model picks one and says why, a person approves it, a separate program applies it, and KubePulse undoes it when it did not work.

### 7.6 Dashboard

| View | Contents |
| --- | --- |
| Cluster overview | Overall health, active findings by severity, node and workload status |
| Upgrade readiness | Pre-flight report for a chosen target version, with evidence per finding |
| Rollout monitor | Live cohort comparison during an upgrade, with a recommended pause or continue |
| Nodes and workloads | Per-entity metrics, log pattern trends, risk scores |
| Timeline | Events, config changes, and findings on one time axis |
| Finding detail | Evidence, contributing signals, suggested remediation, validation result |
| Settings | Detectors, providers, thresholds, redaction rules |

### 7.7 Technology suggestions

Suggestions only; choose based on what you want to learn.

- **Agent:** reuse OpenTelemetry Collector where possible; write custom node logic in Go for a small footprint, or Python if footprint is not a research concern.
- **Core:** Python with FastAPI keeps the ML ecosystem close and speeds up research iteration. A Go controller is an alternative if you want a native operator.
- **UI:** React.
- **Packaging:** Helm chart plus a small set of CRDs.

## 8. Configuration

Example values.yaml (illustrative, not final):

```yaml
agent:
  enabled: true
  hostNetwork: true
  tolerateControlPlane: true
  resources:
    cpu: 100m
    memory: 128Mi

collection:
  mode: bundled            # bundled | existing-prometheus
  prometheusUrl: ''        # used when mode is existing-prometheus
  logPatterns: true

intelligence:
  preChange:
    enabled: true
    targetVersion: 1.24
  runtime:
    mode: cohort           # baseline | cohort
    detectors:
      - name: holt-winters
      - name: isolation-forest
      - name: toto
        modelPath: /models/toto

remediation:
  mode: advise             # advise | pull-request
  provider:
    type: openai-compatible
    baseUrl: http://ollama.kubepulse.svc:11434/v1
    model: local-model-name
  redaction:
    enabled: true
    mask: [ips, hostnames, tokens]

dashboard:
  enabled: true
  ingress:
    enabled: false
```

A custom resource can request a one-off analysis:

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: UpgradeAssessment
metadata:
  name: to-1-24
spec:
  targetVersion: 1.24
  scope: cluster
```

## 9. Pluggable interfaces

```python
class Detector(Protocol):
    name: str
    def fit(self, history: FeatureFrame) -> None: ...
    def score(self, window: FeatureFrame) -> DetectionResult: ...
    # DetectionResult: risk (0..1), contributing_signals, explanation

class LLMProvider(Protocol):
    def complete(self, prompt: Prompt, schema: JsonSchema) -> StructuredOutput: ...
    # Implementations: openai-compatible (covers many hosted and local runtimes),
    # plus optional native adapters for specific platforms
```

Rules: detectors never see raw secrets; providers receive only redacted, size-limited context; every provider call is logged with the exact prompt for audit and for evaluation.

## 10. Security and privacy

- Read-only ClusterRole. Secrets are explicitly excluded from informers.
- Redaction layer before any data leaves the cluster (IPs, hostnames, tokens, optionally namespaces).
- Local-model option for air-gapped or sensitive environments.
- Nothing is applied without a person's approval of that exact change (ADR-0011). The program that applies it is separate, installed only when the feature is on, and never talks to the model.
- Audit log of prompts, responses, and validation outcomes.
- Agent runs with least privilege. hostNetwork is the only elevated setting needed for failure-aware reporting; document the trade-off.

## 11. Testbed and fault scenarios

Use kind multi-node clusters (scripted, reproducible) with a chosen CNI (Calico for the Reddit replay). Each scenario has a fault-injection script, a ground-truth label, and a control run without the fault.

| ID | Scenario | Detection mode expected |
| --- | --- | --- |
| S1 | Reddit replay: 1.23 to 1.24 upgrade with Calico route reflectors selected by the removed master label | Pre-change (RQ1), then runtime (RQ2) |
| S2 | Removed API versions in manifests (for example Ingress beta APIs, PodSecurityPolicy) | Pre-change |
| S3 | Admission webhook with failure policy Fail becomes unavailable and blocks pod creation | Runtime |
| S4 | CNI MTU mismatch causing packet loss on some nodes | Runtime |
| S5 | CoreDNS misconfiguration | Runtime |
| S6 | PodDisruptionBudget blocks node drain during upgrade | Rollout monitor |
| S7 | Node memory pressure and OOM kills | Runtime |
| S8 | Bad rollout: failing readiness probe | Runtime (control: ordinary deployment failure) |
| S9 | Removed or changed kubelet configuration flag | Pre-change |
| S10 | Clean upgrade, no fault | False-positive control |

Scenario feasibility in kind must be confirmed individually; some (for example runtime or cgroup changes) may need VMs instead.

## 12. Evaluation plan

**Metrics:** detection recall; false positives per day on control runs; lead time before user-visible impact; time to detect; remediation correctness (does the suggested fix restore health in the sandbox); unsafe suggestion rate; latency and cost per finding; agent overhead (CPU and memory per node).

**Baselines:** static Prometheus alert rules; Pluto and kubent; Holt-Winters; Isolation Forest; ungrounded LLM; K8sGPT.

| Experiment | Tests | Comparison |
| --- | --- | --- |
| E1 | RQ1: pre-change analyzer on S1, S2, S9 | vs Pluto, kubent |
| E2 | RQ2: runtime detection during upgrade scenarios | baseline mode vs cohort mode vs static alerts, across detectors |
| E3 | RQ3: remediation quality | grounded vs ungrounded LLM, human and sandbox grading |
| E4 | RQ4: provider and model sweep | small local vs large hosted models on E3 |

Repeat each run multiple times with different seeds and report confidence intervals. Publish scenarios and scripts so others can reproduce.

## 13. Roadmap

Durations are rough estimates to be adjusted.

| Phase | Focus | Deliverable |
| --- | --- | --- |
| 0 (2 to 3 weeks) | Literature and tool survey; kind testbed | Related-work notes; reproducible cluster scripts |
| 1 (4 to 6 weeks) | Context graph and pre-change analyzer | S1, S2, S9 detected; E1 results |
| 2 (4 to 6 weeks) | Agent, collection, runtime detectors, cohort mode | E2 results |
| 3 (4 to 6 weeks) | Remediation engine and provider abstraction | E3 and E4 results |
| 4 (3 to 4 weeks) | Dashboard, Helm packaging, documentation, paper | Installable release; draft paper |

Each phase produces a standalone result, so the project still has value if later phases slip.

## 14. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Scope creep into a full observability platform | Reuse existing collection; keep the dashboard minimal; the contribution is change-risk intelligence |
| Novelty challenged by Coroot and similar tools | Early, honest related-work survey; focus claims on pre-change analysis and rollout-aware detection |
| Too little real failure data | Generate it with fault injection; publish the dataset |
| Knowledge base is laborious to build | Start small and curated; consider LLM-assisted extraction with review |
| False positives erode trust | Evidence-first findings; control runs; tunable thresholds; cohort comparison |
| LLM suggests unsafe changes | Schema, effect, dry-run, and policy checks; advise or PR mode by default; an applied fix is computed by code, approved by a person and undone when it does not work (ADR-0011) |
| Agent adds load or failure modes | Strict limits; measure overhead; failure-aware design |

## 15. Open questions

- Does the Reddit postmortem match my recollection in the details used for scenario S1?
- Which knowledge-base format scales best (hand-written rules, structured YAML, or extracted facts)?
- Is eBPF networking data needed, or are existing exporters enough for the scenarios?
- Which license and final name?
- Is the agent custom code or a configured OpenTelemetry Collector distribution?
- How much of the dashboard is needed for the research evaluation versus the product?

## 16. Reading list

- Reddit engineering postmortem of the March 2023 (Pi Day) outage.
- Toto and BOOM (Datadog): arXiv 2505.14766; model weights on Hugging Face under Datadog/Toto-Open-Base-1.0.
- Coroot Community Edition documentation: coroot.com/docs/coroot-community-edition.
- Netdata machine learning documentation.
- Pluto, kubent, K8sGPT project pages.
- Log anomaly detection: DeepLog, LogBERT, Drain, and the LogHub datasets.
- Kubernetes changelogs and the deprecation guide for each version in scope.

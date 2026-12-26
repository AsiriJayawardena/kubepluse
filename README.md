# KubePulse

**Predicting, detecting and fixing change-induced failures in Kubernetes clusters.**

KubePulse is an installable Kubernetes plugin. It models a cluster's configuration and runtime behaviour and warns about risk, especially risk introduced by version upgrades:

- **Before an upgrade**, it predicts what will break.
- **During a rollout**, it detects failures as they start.
- **Afterwards**, it suggests fixes that have been checked first.

It never changes the cluster by itself, and it installs with one Helm command on cloud or local clusters.

**The motivating incident.** In Reddit's March 2023 Pi-Day outage, a 1.23 → 1.24 upgrade removed the node label `node-role.kubernetes.io/master`. Calico route reflectors were selected by that label, so pod networking failed cluster-wide for 314 minutes. Scenario S1 replays it.

![KubePulse architecture](docs/diagrams/architecture.drawio.svg)

Read it from top to bottom. Agents and the API server supply data, the core answers one question before, during and after a change, and the operator decides what to do. [Abbreviations and terms](#abbreviations-and-terms) explains the words used here.

<sub>This image and the paper's figure come from one source: change `architecture()` in `paper/diagrams/tools/system.py`, then run `python paper/diagrams/tools/build.py --pdf`. The image also opens in draw.io, but the next build overwrites edits made there.</sub>

## What it does

| Part | What it does |
|---|---|
| Pre-change analyzer | Checks a cluster snapshot against a knowledge base of version changes before an upgrade. It covers removed labels, APIs, fields and kubelet flags, new taints, changed defaults, node requirements (cgroup v2, containerd), add-on compatibility and drain blockers |
| Runtime detectors | Watch a rollout while it runs. They compare upgraded nodes with those not yet upgraded, line changes up with rollout steps, and learn per-entity baselines. Each detection comes with a recommendation: continue, pause or investigate |
| Remediation | Suggests fixes with an LLM, grounded in the finding, the cluster state and release notes. Code checks the format of each fix and that every name and citation comes from the evidence; kubeconform, server dry-run and policy checks are designed but do not run in the cluster yet. A fix is delivered as advice or as a pull request, never applied |
| Node agent and canary | A small Go DaemonSet that keeps reporting over the node network when the pod network fails. Metrics travel through an OpenTelemetry Collector sidecar |
| Incident investigation | Records every configuration change (what, when, which tool) and groups the signals about one failing workload or node into an incident. Fixed rules name the likely cause; an LLM explanation is available on request |
| Dashboard and API | Eight views: overview, upgrade readiness, rollout monitor, incidents, nodes and workloads, timeline, finding detail and settings |

**Safety rules:** KubePulse never reads Secrets, applies nothing automatically, redacts everything that leaves the cluster, and writes every LLM call to an audit log.

## Key technologies

| Area | Technologies |
|---|---|
| Core service | Python 3.12, FastAPI, SQLAlchemy with Alembic, SQLite on a PVC (or Postgres), the Kubernetes Python client |
| Detection | Rules, Holt-Winters (statsmodels), Isolation Forest (scikit-learn); optional Chronos-Bolt forecasting |
| Node agent and canary | Go 1.23 |
| Collection | OpenTelemetry Collector (contrib 0.166.0) with an on-disk queue; VictoriaMetrics v1.158.0 or an existing Prometheus; kube-state-metrics v2.21.0 |
| Dashboard | React 18, TypeScript, Vite, IBM Carbon (dark theme by default), TanStack Query; the API client is generated from OpenAPI |
| LLM | Any OpenAI-compatible endpoint: a hosted model, or an in-cluster llama.cpp server with Qwen2.5 |
| Packaging | Helm chart with four CRDs: `UpgradeAssessment`, `RolloutMonitor`, `NodeReport` and `NodeFacts` |
| Knowledge base | Declarative YAML entries with typed checks, each quoting a primary source; now at `kb-v1.2` (E1 used the frozen `kb-v1`) |
| Testbed | kind (Tier 1); kubeadm on Multipass or Azure VMs for real upgrades (Tier 2); Calico |

## Scenarios tested

Each scenario injects a fault, or makes a harmless change as a control, and checks KubePulse against ground truth written before the run.
- **Tier 1** runs on kind and reproduces the state change an upgrade causes.
- **Tier 2** runs real kubeadm upgrades on Azure VMs.

| ID | Scenario | Tier | Caught by | Result |
|---|---|---|---|---|
| S1 | Reddit replay: route reflectors selected by a removed node label | 1 | pre-change | pass |
| S2 | Removed API versions in applied objects and manifests | 1 | pre-change | pass |
| S3 | Admission webhook fails closed while its backend is down | 1 | pre-change | pass |
| S4 | CNI MTU mismatch on some nodes | 1 | runtime (cohort) | pass |
| S5 | CoreDNS misconfiguration | 1 | runtime (baseline), incident | detected, but not aligned with the rollout step as required |
| S6 | PodDisruptionBudget blocks a node drain | 1 | pre-change | pass |
| S7 | Memory pressure and OOM kills | 1 | runtime (baseline), incident | pass |
| S8 | Bad application rollout, not blamed on an upgrade | 1 | incident | pass |
| S9 | Removed kubelet flag, real 1.33 → 1.34 upgrade | 2 | pre-change | pass: the worker went NotReady after the upgrade, as predicted |
| S10 | Clean 1.34 → 1.35 upgrade (false-positive control) | 2 | nothing expected | no impact, but one false positive per node (a flag kubeadm removes itself during the upgrade) |
| S11 | Control-plane taint added in 1.24 | 1 | pre-change | pass |
| S13 | cgroup v1 node, real 1.34 → 1.35 upgrade | 2 | pre-change | pass: kubelet 1.35 refused to start on cgroup v1 and the node went NotReady, as predicted (in a default upgrade, kubeadm's own check stops it first) |
| S14 | Bad image: a missing tag, and an image that crashes at start | 1 | incident | pass |
| S15 | Node outage: a worker stops | 1 | runtime (heartbeat), incident | pass |

The scenario definitions are in [`docs/specs/scenarios.md`](docs/specs/scenarios.md). The full results table, with impact and detection times, is generated into `paper/tables/scenario-runs.tex` from the run directories.

## Abbreviations and terms

| Abbreviation | Stands for | Here |
|---|---|---|
| API | Application programming interface | Usually the Kubernetes API, served by the API server |
| BGP | Border Gateway Protocol | How Calico tells nodes the routes to each other's pods |
| CNI | Container Network Interface | The plugin that gives pods their network, such as Calico |
| CR, CRD | Custom resource, custom resource definition | An object type added to Kubernetes, and its definition |
| DNS | Domain Name System | Turns names into addresses; CoreDNS serves it in a cluster |
| KB | Knowledge base | KubePulse's list of documented version changes |
| LLM | Large language model | Suggests fixes and explains incidents, on request |
| MTU | Maximum transmission unit | The largest packet a network link carries |
| OOM | Out of memory | A container is killed for using more memory than its limit |
| PDB | PodDisruptionBudget | Limits how many pods of an application may be evicted at once |
| PR | Pull request | One way a suggested fix is delivered |
| PVC | PersistentVolumeClaim | A request for storage that outlives a pod |
| REST, SSE | Representational State Transfer, Server-Sent Events | How the dashboard reads data and receives live updates |
| RQ | Research question | RQ1 to RQ4 in [`docs/design.md`](docs/design.md) |

| Kubernetes term | Meaning |
|---|---|
| Node, pod | A machine of the cluster; one or more containers that run together on it |
| Control plane | The components that manage the cluster, such as the API server |
| kubelet, kubeadm | The process that runs the pods of a node; a tool that installs and upgrades clusters |
| DaemonSet | Runs one copy of a pod on every node |
| Label, selector | A tag on an object; a rule that picks objects by label |
| Taint, toleration | A mark that keeps pods off a node; a pod's exemption from it |
| Cordon, drain | Stop new pods on a node; evict the pods it runs. Both come before a node's upgrade |
| Admission webhook | A service the API server asks before it accepts an object |
| Route reflector | A node that passes BGP routes on to the other nodes |

| KubePulse term | Meaning |
|---|---|
| Snapshot | A stored copy of the cluster's objects and node facts, the analyzer's only input |
| Context graph | The objects of a snapshot and the links between them |
| Finding | An object that an upgrade would affect, with the evidence and a severity |
| Canary | A small pod on every node that tests the pod network |
| Cohort | The nodes already upgraded, or those not yet upgraded |
| Baseline, step, cohort mode | Compare a node with fixed rules and its own history; the cluster before and after a rollout step; upgraded nodes with the rest |
| Change journal | The record of what changed on an object, when, and which tool did it |
| Incident | Everything known about one failure, with its likely cause |
| Control and data channel | The agent's reports to the API server over the node network; the metrics sent to the metrics store |

## Quick start on kind

```bash
make doctor                                   # check prerequisites
make tools                                    # pinned helm, kind, kubeconform into bin/
make testbed-up PROFILE=default               # kind cluster kind-kubepulse-default
make images CONTEXT=kind-kubepulse-default    # build core, agent and canary, load them into kind
make install CONTEXT=kind-kubepulse-default DASHBOARD_TOKEN=1
kubectl --context kind-kubepulse-default -n kubepulse-system port-forward svc/kubepulse-core 18080:8080
```

Then open http://localhost:18080. Without a cluster, the analyzer also runs on a stored snapshot:

```bash
cd core && uv run kubepulse analyze --snapshot DIR --target 1.35 --format md
```

To run a scenario: `make scenario S=S1-reddit-rr` (add `ARGS=--control` for its control run). [`docs/manual-verification.md`](docs/manual-verification.md) lists manual checks with their expected results.

## Repository

| Path | Contents |
|---|---|
| `core/` | Core service and `kubepulse` CLI (Python): analyzer, detectors, incidents, remediation, API |
| `agent/` | Node agent and canary (Go) |
| `ui/` | Dashboard (React, TypeScript) |
| `charts/kubepulse/` | Helm chart and CRDs |
| `kb/` | Knowledge base entries, schema and fixtures |
| `testbed/`, `scenarios/` | kind and VM testbeds; the 14 scenarios (S1–S15; S12 was withdrawn) |
| `experiments/`, `paper/` | Experiments E1–E4 and the paper |
| `docs/` | Design, specs, decisions (ADRs), roadmap |

For coding agents, start with [`AGENTS.md`](AGENTS.md) (and `CLAUDE.md` for Claude Code). The original agent-kit README, with its list of facts still to verify, is in [`docs/agent-kit.md`](docs/agent-kit.md).

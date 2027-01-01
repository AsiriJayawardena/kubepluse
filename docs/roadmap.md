# Roadmap: full scope, phased delivery

Every part of `docs/design.md` is in scope (ADR-0001). The phases follow the design's order, and each one ships a standalone result. The durations are the design's rough estimates.

**Active phase:** `ACTIVE: Phase 3` (since 2026-12-26, decided by the author: RQ3 with a model inside the cluster, and fixes that a person approves, ADR-0011). E2 of Phase 2 runs beside it on Azure, from its own frozen copy of the code, because its plan freezes all product code.

**Phase 1:** E1 finished on 2026-12-26 (`results/summary/e1/`), with `kb-v1` tagged. Open: the S1 validation on Tier 2 VMs and a read-only run on a Tier 3 cluster.

**Phase 2:** built. Open: E2, the overhead measurement and the scale scenario.

**Phase 0: complete (2026-12-12).** S1 fault and control runs passed on kind (`results/scenarios/S1-reddit-rr/20261212T123448Z-fault`, `…/20261212T124808Z-control`, git `f628fe9`); CI green on `f628fe9`; first kind snapshot `results/snapshots/kubepulse-calico-rr-v1-23-20261212T123341Z`; 15 verified related-work entries; 71 guard tests pass. Open from Phase 0: the S1 fault-equivalence check on Tier 2 VMs (scheduled in Phase 1).

## Phase 0: Foundations (2–3 weeks)

| Area | Deliverables |
|---|---|
| Repository | `core/` (uv, ruff, mypy, pytest), `agent/` (Go module, golangci-lint), `ui/` (Vite + React + TypeScript + Carbon, pnpm), `charts/kubepulse/` skeleton, Makefile, CI (lint and test per component, plus a kind smoke job) |
| Safety | Guard hook and tests (`docs/specs/cluster-guard.md`); `.claude/settings.json` permissions |
| Testbed | kind profiles `default`, `calico-rr`, `calico-rr-v1-23`; `lib.sh`, `up.sh`, `down.sh`, `doctor.sh`; snapshot tool v1 (`docs/specs/data-formats.md` §1); Tier 2 VM recipe |
| Scenarios | Runner and template; S1 fault and control runs |
| Research | Verified related-work table and search log (`related-work-check` skill) |

**Exit criteria:**
- S1 fault and control runs both pass on kind.
- CI is green.
- A snapshot v1 has been taken from kind.
- At least 12 related-work entries are verified.
- Guard tests pass.

## Phase 1: Context graph and pre-change analyzer, RQ1 (4–6 weeks)

| Area | Deliverables |
|---|---|
| Core library | Snapshot loader and diff; context graph; selectors (Kubernetes, then Calico, Cilium, MetalLB); all 12 check kinds; severity rules; `kubepulse analyze` (JSON and Markdown output, `--from-manifests`, opt-in Helm releases); `kubepulse diff` |
| KB | Inventory 1.24–1.37; entries for every checkable item, API removals included; add-on compatibility matrices (Calico, Cilium, CoreDNS, ingress-nginx, metrics-server); readiness rules (PDB, webhook); author verification; tag `kb-v1` |
| Scenarios | S1 with Tier 2 validation; S2; the pre-change parts of S3 and S6; S9; S10 (Tier 2); S11; S13 (S12 withdrawn 2026-12-26) |
| Ecosystems (added 2026-12-12) | Beyond Calico: adapters and `kb/addons/<component>/` sections per ecosystem, each with fixtures and sourced entries. **CNI:** Cilium (node-selecting CRDs, kernel/eBPF node requirements), Flannel (config and version support). **CSI:** cloud drivers (AWS EBS, GCE PD) and Rook-Ceph and Longhorn (version support, removed storage APIs, in-tree-to-CSI migration, storage PDBs that block drains). **Admission:** Kyverno and OPA Gatekeeper (`failurePolicy: Fail` deadlocks during drains, version support). **Devices:** NVIDIA GPU Operator and device plugin (driver, runtime and kernel requirements, GPU-node taints). kubectl plugins are out of scope: they run on the client, not in the cluster. Each ecosystem gets its inventory rows first, and every fact needs a primary source (`kb-entry` skill); what does not fit this phase moves to Phase 3 |
| Evaluation | E1: KubePulse vs Pluto, kubent and kubepug per category; held-out incident study; determinism and cost |

**Exit criteria:**
- E1 tables exist in `results/summary/`.
- `kb-v1` is tagged.
- The analyzer has run read-only on at least one real cluster snapshot.

## Phase 2: Agent, collection and runtime detectors, RQ2 (4–6 weeks)

| Area | Deliverables |
|---|---|
| Agent | Heartbeat Lease, `NodeFacts`, `NodeReport`, host-network probes of remote canaries, upgrade-window marking, Drain log templates, metrics; canary DaemonSet; otelcol sidecar with a persistent queue (`docs/specs/agent-protocol.md`) |
| Collection | Bundled VictoriaMetrics and kube-state-metrics; `existing-prometheus` mode (query URL plus remote-write URL) |
| Core service | Informers and cluster cache, continuous snapshots, Events store, leader election, store with migrations, `UpgradeAssessment` controller, `RolloutMonitor` controller and rollout-context builder, always-on runtime evaluation, change journal (data-formats §8), incident controller with rules, lifecycle and evidence packs (data-formats §9) |
| Runtime intelligence | Feature catalogue (PromQL); detectors: rules, Holt-Winters, Isolation Forest, Toto, Chronos; modes: step, cohort, baseline; risk scoring; recommendations with hysteresis |
| Scenarios | S1 runtime; S3–S8; S10 runtime (Tier 2); S14 and S15 |
| Evaluation | E2: modes × detectors vs static alert rules (recall, false positives per hour, time to detect, lead time); overhead (agent and otelcol CPU and memory per node, API-server request rate) |
| Scale (added 2026-12-12) | **Large-cluster mode** for the agent and core, sized against the upstream large-cluster guidance (cite the current kubernetes.io page; at writing it is understood to be 5,000 nodes and 150,000 pods per cluster, to be verified): heartbeat interval scaled with node count, `NodeReport` updates only on change, canary probing of a sampled peer set (same zone plus cross zone) in place of the full mesh, metadata-only or field-trimmed informers in core, and per-cohort metric aggregation. Spec changes go to `docs/specs/agent-protocol.md` and `config.md` first |
| Scale scenario (added 2026-12-12) | A KWOK scenario (Kubernetes WithOut Kubelet, kubernetes-sigs; pin the version and verify install steps from its docs first): one small real control plane plus simulated nodes and pods, scaling up to 5,000 nodes and 150,000 pods, with S1's selector shape planted among them. It measures snapshot time and size, `kubepulse analyze` time and memory, core memory with informers, KubePulse's API-server request rate, and a load generator impersonating per-node agent heartbeats. It measures control-plane and scale costs only: no real networking or containers, so data-path detection stays on kind and VMs. Define it in `docs/specs/scenarios.md` before building it; its numbers feed the overhead section |
| Fleet design note (added 2026-12-12) | A short design note (and an ADR if it changes a decision) on fleets of many clusters: a shared KB, per-cluster analysis with results reused by configuration fingerprint, and a thin central view of findings. Design only; building a fleet layer is beyond Phase 4 |

**Exit criteria:** E2 tables and overhead numbers exist, including the scale-scenario numbers.

## Phase 3: Remediation and providers, RQ3 and RQ4 (4–6 weeks)

| Area | Deliverables |
|---|---|
| Providers | OpenAI-compatible provider (Ollama, vLLM, hosted); optional native adapters; recorded-response test doubles |
| Grounding | Grounding-pack builder (F/K/G/R); release-note index (BM25 over CHANGELOGs for the version window); citation check |
| Safety | Redaction layer; audit log; validation chain (schema, evidence, effect, kubeconform, server dry-run, policy, sandbox apply-then-inject) |
| Modes | Advise mode; pull-request mode (GitHub/GitLab; Argo CD and Flux object-to-file mapping plus `pathMapping`) |
| Incidents | Incident analysis: pack, prompt, IncidentAnalysis schema, rollbacks computed from change records, per-action checks (ADR-0009) |
| Approved fixes (added 2026-12-26, ADR-0011) | The `effect` check ("would this work?"); a list of computed fixes from which the in-cluster model picks; a model that stays reachable while DNS or the network between nodes is down; the fixer, which applies a fix after a person approved it and undoes it when it did not work; off by default |
| AI upgrade hints (added 2026-12-27, ADR-0012, proposed) | After the approved fixes and E3. First a trial without product changes: does the in-cluster model find known upgrade problems by reading the release notes that fit the cluster? Built only when the trial meets the rule in ADR-0012; then the hints on the readiness page and documents for add-ons and cloud providers. Off by default, never counted as findings |
| Fixes the model writes itself (added 2026-12-30, ADR-0013, proposed) | After E3. When code has no fix for a problem, the model writes one from the evidence and justifies it; the checks, the approval, the watching and the undo stay the same. Built only when E3 and a small trial meet the rule in ADR-0013. Its own switch, off by default |
| Log patterns as evidence (added 2027-01-01, ADR-0014, proposed) | On the branch `log-evidence`; merged after E3. When a container restarts, the node agent reports the last three masked log patterns before the crash, and core adds them to the evidence of the incident. Raw log lines never leave the node. Its own switch, off by default; recommended only after a small trial on new problems |
| KB | LLM-assisted extraction of draft entries from changelogs, with human review; precision and recall against the manual inventory |
| Evaluation | E3: grounded vs ungrounded, graded in the sandbox and by humans; incident checks on S7, S8, S14 and S15, reported separately. E4 (the model sweep, RQ4) is no longer planned: the author dropped it on 2026-12-27, and the paper names it as future work |

**Exit criteria:**
- E3 tables exist.
- A PR-mode demo has run against a test repository.
- An S14 incident analysis has cited the image change and proposed a rollback that passes its checks.
- Every row of the approved-fixes table in `docs/specs/scenarios.md` has a stored run with the model inside the cluster, and the safety tests listed there pass.

## Phase 4: Dashboard, packaging, docs and paper (3–4 weeks)

| Area | Deliverables |
|---|---|
| UI | Ten views (cluster overview, cluster map, upgrade readiness, rollout monitor, incidents, fixes, nodes and workloads, timeline, finding detail, settings) to `docs/specs/ui-design.md`: Carbon `g100` dark by default with light and system options, blue-first palette, borderless notification surfaces, `/__design` reference route; SSE live updates; generated API client; auth modes |
| API | Complete to `docs/specs/api.md`; OpenAPI published |
| Chart | All components, values schema, NetworkPolicies, admission policy, platform notes, chart tests, upgrade and uninstall paths |
| Installs | kind (all profiles); GKE Standard plus EKS or AKS (read-only analysis by default) |
| Docs | User guide, architecture, troubleshooting, and a demo script: S1 end to end in the UI |
| Papers | SCSE 2027 paper and a full-evaluation paper or thesis chapter. The author owns the paper schedule; it does not change phase order, scope or priorities, and agents do not plan around it |
| UI checks (deferred 2026-12-16, backlog) | Manual and automated browser checks of the live dashboard: a "Suggest a fix" click-through on the stand-in provider, chart hover smoothness, and Playwright smoke, computed-style and screenshot tests for the newer surfaces (sign-in, suggestions, audit, charts) |

**Exit criteria:**
- One-command install works on kind and on one cloud.
- The demo is recorded.
- Paper drafts exist.

## Dependencies and parallel tracks

- Phase 1's analyzer needs Phase 0's snapshot format and testbed.
- The Phase 2 agent is independent of Phase 1 and can start early. The Phase 2 core service imports the Phase 1 analyzer as a library.
- Phase 3 needs findings (Phase 1) and the sandbox scenarios (Phases 0–2).
- The UI can start as soon as `docs/specs/api.md` is stable, using mock data generated from the OpenAPI document.

## Cross-cutting, every phase

- The `security-privacy` skill applies to every component.
- Run `reviewer` before commits.
- Run `research-critic` after each experiment and on every paper draft.
- Keep `docs/specs/` ahead of the code.

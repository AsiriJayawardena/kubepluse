# Roadmap: full scope, phased delivery

Every part of `docs/design.md` is in scope (ADR-0001). The phases follow the design's order, and each one ships a standalone result. The durations are the design's rough estimates.

**Active phase:** `ACTIVE: Phase 1` (started 2026-12-12).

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
| Scenarios | S1 with Tier 2 validation; S2; the pre-change parts of S3 and S6; S9; S10 (Tier 2); S11; S12; S13 |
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
| Core service | Informers and cluster cache, continuous snapshots, Events store, leader election, store with migrations, `UpgradeAssessment` controller, `RolloutMonitor` controller and rollout-context builder |
| Runtime intelligence | Feature catalogue (PromQL); detectors: rules, Holt-Winters, Isolation Forest, Toto, Chronos; modes: step, cohort, baseline; risk scoring; recommendations with hysteresis |
| Scenarios | S1 runtime; S3–S8; S10 runtime (Tier 2) |
| Evaluation | E2: modes × detectors vs static alert rules (recall, false positives per hour, time to detect, lead time); overhead (agent and otelcol CPU and memory per node, API-server request rate) |

**Exit criteria:** E2 tables and overhead numbers exist.

## Phase 3: Remediation and providers, RQ3 and RQ4 (4–6 weeks)

| Area | Deliverables |
|---|---|
| Providers | OpenAI-compatible provider (Ollama, vLLM, hosted); optional native adapters; recorded-response test doubles |
| Grounding | Grounding-pack builder (F/K/G/R); release-note index (BM25 over CHANGELOGs for the version window); citation check |
| Safety | Redaction layer; audit log; validation chain (schema, evidence, kubeconform, server dry-run, policy, sandbox apply-then-inject) |
| Modes | Advise mode; pull-request mode (GitHub/GitLab; Argo CD and Flux object-to-file mapping plus `pathMapping`) |
| KB | LLM-assisted extraction of draft entries from changelogs, with human review; precision and recall against the manual inventory |
| Evaluation | E3: grounded vs ungrounded, graded in the sandbox and by humans; E4: model sweep from small local to large hosted models |

**Exit criteria:**
- E3 and E4 tables exist.
- A PR-mode demo has run against a test repository.

## Phase 4: Dashboard, packaging, docs and paper (3–4 weeks)

| Area | Deliverables |
|---|---|
| UI | Seven views (cluster overview, upgrade readiness, rollout monitor, nodes and workloads, timeline, finding detail, settings) to `docs/specs/ui-design.md`: Carbon `g100` dark by default with light and system options, blue-first palette, borderless notification surfaces, `/__design` reference route; SSE live updates; generated API client; auth modes |
| API | Complete to `docs/specs/api.md`; OpenAPI published |
| Chart | All components, values schema, NetworkPolicies, admission policy, platform notes, chart tests, upgrade and uninstall paths |
| Installs | kind (all profiles); GKE Standard plus EKS or AKS (read-only analysis by default) |
| Docs | User guide, architecture, troubleshooting, and a demo script: S1 end to end in the UI |
| Papers | SCSE 2027 paper with the results available by its deadline (full paper due 21 Jan 2027 per the call for papers; confirm on CMT), and a full-evaluation paper or thesis chapter |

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

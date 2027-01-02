# AGENTS.md: KubePulse

Instructions for AI coding agents working in this repository: Claude Code, GitHub Copilot, Codex, Cursor and others. People should start with `README.md`.

## What we are building

KubePulse is an installable Kubernetes plugin. It models a cluster's configuration and runtime behaviour and warns about risk, especially risk introduced by version upgrades. **All six parts are in scope:**

| Part | Research question | What it does |
|---|---|---|
| Pre-change analyzer | RQ1 | Predicts upgrade breakage from cluster configuration **before** the upgrade. Covers removed labels, new taints, removed APIs/fields/flags, changed defaults, node runtime requirements, add-on compatibility, and drain blockers |
| Runtime detectors | RQ2 | Detects a failing rollout **while** it happens using rollout-step correlation, cohort comparison (upgraded vs not yet) and per-entity baselines. Recommends continue, pause or investigate |
| Remediation engine | RQ3, RQ4 | LLM fixes grounded in KB entries, cluster state and release notes, validated before anyone sees them. Advise or pull-request mode by default. Optional and off by default: a fix that a person approved is applied, watched and undone when it does not work (ADR-0011). Works with local or hosted models |
| Node agent and collection | supports RQ2 | A lightweight DaemonSet plus reused telemetry (OpenTelemetry Collector, kube-state-metrics, VictoriaMetrics or an existing Prometheus). Keeps reporting when the pod network fails |
| Incident investigation | product feature (outside RQ1–RQ4) | Records every config change as it happens (what, when, which tool). Groups the signals about one failing workload or node into an incident, names the likely cause with fixed rules, and on request asks the LLM for an explanation and fix (advise only). ADR-0009 |
| Dashboard and API | presents everything | Cluster overview, upgrade readiness, rollout monitor, incidents, nodes and workloads, timeline, finding detail, settings |

It installs with one Helm command on cloud or local clusters. Every research claim is evaluated on reproducible scenarios (experiments E1–E4).

**Motivating incident.** In Reddit's March 2023 Pi-Day outage, Calico route reflectors were selected by the node label `node-role.kubernetes.io/master`. The 1.23 → 1.24 upgrade removed that label, BGP peering collapsed and pod networking failed cluster-wide for 314 minutes. Recovery needed a restore from backup. Scenario S1 replays it.

## Sources of truth (in priority order)

1. `docs/specs/` holds the contracts: data formats, CRDs, REST API, configuration, agent protocol, scenarios, cluster guard, UI design. Code must match them. To change behaviour, change the spec first in the same commit.
2. `docs/adr/` holds the decisions. The newest ADR wins.
3. `docs/roadmap.md` gives the phases, their order and their exit criteria.
4. `docs/design.md` (v0.1), as amended by `docs/research/design-review.md`.

## Architecture at a glance

| Component | Runs as | Language | Talks to |
|---|---|---|---|
| `kubepulse-agent` (container `agent`) | DaemonSet, hostNetwork, on every node | Go | API server (heartbeat Lease, `NodeReport`, `NodeFacts`); serves local `/metrics`; local canary pod |
| `kubepulse-agent` (container `otelcol`) | Sidecar in the agent pod | OpenTelemetry Collector | Scrapes the agent, host and kubelet stats; remote-writes to the metrics store through an on-disk queue |
| `kubepulse-canary` | DaemonSet on the pod network | Go (tiny) | Probes other canary pods (pod-to-pod, DNS, large payload); scraped by the local agent |
| `kubepulse-core` | Deployment, leader-elected, 1–2 replicas | Python (FastAPI) | API server (informers, CR status), metrics store (PromQL), findings store, LLM provider, Git host |
| `kubepulse-fixer` (only with `remediation.fix.enabled`) | Deployment, 1 replica, own ServiceAccount | Python (core image) | API server only: applies one approved change at a time and undoes it (ADR-0011) |
| `kubepulse-ui` | Static bundle served by core | TypeScript (React) | Core REST and SSE API |
| Metrics store | VictoriaMetrics single (bundled) or an existing Prometheus | n/a | Remote write in, PromQL out |
| Findings store | SQLite on a PVC (default) or Postgres | n/a | Core |
| kube-state-metrics | Deployment (bundled or existing) | n/a | Scraped by the metrics stack |

Details: ADR-0004 (runtime data path) and ADR-0006 (technology stack).

## Repository map

| Path | Contents | Language |
|---|---|---|
| `core/kubepulse/snapshot/` | Snapshot model, file loader, informer-backed cluster cache, snapshot diff | Python |
| `core/kubepulse/graph/` | Context graph, selector semantics, CRD adapters | Python |
| `core/kubepulse/kb/` | KB loading and validation, version filtering | Python |
| `core/kubepulse/prechange/` | Check kinds, counterfactual analyzer, readiness rules | Python |
| `core/kubepulse/runtime/` | Feature extraction (PromQL), rollout context, detectors, modes, risk and recommendations | Python |
| `core/kubepulse/changes/` | Change journal: change records from informer events (data-formats §8) | Python |
| `core/kubepulse/incidents/` | Incident rules, lifecycle and evidence packs (data-formats §9) | Python |
| `core/kubepulse/remediation/` | Providers, grounding packs, validation chain, PR mode, incident analysis | Python |
| `core/kubepulse/fixes/` | Approved fixes, core's side: the list of possible fixes, the model's pick, planning, the verdict (ADR-0011) | Python |
| `core/kubepulse/fixer/` | The fixer: the only program that writes to workloads. Runs from the core image as its own Deployment and ServiceAccount, only with `remediation.fix.enabled` | Python |
| `core/kubepulse/redaction/` | Redaction applied to anything leaving the cluster | Python |
| `core/kubepulse/service/` | Leader election, informers, controllers (`UpgradeAssessment`, `RolloutMonitor`), scheduler, settings | Python |
| `core/kubepulse/api/` | FastAPI app, SSE stream, OpenAPI | Python |
| `core/kubepulse/store/` | SQLAlchemy models, Alembic migrations | Python |
| `core/kubepulse/cli.py` | The `kubepulse` CLI (`analyze`, `snapshot`, `diff`, `serve`, `remediate`, `kb`) | Python |
| `core/tests/` | Tests in folders that mirror `core/kubepulse/` (plus `cli/` and `testbed/`); shared helper modules, `conftest.py` and `data/` at the top | Python |
| `hack/affected-tests.py` | Picks the core test folders a change can break (package fan-out from the real imports) | Python |
| `agent/` | Node agent and canary (`cmd/kubepulse-agent`, `cmd/kubepulse-canary`, `internal/...`) | Go |
| `ui/` | Dashboard (Vite) | TypeScript, React |
| `kb/` | KB entries (`k8s/`, `addons/`, `readiness/`), schema, fixtures, inventory | YAML |
| `charts/kubepulse/` | Helm chart, CRDs, values schema | Helm |
| `testbed/` | kind profiles and scripts, VM tier, snapshot tool | Bash, Python |
| `scenarios/` | S1–S15 (14 scenarios; S12 withdrawn), template, runner | Bash, YAML |
| `experiments/` | E1–E4, overhead measurement, analysis scripts | Python |
| `results/` | Run outputs (gitignored except `results/summary/`) | n/a |
| `paper/` | Paper sources (IEEE template) | LaTeX |
| `docs/` | Design, roadmap, ADRs, specs, research | Markdown |
| `.claude/` | Subagents, skills, guard hook | Markdown, Python |

Create directories as work lands, following this map.

## Commands (targets; add each one when its component lands)

| Task | Command |
|---|---|
| Prerequisites | `make doctor` |
| Pinned tools (helm, kubeconform, golangci-lint, kind v0.20.0 into `bin/`) | `make tools` |
| E1 baselines (Pluto v5.24.7, kubent 0.7.3, kubepug v1.7.1 into `bin/`, checksums verified) | `bash hack/tools.sh baselines` (`make e1` runs it first) |
| Everything | `make test` |
| Core, full suite (once before a commit, or on request) | `make test-core`, or `cd core && uv run pytest -q && uv run ruff check . && uv run ruff format --check . && uv run mypy kubepulse` |
| Core while working: only the test folders the changes can break, with their fan-out | `make test-core-affected [BASE=ref]` (runs `python hack/affected-tests.py --explain --run`; also `--files PATH...`, `--base REF`, and pytest arguments after `--`) |
| Core, affected tests without those marked `slow` | `make test-core-quick [BASE=ref]` |
| Core, one test folder | `make test-core-pkg PKG=runtime` (runs `cd core && uv run pytest -q tests/<folder>`) |
| Check the selector's fan-out table against the imports | `python hack/affected-tests.py --check-table` (also a test in `core/tests/test_affected_tests.py`) |
| Core service against kind (Phase 1) | `cd core && uv run kubepulse serve --context kind-kubepulse-default --config <dev config>`; the config path is decided in Phase 1 and does not go under `charts/kubepulse/ci/`, which holds only values files |
| The fixer (applies approved changes, ADR-0011; runs in a pod only, exit 2 when it refuses to start) | `kubepulse fixer --allow-namespace NS [--allow-object v1/ConfigMap/kube-system/coredns] [--max-per-hour 4] [--namespace NS] [--port 8081]` (config.md, "Approved fixes") |
| Analyze a snapshot | `cd core && uv run kubepulse analyze --snapshot DIR --target 1.NN [--format json\|md] [--out FILE]` (exit 3 when a finding is high or above) |
| Write core's OpenAPI document (no cluster, config or store) | `cd core && uv run kubepulse openapi [--out FILE]` (the UI's `pnpm gen:api` uses it) |
| Diff two snapshots | `cd core && uv run kubepulse diff A B [--format json\|md]` |
| Look for a fix from stored data, without a cluster (data-formats §12; E3, E4): code lists the possible changes and a model, the rules or chance picks one, or the model writes a patch (`--second-try` asks once more when a check stops it); `--fix` writes the file for `scenarios/remediate.sh` | `cd core && uv run kubepulse remediate --snapshot DIR (--target 1.NN [--finding ID] \| --incident FILE) [--mode list\|text] [--evidence object\|sources\|full] [--second-try reason\|plain\|off] [--by model\|rules\|random] [--seed N] [--base-url URL --model NAME --audit FILE \| --replay FILE] [--out FILE] [--fix FILE]` (exit 1 when the model gave no usable answer) |
| Replay a stored FeatureFrame offline (E2; detections and cost per window) | `cd core && uv run kubepulse replay --frame FILE [--config FILE] [--detector NAME] [--model-path DIR] [--context FILE] [--out FILE]` |
| Core scale report: cache memory, snapshot build time, cluster-map build time and size, and queries per window with large-cluster mode off and on (synthetic 5,000 nodes and 150,000 pods; `--scale` builds a fraction and extrapolates per object; `--map-only` measures only the map, `--large-only` only with the mode on) | `cd core && uv run python -m kubepulse.service.scale [--scale 0.02] [--trace-snapshot] [--map-only [--large-only]] [--out FILE]` |
| Foundation-model forecasters (optional `chronos` detector: chronos-forecasting and CPU-only torch) | `cd core && uv sync --extra foundation`, then `uv run kubepulse models fetch chronos-bolt-small --dest DIR` (pinned revision, sha256 checked; `models list` names the pins) |
| Take a snapshot of a testbed cluster | `make snapshot PROFILE=calico-rr [OUT=DIR]` |
| Validate a snapshot | `cd core && uv run kubepulse snapshot validate DIR [--output json]` |
| Agent and canary | `cd agent && go test ./... && go vet ./... && golangci-lint run` |
| UI | `cd ui && pnpm install --frozen-lockfile && pnpm lint && pnpm test && pnpm build` |
| UI while working: tests for changed files, or tests related to given files | `cd ui && pnpm test:changed`, or `cd ui && pnpm test:related src/path/file.ts` |
| Chart (lint, kubeconform with CRD schemas, RBAC and schema checks) | `make test-chart` (runs `bash hack/check-chart.sh`) |
| Testbed and scenario scripts (no cluster; shellcheck when installed) | `make test-testbed` (runs `bash testbed/tests/run.sh`, then `bash testbed/tests/remediate.sh`, which runs the judge of fixes against a stand-in cluster) |
| Experiment harness tests (gates, normalisation, stats, determinism, synthetic generator) | `make test-experiments` (runs `VIRTUAL_ENV= uv run --project core pytest -q experiments/tests`) |
| Build images (core, agent, canary; Dockerfiles in `core/` and `agent/`, context = repo root) and load them into kind | `make images CONTEXT=kind-kubepulse-default` (runs `bash hack/images.sh <context>`; `BUILD_ONLY=1` builds only) |
| Build a release (three images, chart, CRDs, notes from `CHANGELOG.md`, checksums) from the commit at HEAD into `.cache/release/<version>/`; pushes nothing. A pushed tag `vX.Y.Z` runs the same script in `.github/workflows/release.yml` and creates a draft release (README, "Releases") | `bash hack/release.sh <version> [--no-images] [--out DIR]` |
| Install on kind (bundled VictoriaMetrics, kube-state-metrics and the otelcol sidecar) | `make testbed-up PROFILE=default && make images CONTEXT=kind-kubepulse-default && make install CONTEXT=kind-kubepulse-default` |
| Install on kind with dashboard token auth (generates the Secret; prints only the command to read it) | `make install CONTEXT=kind-kubepulse-default DASHBOARD_TOKEN=1` (runs `bash hack/install.sh install <context> --dashboard-token`) |
| Chart smoke test on kind (ends with an uninstall; reinstall afterwards) | `bash hack/smoke-chart.sh kind-kubepulse-default` |
| In-cluster model smoke test on kind (opt-in, not in CI; pulls a 316 MB image and downloads a 1.1 GB model; add `KUBEPULSE_DASHBOARD_TOKEN` for the Suggest-a-fix step) | `bash hack/smoke-localmodel.sh kind-kubepulse-default` |
| Approved fixes smoke test on kind (opt-in, not in CI; Kubernetes 1.30+; the fixer's permissions, both admission policies, one fix from plan to undo; ends with an uninstall) | `bash hack/smoke-fixer.sh kind-kubepulse-default` |
| Approved fixes from end to end on kind (opt-in, not in CI; Kubernetes 1.30+; core plans, the script approves over the API, the fixer changes, core judges and undoes; ten cases, about 75 minutes; `KP_MODEL=large` lets the in-cluster model pick; ends with an uninstall) | `bash hack/smoke-approve.sh kind-kubepulse-default [case...]` |
| Scenario | `make scenario S=S1-reddit-rr [ARGS=--control]` |
| Does this fix really work? One fix on a throwaway kind cluster, judged by scripts (scenarios.md, "How a fix is judged"; KubePulse is not installed; exit 0 right, 1 not, 3 not measured) | `bash scenarios/remediate.sh <S or case> <fix.json> [--no-fix] [--lane N] [--keep-cluster]`; without a cluster: `--check` |
| Is the judge right? No fix and every reference fix, each on a fresh cluster (opt-in, not in CI; the same `--id` continues) | `bash scenarios/remediate-matrix.sh [--id ID] [--only NAME] [--lane N] [--list] [S1 S6 ...]` |
| KB | `make kb-validate` (runs `cd core && uv run kubepulse kb validate ../kb`) |
| Rebuild the bundled release-note index (R items; downloads `CHANGELOG-1.NN.md` from raw.githubusercontent.com) | `cd core && uv run kubepulse relnotes build [--first 1.24] [--last 1.37] [--cache-dir DIR] [--retrieved YYYY-MM-DD]` (offline: `--from-dir DIR`) |
| Experiments | `make e1` (E1 dev run on synthetic inputs; `make e1 FINAL=1` runs the gates, then the pre-registered inputs; `experiments/e1/README.md`); `make e2` (E2: prints the schedule; `make e2 SLOT=n` runs the gates, then slot n's three runs on kind clusters it creates and deletes, about 14 hours; `experiments/e2/README.md`); `make e3` (E3: prints the plan with hours and money; `make e3 GATES=1` checks whether the evaluation may start, and prints its commands: `infer.py`, `judge.py` and `live.py`, which ask the model and create and delete kind clusters; `experiments/e3/README.md`, closed to whoever writes prompts, fixed rules or checks); `make e4`, `make overhead` are not available yet |
| Rebuild every table in `results/summary/` from run directories (latest `--final` run per experiment) | `make summary` (one run: `VIRTUAL_ENV= uv run --project core python -m experiments.summarize e1 results/e1/final/<run-id>`) |
| Paper (SCSE 2027, IEEE conference template, A4, double-blind; latexmk, or TeX Live through Docker) | `make paper` (anonymous draft, `paper/build/main.pdf`) or `make paper-submit` (fails on placeholders, more than 6 pages, undefined references, overfull boxes, UNVERIFIED references, the git identity in the sources). The long version is `paper/main.tex`; the 6-page version for the conference is `paper/short/` (`make paper-short`, `make paper-short-submit`, `paper/short/build/main.pdf`; `make paper-short-named` shows it with the author's details from `paper/author.tex`, never for the review) and shares tables, numbers, figures and `refs.bib` |
| Paper tables and numbers (each writes a provenance file; run after `make summary`) | `python -I paper/tools/e1_numbers.py` (RQ1, held-out incidents, check kinds), `python -I paper/tools/rq23_numbers.py` (RQ2 and RQ3, with the added test), `python paper/tools/map_numbers.py` (the cluster map at 5,000 nodes; its docstring says how to measure) and `python paper/tools/scenario_table.py` (development runs) |
| Guard hook tests | `make guard-test` |

When you add a component, add its commands to the Makefile `test` target and to this table in the same change.

## Hard rules

### Cluster safety

1. Mutating commands run **only** against sandbox contexts listed in `.claude/sandbox-contexts` (default `kind-kubepulse-*`). These include `kubectl apply/delete/patch/label/drain/…`, `helm install/upgrade/uninstall`, `calicoctl apply/patch/…` and `kind create/delete`. The guard hook (`docs/specs/cluster-guard.md`) enforces this in Claude Code. Other tools must follow the rule by hand.
2. Before any mutating command, run `kubectl config current-context` and say which cluster you are about to change.
3. Cloud clusters are read-only by default. An install or upgrade on a cloud cluster requires three things: the user's explicit go-ahead in the current conversation, a disposable cluster named `kubepulse-*`, and a teardown command written down before you start (the `upgrade-replay` skill).
4. Never print, copy or commit kubeconfigs, tokens, cloud credentials or Secret contents.
5. Scripts that mutate a cluster call `require_sandbox_context` first and pin their context.

### Research integrity

6. Never invent facts about Kubernetes versions, tools or papers. Every KB entry and every related-work claim carries a primary source URL and a short verbatim quote. If you can't find one, mark it `UNVERIFIED`.
7. KB entries start as `review.status: draft`. Only the human author sets `verified`.
8. Never tune on evaluation data:
   - Freeze the KB (`git tag kb-vN`) before E1.
   - Fit detector thresholds and models on control runs only (E2).
   - Freeze prompts before E3 and E4.
9. Give baselines a fair setup: official install, documented flags, the same inputs. Record exact commands and versions.
10. Every run writes a manifest: git SHA, KB tag, tool versions, image digests, model ids, seeds.
11. The author writes the papers. Agents outline, check, critique and format. AI-generated content must be disclosed under IEEE policy (the `scse-paper` skill).
12. Papers under double-blind review must not identify the author anywhere: text, metadata, links or figures.

### Security and privacy

13. KubePulse never reads Secrets: no RBAC for them, and informers exclude them. The single exception is opt-in Helm-release decoding, which keeps manifest identities only (`docs/specs/data-formats.md`).
14. Everything that leaves the cluster passes the redaction layer first. That covers LLM prompts, PR bodies and exported data.
15. Nothing is applied to a cluster without a person's approval of that exact change. Remediation is advise or pull-request only unless `remediation.fix.enabled` is set (off by default, ADR-0011).
16. Every LLM call is written to the audit log (prompt hash, redacted prompt, response, model, cost).
17. Least privilege everywhere. hostNetwork and read-only hostPath are allowed only for the agent, and the trade-off is documented in the chart README.

### Engineering

18. The analyzer is a pure function over snapshots: no cluster access inside `prechange/` (ADR-0002).
19. KB entries are declarative YAML with typed checks. There is no executable code in the KB.
20. Work test-first for analyzer and detector logic. Every check kind has fixture tests; every KB entry ships positive and negative fixtures; every detector has synthetic-signal tests.
21. Specs first. API, CRD and format changes update `docs/specs/` in the same commit. The UI's API types are generated from OpenAPI, never hand-written.
22. Keep diffs small, one concern per change. Update docs and ADRs when behaviour or a decision changes.
23. Pin dependencies and justify new ones in the commit message. Python 3.12 typed with mypy; Go 1.26+ with golangci-lint; TypeScript strict mode.
24. Observability of KubePulse itself: every component exposes health endpoints and its own metrics (`kubepulse_*`).

## Definition of done

- Tests and linters pass for every touched component.
  - Core, while working: `make test-core-affected` (or `python hack/affected-tests.py --run`).
  - Core, at handoff: the affected tests with their fan-out (`make test-core-affected`), plus `cd core && uv run ruff check . && uv run ruff format --check . && uv run mypy kubepulse`.
  - Core, the full suite (`make test-core`, or `cd core && uv run pytest -q`, about 3,000 tests): once before a commit or on request, not after every change.
- New behaviour has tests: fixtures for checks, synthetic signals for detectors, recorded responses for providers.
- Specs, ADRs, this file's tables and the relevant skill are updated.
- For scenario or experiment work, a run directory with a manifest exists and you report its path.
- You state what you verified and what you did not.

## Handoff format (subagents → main session)

```
STATUS: done | partial | blocked
CHANGED: <files>
VERIFIED: <commands run and their results>
NOT VERIFIED / RISKS: <...>
NEXT: <one suggested next step>
```

## Glossary

- **Snapshot:** a directory of cluster objects and node facts (`docs/specs/data-formats.md` §1), the analyzer's only input.
- **KB entry:** a YAML description of one change, with a typed check (§3 of the same spec).
- **Finding:** analyzer output, made of a KB id, the affected object, evidence, severity and sources.
- **Readiness rule:** a KB entry that applies to any upgrade (for example, a PDB that blocks drains), not to a specific version change.
- **Rollout context:** the steps of an in-progress upgrade (cordon, drain, upgrade, uncordon per node) plus cohort membership.
- **Cohort:** nodes already upgraded vs nodes not yet upgraded.
- **Step correlation:** detecting a cluster-level change aligned with the start of a rollout step.
- **Grounding pack:** the evidence given to the LLM for one finding (F/K/G/R items).
- **Fault-equivalent injection:** reproducing the state change an upgrade causes without running the upgrade. It must be validated against one real upgrade.
- **Change record:** one entry in the change journal: what changed on an object, when, and which tool changed it (data-formats §8).
- **Incident:** everything about one failing workload or node grouped together (events, status, detections, linked changes), with a rule-based type and likely cause (data-formats §9).
- **Incident analysis:** the optional LLM explanation of an incident, with cited evidence and checked actions. Rollbacks are computed from change records.
- **Candidate:** one possible fix that code computed for a finding or incident: a typed action with its exact patch (data-formats §11).
- **Fix:** one attempt to repair a cause: the candidates, the model's pick, a person's approval, the change, the check that it worked, and the undo (data-formats §11, ADR-0011).
- **Fixer:** the separate program that applies an approved candidate and undoes it. Installed only with `remediation.fix.enabled`.
- **T_inject / T_impact / T_detect:** timestamps in a run's `events.jsonl`. Lead time = T_impact − T_detect.

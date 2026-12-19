@AGENTS.md

# Claude Code specifics

## Subagents (`.claude/agents/`)

Delegate by role. Each subagent preloads the skills it needs.

| Agent | Use it for |
|---|---|
| `kb-curator` | Upgrade-note inventory, KB entries, readiness rules, add-on compatibility matrices, LLM-assisted extraction with review |
| `graph-engineer` | Snapshot model, context graph, selector semantics, CRD adapters, pre-change analyzer, `kubepulse analyze/diff` |
| `core-service-engineer` | `kubepulse-core` service: informers, cluster cache, leader election, controllers, change journal, incidents, store, REST/SSE API, settings, scheduler |
| `node-agent-engineer` | Go node agent and canary: node facts, probes, log templates, heartbeat, `NodeReport`, otelcol sidecar config |
| `platform-engineer` | Helm chart, CRD manifests, RBAC, images, CI, bundled or existing metrics stack, installs on kind and cloud |
| `detector-engineer` | Features, rollout context, detectors (rules, Holt-Winters, Isolation Forest, Toto, Chronos), modes, recommendations |
| `remediation-engineer` | Providers, grounding packs, redaction, validation chain, advise and PR mode, incident analysis, audit log |
| `ui-engineer` | React dashboard on Carbon (dark by default, blue-first, borderless notifications per `docs/specs/ui-design.md`): the eight views (incidents included), generated API client, live updates |
| `scenario-engineer` | Testbed, scenarios S1–S15, real-upgrade replays, ground truth |
| `eval-analyst` | E1–E4, overhead, incident checks, baselines, statistics, tables and figures |
| `reviewer` | Read-only review of diffs for correctness, security and cluster safety. Run before committing |
| `research-critic` | Read-only adversarial review of novelty, related work, evaluation validity and paper drafts |

## Skills (`.claude/skills/`)

Load the matching skill before doing that kind of work:

`kind-testbed`, `upgrade-replay`, `fault-scenario`, `kb-entry`, `graph-model`, `core-service`, `node-agent`, `collection-stack`, `detector-plugin`, `llm-remediation`, `dashboard-ui`, `helm-chart`, `security-privacy`, `experiment-run`, `related-work-check`, `scse-paper`.

## Guard hook

`.claude/hooks/guard_kube_context.py` (PreToolUse on Bash) blocks mutating cluster commands outside sandbox contexts. Its spec and test cases are in `docs/specs/cluster-guard.md`; implement it in Phase 0. If it blocks you:

- Do not work around it: no `bash -c` wrappers, no scripts written to bypass it, no context switching to slip past it.
- Report the block and ask the user. Only the user edits `.claude/sandbox-contexts`.

## Working style

- Delegate multi-file work to subagents so the main context stays small. Read each handoff block before continuing.
- Use plan mode for anything that touches more than about 5 files, crosses components, or changes a spec or ADR.
- Write files with the Write and Edit tools, not shell heredocs.
- Run the core tests a change can break, not the whole suite each time: `make test-core-affected` (or `python hack/affected-tests.py --run`; `--explain` says why each folder was picked) while working, the same plus ruff, format and mypy at handoff, and the full suite (`make test` or `cd core && uv run pytest -q`) once before a commit or when asked. Core tests live in `core/tests/<package>/`; shared helpers stay at the top of `core/tests/`.
- Look up the active phase in `docs/roadmap.md` at the start of each session, and say which phase a task belongs to.

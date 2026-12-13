# Copilot instructions

Follow `AGENTS.md` at the repository root. It holds the project overview, repository map, commands, hard rules and definition of done.

Before working on an area, read its skill file in `.claude/skills/<name>/SKILL.md`. The table below maps areas to skills:

| Area | Skill |
|---|---|
| `kb/` | `kb-entry` |
| `core/kubepulse/{snapshot,graph,prechange}` | `graph-model` |
| `core/kubepulse/{service,api,store,changes,incidents}` | `core-service` |
| `core/kubepulse/runtime` | `detector-plugin` |
| `core/kubepulse/{remediation,redaction}` | `llm-remediation`, `security-privacy` |
| `agent/` | `node-agent`, `collection-stack` |
| `ui/` | `dashboard-ui` (visual rules: `docs/specs/ui-design.md`) |
| `charts/` | `helm-chart`, `security-privacy` |
| `testbed/`, `scenarios/` | `kind-testbed`, `fault-scenario`, `upgrade-replay` |
| `experiments/`, `results/` | `experiment-run` |
| `docs/research/`, `paper/` | `related-work-check`, `scse-paper` |

Contracts live in `docs/specs/`; code must match them. Decisions live in `docs/adr/`.

Never run mutating `kubectl`, `helm`, `calicoctl` or `kind` commands against a context that isn't listed in `.claude/sandbox-contexts`.

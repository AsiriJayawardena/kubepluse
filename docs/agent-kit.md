# KubePulse: instruction kit for coding agents

> This was the repository's root README until 2026-12-25, when a product README replaced it. It is kept as the record of how the project was set up for coding agents, and for its list of facts still to verify. The paths in it are relative to the repository root.

This kit holds only Markdown. It contains everything a coding agent needs to build the complete KubePulse system described in `docs/design.md`:
- the pre-change analyzer (RQ1)
- the node agent, canary and collection
- the runtime detectors (RQ2)
- grounded and validated remediation (RQ3, RQ4)
- everyday incident investigation: a live change history, incidents for bad images, crash loops and node outages, rule-based causes and optional AI explanations (ADR-0009)
- the eight-view dashboard and API, on IBM Carbon: dark by default, blue-first, borderless notifications (`docs/specs/ui-design.md`)
- Helm packaging
- the full evaluation (E1–E4 plus overhead) and the SCSE 2027 paper

Nothing is parked; `docs/roadmap.md` orders the work into phases.

## What's inside

| Path | Purpose |
|---|---|
| `AGENTS.md` | Main instructions for any agent: architecture, repository map, commands, 24 hard rules, definition of done, glossary |
| `CLAUDE.md` | Claude Code entry point (imports `AGENTS.md`), plus the subagent table, skills list and guard-hook rules |
| `.github/copilot-instructions.md` | GitHub Copilot entry point, mapping areas to skills |
| `.claude/agents/` | 12 subagents. Ten build components or run experiments; `reviewer` and `research-critic` are read-only |
| `.claude/skills/` | 16 skills: the how-to for each area, loaded on demand or preloaded by subagents |
| `docs/specs/` | Contracts: data formats, CRDs, API, Helm values, agent protocol, scenarios S1–S15, cluster guard, UI design |
| `docs/adr/` | Nine accepted decisions: scope, analysis model, testbed tiers, runtime data path, remediation safety, technology stack, name and design language, manifest input identities, change journal and incidents |
| `docs/roadmap.md` | Phases 0–4 with deliverables and exit criteria |
| `docs/research/` | Design review and the related-work table (verified vs unverified) |
| `docs/design.md` | Your original design document |

## Set up in VS Code

1. Create the repository and copy the kit's contents to its root, keeping `.claude/` and `.github/`. Commit.
2. **Claude Code** (the VS Code extension or the CLI in the integrated terminal) picks up `CLAUDE.md`, `.claude/agents/` and `.claude/skills/` from the project. Start a session at the repository root and ask it to list its agents and skills to confirm they loaded.
3. **GitHub Copilot** reads `.github/copilot-instructions.md`. Recent versions can also use `AGENTS.md`; check your Copilot settings.
4. **Do this first:** install the cluster guard. Either reuse the tested files from the earlier `sentinel-agent-kit.zip`, or have Claude implement them from `docs/specs/cluster-guard.md`:
   - `.claude/hooks/guard_kube_context.py` and its tests
   - `.claude/settings.json`
   - `.claude/sandbox-contexts`

   Until the guard exists, nothing technically blocks a mutating command against your cloud contexts.
5. Optional reuse from the same zip: `testbed/`, `scenarios/` (runner, template, S1), the `kb/` schema and validator, `Makefile`, `.gitignore`. Use only the code. That zip's agents and skills had a reduced scope, and these replace them.
6. **Rename reused code.** That zip predates the name KubePulse. Replace `sentinel` with `kubepulse` in everything you bring over (kind contexts `kind-kubepulse-*`, variable `KUBEPULSE_SANDBOX_CONTEXTS`, cluster names, paths), then run its tests. For example: `Rename every sentinel identifier in testbed/, scenarios/ and .claude/hooks/ to kubepulse per ADR-0007 and rerun the tests.`

## Starter prompts (paste into Claude Code)

**Phase 0**
1. `Read AGENTS.md and docs/roadmap.md. Set "ACTIVE: Phase 0". Install the cluster guard per docs/specs/cluster-guard.md and show me the test results.`
2. `Use the platform-engineer subagent to scaffold core/, agent/, ui/, charts/kubepulse/, the Makefile and CI per Phase 0 and ADR-0006. Plan first.`
3. `Use the scenario-engineer subagent to build the kind profiles and S1 (kind-testbed and fault-scenario skills), then run S1 fault and control on kind and give me the run directories.`
4. `Use the graph-engineer subagent to implement the snapshot tool v1 (data-formats §1) with the privacy rules and tests.`
5. `Load the related-work-check skill and verify the first 12 items in docs/research/related-work.md, keeping a search log.`

**Phase 1:** use `kb-curator` for the 1.24–1.37 inventory, then entries, then `kb-v1`; `graph-engineer` for the graph, the 12 check kinds and `kubepulse analyze`; `scenario-engineer` for S2, S3, S6, S9, S11, S12 and S13; `eval-analyst` for E1.

**Phase 2:** use `node-agent-engineer` (agent, canary, otelcol), `platform-engineer` (VictoriaMetrics, kube-state-metrics, chart), `core-service-engineer` (informers, controllers, change journal, incident controller, store, API) and `detector-engineer` (features, modes, detectors); then `scenario-engineer` for S14 and S15, and `eval-analyst` for E2 and overhead.

**Phase 3:** use `remediation-engineer` (providers, grounding, redaction, validation chain, PR mode, incident analysis) and `scenario-engineer` (`remediate.sh`); then `eval-analyst` for E3, E4 and the incident checks.

**Phase 4:** use `ui-engineer`. Start with `Build the theme system, --kp-* tokens, palette, feedback wrappers and the /__design route per docs/specs/ui-design.md, with the contrast and computed-style tests`, then the eight views. Also use `platform-engineer` (installs on kind and one cloud), the `scse-paper` skill, and `research-critic` on every draft.

**Every phase:**
- Run `reviewer` before commits.
- Use plan mode for changes that cross components.
- Keep `docs/specs/` ahead of the code.

## Reading order for you

1. `AGENTS.md`
2. `docs/roadmap.md`
3. ADRs 0001–0009
4. `docs/specs/data-formats.md`
5. The skill for the area you're about to build

## Facts marked "verify" or "confirm"

These were not settled from a primary source in this kit. Check each before relying on it:
- Whether references count toward SCSE 2027's six pages
- Flags of Pluto, kubent, kubepug and K8sGPT at the versions you pin
- Cilium and MetalLB node-selector fields for the adapter registry
- `request.dryRun` in ValidatingAdmissionPolicy CEL, and the node-name claim used by the own-node policy
- The kind version and node image for 1.23; the `pkgs.k8s.io` start version for Tier 2 VMs
- otelcol receiver and exporter keys at the pinned collector version
- Argo CD and Flux tracking metadata keys
- The IEEE AI-disclosure wording at submission time
- Carbon details at the pinned `@carbon/styles` version: theme module paths, the option that turns off CDN fonts, and the classes behind the notification stripe and outline
- The name: "KubePulse" is already used by other Kubernetes projects (ADR-0007). Confirm or change it before a public release

This section moved here from the root README when the product README replaced it, so the checks aren't lost.

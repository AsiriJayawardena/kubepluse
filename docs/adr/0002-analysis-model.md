# ADR-0002: Pre-change analysis is snapshot-based, counterfactual, and driven by a typed KB

- **Status:** accepted, 2026-12-11

## Context

Design v0.1 describes a context graph built from informers and a knowledge base described as "a structured list of version changes". Research needs reproducible, testable analysis. The product needs continuous analysis inside the cluster.

## Decision

1. **Snapshots are the analyzer's only input.** `core/kubepulse/prechange` is a pure function: (snapshot, KB, current version, target version) → findings. Producers include kubectl and client collectors, the core's informer cache (continuous, on schedule or on demand), rendered or Git manifests, opt-in Helm releases, and fixtures. The format is `docs/specs/data-formats.md` §1.
2. **Counterfactual evaluation.** For each applicable KB entry, apply the predicted post-change state to a copy of the graph (remove a label, add a taint, evaluate a node requirement) and re-evaluate the affected relations. Report only real changes. An object that already accepts both the old and the new label is not at risk.
3. **A typed, declarative KB.** YAML entries validated by a JSON Schema, drawn from a closed set of 12 check kinds implemented in core (data-formats §3). It covers:
   - version changes (labels, taints, APIs, fields, defaults, flags, node requirements, config values)
   - add-on compatibility matrices
   - readiness rules that apply to any upgrade (PDBs blocking drains, fragile webhooks)

   No code lives in the KB.
4. **Inventory before entries.** Every upgrade-relevant note for 1.24–1.37 is listed in `kb/inventory/` whether or not it is checkable. That gives coverage numbers and prevents cherry-picking.
5. **Versioned KB.** The KB ships in the image, tagged `kb-vN`. Overrides come from a ConfigMap or a Git ref.

## Alternatives considered

- **Live-graph-only analysis (v0.1):** rejected as the only path, because it is hard to test and to reproduce. The informer cache stays, but only as a snapshot producer.
- **OPA/Rego or CEL for checks:** rejected for v1. These are expressive but harder to count, validate and generate with LLM assistance. Revisit if the check kinds exceed about 15.

## Consequences

- The same analyzer code runs in the CLI, in CI, in experiments and in the core service.
- A new class of change needs either an existing check kind or a schema change with fixtures and an ADR update.
- Coverage is measurable: inventory items → checkable → covered.

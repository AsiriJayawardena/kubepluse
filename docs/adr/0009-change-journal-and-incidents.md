# ADR-0009: Change journal and incident investigation

- **Status:** accepted, 2026-12-13
- **Amended:** 2026-12-27 by ADR-0011 (a fix for an incident can be applied after a person approved it; analyses stay advise only)

## Context

KubePulse watches the cluster all the time, but the design centres on upgrades. Everyday failures need the same evidence: a bad image, a crash loop, a node going down. Two gaps stood out:

1. Configuration changes showed up only in periodic snapshots, so "what changed right before this broke?" had no immediate answer.
2. The LLM handled only pre-upgrade findings, because its evidence pack is built around a KB entry.

## Decision

1. **Change journal.** Core records every change to an object's desired state as the informer sees it (data-formats §8). Each record says what changed, when, and which tool changed it (from managedFields), with a redacted diff that keeps `before` values for rollbacks.
2. **Incidents.** Core groups the signals about one failing node or workload into an incident (data-formats §9):
   - Kubernetes reasons and events
   - runtime detections
   - linked changes
   - new log templates

   A fixed rule table names the type and likely cause, with no LLM involved. Pods roll up to their workload, and pods on a down node roll up to the node.
3. **Incident analysis (optional).** On request, or automatically for high and critical incidents when `incidents.explain: auto`, the LLM gets a redacted evidence pack (I/E/S/C/L/D/G/K items) and returns a cause plus actions that cite those items.
   - A rollback is computed by KubePulse from the change record, never written by the model.
   - Patches go through the ADR-0005 checks, except the sandbox step.
   - Nothing is applied automatically.
4. **Attribution.** An incident on a node in an active rollout's upgraded cohort sets `during_rollout` and also feeds that rollout's recommendation. Otherwise it stays an everyday incident, with no rollout banner (the S8 rule).

## Consequences

- New code: `core/kubepulse/changes/` and `core/kubepulse/incidents/` (core-service skill), plus incident packs and prompts in `core/kubepulse/remediation/` (llm-remediation skill).
- New API, SSE events and UI views: `docs/specs/api.md` and `docs/specs/ui-design.md`.
- New scenarios S14 (bad image) and S15 (node outage).
- The incident checks (`experiment-run` skill) are reported apart from RQ1–RQ4. This is a product feature, not a research claim: K8sGPT and HolmesGPT already explain incidents with LLMs (`docs/research/related-work.md`).
- **Privacy.** Diffs use reduced objects, and event messages and templates pass redaction before any provider call. The default `explain: on_demand` sends nothing until someone asks.

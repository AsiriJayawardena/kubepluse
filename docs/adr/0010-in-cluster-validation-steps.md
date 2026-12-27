# ADR-0010: Validation steps not yet available in-cluster

- **Status:** accepted, 2026-12-16
- **Amends:** ADR-0005 §3 (what `valid` means in-cluster)
- **Amended:** 2026-12-27, a seventh step `effect` that runs in-cluster (see "Amendment 2026-12-27" at the end)

## Context

ADR-0005 §3 says a suggestion is shown as valid only if every *enabled* step passes. In-cluster, core runs only two of the six steps today:

| Step | In-cluster status | Why |
|---|---|---|
| `schema` | runs | |
| `evidence` | runs | |
| `kubeconform` | skipped | core bundles no offline JSON schemas (built-in kinds and CRDs) yet |
| `dry_run` | skipped | needs the chart's create/patch RBAC on the target kinds plus the dry-run-only admission guard (security-privacy skill); neither ships yet |
| `policy` | skipped | engine `none`, or Kyverno/conftest not run by core yet |
| `sandbox` | skipped | apply-then-reinject runs only in the E3/E4 harness, never in-cluster |

`remediation.validation.kubeconform` defaults to `true`, so read literally, ADR-0005 would make every in-cluster suggestion invalid (an enabled step never passes). Reporting kubeconform as "disabled" would hide that the operator asked for it. The review of 2026-12-16 found that the UI and the timeline said "valid" with no hint that four steps had not run.

## Decision

1. **`valid` in-cluster means:** the model returned a patch (`status: ok`), `schema` and `evidence` passed, and no step failed. A step that cannot run is `skipped`, with the reason in its `detail`, and does not by itself make a suggestion invalid.
2. **Skips are never silent.** Every report lists all six steps. A skipped step says whether it is disabled by configuration (`disabled (remediation.validation.kubeconform: false)`) or enabled but not available (`enabled, but core bundles no offline schemas yet: not run`). Consumers show the skipped steps next to `valid`.
3. **Wording.** Places that summarise a report in one phrase do not say a bare "valid". The timeline says "schema and evidence checks passed" or "validation failed".
4. **E3/E4 are unaffected.** The harness runs all six steps (kubeconform with schemas, dry-run and the sandbox against the kind context), and there a suggestion is valid only if every step passes, as ADR-0005 §3 says.
5. **Revisit** when a step becomes available in-cluster: it then counts toward `valid` whenever it is enabled, and this ADR's table shrinks.

## Consequences

- `valid` is a weaker statement in-cluster than in the harness. Metrics computed from in-cluster runs (none today) must say which steps ran.
- No API or format change: `valid` and the six steps keep their shape (data-formats §6). The data-formats text and the timeline wording change.

## Amendment 2026-12-27: the step `effect`

**Why.** With the steps above, `valid` means that an answer has the right format and uses only names from the evidence. Nothing asked whether the change would work. In a development check on 2026-12-26 a 7B model in the cluster wrote a budget change that blocks the drain even harder, a memory limit that was still too low, an invented configuration value and two patches that change nothing. All were called valid.

**Decision.** A step `effect` runs after `evidence`, in-cluster and in the harness. Code applies the patch to a copy of the snapshot and asks the analyzer again (rules: data-formats §6). It needs no cluster access and no model.

| Step | In-cluster status | Why |
|---|---|---|
| `effect` | runs | the snapshot, the KB entry and the analyzer are already in core |

- **Decision 1 now reads:** the model returned a patch, `schema` and `evidence` passed, and no step failed, `effect` included. `effect` has a third result, "cannot tell". It is stored as `skipped` with the reason and does not make an answer invalid, because most fixes of an incident and every change KubePulse cannot simulate would otherwise count as wrong.
- **Decision 2 now reads:** every report lists all seven steps. Reports stored before this date have six, and readers accept both.
- **Decision 3 stays.** The timeline's sentence remains true, because a failed `effect` makes the answer invalid.
- **Decision 4, E3/E4:** the harness runs `effect` too. There a "cannot tell" does not count against `valid`, because the sandbox step answers the same question by trying it.
- **What `pass` does not mean.** The analyzer sees configuration, not behaviour. `pass` says that the reported risk is gone on paper and that nothing the finding is about got smaller or much wider. Only the sandbox step shows that the change survives the fault.

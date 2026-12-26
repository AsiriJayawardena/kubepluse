# ADR-0011: Fixes that a person approves

- **Status:** proposed, 2026-12-27. It records the plan the author approved on 2026-12-26; the author accepts the text.
- **Amends:** ADR-0005 decision 1 ("Never apply"), ADR-0010 (the in-cluster `dry_run` step, for fixes only) and rule 15 of `AGENTS.md`

## Context

Until now KubePulse only advises. "Suggest a fix" and "Explain with AI" return text and patches, and pull-request mode puts one into a repository. RQ3 asks whether a grounded model gives correct fixes, and the author wants a feature that also carries a fix out, with a person approving each one.

A development check on 2026-12-26 (`results/e3/dev/pilot-2026-12-26/`; not evidence for the paper) ran two small models inside a cluster on CPUs:

- The 7B model named the right cause of all seven broken apps.
- When it wrote a change itself, some changes were wrong in ways no check caught: a disruption budget made stricter instead of looser, a memory limit that was still too low, an invented configuration value.
- The 1.5B model gave no usable free-text answer. When the right fix was missing from a list, it picked a wrong one instead of declining.

So neither a model's patch nor a model's "no" can be trusted alone.

## Decision

1. **A person approves every change to a cluster.** An approval covers one exact change to one object. It lapses when it is not used in time or when the object changes. No mode, value or setting applies a change without it.
2. **Code computes the change; the model picks.** KubePulse works out a short list of typed fixes, each with its exact patch. The model names one of them or "none", with a reason and cited evidence. It never writes a patch that this feature applies. Without a model, or when it does not answer in time, the list is shown in a fixed order.
3. **A fix that would not work is not offered.** Every candidate passes the `effect` check (applied to a copy of the snapshot and analyzed again) before it is listed, and a server-side dry run before it can be approved. When the list is empty, code answers "no fix"; the model is not asked.
4. **One switch, off by default.** `remediation.fix.enabled` is a chart value.
   - Off: nothing is rendered that can write to anything but KubePulse's own resources.
   - On: a separate program, the fixer, may patch four kinds of object (Deployment, StatefulSet, DaemonSet, PodDisruptionBudget) in the namespaces the operator lists, and single other objects the operator names.
   - A dashboard switch (`remediation.fix.paused`) can stop fixing at run time. It can never enable what the chart left off.
5. **Core never writes to workloads,** with the switch on or off. Core talks to the model, so the process that reads model output has no permission to change anything it reads about. Only the fixer has, and it talks to nothing but the API server.
6. **A fix that is not confirmed is undone.** The fixer stores the old values before it writes. Core watches object status, node reports and the analyzer, never the metrics store. Without a confirmation in the time the action allows, the change is undone, also when core is down. There are two exceptions: someone else's later change is never overwritten, and a fix that brought back some but not all pods stays until a person decides.
7. **A failed undo is loud.** It is shown on every page until a person acknowledges it, and no new fix starts before that.
8. **Everything is recorded:** the evidence, the list and its order, the model's answer, each check, who approved which change, the old values, every signal that led to the verdict, and the undo.

Rule 15 of `AGENTS.md` becomes: "Nothing is applied to a cluster without a person's approval of that exact change. Remediation is advise or pull-request only unless `remediation.fix.enabled` is set (off by default, ADR-0011)."

Formats: `docs/specs/data-formats.md` §11. Resource, fixer rules and admission policies: `docs/specs/crds.md`, "RemediationFix". Endpoints: `docs/specs/api.md`, "Fixes". Settings: `docs/specs/config.md`, "Approved fixes".

## Alternatives considered

- **The model writes the patch and repairs it when a check fails.** More general, but the check on 2026-12-26 shows wrong values that no check can catch without knowing the right one. It stays available as advice and as an experiment arm.
- **Apply without approval for "safe" kinds of fix.** Not now. It would need evidence on how often such fixes are wrong, and its own decision record.
- **Core applies the fix.** Simpler, but it gives write access to the process that handles model output.
- **Pull requests only.** They stay the way for objects that Argo CD or Flux manage. They do not help in an incident without GitOps.

## Consequences

- With the switch on, the fixer's token can change pod templates in the listed namespaces, which is as strong as running code as those workloads. The chart README says so. Two admission policies narrow it: no other service account, no new host access or privilege, and no approval written by anything but core.
- The feature needs Kubernetes 1.30 or newer (ValidatingAdmissionPolicy v1) and dashboard authentication. The chart refuses to render it otherwise.
- The dashboard token is shared, so an approval names a person only by what they typed. It is stored as "stated, not verified" until OIDC exists.
- Advise and pull-request mode do not change.
- Autonomous remediation stays a non-goal (`docs/design.md` §4).

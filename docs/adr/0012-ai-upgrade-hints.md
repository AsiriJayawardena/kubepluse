# ADR-0012: AI hints beside the pre-change analysis

- **Status:** proposed, 2026-12-27. The author approved the plan on that day; the author accepts the text. Nothing is built. Work starts after the approved fixes (ADR-0011) and E3.
- **Amends:** nothing. ADR-0002 stays as it is: the analyzer remains a pure function over the snapshot and the KB, without a model.

## Context

The pre-change analysis finds only what the KB lists. In the held-out incident study it flagged none of 11 public outages (`results/summary/e1/e1-incidents.md`): 7 lacked a KB entry, 4 need a new kind of check. Ten of the 11 concern an add-on or a cloud provider, not Kubernetes itself.

The author asked for a second path: a model that goes through the documentation for what runs in the cluster.

What we know so far, from development checks (not evidence for a paper):

- **Finding the right note is mostly a search problem.** For 176 KB entries whose changelog quote is in the bundled release-note index, the existing BM25 search was queried with every key and value of the entry's positive fixture, over one minor step. The right note was among the first 10 in 81% of cases and among the first 30 in 86%. A step has about 365 notes. The fixtures are tiny clusters; a real one is noisier.
- **A small model says "no" more reliably when it is asked about one option at a time.** On the fix cases of 2026-12-27 (`results/e3/dev/none-ways-2026-12-27/`), the 7B model declined correctly in 8 of 9 cases that way and in 4 of 9 when it picked from a list. It also overlooked more right answers: 16 of 24 instead of 21.

Similar features exist for single platforms, so the idea itself is not new:

- Red Hat OpenShift: "AI-powered update assessment is generally available" ([blog](https://www.redhat.com/en/blog/ai-assisted-cluster-updates-red-hat-openshift-5), read 2026-12-27).
- Amazon EKS: "A skill for AWS DevOps Agent that performs read-only upgrade readiness assessments for Amazon EKS clusters" ([docs](https://aws.github.io/tools-for-devops-agent/skills/eks-upgrade-readiness/), read 2026-12-27).

No claim about novelty is made before a logged search (`related-work-check` skill).

## Decision

1. **A second path beside the KB check.** On request, KubePulse searches pinned documents for notes that fit the cluster, asks the model about each one, and shows what is left as **AI hints**.
2. **Code finds, the model judges, code checks.**
   - Code lists what the cluster uses (versions, kinds, fields, flags, labels, images, cloud provider) and picks the notes that share a concrete term with it, at most 30 per minor step.
   - The model answers one question per note and object: does this note affect this object?
   - Code keeps a hint only when its quote is in the note word for word, the object and the field exist, the note belongs to the version window, and no KB finding already covers it.
3. **A hint is not a finding.** It has its own store table and its own place on the page, labelled "AI hint, not verified". It never changes a severity count, an exit code, a recommendation or an experiment result, and it never blocks an upgrade.
4. **People turn hints into knowledge.** A confirmed hint can be saved as a KB entry with `review.status: draft`. Only the author sets `verified` (rule 7).
5. **Off by default** (`intelligence.preChange.aiHints.enabled: false`). The model's prompts pass the redaction layer, and every call is in the audit log, as for all model calls.
6. **No access to the internet.** Documents are fetched when a release is built, each with a pinned version, its licence and the date. A source whose licence does not allow a copy is only linked. Document text is untrusted input: it is reviewed at build time, and the model can only answer in a fixed form.
7. **A trial decides whether it is built.** The trial hides known KB problems in a normal-size synthetic cluster. Prompts are developed on the entries of 1.24 to 1.29 and judged once on those of 1.30 and later. It is built only if, on the second group, the in-cluster 7B model finds **at least 60% of the known problems with at most 5 wrong hints per check**. The result is written down either way, next to two simpler ways: the word search alone, and the KB check without that entry.
8. **The 11 outages of E1 are not a test for it.** They are known by now. A fair test uses new public outages, collected after documents, prompts and model are frozen.

## Alternatives considered

- **Let the model replace the KB check.** Rejected. The KB check gives the same answer every time and had no false alarm in E1; a model guarantees neither.
- **An agent that browses the web by itself.** Rejected for now. It needs internet access from the cluster, its sources change between runs, and any page could carry instructions for the model.
- **Only let a model draft KB entries ahead of time** (roadmap, Phase 3). It stays planned and helps every cluster, but it does not look at the cluster in front of it.
- **Give the model the whole changelog.** Too long for a small model in a cluster, and slow on CPUs.

## Consequences

- KubePulse can point at risks that nobody has entered yet, at the price of wrong hints that a person has to sort out.
- A check takes minutes, not seconds. The estimate is 10 to 40 minutes per minor step on 4 CPUs; the trial measures it.
- The documents need upkeep with every release. Without notes for add-ons and cloud providers the path misses most of what E1's outages were about.
- Risks that no document states stay invisible, such as a workload that no longer fits on its node. They need calculated checks, which are separate work.
- When the go rule of decision 7 is not met, this record is closed as rejected, with the numbers.

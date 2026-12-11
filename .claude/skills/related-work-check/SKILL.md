---
name: related-work-check
description: Procedure for verifying related-work, novelty and external-fact claims for KubePulse - primary-source rules, how to record evidence (URL, access date, location, short quote), the search log, wording rules for novelty and commercial tools, the comparison dimensions for the paper, the queue of unverified items, and BibTeX rules. Use before adding or changing any claim about other tools, papers, Kubernetes facts or novelty in docs/research/ or paper/, and when the research-critic reviews.
---

# Related-work and fact checks

The living document is `docs/research/related-work.md`, with its "Verified" table and "UNVERIFIED" list. The search log is `docs/research/search-log.md`. AGENTS.md rule 6 applies.

## Procedure for one claim

1. **Classify the claim:**
   - capability ("X does Y")
   - absence or novelty ("no tool does Z", "first")
   - statistic ("50.4% of incidents…")
   - version fact ("1.24 removes…")
2. **Find the primary source.**
   - Papers: the publisher page or DOI; for arXiv, give the version you read.
   - Tools: official docs or the README at a **pinned tag or commit**, plus release notes.
   - Kubernetes: CHANGELOGs, KEPs, official blog and docs (the `kb-entry` skill has the source rules).
   - Use secondary sources (news, vendor blogs, reposts) only when no primary source exists, and label them "secondary".
3. **Open it in this session** (WebSearch or WebFetch, or the browser for pages that need it). Record the URL, the access date, where in the source (section, page or line) and a short verbatim quote, under 25 words.
4. **Update the table:** move the item to "Verified" with the date, or leave it in "UNVERIFIED" with what is missing. Never promote an item from memory.
5. **Tell the caller** which sentences must change and the evidence for each.

## Novelty and comparison wording

- Absence claims require a logged search. At minimum, search IEEE Xplore, the ACM Digital Library, USENIX, arXiv and Google Scholar with the keyword set below; GitHub topics; the CNCF landscape categories (observability, continuous optimization, security and compliance); and vendor docs of named commercial tools.
- Phrase it as: "To our knowledge, among the tools and papers we reviewed (searched <date>), none …". Never write "first" or "only" without that log.
- **Commercial tools:** compare documented capabilities only. Quote their docs, date the check, and never guess at internals. Products change, so re-check before submission.
- **Keep differences demonstrable:** "evaluated on an open benchmark", "counterfactual selector semantics", "cohort comparison during rollouts", "fixes validated by re-injecting the fault". Every difference needs a section or result behind it.

## Search keyword set (log every query)

- Kubernetes upgrade failure
- upgrade failures distributed systems
- configuration change testing production
- configuration dependency cloud
- safe deployment anomaly detection
- change-induced incident detection
- bad software change detection
- canary analysis
- LLM incident mitigation cloud
- LLM root cause analysis
- LLM Kubernetes troubleshooting
- AIOps benchmark agents
- log template mining
- time-series foundation model anomaly

## Comparison dimensions (paper table; one row per system, ✓ only with evidence)

| Dimension | Meaning |
|---|---|
| Pre-change semantic analysis | Selectors, taints, flags and node requirements, not only API versions |
| API deprecation scanning | Removed or deprecated API versions |
| Rollout-aware runtime detection | Uses rollout steps and cohorts |
| Grounded remediation | Cites evidence; output constrained by a schema |
| Validated remediation | Dry-run, policy and fault re-injection |
| Open and reproducible | Code and benchmark available |
| Deployment | In-cluster, SaaS, or provider-side |

## Queue (UNVERIFIED; open each before citing)

- **API scanners:** Pluto, kubent, kubepug. Confirm flags, scope and output formats at pinned versions.
- **LLM operations:** K8sGPT, HolmesGPT, kubectl-ai.
- **Commercial AIOps:** Datadog Watchdog, Dynatrace Davis, Komodor, Causely. Also Netdata machine-learning anomaly detection.
- **Systems papers:**
  - Zhang et al., software upgrade failures in distributed systems (SOSP 2021)
  - Sun et al., testing configuration changes in context (OSDI 2020)
  - Chen et al., configuration dependencies (ESEC/FSE 2020)
  - Sieve (OSDI 2022) and Acto (SOSP 2023)
  - Kayenta and FUNNEL
  - ITBench
- **LLM incident papers:**
  - Ahmed et al., LLMs for root cause and mitigation of cloud incidents (ICSE 2023)
  - Chen et al., RCACopilot (EuroSys 2024)
  - newer LLM-agent operations benchmarks found by search
- **Logs and time series:** Drain (ICWS 2017), DeepLog, LogBERT, LogHub, the Chronos paper.

## BibTeX rules (`paper/refs.bib`)

- Papers: a DOI when one exists. Web sources: `howpublished` with the URL and `note = {Accessed: YYYY-MM-DD}`.
- One key style, `firstauthorYEARword`. No entry without a verified row in `related-work.md`.
- Software: cite the repository or docs at the pinned version, with the tag in the note.

---
name: scse-paper
description: Venue rules and writing workflow for KubePulse's paper at the 10th IEEE SCSE 2027 (University of Kelaniya) - format (4-6 pages, A4, IEEE conference template, Times 10 pt, 8 pt in figures and tables), double-blind anonymization, similarity limit, abstract and keyword limits, IEEE references and AI-use disclosure, a page budget built around the methodology (RQ1, RQ2 and RQ3 in the paper, RQ4 as future work), generated tables and figures, the pre-submission checklist, camera-ready and the talk. Use for anything in paper/ or slides for the presentation.
---

# SCSE 2027 paper

## Venue facts (confirm each on the official site and in CMT before relying on it)

| Item | Value | Source status |
|---|---|---|
| Conference | 10th IEEE International Research Conference on Smart Computing and Systems Engineering (SCSE 2027), University of Kelaniya, Sri Lanka; hybrid | scse.kln.ac.lk |
| Dates | The author tracks them. Agents never plan, prioritise or cut scope around paper dates | n/a |
| Submission | CMT, double-blind | scse.kln.ac.lk/submissions |
| Length | 4–6 pages | Same page. Check whether references count toward the limit |
| Format | A4 PDF, Times New Roman 10 pt, 8 pt in figures and tables; IEEE referencing | Same page. Use their template if they provide one |
| Abstract / keywords | Abstract at most 300 words; at most 5 keywords | Same page |
| Similarity | At most 30%, excluding references | Same page |
| Paper type | No review papers | Same page |
| Track | Software Engineering (cloud-native systems, CI/CD and DevSecOps are listed) | Same page |
| Proceedings | Past editions are in IEEE Xplore and indexed by Scopus | Recheck for 2027 |

Re-check this table on the site when the author asks, and record the access date here.

## Template and build

- Use `\documentclass[conference,a4paper]{IEEEtran}`, unless SCSE supplies its own template, in which case use that.
- References: `IEEEtran.bst`, from `paper/refs.bib` (`related-work-check` skill).
- **Layout:**
  - `paper/main.tex`: the long version (thesis)
  - `paper/short/main.tex` and `paper/short/sections/*.tex`: the 6-page version that is submitted (author, 2027-01-02). It shares the tables, numbers, figures and `refs.bib`; the cuts are its own
  - `paper/sections/*.tex`
  - `paper/figures/architecture.pdf`: written by `python paper/diagrams/tools/build.py --pdf` (Chrome or Edge, no draw.io needed)
  - `paper/tables/` and `paper/generated/`: written only by two generators, each with a provenance file (except `tables/abbreviations.tex`, the hand-written table of abbreviations and terms):
    - `python -I paper/tools/e1_numbers.py`: RQ1 table, held-out incidents, check kinds and their numbers (from `results/summary/e1` and the KB at tag `kb-v1`)
    - `python paper/tools/scenario_table.py`: development runs (from `results/scenarios` and `results/tier2`)
- `make paper` (long) and `make paper-short` (6 pages) build with latexmk. It fails on undefined references, overfull boxes above 1 pt, missing figures, or more than 6 pages.
- **Anonymous mode** sets the author block and acknowledgments to placeholders. `\hypersetup{pdfauthor={}, pdftitle={...}}` keeps metadata clean.

## Double-blind rules (AGENTS.md rule 12)

- No names, affiliations, emails, funding or personal URLs anywhere, including PDF metadata, figure metadata, screenshots, file paths, cluster or user names in terminal captures, and Git remotes.
- Cite your own earlier work in the third person.
- Code and benchmark link: use an anonymized mirror, choosing the service at submission time and checking it hides the account, or write "will be released upon acceptance". Never link the real repository during review.
- Check: `pdfinfo`, `exiftool` on the PDF and every figure, plus `pdftotext main.pdf - | grep -i -E '<your name>|<university>|<github user>'`.

## Page budget for six pages

The author decided the scope on 2026-12-26: the paper proposes the plugin, so the methodology section explains in detail how it works. RQ3, the model inside the cluster, is a main research point: the methodology gives it the most detail, and its results (E3) get one table and one figure. RQ1 is evaluated (E1). RQ2 is reported from E2, or from development runs until E2 has run. RQ4 is future work. Until the E3 runs exist, the text says that they are still to come and shows no numbers.

| Section | Pages | Content |
|---|---|---|
| Title, abstract, keywords | 0.4 | Abstract around 200 words: problem, how the plugin works, results that exist with their numbers |
| I. Introduction | 0.6 | The Reddit outage (cited); gap; RQ1 to RQ3; the contributions; the abbreviations table |
| II. Background and related work | 0.5 | The comparison table (`related-work-check` skill) plus one paragraph per area |
| III. Methodology | 2.4 | Architecture figure (half a page); snapshot and graph; KB with one entry and the check kinds; the analysis as an algorithm; agents and data path; detection modes with their equations; incidents; the in-cluster model: how code computes the possible fixes, how the model picks one, how a person approves it, how it is watched and undone. Explain each component by itself, never through one scenario |
| IV. Evaluation setup | 0.5 | Scenarios and tiers; baselines, freezes, held-out incidents; the RQ3 cases described by what breaks, never by scenario number |
| V. Results | 0.9 | RQ1 table, incident table, cost; RQ2; the RQ3 table (one row per mode) and figure (refused, stopped, worked, undone, kept). The development runs shrink to three sentences |
| VI. Discussion and threats | 0.3 | From the `experiment-run` threats table |
| VII. Conclusion | 0.2 | One answer per RQ, then future work with RQ4 |
| References | 0.5 | About 20 entries; more than six authors become "et al." (`IEEEtranBSTCTL` in `refs.bib`) |

- At most three figures and five small tables. Table rows stay on one line.
- Hypotheses and RQs use the exact wording from `docs/design.md` §5.
- Report every RQ that has results. An RQ whose runs are still in progress is stated as such, with no projected numbers. Planned work is never presented as a result.

## Writing rules

- The author writes the prose. Agents outline, check consistency, tighten, format and critique (AGENTS.md rule 11).
- Every number comes from the two generators above, through `\input` or a macro. Never type numbers by hand.
- Claims stay within the CIs and are scoped to the tiers they were measured on (for example, "on kind with fault-equivalent injection").
- Terms follow the AGENTS.md glossary: one name per concept.
- Dashboard screenshots in the paper use the light theme, which prints better and stays legible at 8 pt. The talk uses the dark theme. Crop to the relevant panel and anonymize cluster names.
- Similarity: write fresh text. Don't paste from `docs/` or vendor pages. Quote rarely and briefly.

## AI-use disclosure (IEEE policy)

IEEE requires authors to disclose AI-generated content (text, figures, images or code) in the acknowledgments, naming the system and the sections or tasks where it was used. Re-read the current IEEE author-guidelines page before submitting and record the URL and date here.

- **Submission:** keep the disclosure, with no identifying details.
- **Camera-ready:** keep the disclosure next to the restored acknowledgments.

## Pre-submission checklist

- [ ] Venue table re-confirmed (dates, page rule, template) and dated
- [ ] At most 6 pages, A4, fonts embedded (`pdffonts`), 10 pt body and 8 pt figure and table text
- [ ] Abstract at most 300 words; at most 5 keywords
- [ ] Anonymity checks pass; no real repository links
- [ ] No `??` or missing citations; every reference has a verified row in `related-work.md`
- [ ] Every number traces to a `.provenance.json`
- [ ] The `research-critic` agent has reviewed the latest draft; its required changes are done or rebutted in writing
- [ ] AI-use disclosure present
- [ ] Similarity check run if the university provides one; target well under 30%
- [ ] Track selected in CMT and conflicts declared

## After acceptance

- De-anonymize; add acknowledgments and the AI disclosure.
- Complete the IEEE copyright form, and PDF eXpress if the venue requires it. Meet the registration rules, including whether an author must present.
- Prepare the talk (confirm the slot length):
  - problem
  - one slide per RQ with its main result
  - the S1 demo (pre-change finding, then the runtime pause, then the validated fix), recorded in Phase 4 as a fallback for the hybrid format
  - limitations
- Keep the longer evaluation for the full paper or thesis chapter (roadmap Phase 4).

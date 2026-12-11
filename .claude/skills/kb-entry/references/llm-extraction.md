# LLM-assisted KB extraction (Phase 3)

**Goal.** Scale the inventory and entries across many releases, and measure how well an LLM can turn release notes into checkable entries. The result is itself reportable (extraction precision and recall). Drafts never skip human review.

## Pipeline (`core/kubepulse/kb/extract/`)

1. **Chunk.** Split `CHANGELOG-1.xx.md` into notes: one bullet or paragraph each, keeping the section heading (Urgent Upgrade Notes, Deprecation, API Change, and so on) and the PR link.
2. **Classify.** For each note, ask the model, using the remediation `LLMProvider` with a frozen prompt, for:
   - `relevant_for_upgrade`
   - `category`, from the `change_type` enum
   - `checkable`: yes, partial or no
   - a one-line summary

   The output is JSON against a schema.
3. **Draft.** For `checkable: yes` notes, ask for a draft KB entry that validates against the JSON Schema. The model must copy a verbatim quote from the note (check it programmatically: it must be a substring), and it must not invent versions (check them against the CHANGELOG's minor).
4. **Validate automatically:** schema check, the substring-quote check, version consistency, and a duplicate check against existing entries.
5. **Human review.** The `kb-curator` and then the author accept, edit or reject each draft and inventory row. Drafts always land as `review.status: draft`.
6. **Fixtures.** These are written by the curator. The model may propose them, but the curator must check every one.

## Evaluation

| Measure | How |
|---|---|
| Relevance and category accuracy | Against the manual inventory for the same minors (ground truth from Phase 1) |
| Checkable recall | Share of manually checkable items that the model drafted |
| Entry field accuracy | Per field: check kind, params, severity. Plus the share of drafts that pass validation unchanged |
| Cost and latency | Per note; local vs hosted model, reusing the E4 setup |

## Rules

- Freeze the prompts and models before measuring, and record them in the run manifest.
- Log every call to the audit log (ADR-0005), with redaction even though changelogs are public, so behaviour stays uniform.
- Never merge a draft automatically.

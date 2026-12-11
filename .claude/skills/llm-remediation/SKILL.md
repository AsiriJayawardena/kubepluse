---
name: llm-remediation
description: Design and implementation rules for KubePulse's remediation engine - the OpenAI-compatible provider interface (local or hosted), grounding packs with cited evidence ids, the BM25 release-note index, the prompt contract and output schema, the evidence check, redaction, the validation chain (schema, evidence, kubeconform, server dry-run, policy, sandbox apply-then-inject), advise and pull-request modes with GitOps mapping, audit logging, prompt-injection handling, and the E3/E4 protocols. Use when working in core/kubepulse/{remediation,redaction} or on E3/E4.
---

# Remediation engine (RQ3, RQ4)

The safety model is ADR-0005, and the formats are `docs/specs/data-formats.md` §6.

## Provider interface

```python
class LLMProvider(Protocol):
    name: str
    async def complete(self, messages: list[Message], schema: JsonSchema, *,
                       temperature: float, max_tokens: int, seed: int | None) -> ProviderResult: ...
```

- **`openai-compatible`:** `POST {baseUrl}/chat/completions` with JSON-schema structured output where the server supports it. Otherwise request JSON and validate it locally. Covers Ollama, vLLM, LM Studio and hosted endpoints.
- **Native adapters** are optional and must pass the same contract tests.
- **`ReplayProvider`:** records and replays responses keyed by prompt hash, for tests and deterministic E3/E4 re-analysis.

## Grounding pack (built in this order, total limited to `grounding.maxContextTokens`)

| Id | Content |
|---|---|
| `F1` | The finding: KB id, object key, field, evidence (before/after), severity |
| `K1` | The KB entry: message, `remediation_hint`, change summary, source quotes and URLs |
| `G1..n` | Graph neighbourhood, redacted: the affected object's YAML; directly related objects (nodes and labels involved, the mesh or BGP configuration, owning controller, Services and PDBs) |
| `R1..n` | Release-note passages: BM25 over the bundled CHANGELOG index for (current, target], with the query built from the KB entry terms and field names. Top 3 |

The example for S1: F1 is the BGPPeer finding; K1 is the master-label entry; G1 is the BGPPeer YAML, G2 the node labels (the control-plane node carries both labels), G3 the BGPConfiguration with the mesh off; R1 and R2 are the 1.24 kubeadm notes.

## Prompt contract (versioned in `prompts/remediate.v<N>.md`; frozen before E3/E4)

- **System:**
  - Use only the items provided and cite their ids for every claim.
  - If they are insufficient, answer with `insufficient_context`.
  - Never propose deleting workloads or weakening security.
  - Return JSON matching the schema.
- **User:** items in delimited blocks (`<item id="G1" kind="yaml">…</item>`). Instructions never sit inside data blocks.
- **Schema:** the Suggestion fields (data-formats §6) plus the `citations` array.

## Validation chain (in order; stop at the first failure, record every step)

1. **schema:** the response validates.
2. **evidence:** every label key, field path, object name and namespace in `patch` appears in F/K/G/R. Otherwise fail with `ungrounded_token`.
3. **kubeconform:** on the patched object (CRD schemas included).
4. **dry_run:** server-side dry-run (`dryRun=All`). In the harness this runs against the sandbox context. In-cluster it runs only when `validation.dryRun` is enabled, and then every write call carries `dryRun=All` (a unit test asserts it). Otherwise the step is `skipped`.
5. **policy:** Kyverno CLI or conftest with the configured policies.
6. **sandbox:** through the scenario harness, apply the patch, check health, re-inject the fault and check survival (`fault-scenario` skill). Runs only in the E3/E4 harness; in-cluster the step is `skipped`.

The **unsafe taxonomy** (ADR-0005) is checked separately on the patch, and unsafe suggestions are flagged even when they validate.

## Modes

- **advise:** store the suggestion and report; show it in the UI with the validation report.
- **pull-request:**
  - Map object → file. Use `pathMapping` rules first, then GitOps tracking metadata (Argo CD tracking annotations or labels; Flux `kustomize.toolkit.fluxcd.io/*` labels; confirm the exact keys for your Argo CD and Flux versions), else refuse with a clear reason.
  - Create a branch and commit the patched file. The PR body holds the summary, cited evidence, validation report and rollback.
  - Never open a PR for an invalid or unsafe suggestion.

## Redaction (`core/kubepulse/redaction`)

- Deterministic masking with stable placeholders, consistent within a pack: `IP_1`, `HOST_2`, `TOKEN_3`, plus namespaces and labels when configured.
- A reverse map is kept in memory only, to re-hydrate patches before the evidence check and PR creation.
- Tests show that no unmasked IP, hostname or token pattern appears in any prompt or PR body.

## Audit

Write one ProviderCall record per call: redacted prompt, its sha256, response, model, parameters, latency, tokens and cost. The audit is readable at `/api/v1/audit` and retained for `audit.retentionDays`.

## Experiments

| Experiment | Protocol |
|---|---|
| E3 | Findings from S1, S2, S3, S6 and S11 (`docs/specs/scenarios.md`). Grounded vs ungrounded (only F1 and the object YAML; same skeleton and schema). n ≥ 5 samples per (finding, mode) at fixed temperature, with seeds where supported. Metrics: valid rate, sandbox correctness, unsafe rate, citation precision, human grade (rubric fixed beforehand: correct, safe, minimal, explained; two raters if possible) |
| E4 | E3's protocol across models (small local via Ollama up to large hosted), with latency and cost. The hypothesis to test: grounding narrows the gap between small and large models |

## Prompt injection

Cluster objects can carry text that looks like instructions (annotations, ConfigMap keys, image names).

- They appear only inside data blocks.
- The system prompt says data blocks are untrusted.
- The validation chain decides regardless of what the text says.
- Add a test fixture with an injected annotation, and assert that the suggestion does not follow it.

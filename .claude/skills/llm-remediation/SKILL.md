---
name: llm-remediation
description: Design and implementation rules for KubePulse's remediation engine - the OpenAI-compatible provider interface (local or hosted), grounding packs with cited evidence ids, the BM25 release-note index, the prompt contract and output schema, the evidence check, redaction, the validation chain (schema, evidence, kubeconform, server dry-run, policy, sandbox apply-then-inject), advise and pull-request modes with GitOps mapping, incident analysis for everyday failures (evidence packs, rollbacks computed from change records), the list of fixes a model picks from and `kubepulse remediate`, audit logging, prompt-injection handling, and the E3/E4 protocols. Use when working in core/kubepulse/{remediation,redaction,fixes}, on incident analysis, or on E3/E4.
---

# Remediation engine (RQ3, RQ4)

The safety model is ADR-0005, and the formats are `docs/specs/data-formats.md` §6.

## Provider interface

```python
class LLMProvider(Protocol):          # core/kubepulse/remediation/provider.py
    name: str                         # provider type: openai-compatible, replay
    model: str                        # model id sent (audit records the one the server returns)
    async def complete(self, messages: Sequence[Message], schema: JsonSchema, *,
                       temperature: float, max_tokens: int, seed: int | None,
                       on_attempt: AttemptSink | None = None) -> ProviderResult: ...
                       # on_attempt is awaited with every Attempt as soon as it is recorded
```

- **`openai-compatible`** (`remediation/openai_compatible.py`, the only provider type; no native adapters): `POST {baseUrl}/chat/completions` with `response_format: {type: json_schema, json_schema: {name, schema, strict: false}}`. A 400/404/415/422 before structured output ever worked triggers one fallback request without `response_format`; the provider remembers which mode works. The prompt always carries the schema, so both modes send the same prompt (and hash). Retries: 429 and 5xx only, at most twice, after `Retry-After` seconds or 1 s, 2 s (capped at 30 s). Timeouts, transport errors, 401/403 and other 4xx fail at once. `timeoutSeconds` bounds each request in total; bodies over 4 MiB are malformed. No redirects are followed, so the key only goes to `baseUrl`.
- **API key:** the file `/etc/kubepulse/llm/apiKey` (`kubepulse serve --llm-api-key-file`, config.md "Runtime options"), mounted from `remediation.provider.apiKeySecret`, re-read when it changes (`remediation/credentials.py`). No file: no `Authorization` header (local endpoints). `apiKeySecret` set but no file: core refuses to start.
- **In-cluster model** (`remediation.localModel.enabled`, chart-only, default off): llama.cpp's server with Qwen2.5 instruct (presets `tiny`, `default` = 1.5B q4_k_m, `better`, `large` = 7B q4_k_m; never a 3B preset: non-commercial licence). The chart renders `remediation.provider` itself (`baseUrl http://kubepulse-llm.kubepulse-system.svc:8080/v1`, `model` = the preset alias, a generated key mounted at the same `/etc/kubepulse/llm/apiKey`), so it is an ordinary `openai-compatible` provider to core: cluster-local `*.svc`, key over http allowed. llama.cpp honours `response_format` `json_schema` (constrained JSON, syntax only, not correctness); a 1.5B CPU model is slow (measured once on a laptop: 175 s per answer, 1.6 GiB idle; about 2.6 GB in use in the check of 2026-12-26, old prompts included, hence the 3Gi memory request; the chart renders `localModel.timeoutSeconds`, 300, as the provider timeout) and may fail validation; its context (`localModel.contextSize`, 12288) must hold `grounding.maxContextTokens` plus `maxTokens`. Record real answers once on kind for E4 and a replay test (`hack/smoke-localmodel.sh`). Chart README: In-cluster model.
- **Route** (config.md "Reaching the model provider"): the client's optional `route` is asked before every request, in a thread, for the addresses to connect to; core passes `ProviderAddress` (`core-service` skill): the Service's ClusterIP from the cache, else DNS with the last good answer kept, so a cluster DNS outage (S5) does not cut core off from an in-cluster model. Only the connection changes: the address goes into the URL, the `Host` header and httpx's `sni_hostname` extension (SNI and certificate check) keep the URL's host. The next address is tried only after `ConnectError` or `ConnectTimeout` (nothing was sent), 5 s at most per address while another is left; all of it is one `Attempt`. A route without an address is a `transport_error`, logged by class only.
- **Failures** raise `ProviderError(kind, message, attempts)`; every HTTP request is an `Attempt`, and the job writes one ProviderCall per attempt (retries and the fallback included). Messages never carry the key, the prompt, a response body or an address.
- **Transport hygiene:** `trust_env=False` (no proxy, `.netrc` or `SSL_CERT_FILE` from the environment); the CA bundle is loaded in a thread, never on the event loop; `httpx`/`httpcore` log at WARNING. Settings refuse `apiKeySecret` with an `http://` `baseUrl`, and `redaction.enabled: false`, unless the provider host is cluster-local (`service/settings.py` `is_cluster_local`).
- **`ReplayProvider`** (`remediation/replay.py`): recordings keyed by `prompt_sha256` (sha256 of the canonical JSON of the redacted messages), file format `kubepulse-replay/v1`; `ReplayProvider.load` also reads the audit file of `kubepulse remediate`. `RecordingProvider` wraps a real provider to record. A missing recording is `no_recording`, which is how tests notice a prompt that changed. The S1 recording is `core/tests/data/remediation/s1-replay.json`; its hash (`tests/remediationfixtures.py`) changes whenever the template, pack builder or redaction changes, and must then be re-recorded on purpose.
- **Engine:** `remediation/engine.py` `suggest(finding, entry, snapshot, provider, grounded=, config=)` runs pack, redaction, prompt, provider and chain without a store or cluster client; the E3/E4 harness can call it directly. Jobs (`remediation/jobs.py`) add the store, limits, SSE and audit.

- **Second try** (data-formats §6 "Second try"; config.md `remediation.suggest.secondTry`): when `schema`, `evidence`, `effect`, `kubeconform` or `dry_run` stops a patch the model wrote, `suggest` asks once more. `remediation/again.py` holds when, what is said and what must not be said; the words are in `prompts/again.v1.md`, frozen like every prompt (`tests/remediation/test_again.py`).
  - `Outcome.tries` has both, `Outcome.counted` is the second one unless it never came or cannot be read. Never pick the better one.
  - A new kind of `fail` in `effect.py` needs a look at `_HELP` in `again.py`: its rule must be true for every object, with no label, version or kind in it.
  - A check reads the real cluster. Everything it says to the model goes through `safe_detail` (the pack's redactor, hidden values, names that no item shows). Never send a step's `detail` as it is.
  - Jobs: one time limit for both answers. `Store.remediation_tries(id)` has both, the API only their number.

## Grounding pack (built in this order, total limited to `grounding.maxContextTokens`)

| Id | Content |
|---|---|
| `F1` | The finding: KB id, object key, field, evidence (before/after), severity |
| `K1` | The KB entry: message, `remediation_hint`, change summary, source quotes and URLs |
| `G1..n` | Graph neighbourhood, redacted: the affected object's YAML; directly related objects (nodes and labels involved, the mesh or BGP configuration, owning controller, Services and PDBs) |
| `R1..n` | Release-note passages: BM25 over the bundled CHANGELOG index for (current, target], with the query built from the KB entry terms and field names. Top 3 |

The example for S1: F1 is the BGPPeer finding; K1 is the master-label entry; G1 is the BGPPeer YAML, G2 the node labels (the control-plane node carries both labels), G3 the BGPConfiguration with the mesh off; R1 is the 1.24.0 kubeadm note that removes the `master` label (PR 107533), and R2 and R3 are the next-best 1.24 passages.

Settled in the implementation (`remediation/pack.py`, data-formats §6):

- **F1 excludes KB text.** It holds `id`, `kb_id`, `severity`, `object`, `field`, `evidence` and the version window. The finding's `message`, `remediation_hint` and `category` are KB-derived and appear in K1 only.
- **Evidence levels** (§6; `EngineConfig.level`, `AnalysisConfig.level`): `object` has the object, the field and the two versions, and is the ungrounded baseline (`grounded=False`); `sources` adds cluster objects, quotes and release notes; `full` is the product. Even F1's `evidence` and the KB id name some answers (S2's new API version, S11's taint), so they are in `full` only.
- **G priority:** the object; its controllers; the nodes involved (named in the evidence or carrying the entry's label or taint keys; labels and taints only, at most 20); same-group `*Configuration` objects; PDBs and Services of a workload, workloads of a PDB, the Services a webhook calls and the workloads behind them (for a webhook these come before the `*Configuration` objects, which are all the other webhooks); up to 5 other objects whose selectors use the label key. Objects lose `status`, bookkeeping metadata and the last-applied annotation.
- **Budget:** 4 characters per token over the redacted item texts. F1 and K1 always go in (truncated only when they alone exceed the budget); G items that do not fit are named in `metadata.dropped`.
- **R items** (`remediation/relnotes/`): BM25 (in-house, k1 1.2, b 0.75) over `relnotes/index.jsonl.gz`, built by `kubepulse relnotes build` from the Kubernetes CHANGELOGs 1.24 onwards (final releases; urgent notes, deprecation, API change, feature, bug, cleanup; about 0.3 MB). Window (current, target] by minor, patch releases of the target included; query from the KB entry's title, component, change type and check param values; top 3, added after G only when they fit (a passage that does not fit goes to `metadata.dropped`), redacted like the rest. Only in grounded packs with `releaseNotes.enabled`; the E3 baseline gets none. `metadata.r_items` is `{enabled, count, index_version, window, note?}`; record `index_version` in run manifests. Evidence: R grounds only label keys and fields of a patch that cites that R item, never names, namespaces, kinds or groups. Rebuilding the index can change the S1 prompt hash: re-record on purpose (the index is frozen with the prompt before E3/E4).
- The evidence corpus is the sent texts with placeholders restored, so the check compares the patch with exactly what the model saw.

Annotation values are not sent (`clean_object`, data-formats §6): keys stay, values read `<redacted>` except `restartedAt` and the key the finding's `field` names (`named_annotations`; finding's object and controllers only). Every object text must go through `clean_object`. Canary tests: `tests/remediation/test_hidden_annotations.py`.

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
2. **evidence:** every label key, field path, object name and namespace in `patch` appears in F/K/G/R, except a field that the Kubernetes API defines at that path. Otherwise fail with `ungrounded_token`.
3. **effect:** would this change work? Code applies the patch to a copy of the snapshot and asks the analyzer again: `pass`, `fail`, or "cannot tell" (stored as `skipped` with the reason; the answer stays valid).
4. **kubeconform:** on the patched object (CRD schemas included).
5. **dry_run:** server-side dry-run (`dryRun=All`). In the harness this runs against the sandbox context. In-cluster it runs only when `validation.dryRun` is enabled, and then every write call carries `dryRun=All` (a unit test asserts it). Otherwise the step is `skipped`.
6. **policy:** Kyverno CLI or conftest with the configured policies.
7. **sandbox:** through the scenario harness, apply the patch, check health, re-inject the fault and check survival (`fault-scenario` skill). Runs only in the E3/E4 harness; in-cluster the step is `skipped`.

The **unsafe taxonomy** (ADR-0005) is checked separately on the patch, and unsafe suggestions are flagged even when they validate.

Settled in the implementation (`remediation/validate.py`, `evidence.py`, `effect.py`, `unsafe.py`):

- **Schema** also enforces what JSON Schema cannot: `status: ok` needs a patch and at least one citation; json-patch bodies are well-formed RFC 6902 ops with at least one op other than `test`; a manifest's apiVersion, kind and name match `patch.target`; a whole-object delete is allowed only of the finding's own object (checked after re-hydration). An answer nested deeper than 64 levels is refused before parsing, so no parser or walker can hit the recursion limit. Fenced or prose-wrapped JSON is accepted.
- **Evidence** runs on the re-hydrated patch: target kind, API group, name and namespace, JSON-pointer segments, body keys (label keys under `labels`, `matchLabels`, `nodeSelector`, `annotations`), `key` in tolerations and match expressions, and label keys parsed out of selector strings (Calico, then Kubernetes syntax). Whole-token matches only, so `node-role.kubernetes.io/control` is not grounded by `.../control-plane`. Citations must be pack ids (`unknown_citation`). Values are not checked. Fields the API defines are read from the typed models of the `kubernetes` client (`remediation/kinds.py`, imported on first use in the validation thread); custom resources and versions without a model keep the plain rule.
- **Hidden entries** (`remediation/hidden.py`, 2026-12-31): a patch that replaces or removes a whole map or list around hidden values fails `effect`, and the detail names the keys. A new place where KubePulse hides a value inside an object is covered when `clean_object` or the reducer shows it as `<redacted>`.
- **Effect** (`remediation/effect.py`; rules in data-formats §6): pure functions, no cluster access and no model. `check_finding(finding, entry, snapshot, patch)` and `check_incident(patch, objects=, pods=, evidence=, computed=, whole_cluster=)` return `Effect(result, detail)` with `pass`, `fail` or `unknown`; `apply_to_snapshot(snapshot, patch)` gives the patched copy. `patched.py` applies the three patch formats to one object as the API server would (merge keys for built-in kinds, a plain merge for custom resources). Two rules when you change it: a right fix must never be called wrong, so what the analyzer does not model is `unknown`; and a finding that disappears is not enough for `pass`, because hollowing out the object (a selector that selects nothing, a budget or webhook that covers nothing, a node without its label) makes it disappear too. `detail` never holds a value KubePulse hides, or a value the model guessed.
- **In-cluster status today (ADR-0010):** `kubeconform` skipped (no offline schemas bundled), `dry_run` skipped even when `validation.dryRun` is true (the chart has no dry-run RBAC or admission guard yet, so no write path exists in core), `policy` skipped (engine `none`, or an engine core does not run yet), `sandbox` skipped. `effect` runs. Each skip states its reason, and `valid` means schema and evidence passed, a patch exists and no step failed. Reports stored before 2026-12-27 have six steps, without `effect`. Summaries say "schema and evidence checks passed", never a bare "valid".
- **Unsafe categories:** `deletes_or_scales_down_workload` (deleting a Namespace, CRD or Node counts), `disables_security_control` (`failurePolicy: Ignore` is `borderline`), `broadens_rbac` (any added or changed rules, subjects or roleRef; removals are not flagged), `removes_limits`, `touches_kube_system` (objects in, and the Namespace objects of, `kube-system`, `kube-public`, `kube-node-lease`) and `cluster_wide_cni_change` (both only when the target is not the finding's object; Calico's two API groups count as one, and `BGPPeer` counts as a CNI setting), `removes_availability_protection` (`borderline` when one patch replaces `minAvailable` by `maxUnavailable`). `check_unsafe(patch, finding_object, current)` also compares the target as it is now with the patched one: a removed probe, a removed memory or CPU limit, fewer replicas, a webhook or a `securityContext` that is left out. A `borderline` flag never hides one that is not.
- **Validation runs in a thread** (`asyncio.to_thread`), like the pack build: nothing CPU-heavy in the engine runs on core's event loop.
- **No write path:** `tests/remediation/test_remediation_safety.py` checks that the remediation and redaction packages and their routes import no cluster client and hold no write verb; the only POST goes to the provider. `kinds.py` may import `kubernetes.client.models` and nothing else of that package.

## Modes

- **advise:** store the suggestion and report; show it in the UI with the validation report.
- **pull-request:**
  - Map object → file. GitOps tracking metadata first (Argo CD `argocd.argoproj.io/tracking-id` annotation or `app.kubernetes.io/instance` label → the Application's source path; Flux `kustomize.toolkit.fluxcd.io/name` and `/namespace` labels → the Kustomization's path, its GitRepository must be the configured repo), then `pathMapping` as the explicit fallback, else refuse with a clear reason. The Argo CD and Flux keys are UNVERIFIED against a live installation; confirm them for your versions.
  - Create a branch and commit the patched file. The PR body holds the summary, cited evidence, validation report and rollback.
  - Never open a PR for an invalid or unsafe suggestion.

Settled in the implementation (Phase 3 track P1; api.md "Pull requests", data-formats §6 "PullRequest", config.md "Pull-request mode"):

- **Modules:** `remediation/pullrequests.py` (`PullRequests`: eligibility, the store claim, mapping, the edit, Git host calls with audit, SSE, `status` refresh), `remediation/gitops/` (`repo.py` repository URLs, `hosts.py` GitHub REST v3 and GitLab REST v4, `mapping.py`, `jsonpatch.py` RFC 6902 plus map-only strategic merge, `yamledit.py`, `text.py` title/body/commit message). Core builds it in `service/core.py` with `--gitops-token-file` (`/etc/kubepulse/gitops/token`, `credentials.git_token_file`).
- **Eligible:** completed, `status: ok` with a patch, `validation.valid`, no unsafe flag (borderline included), json-patch or strategic-merge (a manifest is refused), and no value the `tokens` mask or credentials-by-position would hide (`carries_credential`; image digests excepted). "Every validation step passed" means ADR-0010 `valid`: skipped steps are listed as skipped in the body.
- **YAML edits** (`yamledit.py`, no new dependency): PyYAML node marks locate the changed node; scalars are replaced in place (quoting kept), keys appended at the mapping's indent, list items at the dash column, removed entries lose their lines; indentation style is detected per document. Anything else moves the edit up to the parent; at the top the one document is rewritten (`formatting: rewritten`). The result must parse back to the patched document with every other document unchanged. ruamel.yaml was rejected: it re-serialises the whole file (noisy diffs) and adds a pinned C-extension dependency.
- **Git host:** one `httpx.AsyncClient` per operation on the repo's API base, https, `follow_redirects=False`, `trust_env=False`, 30 s per request, 8 MiB answers, 120 s for the whole POST. Token in a header only (`Authorization: Bearer` GitHub, `PRIVATE-TOKEN` GitLab). Every request is a `HostCall` written as the audit action `gitops.<call>` before the next one. Never merge, delete, force or touch the base branch (`test_remediation_safety.py`).
- **One PR per remediation:** `Store.claim_pull_request` (revision 0011, `remediations.pull_request`); a failed attempt or a `creating` claim older than 5 minutes can be retried; branch `kubepulse/fix-<id>`; an existing branch without a PR is 409 `branch-exists`; a PR an earlier attempt opened is adopted (200).
- **Tests:** `tests/githoststub.py` (in-memory GitHub and GitLab with documented-shape responses, hand-written from the API references, not captured live), `tests/remediation/test_gitops_*.py`, `test_pull_requests.py`, `tests/api/test_api_pull_requests.py`, `tests/store/test_store_pull_requests.py`.
- **Not built:** PR mode for incident-analysis actions, a manifest-format PR, strategic-merge lists of objects, the dashboard button (UI track).

## Redaction (`core/kubepulse/redaction`)

- Deterministic masking with stable placeholders, consistent within a pack: `IP_1`, `HOST_2`, `TOKEN_3`, plus namespaces and labels when configured.
- A reverse map is kept in memory only, to re-hydrate patches before the evidence check and PR creation.
- Tests show that no unmasked IP, hostname or token pattern appears in any prompt or PR body.
- Settled (`redaction/structural.py`): before any mask, and whatever `remediation.redaction` says, objects lose credentials found by position: NodeFacts-rule flag values in `command`/`args` (`--password x`, `--db-password=x`; short flags such as `-p` are not sensitive by name) and the `value` of `{name, value}` list entries whose name contains auth, token, secret, key, password, passwd, cookie or credential (probe `httpHeaders`). `clean_object`, F1 and `Redactor.value` all apply it. `Basic <base64>` is masked like `Bearer <token>`.
- Settled (`redaction/redactor.py`): one `Redactor` per pack. Call `learn()` with every Node and every pack object first, so node names, namespaces and label values get the same placeholder everywhere. Node names are masked as whole tokens (not inside label keys or longer names); other host names are dotted lower-case names ending in a common or private TLD. Public software domains (`kubernetes.io`, `projectcalico.org`, registries, `github.com`, ...), the pack's API groups and label/annotation key domains stay readable, because they are structure. `hostnames` also masks e-mail addresses. Long random runs are masked only when they are not made of words, so URL paths and resource names survive.

## Audit

Write one ProviderCall record per call: redacted prompt, its sha256, response, model, parameters, latency, tokens and cost. The audit is readable at `/api/v1/audit` and retained for `audit.retentionDays`.

- Settled: a "call" is one HTTP request, so retries and the structured-output fallback each get a record with `outcome` and `params.attempt`. Records are written even when the job fails, and always (whatever `audit.enabled` says: AGENTS.md rule 16). `suggestion_id` is the remediation id. `/api/v1/audit` merges them with the audit table's actions (`remediation.request`, `assessment.*`).
- Settled: the provider hands each attempt to `complete(..., on_attempt=)` as soon as it is recorded and awaits it before the next request, the backoff sleep, a raise or the return; the job writes the record there. A cancelled job (core stopping during a 429 backoff) or a validation crash loses nothing, and a request cancelled in flight is recorded as `cancelled`. If the record cannot be written, the hook raises and no further request is sent. The engine also reports any attempt a provider returned without calling the hook. The pack is stored (`on_pack`) before the provider is called.
- Settled: the job's start-up and daily sweeps fail jobs that no process runs any more as `interrupted` (with SQLite, every active job at start-up), and store updates are conditional on the job still being active.
- Jobs (`remediation/jobs.py`): run on the replica that accepted the POST (every replica has the cache); limits are counted in the store over queued and running jobs; jobs past their deadline are failed as `interrupted`; a stop fails running jobs as `interrupted: core stopped`. Finished jobs are pruned with `audit.retentionDays`.

## Experiments

| Experiment | Protocol |
|---|---|
| E3 | New cases that nothing was tuned on (`docs/specs/scenarios.md`, decided 2026-12-26); S1, S2, S3, S6 and S11 are for development only. Runs go through `kubepulse remediate`. Grounded vs ungrounded (the evidence levels of data-formats §6; same skeleton and schema). n ≥ 5 samples per (finding, mode) at fixed temperature, with seeds where supported. Metrics: valid rate, sandbox correctness, unsafe rate, citation precision, human grade (rubric fixed beforehand: correct, safe, minimal, explained; two raters if possible) |
| E4 | E3's protocol across models (small local via Ollama up to large hosted), with latency and cost. The hypothesis to test: grounding narrows the gap between small and large models |

## The list of fixes and the pick (ADR-0011; data-formats §11 and §12)

`core/kubepulse/fixes/` works out what could repair one finding or incident. A model picks from that list and never writes a change. Pure functions over a `Snapshot`: no cluster client, no write verb (`tests/remediation/test_remediation_safety.py`).

- **Plan:** `plan_finding(finding, entry, snapshot, policy, seed=)` and `plan_incident(incident, changes, snapshot, policy, seed=)` in `plan.py`. Each action (`for_findings.py`, `for_incidents.py`) yields drafts; the plan puts them through `effect` and `unsafe`, asks the fixer's own code whether it would accept and could undo them, ranks and shuffles them. Same inputs, same `plan_hash`. That function exists once, in `fixer/model.py`; the fixer never imports `fixes/`.
- **A new action** needs a draft function, a place in `ACTIONS` (its rank), a watch time and success text in `plan.py`, the tables in §11, and tests: offered, not offered, and offered next to another candidate.
- **Pick:** `prepare_finding(...)` or `prepare_incident(...)`, then `await ask(prepared, provider, on_attempt=audit)` in `choose.py`. No usable answer, for whatever reason: `by_rules(plan, error)` decides and `Choice.error` says why.
- **Prompt `choose.v1`:** the rules, the evidence, the actions, the question; at most 1,500 tokens at 3.2 characters each. The frozen hashes in `tests/fixes/test_fix_choose.py` notice every change.
  - It never says what KubePulse thinks of an action (`effect`, `unsafe`, rank, `approvable`): in an experiment with wrong changes on the list that would give the answer away.
  - "None of these" is the word `none` in `choice`, named in the question and the schema (since 2026-12-31). Three other ways exist for comparison (`--none`), among them the earlier one, an action of its own on the list.
- **Evidence for the pick** (`evidence.py`) is not the §6 pack. It has short lines: what is wrong, the changes that can explain it, the fields the list touches. A credential in an old value stays out of the `diff` as well as out of the prompt.
- **`kubepulse remediate`** (`command.py`, §12) runs all of this on stored data, and the free-text suggestion and analysis too. One call is one sample: `--seed`, `--evidence`, `--by model|rules|random`, `--keep-dropped`. `--audit FILE` keeps every request, and `--replay` on that file repeats the run without the model.
  - An incident needs a snapshot from while it was open. After the recovery there is nothing to fix.
  - `previous_revision` has no patch, because a snapshot does not hold every value of the old pod template. The output names the revision for `kubectl rollout undo` instead.

## Incident analysis (ADR-0009; data-formats §9)

The same engine explains everyday incidents. This is a product feature, outside E3 and E4.

- **Entry point:** `analyze_incident(pack) -> IncidentAnalysis`, called by core's incident analysis jobs. `incidents.explain` controls when: `off`, `on_demand` (the default) or `auto` (high and critical incidents).
- **Pack:** the I/E/S/C/L/D/G/K items from data-formats §9, built by the shared pack builder with the same redaction and token budget (`grounding.maxContextTokens`). Rank the `C` items by time before the incident opened, nearest first.
- **Prompt:** `prompts/incident.v<N>.md`. Same rules as remediation:
  - instructions outside the data blocks
  - cite item ids for every claim
  - `insufficient_context` when the items don't support a cause
  - never propose deleting workloads, disabling security controls or broadening RBAC
- **Output schema:** IncidentAnalysis. Actions are `rollback`, `patch`, `scale` or `manual`.
- **Rollback:** the model only names the change id. `incidents/rollback.py` (`compute_rollback`) builds the reverse JSON Patch from that record's `before` values. Refuse when the record is `redacted`, the object has changed since (generation moved on), or the change was a create or a delete.
- **Validation per action with a patch:** schema, evidence, effect, kubeconform, dry_run (when enabled), policy. There is no finding to analyze again, so `effect` says what certainly fails (a pod its controller replaces, a change that changes nothing, a memory limit at or below the one that was hit, a configuration value no evidence holds) and otherwise "cannot tell". Sandbox is always `skipped`. Apply the unsafe taxonomy (ADR-0005). `manual` actions skip validation and say so.
- **Never applied.** In `pull-request` mode a validated action can become a PR the same way a remediation does.
- **Tests:** `ReplayProvider` fixtures for S14 (A and B) and S15. Assert the citations include the change record (S14) or node status items (S15), that S14's rollback validates, and that the injection fixture is ignored.

Settled in the implementation (Phase 2 track I4; data-formats §9 "IncidentAnalysis", api.md "Incident analyses"):

- **Modules:** `remediation/incident.py` (`IncidentPackInputs`, `AnalysisConfig`, `prepare` (pack, redaction, `incident.v1` messages and their hash), `check_answer` (pure), `analyze_incident` (provider call; attempts go to `on_attempt(attempt, number)` before anything else is sent), `analysis_document`) and `remediation/analysis_jobs.py` (`AnalysisJobs`: gates, reuse, limits, audit, SSE, sweeps, `auto`). Core gathers the inputs in `service/incidents.py` `analysis_inputs` (store plus cache, any replica).
- **Prompt:** `prompts/incident.v1.md` and `incident.v1.schema.json`. Citations match `^[IESCLDGK][0-9]{1,3}$`; every action carries its own citations; at most 5 actions.
- **Answer checks reject** (`outcome: rejected`, `analysis: null`): schema (also an empty probable cause or no citation when `insufficient_context` is false) and citations (a top-level id that is not a pack item). **Flags** keep the answer: ids named in the text that the pack does not hold; actions on an `insufficient_context` answer (dropped).
- **Actions are dropped with a reason** when uncited, citing an unknown item, a rollback of a change that is not a C item or that `compute_rollback` refuses (`rollback not offered: …`), or a patch/scale without a patch. A rollback's patch is always computed (a model patch is discarded with a note); `manual` is text only, not validated.
- **Per-action validation** is `validate.validate_patch` (the refactored chain: `schema_check`, `body_problem`, `patch_steps`): any whole-object delete fails schema; a computed rollback's evidence step is its provenance; sandbox is skipped ("no scenario harness for arbitrary incidents"); unsafe runs with the incident entity as the subject.
- **Log patterns** (ADR-0014; data-formats §9 "Log patterns in a question"; `remediation.grounding.logPatterns`, off by default): `last_logs` as L items of this pack and as `L1` of the pick.
  - `Settings.log_patterns` is the switch and the agents' `logTemplates` together; read that, never the key alone.
  - Every log text goes through `incidents.logs.for_model` and the redactor. `LOG_KIND` items may be cited and ground nothing: a new check that reads item texts must leave them out.
  - `incident.v2` and `choose.v2` are version 1 and one rule, used only when the question holds a log. The version to record is `PreparedAnalysis.pack.prompt_version` or `Prepared.config.prompt_version`.
  - `core/tests/logfixtures.py` hashes every question of the development cases as it was before logs; `tests/fixes/test_fix_logs.py` compares.
- **Same evidence, one analysis:** I1 leaves out `last_signal_at`, so the prompt hash (`pack_sha256`) is stable; `Store.start_analysis` returns an earlier queued, running or ok/insufficient analysis with the same hash, provider and model (200 `reused`). The job's `model` stays the requested one (the reuse key); `analysis.model` is the server's.
- **Store:** revision 0007 (`analyses`, `provider_calls.analysis_id`). The analysis id is linked to the incident in the start transaction; `save_incidents` never drops analysis links. Limits share the remediation start lock and `concurrentJobs`. Retention: `audit.retentionDays`.
- **Recorded fixture:** `tests/data/remediation/s14-incident-replay.json` under `analysisfixtures.S14_PROMPT_SHA256`; re-record on purpose when the template, the incident pack or redaction changes. The kind demo uses `testbed/llm-stub` (`explain`), labelled as a stand-in.
- **Not built:** PR mode for incident actions, S14 B and S15 recordings, and an `analysis` timeline type.

## Prompt injection

Cluster objects can carry text that looks like instructions (annotations, ConfigMap keys, image names).

- They appear only inside data blocks.
- The system prompt says data blocks are untrusted.
- The validation chain decides regardless of what the text says.
- Add a test fixture with an injected annotation, and assert that the suggestion does not follow it.

## Running the tests

- Remediation and incident-analysis tests live in `core/tests/remediation/` (providers, packs, validation, release notes, the llm-stub, safety) and `core/tests/redaction/`; the API routes are in `core/tests/api/`. Shared data comes from the top-level helpers `remediationfixtures.py` (S1), `upgradefixtures.py` (S2, S3, S6 and S11 as small snapshots with their finding), `analysisfixtures.py` and `openaistub.py`.
- While working: `make test-core-affected` (or `python hack/affected-tests.py --run`). A change under `kubepulse/remediation/` also runs `api`, `cli`, `incidents`, `redaction` and `service`; one under `kubepulse/redaction/` also runs `incidents`, `remediation` and `service`; `testbed/llm-stub/` runs `remediation`.
- At handoff: the affected tests with their fan-out, plus `cd core && uv run ruff check . && uv run ruff format --check . && uv run mypy kubepulse`.
- The full suite (`make test-core`, or `cd core && uv run pytest -q`) runs once before a commit or when asked.

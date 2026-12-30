---
name: security-privacy
description: Security and privacy rules for every KubePulse component - threat model and trust boundaries, data minimization (no Secrets, ConfigMap allowlist, env redaction, raw logs stay on node), the redaction layer, credentials mounted as files, API auth modes, least-privilege RBAC and the dry-run-only admission guard, agent host access, prompt injection, provider data handling, supply chain, KubePulse's own logs, retention, research data handling, the review checklist and the required security tests. Use when writing or reviewing any component, chart, prompt, export or experiment data path.
---

# Security and privacy

These rules sit next to AGENTS.md rules 13–17. ADR-0005 is the remediation safety model. Data reduction is specified in `docs/specs/data-formats.md` §1 under "Privacy and reduction rules".

## Threat model (keep in `docs/security/threat-model.md`; update it when a boundary changes)

| Asset | Where it lives | Main threats |
|---|---|---|
| Cluster object state | Core cache, snapshots on the PVC, store | Over-collection (Secrets, sensitive ConfigMaps); export without redaction |
| Node data (facts, log templates) | Agent, `NodeReport`, metrics store | Raw log lines leaving the node; flags carrying key paths or tokens |
| Prompts and suggestions | Provider, audit log | Leaks to a hosted provider; prompt injection through object text |
| Credentials (provider key, Git token, dashboard token, Postgres DSN) | Secrets mounted as files | Printed in logs or errors; sent to the wrong host |
| Change records and incident evidence | Store; incident analysis prompts | Config values in diffs; IPs, URLs or tokens in event messages and log templates |
| Write paths (PR creation, settings, assessments, remediation and incident-analysis jobs, fix approvals) | Core API | Unauthenticated writes; CSRF in `oidc` mode |
| The right to change workloads (only with `remediation.fix.enabled`, ADR-0011) | The fixer's ServiceAccount token | A stolen token; an approval written past the API; a bug that changes more than was approved |

**Trust boundaries:**
- cluster ↔ LLM provider
- core ↔ Git host
- browser ↔ core
- agent ↔ API server
- agent ↔ metrics store
- core ↔ fixer, only through the `RemediationFix` resource: the process that reads model output cannot write, and the process that can write reads no model output

**Adversaries considered:**
- a curious hosted provider
- a workload author who controls annotations, labels, ConfigMap keys and log text. For approved fixes the worst they can reach is a wrong pick with a persuasive reason: the change itself is computed by code, and the approver sees it first
- an in-cluster network attacker
- a dashboard user with more access than intended

**Out of scope (say so in the paper):** a compromised API server or a cluster admin.

## Data minimization

- **Never read Secrets through the API:** no RBAC rule, and informer exclusion in code as well as config. The only exception is opt-in Helm decoding, which keeps manifest identities only.
- Credentials KubePulse needs are Secrets that **the kubelet mounts as files**; core reads the file. The chart takes Secret names (`*Secret` keys in `docs/specs/config.md`).
- ConfigMap data is kept only for the allowlist; other ConfigMaps keep key names only. Literal env values become `"<redacted>"`.
- Annotation values never reach a model, except `restartedAt` and the annotation a finding is about (data-formats §6; decided 2026-12-30). The snapshot itself keeps them: the analyzer reads them.
- Argo CD Applications and Flux Kustomizations/GitRepositories are reduced on ingest to what path mapping needs (data-formats §1): inline Helm values, parameters, plugin env, patches and `postBuild.substitute` values are dropped, and `kubepulseReduced` names what went. Repository URLs lose their user info for any scheme (`https`, `ssh`, `oci`, ...), up to the **last** `@` before the path as Go's `net/url` splits it; scp-like `user@host:path` keeps only a plain user name (`snapshot/reduce.py` `strip_url_credentials`, `tests/snapshot/test_reduce_gitops.py` canaries through reduction, snapshot and pack).
- Static-pod flags in `NodeFacts`: values of flags that name key, cert or token files, or carry secrets (`--*-key-file`, `--*token*`, `--*password*`, `--oidc-*` and similar), are replaced with `"<redacted>"`. The flag **names** stay, because `flag_removed` needs them.
- Raw log lines never leave the node. Only masked templates and counts do.
- Change-journal diffs come from **reduced** objects (data-formats §8): env literals stay redacted, and non-allowlisted ConfigMaps show key names only.
- Incident evidence (event messages, container state messages, templates) passes the redaction layer before any provider call. With `incidents.explain: on_demand` (the default), nothing leaves the cluster until someone asks.
- **Exports** (`kubepulse snapshot` bundles, results shared outside the lab) pass the redaction layer, and the export manifest says which masks ran.

## Redaction layer (`core/kubepulse/redaction`)

- **Masks:** IPv4 and IPv6 (CIDRs too), hostnames and FQDNs, UUIDs, emails, JWT-like and long high-entropy tokens, cloud resource ids (for example ARNs and GCP resource paths). Optional: namespaces and label values.
- **Placeholders are deterministic within one pack or export** (`IP_1`, `HOST_2`). The reverse map stays in memory and is never logged, stored or sent.
- **Applies to:** LLM prompts, PR titles and bodies, exports, and the audit log's `prompt_redacted`.
- **Golden tests:** a corpus of realistic objects (node status, kubeadm-config, Calico resources, webhook configurations with `caBundle`, annotations holding URLs) with expected masked output. A property test asserts that no unmasked IP, email or token pattern appears in any rendered prompt.

## API and dashboard

- **`none` mode:** reads only, through port-forward. Writes are disabled. The chart **fails to render** when `dashboard.ingress.enabled` is true and `dashboard.auth.mode` is `none`.
- **`token` mode:** compare tokens in constant time, accept them only in the `Authorization` header (never in query strings), and the dashboard may keep the token in `localStorage`. Decision 2026-12-16 (the user's choice, replacing "keep them out of browser storage"). Risk: any script running on core's origin can read it. Mitigations: strict CSP (`script-src 'self'`, no inline scripts), no third-party origins, the token is a dashboard bearer token only and never a cluster credential, and the UI clears it on sign-out and on any 401. Users can opt out per browser (memory only). Never log it or put it in a URL.
- **`oidc` mode:**
  - Trust identity headers only from the proxy's source. A NetworkPolicy allows ingress to core only from the proxy, and the proxy's address range is a setting.
  - Write routes require a custom header and `SameSite=Strict` cookies on the proxy side, as CSRF protection.
- Every write goes to the `audit` table: who, what, when, request id.
- Errors use problem+json without stack traces, object specs or credential paths.

## RBAC and admission

- RBAC is enumerated per identity in the `helm-chart` skill. CI greps the rendered chart for `secrets` and for `*` in resources or verbs.
- **Dry-run-only guard.** Kubernetes RBAC cannot restrict a verb to dry-run. When `remediation.validation.dryRun` is on, the chart adds a ValidatingAdmissionPolicy and binding that reject writes from core's ServiceAccount unless they are dry-run. Its `matchConstraints` cover only the enumerated target kinds, so core's own CRD status and Lease writes still work.

  ```yaml
  # Render only when admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy is served; otherwise
  # refuse to enable in-cluster dry-run (fail the render with a clear message).
  # Verify that request.dryRun is available in CEL on the pinned versions.
  matchConditions:
    - name: from-kubepulse-core
      expression: "request.userInfo.username == 'system:serviceaccount:<release-namespace>:<core-serviceaccount>'"
  validations:
    - expression: "request.dryRun == true"
      message: "kubepulse-core may write only with dryRun=All"
  ```

- The `NodeFacts`/`NodeReport` own-node policy is in `docs/specs/crds.md`.
- **Approved fixes** (`remediation.fix.enabled`, off by default; ADR-0011, crds.md "RemediationFix"):
  - Off means that the rendered chart holds no write verb on anything but KubePulse's own resources and Leases. A chart check proves it.
  - Core gets no write access to workloads, on or off. Only `kubepulse-fixer` has it: `get` and `patch`, on four kinds, in the listed namespaces, and by `resourceNames` on listed objects. Never create, delete, Secrets, RBAC, Nodes, webhooks, policies or CRDs.
  - Two ValidatingAdmissionPolicies, `failurePolicy: Fail`: what the fixer may change in a pod template, and who may write `RemediationFix` (`spec` only core, `status` only the fixer), so nobody approves past the API and its audit log.
  - The fixer's NetworkPolicy allows the API server only. Its allow-list comes from its start-up flags, never from the resource.
  - Pod-template values never appear in `RemediationFix`, logs, errors or the audit log: `previous_revision` names ReplicaSets.

## Agent host access

- hostNetwork plus read-only hostPaths (`/var/log/pods`, `/var/lib/kubelet` config files, `/etc/kubernetes/manifests`, `/etc/cni/net.d`, `/sys/fs/cgroup`, and the otelcol `/hostfs`). Read-write only on `/var/lib/kubepulse`.
- **Never:** the CRI or Docker socket, `privileged: true`, added capabilities, exec into pods, or writes to node files outside `/var/lib/kubepulse`.
- The chart README documents each mount and why it is there.

## LLM provider and prompt injection

- The default provider is in-cluster (an Ollama URL in `docs/specs/config.md`). A hosted provider needs explicit configuration, and the settings view shows where data goes.
- Every call is redacted and audited, has timeouts, and handles 429 with backoff. Responses are untrusted input: they are parsed with the schema and never executed.
- Object text that looks like instructions is data. The prompt-injection fixture (`llm-remediation` skill) must pass.
- PR mode sends to the configured Git host only, with a token scoped to that repository.

## Supply chain

- Pin dependencies through lock files (`uv.lock`, `go.sum`, `pnpm-lock.yaml`), container base images by digest, and GitHub Actions by commit SHA. Workflows get least-privilege `permissions:`.
- **Images:** distroless or slim, non-root, `readOnlyRootFilesystem`.
- **CI per image:** an SBOM (for example syft) and a vulnerability scan (for example grype or trivy) that fails on fixable critical findings. Signing (for example cosign) is optional. Record which tools you chose in ADR-0006.
- Keep a `SECURITY.md` with a private contact route. Use a placeholder during double-blind review (`scse-paper` skill).

## KubePulse's own logs and data

- **Logs:** no object specs, prompts, responses, tokens or reverse maps at any level. Log ids and hashes instead.
- **Retention:** Events `collection.events.retentionDays`, audit `audit.retentionDays`, snapshots keep the last N, metrics `collection.bundled.victoriametrics.retention`. A daily job enforces retention and is tested.

## Research data

- `results/` is git-ignored except `results/summary/` (AGENTS.md repo map), which holds aggregates only.
- Raw runs from **real** clusters (Tier 3, or anyone else's cluster) go under `results/private/`. They never leave the machine without redaction, and no summary table names their objects.
- Anything shared outside the lab, such as an artifact bundle for the paper, goes through the redaction layer.
- Public postmortems are cited, not copied. The held-out incident study stores reconstructed minimal snapshots only, with assumptions written down.
- Provider terms: record each hosted provider's data-retention setting used during E3/E4 in the run manifest.

## Review checklist (the `reviewer` agent uses this)

- [ ] No new access to Secrets; no RBAC wildcards; new verbs justified
- [ ] New data leaving the cluster or node goes through redaction, with a golden test
- [ ] No credential or object content in logs or errors
- [ ] Write routes check auth and write to the audit table
- [ ] Containers: non-root, read-only root filesystem, no added capabilities, resource limits set
- [ ] New mounts on the agent are read-only and documented
- [ ] Prompts keep untrusted data inside data blocks; the injection fixture still passes
- [ ] Nothing can change a cluster outside the sandbox harness, except the fixer, and the fixer only what a person approved (ADR-0011)
- [ ] Dependencies pinned and justified; the lock file is updated

## Required security tests (CI)

- Rendered-RBAC test: no `secrets` and no wildcards.
- Informer exclusion test.
- Redaction golden and property tests.
- Change-journal leak test: seed a ConfigMap outside the allowlist and an env literal with canary secrets, edit both, and assert neither value appears in `changes` rows, SSE payloads or incident packs.
- Log-scrubbing test (capture logs during an API test run and grep for seeded canary secrets).
- Auth tests per mode, including "writes are disabled in `none` mode".
- Prompt-injection fixture.
- Approved fixes: with the switch off, the rendered chart has no write verb on foreign resources; with it on, the write rules equal a fixed list. On a cluster: a `RemediationFix` approved with `kubectl` is refused, and so is a pod template that gains host access or another ServiceAccount.
- Dry-run guard test on kind: a non-dry-run patch by core is rejected, and a dry-run patch passes.
- conftest or Kyverno policy over the rendered chart for securityContext rules.

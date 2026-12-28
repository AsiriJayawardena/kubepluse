---
name: helm-chart
description: Conventions for KubePulse's Helm chart - layout, components (core, UI, agent with otelcol sidecar, canary, VictoriaMetrics, kube-state-metrics), CRDs, enumerated least-privilege RBAC without Secrets, namespaces and Pod Security levels, PriorityClass, NetworkPolicies, admission policy, values schema, kind and cloud values, platform limits, upgrade and uninstall behaviour, and the lint, kubeconform and kind install checks. Use when creating or changing charts/kubepulse, CRDs, RBAC or install docs.
---

# Helm chart

Every value comes from `docs/specs/config.md`. CRDs follow `docs/specs/crds.md`.

## Layout

```
charts/kubepulse/
  Chart.yaml  values.yaml  values.schema.json  README.md
  crds/                         upgradeassessments, rolloutmonitors, nodefacts, nodereports, remediationfixes
  templates/
    _helpers.tpl
    namespaces.yaml             kubepulse-system (restricted PSA), kubepulse-agent (privileged PSA)
    core-*.yaml                 Deployment, Service, ServiceAccount, ClusterRole(+Binding), Role (Lease), PVC, ConfigMap
    agent-*.yaml                DaemonSet (agent + otelcol), ServiceAccount, ClusterRole, otelcol ConfigMap
    canary-*.yaml               DaemonSet, Service (headless, optional)
    vm-*.yaml                   VictoriaMetrics single (bundled), scrape ConfigMap
    ksm-*.yaml                  kube-state-metrics (bundled)
    localmodel.yaml  _localmodel.tpl   in-cluster llama.cpp + Qwen2.5 (remediation.localModel, default off)
    fixer.yaml  fixer-policies.yaml  _fixer.tpl   approved fixes (remediation.fix, default off)
    priorityclass.yaml  networkpolicies.yaml  admissionpolicy.yaml  ingress.yaml  NOTES.txt
  schemas/                      JSON schemas generated from our CRDs (for kubeconform)
  ci/                           kind-values.yaml, existing-prometheus-values.yaml, gke-values.yaml, eks-values.yaml
```

## RBAC (enumerated, least privilege)

| Identity | Grants |
|---|---|
| core | `get`, `list`, `watch` on an **enumerated** resource list: core and apps workloads, nodes, namespaces, services, configmaps, PDBs, webhooks, CRDs, plus adapter groups such as `crd.projectcalico.org` (enumerate kinds). Read Events. Full access to our CRDs and their status. Lease in its own namespace |
| core, optional (`remediation.validation.dryRun`) | `create`/`patch` on the enumerated kinds that suggestions target, for server-side dry-run. RBAC cannot limit a verb to dry-run, so the chart also renders an admission policy that rejects non-dry-run writes from core's ServiceAccount (`security-privacy` skill) |
| agent | `get`, `list`, `watch` nodes and canary pods (namespace `kubepulse-agent`). `get`/`create`/`update`/`patch` on `nodefacts`, `nodereports` and their status. Leases in `kubepulse-agent`. `get` on `nodes/stats` (kubeletstats). With the bundled store and `collection.storeAddress.mode: auto` only: a Role `kubepulse-agent` in `kubepulse-system`, `get` on `services` with `resourceNames: [kubepulse-vm]` (the remote-write address) |
| canary | No API access |
| fixer (only with `remediation.fix.enabled`) | The only identity that writes workloads: "Approved fixes" below. Core then also writes `remediationfixes`, never their status |

- **Every permission to write is on a fixed list** in `hack/chart_checks.py`: `WRITES` with approved fixes off, plus `WRITES_OF_CORE_FOR_FIXES` and `GRANTS_OF_THE_FIXER` with them on. A new row is a decision about the security model: change the spec or an ADR first.
- **Never** grant `secrets`, and never use a wildcard (`*`) over resources in a group that contains Secrets.
- A CI test greps rendered RBAC for `secrets` and wildcards.

## Pod security and scheduling

- **`kubepulse-system`** runs the `restricted` level: non-root, read-only root filesystem, drop ALL capabilities, seccomp `RuntimeDefault`.
- **`kubepulse-agent`** runs the `privileged` level because of hostNetwork and hostPath. The README explains why. Even so: no `privileged: true`, no added capabilities, read-only mounts except `/var/lib/kubepulse`.
- **Agent init container `store-endpoint`** (`kubepulse.storeEndpoint`: bundled store, `collection.storeAddress.mode: auto`, otelcol on). The agent image running `kubepulse-agent resolve-remote-write` with the agent's resources and no probes, **non-root** (`runAsUser`/`runAsGroup` 65532, `runAsNonRoot`, read-only root, drop ALL, no escalation). No `fsGroup` is needed: with mixed users in the pod (65532 here, 0 in `agent` and `otelcol`) the kubelet keeps the projected token at `0644`; it would be `0600` only if every container had the same `runAsUser` or an `fsGroup` were set. Don't move `agent`/`otelcol` to 65532 without re-checking that. It writes the otelcol remote-write URL by the store Service's ClusterIP into the memory emptyDir `otelcol-endpoint` (`/run/kubepulse/otelcol`, read-only in `agent` and `otelcol`), and otelcol's endpoint is `${file:/run/kubepulse/otelcol/remote-write-url}`. It always exits 0 so it never blocks the agent. `chart_checks.py store-endpoint on|off` checks both branches, including that the agent ServiceAccount has no other `services` grant (agent-protocol.md, Channels, "Remote-write address"). `hack/otelcol-validate.sh` must mount a placeholder file at that path.
- **PriorityClass** `kubepulse-agent-critical` (value from config) for the agent and canary.
- **Tolerations** for all taints on the agent and canary when `agent.tolerateControlPlane` is set.

## NetworkPolicies (`security.networkPolicies`)

- **Core and UI:** ingress from an ingress controller or port-forward only. Egress to the API server, the metrics store, the store, the provider URL and the Git host.
- **VictoriaMetrics:** ingress from agents (node CIDRs, because they use hostNetwork) and from core.
- **Canary:** ingress from other canaries and from node IPs.

Core egress: the API server (443, 6443) is a rule with no `to`; every other external port (Prometheus, provider, Git, Postgres) is one rule whose `to` has `namespaceSelector: {}` plus an any-address `ipBlock` excepting the link-local metadata ranges. An `ipBlock` alone does not match pod or node IPs on every CNI (Cilium by default), which would break in-cluster Prometheus, LLM and Postgres. `chart_checks.py netpols` enforces this.

Document that some CNIs don't enforce NetworkPolicies for hostNetwork traffic.

## In-cluster model (`remediation.localModel`, chart-only, default off)

Spec: `docs/specs/config.md` ("Chart-only values"); user text: chart README "In-cluster model".
- `templates/localmodel.yaml` renders a Deployment (1 replica, Recreate, UID 65532, read-only root), an init container `fetch-model` (same llama.cpp image; downloads the pinned URL only when the file is missing or its sha256 differs, then `sha256sum -c`, fails on a mismatch), PVC, Service `kubepulse-llm:8080`, Secret `kubepulse-llm-key` (random, kept by `lookup`) and a NetworkPolicy (ingress core:8080; egress DNS and 443).
- The pod prefers core's node (`kubepulse.preferNodeOf`, one way: core never prefers the model, or a large one could pull it away from the store), and its memory request equals its limit: the preset's `memory` in `_localmodel.tpl` (3Gi each), or `resources.memory`, which a `custom.url` must set (render guard). Only `large` has a limit above its request (5632Mi and 7Gi), and the chart refuses a limit of 5Gi or less for it: the server does not start with that. `--cache-ram 0` keeps the use bounded: llama-server's own default holds up to 8192 MiB of old prompts, and at 3Gi the server was OOM-killed at its 20th different prompt. `--load-mode none` reads the model into the server's own memory, so the measured use is the real one (`--no-mmap` does not exist in b13360). `chart_checks.py workloads` holds the list of who prefers whom (`NEIGHBOURS`) and refuses any other affinity.
- `localModel.contextSize` defaults to 12288 and `localModel.timeoutSeconds` (300) is rendered as core's `provider.timeoutSeconds`; a provider timeout other than 120 fails the render.
- Presets live in `_localmodel.tpl` (file, size, sha256, repo commit, memory, volume size, minutes to load; never in user values): `tiny`, `default`, `better`, `large` (7B; set `localModel.timeoutSeconds` to 900). **Never add a 3B preset** (Qwen Research License, non-commercial); a `custom {url, sha256, alias}` is allowed (https and sha256 enforced by the schema).
- `remediation.localModel` is removed from core's ConfigMap (core is `extra="forbid"`); `core-configmap.yaml` renders `remediation.provider` (baseUrl, model alias, apiKeySecret `kubepulse-llm-key`; `provider.address` stays the user's, `chart_checks.py provider-address`) and `kubepulse.validateLocalModel` fails on a conflicting provider or `remediation.mode: none`.
- Core's egress gets a pod-selector rule to the llm pods on 8080 (not the any-address rule). The image is pinned by digest (`images.localModel`). `chart_checks.py localmodel` asserts all of this (`off`, `on:tiny|default|better|large|custom`); `GENERATED_SECRETS` in `check_rbac` allows its Secret.
- On kind: `bash hack/smoke-localmodel.sh kind-kubepulse-default` (opt-in; not in CI; never reads Secrets).

## Approved fixes (`remediation.fix`, ADR-0011, default off)

Spec: `docs/specs/config.md` ("Approved fixes") and `docs/specs/crds.md` ("Admission policies"); user text: chart README "Approved fixes".

- **Off renders nothing of it,** and the other keys under `remediation.fix` change core's ConfigMap only. Two checks hold that on every render (`chart_checks.py write-rules off`, `same-but-config`).
- **The guards** are in `_fixer.tpl` (`kubepulse.validateFix`) and repeat what the fixer refuses at start-up (`core/kubepulse/fixer/allow.py`); `chart_checks.py fix-lists` fails when one of the two gets a group or a namespace that the other lacks. `kubepulse.fixKinds` maps kinds to plural names and scopes; add a kind with its source, never by guessing.
- **`fixer.yaml`:** core's image with `command: ["kubepulse", "fixer"]`. The flags are the only source of what it may change. No configuration, Secret, volume or DNS. A listed object becomes one rule with `resourceNames`, in a Role of its namespace, or in a ClusterRole when it has none.
- **`fixer-policies.yaml`:** `kubepulse-fixer-guard` (every write of the fixer) and `kubepulse-fix-approval` (every write of a `RemediationFix`).
  - `failurePolicy: Fail`, so an expression that errors refuses the request. The match condition of the guard runs for every write in the cluster and must not be able to error.
  - Never look at `request.dryRun`. Compare containers by name, over containers, init containers and ephemeral containers. What was there may stay.
  - A message has one line, or the API server refuses the policy.
- **kubeconform** has no ValidatingAdmissionPolicy schema for 1.23, so `render_and_validate` skips versions below 1.30 for such a render. `ci/*.yaml` files are linted without `--api-versions`, so none of them may switch the feature on.
- **On kind, after every change here:** `bash hack/smoke-fixer.sh kind-kubepulse-default` (Kubernetes 1.30+; opt-in, not in CI; uninstalls at the end). Only an API server can say that a policy compiles and what it refuses.

## Admission policy (`security.admissionPolicy`)

A ValidatingAdmissionPolicy that restricts agents to their own node's `NodeFacts`/`NodeReport` (see `crds.md`). Render it only when the cluster version supports both the policy API and the node-name claim. Otherwise skip it and add a note in NOTES.txt.

## Render guards (`fail` in templates, each with a test)

- `core.replicas > 1` with `core.storage.type: sqlite` (one writer; Postgres allows more). Default replicas is 1.
- Bundled VictoriaMetrics reachable from any address: otelcol on, host-network agents, empty `platform.nodeCidrs` and `platform.metricsAuth.enabled=false`. Auth is on by default.

- `dashboard.ingress.enabled` with `dashboard.auth.mode: none`.
- `remediation.validation.dryRun` when `admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy` is not in `.Capabilities.APIVersions`, because the dry-run-only guard can't be enforced (`security-privacy` skill).
- `remediation.mode: pull-request` without `gitops.repo` and `gitops.tokenSecret`.
- `collection.mode: existing-prometheus` without `prometheusUrl`.
- `remediation.fix.enabled` without ValidatingAdmissionPolicy v1, with auth mode `none`, with nothing listed, or with a namespace or object that must never be changed.

## Platform values

| Platform | Values |
|---|---|
| kind (`ci/kind-values.yaml`) | Small resources, SQLite, bundled metrics |
| GKE Autopilot | `agent.enabled=false`, `canary.enabled=false` (hostNetwork and hostPath are rejected) |
| GKE Standard, EKS, AKS | Defaults. EKS Fargate profiles get `agent.enabled=false` (no DaemonSets) |
| OpenShift | Needs an SCC for the agent. Document it as untested |

## Checks (CI)

```bash
helm lint charts/kubepulse
for f in charts/kubepulse/ci/*.yaml; do
  helm template t charts/kubepulse -f "$f" | kubeconform -strict -summary \
    -schema-location default -schema-location 'charts/kubepulse/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
done
make testbed-up PROFILE=default && make install CONTEXT=kind-kubepulse-default   # then wait for /readyz, all NodeReports, an assessment Completed
helm upgrade from the previous chart release (data preserved); helm uninstall (no orphans except the documented CRDs)
```

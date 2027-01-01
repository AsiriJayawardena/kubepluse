# Spec: configuration (Helm values → core config)

Helm `values.yaml` is the single user-facing configuration. The chart renders the core's part into a ConfigMap mounted at `/etc/kubepulse/config.yaml`, which core loads into a pydantic-settings model (`kubepulse.service.settings`). Secrets (API keys, Git tokens, the Postgres DSN, dashboard tokens) are referenced by Secret name and mounted as files, never inlined. `charts/kubepulse/values.schema.json` must cover every key below.

```yaml
global:
  clusterName: ""                 # display name; hashed in exports
  imageRegistry: ghcr.io/<org>
  imagePullSecrets: []

agent:
  enabled: true                   # false = API-only mode (GKE Autopilot, EKS Fargate)
  hostNetwork: true               # failure-aware reporting (ADR-0004); documented trade-off
  tolerateControlPlane: true
  priorityClass: {create: true, name: kubepulse-agent-critical, value: 1000000}
  resources: {cpu: 100m, memory: 128Mi}         # requests = limits; every resources block also accepts cpuLimit and memoryLimit (the limit when it differs from the request)
  heartbeatSeconds: 10
  reportSeconds: 60
  facts: {intervalMinutes: 10, readKubeletConfig: true, readStaticPods: true}
  probes:
    crossNode: {enabled: true, intervalSeconds: 15, timeoutMs: 2000}
    dns: {enabled: true, names: [kubernetes.default.svc.cluster.local]}
    largePayload: {enabled: true, bytes: 65536}
  logTemplates:
    enabled: false                # default off (opt-in: it reads container logs on the node); true starts log mining and mounts each path read-only
    paths: [/var/log/pods]        # host paths, mounted read-only and read under the agent's host root
    maxTemplatesPerContainer: 500
    similarityThreshold: 0.5      # Drain sim_th
    depth: 4                      # Drain parse-tree depth
    redact: [ips, hostnames, uuids, numbers, emails, tokens]   # a class left out is not masked
    maxLinesPerSecond: 1000       # per-node cap; lines over it are dropped and counted (agent-protocol.md, "Log templates (Drain)")
    maxOpenFiles: 256             # container log files tailed at once
  largeCluster:                   # agent-protocol.md, "Large-cluster mode" (sized against the upstream 5,000-node guidance)
    mode: auto                    # auto | on | off. auto: on from autoThresholdNodes nodes running a canary, off again below 90% of it; needs canary.enabled (the canary informer counts the nodes)
    autoThresholdNodes: 500       # 10-100000
    maxLeaseWritesPerSecond: 100  # 1-10000; cluster-wide heartbeat renewal budget: the heartbeat interval grows as max(heartbeatSeconds, ceil(nodes / (0.9 x this))) seconds, at most 300
    sameZonePeers: 16             # 1-256; sampled canary peers in the node's topology.kubernetes.io/zone
    crossZonePeers: 16            # 1-256; sampled canary peers outside it. Every node is probed by at least min(sameZonePeers, crossZonePeers) others
  otelcol:
    enabled: true                 # the otelcol sidecar (the data channel; agent-protocol.md); grants nodes/stats. false = the agents send no metrics. With bundled VictoriaMetrics it needs platform.metricsAuth.enabled or platform.nodeCidrs
    image: otel/opentelemetry-collector-contrib:<pinned>
    queueDir: /var/lib/kubepulse/otel-queue    # the remote-write write-ahead log (agent-protocol.md, Channels)
    queueSizeMiB: 256             # not enforced by the pinned collector: its remote-write WAL has no size cap
    resources: {cpu: 100m, memory: 256Mi, cpuLimit: 500m, memoryLimit: 512Mi}  # the 413 MB otelcol-contrib binary's pages count against the memory limit: about 440 MiB in use, 50 MiB of it the collector's own. With less room it reads its program from the disk without end (agent-protocol.md, "Lifecycle and budgets"). Its own data stays within 80% of memory. cpuLimit lets a cold start through; the pod is Burstable

canary:
  enabled: true
  image: <registry>/kubepulse-canary:<tag>
  port: 8080                      # /ok, /large, /metrics, PUT /peers
  peersTokenSecret: ""            # only for CNIs that rewrite the agent's source IP (agent-protocol.md)
  headlessService: false          # optional peer discovery before the agent's first PUT /peers
  resources: {cpu: 10m, memory: 16Mi, cpuLimit: 50m}  # cpu = request; cpuLimit lets probing bursts through (at a 10m limit the canary was throttled past its 3 s liveness timeout on kind; measured peak about 17m)

collection:
  mode: bundled                   # bundled | existing-prometheus
  prometheusUrl: ""               # PromQL base URL core queries. existing-prometheus: required. bundled: leave "" (the values schema enforces it); the chart renders http://kubepulse-vm.kubepulse-system.svc:8428 into core's config. Empty in core's config = no metrics store: series endpoints answer 501 and /readyz skips the check
  remoteWriteUrl: ""              # existing-prometheus: needed for buffered push (replay after outages); "" there = otelcol exposes a scrape endpoint (pod IP:9471), without buffering. bundled: leave "" (agents write to the bundled store)
  bundled:
    victoriametrics: {retention: 15d, storage: 20Gi, resources: {cpu: 250m, memory: 512Mi}}
    kubeStateMetrics: {enabled: true}
  events: {retentionDays: 30}     # core stores Kubernetes Events (data-formats §10); rows whose last occurrence is older are deleted daily (integer >= 1)
  storeAddress:                   # how core, and with the bundled store the agents' otelcol sidecars, reach the metrics store when cluster DNS fails ("Reaching the metrics store" below)
    mode: auto                    # auto | dns. auto: a URL that names an in-cluster Service (<name>.<namespace>.svc, optionally followed by the cluster domain) is sent to the Service's ClusterIP from core's cache, with DNS only as the fallback; with collection.mode bundled the sidecars also remote-write to the store Service's ClusterIP, looked up once per agent pod start (agent-protocol.md, "Remote-write address"). dns: always DNS, for core and the sidecars. Either way core reuses the last good DNS answer while resolution fails
    maxStaleMinutes: 30           # how long after it was obtained the last good DNS answer may be used while resolution fails (integer 1-1440)

core:
  replicas: 1                     # leader-elected; one active. More than 1 needs core.storage.type: postgres: the chart refuses to render sqlite with replicas > 1
  hostNetwork: false              # true keeps API watching alive during CNI failure (ADR-0004)
  resources: {cpu: 500m, memory: 1Gi, cpuLimit: "2"}  # cpuLimit lets detector refits and GC burst; at a 250m limit on kind a refit plus a gen-2 GC froze core for 39 s and the kubelet restarted it (2026-12-16)
  storage:
    type: sqlite                  # sqlite | postgres
    sqlite: {size: 5Gi, storageClass: ""}
    postgres: {dsnSecret: ""}
  snapshots: {intervalMinutes: 60, keep: 48, includeHelmReleases: false}
  watch:
    excludeResources: [secrets, events, leases.coordination.k8s.io, endpoints, endpointslices.discovery.k8s.io, controllerrevisions.apps]
  changes:                        # change journal (data-formats §8, ADR-0009)
    enabled: true
    retentionDays: 30
    ignoreAnnotations: [deployment.kubernetes.io/revision]
    controllerManagers: [kube-controller-manager, kube-scheduler, kubelet]   # actor = controller
  largeCluster:                   # core's large-cluster mode ("Large-cluster mode (core)" below; data-formats §1 and §5), sized against the upstream 5,000-node, 150,000-pod limits
    mode: auto                    # auto | on | off. auto: on from autoThresholdNodes Nodes in core's cache, off again below 90% of it. off = the small-cluster behaviour everywhere
    autoThresholdNodes: 500       # 10-100000; the agent's default too (agent.largeCluster), so both switch at about the same size
    sampleNodes: 128              # 16-2048; nodes per sample in step and cohort modes while the mode is on (data-formats §5, "Large-cluster mode")

incidents:                        # incident detection and analysis (data-formats §9, ADR-0009)
  enabled: true
  openAfterSeconds: 120           # a rule signal must hold this long before an incident opens
  resolveAfterMinutes: 10
  changeLookbackMinutes: 30
  explain: on_demand              # off | on_demand | auto. off: analysis requests answer 403; on_demand: only when someone asks; auto: also when a high or critical incident opens (api.md "Incident analyses"). Needs remediation.mode other than none
  retentionDays: 30               # resolved incidents (with their triggers and links) are deleted this long after resolved_at by the daily retention job (integer >= 1); open ones are kept
  maintenance:                    # planned maintenance (data-formats §9, Lifecycle "Planned maintenance")
    humanManagers: ["kubectl*", k9s, Lens, OpenLens, kubernetes-dashboard]   # field managers of human-operated tools (glob patterns, case-insensitive, whole name). Outside a watched rollout, only their cordons are planned maintenance; any other manager (autoscalers, Karpenter, draino, medik8s, kured, repair agents) fails safe to a full-severity incident
    maxAgeHours: 24               # a cordon older than this at the start of an incident's signals is not planned maintenance, and a tagged incident's lower severity lifts this long after its cordon (integer >= 1)

intelligence:
  preChange:
    enabled: true
    targetVersion: ""             # optional default for the scheduled assessment
    schedule: "0 */6 * * *"       # cron for automatic assessments; "" = off
    includeReadiness: true
    kb: {source: bundled, configMap: "", git: {url: "", ref: ""}}
  runtime:
    enabled: true
    autoDetect: true              # create RolloutMonitor when versions diverge
    modes: [step, cohort, baseline]   # always-on evaluation uses baseline; step and cohort run with a rollout context (while the leader watches a RolloutMonitor)
    windowSeconds: 60
    detectors:                    # known names below; any other name, or an unknown param, stops start-up
      - {name: rules}             # static thresholds (detector-plugin skill); takes no params
      - name: holt-winters
        params:
          seasonal_periods: 1440      # windows per season: one day at windowSeconds 60
          trend: false                # additive trend
          min_history_minutes: 120    # observed history a series needs before it is scored; less = no score, never an alarm
          history_hours: 72           # trailing history each fit uses; seasonality needs 2 full seasons of it
          refit_minutes: 60           # refit interval; between fits the model follows new data with fixed parameters
      - {name: isolation-forest, params: {contamination: 0.01}}         # scikit-learn IsolationForest: baseline and cohort modes; the other params keep their defaults (below)
      - {name: toto, modelPath: /models/toto, device: cpu, enabled: false}       # optional; offline in E2 first; toto-ts is installed by hand (below)
      - {name: chronos, modelPath: /models/chronos, device: cpu, enabled: false} # optional; offline in E2 first; needs the foundation extra and weights in modelPath
    thresholds: {investigate: 0.6, pause: 0.8}
    hysteresis: {raiseWindows: 2, clearWindows: 5}
    rollout:                      # rollout context, step and cohort modes, masking during rollouts (data-formats §5, "Rollout evaluation"); uncalibrated until E2 freezes them
      endGraceMinutes: 10         # a rollout ends this long after every node is on toVersion (with the monitor's spec.cohorts.upgradedSelector: matches it), schedulable, Ready and without an open upgrade window (integer >= 0)
      upgradeGraceSeconds: 180    # node_ready and agent_silent stay masked this long after a node's own upgrade step ends (integer >= 0)
      maxUpgradeMaskMinutes: 10   # ... and at most this long after the step began, grace included, so a node that never comes back fires again (integer >= 1)
      preWindows: 30              # reference windows before a step (step mode) or before the rollout (cohort mode) (integer >= 5)
      stepHorizonWindows: 15      # a change must begin within this many windows of a step to be blamed on it; also how long after an upgrade step a baseline detection on that node is tied to it (integer >= 2)
      cohortPostWindows: 5        # cohort mode compares the median of the latest this-many settled windows with the reference (integer >= 1)
      permutations: 1000          # cohort mode's permutation p-value: every label arrangement up to this many, else this many seeded random ones (10 to 100000)
      alpha: 0.05                 # a permutation p-value gates only when the cluster has enough nodes to reach it (0 < alpha < 1)
      weights: {step: 1.0, cohort: 1.0, baseline: 0.75}   # how much each mode's tied detections count toward the rollout's risk (each 0 to 1)
    backfill:                     # late windows: windows skipped while the metrics store was unreachable are scored once it answers again ("The evaluation loop" below; data-formats §5 "Late windows")
      maxMinutes: 30              # only skipped windows that ended at most this long ago are kept for a late score; older ones stay skipped (integer 0-1440; 0 = never score late)
      maxWindows: 30              # at most this many skipped windows are kept, the newest (integer 1-1440)
    nodeReportFallback: true      # score the probe features from each node's NodeReport while the metrics store has no sample of them ("The evaluation loop" below; data-formats §5 "NodeReport fallback"). false = a missing sample stays a missing row
    detectionRetentionDays: 14    # stored detections older than this are deleted by the daily retention job (integer >= 1); also finished rollouts (with their steps) and recommendation rows

remediation:
  mode: advise                    # none | advise | pull-request
  provider:
    type: openai-compatible       # the only type: POST {baseUrl}/chat/completions (Ollama, vLLM, LM Studio, hosted endpoints)
    baseUrl: http://ollama.kubepulse-system.svc:11434/v1
    model: local-model-name
    apiKeySecret: ""              # Secret the chart mounts as the file /etc/kubepulse/llm/apiKey ("Runtime options"); needed for hosted endpoints, optional for local ones. Refused with an http:// baseUrl unless the host is cluster-local (*.svc, *.svc.cluster.local, localhost, or a loopback, RFC 1918 or IPv6 ULA address): the key would cross the network in cleartext
    temperature: 0.2
    maxTokens: 1500
    seed: null                    # optional integer, sent as `seed` when set (servers that ignore it still answer)
    timeoutSeconds: 120           # per request; 429 and 5xx are retried at most twice
    address:                      # how core reaches a baseUrl that names an in-cluster Service when cluster DNS fails ("Reaching the model provider" below). For every such URL, not only the chart's own model server
      mode: auto                  # auto | dns, as collection.storeAddress.mode. auto: a URL that names an in-cluster Service (<name>.<namespace>.svc, optionally followed by the cluster domain) is sent to the Service's ClusterIP from core's cache, with DNS only as the fallback. dns: always DNS. Either way core reuses the last good DNS answer while resolution fails
      maxStaleMinutes: 30         # how long after it was obtained the last good DNS answer may be used while resolution fails (integer 1-1440)
  grounding:
    releaseNotes: {enabled: true, source: bundled}   # R items: top 3 passages of the bundled Kubernetes CHANGELOG index (1.24 onwards) for the releases in (current, target]; grounded packs only, never the E3 baseline; `bundled` is the only source (data-formats §6)
    maxContextTokens: 6000        # budget for the pack's item texts, at 4 characters per token
    logPatterns: false            # true: what a container logged last before it restarted, as masked patterns, goes into the questions about an incident ("Log patterns in the questions" below; ADR-0014). Needs agent.logTemplates.enabled. With a hosted model the patterns leave the cluster
  suggest:
    secondTry: "off"              # "off" | reason. reason: when a check stops a patch that the model wrote, ask it once more and say why ("The second try" below; data-formats §6). Keep the quotes: YAML reads a bare off as false
  validation:
    kubeconform: true             # in-cluster: reported as skipped until core bundles offline schemas
    dryRun: false                 # opt-in in-cluster server-side dry-run; adds create/patch RBAC on enumerated kinds plus a dry-run-only admission guard (security-privacy skill). Reported as skipped until the chart ships that RBAC and guard
    # sandbox apply-then-inject runs only in the E3/E4 harness (scenarios/remediate.sh), never in-cluster
    policy: {engine: none, policies: []}             # none | kyverno | conftest (in-cluster: reported as skipped until core runs the engine)
  gitops:                         # pull-request mode (api.md "Pull requests"); "Pull-request mode" below
    provider: github              # github | gitlab
    repo: ""                      # https://github.com/<owner>/<repo>, https://<GitLab host>/<group>/<project>, or <owner>/<repo> on github.com or gitlab.com. https only, no credentials in it
    baseBranch: main              # requests target this branch; core never pushes to it. A Git branch name: no whitespace, ~ ^ : ? * [ or backslash, no '..' (the chart's schema and core refuse it), no '//', '@{' or '.' component (core refuses those)
    tokenSecret: ""               # Secret with the key `token`, mounted at /etc/kubepulse/gitops/token ("Runtime options"); a token scoped to this one repository
    pathMapping: []               # [{match: {kind, namespace, name_regex}, path: "clusters/prod/{namespace}/{name}.yaml"}]; tried after Argo CD and Flux tracking metadata
  redaction:
    enabled: true                 # false is refused unless provider.baseUrl is cluster-local (as for apiKeySecret above): unmasked prompts never leave the cluster. Credentials by position (flag values, credential-named headers; data-formats §6) are removed either way
    mask: [ips, hostnames, tokens]                   # + uuids, emails, namespaces, labels (optional); hostnames also masks e-mail addresses
  fix:                            # changes that a person approves ("Approved fixes" below; ADR-0011)
    enabled: false                # chart value only: true installs the fixer and its permissions. Needs Kubernetes 1.30+, dashboard.auth.mode other than none, and at least one namespace or object below
    namespaces: []                # where Deployments, StatefulSets, DaemonSets and PodDisruptionBudgets may be changed; system namespaces and KubePulse's own are refused
    objects: []                   # single objects elsewhere: [{apiVersion, kind, namespace, name, resource}], for example the ConfigMap kube-system/coredns or a Calico BGPPeer. resource is the plural name in the API; needed only for a kind the chart does not know
    actions: []                   # [] = all eight (data-formats §11); a list allows only those
    model: true                   # false: never ask the model; the fixed order decides what is preselected
    maxPerHour: 4                 # changes per hour, undos not counted (1-20)
    approvalTtlMinutes: 60        # a plan nobody approved expires after this (5-1440)
    paused: false                 # the only key here that can be changed at run time; true stops new plans and approvals
  limits: {concurrentJobs: 4, perFinding: 1}       # queued or running jobs: 429 over concurrentJobs (remediation and incident-analysis jobs together), 409 over perFinding (per finding, and per incident for analyses) (api.md)

dashboard:
  enabled: true
  ingress: {enabled: false, className: "", host: "", tls: []}
  auth: {mode: none, tokenSecret: "", oidc: {allowedGroups: []}}

audit:
  enabled: true
  retentionDays: 90               # audit actions, provider calls, and finished remediation and incident-analysis jobs

security:
  networkPolicies: true           # core: default-deny ingress, egress by port; bundled VictoriaMetrics and kube-state-metrics: ingress from their clients only. The host-network agent is outside NetworkPolicy
  admissionPolicy: true           # NodeFacts/NodeReport name == node (crds.md, where supported)
```

## Chart-only values (not passed to core)

The top-level key `images` selects the container images of core, the agent, the canary and the bundled metrics stack. It is **not** part of the core configuration: the chart omits it from the ConfigMap, so core's model (`extra="forbid"`) never sees it. `canary.image`, when set, overrides `images.canary`.

```yaml
images:
  pullPolicy: IfNotPresent        # Always | IfNotPresent | Never (kind with loaded images: IfNotPresent); KubePulse images only
  core:   {name: kubepulse-core,   tag: "", digest: ""}   # tag "" = chart appVersion; digest "sha256:..." pins the image
  agent:  {name: kubepulse-agent,  tag: "", digest: ""}
  canary: {name: kubepulse-canary, tag: "", digest: ""}
  victoriametrics: docker.io/victoriametrics/victoria-metrics:<pinned>          # collection.mode bundled
  kubeStateMetrics: registry.k8s.io/kube-state-metrics/kube-state-metrics:<pinned>   # bundled, kubeStateMetrics.enabled
  localModel: ghcr.io/ggml-org/llama.cpp:server-b13360@sha256:7a29ee87450829dc927eca94657029b1a62c951acadc4587c91a786b6e7a2c5a   # remediation.localModel.enabled: llama.cpp server (CPU, MIT), also the model downloader
```

For KubePulse's images the reference is `<global.imageRegistry>/<name>:<tag>`, with `@<digest>` appended when a digest is set. The two third-party images are full references pinned by tag and digest, and are pulled `IfNotPresent` whatever `pullPolicy` says (as is `agent.otelcol.image`).

The key `remediation.localModel` switches on an in-cluster model server (llama.cpp with a Qwen2.5 instruct model). It is **chart-only**: the chart removes it from the ConfigMap, so core's model (`extra="forbid"`) never sees it. When `enabled`, the chart instead renders core's `remediation.provider` itself and mounts a generated key.

```yaml
remediation:
  localModel:
    enabled: false                # false renders nothing
    preset: default               # tiny | default | better | large (table below). There is no 3B preset (licence, below)
    custom: {url: "", sha256: "", alias: ""}   # url set = use this file instead of the preset: https only, sha256 (64 hex) required, alias defaults to custom-model
    timeoutSeconds: 300           # rendered as core's remediation.provider.timeoutSeconds while enabled (measured: one answer took 175 s on a laptop CPU). A user-set remediation.provider.timeoutSeconds other than 120 is a render error: set this instead
    contextSize: 12288            # llama-server --ctx-size (tokens, one slot). The prompt (up to grounding.maxContextTokens of evidence plus instructions) and the answer (provider.maxTokens) must fit: NOTES.txt warns when contextSize is below their sum, so lower grounding.maxContextTokens or raise this (memory grows with it). With suggest.secondTry the first answer is part of the second prompt, so NOTES.txt counts provider.maxTokens twice
    threads: 0                    # llama-server --threads; 0 = the server decides
    resources: {cpu: "1", memory: "", memoryLimit: ""}       # request 1 CPU; optional cpuLimit (none by default: a CPU quota throttles inference). memory "" = what the preset needs ("Memory" below)
    storage: {size: "", storageClass: ""}                  # PVC for the model file. size "" = what the preset needs: 5Gi, and 10Gi for large ("Volume" below)
```

- **Presets.** Pinned by Hugging Face repository commit and by SHA-256 (the registry's LFS digest, 2026-12-16; `large`: 2026-12-28). URL: `https://huggingface.co/<repo>/resolve/<commit>/<file>`. All are Apache-2.0.

  | Preset | Alias (the `model` core sends) | Repository | File | Bytes | SHA-256 | Commit |
  |---|---|---|---|---|---|---|
  | `tiny` | `qwen2.5-0.5b-instruct` | `Qwen/Qwen2.5-0.5B-Instruct-GGUF` | `qwen2.5-0.5b-instruct-q4_k_m.gguf` | 491400032 | `74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db` | `9217f5db79a29953eb74d5343926648285ec7e67` |
  | `default` | `qwen2.5-1.5b-instruct` | `Qwen/Qwen2.5-1.5B-Instruct-GGUF` | `qwen2.5-1.5b-instruct-q4_k_m.gguf` | 1117320736 | `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e` | `91cad51170dc346986eccefdc2dd33a9da36ead9` |
  | `better` | `qwen2.5-1.5b-instruct-q8_0` | `Qwen/Qwen2.5-1.5B-Instruct-GGUF` | `qwen2.5-1.5b-instruct-q8_0.gguf` | 1894532128 | `d7efb072e7724d25048a4fda0a3e10b04bdef5d06b1403a1c93bd9f1240a63c8` | `91cad51170dc346986eccefdc2dd33a9da36ead9` |
  | `large` | `qwen2.5-7b-instruct` | `bartowski/Qwen2.5-7B-Instruct-GGUF` | `Qwen2.5-7B-Instruct-Q4_K_M.gguf` | 4683074240 | `65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423` | `8911e8a47f92bac19d6f5c64a2e2095bd2f7d031` |

  `large` is a conversion by bartowski, because Qwen's own q4_k_m file of the 7B model comes in two parts (`Qwen/Qwen2.5-7B-Instruct-GGUF`) and the chart downloads one file. It needs `timeoutSeconds: 900`: answers took up to 299 s on 4 vCPUs, and a full pack takes longer.

  The 3B model (`Qwen2.5-3B-Instruct`) is under the Qwen Research License, which allows research or evaluation use only. It is never a preset. A `custom` URL may name it (the README warns about the licence).
- **Objects** (all in `kubepulse-system`, named `kubepulse-llm*`): Deployment (1 replica, Recreate, non-root UID 65532, read-only root filesystem, no capabilities), Service `kubepulse-llm:8080`, PVC `kubepulse-llm-models`, Secret `kubepulse-llm-key` (key `apiKey`, random, kept across upgrades by `lookup`) and a NetworkPolicy (ingress only from core on 8080; egress DNS and TCP 443 for the download, which NetworkPolicy cannot narrow to a host name).
- **Near core.** The pod prefers the node core runs on (a preferred pod affinity, like the one between core and the bundled store, ADR-0004), because traffic within a node survives when the routes between nodes are gone (S1). It points one way: core does not prefer the model server, because a large model could then pull core away from the metrics store. It is a preference, not a guarantee: the pod goes elsewhere when core's node lacks the memory or when its volume belongs to another node, and nothing moves a running pod after core has moved.
- **Model download.** An init container (the same llama.cpp image, which carries `curl` and `sha256sum`) downloads the pinned URL into the PVC when the file is missing or its SHA-256 differs, verifies it, and fails the pod on a mismatch (the partial file is deleted). A present, verified file is not downloaded again.
- **Memory.** Every preset has its own amount: 3Gi for `tiny`, `default` and `better`, as the pod's memory request and its limit; for `large`, a request of 5632Mi and a limit of 7Gi. `resources.memory` replaces both. `resources.memoryLimit` sets a different limit, and each of the two alone sets both. A `custom.url` needs one of them, because the chart cannot know what another model needs: without it the chart does not render. The request is never below real use on purpose: the scheduler could then place the pod where the memory is not free, and it is killed there under pressure. Measured on 2026-12-27 with these server flags (4 vCPUs, `contextSize` 12288, three new prompts of 4,000 tokens): the `default` preset used 1.44 GiB at the start and 1.51 GiB after each prompt; `large` used 5.09 GiB at the start, 5.24 GiB after each prompt and 5.43 GiB at its peak.
  - **`large` needs a limit above 5Gi.** With 5Gi the server was killed while it started (exit 137), so the chart refuses such a limit for this preset.
- **Volume.** `storage.size: ""` asks for 5Gi, and for 10Gi with `large`: its file is 4.36 GiB, and the files of earlier presets stay on the volume. An existing volume grows only when its StorageClass allows it; otherwise the upgrade fails, and the way out is to switch the model off (which deletes the volume) and on again.
- **Start.** The start-up probe gives the server 10 minutes to read its file, and 30 minutes for `large` and for a `custom.url`, whose size the chart cannot know. That is enough for a volume that reads 3.2 MB/s. The download is not part of it: the init container does that before.
- **Server flags.** `--model`, `--alias`, `--host 0.0.0.0`, `--port 8080` (always: the binary's own default is 9931), `--ctx-size`, `--parallel 1`, `--cache-ram 0`, `--load-mode none`, `--api-key-file` and, when `threads` is above 0, `--threads`. Probes use `/health`, which needs no key.
  - **`--cache-ram 0`: no old prompts in memory.** The server's own default keeps the state of old prompts in RAM: "set the maximum cache size in MiB (default: 8192, 0 for decision models, -1 - no limit, 0 - disable)" (<https://github.com/ggml-org/llama.cpp/blob/b13360/tools/server/README.md>). That is more than the whole memory limit. Measured on 2026-12-27 without the flag (the chart's image and its other flags, the `default` preset): each new prompt of 4,000 tokens added about 110 MiB (1.05 GiB after the first, 2.45 GiB after the fourteenth), and with the 3Gi limit the server was killed (OOMKilled, exit 137) while it read its 20th different prompt. The last prompt stays in the server's one slot, so a next prompt that starts the same way still reuses that part.
  - **`--load-mode none`: the model is in the server's own memory.** The default memory-maps the file ("auto: mmap, unless a device does not support it"; "none: no special loading mode", same README). Mapped pages count as page cache, so near the memory limit the kernel drops them and the server reads them from the disk again for every word. On 2026-12-27 a server with a limit just below its need read about 137 GB in 200 s without giving an answer. With `none` a limit that is too low shows at the start: the server is killed at once.
- **Wiring.** With `enabled`, core's config gets `remediation.provider.baseUrl: http://kubepulse-llm.kubepulse-system.svc:8080/v1`, `model: <alias>` and `apiKeySecret: kubepulse-llm-key` and `timeoutSeconds: <localModel.timeoutSeconds>` (core reads the mounted file; the cluster-local rule allows a key over http for `*.svc` hosts). A user-set `provider.baseUrl`, `provider.model`, `provider.apiKeySecret` or `provider.timeoutSeconds` (other than 120) that differs from the chart defaults is a render error, and so is `remediation.mode: none`. `provider.address` stays the user's: with its default, core reaches the server at its Service's ClusterIP, so a cluster DNS outage does not cut core off from its model ("Reaching the model provider"). Core's egress policy gets a rule to the `kubepulse-llm` pods on 8080 (a pod selector, narrower than the any-address rule that hosted providers use).

The top-level key `platform` holds facts about the cluster that the chart cannot discover. Also omitted from the ConfigMap.

```yaml
platform:
  nodeCidrs: []                   # node (host-network) address ranges; the kubepulse-vm NetworkPolicy admits the agents' remote write from them. [] with agent.otelcol.enabled and agent.hostNetwork: the chart refuses to render unless metricsAuth.enabled
  metricsAuth: {enabled: true}    # bundled VictoriaMetrics basic auth (-httpAuth.*) and admin auth keys, from the chart-generated Secret kubepulse-vm-auth (random, kept by lookup across upgrades). otelcol (basicauth extension) and core (--metrics-auth-dir) authenticate with it. core reads it through --metrics-auth-dir
  kubeletTls:                     # how otelcol's kubelet_stats receiver verifies the kubelet's serving certificate
    caFile: ""                    # "" = the cluster CA (ServiceAccount ca.crt); else a CA file on the node, mounted read-only (kind/kubeadm: /var/lib/kubelet/pki/kubelet.crt)
    endpointHost: hostIP          # hostIP | nodeName (a self-signed kubelet certificate names only the host name)
    insecureSkipVerify: false     # never the default
```

The top-level key `hostPaths` turns off the agent's optional single-file hostPath mounts on distributions that lack them (agent-protocol.md, "Pod layout": a missing `type: File` source blocks pod start-up). Directories and `config.yaml` follow `agent.facts.readKubeletConfig` and `agent.facts.readStaticPods`. Also omitted from the ConfigMap.

```yaml
hostPaths:
  kubeadmFlagsEnv: true           # /var/lib/kubelet/kubeadm-flags.env (kubeadm only; false on GKE, EKS, AKS)
  etcDefaultKubelet: true         # /etc/default/kubelet (Debian-family only)
```

## Runtime options (`kubepulse serve` flags, not Helm values)

Process options that are not part of the configuration file. The chart sets them in core's container arguments.

| Flag | Default | Meaning |
|---|---|---|
| `--config FILE` | `/etc/kubepulse/config.yaml` | This configuration |
| `--data-dir DIR` | `/var/lib/kubepulse-core` | The store and snapshots (the PVC) |
| `--kb DIR` | `/opt/kubepulse/kb` | The bundled KB |
| `--token-file FILE` | `/etc/kubepulse/auth/token` | Dashboard token for `dashboard.auth.mode: token`. Core refuses to start in that mode without it |
| `--llm-api-key-file FILE` | `/etc/kubepulse/llm/apiKey` | The provider API key, from the Secret named by `remediation.provider.apiKeySecret`. When that key is set, core refuses to start without the file (unless `remediation.mode` is `none`). Without the file, requests carry no `Authorization` header, which suits local endpoints. Core re-reads the file when it changes, sends the key only to `remediation.provider.baseUrl` (no redirects are followed, and the pod's environment is not used: no `HTTP(S)_PROXY`, `.netrc` or `SSL_CERT_FILE`), and never logs or returns it; `/api/v1/settings` shows only `apiKeySecret`, and `/api/v1/about` adds the file's path and whether it is mounted. The `httpx` and `httpcore` loggers are held at WARNING, so request URLs are not logged |
| `--gitops-token-file FILE` | `/etc/kubepulse/gitops/token` | The Git host token for pull-request mode, from the Secret named by `remediation.gitops.tokenSecret` (key `token`). With `remediation.mode: pull-request` in this file, core refuses to start when `repo` or `tokenSecret` is empty, `repo` is not a URL "Pull-request mode" accepts, or the file is missing (the message names neither the path nor a value). Core re-reads the file when it changes, sends the token only to the configured Git host's API over https in a header (`Authorization: Bearer` for GitHub, `PRIVATE-TOKEN` for GitLab), follows no redirects, ignores the environment's proxy and `.netrc`, and never logs, stores or returns it |
| `--metrics-auth-dir DIR` | unset | Directory with the files `username` and `password` for the metrics store (`collection.prometheusUrl`). When set, core sends `Authorization: Basic ...` on every PromQL request (series queries, the availability check and the `/readyz` ping) to that URL only, follows no redirects and no environment proxy, re-reads the files when either changes (a re-read that fails keeps the last pair and logs the failure once, by class), and never logs or returns them. Core refuses to start when the flag is set and a file is missing, unreadable or empty, or the username contains `:`; the message names neither the path nor a value. A 401 or 403 from the store is a `metrics-store-error` (502) for the series endpoints and `ok: false` in `/readyz`. Unset = no credentials (the default). It works with any store that takes basic auth; the chart passes it only with `platform.metricsAuth.enabled`, mounting the Secret `kubepulse-vm-auth` there |
| `--namespace NS` | `$POD_NAMESPACE` | Core's namespace, for the leader Lease |

## Reaching the model provider (`remediation.provider.address`)

Core reaches a model server inside the cluster the way it reaches the metrics store ("Reaching the metrics store" below), and through the same resolver (`service/address.py`): the failures people need an explanation for include the ones that break cluster DNS (S5) or the routes between nodes (S1). It holds for every `baseUrl` that names an in-cluster Service, not only for the chart's own model server (`remediation.localModel`).

- **Same rules, same limits.** `mode` and `maxStaleMinutes` mean what they mean under `collection.storeAddress`. With `auto`, a Service in core's cache with a ClusterIP that serves the URL's port over TCP is reached at `<ClusterIP>:<port>`. A headless or `ExternalName` Service, one the cache does not hold, a port the Service does not serve, any other host (a hosted endpoint), and `mode: dns` go through DNS: core resolves the host itself, keeps the last good answer, and uses it for up to `maxStaleMinutes` while resolution fails. An address in the URL is used as it is.
- **Only the TCP address changes.** The `Host` header, the TLS server name (SNI) and the certificate check stay the URL's host, and the API key goes with the same requests as before. NetworkPolicy does not change either.
- **For each request**, a retry included, core asks for the addresses again and tries them in order until one accepts the connection. An address that does not answer costs at most 5 s while another one is left to try. Together they are one audited attempt, and `timeoutSeconds` bounds all of it, the name lookup included.
- **What it cannot do.** Core sends the provider no pings, so the last good DNS answer is as old as the last request to it: it helps a hosted endpoint only when core used that endpoint within `maxStaleMinutes`. A Service with a ClusterIP does not depend on it. With the routes between nodes gone, an address is not enough either: the model server's pod must run on core's node (`remediation.localModel`, "Near core").
- **Reported** as `kubepulse_core_provider_address{mode}` (api.md, "Series catalogue"). No address is logged, audited or served, and no error names one.

## The second try (`remediation.suggest.secondTry`)

"Suggest a fix" lets the model write a patch, and code checks it. With `reason`, core asks the same model once more when a check stops the patch, with its first answer and what the check found (data-formats §6, "Second try"). The second answer counts, whether it is better or worse. `"off"` keeps it at one request. The setting is for suggestions only: the pick of a fix (`remediation.fix`) and "Explain with AI" ask once.

- **Why it is off.** A development check with the in-cluster 7B model (2026-12-30, 6 old upgrade problems, 24 questions) repaired none of 12 wrong patches to problems with a right fix, 4 of them with the reason and 8 without. A larger model may do better; nobody has measured one yet.
- **What is sent.** The second request holds the first one again, plus the answer and a few sentences, and goes through the same redaction and audit. For a hosted provider it costs about as much again.
- **Time.** One job covers both answers, and its limit does not change: `provider.timeoutSeconds` times 4, plus 120 s (600 s with the default 120 s; 1,320 s with the in-cluster model's 300 s; 3,720 s with 900 s, as advised for the preset `large`). The second question is sent only while at least `timeoutSeconds` of that is left, so that a full answer still fits, and it is cut off at the limit. Only a provider that first made core wait and retry (429, 5xx) uses that much. When the time does not allow a second try, or it brings no answer, the first answer stays.
- **On CPUs** one answer takes about 1 to 3 minutes, and up to 5 with the preset `large`. A suggestion with a second try therefore takes about twice as long. For that time the job counts toward `limits.concurrentJobs`, and the in-cluster server, which answers one question at a time, keeps other questions waiting. Choose `off` when that matters more than a better patch.
- **Context.** The second prompt holds the first answer, so the model's context has to hold `grounding.maxContextTokens`, the instructions and `provider.maxTokens` twice. A server that refuses a prompt as too long costs the second try, not the suggestion.
- **Self-metric:** `kubepulse_core_remediation_second_tries_total{result}` (`valid`, `invalid`, `insufficient_context`, `no_answer`, `no_time`).

## Log patterns in the questions (`remediation.grounding.logPatterns`)

When an application crashes, the reason is often only in its log. With this switch, "Explain with AI" and the pick of a fix (`remediation.fix`) tell the model what a container of the incident logged last before it restarted: at most three masked patterns each, for example `password authentication failed for user <*>` (data-formats §9, "Log patterns in a question"; ADR-0014). Suggestions for findings never have them.

- **Off by default.** Masking is not perfect: the name of a customer that looks like an ordinary word stays readable. With a hosted model the patterns leave the cluster, and the operator has to choose that. Nobody has measured yet whether they help.
- **It needs `agent.logTemplates.enabled`** (and `agent.enabled`), because the agent reads the logs. Without it the switch has no effect: no pattern is sent, not even one that an incident kept from before. The chart's notes and core's log warn about it, and nothing is refused. The combination is safe, and somebody who has to stop the reading of logs in a hurry should not have to find a second switch first.
- **Chart only.** It cannot be changed at run time ("Runtime overrides" below), because it decides what leaves the cluster.
- **What does not change:** the possible fixes, their order, what may be approved, and every check. No rule and no check reads the text.
- **Cost:** a pick gets at most about 240 tokens longer, the rule about the patterns included, which is about 10 s on 4 CPUs (data-formats §11). In an analysis the patterns get at most a tenth of `maxContextTokens`. The limits stay what they are, so other evidence gives way when space is short.

## Pull-request mode (`remediation.gitops`)

`remediation.mode: pull-request` lets people turn an eligible suggestion into a pull request (GitHub) or merge request (GitLab) in one repository (api.md, "Pull requests"). It never applies anything to the cluster and never merges.

- **`repo`:** `https://github.com/<owner>/<repo>` (GitHub; another host is GitHub Enterprise Server, whose API is `https://<host>/api/v3`), `https://<host>/<group>[/<subgroup>...]/<project>` (GitLab; API `https://<host>/api/v4`), or the short form `<owner>/<repo>` for github.com (API `https://api.github.com`) or gitlab.com, by `provider`. A trailing `.git` is ignored. Anything else (http, user-info, a query or fragment, too few path segments, a `.` or `..` segment; GitHub takes exactly two), or a `baseBranch` core cannot use, is refused at start-up in pull-request mode, and at request time (422 `gitops-not-configured`) when the mode came from a runtime override.
- **The token** (`tokenSecret`, key `token`): give it the least the job needs, on this repository only. GitHub: a fine-grained token with Contents and Pull requests read and write (UNVERIFIED in this change: permission names from GitHub's documentation, not re-checked against a live host). GitLab: a project access token with the `api` scope (creating a merge request through the API needs it) and the Developer role. Rotation: update the Secret; core re-reads the mounted file.
- **`pathMapping`:** a list of `{match: {kind, namespace, name_regex}, path}` rules, tried in order after Argo CD and Flux tracking metadata; the first rule that matches is used. `kind` matches exactly; `namespace` matches exactly, and `""` matches cluster-scoped objects only; `name_regex` is a Python regular expression searched in the name (anchor it with `^...$` for a whole-name match). An absent or null `match` field matches anything. `path` is relative to the repository root and may use `{kind}`, `{namespace}`, `{name}` and `{group}`; a path ending in `/` is a directory that is searched (api.md, "Mapping"). A path that is absolute, contains `..` or a backslash, or a `name_regex` that does not compile, is skipped with a note.
- **Cluster access:** to follow Argo CD and Flux tracking metadata, core's cache must hold Argo CD `applications` (`argoproj.io`), Flux `kustomizations` (`kustomize.toolkit.fluxcd.io`) and `gitrepositories` (`source.toolkit.fluxcd.io`). The chart grants get, list and watch on them only when it renders `remediation.mode: pull-request`. Core reduces these objects on ingest, before they reach its cache (data-formats §1, "GitOps objects"): inline Helm values, parameters, plugin env, patches and `postBuild.substitute` values are dropped (`kubepulseReduced` names what went), and user info is stripped from repository URLs of any scheme, so none of them reaches snapshots, change-journal diffs, API answers or a grounding pack. Without that access, only `pathMapping` maps objects.
- **Network:** NetworkPolicy matches addresses and ports, never host names. A Git host on port 443 (an https `repo` without a port, or the short form) needs no rule of its own: core's policy already allows TCP 443 and 6443 to every address, with no exception, for the API server, whose address the chart cannot know (cloud metadata services listen on port 80). A `repo` URL with another port (`https://git.example.com:8443/...`) adds that port to core's egress rule for external endpoints, which admits every pod and every address except the link-local ranges (`169.254.0.0/16`, `fe80::/10`, `fd00:ec2::254`). Narrow either to the Git host with an egress proxy or a CNI-specific policy (chart README).

## Approved fixes (`remediation.fix`)

With `remediation.fix.enabled`, KubePulse can carry out a fix after a person approved that exact change (ADR-0011; formats in data-formats §11, the fixer's rules in crds.md "RemediationFix", endpoints in api.md "Fixes"). It is off by default, and off means that the chart renders nothing that can write to a workload.

The keys are in the main example above.

- **What the switch adds:** the Deployment `kubepulse-fixer` with its own ServiceAccount, a Role in each listed namespace, rules by name for the listed objects, two admission policies, and a NetworkPolicy that lets the fixer reach the API server only. Core gains nothing but write access to `RemediationFix`, KubePulse's own resource.
- **The chart refuses to render it** without ValidatingAdmissionPolicy v1 (Kubernetes 1.30 or newer); with `dashboard.auth.mode: none`, because nobody could approve; with neither a namespace nor an object listed; with `kube-system`, `kube-public`, `kube-node-lease` or one of KubePulse's own namespaces under `namespaces`; and with a Secret, RBAC object, Node, webhook configuration, admission policy, CustomResourceDefinition, APIService (it can send a whole API group to another server), KubePulse resource or anything in KubePulse's own namespaces under `objects`. The fixer checks the same list at start-up. The chart alone also refuses an object whose plural name it does not know (add `resource`), and one whose `resource` or `namespace` does not fit its kind.
- **`objects`** names single objects outside the listed namespaces, system objects included: for example the ConfigMap `kube-system/coredns`, or a Calico `BGPPeer`. A fix for an object nobody listed is shown as advice and cannot be approved.
- **What the permission means.** Changing a pod template is as strong as running code as that workload. List only namespaces where you would give a person that right.
- **Pausing** (`remediation.fix.paused`, a `live` runtime override, also a switch in the dashboard) stops new plans and approvals at once and withdraws waiting ones. A fix that is being watched finishes, undo included. Pausing can never turn on what the chart left off.
- **Turning it off safely:** pause first, wait until no fix is `verifying` or `undoing`, then set `enabled: false`. Without the fixer nothing can undo a change; core then shows `undo_failed` with the command to run by hand. Fixes can still be read and acknowledged while the switch is off.
- There is no key that approves automatically. An unknown key under `remediation.fix` stops the chart and core.

**Flags of `kubepulse fixer`.** The chart writes them from the values above. They are the only source of what the fixer may change: no resource, setting or answer from the cluster adds to them. It runs in a pod only, with its ServiceAccount, and exits with code 2 and the reason when it refuses to start.

| Flag | Default | Meaning |
|---|---|---|
| `--allow-namespace NS` | none | From `namespaces`; repeatable |
| `--allow-object APIVERSION/KIND/NAMESPACE/NAME` | none | From `objects`; repeatable. `v1/ConfigMap/kube-system/coredns`; the namespace stays empty for a cluster-scoped object: `crd.projectcalico.org/v1/BGPPeer//my-peer`. At least one namespace or object is needed |
| `--max-per-hour N` | 4 | From `maxPerHour` (1 to 20) |
| `--namespace NS` | `$POD_NAMESPACE` | KubePulse's own namespace, with the `RemediationFix` objects and the Lease `kubepulse-fixer`. The fixer refuses to start without it |
| `--port N` | 8081 | `/healthz`, `/readyz` and `/metrics` |
| `--log-level LEVEL` | `info` | |

On SIGTERM it ends the step in hand, which can take 50 s, and gives the Lease back, so its pod needs `terminationGracePeriodSeconds: 60`.

## Runtime detectors (`intelligence.runtime.detectors`)

`kubepulse.runtime.registry` builds the detectors from this list at start-up.
- **Names:** `rules`, `holt-winters` and `isolation-forest` always run when enabled. `chronos` and `toto` are optional: when their libraries or the weight files under `modelPath` are missing, core logs once that the detector is unavailable (with the reason, never a path) and skips it; it never fails start-up. A model that fails to load later is reported the same way by the detector, which then scores nothing. Entries with `enabled: false` are skipped silently, and their params are not checked. Any other name, a duplicate name, an unknown param, a param of the wrong type or out of range, or a `modelPath`/`device` on `rules`, `holt-winters` or `isolation-forest`, stops start-up.
- **`rules`:** no params. Its thresholds are fixed, documented in the detector-plugin skill, and double as E2's static-alert baseline.
- **`holt-winters`** (statsmodels `ExponentialSmoothing`, baseline mode, one model per entity and feature for the features marked `baseline` in `features.yaml`):
  - `seasonal_periods` (integer ≥ 2): additive seasonality, used only once a series has 2 full seasons of observed history. The value counts windows, so change it together with `windowSeconds`.
  - `trend` (boolean): an additive trend term. Off by default.
  - `min_history_minutes` (integer ≥ 1): below this much observed history a series has no model and no score.
  - `history_hours` (integer ≥ 1, and at least `min_history_minutes`): the trailing history each fit uses. Keep it at least 2 seasons long (48 hours at the defaults) so seasonality can start; core logs a warning when it is shorter. Fits leave out drain windows, the windows that detections at or above `investigate` named, and the newest window (detector-plugin skill, "Clean-history fits").
  - `refit_minutes` (integer ≥ 1): how often the leader refits. Between fits, scoring updates each model's state with new data, without re-estimating its parameters.
  - **Fit step** (derived, not a key): fits run on a grid that may be coarser than `windowSeconds`, so a large cluster's 72-hour history stays within a fixed point budget (data-formats §5, "Fit history"). It is `windowSeconds` up to 28 nodes at the defaults. With a coarser step F, `min_history_minutes` and seasonality are counted on the F grid, and the fitted model is converted for scoring every `windowSeconds` (W): `α_W = 1 − (1 − α_F)^(W/F)` and the same for `β`, the trend per window scaled by W/F, the seasonal states interpolated linearly (and periodically) from the F phases to the W phases with `γ` unchanged (each phase is still updated once per season), and σ kept (at least the W-step residual spread for noise-like series, so the score is conservative).
  - Model metadata (fit window, fit step, points, parameters at the fit step, seed, statsmodels version) is written to `<--data-dir>/models/holt-winters/<global.clusterName or "default">/metadata.json`. The models themselves are refit from the metrics store at start-up.

- **`isolation-forest`** (scikit-learn `IsolationForest`; baseline mode always, cohort mode during a rollout; detector-plugin skill, "isolation-forest as built"). Each node's `baseline` features form one vector per window, standardised against the node's own clean history; one forest is pooled over the nodes for the full vector and one for the vector without the churn features (drain masking drops those). Params:
  - `contamination` (number, above 0 and at most 0.5; default 0.01): the share of clean-history vectors whose isolation score starts to count. Risk is 0 at that quantile of the training scores and `investigate` (0.6) above the most isolated clean vector, both for two windows in a row (data-formats §5, "Risk mapping").
  - `n_estimators` (integer 10 to 1000; default 100) and `max_samples` (integer 16 to 65536; default 256, at most the training vectors): trees and vectors per tree.
  - `deadzone_sigmas` (number 0 to 10; default 2): deviations within this many scales of a node's own median (the scale is at least half the feature's `noise_floor`) count as zero.
  - `min_history_minutes` (integer ≥ 1; default 120), `history_hours` (integer ≥ 1, at least `min_history_minutes`; default 72) and `refit_minutes` (integer ≥ 1; default 60): as for `holt-winters`. A node with less history is not scored. It accepts every fit step up to 15 minutes, so with `holt-winters` enabled the fit step is the one `holt-winters` allows.
  - Model metadata (forests, thresholds, per-node baselines, seed, fit runs, scikit-learn version) goes to `<--data-dir>/models/isolation-forest/<cluster>/metadata.json`; the forests are refit from the metrics store at start-up.
- **`chronos` and `toto`** (foundation-model forecasters, baseline mode, zero-shot: nothing is fitted). Optional and offline first (ADR-0006): run them on stored frames with `kubepulse replay` before enabling them in a cluster, and enable them only with their cost measured (detector-plugin skill, "Cost as measured"). CPU inference is the default.
  - **Libraries.** `chronos`: the `foundation` extra (`cd core && uv sync --extra foundation`: `chronos-forecasting` and a CPU-only torch). The default install and image do not include it. `toto`: `toto-ts` cannot be installed beside core's pinned numpy, pandas and scikit-learn (`docs/research/foundation-forecasters.md`), so it is unavailable until it relaxes its pins.
  - **`modelPath`** (absolute directory, required): holds `config.json` and `model.safetensors`. Fetch a pinned revision with its sha256 checked: `cd core && uv run kubepulse models fetch chronos-bolt-small --dest DIR` (`kubepulse models list` names the pins: `chronos-bolt-tiny`, `chronos-bolt-small`, `toto-open-base-1.0`). Nothing is downloaded at start-up; the chart mounts the directory.
  - **`device`**: `cpu` (default) or `cuda`.
  - Params: `context_windows` (integer 16 to 4096; default 512): the windows before the two scored ones that form each forecast's context (the engine's lookback grows to cover it). `min_history_minutes` (integer ≥ 1; default 120): observed context a series needs to be scored. `threads` (integer 1 to 64; default 1): torch threads; with 1, the detector's CPU time is its calling thread's. `num_samples` (`toto` only; integer 8 to 1024; default 64): samples drawn for the quantiles.
  - Metadata (model repo and revision from the pin file, params, seed) goes to `<--data-dir>/models/<chronos|toto>/<cluster>/metadata.json` once the model loads.

**Step and cohort modes** are not configured under `detectors`. Each enabled mode always runs its reference method, `mean-shift` for `step` and `did` for `cohort` (data-formats §5, "Rollout evaluation"), with the parameters under `intelligence.runtime.rollout`, and only when a rollout context is evaluated. Listing either name under `detectors` is an unknown detector and stops start-up. Remove a mode from `modes` to turn its method off. A configured detector that supports a mode also scores it with a context: `isolation-forest` scores `cohort` beside `did`.

**The evaluation loop** (`service/detections.py`): the leader runs it every `windowSeconds` when `intelligence.runtime.enabled` is true, `baseline` is in `modes` and `collection.prometheusUrl` is set. Extraction, fits and scoring run on one dedicated worker thread, so a fit of several seconds never stalls the API. A refit checks a stop flag between queries and between series, so shutdown and leadership loss abandon it at once; the previous models stay and the refit is still due. Fits leave out the points that detections at or above `investigate` named (detector-plugin skill, "Clean-history fits"); when a leader term starts, core rebuilds that list from the stored detections of the last `history_hours`, so a restart or a new leader never fits on anomalies flagged before. Core builds the detectors at start-up and refuses to start on a `DetectorConfigError`, with its message. Detections are stored (`detectionRetentionDays`, pruned daily) and published as SSE `detection.created` (api.md, "Runtime detections").

**Late windows** (`backfill`; data-formats §5 "Late windows"). A window skipped because the metrics store did not answer (`skipped_metrics_store`) is kept, with the rollout context it had then, when it ended at most `maxMinutes` ago; at most `maxWindows` are kept (the newest). The agents' collectors queue their samples on disk while the store is unreachable and send them when it is back (agent-protocol.md, "Channels"), so a skipped window usually has its data a few minutes later.
- At each window, before the current one is scored, the kept windows are scored oldest first, each as of its own end, on the same worker thread and through the same calls: refit when due, score, and with a rollout context the recommendation, so hysteresis and the fitted models move in window order exactly as if the windows had been scored on time. Then the current window is scored.
- A kept window that still finds the store unreachable ends the replay: it and the later ones stay kept, and the current window is skipped and kept too. A kept window that fails for any other reason is dropped and counted. Kept windows older than `maxMinutes` are dropped when the next window starts.
- Detections of a late window keep the window's `ts` and are stored with `late: true` and `evaluated_at` (the time core scored it), so the dashboard and E2 can tell them apart; incidents start their signals at the window's `ts` (data-formats §9, "Signals"). A late rollout window stores its recommendation row at the window's time; `recommendation.changed` is sent once, for the net change, by the current window.
- A leader term starts with nothing kept: windows another leader skipped are not scored again. `maxMinutes: 0` keeps nothing.
- Provider-backed features (`agent_silent`, `drain_state`) are sampled at every window, also when the store fails it, so a late window has them (data-formats §5).

**NodeReport fallback** (`nodeReportFallback`; data-formats §5 "NodeReport fallback"). When the agents' sidecars remote-write the probe ratios to the store by its DNS name, a cluster DNS outage stops fresh probe samples while the store still answers core (S5, kind, 2026-12-23: the `rules` detection on `probe_dns_success` stopped after 3 windows of an 11-minute outage). With the bundled store and `collection.storeAddress.mode: auto` they write to its ClusterIP instead ("Reaching the metrics store" below), so a DNS outage alone no longer stops them. The fallback still covers `collection.storeAddress.mode: dns`, a pod that started with the DNS URL (its lookup failed), an existing Prometheus reached by name, a store that is slow or refusing writes, and sidecars that are down. The agents keep writing their `NodeReport` through the API server, which they reach by address. With the switch on (the default), when a node's `probe_dns_success`, `probe_large_payload_success` or `probe_cross_node_success` has no sample from the store for a scored window, core fills it from the node's recent reports: the time-weighted mean of their ratios over the window, each report counting for at most `agent.reportSeconds + 2 × agent.heartbeatSeconds` after its `reportedAt`, and only when they cover at least half the window. A value the store has always wins. Filled values are scored but never fitted, marked on the detections they produce (`source: "nodereport"` and a sentence in the explanation), counted in `kubepulse_core_feature_fallback_total{feature,source}` and shown in `/readyz` `checks.detectors.fallback` (api.md, "Runtime detections"). Core reads `agent.reportSeconds` and `agent.heartbeatSeconds` from this file, which the chart renders from the same values as the agents' environment. Large-cluster mode lengthens the agents' effective intervals, so a quiet stretch of reports can cover less than half a window and fill nothing (fail safe: a missing row, as without the fallback). Experiments that compare detectors on store data only (E2 replays) should record this switch in the run manifest, because a replayed frame has no filled values.

**Reaching the metrics store** (`collection.storeAddress`; `service/storeaddress.py`). Core must keep scoring while the pod network's DNS fails (ADR-0004: KubePulse keeps reporting when the pod network fails). Scenario S5 (a CoreDNS misconfiguration, kind, 2026-12-22) showed why: every node's DNS probe failed with NXDOMAIN, and core, which looked up `kubepulse-vm.kubepulse-system.svc` for each query, skipped 51 of 58 windows of the outage.
- **`auto`, an in-cluster Service URL.** When the URL's host is `<name>.<namespace>.svc`, or that followed by a cluster domain (`.svc.cluster.local`, or any other domain), core looks the Service up in its cache (Services are watched unless `core.watch.excludeResources` lists `services`). A Service with a ClusterIP that serves the URL's port over TCP (the explicit port, else 80 for http and 443 for https) is reached at `<ClusterIP>:<port>`. A headless Service (`clusterIP: None`; core never collects EndpointSlices, data-formats §1, so its pod addresses are not in the cache), an `ExternalName` Service, a Service the cache does not hold (not synced yet, or another cluster's), or a port the Service does not serve: DNS. The bundled store's Service `kubepulse-vm` has a ClusterIP.
- **DNS** (any other host, `mode: dns`, or the fallback above). Core resolves the host itself and connects to the answers in order. It keeps the last good answer. When resolution fails, it uses that answer while it is at most `maxStaleMinutes` old, and meanwhile asks DNS again at most every 30 s, so a failing resolver is not asked by every query. Without an answer that fresh the request fails as unavailable (503 for the series endpoints; a skipped window for the evaluation loop, scored later as a late window).
- **An address in the URL** (`http://10.96.0.10:8428`) is used as it is.
- **Only the TCP address changes.** The request keeps its URL: the `Host` header carries the URL's host and port, TLS sends that host name as SNI and verifies the certificate against it (never against the address), and the `--metrics-auth-dir` credentials go with the same requests as before. NetworkPolicy does not change either: the Service's DNS name resolves to the same ClusterIP.
- **Reported** in `/readyz` `checks.metrics_store.address` and as `kubepulse_core_metrics_store_address{mode}` (api.md, "Series catalogue"). No address is logged or served.
- **The agents' remote write** (`collection.mode: bundled` with `mode: auto`, and `agent.otelcol.enabled`). The sidecars had the same exposure: in S5 (kind, 2026-12-23) they failed with `no such host` once their connections closed and queued for the whole outage, so kubelet stats and the agents' own series stalled. With these settings the agent pod's init container `store-endpoint` (non-root, UID 65532) reads the Service `kubepulse-vm` through the API server once per pod start and writes the remote-write URL with the host replaced by its ClusterIP, applying the rule above: a plain-`http` URL whose host names that Service (`<service>.<namespace>.svc[.<domain>]`), and a ClusterIP that serves the URL's port over TCP. An `https` URL, a host naming anything else, a Service without a usable ClusterIP or port, a final API error (not found, 403, 401, other 4xx), or transient errors (timeouts, network errors, 429, 5xx, retried with backoff) lasting the whole 10 s keep the DNS URL. otelcol reads that file as its endpoint. Unlike core's queries, the URL itself changes, so the `Host` header carries the address; the bundled store is plain HTTP and ignores it. The chart adds a Role in `kubepulse-system` with `get` on that one Service. A Service deleted and created again keeps the old address in the file until the agent pods restart; `kubepulse_agent_remote_write_address_stale` says so (agent-protocol.md, "Remote-write address", which also lists `kubepulse_agent_remote_write_address{mode}`). With `mode: dns` or `collection.mode: existing-prometheus` the sidecars keep the DNS URL and the chart renders none of this.

**Rollout tracking** (`service/rollouts.py`; crds.md "RolloutMonitor"): the same leader loop, on the same worker thread, also builds the rollout context every window when `intelligence.runtime.enabled` is true, whether or not a metrics store is set. While it watches a rollout, the window is scored with the context (step and cohort modes, when enabled, need only the metrics store, not `baseline` in `modes`) and a recommendation is made; without a metrics store the rollout is still tracked (phase, kind, steps, cohorts) but has no recommendation. `autoDetect: false` leaves only the monitors people create.

## Large-cluster mode (core) (`core.largeCluster`)

Core is sized against the upstream limits: "Kubernetes v1.38 supports clusters with up to 5,000 nodes. More specifically, Kubernetes is designed to accommodate configurations that meet all of the following criteria: No more than 110 pods per node; No more than 5,000 nodes; No more than 150,000 total pods; No more than 300,000 total containers" (https://kubernetes.io/docs/setup/best-practices/cluster-large/, retrieved 2026-12-23; the page renders the criteria as a list). The agent has its own mode (`agent.largeCluster`, agent-protocol.md "Large-cluster mode"); this one changes core only.

- **Switch.** `off` keeps the small-cluster behaviour everywhere: the same cache, snapshots, queries and detections as before the mode existed. `on` turns it on from the start. `auto` (the default) counts the Nodes in core's cache: the mode turns on when the count reaches `autoThresholdNodes` and off again when it falls below 90% of it (on at 500, off below 450 at the default), so a cluster at the threshold does not flip. The count is taken once the `nodes` informer has listed, and again on every Node added or deleted. Before the first list the mode is off (under `auto`). Each replica decides for itself from its own cache. Shown in `/readyz` `checks.large_cluster` and as `kubepulse_core_large_cluster_mode` (api.md, "Readiness"). Not writable at runtime (`core.*`, "Runtime overrides").
- **The cache** (data-formats §1, "Large-cluster mode"): objects are trimmed of fields no part of core reads and compacted (equal values are shared in memory) on ingest. Seven per-pod and per-node CNI bookkeeping kinds are watched as metadata only. When the mode turns on, the objects already cached are trimmed and compacted once, on a worker thread, and the metadata-only resources relist. When it turns off, every informer relists, so within one list the cache holds the full reduced objects again.
- **The evaluation loop** (data-formats §5, "Large-cluster mode"): per-node baseline scoring stays per node, with feature queries that join `kube_pod_info` sent once per time chunk over every node instead of once per node batch. While a rollout is watched, step and cohort modes score a stable sample of nodes (`sampleNodes` per cohort, and a uniform sample for step mode's cluster median) over the rollout's whole span, and the other detectors score every node over their own lookback only.
- **Memory.** Measured with `cd core && uv run python -m kubepulse.service.scale --trace-snapshot` (synthetic cloud-sized objects, the Python heap; the report states the method): at 5,000 nodes and 150,000 pods the cache holds about 6.1 GiB with the mode off and 1.2 GiB with it on (2% of that size measured, 2026-12-23; the core-service skill has the breakdown).
  - **Scheduled snapshots** stream, in either mode: one object at a time is reduced, serialized, hashed and written, and the directory is moved into place once complete. Above the cache they need a sort key and a reference per object plus a fixed megabyte or two: under 100 MiB at that size (1.7 MiB measured at 2%, extrapolated linearly, which overstates the fixed part), and about 65 to 85 s (1.3 to 1.7 s measured at 2%). `core.snapshots.intervalMinutes` can keep its default in large clusters.
  - **An `UpgradeAssessment`** writes its snapshot the same way, then holds a reduced copy of every object while the analysis runs. At that size that is about 3.6 GiB above the cache with the mode on and 4.3 GiB with it off (measured 2026-12-24, extrapolated the same way). A remediation request builds the same copy in memory without writing it. So size `core.resources.memory` for the cache plus one of these.
  - The default 1Gi holds a few thousand pods.

## Events store (`collection.events`)

**The Events store** (`service/eventstore.py`; data-formats §10; api.md "Events"): the leader watches `events.k8s.io/v1` Events in every namespace, whether or not a metrics store, the runtime evaluation or incidents are configured. Its informer runs on its own thread and its writer is the leader task `events-store`, which merges Events into the store in batches (up to 500, after a 0.5 s linger) through a worker thread, never on the event loop. Events wait in a buffer of at most 20,000 Event objects (the newest version of each); when it is full the watch waits up to 10 s for room, then drops the Event and counts it, and a later relist brings it back while the API server still has it. A failed write keeps its batch and retries with backoff. Messages are scrubbed of credentials before they are stored (data-formats §10). `retentionDays` (integer ≥ 1) is applied by the leader's daily retention job. Events are always collected: there is no switch, and no reason is dropped.

## Incidents (`incidents`)

**The incident loop** (`service/incidents.py`; data-formats §9, "Core"; api.md "Incidents"): the leader runs it every 15 seconds when `incidents.enabled` is true, whether or not a metrics store or the runtime evaluation is configured (without detections, the pod and node rows still work). Reading its inputs, the evaluation and the store writes run on one dedicated worker thread, never on the event loop. With `enabled: false` the loop does not start, nothing is stored or announced, and the incident reads answer what an earlier run stored; agent-problem findings an earlier run left open are resolved at the start of each leader term. With `agent.enabled`, the loop waits for the first list of the agent Leases, and while that informer reports a failure every agent's state is `unknown` (data-formats §9, "Core"). `openAfterSeconds`, `resolveAfterMinutes` and `changeLookbackMinutes` are the §9 timers (`openAfterSeconds` is also how long after planned maintenance ends an incident's severity stays lowered, §9 "Planned maintenance"; there is no separate key); `intelligence.runtime.thresholds.investigate` and `windowSeconds` set when a detection counts as a signal and for how long. `explain` gates incident analyses (api.md, "Incident analyses"): `off` refuses every request (403 `analysis-disabled`), `on_demand` (the default) sends nothing to the provider until someone asks, and `auto` also starts one analysis on the leader when an incident opens or re-opens at `high` or `critical`, or rises to one of them, unless it already has one. Analyses use the `remediation.provider`, `grounding.maxContextTokens`, `redaction`, `validation` and `limits` settings; with `remediation.mode: none` they are refused (403 `remediation-disabled`). With `enabled: false`, stored incidents can still be analysed.

## Runtime overrides (`/api/v1/settings`)

A few keys can be changed while core runs, without a new Helm release (api.md, "Settings"). An override is stored in the findings store (table `settings_overrides`, store revision 0010) and merged over this file; it never edits the ConfigMap, and the dashboard marks it. Every key not in this table is chart-only: change it in the Helm values.

| Key | Applies | Notes |
|---|---|---|
| `incidents.explain` | live | |
| `remediation.mode` | live | refused (422) while `provider.apiKeySecret` is set and the key file is not mounted, unless the value is `none` |
| `remediation.provider.model` | live | the model name sent to the configured endpoint; the endpoint itself is chart-only |
| `remediation.provider.temperature` | live | |
| `remediation.provider.maxTokens` | live | |
| `remediation.provider.seed` | live | null clears it |
| `remediation.provider.timeoutSeconds` | live | |
| `remediation.grounding.maxContextTokens` | live | |
| `remediation.grounding.releaseNotes.enabled` | live | |
| `remediation.redaction.mask` | live | can only add masks: an override must keep every mask this file sets |
| `remediation.limits.concurrentJobs` | live | |
| `remediation.limits.perFinding` | live | |
| `remediation.fix.paused` | live | true stops new plans and approvals and withdraws waiting ones; it never turns on what `remediation.fix.enabled` left off |
| `intelligence.runtime.thresholds.investigate` | restart | |
| `intelligence.runtime.thresholds.pause` | restart | |
| `intelligence.runtime.hysteresis.raiseWindows` | restart | |
| `intelligence.runtime.hysteresis.clearWindows` | restart | |
| `intelligence.runtime.detectors` | restart | the whole list, checked by the detector registry as at start-up |
| `incidents.openAfterSeconds` | restart | |
| `incidents.resolveAfterMinutes` | restart | |
| `incidents.changeLookbackMinutes` | restart | |

- **`live`:** the replica that accepts the PUT applies the key at once; other replicas re-read the overrides every 10 s. New remediation and incident-analysis jobs use it; a running job keeps the provider it started with.
- **`restart`:** stored at once, applied when each replica next starts, because the detectors, the risk thresholds and hysteresis of the evaluation loop and rollout recommender, and the incident engine are built at start-up (and the API's thresholds must match what the loop scores with). Until then the key shows `pending_restart`.
- **Never writable:** credentials and where data goes (`remediation.provider.type`, `baseUrl`, `address`, `apiKeySecret`, `remediation.gitops.*`, `dashboard.*`, `canary.peersTokenSecret`), `remediation.grounding.logPatterns` (what leaves the cluster), `remediation.redaction.enabled`, `remediation.validation.*`, every key of `remediation.fix` except `paused`, the `collection.*` URLs, `core.*` (storage, watch exclusions, the change journal), `security.*`, the agent and canary (the chart renders them into their own pods), `global.*`, `audit.*`, retention days, and everything else not in the table.
- **Validation:** the file with every stored override applied must load as the file itself does (types, bounds, enums, `extra="forbid"`, the cross-field rules above), and a detector list must pass the detector registry, or the PUT answers 422 and nothing is stored.
- **Start-up:** core loads this file, reads the stored overrides, and applies those that are writable and valid against the current file one at a time in key order (each together with the ones accepted before it). An override that fails is skipped, logged with its key and the error class, and reported in `GET /settings` `rejected`, so an override a chart upgrade made invalid never stops core. The start-up checks that guard mounted files (the API key file, the dashboard token file) use this file's values, so an override can never make core refuse to start.
- **Experiments:** overridden thresholds and detectors change what core scores. A run on a live cluster records the effective settings from `GET /settings` in its manifest (AGENTS.md rule 10).

## Rules

- Every value has a default that works on kind with `helm install kubepulse charts/kubepulse`.
- Core validates its config at start-up and refuses to start on unknown keys (pydantic `extra="forbid"`).
- Changing values through `/api/v1/settings` writes an override object in the findings store, only for the keys of "Runtime overrides". It never edits the ConfigMap, and the UI marks overrides.

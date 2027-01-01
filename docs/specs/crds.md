# Spec: custom resources

- **Group and version:** `kubepulse.example.io/v1alpha1`. Rename before publishing, and keep the group in one constant per language plus `charts/kubepulse/crds/`.
- **Scope:** cluster-scoped, except `RemediationFix`, which lives only in KubePulse's own namespace.
- **Validation:** CRDs carry OpenAPI v3 schemas with structural validation, and `status` is a subresource.

| Kind | Purpose | Written by (`spec`) | Written by (`status`) |
|---|---|---|---|
| `UpgradeAssessment` | Run a pre-change analysis for a target version | User, UI, CLI | Core leader |
| `RolloutMonitor` | Watch an in-progress upgrade and recommend continue, pause or investigate | User, UI, or core (`autoDetect`) | Core leader |
| `NodeFacts` | Node-local facts (`docs/specs/data-formats.md` §2) | n/a | Agent on that node |
| `NodeReport` | Agent health summary, upgrade window, probe results | n/a | Agent on that node |
| `RemediationFix` | One change that a person approves, its result and its undo (only with `remediation.fix.enabled`) | Core | The fixer |

## UpgradeAssessment

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: UpgradeAssessment
metadata:
  name: to-1-24
spec:
  targetVersion: "1.24"         # required, ^1\.[0-9]{1,2}$
  scope: cluster                # cluster | namespaces
  namespaces: []                # required when scope=namespaces
  includeReadiness: true        # also run any_upgrade readiness rules
  kbRef: ""                     # "" = KB bundled in the image; or a git ref / ConfigMap name (config.md)
  remediation: advise           # none | advise | pull-request
status:
  phase: Completed              # Pending | Running | Completed | Failed
  observedGeneration: 1
  snapshotId: 3f1c9a0b7d2e4f11
  currentVersion: "1.23"
  kbVersion: kb-v1
  startedAt: "2026-12-11T10:00:00Z"
  completedAt: "2026-12-11T10:00:04Z"
  summary: {critical: 1, high: 0, medium: 2, low: 0, info: 1}
  topFindings:                  # at most 20; the full list is served by the API
    - {id: f_9c2e1a7b4d3f5a60, kbId: k8s-1.24-kubeadm-master-label-removed, severity: critical, object: BGPPeer/peer-with-route-reflectors}
  conditions:
    - {type: Ready, status: "True", reason: AnalysisComplete, message: "", lastTransitionTime: "…"}
```

- Changing `spec` re-runs the analysis (observedGeneration).
- A `kubepulse.example.io/rerun: "<timestamp>"` annotation forces a re-run.
- Short names: `ua`, `upgradeassessments`. Printer columns: Target, Phase, Critical, High, Age.
- **Catch-up settle.** An assessment is often applied in one `kubectl apply` together with the objects it should assess. The informers deliver those objects over separate watches, so a snapshot taken the moment the assessment arrives can miss some of them (observed on kind: a PDB created with the assessment gave 0 findings). Before it snapshots, the leader waits until a fixed 2 seconds (not configurable) have passed since it first saw the assessment's current run (uid, generation and rerun annotation), measured on the monotonic clock and counted from when the object reached the cache. The wait is bounded, runs on the event loop without blocking it, and happens after `phase: Running` is written, so the status shows the run as started. It also applies to a rerun or a spec change, which costs a rerun the same two seconds. The cache's `synced` check stays as it was (a run waits while informers are still listing).

## RolloutMonitor

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: RolloutMonitor
metadata:
  name: r-2026-12-11-1-23-to-1-24
spec:
  fromVersion: "1.23"           # optional; auto-detected from node versions
  toVersion: "1.24"             # optional; auto-detected
  modes: [step, cohort, baseline]
  detectors: [rules, holt-winters, isolation-forest, toto, chronos]
  windowSeconds: 60
status:
  phase: Watching               # Watching | Completed | Aborted
  rolloutKind: kubeadm          # kubeadm | managed-nodepool | cluster-api | manual
  rolloutId: r_7d1e
  cohorts: {upgraded: 1, pending: 3}
  currentStep: {node: cp-1, kind: cp_upgrade, start: "…"}
  recommendation:
    action: pause               # continue | pause | investigate
    risk: 0.87
    since: "…"
    reasons: [d_51aa, d_51ab]   # detection ids
  conditions:
    - {type: Healthy, status: "False", reason: CrossNodeConnectivityDrop, message: "…", lastTransitionTime: "…"}
```

- With `intelligence.runtime.autoDetect: true`, core creates a monitor when node kubelet versions start to diverge, or when control-plane static-pod images change, and marks it `Completed` once all nodes report `toVersion` and are Ready (with `spec.cohorts.upgradedSelector`: once every node matches it, below).
- The recommendation is advisory. Pipelines and people read `status.recommendation`; KubePulse never pauses anything itself.

**Cohorts from node labels** (`spec.cohorts.upgradedSelector`, optional, added 2026-12-23). Some upgrades do not show as a kubelet version: blue/green node pools (the pool label is what matters), a vendor node image under the same kubelet version, an OS or kernel upgrade, or an operator that marks nodes as done. The selector says which nodes count as upgraded:

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: RolloutMonitor
metadata:
  name: pool-blue-to-green
spec:
  cohorts:
    upgradedSelector:             # a standard label selector over Nodes
      matchExpressions:
        - {key: example.com/node-pool, operator: In, values: [green]}
```

- **Form.** A Kubernetes label selector: `matchLabels` and `matchExpressions` (operators `In`, `NotIn`, `Exists`, `DoesNotExist`), all ANDed, with the upstream semantics (`NotIn` and `DoesNotExist` match a node without the key). The schema rejects an empty selector (`{}`, an empty `matchLabels` or an empty `matchExpressions`), which would match every node. A selector core cannot parse (a value list on `Exists`, `In` without values, an invalid key) is ignored: core logs a warning once and runs the monitor as if it had none.
- **Cohorts.** A current node whose labels match is in `upgraded` from the time core saw its labels start matching (the informer event time), in addition to the nodes on `toVersion`: the union. A node that stops matching goes back to `pending`, unless it is on `toVersion`.
- **End.** With a selector, the rollout ends when every node matches it (instead of every node being on `toVersion`), is schedulable and Ready and has no active upgrade window, held through `endGraceMinutes`.
- **Versions.** When kubelet versions do not change, leave `toVersion` out, or set it to the minor the cluster already runs (or to `fromVersion`). Core then records the versions as observed (both equal when neither is written) and takes the cohorts and the end from the selector alone: a target the source is already on changes no node's cohort. The rules, and the `node_upgrade` step a node gets when it starts matching, are in data-formats §5 "Building the context".
- **Absent:** nothing changes. Core never sets a selector on the monitors it creates.

**How core runs it** (leader only; `core/kubepulse/service/rollouts.py`, data-formats §5 "Rollout evaluation" for the context rules):
- **One rollout at a time.** Each window the leader watches the newest monitor that is not `Completed` or `Aborted` (by its recorded start, else `creationTimestamp`). An older one still watching is set to `Aborted` with condition reason `Superseded`. A watched monitor that is deleted ends its rollout as `Aborted` (`MonitorDeleted`) in the store; the object is gone, so nothing is patched.
- **Auto-detected monitors** are named `r-<start date>-<from>-to-<to>-<4 hex of the rollout id>` (versions with dashes, for example `r-2026-12-11-1-23-to-1-24-7d1e`), labelled `app.kubernetes.io/managed-by: kubepulse-core`, and carry `spec.fromVersion`/`toVersion` only when both are `major.minor` (the schema's pattern; a patch upgrade leaves them empty and the versions live in the store). Core never creates a second monitor for a rollout it has stored, whatever its phase and origin. autoDetect ignores a rollout start in two cases (data-formats §5, "A stored rollout is never detected again"):
  - the start falls inside a stored rollout's span, from 1 hour before its start (the retro-start limit) to its end (or now, while it has none);
  - the newest stored rollout was aborted (`MonitorDeleted` or `Superseded`) with the same from and to versions, and the cluster has not settled on its `toVersion` since (below). This covers a slow rollout whose later nodes move after the node history (2 hours once nothing is watched) has lost its start.

  So deleting a monitor, yours or core's, ends that rollout for good; it is not detected again. Once the cluster has settled on its `toVersion` (every node on it, schedulable and Ready, held through `endGraceMinutes`: the rule that marks a watched monitor `Completed`), the next start is a new rollout. Without the CRD installed, core tracks the rollout in the store only and logs that once.
- **Name taken.** When the create answers 409, core reads the object (`get`) and adopts it only when all of these hold: it carries the `managed-by` label, its `status.rolloutId` is empty or this rollout's id (core created it before a restart or a failed store write), and it is not being deleted (no `metadata.deletionTimestamp`). It stores that object's uid. Otherwise core tries once more with 8 hex digits of the id in the name. When that name is taken by another object too, core logs a warning and tracks the rollout in the store only (`name: null`), without further creates in that process.
- **A monitor someone creates** is the rollout's spec: it starts at `creationTimestamp`, and `spec.fromVersion`/`toVersion` are used as written. Its rollout id comes from its name and `metadata.uid` (data-formats §5), so a new monitor under an old name starts a new rollout and the old one keeps its records. The id does not hash the spec's content: editing the spec, the selector included, keeps the id. `spec.modes`, `spec.detectors` and `spec.windowSeconds` are not applied yet: every rollout is scored with `intelligence.runtime` (one engine and one cadence).
- **`spec.cohorts.upgradedSelector`** is read from the watched monitor every window, also from a monitor core created (a selector someone adds to it applies from the next window). A selector does not start a rollout by itself: a monitor's rollout starts at its creation, as above, and autoDetect without a monitor ignores labels. Every replica's node history keeps, per node, only the values of the label keys that some RolloutMonitor's selector names (data-formats §5 "Core's node history").
- **Status** is written by the leader through the status subresource (JSON merge patch) after the store, every window in which it changed: `phase`, `observedGeneration`, `rolloutKind`, `rolloutId`, `cohorts` (counts), `currentStep` (the latest step to start), `recommendation` (`action`, `risk`, `since`, `reasons`: at most 100 detection ids) and one condition, `Healthy`: `True`/`Continue`, `False`/`Investigate` or `False`/`Pause` (message: the risk and up to 5 detection ids), `Unknown`/`NotEvaluated` before the first scored window, `Unknown`/`Superseded` when aborted that way. The steps themselves are not in the status (the schema has no field for them): read them from `GET /api/v1/rollouts/{id}`. A patch that fails is repeated in the next window; a monitor whose stored rollout has ended but whose status says otherwise is re-patched from the store (the same repair as UpgradeAssessment).
- `status.rolloutId` keeps the rollout id across restarts and leader changes; the recommendation's hysteresis state is stored with the rollout and restored by a new leader, so a leader change neither resets nor repeats a raise.

## NodeFacts

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: NodeFacts
metadata:
  name: worker-1                # equals the node name
  ownerReferences: [{apiVersion: v1, kind: Node, name: worker-1, uid: "…"}]   # GC with the node
status: { …NodeFacts record without "node" and "format"… }   # the object name gives the node; apiVersion versions the shape
```

The agent updates it at start and every `agent.facts.intervalMinutes` (default 10), or at its next per-minute check when `boot_id`, the kubelet version or the static-pod manifests change.

- **Writes only on change.** The agent writes the status only when its content, everything except `collected_at`, differs from what the object holds. `collected_at` is therefore the time of the collection that produced the current content, not of the last check. The check cadence and request costs are in `docs/specs/agent-protocol.md` ("Control-channel writes").
- **Nulls are omitted.** Null fields are left out of the status (structural schemas prune them anyway). Readers treat an absent field as `null` (unknown), which is what the Python reader already does; an empty list `[]` is kept and still means "known to be empty".
- **Schema.** `status.kubelet.config` is an arbitrary map (the node's redacted kubelet config) and needs `x-kubernetes-preserve-unknown-fields: true`. Every other field has the fixed shape of data-formats §2. That includes `status.kubelet.flag_files`: at most 16 items, each with `file` (at most 256 characters), `var` (at most 64) and `flags`, bounded like `status.kubelet.flags`.
- **Metadata.** Label `app.kubernetes.io/name: kubepulse-agent`. The owner reference to the Node is set when the agent creates the object.

## NodeReport

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: NodeReport
metadata:
  name: worker-1
status:
  agentVersion: 0.3.0
  reportedAt: "…"
  upgradeWindow: {active: true, since: "…", reasons: [cordoned, kubelet-version-changed]}
  probes: {crossNodeSuccess: 0.98, dnsSuccess: 1.0, largePayloadSuccess: 1.0, apiServerLatencyMs: 12}
  logTemplates:
    newTemplates5m: 3
    errorRate5m: 0.02
    templates:                       # at most 50; templates created in the last 5 minutes, newest first
      - {id: "3f9a1c07b2d4", namespace: payments, container: api, level: error, text: "failed to dial <HOST>:<NUM>: connection refused", firstSeen: "…", count: 12}
    beforeRestart:                   # at most 20; restarts of the last 30 minutes, newest first
      - {namespace: payments, pod: api-0, container: api, at: "…", lines: [{level: error, text: "password authentication failed for user <*>"}]}   # at most 3 lines
  dataChannel: {lastSuccess: "…", queueBytes: 0, droppedTotal: 0}
  conditions:
    - {type: Reporting, status: "True", reason: Ok, message: "", lastTransitionTime: "…"}
```

- Updated every `agent.reportSeconds` (default 60), or immediately when a probe ratio moves more than 0.2 or the upgrade window changes.
  - **Change plus max age.** The agent compares the current report with the last one *written* every `agent.heartbeatSeconds`. It writes at once on a significant change: the agent version; the upgrade window appearing, disappearing, or changing `active` or its set of `reasons`; a probe ratio appearing, disappearing or moving more than 0.2 from the written value; a condition's `status` or `reason`. Two writes are at least `agent.heartbeatSeconds` apart. Without a significant change, the report is rewritten when the last write is `agent.reportSeconds` old, so `reportSeconds` is the max age and a quiet node costs one write per `reportSeconds`. Large-cluster mode (agent-protocol.md) raises `reportSeconds` rather than changing this rule. `apiServerLatencyMs`, `logTemplates` and `dataChannel` are not significant by themselves; they ride along with the next write.
  - **Missing sections.** `upgradeWindow`, `probes` ratios, `logTemplates` and `dataChannel` are omitted until the sub-system that feeds them has data (`logTemplates` is also omitted while `agent.logTemplates.enabled` is false, and appears after the first scan of the log directories; `dataChannel` arrives in a later Phase 2 slice); readers treat an absent section or field as unknown. `probes.apiServerLatencyMs` is the round trip of the last successful heartbeat renewal.
  - **Probes.** Ratios in [0, 1] from the last probe round (`docs/specs/agent-protocol.md`, "Probe rounds"). `crossNodeSuccess` is the lower of the agent's host-network ratio (`cross_node_host`) and the local canary's pod-to-pod ratio (`cross_node_pod`), so a failure of either path shows. It is reported **only when the pod-to-pod ratio exists**: a healthy host path never stands in for a pod path that has no data (no peer list delivered, canary not scraped), because that hid a broken canary mesh. The `CanaryPeers` condition says why the field is absent. `dnsSuccess` and `largePayloadSuccess` are the local canary's `dns` and `large_payload` ratios. A ratio is omitted when its probe is disabled, has no peers to probe, or the local canary could not be scraped. Core reads the three ratios with `reportedAt` when the metrics store has no probe sample for a window (data-formats §5, "NodeReport fallback"), so `reportedAt` must stay the time of the write that carried them.
  - **Upgrade window.** `active`; `since`, when the window became active (omitted while inactive); `reasons`, the listed reasons among `cordoned`, `kubelet-version-changed`, `boot-id-changed` and `static-pod-image-changed` (`[]` while inactive). The rules are in `docs/specs/agent-protocol.md`, "Upgrade window marking". The section is omitted until the agent's first per-minute check, unless it restored a saved window state.
  - **Conditions.** `Reporting` is `True` with reason `Ok` whenever the agent writes. `FactsPublished` carries the `NodeFacts` publisher's last attempt: `True`/`Published`, `False`/`NodeUnavailable` (the agent could not read its Node), `False`/`PublishFailed`, or `Unknown`/`Pending` before the first attempt. `CanaryPeers` (present while the canary is enabled) carries the delivery of the peer list to the local canary (`PUT /peers`, `agent-protocol.md`): `True`/`Delivered` after the canary accepted the last push; `False`/`Forbidden` (403: the canary saw another source address), `Unauthorized` (401), `Unreachable` (no response), `Rejected` (400, 413 or 415), `Error` (any other status, or no usable token) or `NoLocalCanary` (the informer synced and found no running canary on the node); `Unknown`/`Pending` until the informer has synced. A change of `status` or `reason` is a significant change and is written at once, like any condition; the `message` (a hint) is not. `lastTransitionTime` changes only when `status` changes.
  - **Metadata.** Label `app.kubernetes.io/name: kubepulse-agent` and an owner reference to the Node, set when the agent creates the object, so it is garbage-collected with the node.
  - **Before a restart** (ADR-0014). `beforeRestart` holds the last masked patterns of a container's log before it restarted: the newest restart of each container in the last 30 minutes, newest first, **at most 20**, each with at most 3 `lines` of at most 256 characters (the CRD enforces all three). `at` is when the agent saw the new log file. The field is omitted when there is none. Which patterns are kept: `docs/specs/agent-protocol.md`, "Before a restart".
  - **Log templates.** From the agent's log mining (`docs/specs/agent-protocol.md`, "Log templates (Drain)"). `newTemplates5m` is the number of templates created in the last 5 minutes (it saturates at 2,000); `errorRate5m` is the share of mined lines in the last 5 minutes whose level is `error` (0 when none were mined; lines dropped by the rate cap are not counted). `templates` lists the templates created in the last 5 minutes, newest first, **at most 50** (the CRD enforces `maxItems: 50`, so a longer list would make the API server reject the whole status; the agent also cuts it). Because each template stays in the list for 5 minutes and reports are written at least every `agent.reportSeconds`, a reader that misses one update still sees it; readers dedupe by `id` and `firstSeen`. Each item is `{id, namespace, container, level, text, firstSeen, count}`: `id` is the stable template id (the first 12 hex characters of SHA-256 over namespace, container and the template's first text, and the value of the `template_id` metric label); `level` is `error`, `warn`, `info` or `unknown` (the level of the line that created it); `text` is the **masked** template at report time (at most 512 characters; variable parts are `<*>` and the masks `<IP>`, `<HOST>`, `<UUID>`, `<EMAIL>`, `<TOKEN>`, `<NUM>`, `<ID>`); `firstSeen` is when the template was created; `count` is the number of lines matched so far. Raw log lines never appear here. The section is not significant by itself (it rides along with the next write).
- **Heartbeat** is separate and cheap: a Lease `kubepulse-agent-<node>` in namespace `kubepulse-agent`, renewed every effective heartbeat interval (`agent.heartbeatSeconds`, default 10, or longer in large-cluster mode). `spec.holderIdentity` is the node name, `spec.leaseDurationSeconds` is 3 × the effective interval, the annotation `kubepulse.example.io/heartbeat-seconds` carries that interval, and `spec.renewTime` is the renewal time. Core reads the age of `renewTime` and calls the node silent when it exceeds that Lease's own threshold: `leaseDurationSeconds` when it is an integer from 3 to 900, else the annotation × 3 (1 to 300), else 3 × `agent.heartbeatSeconds`. Core exports the largest threshold as `kubepulse_core_agent_silence_threshold_seconds`. Labels `app.kubernetes.io/name: kubepulse-agent` and `app.kubernetes.io/component: heartbeat`; an owner reference to the Node when the agent could read it at creation.
- Core marks a node **silent** when its Lease is older than 3× that interval. Silence detection compares the agent's `renewTime` with core's clock, so it assumes node clocks within a few seconds of core's. A silent node is itself a finding.
- **Time without an API server does not count.** While the API server does not answer, no agent can renew, so an old Lease says nothing about its agent. Core leaves that time out of the age. It measures it with its own leader-election rounds, one every 2 s, which read and write a Lease: a gap of more than 5 s between two answered rounds is an outage. Without this, every restart of a cluster's only API server reported every agent as silent, because the `cp_upgrade` step that masks it (data-formats §5) is seen only once the API server is back (kind, 2026-12-26). An agent that does not renew afterwards is silent one threshold later than otherwise; one that was silent before the outage stays silent. Without leader election (a development run) the age alone decides.

## RemediationFix

One planned change and its result (data-formats §11, ADR-0011). Core and the fixer talk only through this object, so either can restart, and neither needs the other's network address. It is namespaced and lives only in KubePulse's own namespace (`kubepulse-system`); the fixer looks nowhere else. The CRD is always installed. Objects exist only while `remediation.fix.enabled` is true.

Core may read the kind only in this namespace, and only while the switch is on. So it has an informer of its own that starts with the switch. The generic informers, snapshots and the change journal leave the kind out (data-formats §1).

| Part | Written by | Holds |
|---|---|---|
| `spec.trigger`, `spec.planHash`, `spec.expiresAt`, `spec.candidates` | Core, once, at creation | The plan: only candidates whose target the operator allowed |
| `spec.approval`, `spec.verdict`, `spec.undoRequest`, `spec.withdrawn` | Core | The person's decision, the result of watching, an undo a person asked for, a plan that must no longer be applied |
| `status` | The fixer only | Dry runs, the stored old values, what was written, the undo |

```yaml
apiVersion: kubepulse.example.io/v1alpha1
kind: RemediationFix
metadata:
  name: fx-3f1c9a0b7d2e4f11       # the fix id with - for _
  namespace: kubepulse-system
spec:
  trigger: {type: finding, id: f_9c2e1a7b4d3f5a60}
  planHash: "sha256 hex"
  expiresAt: "2026-12-27T10:00:00Z"
  candidates:                     # 1 to 6, immutable
    - id: A1
      action: add_toleration
      target: {apiVersion: apps/v1, kind: DaemonSet, namespace: logging, name: agent, uid: "…"}
      operations:                 # RFC 6902, with a test operation for every field it changes
        - {op: test, path: /spec/template/spec/tolerations, value: ["…"]}
        - {op: add, path: /spec/template/spec/tolerations/-, value: {key: "…", operator: Exists, effect: NoSchedule}}
      # previousRevision:           # action previous_revision only; there are no operations then
      #   replicaSet: web-6d5f      # the ReplicaSet whose pod template comes back
      #   uid: "…"
      #   replaces: {replicaSet, uid}           # the current one when the plan was made
      holdSeconds: 60             # how long the signs of success must hold; 0 to 900
      waitSeconds: 600            # from the write to the undo when no verdict arrives; 60 to 1800
  # approval: {candidateId, planHash, at, by, statedName}
  # verdict: {result: works | does_not_work | cannot_tell | partly_works, detail, at}
  # undoRequest: {at, by, count}  # count goes up when a person asks again after a failed undo
  withdrawn: false                # true: declined, expired or paused before the write
status:
  phase: Verifying                # Pending | Checked | Applying | Verifying | Undoing | Done | Superseded | UndoFailed | Refused
  observedPlanHash: "…"
  checks:
    - {candidateId: A1, result: pass, detail: "", at: "…"}       # server-side dry run, strict field validation
  applied:                        # written before the change (the intent), completed after it
    candidateId: A1
    intentAt: "…"
    at: "…"
    undoOperations: ["…"]         # RFC 6902: test the fix's values (and the name of a list item on the way), then restore the old ones
    # undoRevision: {replicaSet, uid}         # action previous_revision
    undoAt: "…"                   # at + waitSeconds, later after an outage of the API server
    # extraSeconds: 140           # how much later, all in all
  # undo:
  #   reason: does_not_work       # does_not_work | cannot_tell | no_verdict | requested
  #   requestCount: 0             # the undoRequest.count this undo answers; a higher one starts it again after a failure
  #   {startedAt, completedAt, result: restored | superseded | failed, attempts, remaining: [{path, now, before}], changedBy: {manager, at}, error}
  message: ""
```

**The fixer** (`core/kubepulse/fixer/`, Deployment `kubepulse-fixer`, one replica)

The decision table, state by state, is the docstring of `fixer/decide.py`; a test keeps it equal to the code.

1. It lists the RemediationFix objects every 5 s, and every 2 s while one is approved, watched or being undone. It makes one change at a time, the oldest approval first, and starts the next one when the last has ended. A change with the verdict `partly_works` waits for a person and does not hold up the others, and dry runs always go on. It holds the Lease `kubepulse-fixer`, so a second pod does nothing.
2. **Dry run** (needs no approval): every candidate the fixer may apply is sent with `dryRun=All` and `fieldValidation=Strict`. These are a `fail`:
   - a webhook that refuses dry runs, and three dry runs in a row without an answer;
   - a change that could not be undone: its old value is one KubePulse never stores (data-formats §1), a webhook changes the pod template on the way, or the change takes away something that the fixer may never give a pod template ("Admission policies" below), so the undo would be refused. `kubepulse.fixer.rights` holds the same list as the policy, and a test compares the two;
   - a field outside `spec`, `data`, the labels and the annotations;
   - a target that is not on the fixer's own list. Nothing is sent then.
3. **Before the write,** all of these must hold, or the phase becomes `Refused` with the reason and nothing is written:
   - `approval.planHash` equals its own hash of `spec.candidates`;
   - the approval is less than 2 minutes old (and not from the future), and the plan is neither expired nor withdrawn;
   - the target still has the same `uid`, is not being deleted, and every `test` operation holds. For `previous_revision`, the Deployment still runs the ReplicaSet in `replaces`;
   - the kind, the namespace or the object is on the fixer's own list, which comes from its start-up flags and not from the object;
   - fewer than `maxPerHour` changes were made in the last hour, counted from the `status.applied.at` of the stored objects, so a restart does not reset the count;
   - the same dry run passes once more.

   One more thing must hold, but it does not end the plan: **the fixer proves that `kubepulse-fixer-guard` is at work** ("Admission policies" below). Helm creates the policies after the Deployment, and a cluster admin can delete them.
   - The proof is a dry run that only this policy refuses: the creation of the Lease `kubepulse-fixer-guard-check` in its own namespace. The permissions allow it, because RBAC cannot limit a creation to one name; the policy allows no Lease but `kubepulse-fixer`.
   - The fixer asks when it starts, and again right before every change and every undo. Only a refusal by this policy counts as proof.
   - After any other answer no candidate is dry-run and nothing is changed. The phase stays, `/readyz` says why, and the fixer asks again in every round. An approval can run out meanwhile.
   - An undo that is due is tried all the same. It only puts old values back, and it must not be lost over this.
4. **Write:** it reads the target, computes the undo, writes `status.applied` with `intentAt`, and only then sends one JSON patch with `fieldManager=kubepulse-fixer`.
   - The patch replaces `metadata.resourceVersion` by the one it read. So the API server refuses it when anyone changed the object since, and the `test` operations are not sent: the fixer has checked them on exactly that version. After such a conflict the phase goes back to `Checked`, and the fixer looks again.
   - It never sends the change twice blindly. After an unclear answer, or after its own restart, it reads the object and compares. One of the fix's values is there: go on, counted from `intentAt`. Only the old values are there: `Refused`, nothing was changed, but not before 60 s after the intent, because the request may still arrive. Nobody can compare for 10 minutes: `UndoFailed`. Anything else: `Superseded`.
5. **Undo:** when `verdict.result` is `does_not_work` or `cannot_tell`, when `undoRequest` is set, or when `undoAt` passes without a verdict. It measures the wait on its own monotonic clock from the write, and after a restart from `applied.at`. While the API server does not answer, nothing can be read or undone. At `undoAt` the API server must have answered for `holdSeconds` plus 80 s, so that core can judge on fresh signals; otherwise the fixer waits for the rest of that time. The same holds after its own restart. All such waits together last at most 10 minutes (`extraSeconds`).
6. **Each try of the undo** is computed from a fresh read. Fields that still hold the fix's values get the old values back; a field that someone else changed stays. If none is left, the phase is `Superseded` and names the tool that changed them (from `managedFields`).
7. **An undo that the API server refuses** is tried again for 10 minutes, with a growing pause of at most 30 s. An outage of the API server does not count. Then the phase is `UndoFailed`, with `remaining` (the fields that still hold the fix's values; `now` or `before` is missing when the field is absent) and `error`.
8. **The undo respects the same list.** An operator who takes a namespace off the list while a change is watched gets `UndoFailed` with that reason, not a write.

**Validation in the CRD (CEL).** `spec.trigger`, `spec.planHash`, `spec.expiresAt` and `spec.candidates` never change. A null `value` in a candidate's operation is not stored: the API server drops it, and a `test` without a value means that the field is absent. (The field must not become `nullable`. CEL takes a stored null for an absent field, so an unchanged plan would count as changed, and the API server would refuse every update.) `approval` can be set only after the fixer has checked the plan, so not at creation, and once set it never changes. `verdict` never changes once set, except from `partly_works` to `works` (a person kept the change). `undoRequest.count` only goes up. `withdrawn` never goes back to false; after the write the fixer ignores it. Kubernetes enforces these rules from 1.25 on. 1.23 and 1.24 ignore them unless their feature gate is switched on, so there only RBAC protects the spec, and the fixer compares the plan with its hash again right before it writes.

**Admission policies** (rendered with the feature; ValidatingAdmissionPolicy v1, `failurePolicy: Fail`, action `Deny`). A dry run is judged like a real write.

`kubepulse-fixer-guard` looks at every write of the fixer's ServiceAccount, whatever RBAC would allow it.

- Of KubePulse's own objects, it may update the status of a `RemediationFix`, and create or update the Lease `kubepulse-fixer`, both in `kubepulse-system`.
- Everything else must be an update of the object itself: no create, no delete, no subresource. And it must be a Deployment, StatefulSet, DaemonSet or PodDisruptionBudget in a listed namespace, or a listed object.
- A pod template (`spec.template` or `spec.jobTemplate`) keeps its ServiceAccount and gains none of the following. What was there before may stay. Init and ephemeral containers count like the others, and a container is compared with the one of the same name.
  - the host's network, PID, IPC or user namespace (`hostNetwork`, `hostPID`, `hostIPC`; `hostUsers: false` stays);
  - a `hostPath` volume with a path the template did not have, or a writable mount of one that was read-only;
  - a privileged container, on Windows a `hostProcess` container;
  - privilege escalation: a container with `allowPrivilegeEscalation: false` keeps it, and a new container needs it when all others had it;
  - an entry in `capabilities.add`.
- An undo is a write like any other, so the fixer could not put back one of these that a fix took away. That is why such a change fails its dry run (rule 2) and stays advice.
- It does not judge an image, a command, the Secrets and ConfigMaps a pod uses, or a `capabilities.drop` that goes away. Going back to an earlier revision needs all of these. The chart README says what the permission means.

`kubepulse-fix-approval` looks at every write of a `RemediationFix`, by anybody.

- Only core's ServiceAccount may create one, delete one or change its `spec`, and only the fixer's may write its `status`. So nobody can approve past the API, its audit log and its checks, and nobody can remove a fix that is still being watched.
- Everybody else may change metadata only, if RBAC allows it: the garbage collector has to remove finalizers.
- While the namespace itself is being deleted, its objects may go too. Without that exception an uninstall would hang.

**Retention.** Core deletes ended objects after 7 days, and the oldest above 50. A plan that was withdrawn or ran out counts as ended, too. Its store keeps the record for `audit.retentionDays`. A fix in `UndoFailed` is never deleted before a person has acknowledged it.

## Hardening

- Agents should only write the `NodeFacts` and `NodeReport` objects whose name equals their own node.
- RBAC can't express that, so add a ValidatingAdmissionPolicy that compares `object.metadata.name` with the node name carried in the agent's bound service-account token.
- The token's node-name claim and the policy API depend on the cluster version. Check both against current Kubernetes docs, and make the policy optional in the chart when unsupported.

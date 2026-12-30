---
name: core-service
description: How to build the kubepulse-core service - process model, configuration loading, Lease-based leader election, discovery-driven informers and the cluster cache, continuous snapshots, the Events store, the real-time change journal, the UpgradeAssessment, RolloutMonitor and incident controllers, the SQLAlchemy store and Alembic migrations, FastAPI routers with auth, pagination and problem+json, SSE with replay, settings overrides, schedulers, self-metrics and the testing strategy. Use when working in core/kubepulse/{service,api,store,changes,incidents}.
---

# kubepulse-core

Contracts: `docs/specs/api.md`, `docs/specs/crds.md`, `docs/specs/config.md`, `docs/specs/data-formats.md`.

## Process model

- A single Python 3.12 process running uvicorn with the FastAPI app and an asyncio supervisor.
- Every replica serves the read API, SSE and the UI bundle. **Only the leader** runs informer-driven controllers, schedulers and job workers.
- Configuration is `/etc/kubepulse/config.yaml` loaded into a pydantic-settings model with `extra="forbid"`. Overrides from `/api/v1/settings` are stored in the database and merged at read time; the merged view is visible in the API.
- Shutdown: on SIGTERM, stop accepting jobs, finish or persist running jobs, release the Lease, then flush the store.

## Leader election

- Use a `coordination.k8s.io/v1` Lease, `kubepulse-core-leader`, in core's own namespace (`kubepulse-system`). Read the namespace from `POD_NAMESPACE` (downward API); never assume it. It is not the Helm release namespace: the release record lives in an existing namespace such as `default` (`charts/kubepulse/README.md`), and the chart's RBAC grants Lease access only in `kubepulse-system`.
- Acquire and renew with optimistic concurrency (`resourceVersion`). Lease duration 15 s, renew deadline 10 s, retry period 2 s.
- Use the Python client's leader-election module if your pinned version supports Lease locks; otherwise implement it yourself in about 100 lines, with tests.
- On losing the Lease: cancel controller tasks within 2 s and stay serving reads.

## Robustness and rerun rules

- Loops (informers, discovery, elector) catch any exception, log the class only and back off; `/readyz` `checks.loops` reports stopped and failing loops. Body read and decode failures are `KubeApiError(0)`.
- Lease calls use `retry=False`, a short timeout, the elector's own executor, a `wait_for` bound and a watchdog at `last_renew + renew_deadline`.
- `POST /assessments` reruns the matching UpgradeAssessment (same target, scope, sorted namespaces, includeReadiness) through the rerun annotation, and creates one only when none matches. The API inserts the store row only when absent.
- A terminal store row whose CR status differs is re-patched in `reconcile`. A Failed status nulls the earlier run's fields.
- Partial discovery keeps informers of groups it could not read. Lists are reduced page by page (`begin_replace`).

## Informers and the cluster cache

- **Discovery** (`/api`, `/apis`) at start-up and every 10 min. Build informers for every listable resource **not** in `core.watch.excludeResources`. Secrets are hard-excluded in code as well as config.
- **Informer loop:** list, then watch with `resourceVersion` and bookmarks enabled. On `410 Gone`, relist. Backoff with jitter. One task per resource type.
- **Cache:** an in-memory object store keyed by object key, with an event fan-out to controllers.
- **Memory:** strip managedFields to the reduced form (data-formats §1) **on ingest**, not at snapshot time.
- **Snapshots:** serialize the cache into the §1 format, either on schedule (`core.snapshots.intervalMinutes`), on demand, or before an `UpgradeAssessment`. Keep the last N on the PVC with metadata in the store. Also write a diff when a `RolloutMonitor` starts or ends.
- **Snapshots stream** (`snapshot/stream.py`, `ClusterCache.view`/`write_snapshot`/`build_snapshot`, `service/snapshots.py`; 2026-12-24):
  - **The cut:** `cache.view()` takes every listed resource's object references in one lock hold (`CacheView`: objects, NodeFacts objects, counts, warnings, `trimmed`, `server_version`); NodeFacts are parsed later, outside the lock. That is the consistency guarantee (as before, at one pointer per object): stored objects are never changed, an update stores a new object (`apply`, `_swap`, `compact_all`; `trim_object` and `Compactor.compact` never touch their input), and `test_the_cache_never_changes_an_object_once_stored` holds the cache to it.
  - **The stream:** `ObjectOrder` sorts (sort key, reference) pairs (`reduce.drop_label` counts what reduction drops, as `reduce_objects` does); `stream_payload` reduces each object again (defence in depth), serializes it, feeds the line to the id's sha256 and the file, and lets it go. Duplicate keys are reduced together and the smallest text is kept with `build_payload`'s warning. `NodeFactsOrder` does the same by node. The bytes, id, warnings and meta.json equal the previous writer's (`build_payload` plus `write_snapshot` plus the meta rewrite).
  - **Atomic directories:** `write_directory` writes into `snapshots/.partial-*` (fsynced) and renames it to `<id>`; the same id again swaps each file in place, meta.json last (complete throughout); another snapshot under an existing name loses its old meta.json first. A failure removes the partial and leaves the target as it was. `Snapshotter` removes partials older than an hour (`PARTIAL_MAX_AGE_SECONDS`) before each write.
  - **Callers:** `Snapshotter.write(trigger)` (the scheduled loop) keeps nothing and returns meta.json; `Snapshotter.take(trigger)` (assessments, tests) also returns the Snapshot, whose objects are the reduced copies the stream made (`keep=True`, no second pass). `build_snapshot` (remediation packs) streams into the hash only and keeps the copies. The analyzer still gets copies, never cache objects.
- **Cache objects are read-only** for every consumer, in every mode: copy before changing anything. Large-cluster mode shares subtrees between objects, so one write would change many (`tests/service/test_service_compact.py` runs the main readers and checks nothing changed).

## Large-cluster mode (`core.largeCluster`; config.md "Large-cluster mode (core)"; data-formats §1 and §5)

Sized against kubernetes.io "Considerations for large clusters" (retrieved 2026-12-23: "No more than 5,000 nodes", "No more than 150,000 total pods"). `off` is the small-cluster behaviour everywhere; outputs on the existing tests are byte-identical with the mode off.
- **Switch** (`service/largecluster.py`, `LargeClusterMode`): `auto` on at `autoThresholdNodes` (500) Nodes in the cache, off again below 90% (450), as the agent's rule. Counted by the cache listener `CoreService._count_nodes` after every `nodes` list and on Node adds and deletes. `/readyz` `checks.large_cluster` (`api/models.LargeClusterCheck`) and `kubepulse_core_large_cluster_mode`. On: `cache.compact_all()` on a worker thread, then the metadata-only resources relist. Off: every informer relists (`Informer.relist()`, `InformerFactory.relist()`; no failure counted).
- **Cache** (`ClusterCache(large=...)`): after reduction, `service/trim.py` (`trim_object`: Node images and volume lists, Pod `hostIPs`/`podIPs` and container-status runtime fields, `{manager, apiVersion}` managedFields on objects the journal never records; `METADATA_ONLY_KINDS` as metadata) and `service/compact.py` (`Compactor`: bounded pools of strings, ints and subtrees, top-level objects and their own values never pooled). A list that began before the switch is brought into the form at its commit. `cache.trimmed` tracks resources that may hold trimmed objects; snapshots then carry `meta.redaction.large_cluster: true` (`CacheView.trimmed`, read in the same lock hold as the cut).
- **Metadata-only watches:** informers of `METADATA_ONLY_KINDS` (Calico IPAM bookkeeping, Cilium endpoints, identities, nodes) send `Accept: ...as=PartialObjectMetadataList...` / `...as=PartialObjectMetadata...` with JSON as the fallback (`KubeClient.request/watch(accept=)`, passed only then, so clients without the keyword still work); `ingest` gives a `PartialObjectMetadata` its resource's kind in either mode.
- **Snapshot build** (all modes, byte-identical): `reduce_object` copies and redacts env in one walk (`_copy_redacting`); snapshots stream one object at a time ("Snapshots stream" above).
- **Measured** (`uv run python -m kubepulse.service.scale --scale 0.02`, 2% of 5,000 nodes and 150,000 pods, extrapolated per object; tracemalloc heap, a lower bound for RSS; synthetic cloud objects in `snapshot/synthetic.py`): cache 6,077 MiB off, 1,244 MiB on (pods 33.2 KB to 6.5 KB each, nodes 41.3 KB to 11.4 KB, ReplicaSets 24.1 KB to 4.2 KB). Snapshots of 4,620 objects (`--trace-snapshot`, heap peak above the cache, extrapolated linearly; 2026-12-24, on a busy machine, so times vary by about 20%): before streaming, `Snapshotter.take` (`build_snapshot` then `write_cache_snapshot`, which ran `build_payload` a second time) took 6.9 s off and 3.4 s on and peaked at 259 MB and 216 MB, about 12.3 GiB and 10.3 GiB at the full size (`build_snapshot` alone: 8.2 and 6.8 GiB). Streamed: `write` 1.4 to 1.7 s off, 1.3 to 1.5 s on (about 65 to 85 s at the full size), peak 1.7 MiB either way (linear: under 90 MiB; the fixed part is a 1 MiB write buffer and one object, the rest about 150 B per object); `take` (write plus the kept copies) 85 MB off and 72 MB on (4.3 and 3.6 GiB at the full size); `build` 84 and 71 MB (4.2 and 3.5 GiB). The files and ids are byte-identical to the old writer's at that size. Per window at 5,000 nodes: always-on 870 requests off, 578 on (3.47 M points either way); a 12-hour rollout 41.4 M points off, 4.6 M on. The cache fits in about 2 GiB at 150,000 pods with the mode on; a scheduled snapshot adds under 100 MiB, an assessment the copies its analysis reads.
- **Not done:** an assessment (and a remediation pack's snapshot) still holds a reduced, uncompacted copy of every object for the analysis (about 3.6 GiB at the full size with the mode on). Handing the analyzer the cut's references instead needs a test that `prechange.analyze` and the pack builder never change their input (graph-engineer's code; `test_service_compact.py` covers the other readers). Also: incidents parse every pod each 15 s; step mode scores every step start (25,000 at 5,000 nodes). Measure these in the KWOK scale scenario.
- **Tests:** `test_service_trim.py` (rules, the KB lint, trimmed-vs-untrimmed analysis on every KB fixture, S1 and a planted synthetic cluster), `test_service_compact.py`, `test_service_largecluster.py` (hysteresis, settings, end to end over the fake API server, relist, stage commit), `test_service_large_detections.py`, `test_service_scale.py` (`slow`), `tests/snapshot/test_reduce_copy.py`, `tests/runtime/test_runtime_sampling.py`. Snapshot streaming: `tests/snapshot/test_snapshot_stream.py` (against `build_payload` on raw, golden, recorded, duplicate and synthetic input; atomic directories; partials), `tests/service/test_service_snapshot_stream.py` (byte-identical to the previous implementation, kept there as `reference_*`, on the golden data and seeded synthetic clusters, mode off and on; the cut; an update and a delete mid-write; concurrent updates and compaction; immutability; a failed write; the `slow` bounded-memory test, about 1k vs 10k objects), `tests/kb/test_kb_cache_snapshots.py` (every KB fixture through the cache, both modes).

## Events store

Watch `events.k8s.io/v1` Events and persist `{ts, first_seen, type, reason, regarding (object key), note, reporting_controller, count}`. Retain them for `collection.events.retentionDays`. They feed incident signals, pack E items and timeline items, and later `eviction_failures`, `webhook_failures` and `image_pull_failures` (not joined into frames yet; `runtime/`).

**As built** (`service/eventstore.py`, `store/events.py`, revision 0008; data-formats §10; config.md "Events store"; api.md "Events"):
- **Leader only, always on:** `EventStore.run` is the leader task `events-store`. It starts an `Informer` over `events.k8s.io/v1` Events cluster-wide (the generic informers exclude Events) and writes what it receives. The API server keeps an Event for an hour after its last update, so a new leader's first list covers a hand-over. The chart already grants get/list/watch on `events`.
- **One Event version, on the informer thread:**
  - `observe` reuses `incidents.event_from_object`, keeps only the §10 fields, normalises times to whole seconds and runs `scrub_note`. Unparsable Events are dropped and counted.
  - `EventIngest.offer` drops a version that adds nothing to what this term wrote or buffered, coalesces versions of one object, or appends.
  - The buffer holds at most 20,000 objects. When it is full the informer thread waits up to 10 s (back-pressure on the watch), then drops the version (`overflow`); a later relist brings it back.
  - `DELETED` (TTL expiry) is ignored: the row stays.
- **Writer:** batches of 500 after a 0.5 s linger, `merge_events` on a worker thread. A failed batch goes back to the front and is retried with backoff. Losing the Lease stops the informer and empties the buffer.
- **Rows (`store/events.py`):**
  - one row per episode of (regarding, reason, reporting_controller) about one object: a gap over 1 h starts a new row, an occurrence with another `regarding` uid (a StatefulSet pod re-created under its name) never joins the row, and an object already counted stays in its row;
  - `uids` keeps `[count, last]` per Event object, plus its `regarding` uid when it names one (at most 128), so relists and new leaders count nothing twice; rows from before the uid was kept take the first uid that joins them;
  - ids are `e_` plus a sha256 of the key, the creation `first_seen` and the `regarding` uid when known;
  - `event_document` adds `regarding_uid` (the row's newest object's) for the incident controller; the API's KubeEvent model drops it;
  - `note` and `type` follow the newest occurrence.
- **Redaction before storing (`scrub_note`):** the redaction layer's `tokens` and `emails` masks with a fixed `<redacted>` stand-in, plus credential-named keys after a separator (`DB_PASSWORD=`, `?access_token=`). Image digests are protected; IPs and host names stay (packs redact again on the way out). Cut to 1,024 characters.
- **Readers:**
  - `signal_rows(since)` is the incident controller's `events` hook: the §9 Event reasons about Pods and Nodes, newest 10,000;
  - `rows_about(keys, since)` feeds `analysis_inputs` (at most 50; the pack keeps 10);
  - `Store.list_events`, `get_event` and `timeline_events` serve `GET /events`, `/events/{id}` and timeline `event` items (Warning rows at `first_seen`).
- **Retention and health:**
  - `prune` runs in the daily retention job, 10,000 rows per transaction;
  - `/readyz` has `checks.events`, and `loop_problems()` gives `informer:events.events.k8s.io` (stopped or failing) and `events` (5 failed writes);
  - metrics `kubepulse_core_events_*` (api.md "Events").
- **Tests:**
  - `test_store_events.py`: merging, episodes, idempotent relists, reads, retention, migration;
  - `test_service_eventstore.py`: parsing, canaries, buffer, leader task with 410 relist, failed writes, an `Unhealthy`-only `probe_failure` incident, S14 with Events;
  - `test_api_events.py`, and the Events case in `test_service_loop.py`.

## Change journal (`core/kubepulse/changes/`, leader writes)

The contract is data-formats §8 and the configuration is `core.changes`.

- **Hook:** a cache listener (`service/journal.py`, `ChangeRecorder.on_cache_event`), attached before any informer starts. Events of a resource's first list carry `initial=True`; they are the baseline and produce nothing. Compare the **reduced** old and new objects, so the comparison never sees Secrets, env literals or non-allowlisted ConfigMap values.
- **Hidden values:** the cache keeps keyed BLAKE2b digests of the values that reduction hides (env literals, data of ConfigMaps outside the allowlist) beside each object (`CacheEvent.digests`). The key is random per process and never stored, so the journal can see that a value changed without ever holding it. Annotation values and sensitive container flags are hidden by the diff itself (`changes/diff.py`, the `Hidden` sentinel).
- **Record rules:**
  - Any difference in the comparable form produces a record: the reduced object without `status` and without metadata other than labels and annotations.
  - Nodes: labels, taints, cordon and kubelet version.
  - Skipped: objects with a controller ownerReference, the runtime-state kinds in `changes/record.py` `SKIPPED_KINDS`, and ignored annotations (config plus `control-plane.alpha.kubernetes.io/leader`).
- **Manager and actor:** use the managedFields entry this change *touched* (new, or its `time` moved; the newest if several). Otherwise, when exactly one manager's entry vanished, that manager (a removal: `kubectl uncordon` drops the entry `kubectl cordon` wrote for `spec.unschedulable`; the record's `ts` is then the observed time). Otherwise the newest entry. `Attribution.basis` (`touched`, `removed`, `newest`) says which; §8 has no confidence field, so it stays internal. Deletes name no manager and get the actor `unknown`. The actor comes from `controllerManagers`.
- **Summaries:** one rule per field family (`changes/summary.py`), each with table tests. Unknown fields fall back to one `changed: …` line.
- **Diff:** JSON Patch with a `before` value on each op. Hidden ops are `{op, path, key, value_changed: true}`. Set `redacted: true` when reduction hid a value other than an annotation value.
- **Ids:** deterministic (`c_` plus a sha256 of key, uid, op and resourceVersion). The store inserts or ignores, so replicas and leader changes never duplicate records.
- **Leadership:** every replica builds records. The leader's `ChangeRecorder.run` stores them; a follower keeps a 120 s window and flushes it when it becomes leader. If leadership is lost during a write, `run` waits for the write thread, then announces what it stored or keeps the batch.
- **Output:** write to the `changes` table and publish `change.recorded` for `user` and `unknown` records (ids and names only). Retention runs in the leader's daily retention job (`CoreService.run_retention`).
- **Bursts:** a Helm upgrade can touch hundreds of objects in one second. Write in batches (linger 0.2 s, up to 500 records); a failed batch goes back to the front of the buffer and is retried with backoff. Overflow past 100 000 buffered records is counted in `kubepulse_core_change_errors_total{stage="overflow"}`.

## Incident controller (`core/kubepulse/incidents/`, leader only)

The contract is data-formats §9 and the configuration is `incidents`.

- **Inputs:**
  - pod and node state from the cache (container waiting and terminated reasons, node conditions)
  - the Events store
  - agent Leases (silent nodes)
  - runtime detections from the evaluation loop, which runs outside rollouts too, in baseline mode
- **Evaluation:** every 15 s, apply the cause-rule table in order, plus the open, merge, roll-up, link, severity and resolve rules.
- **Rules as data:** keep the rule table in `rules.py` as plain data (signal → type → likely-cause template), with one test per row built from recorded pod and event objects.
- **Evidence packs:** built on demand by `incidents.pack(incident)`, which reuses the remediation pack builder and redaction. Store the item ids with each analysis.
- **Rollouts:** when the incident's node is in an active rollout's upgraded cohort, set `during_rollout` and pass the incident to the RolloutMonitor as a reason.
- **Events:** publish `incident.opened`, `incident.updated` and `incident.resolved`.

**Library as built** (`core/kubepulse/incidents/`, pure; data-formats §9 "Signals", "Grouping", "Lifecycle", "Rollback"):
- `signals.py`: input dataclasses plus parsers from cache objects:
  - `pod_from_object(obj, lookup=cache.get)` (the owner chain to the workload; without the ReplicaSet in the cache, the pod-template-hash suffix gives the Deployment);
  - `node_from_object(obj, agent=, agent_since=)` (from the heartbeat tracker);
  - `event_from_object` (`events.k8s.io/v1`, `v1`, or an Events-store row);
  - `detection_from_dict` (no pandas import);
  - `workload_from_object`.
- `rules.py`: `RULES` (the table as data, one test per row in `tests/incidents/test_incidents_rules.py`), `EVENT_RULES`, `classify`, `describe` (likely-cause text), `CHANGE_KINDS` (which changes can be a row's likely trigger).
- `links.py`: the likely trigger is the nearest linked change at or before `trigger_cutoff` (opening, and the earliest start of the row's own signals plus `TRIGGER_SKEW` = 10 s; `_Entity.starts`, seeded on restore from `reason` trigger refs) of the row's kind and direction: for `unschedulable` a Node record counts only when `narrows_scheduling` (cordon, taint added except the controller's `node.kubernetes.io/unschedulable` mirror, label removed or changed, delete), read from `summary` lines. Linked changes stay evidence (an uncordon is linked, never the trigger).
- `signals.py` `event_observation`: strict hold (`now - ts < openAfterSeconds`); an Event about a pod counts only for that pod (`regarding_uid` vs `PodState.uid`, else `creationTimestamp`); `Unhealthy` ends when the pod is Ready again since the latest failure (or the pod is unscheduled), `FailedScheduling` when the pod is scheduled; the start is `first_seen` only when the episode began inside the window, else `ts`.
- `engine.py`: `IncidentEngine(IncidentConfig.from_settings(cfg.incidents, investigate=..., window_seconds=...))`.
  - `restore(stored)` once per leader term, then `evaluate(now, Inputs(...))` every 15 s in a worker thread.
  - The result holds `updates`: `opened`, `updated` (with `fields`), `resolved`, and `reopened`, which is published as `incident.opened`.
  - It also holds `open` (upsert these each evaluation so `last_signal_at` stays fresh for a restore), `agent_problems` (report them as a finding, never an incident) and `pending`.
  - `now` must not go backwards.
- `rollback.py`: `compute_rollback(change, current=cached_object)` builds the reverse JSON Patch with `test` guards, or the refusal reason. Any op whose `value` or `before` holds the stand-in `"<redacted>"` anywhere is refused, because an annotation-only map removed whole renders that stand-in without `diff.redacted`.
- `pack.py`: `build_incident_pack(incident, redactor=, max_context_tokens=, events=, pods=, nodes=, changes=, detections=, objects=, workload=, log_templates=, findings=, kb_entries=)`. Call it through `asyncio.to_thread`. Store `pack.stored()` with the analysis.
- **Planned maintenance** (`engine.py` `_follow_maintenance`; §9 Lifecycle "Planned maintenance"; option A, 2026-12-22: tag and lower, never suppress):
  - decided at opening (and at a re-open when none is set or the set one has ended). The incident's nodes (the node; every `affected.nodes`; for pods that never got a node, the node of the likely-trigger cordon; never `cluster`) must each hold a cordon record (`links.is_cordon`) at or before the start of the row's own signals (no skew), at most `incidents.maintenance.maxAgeHours` old, made with a human-operated tool (actor `user` and the manager matching `incidents.maintenance.humanManagers`, case-insensitive globs, default `kubectl*`, `k9s`, `Lens`, `OpenLens`, `kubernetes-dashboard`: a positive list, so autoscalers, Karpenter, draino, medik8s, kured and repair agents fail safe to full severity; review 2026-12-22 M1), or by any manager for a node in either cohort of the watched rollout (`ActiveRollout.nodes`), not ended (`links.ends_cordon`) more than `openAfterSeconds` before. Refused when the node already failed at or before the cordon (`_failing_before`: Ready not True, any other condition True, a silent agent, by `lastTransitionTime`/`agent_since`). A node uncordoned now with no end record is not counted;
  - records: the linked-change inputs (heads now carry `actor`) plus `Inputs.node_changes(node_key)` (core: `Store.list_changes`, newest 100; errors count `stage="node_changes"` and tag nothing), called at opening only. The trigger is picked again after the decision when it linked a new cordon, so the likely cause never flips after the opening evaluation (nit 6);
  - `Maintenance` (`model.py`) is kept for the incident's life (`during_maintenance` is derived from it); `nodes` holds every node checked at opening (stored; an old row reads as `[node]`); `until` is the earliest end among `nodes` (the end record or the first evaluation that sees the node uncordoned or gone), quiet evaluations included (`incident.updated`, fields `maintenance`);
  - each evaluation's severity is `_lower`ed while `_capped` (until `until + openAfterSeconds`; lifted earlier once `affected.nodes` leaves `maintenance.nodes`, after `since + maxAgeHours`, or while the watched rollout holding one of the nodes recommends pause or investigate: `ActiveRollout.recommendation`, from the rollout row), and the peak is kept, so a problem that outlives the maintenance rises to the rule's severity; the cordon is linked as context; the likely cause ends in `(during planned maintenance on <node>)`;
  - store revision 0012 (`incidents.during_maintenance`, `incidents.maintenance`), `GET /incidents?maintenance=true|false`, SSE `during_maintenance` on the three incident events. The agent's upgrade window is not a source (see §9).
- Tests: `tests/incidents/test_incidents_{engine,rules,rollback,pack,maintenance}.py` with `tests/incidentfixtures.py`. They cover recorded S14 A and B and S15 (and its control), the debounce, resolve and re-open, grouping, the agent problem, network, severity, restore, determinism, redaction canaries and planned maintenance.

**Incident controller as built** (`service/incidents.py`; data-formats §9 "Core"; api.md "Incidents"; config.md `incidents`):
- `IncidentController` is built by `CoreService`. Its leader task is `incident-controller`, spawned only when `incidents.enabled`. It evaluates every 15 s, and all of each evaluation runs on one dedicated worker thread: reading the inputs, `engine.evaluate`, and the store writes.
- **Store:** it depends on the `IncidentStore` Protocol, which `store.repo.Store` satisfies.
  - Tables (revision 0006): `incidents`, `incident_triggers` and `incident_links`. Links hold changes, findings and analysis ids, with a position.
  - `save_incidents` writes only the differences, and `touch_incidents` updates `last_signal_at` alone.
- **Leader terms:** `start_term()` makes a fresh engine and change cache. The term's first evaluation restores from `incidents_for_restore` (open incidents, plus those resolved within `resolveAfterMinutes`). Nothing is evaluated until that read succeeds. Two open rows for one entity (an old leader's late write) keep the most recently opened one; the others are saved as resolved and announced. Each term has a stop `threading.Event`, set in `run()`'s `finally` (and by the next `start_term`/`close`) and checked before the restore's writes, `_persist` and the agent findings, so a round still on the worker thread stores nothing after the Lease is lost (`idle`). `run()`'s `finally` also zeroes `kubepulse_core_incidents_open` for every type (they start at 0 too).
- **Time:** `now` is clamped to `max(clock, previous evaluation)`, so a clock stepped back (NTP) never reaches the engine's backwards check.
- **Each evaluation:**
  - Every update and every open incident is upserted. A doc whose fingerprint (without `last_signal_at`) is unchanged gets a touch only.
  - If a write fails, its updates stay pending, merged per incident (`_Pending`: latest document, first opened/reopened, final state, merged `fields`); they are written, then published, at the next evaluation. At most 10,000 incidents; still-open ones are dropped first (rewritten from `result.open` anyway).
  - SSE data carries ids, names and kinds only (`event_data`).
- **Inputs:**
  - from the cache: pods with their owner chain, nodes, and lazy workload availability;
  - agent state from the heartbeat tracker; `agent_since` is the last renewal plus that node's own silence threshold (`AgentStatus.threshold_seconds`, from its Lease's `leaseDurationSeconds`, which large-cluster mode scales; 3 × `heartbeatSeconds` only when the status has none) (`agent_state`; `test_a_silent_agent_is_silent_since_its_own_lease_threshold`, a 168 s Lease). With `agent.enabled` the round is `idle` until `heartbeats.listed` (or a failure before it); while `heartbeats.failure` is set every agent is `unknown` (only `node_down.no_agent` accepts it) and agent findings are not synced;
  - from the store: detections of the last 3 windows at or above `investigate`; change records from the term's `LinkChanges` (`service/linkchanges.py`): only the windows `[t − lookback, t]` of the engine's open times (`IncidentEngine.open_times`) plus `[now − lookback, …)`, read incrementally by `Change.seq` (`Store.change_heads_since`), in full by `ts` at the term's first round, every 5 minutes and when the max seq went back (`change_heads_between`), slim heads only (no diff), at most 20,000; `open_finding_refs`; and the newest rollout in phase `Watching`.
  - `latest_change` catches store errors itself and counts them (`stage="latest_change"`).
  - Events: `events=EventStore.signal_rows` (rows of the §9 Event reasons about Pods and Nodes active in the last `openAfterSeconds` + 15 s). Event triggers name the stored Event id (`GET /events/{id}`).
- **Agent problems** become findings with kb_id `kubepulse-agent-silent`, phase `runtime` and `assessment_id` null, through `Store.sync_runtime_findings`. They are rewritten only when (node, since, detections) changes, or when a term starts. With `incidents.enabled: false`, `CoreService.run_retention` (term start, then daily) calls `retire_agent_problems` to resolve leftovers.
- **Reads:** `incident_detail` gives `GET /incidents/{id}`. Linked changes get `rollback_for`: `compute_rollback` against the cached object, refused with "the object no longer exists" when the synced cache lacks it, and annotated as unchecked before the cache syncs.
- **`/readyz`:** `checks.incidents`; `incidents` appears in `checks.loops.failing` after 5 failed evaluations. Retention: `prune_incidents(incidents.retentionDays)` runs in the daily job.
- **Tests:**
  - `test_service_incidents.py` (with `incidentcore.Replica`): S14 and S15 replays, the agent-problem finding, a leader change with no early resolve, enabled false, store errors, a failed restore and write, and an NTP step back;
  - `test_service_incident_changes.py`: a long-open incident under heavy change traffic (rows read per round, late records linked, restore), the windows, out-of-order commits, seq going back, the cap; `tests/store/test_store_change_heads.py`;
  - `test_service_incident_terms.py` (`Replica(agent=True)` for the Lease cases): late rounds after the term ends, duplicate open rows on restore, Lease listing and failures, pending merges and the cap, the open gauges, agent finding evidence and retirement;
  - `test_store_incidents.py`, `test_api_incidents.py`, and the incident cases in `test_service_loop.py`.
- **Incident analyses** (track I4; api.md "Incident analyses"; llm-remediation skill): `CoreService.analyses` (`remediation/analysis_jobs.py`) runs them on the replica that accepted the POST, with `analysis_inputs` (store plus cache) building the pack inputs. Store revision 0007: `analyses` and `provider_calls.analysis_id`; the analysis id joins `incident_links` in the start transaction, and `save_incidents` never drops analysis links (the controller does not know about jobs). With `incidents.explain: auto`, `CoreService._incident_event` wraps the controller's publish and starts one analysis for a high or critical incident without one. Start-up and daily sweeps, stop and retention follow the remediation jobs.
- Not built yet: passing incidents to the RolloutMonitor as reasons.

## Controllers (leader only)

| Controller | Trigger | Work | Status writes |
|---|---|---|---|
| UpgradeAssessment | Create; spec change; `rerun` annotation; schedule | Snapshot → `prechange.analyze` (in a thread pool) → upsert findings (stable ids; resolve findings that disappeared) | phase, summary, topFindings, conditions, observedGeneration |
| RolloutMonitor | Create; auto-detect (node kubelet versions diverge, or static-pod image changes) | Build the RolloutContext, then every `windowSeconds` call `runtime.evaluate(window, context)` → detections → recommendation with hysteresis | phase, cohorts, currentStep, recommendation, conditions |
| Remediation jobs (the exception: they run on **any** replica, the one that accepted the POST; every replica has the cache, limits are counted in the store, and stale jobs are failed as `interrupted`) | API request; optional auto for new `critical` findings (not built) | `remediation.engine.suggest(...)`, which builds the pack and runs the validation chain (`remediation/jobs.py`) | store only, plus SSE `remediation.updated` |
| Runtime evaluation (always on) | Every `intelligence.runtime.windowSeconds` | `runtime.evaluate(window, None)`: rules and baseline-mode detectors over every node and workload → detections. While a RolloutMonitor runs, its own evaluation also covers step and cohort modes; deduplicate by (detector, entity, window) | store only, plus SSE `detection.created` |
| Incident analysis jobs | API request; automatic for new high or critical incidents when `incidents.explain: auto` | `remediation.analyze_incident(pack)`, then rollback computation and `remediation.validate(...)` per action | store only, plus SSE `analysis.updated` |

- Write status through the status subresource, retrying on conflict.
- Controllers stay idempotent: reconcile the desired state, never "do once".

**RolloutMonitor as built** (`service/rollouts.py`; crds.md "How core runs it"; api.md "Rollouts"):
- `NodeHistory` is a cache listener on every replica (attached before informers start). It keeps a **change log**, never full snapshots (review M3, data-formats §5 "Core's node history"):
  - a baseline (every node) plus one entry per tracked change of one node, stamped with the event time and clamped so it never goes backwards;
  - first lists build the baseline once: while they arrive it is the live state, copied once when the first change comes, so start-up is O(N), not a sort per event;
  - `timeline()` hands the builder a `runtime.rollout.NodeTimeline`, and `build_rollout_context` walks only the nodes each entry changes: O(nodes + changes) per window. `snapshots()` materialises the full list (tests only);
  - bounds: 2 h; the pin (an hour before the watched rollout's start) reaches at most `MAX_PIN_SECONDS` (24 h) back, after which stored steps are carried as after a restart; older entries fold into the baseline; at most `MAX_SNAPSHOTS` (100,000) entries.
  - **Labels** (2026-12-23; crds.md "Cohorts from node labels", data-formats §5 "Core's node history", Labels): the history also listens to RolloutMonitor events and keeps per node only the values of the label keys some monitor's `spec.cohorts.upgradedSelector` names (`NodeState.labels`; none without such a monitor, so a label change then adds nothing). When the key set changes, `_rekey` rewrites the baseline, every entry and the live state (O(entries), no new entry): keys no longer named are dropped, newly named keys take each node's current value from `node_labels` (core: `cache_node_labels` over the cache), so a node already labelled when core learned the key matches throughout and gets no step. A selector that does not parse names no key.
  - At 2,000 nodes × 6 transitions: 4.3 MB and 0.5 s per build (it was 196 MB, with a cubic build). `tests/service/test_rollout_history_scale.py` holds the bounds as operation counts (Python calls via `sys.setprofile`, 500 vs 2,000 nodes must grow under 6x) and `tracemalloc` bytes, never wall-clock times; `tests/runtime/test_runtime_rollout_equivalence.py` checks the builder and the history against the old snapshot walk (`tests/rolloutreference.py`) on random histories and event streams.
- `RolloutTracker` is driven by `DetectionLoop` each window: `plan` (event loop: monitors in the cache, rows in the store; one rollout at a time, newest wins, older ones `Superseded`, a deleted monitor `MonitorDeleted`), `context` (the loop's one worker thread: `engine.build_context`), then the window is scored with the context instead of the always-on call, then `apply` (store row, steps and one recommendation per window, monitor creation in autoDetect mode, status patch, SSE, metrics).
- Auto-detected and stored rollouts pass their stored id, versions and start as the `RolloutSpec`, so restarts and leader changes rebuild the same context. After a restart, stored steps older than the new history go in as explicit step events.
- **Upgraded selector** (`plan`): the watched monitor's `spec.cohorts.upgradedSelector` (any origin) goes into `RolloutSpec.upgraded_selector` every window (`cohort_selector`); one that does not parse is ignored with one warning per (monitor, selector), naming the monitor only. With a selector, `_stored_target` does not pass back a stored `to_version` that the stored `from_version` is on (the observed versions of a rollout without a target), so a later kubelet change still becomes the target. The id is unchanged (it never hashes the spec's content), so editing the selector keeps the rollout. Tests: the "cohorts from node labels" section of `test_service_rollouts.py` and `test_service_rollout_labels.py` (history label tracking, backfill, key removal, memory).
- **Never a second monitor for a stored rollout** (review M1): in autoDetect mode, a detected start inside any stored rollout's span (`[started_at − 1 h, ended_at or now]`, any origin or phase) is ignored, so deleting a user's or core's monitor ends that rollout for good. Review 2026-12-18 M2: once nothing is watched the history keeps 2 h, so a slow rollout's later node looks like a new start; `RolloutPlan.continues` holds the (from, to) of the newest stored rollout when it is `Aborted` (`MonitorDeleted`/`Superseded`) and has no `settled_at` (revision 0009), and a detected start with the same versions (`same_upgrade`) is ignored. `_continued` marks `settled_at` once `NodeHistory.settled_on(to)` (the End rule) has held through `endGraceMinutes`, so the continuation has ended by then.
- **Ids from name and uid** (review M2): a user monitor's id is a sha256 over the literal tag `spec` (not the spec's content: editing the spec keeps the id), its name and `metadata.uid` (`creationTimestamp` without one). A new monitor under an old name is a new rollout; nothing is ever deleted on save (the old reset path is gone). Stored old-style ids (name only) keep loading from the row or `status.rolloutId`.
- **409 on create** (review m2): GET the object; adopt it only with the `managed-by: kubepulse-core` label, `status.rolloutId` empty or this rollout's, and no `metadata.deletionTimestamp`, storing its uid; else try the 8-hex-digit name once; if that is taken too, warn once and track in the store only for the process's life.
- Hysteresis state is stored with the rollout and restored at the first scored window of a leader term. Status repair: a failed patch is repeated next window; a finished row whose monitor says otherwise is re-patched.
- Tracking runs without a metrics store (phase, kind, steps, cohorts; no recommendation). Tests: `tests/service/test_service_rollouts.py` (fake API server, cache fed on the synthetic grid, frame extractor), `test_api_rollouts.py`, `test_store_rollouts.py`.

**Detection loop refits** (`service/detections.py`; data-formats §5 "Fit history"; detector-plugin skill):
- A due refit asks `engine.fit_plan(len(nodes))` for the fit step and features, and the extractor (built with `nodes=node_names`) queries in node batches when one answer would pass its 4 MiB budget. The history is dropped before the window's frame is read.
- Each leader term gets a new stop `threading.Event`, set in `run`'s `finally` and by `close`; `Interrupted` from a refit ends the window as `idle` without counting a failure.
- At a term's first scored window, `Store.flag_sources` (detections of the last history at or above `investigate`, newest first, at most 500,000) goes to `engine.restore_flags` on the worker thread; a due refit is held back until that read succeeds.
- `/readyz` `checks.detectors` adds `feature_errors` (the window's failed feature queries) and `fit_step_seconds` (api.md).
- The loop's extractor is typed as `features.FrameSource` (`extract(start, end, *, step, features, stop)` and `errors`). `FeatureExtractor` and every test fake follow it, and `test_every_fake_extractor_follows_the_frame_source_protocol` checks the fakes' signatures, so drift fails a test instead of hanging the loop tests (review B1). Polling tests use `eventually(...)` with a deadline.
- Failures the loop survives log a warning with the exception class only, and the traceback at debug (`_failed`).
- The timeline's detection episodes are computed in SQL (`repo.episode_starts`: `LAG()` per episode key, epoch seconds per dialect), newest first under `limit`, with no row cap.

**DNS outages: store address and late windows** (S5, kind, 2026-12-22: CoreDNS NXDOMAIN on every node; core skipped 51 of 58 windows because it looked up `kubepulse-vm.kubepulse-system.svc` per query; config.md "Reaching the metrics store" and "The evaluation loop"; data-formats §5 "Late windows"):
- **Store and provider address** (`service/address.py`; `collection.storeAddress`, `remediation.provider.address`): `EndpointAddress` is a client's `route`, asked per request, off the event loop. `StoreAddress` (`service/storeaddress.py`) is the `PromqlClient`'s and `ProviderAddress` (`service/provideraddress.py`) the model provider client's; each only adds its metric and its error. Core keeps one of each for its whole life, so a provider rebuilt by a runtime override keeps the last good DNS answer. `auto` plus a `<name>.<ns>.svc[.<domain>]` host: the Service's ClusterIP from the cache when it serves the URL's TCP port. Otherwise DNS resolved by core, keeping the last good answer for `maxStaleMinutes` and re-asking at most every 30 s while it fails. Headless Services use DNS: EndpointSlices are never collected (data-formats §1).
- **Only the TCP address changes:** `promql._connection` points `http.client`'s `_create_connection` hook at the route, so the Host header, SNI, the certificate check and `--metrics-auth-dir` stay the URL's. The provider client does the same through httpx's public API (`llm-remediation` skill, "Route").
- **Reporting:** `/readyz` `checks.metrics_store.address` `{mode, stale_seconds}` (never an address), plus `kubepulse_core_metrics_store_address{mode}` and `..._dns_failures_total`. The provider has only `kubepulse_core_provider_address{mode}`: `/readyz` does not cover it.
- **Late windows** (`DetectionLoop`, `intelligence.runtime.backfill`): a `skipped_metrics_store` window is kept as a `KeptWindow` (its clock time, rollout context and pending restore), bounded by `maxMinutes` and `maxWindows`. The next window replays the kept ones oldest first through the same `_score(..., late=True)` before the current one. A store failure in the replay stops it and skips the current window without querying again; any other failure drops that window (`..._late_windows_dropped_total{reason}`). A term starts empty.
- **Late detections** keep their window `ts` and get `late: true` and `evaluated_at` (revision 0013).
- **Rollouts:** `RolloutTracker.record_late` stores the late recommendation row and hysteresis. The current `apply` announces the net change once, with the last late recommendation when the current window is not scored. A stored hysteresis is restored once per round (`ReplayResult.restored`).
- **Incidents:** `Store.recent_detections` reads late detections by `evaluated_at`. `detection_observation` keeps a late one active from `evaluated_at` and starts it at `ts`. `_track` starts a track at its earliest observation, and its detection trigger is that one.
- **Providers:** `FeatureExtractor.extract` samples them before an unreachable store raises, so late windows have `agent_silent` and `drain_state`.

**NodeReport fallback** (S5, kind, 2026-12-23, run `token-fault-2`: core reached the store by ClusterIP and scored every window, but the agents' otelcol sidecars write to `kubepulse-vm.kubepulse-system.svc` by name, failed with `no such host` and queued, so `rules` flagged `probe_dns_success` for 3 windows and then nothing for 7 while the ratio stayed 0; config.md "The evaluation loop"; data-formats §5 "NodeReport fallback"; api.md "Runtime detections"):
- **Source** (`service/probereports.py`): `ProbeReports` is a cache listener on every replica (attached in `CoreService` next to `NodeHistory`). It keeps per node the `reportedAt` and the three probe ratios of recent NodeReports (at most 128, 15 minutes before the newest); relists count once, `DELETED` forgets the node, reports without a usable `reportedAt` are counted in `malformed` and ignored. `window_values(end, span)`: each report stands from `reportedAt` until the next one, at most `max_age_seconds(agent.reportSeconds, agent.heartbeatSeconds)` = report + 2 × heartbeat (80 s) after it; the value is the time-weighted mean over the covered part of the window, only when at least half is covered.
- **Loop:** `DetectionLoop(fallback=core.probe_reports)` passes it to its `FeatureExtractor` only with `intelligence.runtime.nodeReportFallback` (default true); `self.fallback` is None otherwise. The extractor fills store gaps (runtime library, detector-plugin skill "Feature sources"); the engine scores filled rows, never fits them, and marks the detections (`contributing_signals[].source: "nodereport"`, a second explanation sentence). The API's `DetectionSignal.source` serves it (null otherwise).
- **No double detection:** ids do not include the source; a window scored from reports is not re-scored when the queued samples arrive, and if it were, `add_detections` keeps the first row (`test_late_store_data_for_a_filled_window_never_adds_a_second_detection`).
- **Reporting:** `/readyz` `checks.detectors.fallback` `{enabled, filled: {feature: nodes}}` (the last scored window's fills at its own end, from the frame's `FilledRows`), and `kubepulse_core_feature_fallback_total{feature,source}`, counted once per scored window.
- **Tests:** `tests/service/test_service_probereports.py`, `tests/service/test_service_fallback.py` (the S5 sequence through the real loop, engine and extractor; fits never see filled points; the switch off reproduces kind; late store data; core's wiring), `tests/runtime/test_runtime_fallback.py`, helper `tests/probefallback.py`.
- **Tests:** `test_service_storeaddress.py` (S5 DNS failure, fallbacks, stale answers, TLS via openssl, `/readyz`), `test_service_provideraddress.py` (the same rules through the provider client, core's wiring), `test_service_late_windows.py` (order, markers, bounds, terms, the incident input), `test_windows_scored_late_after_a_store_outage_give_the_same_recommendations` in `test_service_rollouts.py`, `tests/incidents/test_incidents_late.py`, and the 0013 tests in `test_store_detections.py`.

## The fixer (`core/kubepulse/fixer/`; ADR-0011, crds.md "RemediationFix", config.md "Approved fixes")

A separate process (`kubepulse fixer`), and the only one that writes to workloads. It shares code with core and nothing else: no store, no metrics store, no provider.

- **`decide.py` is the design.** Its docstring holds the decision table, and `test_fixer_decide.py` reads that table: a rule without a row, or a row without a case, fails. Change the table first.
- **Pure:** `model` (parsing; `plan_hash`, which core must import), `allow` (the flags), `fields` and `revision` (the undo of single fields and of a pod template), `change` (both behind one interface), `owners` (`managedFields`), `privacy` (what may be stored; what may be shown of an API server's message).
- **Input and output:** `api` (every request it can send, once, pinned to a resourceVersion, never without the Lease), `loop` (one step per round), `metrics`, `health`, `run`.
- **Safe because of the order** in `loop._write`: dry run, store the intent and the undo, send once, store the result. The stored objects hold everything; a restart loses only times and numbers of tries.
- **Traps:**
  - The Kubernetes client sends a JSON patch as such only when the body is a list. The HTTP library repeats GETs after a broken connection, but no PATCH (`test_fixer_api.py`).
  - The API server's JSON patch passes a `test` for null when the key is absent, and a typed API drops nulls and empty maps. `status` is replaced with an `add`, because a merge patch would drop the nulls of an undo.
  - A stored status is compared with what was sent: Helm never upgrades a CRD, and an older one silently drops new fields.
  - Core's metrics live in the default registry. The fixer has its own, or its pod would report `kubepulse_core_leader`.
- **Tests:** `tests/fixerfake.py` has the fake API server, the clock and `Bench`, which plays core and the person. `test_trouble_at_any_single_request` stops the process or breaks the connection at every request of a whole fix, one after the other.

## The fix controller (`core/kubepulse/fixes/`; ADR-0011, data-formats §11, api.md "Fixes")

Core's side of a fix: the plan, a person's approval, the verdict and the request for the undo. It never writes to a workload, only its own RemediationFix objects.

- **`follow.py` is the design.** Its docstring holds the table of what comes next in each state. Change that table and "The record and the resource" (data-formats §11) first.
- **Pure:** `refusals` (who may ask for what, in the order of api.md), `follow` (the next state, and what the resource has to hear), `resource` (the RemediationFix), `verify` (one row per signal), `verdict` (hold times, the early undo, the last word), `record`, `policy`.
- **Not pure:** `controller` (rounds every 2 s on the leader, decisions on any replica), `watcher` (reads the signals every 10 s), `scene` (what they are read from).
- **One transaction per decision:** `Store.change_fix(fix_id, decide)` gives `decide` the stored facts and takes a `Change`, or it raises `JobRefused`. Never read, decide and write in separate steps: another replica can approve in between.
- **Stored first, sent afterwards:** approvals, verdicts and undo requests. After a crash the next round sends what the resource does not have yet.
- **The approve route is the only caller of `approve`.** `test_only_the_approve_route_may_approve` and `test_the_fix_controller_touches_only_its_own_resources` read the code for that.
- **Nothing waits for ever.** When it is the fixer's turn (`follow.owes`) and it does not answer, the fix becomes `undo_failed` after 5 minutes without a fresh Lease, or after 25 with one. The time counts only while core sees the cluster. A fixer that comes back finishes what was decided, also for a record that has ended (`_look_after_the_rest`): an undelivered verdict is sent, and a change whose failure a person has acknowledged stays.
- **The task `fixes` always runs on the leader.** While the feature is off it only ends what is open, without a request to the API server.
- **Tests:** `tests/fixcore.py` has the bench: core's controller, a real store, the real fixer and a fake API server that refuses what the CRD's rules and core's RBAC refuse, on a clock that jumps. `tests/api/test_api_fixes.py` runs the whole service with the fixer on the real clock.

## Store (SQLAlchemy 2, Alembic)

| Table | Holds |
|---|---|
| `findings` | id, kb_id, phase, severity, object key, field, evidence JSON, message, sources, first_seen, last_seen, resolved_at, assessment_id |
| `assessments` | Assessment runs and their status |
| `rollouts`, `rollout_steps` | Rollout monitors and their steps |
| `detections` | Runtime detections |
| `recommendations` | Recommendations over time |
| `remediations` | Suggestions with their validation reports |
| `provider_calls` | Audit log of LLM calls |
| `events` | Persisted Kubernetes Events (revision 0008): one row per episode, with per-object counts |
| `snapshots` | Snapshot metadata (payload on the PVC) |
| `settings_overrides` | Values set through the API |
| `audit` | Settings changes and other audited actions |
| `changes` | Change records (data-formats §8), indexed by object key and time |
| `incidents`, `incident_triggers`, `incident_links` | Incidents with their triggers and linked changes and findings |
| `analyses` | Incident analyses with per-action validation reports |

- Run SQLite in WAL mode with a single writer task. Postgres goes through the same models.
- Each migration has an upgrade test, and `alembic upgrade head` runs at start-up under the leader.

## API (FastAPI)

- One router per resource group. Auth is a dependency (`none`, `token` or `oidc`); write routes require write permission.
- Pagination uses opaque cursors (base64 of the last sort key). Errors use problem+json handlers.
- Response models are the pydantic models generated from the specs, and the OpenAPI document is checked in CI against `docs/specs/api.md`.
- SSE: an in-process broadcaster with a 10-minute ring buffer and event ids. A non-leader replica relays events from the leader through store polling (simple) or through Postgres `LISTEN`/`NOTIFY` (when using Postgres).

**Settings, workloads, about and readiness as built** (Phase 4 API track; api.md "Settings", "Workloads", "About", "Readiness"; config.md "Runtime overrides"):
- **Overrides** (`service/overrides.py`, pure): `WRITABLE_KEYS` is config.md's table, in order (`test_the_writable_table_matches_config_md_in_order_and_applies` parses the spec). `live` keys: `incidents.explain`, `remediation.mode`, the provider's model and request params, grounding, `redaction.mask` (only adds), limits. `restart` keys: thresholds, hysteresis, the detector list, the incident timers. Validation merges into the file's tree and loads it with `Settings` (`extra="forbid"`, cross-field rules); a runtime key also builds `RuntimeEngine.from_settings` (the registry). Errors name the key, never the value.
- **Start-up** (`serve.build`): `OverrideState(file_settings, store.settings_overrides())` resolves one key at a time in key order and rejects what fails, then `CoreService(state.settings, ..., overrides=state)`. The mounted-file checks use the file's values, so an override never stops start-up.
- **Every replica** re-reads the overrides every 10 s (`settings-overrides` task; `CoreService.reload_settings`) and applies `live` changes through `RemediationJobs.reconfigure` and `AnalysisJobs.reconfigure` (`refresh_providers` rebuilds the shared provider in place for a new model or timeout; injected test providers are never rebuilt). `restart` keys keep what start-up applied and show `pending_restart`.
- **PUT** (`CoreService.update_settings`, under `_settings_lock`): `check_change` (worker thread), the key-file rule for `remediation.mode`, then `Store.save_settings_overrides` writes the rows and the `settings.update` audit action in one transaction (revision 0010, values wrapped as `{"v": value}`), then SSE `settings.changed` when a stored value changed. 400 `setting-not-writable`, 422 `invalid-settings`.
- **Workloads** (`service/workloads.py`, pure plus `WorkloadReader` over the cache): six kinds, top-level only in the list; `status` first match wins; pods count for every controller in their chain (`pod_chain`, with the pod-template-hash guess); condition messages go through `eventstore.scrub_note`. The route runs the reader on a worker thread, then adds `open_finding_counts_by_object` and `open_incident_counts_by_entity` for the page's keys. No risk or log-template trends yet (no data).
- **Cluster map** (`service/clustermap.py`, api.md "Map"): `build_map(MapInputs)` is pure and states what objects say; causes come only from the stored incidents and findings (`read_inputs`). Order matters: budgets before the rest, because they decide which pods are `blocked`. `MapService` builds on its own thread, on request only, shares a running build and reuses the answer. The body is ready bytes: a revision (hash without `generated_at`) as weak ETag, gzip made once per answer. Never in it: a Secret's name, env values, volumes, images, container or condition messages (`CANARY` in `tests/mapfixtures.py` sits in each of those). Every list has a limit, with the rest counted in `omitted`. Measured with `python -m kubepulse.service.scale --map-only` (2026-12-27, Azure D8as_v6): 5,000 nodes and 150,000 pods build in 1.8 s with large-cluster mode on (2.2 s off); the largest answer is 32 kB compressed (60 nodes, 1,500 pods). Targets: 3 s and 300 kB.
- **About** (`api/views.about_view`): the settings in effect; `endpoint_of` keeps scheme, host and port; `commit` from `KUBEPULSE_COMMIT` (core/Dockerfile `ARG COMMIT`, passed by `hack/images.sh`).
- **`/readyz`** serves the checks as built; `api/models.ReadinessChecks` only types the OpenAPI document, and `tests/api/test_api_readiness.py` holds each model to exactly the fields its `report()` returns.
- **Series:** probe ratios use `avg_over_time(...[{s}])` with `{s}` = `max(step, 30s)` (`RangePlan.span`); `probe_failure_rate:<probe>[:<reason>]` divides `increase(kubepulse_probe_failures_total)` by `increase(kubepulse_probe_attempts_total)` over `{w}`.
- **Tests:** `tests/service/test_service_overrides.py`, `test_service_workloads.py`, `tests/store/test_store_settings.py`, `tests/api/test_api_settings.py`, `test_api_workloads.py`, `test_api_about.py`, `test_api_readiness.py`, and the two settings and workload cases in `test_service_loop.py`.

## Self-observability

- **Metrics:** `kubepulse_core_informer_events_total{resource}`, `kubepulse_core_reconcile_seconds{controller}`, `kubepulse_core_jobs{state}`, `kubepulse_core_leader`, `kubepulse_core_metrics_query_seconds`, `kubepulse_core_store_seconds`, `kubepulse_core_map_build_seconds`, `kubepulse_core_changes_recorded_total{op,actor}`, `kubepulse_core_change_buffer`, `kubepulse_core_change_errors_total{stage}`. Detection loop (`service/detections.py`; api.md "Runtime detections"): `kubepulse_core_detector_windows_total{result}`, `kubepulse_core_detections_total{detector}`, `kubepulse_core_feature_fallback_total{feature,source}` (NodeReport fills per scored window). Rollouts: `kubepulse_core_rollouts_active`, `kubepulse_core_recommendation{rollout_id,action}` (watched rollout only; removed when it ends), `kubepulse_core_rollout_windows_total{result}`. Remediation (`remediation/metrics.py`): `kubepulse_core_remediation_jobs_active{state}`, `kubepulse_core_remediation_jobs_total{result}` (valid, invalid, insufficient_context, failed), `kubepulse_core_provider_requests_total{provider,outcome}`, `kubepulse_core_provider_request_seconds{provider}`. Incident analyses (`remediation/metrics.py`): `kubepulse_core_analysis_jobs_active`, `kubepulse_core_analysis_jobs_total{result}` (ok, insufficient_context, rejected, failed), `kubepulse_core_analysis_seconds`, `kubepulse_core_analysis_tokens_total{direction}`, `kubepulse_core_analysis_cost_usd_total` (0 until a price table exists). Incidents (`service/incidents.py`): `kubepulse_core_incidents_open{type}`, `kubepulse_core_incident_evaluations_total{result}` (ok, idle, error), `kubepulse_core_incident_evaluation_seconds`, `kubepulse_core_incident_updates_total{kind}`, `kubepulse_core_incident_errors_total{stage}`. Events store (`service/eventstore.py`): `kubepulse_core_events_ingested_total{via}`, `kubepulse_core_events_deduped_total{stage}`, `kubepulse_core_events_dropped_total{reason}`, `kubepulse_core_events_rows_written_total{op}`, `kubepulse_core_events_stored_rows`, `kubepulse_core_events_pruned_total`, `kubepulse_core_events_buffer`, `kubepulse_core_events_errors_total{stage}`. Large-cluster mode (`service/largecluster.py`, `service/cache.py`): `kubepulse_core_large_cluster_mode` (0/1), `kubepulse_core_cache_compactions_total{result}`, and `kubepulse_core_informer_relists_total{reason="requested"}` for the relists a switch asks for.
- **Event loop:** `kubepulse_core_event_loop_lag_seconds` (how late the loop ran a 250 ms timer), `kubepulse_core_event_loop_stalls_total` (blocked over 1 s; the watchdog logs where the loop thread is, as `path:function:line` only), `kubepulse_core_gc_pause_seconds{generation}`, `kubepulse_core_log_records_dropped_total` (`service/loopwatch.py`, `service/logs.py`).
- **Logs:** structured JSON with request ids and controller keys. Never log object specs that may contain sensitive data. Records go through a bounded queue to one writer thread, so a stalled stderr never blocks the loop (records are dropped and counted instead). `httpx`/`httpcore` stay at WARNING.

## Never block the event loop

Every probe, API request and SSE stream shares one asyncio loop; `/healthz` on kind once missed its 3 s timeout. Rules, each covered by `tests/service/test_service_loop.py` (a slow fake per candidate; `/healthz` must answer within 200 ms):

- Store calls, file I/O, PromQL (`urllib`), snapshot building and diffing, pack builds, validation, analysis and TLS context loading go through `asyncio.to_thread` (a 32-thread default executor). Health pings (store, metrics store) use their own two threads; the metrics-store ping runs in a background loop and `/readyz` only reads its result.
- The cluster cache does reduction, digests and list comparisons **outside** its lock; the lock covers map updates only, because `/readyz` and the heartbeat loop read the cache on the loop.
- Anything new that can take more than a few milliseconds of CPU or wait on I/O gets the same treatment and a slow-fake test.
- The loop tests' timings (`assert_healthz_fast`, the `/readyz` probe bound) subtract the garbage-collection time measured during each sample (`GcPauses`, a `gc.callbacks` hook): a stop-the-world collection stalls the client too and is not a blocked loop. Every other delay still counts, so the bounds stay as they were.

## Testing

- **Where tests live:** `core/tests/<package>/` mirrors `core/kubepulse/<package>/` (`service/`, `store/`, `api/`, `incidents/`, `changes/`, ...). Shared helpers (`kubefake.py`, `incidentcore.py`, `promqlstub.py`, ...) and the one `conftest.py` stay at the top of `core/tests/`; paths come from `conftest` (`REPO_ROOT`, `CORE_DIR`, `PACKAGE_DIR`, `DATA_DIR`), never from a test file's `__file__`. Basenames stay unique, and test modules never import each other (`tests/test_suite_layout.py`).
- **Which tests to run:**
  - while working: `make test-core-affected` (or `python hack/affected-tests.py --run`), or one folder with `make test-core-pkg PKG=service`; `make test-core-quick` skips tests marked `slow`;
  - at handoff: the affected tests with their fan-out (`make test-core-affected`), plus `uv run ruff check .`, `uv run ruff format --check .` and `uv run mypy kubepulse`;
  - the full suite (`make test-core`, or `cd core && uv run pytest -q`, about 3,000 tests) once before a commit or when asked, not after every change.
- **Unit:** controllers against a fake cluster cache fed from recorded objects (fixtures and snapshots), plus the API through FastAPI's TestClient.
- **Integration:** a kind job in CI installs the chart, creates an `UpgradeAssessment` and waits for `Completed` with findings. A `RolloutMonitor` test runs the S11 fault-equivalent steps.
- **Change journal:**
  - a status-only update produces no record
  - an image change produces one record with the image summary and `before` value
  - a non-allowlisted ConfigMap edit records key names only
  - kubectl and controller managers map to the right actor
  - a 500-object burst loses nothing
  - an end-to-end leak test (`tests/api/test_api_changes.py`): canaries in env values, ConfigMap data, annotations and container flags never reach the API, SSE, logs or the store files
- **Incidents:** recorded objects from S14 (A and B) and S15 produce the expected type, roll-up, linked change and resolve time. A planned cordon and drain produces change records but no incident, also with a StatefulSet pod pinned to the drained node and re-created under its name (`test_s15_control_*`, engine and Events-store end to end); a longer Pending names the cordon, never the uncordon, and is tagged as planned maintenance with its severity lowered (`test_incidents_maintenance.py`, `tests/service/test_service_incident_maintenance.py`: no cordon, an uncordoned outage, a controller cordon with and without a rollout, automation versus human-tool cordons, a cordon after the node already failed, an old cordon through the node's history, the cap lifting (spread, max age, the rollout's pause), restore across a leader term, the API filter).
- **Load:** a synthetic 5,000-object cluster cache keeps a snapshot under 10 s and core RSS under 1 GiB; a streamed write's heap above the cache stays at the sort keys plus one object (`test_a_write_needs_the_sort_keys_and_one_object_not_the_texts`, `slow`). At the upstream limits (5,000 nodes, 150,000 pods) see "Large-cluster mode": `python -m kubepulse.service.scale` writes the report, and `tests/service/test_service_scale.py` (`slow`) holds the ratios at a small size.

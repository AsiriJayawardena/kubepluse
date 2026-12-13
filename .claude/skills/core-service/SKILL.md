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

## Informers and the cluster cache

- **Discovery** (`/api`, `/apis`) at start-up and every 10 min. Build informers for every listable resource **not** in `core.watch.excludeResources`. Secrets are hard-excluded in code as well as config.
- **Informer loop:** list, then watch with `resourceVersion` and bookmarks enabled. On `410 Gone`, relist. Backoff with jitter. One task per resource type.
- **Cache:** an in-memory object store keyed by object key, with an event fan-out to controllers.
- **Memory:** strip managedFields to the reduced form (data-formats §1) **on ingest**, not at snapshot time.
- **Snapshots:** serialize the cache into the §1 format, either on schedule (`core.snapshots.intervalMinutes`), on demand, or before an `UpgradeAssessment`. Keep the last N on the PVC with metadata in the store. Also write a diff when a `RolloutMonitor` starts or ends.

## Events store

Watch `events.k8s.io/v1` Events and persist `{ts, type, reason, regarding (object key), note, reporting_controller, count}`. Retain them for `collection.events.retentionDays`. They are the source of `eviction_failures`, `webhook_failures` and `image_pull_failures`, and of timeline items.

## Change journal (`core/kubepulse/changes/`, leader only)

The contract is data-formats §8 and the configuration is `core.changes`.

- **Hook:** the cache's add, update and delete callbacks. Compare the **reduced** old and new objects, so the comparison never sees Secrets, env literals or non-allowlisted ConfigMap values.
- **Record rules:**
  - A generation change, a label change or a non-ignored annotation change produces a record.
  - Objects without a generation are compared on their reduced form, minus `status`, `resourceVersion` and managedFields times.
  - Nodes: labels, taints, cordon and kubelet version.
- **Manager and actor:** take the newest managedFields entry. The actor comes from `controllerManagers`.
- **Summaries:** one small function per field family (data-formats §8), each with table tests. Unknown fields fall back to their paths.
- **Diff:** JSON Patch with a `before` value on each op. Set `redacted: true` when reduction hid a value.
- **Output:** write to the `changes` table, publish `change.recorded` for `actor: user` records, and run a daily retention job.
- **Bursts:** a Helm upgrade can touch hundreds of objects in one second. Write in batches; never drop records.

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

## Controllers (leader only)

| Controller | Trigger | Work | Status writes |
|---|---|---|---|
| UpgradeAssessment | Create; spec change; `rerun` annotation; schedule | Snapshot → `prechange.analyze` (in a thread pool) → upsert findings (stable ids; resolve findings that disappeared) | phase, summary, topFindings, conditions, observedGeneration |
| RolloutMonitor | Create; auto-detect (node kubelet versions diverge, or static-pod image changes) | Build the RolloutContext, then every `windowSeconds` call `runtime.evaluate(window, context)` → detections → recommendation with hysteresis | phase, cohorts, currentStep, recommendation, conditions |
| Remediation jobs | API request; optional auto for new `critical` findings | `remediation.suggest(finding)` then `remediation.validate(...)` | store only, plus SSE |
| Runtime evaluation (always on) | Every `intelligence.runtime.windowSeconds` | `runtime.evaluate(window, None)`: rules and baseline-mode detectors over every node and workload → detections. While a RolloutMonitor runs, its own evaluation also covers step and cohort modes; deduplicate by (detector, entity, window) | store only, plus SSE `detection.created` |
| Incident analysis jobs | API request; automatic for new high or critical incidents when `incidents.explain: auto` | `remediation.analyze_incident(pack)`, then rollback computation and `remediation.validate(...)` per action | store only, plus SSE `analysis.updated` |

- Write status through the status subresource, retrying on conflict.
- Controllers stay idempotent: reconcile the desired state, never "do once".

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
| `events` | Persisted Kubernetes Events |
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

## Self-observability

- **Metrics:** `kubepulse_core_informer_events_total{resource}`, `kubepulse_core_reconcile_seconds{controller}`, `kubepulse_core_jobs{state}`, `kubepulse_core_leader`, `kubepulse_core_metrics_query_seconds`, `kubepulse_core_store_seconds`.
- **Logs:** structured JSON with request ids and controller keys. Never log object specs that may contain sensitive data.

## Testing

- **Unit:** controllers against a fake cluster cache fed from recorded objects (fixtures and snapshots), plus the API through FastAPI's TestClient.
- **Integration:** a kind job in CI installs the chart, creates an `UpgradeAssessment` and waits for `Completed` with findings. A `RolloutMonitor` test runs the S11 fault-equivalent steps.
- **Change journal:**
  - a status-only update produces no record
  - an image change produces one record with the image summary and `before` value
  - a non-allowlisted ConfigMap edit records key names only
  - kubectl and controller managers map to the right actor
  - a 500-object burst loses nothing
- **Incidents:** recorded objects from S14 (A and B) and S15 produce the expected type, roll-up, linked change and resolve time. A planned cordon and drain produces change records but no incident.
- **Load:** a synthetic 5,000-object cluster cache keeps a snapshot under 10 s and core RSS under 1 GiB.

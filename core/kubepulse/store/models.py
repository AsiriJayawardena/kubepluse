"""SQLAlchemy 2 models of the findings store (core-service skill, "Store").

Timestamps are RFC 3339 UTC strings (`2026-12-11T10:00:00Z`): they sort correctly as text and read
the same on SQLite and Postgres. JSON columns hold the spec documents as written.

Tables built in Phase 2 slice 1: `assessments`, `findings`, `snapshots`, `audit` (revision 0001)
and `changes` (revision 0002, the change journal). Phase 3 track A1 adds `remediations` and
`provider_calls` (revision 0003), Phase 2 slice 3a `detections` (revision 0004) and slice 3b
`rollouts`, `rollout_steps` and `recommendations` (revision 0005), track I2 `incidents`,
`incident_triggers` and `incident_links` (revision 0006), track I4 `analyses` plus
`provider_calls.analysis_id` (revision 0007), track E1 `events`, the Kubernetes Events store
(revision 0008), `rollouts.settled_at` (revision 0009), the Phase 4 API track
`settings_overrides` (revision 0010), pull-request mode's `remediations.pull_request` (revision
0011), planned maintenance's `incidents.during_maintenance` and `incidents.maintenance`
(revision 0012), late windows' `detections.evaluated_at` and `detections.late` (revision
0013), approved fixes' `fixes` plus `provider_calls.fix_id` (revision 0014), and the second try's
`remediations.tries` (revision 0015). Later tracks add their own tables in new Alembic revisions;
nothing here assumes they are absent.
"""

from __future__ import annotations

from typing import Any, ClassVar

from sqlalchemy import JSON, Boolean, Float, Index, Integer, String, Text, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSON, list[Any]: JSON}


TS = String(32)


class Assessment(Base):
    """One UpgradeAssessment custom resource and its latest run. `id` is the resource's name."""

    __tablename__ = "assessments"

    id: Mapped[str] = mapped_column(String(253), primary_key=True)
    uid: Mapped[str | None] = mapped_column(String(64))
    target_version: Mapped[str] = mapped_column(String(16))
    scope: Mapped[str] = mapped_column(String(16), default="cluster")
    namespaces: Mapped[list[Any]] = mapped_column(default=list)
    include_readiness: Mapped[bool] = mapped_column(Boolean, default=True)
    phase: Mapped[str] = mapped_column(String(16), default="Pending")
    generation: Mapped[int] = mapped_column(Integer, default=0)
    observed_generation: Mapped[int | None] = mapped_column(Integer)
    rerun_token: Mapped[str | None] = mapped_column(String(256))
    runs: Mapped[int] = mapped_column(Integer, default=0)
    snapshot_id: Mapped[str | None] = mapped_column(String(64))
    current_version: Mapped[str | None] = mapped_column(String(32))
    kb_version: Mapped[str | None] = mapped_column(String(128))
    summary: Mapped[dict[str, Any]] = mapped_column(default=dict)
    coverage: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    errors: Mapped[list[Any]] = mapped_column(default=list)
    finding_ids: Mapped[list[Any]] = mapped_column(default=list)
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)
    started_at: Mapped[str | None] = mapped_column(TS)
    completed_at: Mapped[str | None] = mapped_column(TS)

    __table_args__ = (Index("ix_assessments_created", "created_at", "id"),)


class Finding(Base):
    """A pre-change finding (data-formats §4) with its lifecycle. `id` is the stable §4 id."""

    __tablename__ = "findings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kb_id: Mapped[str] = mapped_column(String(128), index=True)
    phase: Mapped[str] = mapped_column(String(16))
    category: Mapped[str | None] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))
    severity_rank: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    object_api_version: Mapped[str] = mapped_column(String(253))
    object_kind: Mapped[str] = mapped_column(String(253))
    object_namespace: Mapped[str] = mapped_column(String(253), default="")
    object_name: Mapped[str] = mapped_column(String(253))
    object_key: Mapped[str] = mapped_column(String(1024), index=True)
    field: Mapped[str | None] = mapped_column(String(512))
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict)
    message: Mapped[str] = mapped_column(Text, default="")
    remediation_hint: Mapped[str | None] = mapped_column(Text)
    sources: Mapped[list[Any]] = mapped_column(default=list)
    snapshot_id: Mapped[str | None] = mapped_column(String(64))
    current_version: Mapped[str | None] = mapped_column(String(32))
    target_version: Mapped[str | None] = mapped_column(String(32))
    kb_version: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="open")
    assessment_id: Mapped[str | None] = mapped_column(String(253), index=True)
    created_at: Mapped[str] = mapped_column(TS)
    first_seen: Mapped[str] = mapped_column(TS)
    last_seen: Mapped[str] = mapped_column(TS)
    resolved_at: Mapped[str | None] = mapped_column(TS)
    history: Mapped[list[Any]] = mapped_column(default=list)

    __table_args__ = (Index("ix_findings_listing", "status", "severity_rank", "kb_id", "object_key", "id"),)


class SnapshotRecord(Base):
    """Metadata of a snapshot kept on the PVC; the files live under `<data dir>/<path>`."""

    __tablename__ = "snapshots"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    trigger: Mapped[str] = mapped_column(String(32))
    collected_at: Mapped[str] = mapped_column(TS, index=True)
    path: Mapped[str] = mapped_column(String(512))
    server_version: Mapped[str | None] = mapped_column(String(64))
    object_count: Mapped[int] = mapped_column(Integer, default=0)
    nodefacts_count: Mapped[int] = mapped_column(Integer, default=0)
    resource_counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    node_versions: Mapped[dict[str, Any]] = mapped_column(default=dict)
    warnings: Mapped[list[Any]] = mapped_column(default=list)
    created_at: Mapped[str] = mapped_column(TS)


class Change(Base):
    """A change record (data-formats §8). `id` is the deterministic §8 id; `seq` orders inserts."""

    __tablename__ = "changes"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(32))
    ts: Mapped[str] = mapped_column(TS)
    object_key: Mapped[str] = mapped_column(String(1024))
    api_group: Mapped[str] = mapped_column(String(253), default="")
    kind: Mapped[str] = mapped_column(String(253))
    namespace: Mapped[str] = mapped_column(String(253), default="")
    name: Mapped[str] = mapped_column(String(253))
    uid: Mapped[str | None] = mapped_column(String(64))
    op: Mapped[str] = mapped_column(String(8))
    actor: Mapped[str] = mapped_column(String(16))
    manager: Mapped[str | None] = mapped_column(String(256))
    manager_operation: Mapped[str | None] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(16))
    generation_before: Mapped[int | None] = mapped_column(Integer)
    generation_after: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[list[Any]] = mapped_column(default=list)
    fields: Mapped[list[Any]] = mapped_column(default=list)
    diff: Mapped[dict[str, Any]] = mapped_column(default=dict)
    redacted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (
        Index("ux_changes_id", "id", unique=True),
        Index("ix_changes_ts", "ts", "seq"),
        Index("ix_changes_object", "object_key", "ts"),
        Index("ix_changes_target", "namespace", "kind", "name"),
    )


class Remediation(Base):
    """A remediation job with its Suggestion and ValidationReport (data-formats §6; revision 0003).

    `id` is the job id, which is also the suggestion id (`s_…`). `pack` keeps item ids, kinds,
    sources and metadata only: never item texts or the redaction reverse map.
    """

    __tablename__ = "remediations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    finding_id: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    grounded: Mapped[bool] = mapped_column(Boolean, default=True)
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(256))
    prompt_version: Mapped[str] = mapped_column(String(32))
    requested_by: Mapped[str] = mapped_column(String(256))
    request_id: Mapped[str | None] = mapped_column(String(64))
    owner: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    valid: Mapped[bool | None] = mapped_column(Boolean)
    suggestion: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    pack: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    provider_calls: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)
    started_at: Mapped[str | None] = mapped_column(TS)
    completed_at: Mapped[str | None] = mapped_column(TS)
    # The PullRequest of pull-request mode (data-formats §6; revision 0011); null until asked for.
    pull_request: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Every answer with its checks (data-formats §6 "Second try"; revision 0015).
    tries: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)

    __table_args__ = (
        Index("ix_remediations_finding", "finding_id", "created_at"),
        Index("ix_remediations_state", "state", "updated_at"),
        Index("ix_remediations_completed", "completed_at", "id"),
    )


class ProviderCall(Base):
    """One HTTP request to an LLM provider (data-formats §6 ProviderCall; revision 0003).

    `prompt_redacted` is the redacted prompt exactly as sent; `response` is the model's content as
    returned (placeholders included). Kept for `audit.retentionDays`. `suggestion_id` names a
    remediation job (`kind` remediation), `analysis_id` an incident analysis (`kind`
    incident_analysis, revision 0007), `fix_id` a fix (`kind` fix_choice, revision 0014).
    """

    __tablename__ = "provider_calls"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(32))
    ts: Mapped[str] = mapped_column(TS)
    kind: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(256))
    params: Mapped[dict[str, Any]] = mapped_column(default=dict)
    prompt_sha256: Mapped[str] = mapped_column(String(64))
    prompt_redacted: Mapped[str] = mapped_column(Text)
    response: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(String(512))
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    suggestion_id: Mapped[str | None] = mapped_column(String(32))
    analysis_id: Mapped[str | None] = mapped_column(String(32))
    fix_id: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (
        Index("ux_provider_calls_id", "id", unique=True),
        Index("ix_provider_calls_ts", "ts", "id"),
        Index("ix_provider_calls_suggestion", "suggestion_id"),
        Index("ix_provider_calls_analysis", "analysis_id"),  # revision 0007
        Index("ix_provider_calls_fix", "fix_id"),  # revision 0014
    )


class AnalysisRecord(Base):
    """An incident analysis job with its IncidentAnalysis (data-formats §9; api.md "Incident
    analyses"; revision 0007).

    `id` is the job id, which is also the analysis id (`a_…`). `prompt_sha256` is the pack hash a
    repeated request for the same evidence is matched on. `pack` keeps item ids, kinds, sources and
    metadata only: never item texts or the redaction reverse map. `analysis` is null until the job
    completes, and stays null when the answer was rejected (`outcome`).
    """

    __tablename__ = "analyses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str | None] = mapped_column(String(32))
    trigger: Mapped[str] = mapped_column(String(16), default="request")
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(256))
    prompt_version: Mapped[str] = mapped_column(String(32))
    prompt_sha256: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(256))
    request_id: Mapped[str | None] = mapped_column(String(64))
    owner: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    checks: Mapped[list[Any] | None] = mapped_column(JSON)
    pack: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    provider_calls: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)
    started_at: Mapped[str | None] = mapped_column(TS)
    completed_at: Mapped[str | None] = mapped_column(TS)

    __table_args__ = (
        Index("ix_analyses_incident", "incident_id", "created_at"),
        Index("ix_analyses_pack", "incident_id", "prompt_sha256"),
        Index("ix_analyses_state", "state", "updated_at"),
        Index("ix_analyses_completed", "completed_at", "id"),
    )


class FixRecord(Base):
    """An approved fix, from the request to its end (data-formats §11; revision 0014). The queries and
    the states live in `store/fixes.py`.

    - `candidates`, `choice`, `approval`, `verification`, `undo`, `pack` and `timeline` hold the parts of
      the §11 document. `pack` keeps ids, kinds and sources only.
    - `owner` is the core process that plans it, null until a leader picked the request up. `ask_model`
      is false when the request asked for the fixed order. Neither is part of the document.
    - `choice_ms` is how long the model took, when a model picked. `applied_at` is the time of the write,
      once the fixer has said so, and `undo_command` what undoes it by hand: it is needed when the
      resource is gone. `acknowledged_at` is when a person confirmed a failed undo.
    - `baseline` is how things were just before the change (`fixes/verify.py`), and `undo_requests` how
      often a person asked for the undo. Neither is part of the document.
    """

    __tablename__ = "fixes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    state: Mapped[str] = mapped_column(String(20))
    trigger_type: Mapped[str] = mapped_column(String(16))
    trigger_id: Mapped[str] = mapped_column(String(64))
    ask_model: Mapped[bool] = mapped_column(Boolean)
    requested_by: Mapped[str] = mapped_column(String(256))
    request_id: Mapped[str | None] = mapped_column(String(64))
    owner: Mapped[str | None] = mapped_column(String(128))
    plan_hash: Mapped[str | None] = mapped_column(String(64))
    candidates: Mapped[list[Any]] = mapped_column(default=list)
    dropped: Mapped[list[Any]] = mapped_column(default=list)
    choice: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    choice_ms: Mapped[int | None] = mapped_column(Integer)
    approval: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    undo: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    baseline: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    undo_requests: Mapped[int] = mapped_column(Integer, default=0)
    pack: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    timeline: Mapped[list[Any]] = mapped_column(default=list)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)
    expires_at: Mapped[str | None] = mapped_column(TS)
    applied_at: Mapped[str | None] = mapped_column(TS)
    undo_command: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[str | None] = mapped_column(TS)
    acknowledged_at: Mapped[str | None] = mapped_column(TS)

    __table_args__ = (
        Index("ix_fixes_created", "created_at", "id"),
        Index("ix_fixes_state", "state", "created_at"),
        Index("ix_fixes_trigger", "trigger_type", "trigger_id", "created_at"),
        Index("ix_fixes_applied", "applied_at", "id"),
        Index("ix_fixes_completed", "completed_at"),
    )


class AuditRecord(Base):
    """Audited actions: API writes now, settings changes and provider calls later (security-privacy)."""

    __tablename__ = "audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(TS, index=True)
    actor: Mapped[str] = mapped_column(String(256))
    action: Mapped[str] = mapped_column(String(128))
    target: Mapped[str | None] = mapped_column(String(512))
    request_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)


class SettingsOverride(Base):
    """One runtime override of a configuration key (config.md "Runtime overrides"; revision 0010).

    `key` is the dotted camelCase path as config.yaml writes it (`remediation.mode`). `value` wraps
    the value as `{"v": value}`, so a JSON null (`remediation.provider.seed: null`) is never confused
    with SQL NULL. No writable key holds a credential.
    """

    __tablename__ = "settings_overrides"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)
    updated_at: Mapped[str] = mapped_column(TS)
    updated_by: Mapped[str] = mapped_column(String(256))
    request_id: Mapped[str | None] = mapped_column(String(64))


class Detection(Base):
    """A runtime detection (data-formats §5; revision 0004). `id` is the deterministic §5 id.

    `features` is a helper column: the contributing signals' feature names between pipes
    (`|a|b|`), so the API can filter on "any signal has this feature" with a portable LIKE. It
    never leaves the store.
    """

    __tablename__ = "detections"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[str] = mapped_column(TS)
    detector: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))
    entity_kind: Mapped[str] = mapped_column(String(16))
    entity: Mapped[str] = mapped_column(String(512))
    risk: Mapped[float] = mapped_column(Float)
    contributing_signals: Mapped[list[Any]] = mapped_column(default=list)
    features: Mapped[str] = mapped_column(Text, default="")
    explanation: Mapped[str] = mapped_column(Text, default="")
    rollout_id: Mapped[str | None] = mapped_column(String(64))
    step_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(TS)
    # Revision 0013 (data-formats §5 "Late windows"): when core scored the window, and whether it
    # was scored after the metrics store came back.
    evaluated_at: Mapped[str | None] = mapped_column(TS)
    late: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    __table_args__ = (
        Index("ix_detections_ts", "ts"),
        Index("ix_detections_entity", "entity_kind", "entity", "ts"),
        Index("ix_detections_detector", "detector", "ts"),
        Index("ix_detections_rollout", "rollout_id", "ts"),  # revision 0005
        Index("ix_detections_evaluated", "late", "evaluated_at"),  # revision 0013
    )


class Rollout(Base):
    """A watched rollout (data-formats §5 RolloutContext; crds.md RolloutMonitor; revision 0005).

    `id` is the rollout id (`r_…`). `cr_name`/`cr_uid` name its RolloutMonitor (null when tracked
    without one). `cohorts` holds the node names (`{upgraded: [...], pending: [...]}`), `current_step`
    the latest step to start, `recommendation` the latest §5 Recommendation, `hysteresis` the
    recommender's state (restored by a new leader) and `status` the CR status core last computed
    (the repair pattern re-patches it). `settled_at` (revision 0009) is when core first saw every
    node on an aborted rollout's `to_version`; until then a detected start with the same versions
    continues it (data-formats §5).
    """

    __tablename__ = "rollouts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    cr_name: Mapped[str | None] = mapped_column(String(253))
    cr_uid: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(8))
    phase: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    from_version: Mapped[str] = mapped_column(String(64), default="")
    to_version: Mapped[str] = mapped_column(String(64), default="")
    started_at: Mapped[str] = mapped_column(TS)
    ended_at: Mapped[str | None] = mapped_column(TS)
    cohorts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    current_step: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    action: Mapped[str | None] = mapped_column(String(16))
    risk: Mapped[float | None] = mapped_column(Float)
    recommendation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    hysteresis: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    settled_at: Mapped[str | None] = mapped_column(TS)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (
        Index("ix_rollouts_started", "started_at", "id"),
        Index("ix_rollouts_phase", "phase"),
        Index("ix_rollouts_cr", "cr_name"),
    )


class RolloutStepRecord(Base):
    """One rollout step (data-formats §5 RolloutStep; revision 0005). Ids are stable as history grows."""

    __tablename__ = "rollout_steps"

    rollout_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    node: Mapped[str] = mapped_column(String(253))
    ts_start: Mapped[str] = mapped_column(TS)
    ts_end: Mapped[str | None] = mapped_column(TS)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (
        Index("ix_rollout_steps_rollout", "rollout_id", "ts_start"),
        Index("ix_rollout_steps_start", "ts_start", "id"),
    )


class RecommendationRecord(Base):
    """One evaluated window's §5 Recommendation (revision 0005); one row per (rollout, window)."""

    __tablename__ = "recommendations"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rollout_id: Mapped[str] = mapped_column(String(32))
    ts: Mapped[str] = mapped_column(TS)
    action: Mapped[str] = mapped_column(String(16))
    risk: Mapped[float] = mapped_column(Float)
    state: Mapped[str] = mapped_column(String(16))
    since: Mapped[str | None] = mapped_column(TS)
    reasons: Mapped[list[Any]] = mapped_column(default=list)
    created_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (Index("ux_recommendations_window", "rollout_id", "ts", unique=True),)


class IncidentRecord(Base):
    """An incident (data-formats §9; revision 0006). `id` is the deterministic §9 id; a re-open keeps it.

    Triggers and links (changes, findings, analyses) live in their own tables. `namespace` is the
    entity key's namespace ("" for nodes and the cluster), for the API's filter.
    """

    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    entity_kind: Mapped[str] = mapped_column(String(16))
    entity_key: Mapped[str] = mapped_column(String(1024))
    namespace: Mapped[str] = mapped_column(String(253), default="")
    state: Mapped[str] = mapped_column(String(16))
    type: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16))
    opened_at: Mapped[str] = mapped_column(TS)
    resolved_at: Mapped[str | None] = mapped_column(TS)
    reopened_at: Mapped[str | None] = mapped_column(TS)
    last_signal_at: Mapped[str | None] = mapped_column(TS)
    likely_cause: Mapped[str] = mapped_column(Text, default="")
    cause: Mapped[dict[str, Any]] = mapped_column(default=dict)
    affected: Mapped[dict[str, Any]] = mapped_column(default=dict)
    during_rollout: Mapped[str | None] = mapped_column(String(64))
    # Planned maintenance (data-formats §9; revision 0012): the flag for the API's filter, and the
    # §9 `maintenance` object; the flag is true exactly when the object is set.
    during_maintenance: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    maintenance: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Masked log patterns from before a restart (data-formats §9 `last_logs`; revision 0016).
    last_logs: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    trigger_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (
        Index("ix_incidents_opened", "opened_at", "id"),
        Index("ix_incidents_state", "state", "opened_at"),
        Index("ix_incidents_entity", "entity_key", "opened_at"),
        Index("ix_incidents_resolved", "resolved_at"),
        Index("ix_incidents_reopened", "reopened_at"),
    )


class IncidentTriggerRecord(Base):
    """One §9 trigger of an incident (revision 0006)."""

    __tablename__ = "incident_triggers"

    incident_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    ref: Mapped[str] = mapped_column(String(1024), primary_key=True)
    ts: Mapped[str] = mapped_column(TS)

    __table_args__ = (Index("ix_incident_triggers_incident", "incident_id", "ts"),)


class IncidentLink(Base):
    """A linked change, linked finding or analysis id of an incident (revision 0006).

    `kind` is `change`, `finding` or `analysis`; `position` keeps the §9 list order.
    """

    __tablename__ = "incident_links"

    incident_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (Index("ix_incident_links_ref", "kind", "ref"),)


class KubeEventRecord(Base):
    """A stored Kubernetes Event episode (data-formats §10; revision 0008). `ts` is the latest
    occurrence. The queries live in `store/events.py`.

    `api_group`, `kind`, `namespace` and `name` are split from the `regarding` key for the API's
    filters. `uids` maps each Event object counted in the row to `[count, last occurrence]` (at most
    128), so a relist never counts an object twice; it never leaves the store.
    """

    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[str] = mapped_column(TS)
    first_seen: Mapped[str] = mapped_column(TS)
    regarding: Mapped[str] = mapped_column(String(1024))
    api_group: Mapped[str] = mapped_column(String(253), default="")
    kind: Mapped[str] = mapped_column(String(253), default="")
    namespace: Mapped[str] = mapped_column(String(253), default="")
    name: Mapped[str] = mapped_column(String(253), default="")
    reason: Mapped[str] = mapped_column(String(128))
    type: Mapped[str] = mapped_column(String(16))
    reporting_controller: Mapped[str] = mapped_column(String(256), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    count: Mapped[int] = mapped_column(Integer, default=1)
    uids: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[str] = mapped_column(TS)
    updated_at: Mapped[str] = mapped_column(TS)

    __table_args__ = (
        Index("ix_events_ts", "ts", "id"),
        Index("ix_events_first_seen", "first_seen", "id"),
        Index("ix_events_object", "regarding", "ts"),
        Index("ix_events_reason", "reason", "ts"),
    )

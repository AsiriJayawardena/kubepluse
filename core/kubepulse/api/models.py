"""Response and request models of `/api/v1` (docs/specs/api.md). FastAPI turns them into the
OpenAPI document at `/api/openapi.json`, from which the UI generates its types.

Fields are snake_case. Objects copied from Kubernetes or from data-formats documents keep their
own field names (`object.apiVersion` in a Finding, as data-formats §4 writes it).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Severity = Literal["critical", "high", "medium", "low", "info"]


class _Out(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


# ---------------------------------------------------------------- health


class Health(_Out):
    status: Literal["ok"] = "ok"


class InformersCheck(_Out):
    synced: bool = Field(
        description="Every informer listed (and the agent-Lease informer, with agent.enabled)."
    )
    resources: int = Field(description="Watched resources.")
    pending: list[str] = Field(description="At most 20 resources not listed yet.")


class StoreCheck(_Out):
    ok: bool = Field(description="The findings-store ping answered within 2 s.")


class MetricsStoreAddress(_Out):
    """api.md "Series catalogue": how core's last request reached the store (never the address)."""

    mode: Literal["service", "dns", "dns_cached", "address"] | None = Field(
        default=None,
        description="service (ClusterIP from the cache), dns, dns_cached "
        "(the last good DNS answer while resolution fails), address (the URL holds one); null before "
        "the first request.",
    )
    stale_seconds: int | None = Field(default=None, description="The cached DNS answer's age (dns_cached).")


class MetricsStoreCheck(_Out):
    """api.md "Series catalogue". `missing`, `checked_at`, `pinged_at` and `address` are absent without
    a store."""

    ok: bool
    checked: bool
    configured: bool
    missing: list[str] | None = Field(default=None, description="Catalogue features with no recent sample.")
    checked_at: str | None = Field(default=None, description="The last availability check.")
    pinged_at: str | None = Field(default=None, description="When the last ping finished.")
    address: MetricsStoreAddress | None = Field(
        default=None, description="How the last request was addressed."
    )


class LoopsCheck(_Out):
    ok: bool
    stopped: list[str] = Field(description="Loops that ended on their own: the replica is not ready.")
    failing: list[str] = Field(description="Loops failing five rounds in a row; reported only.")


class DetectorCostReport(_Out):
    """data-formats §5 DetectorCost: the latest score call and the latest fit."""

    cpu_seconds: float
    peak_rss_mb: float | None = None
    latency_ms: float
    windows: int
    fit_cpu_seconds: float
    fit_latency_ms: float
    fits: int


class RolloutTrackingCheck(_Out):
    tracking: bool = Field(description="Whether the leader tracks rollouts.")
    watching: str | None = Field(default=None, description="The rollout watched in the last window.")


class BackfillCheck(_Out):
    """api.md "Runtime detections": skipped windows kept for a late score (config.md, "The evaluation
    loop")."""

    pending: int = Field(description="Skipped windows kept for a late score.")
    oldest: str | None = Field(default=None, description="The end of the oldest kept window; null when none.")
    scored: int = Field(description="Late windows scored this leader term.")


class FallbackCheck(_Out):
    """api.md "Runtime detections": the NodeReport fallback (data-formats §5)."""

    enabled: bool = Field(description="intelligence.runtime.nodeReportFallback is on.")
    filled: dict[str, int] = Field(
        description="Feature -> nodes whose value at the last scored window's end came from their NodeReport."
    )


class DetectorsCheck(_Out):
    """api.md "Runtime detections": the runtime evaluation loop as of its last window."""

    enabled: bool
    running: bool
    windows: int
    last_window_at: str | None = None
    last_result: str | None = Field(
        default=None, description="ok, skipped_metrics_store, error or idle; null before the first window."
    )
    consecutive_failures: int
    errors: dict[str, str] = Field(description="Detector name -> exception class.")
    feature_errors: dict[str, str] = Field(description='"<feature>/<entity kind>" -> PromQL error kind.')
    fit_step_seconds: int | None = Field(default=None, description="The step of the latest refit.")
    costs: dict[str, DetectorCostReport]
    rollout: RolloutTrackingCheck
    backfill: BackfillCheck
    fallback: FallbackCheck | None = Field(
        default=None, description="The NodeReport fallback as of the last window (always set by core)."
    )


class IncidentsCheck(_Out):
    """api.md "Incidents": the incident controller as of its last evaluation."""

    enabled: bool
    running: bool
    evaluations: int
    last_evaluation_at: str | None = None
    last_result: str | None = Field(default=None, description="ok, idle or error.")
    consecutive_failures: int
    open: int
    pending: int
    agent_problems: int
    errors: dict[str, str] = Field(description="Stage -> exception class.")


class EventsCheck(_Out):
    """api.md "Events": the Events store's writer and informer."""

    running: bool
    synced: bool
    failure: str | None = Field(default=None, description="The informer's short list failure reason.")
    buffer: int
    rows: int | None = Field(default=None, description="Rows in the store; null before the first count.")
    last_write_at: str | None = None
    consecutive_failures: int
    errors: dict[str, str] = Field(description="Stage -> exception class.")


class LargeClusterCheck(_Out):
    """api.md "Readiness": core's large-cluster mode (config.md, "Large-cluster mode (core)")."""

    mode: str = Field(description="The setting: auto, on or off.")
    active: bool = Field(description="Whether the mode is on in this replica.")
    nodes: int | None = Field(default=None, description="Nodes in the cache; null before their first list.")
    threshold_on: int | None = Field(default=None, description="auto: the count at which the mode turns on.")
    threshold_off: int | None = Field(
        default=None, description="auto: an active mode turns off below this count (90% of threshold_on)."
    )
    since: str | None = Field(default=None, description="When `active` last changed; null when it never did.")
    switches: int = Field(description="How often `active` changed in this process.")
    sample_nodes: int = Field(description="core.largeCluster.sampleNodes.")


class ReadinessChecks(_Out):
    """`/readyz` checks (api.md "Readiness"). Documentation: the JSON is served as core builds it."""

    informers: InformersCheck
    store: StoreCheck
    metrics_store: MetricsStoreCheck
    leader: bool = Field(description="This replica holds the Lease (always true without leader election).")
    loops: LoopsCheck
    detectors: DetectorsCheck
    incidents: IncidentsCheck
    events: EventsCheck
    large_cluster: LargeClusterCheck


class Readiness(_Out):
    ready: bool
    checks: ReadinessChecks


# ---------------------------------------------------------------- findings


class ObjectRef(_Out):
    api_version: str = Field(alias="apiVersion")
    kind: str
    namespace: str | None = None
    name: str


class Finding(_Out):
    """data-formats §4, plus lifecycle fields: status, assessment_id, first_seen, last_seen, resolved_at."""

    id: str
    kb_id: str
    phase: str
    category: str | None = None
    severity: Severity
    confidence: float | None = None
    object: ObjectRef
    field: str | None = None
    evidence: dict[str, Any]
    message: str
    remediation_hint: str | None = None
    sources: list[str]
    snapshot_id: str | None = None
    current_version: str | None = None
    target_version: str | None = None
    kb_version: str | None = None
    created_at: str
    status: Literal["open", "resolved"]
    assessment_id: str | None = None
    first_seen: str
    last_seen: str
    resolved_at: str | None = None


class FindingHistoryItem(_Out):
    ts: str
    event: Literal["created", "reopened", "resolved"]
    assessment_id: str | None = None


class KbSource(_Out):
    url: str
    kind: str
    retrieved: str
    quote: str | None = None


class KbEntrySummary(_Out):
    id: str
    title: str
    component: str
    change_type: str
    severity: Severity
    trigger: str
    version: str | None = None
    check_kind: str
    review_status: str


class KbEntry(KbEntrySummary):
    message: str
    remediation_hint: str | None = None
    sources: list[KbSource]
    params: dict[str, Any]
    notes: str | None = None
    when_detected: dict[str, Any] | None = None
    unless_detected: dict[str, Any] | None = None


# ---------------------------------------------------------------- remediation (data-formats §6)

RemediationState = Literal["queued", "running", "completed", "failed"]
ValidationStepName = Literal["schema", "evidence", "effect", "kubeconform", "dry_run", "policy", "sandbox"]
UnsafeCategory = Literal[
    "deletes_or_scales_down_workload",
    "disables_security_control",
    "broadens_rbac",
    "removes_limits",
    "touches_kube_system",
    "cluster_wide_cni_change",
    "removes_availability_protection",
]


class PatchTarget(_Out):
    api_version: str = Field(alias="apiVersion")
    kind: str
    namespace: str | None = None
    name: str


class SuggestionPatch(_Out):
    format: Literal["json-patch", "strategic-merge", "manifest"]
    target: PatchTarget
    body: dict[str, Any] | list[Any] = Field(
        description="json-patch: an RFC 6902 array; strategic-merge: an object; manifest: the whole object."
    )


class Suggestion(_Out):
    """data-formats §6 Suggestion. Text and patch are re-hydrated (real values, never placeholders)."""

    id: str
    finding_id: str
    provider: str
    model: str
    grounded: bool
    prompt_version: str
    status: Literal["ok", "insufficient_context"]
    summary: str
    probable_cause: str
    patch: SuggestionPatch | None = Field(description="null when status is insufficient_context.")
    risk_of_applying: str
    rollback: str
    confidence: float
    assumptions: list[str]
    citations: list[str] = Field(description="Pack item ids (F1, K1, G1..n).")
    created_at: str


class ValidationStep(_Out):
    """One step of a report. `effect` asks whether the change would work; when code cannot tell, it is
    `skipped` and `detail` says why."""

    name: ValidationStepName
    status: Literal["pass", "fail", "skipped"]
    detail: str


class UnsafeFlag(_Out):
    category: UnsafeCategory
    detail: str
    path: str | None = Field(default=None, description="JSON pointer into the patch, when one applies.")
    borderline: bool = False


class ValidationReport(_Out):
    suggestion_id: str
    valid: bool = Field(
        description="True only when the patch passed schema and evidence and no step failed. "
        "Skipped steps are listed with the reason."
    )
    unsafe: list[UnsafeFlag] = Field(description="ADR-0005 unsafe taxonomy; independent of valid.")
    steps: list[ValidationStep] = Field(
        description="All seven steps, in order. Reports stored before 2026-12-27 have six, without effect."
    )


class PackItemRef(_Out):
    id: str
    kind: Literal["finding", "kb", "yaml", "node-labels", "release-note"]
    source: str


class PackSummary(_Out):
    items: list[PackItemRef]
    metadata: dict[str, Any] = Field(
        description="max_context_tokens, token_estimate, dropped, missing, r_items, redaction."
    )


PullRequestState = Literal["creating", "open", "merged", "closed", "failed"]


class PullRequestMapping(_Out):
    method: Literal["argocd", "flux", "pathMapping"]
    detail: str = Field(description="Which Application, Kustomization or pathMapping rule mapped the object.")


class PullRequest(_Out):
    """data-formats §6 PullRequest (api.md, "Pull requests"). Nothing is applied to any cluster."""

    state: PullRequestState
    provider: Literal["github", "gitlab"]
    repo: str = Field(description="The repository's web URL (never with credentials).")
    base_branch: str
    branch: str = Field(description="kubepulse/fix-<remediation id>.")
    path: str | None = Field(default=None, description="The edited file, relative to the repository root.")
    document: int | None = Field(default=None, description="The 0-based YAML document in the file.")
    mapping: PullRequestMapping | None = None
    formatting: Literal["kept", "rewritten"] | None = Field(
        default=None,
        description="kept: only the changed nodes were edited; rewritten: the document lost its comments.",
    )
    number: int | None = Field(
        default=None, description="The pull request (GitHub) or merge request iid (GitLab)."
    )
    url: str | None = None
    title: str | None = Field(default=None, description="The redacted title as sent.")
    requested_by: str
    created_at: str
    updated_at: str
    checked_at: str | None = Field(
        default=None, description="When core last read the state from the Git host."
    )
    error: str | None = Field(default=None, description="Why a failed attempt failed.")
    check_error: str | None = Field(default=None, description="Why the last state check failed.")
    notes: list[str] = Field(default_factory=list, description="Locations tried and skipped, and why.")
    adopted: bool = Field(
        default=False,
        description="Found on its branch after an earlier attempt opened it without storing it.",
    )


class PullRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Remediation(_Out):
    """A remediation job (api.md, "Remediation jobs"). The id is also the suggestion id."""

    id: str
    finding_id: str
    state: RemediationState
    grounded: bool
    provider: str
    model: str
    prompt_version: str
    requested_by: str
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = Field(default=None, description="Why a failed job has no answer.")
    suggestion: Suggestion | None = Field(
        default=None, description="null until completed, and when the answer failed the schema step."
    )
    validation: ValidationReport | None = Field(default=None, description="null until completed.")
    tries: int | None = Field(
        default=None,
        description="How often the model was asked: 2 when a check stopped its first patch and it got a "
        "second try (remediation.suggest.secondTry). suggestion and validation are those of the answer that "
        "counts. null until the first answer was checked, and for jobs from before this field.",
    )
    pack: PackSummary | None = Field(default=None, description="Item ids and sources sent; never texts.")
    provider_calls: int = Field(description="Audit records of this job (one per provider request).")
    pull_request: PullRequest | None = Field(
        default=None,
        description="The stored pull request (api.md, Pull requests); "
        "reading it here never calls the Git host.",
    )


class RemediationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(
        default=None,
        max_length=64,
        description="Default: remediation.provider.type (openai-compatible).",
    )
    grounded: bool = Field(default=True, description="false: the ungrounded baseline (F1 and the object).")


class RemediationCreated(_Out):
    id: str = Field(description="The remediation id; GET /api/v1/remediations/{id}.")


class FindingDetail(Finding):
    kb_entry: KbEntry | None = None
    remediations: list[Remediation] = Field(
        default_factory=list, description="The finding's 20 newest remediation jobs, newest first."
    )
    history: list[FindingHistoryItem]


class FindingList(_Out):
    items: list[Finding]
    next_cursor: str | None = None


# ---------------------------------------------------------------- assessments


class SeverityCounts(_Out):
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    info: int = 0


class AssessmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_version: str = Field(pattern=r"^1\.[0-9]{1,2}$", examples=["1.24"])
    scope: Literal["cluster", "namespaces"] = "cluster"
    namespaces: list[str] = Field(default_factory=list, max_length=1000)
    include_readiness: bool | None = Field(
        default=None, description="Default: intelligence.preChange.includeReadiness from the configuration."
    )


class AssessmentCreated(_Out):
    id: str = Field(description="The UpgradeAssessment name.")


class Assessment(_Out):
    id: str = Field(description="The UpgradeAssessment name.")
    target_version: str
    scope: str
    namespaces: list[str]
    include_readiness: bool
    phase: Literal["Pending", "Running", "Completed", "Failed"]
    generation: int
    observed_generation: int | None = None
    runs: int
    snapshot_id: str | None = None
    current_version: str | None = None
    kb_version: str | None = None
    summary: SeverityCounts | None = None
    coverage: dict[str, Any] | None = None
    errors: list[dict[str, Any]]
    message: str | None = None
    created_at: str
    updated_at: str
    started_at: str | None = None
    completed_at: str | None = None


class AssessmentDetail(Assessment):
    findings: list[Finding] = Field(description="Findings this assessment reported last (open and resolved).")


class AssessmentList(_Out):
    items: list[Assessment]
    next_cursor: str | None = None


class LastAssessment(_Out):
    id: str
    target_version: str
    phase: str
    completed_at: str | None = None
    summary: SeverityCounts | None = None


# ---------------------------------------------------------------- overview


class ClusterOverview(_Out):
    version: str | None = None
    nodes: int
    nodes_ready: int


class IncidentCounts(_Out):
    open: int = Field(default=0, description="Open incidents.")
    critical: int = Field(default=0, description="Open incidents at critical.")


class RolloutCounts(_Out):
    active: int = 0


class AgentCounts(_Out):
    reporting: int
    silent: int
    missing: int = Field(description="Nodes without an agent heartbeat Lease.")


class DetectionCounts(_Out):
    last_24h: int = Field(description="Detections in the last 24 hours (every stored one has risk >= 0.3).")
    investigate: int = Field(description="... with risk at or above thresholds.investigate.")
    pause: int = Field(description="... with risk at or above thresholds.pause.")


class Behind(_Out):
    """Since when what is shown may be out of date: core cannot follow the cluster."""

    since: str
    all: bool = Field(description="The API server does not answer core at all.")
    resources: list[str] = Field(description="Otherwise: the resources core cannot follow now.")


class FixCounts(_Out):
    """The approved fixes that need attention (api.md, "Fixes")."""

    waiting: int = Field(description="Plans that wait for a person's approval.")
    watching: int = Field(description="Changes being made, watched or undone.")
    undo_failed: int = Field(description="Failed undos that nobody has confirmed to have seen.")


class Overview(_Out):
    cluster: ClusterOverview
    findings: SeverityCounts
    incidents: IncidentCounts
    rollouts: RolloutCounts
    agents: AgentCounts
    detections: DetectionCounts
    last_assessment: LastAssessment | None = None
    fixes: FixCounts
    behind: Behind | None = Field(description="null while core follows the cluster.")


# ---------------------------------------------------------------- KB


class KbList(_Out):
    kb_version: str
    items: list[KbEntrySummary]
    next_cursor: str | None = None


# ---------------------------------------------------------------- snapshots


class SnapshotInfo(_Out):
    id: str
    source: str
    trigger: str = Field(description="scheduled, assessment or on_demand.")
    collected_at: str
    server_version: str | None = None
    object_count: int
    nodefacts_count: int
    resource_counts: dict[str, int]
    node_versions: dict[str, str]
    warnings: list[str]


class SnapshotList(_Out):
    items: list[SnapshotInfo]
    next_cursor: str | None = None


class SnapshotChange(_Out):
    key: str
    patch: list[dict[str, Any]]


class SnapshotDiff(_Out):
    from_: str = Field(alias="from")
    to: str
    added: list[str]
    removed: list[str]
    changed: list[SnapshotChange]


# ---------------------------------------------------------------- change journal and timeline

ChangeActor = Literal["user", "controller", "unknown"]
ChangeCategory = Literal["workload", "config", "network", "scheduling", "policy", "node", "other"]
TimelineType = Literal["event", "change", "finding", "detection", "step", "remediation", "incident"]


class ChangeGeneration(_Out):
    before: int | None = None
    after: int | None = None


class ChangeDiffOp(_Out):
    """An RFC 6902 op plus `before` (data-formats §8). Absent members are omitted, not null."""

    op: Literal["add", "remove", "replace"]
    path: str = Field(description='JSON pointer; "" (the whole object) for a delete.')
    value: Any = Field(default=None, description="New value (add, replace). Absent on hidden values.")
    before: Any = Field(
        default=None, description="Previous value (replace, remove). Absent on hidden values."
    )
    key: str | None = Field(
        default=None,
        description="Hidden values only: the env name, ConfigMap key, annotation key or flag.",
    )
    value_changed: bool | None = Field(
        default=None, description="Hidden values only (always true): the value is not kept."
    )


class ChangeDiff(_Out):
    format: Literal["json-patch"]
    ops: list[ChangeDiffOp]
    redacted: bool = Field(
        description="A value other than an annotation value was lost to reduction: no automatic rollback."
    )


class Change(_Out):
    """A change record (data-formats §8, `kubepulse-change/v1`)."""

    id: str
    ts: str
    object: str = Field(description="Object key group/kind/namespace/name.")
    op: Literal["create", "update", "delete"]
    generation: ChangeGeneration
    manager: str | None = Field(description="managedFields manager (the tool); null for deletes.")
    manager_operation: str | None = None
    actor: ChangeActor
    category: ChangeCategory
    summary: list[str]
    fields: list[str]
    diff: ChangeDiff


class ChangeList(_Out):
    items: list[Change]
    next_cursor: str | None = None


class TimelineItem(_Out):
    ts: str
    type: TimelineType
    title: str
    ref: str = Field(description="Id of the item in its own endpoint (change id, finding id, ...).")
    object: str | None = Field(default=None, description="Key of the object the item is about, if any.")
    actor: ChangeActor | None = Field(default=None, description="change items only.")
    severity: Severity | None = Field(default=None, description="finding and incident items only.")
    rollout_id: str | None = Field(
        default=None, description="step items only: the rollout (GET /rollouts/{id}) the step belongs to."
    )


class Timeline(_Out):
    items: list[TimelineItem]
    next_cursor: str | None = None


# ---------------------------------------------------------------- incidents (data-formats §9)

IncidentType = Literal[
    "image_pull",
    "crash_loop",
    "oom",
    "config_error",
    "unschedulable",
    "probe_failure",
    "node_down",
    "node_pressure",
    "network",
    "unknown",
]
IncidentSeverity = Literal["low", "medium", "high", "critical"]


class IncidentEntity(_Out):
    kind: Literal["workload", "node", "cluster"]
    key: str = Field(description="Object key of the workload or node (/Node//<name>), or cluster.")


class IncidentCause(_Out):
    rule: str = Field(description="The matched cause-rule row (data-formats §9).")
    change_id: str | None = Field(default=None, description="The likely trigger change, if any.")
    confidence: float = Field(
        description="The row's fixed confidence: it ranks causes, it is not calibrated."
    )


class IncidentAffected(_Out):
    pods: int
    nodes: list[str]
    pod_keys: list[str] = Field(description="The first 50 affected pods, sorted.")
    workloads: list[str]


class IncidentTrigger(_Out):
    kind: Literal["reason", "event", "detection", "rule"]
    ref: str
    ts: str = Field(description="When the signal started.")


class IncidentLogLine(_Out):
    level: Literal["error", "warn", "info", "unknown"]
    text: str = Field(description="A masked log pattern, never a raw line. Untrusted text.")


class IncidentLastLog(_Out):
    """What a container logged last before it restarted (data-formats §9, `last_logs`)."""

    pod: str = Field(description="The pod's object key.")
    container: str
    at: str = Field(description="When the node agent saw the restart after which these words were new.")
    lines: list[IncidentLogLine] = Field(description="At most 3, in the order of the log.")


class IncidentMaintenance(_Out):
    """The planned maintenance an incident's signals started in (data-formats §9, "Planned maintenance")."""

    node: str = Field(description="The node under maintenance (the first by name when there are several).")
    nodes: list[str] = Field(
        default_factory=list,
        description="Every node of the incident under maintenance when it was decided, sorted. The "
        "lower severity lifts when the incident spreads to a node outside this list.",
    )
    change_id: str = Field(description="Its cordon record (GET /api/v1/changes/{id}).")
    manager: str | None = Field(default=None, description="The cordon record's manager (the tool).")
    since: str = Field(description="The cordon record's ts.")
    until: str | None = Field(
        default=None, description="When the maintenance ended (the uncordon); null while it goes on."
    )
    rollout_id: str | None = Field(
        default=None, description="The watched rollout the node belongs to, else null."
    )


class _IncidentBase(_Out):
    id: str
    entity: IncidentEntity
    state: Literal["open", "resolved"]
    opened_at: str
    resolved_at: str | None = None
    reopened_at: str | None = Field(default=None, description="The latest re-open, else null.")
    last_signal_at: str | None = None
    type: IncidentType
    severity: IncidentSeverity
    likely_cause: str
    cause: IncidentCause
    affected: IncidentAffected
    during_rollout: str | None = Field(
        default=None, description="The rollout id when one of the incident's nodes is in its upgraded cohort."
    )
    during_maintenance: bool = Field(
        default=False,
        description="The incident's signals started during planned maintenance on its nodes: reported, "
        "never suppressed, with a severity one level lower while it goes on. Never goes back to false.",
    )
    maintenance: IncidentMaintenance | None = Field(
        default=None,
        description="The planned maintenance it started in; set exactly when during_maintenance.",
    )
    linked_changes: list[str] = Field(description="Change ids, nearest before opening first (at most 50).")
    linked_findings: list[str]
    analyses: list[str] = Field(
        description="Incident analysis ids, oldest first (GET /api/v1/analyses/{id}). The controller never "
        "removes them; retention does, with the analysis."
    )


class IncidentSummary(_IncidentBase):
    """An incident (data-formats §9) without its triggers."""

    trigger_count: int


class IncidentList(_Out):
    items: list[IncidentSummary]
    next_cursor: str | None = None


class RollbackProposal(_Out):
    """A rollback computed from a change record (data-formats §9, "Rollback"). Never applied."""

    change_id: str
    object: str
    possible: bool
    reason: str | None = Field(default=None, description="Why no rollback is offered (possible is false).")
    patch: SuggestionPatch | None = Field(
        default=None,
        description="A json-patch whose test ops fail when the object moved on; null when not possible.",
    )
    description: str
    steps: list[str]
    notes: list[str] = Field(
        description="What the rollback leaves as it is (annotation values, kubelet version)."
    )
    undo: str | None = None


class IncidentChange(Change):
    """A linked change record (data-formats §8) with its rollback, computed when served."""

    likely_trigger: bool = Field(description="True for the incident's cause.change_id.")
    rollback: RollbackProposal


class IncidentTimelineItem(_Out):
    ts: str
    kind: Literal["opened", "reopened", "resolved", "trigger", "change"]
    ref: str = Field(description="The incident id, the trigger's ref or the change id.")
    title: str


class IncidentDetail(_IncidentBase):
    """`GET /incidents/{id}`: the incident with its triggers, linked changes and own timeline."""

    last_logs: list[IncidentLastLog] = Field(
        default_factory=list,
        description="The last log patterns of its containers before a restart, newest first, at most 5. "
        "Empty unless agent.logTemplates.enabled.",
    )
    triggers: list[IncidentTrigger]
    changes: list[IncidentChange]
    missing_changes: list[str] = Field(description="Linked change ids the store no longer holds.")
    timeline: list[IncidentTimelineItem]


# ---------------------------------------------------------------- incident analyses (data-formats §9)

AnalysisOutcome = Literal["ok", "insufficient_context", "rejected"]
AnalysisActionKind = Literal["rollback", "patch", "scale", "manual"]


class ActionValidation(_Out):
    """The data-formats §6 ValidationReport of one action's patch, without `suggestion_id`."""

    valid: bool = Field(
        description="True only when the patch passed schema and evidence and no step failed. "
        "Skipped steps are listed with the reason; sandbox is always skipped for incident actions."
    )
    unsafe: list[UnsafeFlag] = Field(description="ADR-0005 unsafe taxonomy; independent of valid.")
    steps: list[ValidationStep] = Field(
        description="All seven steps, in order. Reports stored before 2026-12-27 have six, without effect."
    )


class AnalysisAction(_Out):
    """One checked action of an incident analysis (data-formats §9). Never applied."""

    kind: AnalysisActionKind
    description: str
    change_id: str | None = Field(default=None, description="The rolled-back change (rollback only).")
    patch: SuggestionPatch | None = Field(
        default=None,
        description="rollback: computed by KubePulse from the change record; patch and scale: the model's; "
        "manual: null.",
    )
    patch_source: Literal["computed", "model"] | None = None
    risk: str
    undo: str
    citations: list[str] = Field(description="Pack item ids that support this action.")
    validation: ActionValidation | None = Field(
        default=None, description="null for manual actions (text only, not validated)."
    )
    notes: list[str] = Field(description="What KubePulse changed or could not check about this action.")


class DroppedAction(_Out):
    """An action of the answer that broke a rule (data-formats §9): not offered, with the reason."""

    index: int = Field(description="Its position in the model's answer.")
    kind: AnalysisActionKind
    description: str
    reason: str


class IncidentAnalysis(_Out):
    """data-formats §9 IncidentAnalysis. Text, ids and patches are re-hydrated (real values)."""

    id: str
    incident_id: str
    provider: str
    model: str
    prompt_version: str
    insufficient_context: bool
    probable_cause: str
    confidence: float = Field(description="The model's own estimate, 0 to 1; not calibrated.")
    citations: list[str] = Field(description="Pack item ids (I1, E1.., S1.., C1.., L1.., D1.., G1.., K1..).")
    actions: list[AnalysisAction]
    dropped_actions: list[DroppedAction]
    flags: list[str] = Field(description="Problems found in the answer that did not reject it.")
    created_at: str


class AnalysisCheck(_Out):
    name: Literal["schema", "citations"]
    status: Literal["pass", "fail", "skipped"]
    detail: str


class IncidentPackItemRef(_Out):
    id: str
    kind: Literal[
        "incident",
        "event",
        "status",
        "change",
        "log-template",
        "detection",
        "yaml",
        "configmap-keys",
        "node-labels",
        "kb",
    ]
    source: str


class IncidentPackSummary(_Out):
    items: list[IncidentPackItemRef]
    metadata: dict[str, Any] = Field(
        description="max_context_tokens, token_estimate, dropped, missing, log_templates, redaction."
    )


class AnalysisJob(_Out):
    """An incident analysis job (api.md, "Incident analyses"). The id is also the analysis id."""

    id: str
    incident_id: str
    state: RemediationState
    outcome: AnalysisOutcome | None = Field(
        default=None,
        description="Set when completed: ok, insufficient_context, or rejected "
        "(analysis is null; see checks).",
    )
    trigger: Literal["request", "auto"]
    provider: str
    model: str
    prompt_version: str
    pack_sha256: str = Field(
        description="sha256 of the redacted prompt: the same evidence gives the same hash."
    )
    requested_by: str
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = Field(default=None, description="Why a failed job has no answer.")
    analysis: IncidentAnalysis | None = Field(
        default=None, description="null until completed, and when the answer was rejected."
    )
    checks: list[AnalysisCheck] | None = Field(
        default=None, description="The answer checks; null until completed."
    )
    pack: IncidentPackSummary | None = Field(
        default=None, description="Item ids and sources sent; never texts."
    )
    provider_calls: int = Field(description="Audit records of this job (one per provider request).")


class AnalysisCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(
        default=None,
        max_length=64,
        description="Default: remediation.provider.type (openai-compatible).",
    )


class AnalysisCreated(_Out):
    id: str = Field(description="The analysis id; GET /api/v1/analyses/{id}.")
    reused: bool = Field(
        description="True when an earlier analysis of the same evidence answers the request (200)."
    )


# ---------------------------------------------------------------- nodes


class AgentStatus(_Out):
    state: Literal["reporting", "silent", "missing"]
    renewed_at: str | None = None
    lease_age_seconds: float | None = None


class DetectionSignal(_Out):
    feature: str = Field(description="Runtime feature (runtime/features.yaml).")
    entity: str
    delta: float = Field(description="In the feature's unit: observed minus expected (or threshold).")
    weight: float = Field(description="The signal's share of the entity's evidence.")
    source: Literal["nodereport"] | None = Field(
        default=None,
        description=(
            "nodereport when the value at the detection's window came from the node's NodeReport because "
            "the metrics store had no sample (data-formats §5, NodeReport fallback); null for the store."
        ),
    )
    series_feature: str | None = Field(
        default=None,
        description="The series-catalogue feature that charts this signal (GET /series/features), or null.",
    )


class Detection(_Out):
    """data-formats §5 Detection; each signal also carries `series_feature`."""

    id: str
    ts: str
    detector: str
    mode: Literal["baseline", "cohort", "step"]
    entity_kind: Literal["node", "workload", "cluster"]
    entity: str
    risk: float
    contributing_signals: list[DetectionSignal]
    explanation: str
    rollout_id: str | None = None
    step_id: str | None = None
    evaluated_at: str | None = Field(default=None, description="When core scored the window (UTC).")
    late: bool = Field(
        default=False,
        description="The window was scored after the metrics store came back; ts is still the window's end.",
    )


class DetectionList(_Out):
    items: list[Detection]
    next_cursor: str | None = None


class NodeDetections(_Out):
    count: int = Field(description="Detections for the node in the last 24 hours.")
    max_risk: float | None = Field(default=None, description="Highest risk among them; null when count is 0.")


class Node(_Out):
    name: str
    ready: bool | None = None
    roles: list[str]
    kubelet_version: str | None = None
    unschedulable: bool
    taints: list[dict[str, Any]]
    facts: dict[str, Any] | None = Field(
        default=None, description="NodeFacts record (data-formats §2), redacted."
    )
    report: dict[str, Any] | None = Field(default=None, description="NodeReport status (crds.md).")
    agent: AgentStatus
    open_findings: int
    detections_24h: NodeDetections
    risk: float | None = Field(
        default=None, description="Runtime risk (Phase 2 runtime track); null until then."
    )


class NodeDetail(Node):
    findings: list[Finding]
    detections: list[Detection] = Field(
        description="The node's detections of the last 24 hours, newest first, at most 20."
    )


class NodeList(_Out):
    items: list[Node]
    next_cursor: str | None = None


# ---------------------------------------------------------------- rollouts (data-formats §5)

RolloutPhase = Literal["Watching", "Completed", "Aborted"]
RolloutReason = Literal["Superseded", "MonitorDeleted"]
RolloutKind = Literal["kubeadm", "managed-nodepool", "cluster-api", "manual"]
StepKind = Literal["cp_upgrade", "node_cordon", "node_drain", "node_upgrade", "node_uncordon", "node_replace"]
RecommendedAction = Literal["continue", "investigate", "pause"]


class RolloutStep(_Out):
    """data-formats §5 RolloutStep. `ts_end` is null while the step goes on."""

    id: str
    kind: StepKind
    node: str
    ts_start: str
    ts_end: str | None = None


class RecommendationHysteresis(_Out):
    state: RecommendedAction = Field(description="The level this window's risk alone gives.")
    since: str | None = Field(default=None, description="When the action last changed.")


class RolloutRecommendation(_Out):
    """data-formats §5 Recommendation (advisory: KubePulse never pauses anything)."""

    rollout_id: str
    ts: str | None = Field(default=None, description="The evaluated window's end.")
    action: RecommendedAction = Field(description="After hysteresis.")
    risk: float = Field(description="This window's weighted risk over tied detections.")
    reasons: list[str] = Field(description="Detection ids (GET /detections/{id}).")
    hysteresis: RecommendationHysteresis


class CohortCounts(_Out):
    upgraded: int
    pending: int


class CohortNodes(_Out):
    upgraded: list[str]
    pending: list[str]


class RolloutContext(_Out):
    """data-formats §5 RolloutContext: every stored step, oldest first."""

    rollout_id: str
    kind: RolloutKind
    from_version: str
    to_version: str
    started_at: str
    ended_at: str | None = None
    steps: list[RolloutStep]
    cohorts: CohortNodes


class Rollout(_Out):
    """A tracked rollout (api.md, "Rollouts")."""

    id: str
    name: str | None = Field(default=None, description="The RolloutMonitor; null when tracked without one.")
    origin: Literal["auto", "user"]
    phase: RolloutPhase
    reason: RolloutReason | None = Field(
        default=None,
        description="Aborted only: Superseded (a newer monitor took over) or MonitorDeleted; else null.",
    )
    kind: RolloutKind
    from_version: str
    to_version: str = Field(description='"" until the target is known.')
    started_at: str
    ended_at: str | None = None
    cohorts: CohortCounts
    current_step: RolloutStep | None = Field(default=None, description="The latest step to start.")
    recommendation: RolloutRecommendation | None = Field(
        default=None, description="The latest evaluated window's; null until the first one."
    )
    updated_at: str


class RiskThresholds(_Out):
    """`intelligence.runtime.thresholds`: a window's risk at or above these gives the level."""

    investigate: float
    pause: float


class RolloutDetail(Rollout):
    context: RolloutContext
    history: list[RolloutRecommendation] = Field(
        description="One per evaluated window, oldest first, at most the latest 1,440."
    )
    thresholds: RiskThresholds = Field(
        description="The risk thresholds core scores with now (configuration, not stored per rollout)."
    )
    reference_seconds: int = Field(
        description=(
            "The cohort reference period: preWindows x windowSeconds. The default `from` of "
            "/cohorts is started_at minus this."
        )
    )


class RolloutList(_Out):
    items: list[Rollout]
    next_cursor: str | None = None


class CohortPoints(_Out):
    cohort: Literal["upgraded", "pending"]
    nodes: list[str]
    points: list[tuple[str, float]] = Field(description="[ts, median over the cohort's nodes with a sample].")


class CohortSeries(_Out):
    feature: str
    unit: str
    from_: str = Field(alias="from")
    to: str
    step: int
    series: list[CohortPoints]
    steps: list[RolloutStep]


# ---------------------------------------------------------------- audit

AuditType = Literal["action", "provider_call"]


class ProviderCallRecord(_Out):
    """data-formats §6 ProviderCall: one HTTP request to the LLM provider, redacted prompt included."""

    id: str
    ts: str
    kind: str = Field(description="remediation, incident_analysis or fix_choice.")
    provider: str
    model: str
    params: dict[str, Any]
    prompt_sha256: str
    prompt_redacted: str
    response: str | None = None
    outcome: str = Field(
        description="ok, http_<status>, timeout, transport_error, malformed or no_recording."
    )
    error: str | None = None
    latency_ms: int
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None
    suggestion_id: str | None = Field(default=None, description="The remediation job (kind remediation).")
    analysis_id: str | None = Field(
        default=None, description="The incident analysis (kind incident_analysis)."
    )
    fix_id: str | None = Field(default=None, description="The fix (kind fix_choice).")


class AuditAction(_Out):
    id: int
    ts: str
    actor: str
    action: str
    target: str | None = None
    request_id: str | None = None
    detail: dict[str, Any]


class AuditItem(_Out):
    ts: str
    type: AuditType
    ref: str = Field(description="The provider call id, or the action id as text.")
    provider_call: ProviderCallRecord | None = None
    action: AuditAction | None = None


class AuditList(_Out):
    items: list[AuditItem]
    next_cursor: str | None = None


# ---------------------------------------------------------------- settings (api.md "Settings")

SettingKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9.]{0,127}$")]


class SettingOverride(_Out):
    value: Any = Field(description="The stored override value.")
    updated_at: str
    updated_by: str = Field(description="The actor that set it (token, or the oidc user later).")


class SettingField(_Out):
    """One runtime-writable key (config.md "Runtime overrides")."""

    key: str = Field(description="Dotted camelCase path as config.yaml writes it.")
    applies: Literal["live", "restart"] = Field(
        description="live: applied within 10 s on every replica; restart: at each replica's next start."
    )
    value: Any = Field(description="The value in effect on this replica.")
    origin: Literal["config", "override"] = Field(
        description="override when the value in effect comes from a runtime override, else config."
    )
    config_value: Any = Field(description="The configuration file's value.")
    override: SettingOverride | None = Field(default=None, description="The stored override, if any.")
    pending_restart: bool = Field(
        description="A restart key whose stored override (or its absence) differs from what this replica "
        "applied when it started."
    )
    description: str
    value_schema: dict[str, Any] = Field(description="JSON Schema of the value (type, enum, bounds).")


class RejectedOverride(_Out):
    key: str
    reason: str = Field(description="Why this replica does not apply it; never the value.")


class SettingsView(_Out):
    """`GET /settings` and the answer of `PUT /settings`."""

    settings: dict[str, Any] = Field(
        description="The configuration in effect, as config.yaml writes it. Secret names only; URL "
        "user-info and query values are <redacted>."
    )
    fields: list[SettingField] = Field(description="Every runtime-writable key, in config.md order.")
    rejected: list[RejectedOverride] = Field(description="Stored overrides this replica could not apply.")
    writes_enabled: bool = Field(description="False in auth mode none.")


class SettingsUpdate(BaseModel):
    """`PUT /settings`: overrides to store (`set`) and to delete (`reset`)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    set_values: dict[SettingKey, Any] = Field(
        default_factory=dict, alias="set", description="key -> value to store as an override."
    )
    reset: list[SettingKey] = Field(
        default_factory=list, description="Keys whose override is deleted, so the file's value applies."
    )

    @model_validator(mode="after")
    def _keys(self) -> SettingsUpdate:
        total = len(self.set_values) + len(self.reset)
        if total == 0:
            raise ValueError("name at least one key in set or reset")
        if total > 50:
            raise ValueError("at most 50 keys per request")
        if len(set(self.reset)) != len(self.reset):
            raise ValueError("a key is listed twice in reset")
        if set(self.set_values) & set(self.reset):
            raise ValueError("a key is in both set and reset")
        return self


# ---------------------------------------------------------------- workloads (api.md "Workloads")

WorkloadKind = Literal["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "CronJob"]
WorkloadStatus = Literal[
    "available",
    "progressing",
    "degraded",
    "failed",
    "complete",
    "suspended",
    "scaled_down",
    "scheduled",
    "unknown",
]


class WorkloadOwner(_Out):
    kind: str
    name: str


class WorkloadReplicas(_Out):
    desired: int
    ready: int
    available: int
    updated: int | None = Field(default=None, description="null for a ReplicaSet.")


class WorkloadJob(_Out):
    """Job and CronJob counters; null where the kind has no such field."""

    active: int = Field(description="Job: active pods; CronJob: running Jobs.")
    succeeded: int | None = None
    failed: int | None = None
    completions: int | None = None
    schedule: str | None = None
    last_schedule_time: str | None = None
    last_successful_time: str | None = None


class WorkloadImage(_Out):
    container: str
    image: str
    init: bool


class WorkloadPods(_Out):
    total: int = Field(description="Current pods whose controller chain reaches this workload.")
    ready: int
    restarts: int = Field(description="restartCount summed over the current pods' containers.")


class Workload(_Out):
    """A workload from the cluster cache (api.md "Workloads"). No risk or log-template data yet."""

    key: str = Field(description="Object key group/kind/namespace/name (an incident's entity key).")
    api_version: str
    kind: WorkloadKind
    namespace: str
    name: str
    created_at: str | None = None
    owner: WorkloadOwner | None = Field(default=None, description="The controller ownerReference.")
    status: WorkloadStatus
    replicas: WorkloadReplicas | None = Field(default=None, description="null for Jobs and CronJobs.")
    job: WorkloadJob | None = Field(default=None, description="Jobs and CronJobs only.")
    images: list[WorkloadImage]
    pods: WorkloadPods
    open_findings: int
    open_incidents: int


class WorkloadCondition(_Out):
    type: str
    status: str
    reason: str | None = None
    message: str | None = Field(
        default=None, description="Scrubbed of credentials, at most 1,024 characters."
    )
    last_transition_time: str | None = None


class WorkloadPod(_Out):
    name: str
    node: str | None = None
    phase: str | None = None
    ready: bool
    restarts: int
    waiting_reason: str | None = Field(default=None, description="The first waiting container's reason.")


class WorkloadDetail(Workload):
    selector: dict[str, str] = Field(description="spec.selector.matchLabels ({} when absent).")
    conditions: list[WorkloadCondition]
    pod_list: list[WorkloadPod] = Field(description="Up to 100 of the workload's current pods, by name.")


class WorkloadList(_Out):
    items: list[Workload]
    next_cursor: str | None = None


# ---------------------------------------------------------------- map (api.md "Map")

MapPodState = Literal[
    "ready", "starting", "not_ready", "failing", "unschedulable", "blocked", "leaving", "finished"
]
MapAttention = Literal["now", "next_upgrade"] | None
_ATTENTION = "now: something is wrong. next_upgrade: an upgrade would be held up or break it."


class MapStates(_Out):
    """Pods by state."""

    ready: int
    starting: int
    not_ready: int
    failing: int
    unschedulable: int
    blocked: int
    leaving: int
    finished: int


class MapFinding(_Out):
    id: str
    kb_id: str
    severity: Severity


class MapIncident(_Out):
    id: str
    type: str
    severity: Severity


class _MapFindings(_Out):
    open_findings: int
    findings: list[MapFinding] = Field(description="At most three, worst first.")


class _MapIncidents(_MapFindings):
    open_incidents: int
    incidents: list[MapIncident] = Field(description="At most three, worst first.")


class MapPod(_Out):
    namespace: str
    name: str
    app: str = Field(description="Key of the MapApp it belongs to.")
    node: str | None = Field(description="null without one. It can name a node that is gone.")
    state: MapPodState
    reason: str | None
    message: str | None = Field(description="The scheduler's, for `unschedulable` only.")
    restarts: int
    blocked_by: str | None = Field(description="Key of the budget that holds a `blocked` pod.")
    created_at: str | None


class MapNode(_MapIncidents):
    name: str
    ready: bool
    control_plane: bool
    version: str | None
    cordoned: bool
    conditions: list[str] = Field(description="Abnormal conditions that are True.")
    agent: Literal["reporting", "silent", "missing"]
    zone: str | None
    pool: str | None
    upgrade: Literal["upgrading", "upgraded", "draining", "waiting"] | None = Field(
        description="Only while a rollout is watched."
    )
    pods: MapStates
    attention: MapAttention = Field(description=_ATTENTION)


class MapGroup(_Out):
    """The nodes of one zone and node pool, at level `groups`."""

    key: str = Field(description="<zone>/<pool>, for GET /map/nodes?group=.")
    zone: str | None
    pool: str | None
    nodes: int
    nodes_ready: int
    cordoned: int
    upgraded: int | None = Field(description="null without a watched rollout.")
    versions: dict[str, int]
    pods: int
    attention_nodes: int


class MapApp(_MapIncidents):
    """The pods under one controller, or a pod without one."""

    key: str = Field(description="Object key group/kind/namespace/name (an incident's entity key).")
    kind: str
    namespace: str
    name: str
    system: bool
    static: bool = Field(description="The copies of a static pod, named without the node.")
    workloads: list[str] = Field(
        description="Keys of the workloads below it that the map does not list by themselves."
    )
    status: WorkloadStatus | None
    desired: int | None
    pods: MapStates
    attention: MapAttention = Field(description=_ATTENTION)


class MapAppPods(_Out):
    app: str
    pods: int
    ready: int


class MapWay(_MapFindings):
    """What leads to an app: a Service or an Ingress."""

    key: str
    kind: Literal["Service", "Ingress"]
    namespace: str
    name: str
    type: str | None = Field(description="A Service's type; null for an Ingress.")
    hosts: list[str]
    services: list[str] = Field(description="An Ingress: keys of the Services it sends to.")
    missing: list[str] = Field(description="An Ingress: keys of Services that do not exist.")
    apps: list[MapAppPods]
    state: Literal["ok", "no_ready_pods", "no_pods", "no_selector", "missing_service", "unknown"]
    attention: MapAttention = Field(description=_ATTENTION)


class MapGuard(_MapFindings):
    """What can hold up a drain or refuse a change: a disruption budget or a webhook configuration."""

    key: str
    kind: str
    namespace: str
    name: str
    state: Literal[
        "ok",
        "blocking",
        "none_allowed",
        "none_now",
        "no_pods",
        "down",
        "one_pod",
        "one_node",
        "outside",
        "unknown",
    ]
    allowed: int | None = Field(description="A budget: how many pods may go now.")
    holds: list[str] = Field(description="A budget: the cordoned nodes it holds.")
    fail_closed: bool | None = Field(description="A webhook configuration: one has failurePolicy Fail.")
    services: list[str] = Field(description="A webhook configuration: keys of its backends.")
    apps: list[MapAppPods]
    attention: MapAttention = Field(description=_ATTENTION)


class MapSelection(_Out):
    """A setting that would pick other nodes after the upgrade."""

    object: str
    kind: str
    namespace: str
    name: str
    field: str | None
    selector: str | None
    taint: str | None
    target_version: str | None
    before: list[str] = Field(description="At most 200 names.")
    after: list[str] = Field(description="At most 200 names.")
    before_count: int
    after_count: int
    attention: MapAttention = Field(description=_ATTENTION)
    finding: MapFinding


class MapAttentionCounts(_Out):
    """What needs somebody now in the whole cluster, each problem once; and the parts an upgrade concerns."""

    pods: int
    nodes: int = Field(description="Those that need attention for more than one of their pods.")
    apps: int = Field(description="Those that need attention for more than one of their pods.")
    ways: int
    guards: int = Field(description="Without the budgets whose pods are `blocked`.")
    next_upgrade: int = Field(description="Parts of any kind with attention `next_upgrade`.")


class MapElsewhere(_Out):
    """Open findings and incidents about objects the map does not draw."""

    findings: int
    incidents: int


class MapTotals(_Out):
    nodes: int
    nodes_ready: int
    apps: int
    pods: int = Field(description="Without the finished ones.")
    finished_jobs: int
    states: MapStates
    attention: MapAttentionCounts
    elsewhere: MapElsewhere


class MapUpgrade(_Out):
    rollout_id: str
    from_version: str
    to_version: str
    started_at: str
    upgraded: int
    pending: int
    action: str | None


class MapOmitted(_Out):
    """How many parts each list leaves out."""

    nodes: int
    groups: int
    apps: int
    ways: int
    guards: int
    selections: int
    pods: int


class ClusterMap(_Out):
    revision: str = Field(description="Changes with the content; also the ETag.")
    generated_at: str
    synced: bool
    unread: list[str] = Field(description="Resources core could not list.")
    behind: Behind | None = Field(description="null while core follows the cluster.")
    level: Literal["pods", "nodes", "groups"]
    totals: MapTotals
    upgrade: MapUpgrade | None
    incidents: list[MapIncident] = Field(description="Open incidents about the whole cluster.")
    nodes: list[MapNode]
    groups: list[MapGroup]
    apps: list[MapApp]
    ways: list[MapWay]
    guards: list[MapGuard]
    selections: list[MapSelection]
    pods: list[MapPod]
    omitted: MapOmitted


class MapPodList(_Out):
    items: list[MapPod]
    next_cursor: str | None = None


class MapNodeList(_Out):
    items: list[MapNode]
    next_cursor: str | None = None


# ---------------------------------------------------------------- about (api.md "About")


class AboutRedaction(_Out):
    enabled: bool
    mask: list[str]


class AboutRemediation(_Out):
    mode: Literal["none", "advise", "pull-request"]
    provider: str
    model: str
    endpoint: str = Field(description="The provider baseUrl cut to scheme, host and port.")
    cluster_local: bool = Field(description="Whether prompts stay inside the cluster.")
    api_key_secret: str = Field(description='The Secret\'s name, "" when none. The key is never returned.')
    api_key_file: str | None = Field(default=None, description="The path core reads the key from.")
    api_key_mounted: bool = Field(description="Whether that file exists now.")
    redaction: AboutRedaction


class AboutIncidents(_Out):
    enabled: bool
    explain: Literal["off", "on_demand", "auto"]


class About(_Out):
    version: str
    commit: str | None = Field(default=None, description="The git commit of the image; null when unknown.")
    auth_mode: Literal["none", "token", "oidc"]
    writes_enabled: bool
    cluster_name: str
    store: Literal["sqlite", "postgres"]
    leader: bool
    started_at: str
    remediation: AboutRemediation
    incidents: AboutIncidents

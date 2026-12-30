"""Models of the approved fixes (data-formats §11; api.md, "Fixes"), apart from models.py for its size."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from kubepulse.api.models import UnsafeFlag, _Out

FixState = Literal[
    "planning",
    "choosing",
    "checking",
    "awaiting_approval",
    "applying",
    "verifying",
    "undoing",
    "partly_works",
    "undo_failed",
    "fixed",
    "undone",
    "superseded",
    "no_action",
    "refused",
    "rejected",
    "expired",
    "failed",
]
FixAction = Literal[
    "rollback_change",
    "previous_revision",
    "restart_workload",
    "raise_memory_limit",
    "accept_new_label",
    "add_toleration",
    "scale_out",
    "relax_pdb",
]
FixVerdict = Literal["works", "does_not_work", "cannot_tell", "partly_works"]


class FixTrigger(_Out):
    type: Literal["finding", "incident"]
    id: str


class FixTarget(_Out):
    api_version: str = Field(alias="apiVersion")
    kind: str
    namespace: str | None = Field(description="null for a cluster-scoped object.")
    name: str
    uid: str | None = Field(description="null when core does not know it; such a change is advice only.")


class FixRevision(_Out):
    replica_set: str
    uid: str


class FixPreviousRevision(FixRevision):
    replaces: FixRevision = Field(description="The ReplicaSet the Deployment runs now.")


class FixDiffEntry(_Out):
    path: str = Field(description="JSON pointer into the object.")
    before: Any = Field(description="null when there is no value.")
    after: Any = Field(description="null when the value goes away.")
    hidden: bool = Field(description="KubePulse never stores this value: both sides read <redacted>.")


class FixEffect(_Out):
    result: Literal["pass", "unknown"]
    detail: str


class FixDryRun(_Out):
    result: Literal["pass", "fail", "not_run"]
    detail: str


class FixCandidate(_Out):
    """One possible change, computed by code. No value in it comes from a model."""

    id: str = Field(description="A1 to A6, in the order in which the list is shown.")
    action: FixAction
    title: str
    target: FixTarget
    operations: list[dict[str, Any]] | None = Field(
        description="RFC 6902, with a test for every field it changes. null for previous_revision."
    )
    previous_revision: FixPreviousRevision | None
    diff: list[FixDiffEntry]
    effect: FixEffect = Field(description="Whether the change would remove the cause.")
    dry_run: FixDryRun
    unsafe: list[UnsafeFlag] = Field(description="A borderline flag is a warning; any other forbids it.")
    approvable: bool
    not_approvable_reason: str | None = Field(description="null when a person can approve it.")
    rule_rank: int = Field(description="The place in the fixed order, 1 first.")
    restarts_pods: bool
    works_when: str
    hold_s: int = Field(description="How long everything must hold before it counts as working.")
    wait_s: int = Field(description="Without a verdict after this time the change is undone.")
    undo_summary: str


class FixDropped(_Out):
    action: FixAction
    title: str
    reason: str


class FixChoice(_Out):
    by: Literal["model", "rules"]
    candidate_id: str | None = Field(description="null when the model said that none of them helps.")
    explanation: str | None = Field(description="The model's own words: untrusted, plain text.")
    citations: list[str]
    model: str | None
    prompt_version: str | None
    order_seed: int
    latency_ms: int | None
    agrees_with_rules: bool | None
    error: str | None = Field(description="Why there is no answer of the model (by rules).")


class FixApproval(_Out):
    candidate_id: str
    by: str = Field(description="The identity the API authenticated.")
    stated_name: str = Field(description="What the person typed. It is not verified.")
    name_verified: Literal[False]
    at: str


class FixSignal(_Out):
    name: str
    label: str
    source: str
    result: Literal["met", "not_met", "missing"]
    before: str | None = Field(description="The value just before the change; null when nobody could tell.")
    target: str
    value: str | None
    since: str = Field(description="Since when the result is what it is.")


class FixVerification(_Out):
    started_at: str = Field(description="When the change was made.")
    undo_at: str = Field(description="Without a verdict by then the fixer undoes the change on its own.")
    verdict: FixVerdict | None
    detail: str
    signals: list[FixSignal]


class FixRemaining(_Out):
    path: str
    now: Any
    before: Any


class FixChangedBy(_Out):
    manager: str | None
    at: str | None


class FixAcknowledgement(_Out):
    by: str
    stated_name: str
    at: str


class FixUndo(_Out):
    reason: Literal["does_not_work", "cannot_tell", "no_verdict", "requested"] | None
    requested_by: str | None
    result: Literal["restored", "superseded", "failed"] | None = Field(description="null until it ended.")
    started_at: str | None
    completed_at: str | None
    remaining: list[FixRemaining] = Field(description="Fields that do not hold their old value.")
    changed_by: FixChangedBy | None = Field(description="Who changed the same fields after the fix.")
    error: str | None
    command: str | None = Field(description="What a person can run when the undo failed.")
    acknowledged: FixAcknowledgement | None


class FixPackItem(_Out):
    id: str
    kind: str
    source: str


class FixPack(_Out):
    """What the model got to see: ids, kinds and sources, never texts."""

    items: list[FixPackItem]
    metadata: dict[str, Any]


class FixTimelineEntry(_Out):
    at: str
    state: FixState
    text: str = Field(description="One sentence for people.")


class FixSummary(_Out):
    """data-formats §11, without `pack` and `timeline`."""

    format: Literal["kubepulse-fix/v1"]
    id: str
    state: FixState
    trigger: FixTrigger
    requested_by: str
    created_at: str
    expires_at: str | None = Field(description="When a plan can no longer be approved.")
    plan_hash: str | None = Field(description="What an approval names; null when nothing can be approved.")
    candidates: list[FixCandidate]
    dropped: list[FixDropped]
    choice: FixChoice | None
    approval: FixApproval | None
    verification: FixVerification | None
    undo: FixUndo | None
    error: str | None


class Fix(FixSummary):
    """data-formats §11: one attempt to repair the cause of a finding or an incident."""

    pack: FixPack | None = Field(description="null when no model was asked.")
    timeline: list[FixTimelineEntry] = Field(description="One entry per change of state, the oldest first.")


class FixList(_Out):
    items: list[FixSummary]
    next_cursor: str | None = None


# ---------------------------------------------------------------- requests


class FixCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: bool = Field(default=True, description="false: do not ask the model, use the fixed order.")


class FixCreated(_Out):
    id: str = Field(description="The fix id; GET /api/v1/fixes/{id}.")


class FixApprove(BaseModel):
    """`stated_name` has at most 80 characters. Like every other refusal this one comes in its order, so the
    limit here only bounds the body."""

    model_config = ConfigDict(extra="forbid")

    plan_hash: str = Field(max_length=64, description="The plan_hash of the fix as the person saw it.")
    candidate_id: str = Field(max_length=8)
    stated_name: str = Field(max_length=1000, description="1 to 80 characters. Shown as not verified.")


class FixReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


class FixAcknowledge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stated_name: str = Field(max_length=1000, description="1 to 80 characters. Shown as not verified.")


# ---------------------------------------------------------------- what the operator allows


class FixAllowedObject(_Out):
    api_version: str = Field(alias="apiVersion")
    kind: str
    namespace: str | None
    name: str


class FixModel(_Out):
    name: str
    reachable: bool | None = Field(description="The last request to it, by any feature; null before one.")
    same_node: bool | None = Field(
        description="Whether it runs on core's own node; null for a model outside the cluster, and when "
        "core cannot tell."
    )


class FixerStatus(_Out):
    ready: bool = Field(description="It renewed its Lease within the last 30 s.")
    last_seen: str | None


class FixPolicy(_Out):
    """Whether fixing is possible now, and what may be changed. A fix can be asked for and approved when
    `enabled` is true, `paused` is false and `unacknowledged_fix_id` is null."""

    enabled: bool
    paused: bool = Field(description="The switch alone, not a failed undo.")
    pause_reason: str | None
    unacknowledged_fix_id: str | None = Field(
        description="A fix whose undo failed and that nobody has confirmed to have seen."
    )
    namespaces: list[str]
    objects: list[FixAllowedObject]
    actions: list[FixAction]
    max_per_hour: int
    approval_ttl_minutes: int
    model: FixModel | None = Field(description="null when no model is asked.")
    fixer: FixerStatus
    typical_choice_seconds: int | None = Field(description="The median of a model's last 20 picks.")
    changed_by: str | None = Field(description="Who last set the pause; null when nobody has.")
    changed_at: str | None

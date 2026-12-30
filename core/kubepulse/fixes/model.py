"""The plan of a fix: candidates, what was left out, and what the operator allows (data-formats §11).

The fixer reads a candidate from the RemediationFix resource as `kubepulse.fixer.model.Candidate`, and
`plan_hash` is computed over exactly that form. `Candidate` here holds the same change plus what a
person and the model need to judge it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Final, Literal

from kubepulse.fixer import model as fixer
from kubepulse.fixer.allow import AllowList, ObjectRef
from kubepulse.fixer.model import PREVIOUS_REVISION, Revision, Target, plan_hash
from kubepulse.remediation.effect import Effect
from kubepulse.remediation.unsafe import UnsafeFlag

ROLLBACK_CHANGE: Final = "rollback_change"
RESTART_WORKLOAD: Final = "restart_workload"
RAISE_MEMORY_LIMIT: Final = "raise_memory_limit"
ACCEPT_NEW_LABEL: Final = "accept_new_label"
ADD_TOLERATION: Final = "add_toleration"
SCALE_OUT: Final = "scale_out"
RELAX_PDB: Final = "relax_pdb"
# In the order the rules rank them.
ACTIONS: Final = (
    ROLLBACK_CHANGE,
    PREVIOUS_REVISION,
    RESTART_WORKLOAD,
    RAISE_MEMORY_LIMIT,
    ACCEPT_NEW_LABEL,
    ADD_TOLERATION,
    SCALE_OUT,
    RELAX_PDB,
)
MAX_CANDIDATES: Final = 6

DryRunResult = Literal["pass", "fail", "not_run"]


@dataclass(frozen=True)
class DiffEntry:
    """One changed field, for people and for the model. None stands for an absent value."""

    path: str
    before: Any
    after: Any
    hidden: bool = False  # KubePulse never stores the values: both sides read <redacted>

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class DryRun:
    """What the API server said to the fixer when it tried the change without keeping it."""

    result: DryRunResult = "not_run"
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"result": self.result, "detail": self.detail}


@dataclass(frozen=True)
class Candidate:
    id: str
    action: str
    title: str
    target: Target
    operations: tuple[Mapping[str, Any], ...] | None  # None for previous_revision
    previous_revision: Revision | None
    replaces: Revision | None
    diff: tuple[DiffEntry, ...]
    effect: Effect
    unsafe: tuple[UnsafeFlag, ...]
    refusal: str | None  # why nobody can approve it here, as far as that is known without a dry run
    rule_rank: int
    restarts_pods: bool
    works_when: str
    hold_s: int
    wait_s: int
    undo_summary: str
    dry_run: DryRun = field(default_factory=DryRun)

    @property
    def not_approvable_reason(self) -> str | None:
        if self.refusal is not None or self.dry_run.result == "pass":
            return self.refusal
        if self.dry_run.result == "fail":
            return f"the dry run failed: {self.dry_run.detail}"
        return "the dry run has not run yet"

    @property
    def approvable(self) -> bool:
        return self.not_approvable_reason is None

    def for_fixer(self) -> fixer.Candidate:
        """The part that the fixer reads and that `plan_hash` covers."""
        return fixer.Candidate(
            id=self.id,
            action=self.action,
            target=self.target,
            operations=self.operations,
            previous_revision=self.previous_revision,
            replaces=self.replaces,
            hold_s=self.hold_s,
            wait_s=self.wait_s,
        )

    def resource(self) -> dict[str, Any]:
        """One entry of `spec.candidates` in a RemediationFix (crds.md)."""
        target = {"apiVersion": self.target.api_version, "kind": self.target.kind}
        if self.target.namespace:
            target["namespace"] = self.target.namespace
        change: dict[str, Any]
        if self.previous_revision is not None and self.replaces is not None:
            replaces = {"replicaSet": self.replaces.replica_set, "uid": self.replaces.uid}
            change = {
                "previousRevision": {
                    "replicaSet": self.previous_revision.replica_set,
                    "uid": self.previous_revision.uid,
                    "replaces": replaces,
                }
            }
        else:
            change = {"operations": [dict(op) for op in self.operations or ()]}
        return {
            "id": self.id,
            "action": self.action,
            "target": {**target, "name": self.target.name, "uid": self.target.uid},
            **change,
            "holdSeconds": self.hold_s,
            "waitSeconds": self.wait_s,
        }

    def to_dict(self) -> dict[str, Any]:
        """The §11 Candidate, keys in spec order."""
        previous = None
        if self.previous_revision is not None and self.replaces is not None:
            previous = {
                **dataclasses.asdict(self.previous_revision),
                "replaces": dataclasses.asdict(self.replaces),
            }
        return {
            "id": self.id,
            "action": self.action,
            "title": self.title,
            "target": {
                "apiVersion": self.target.api_version,
                "kind": self.target.kind,
                "namespace": self.target.namespace or None,
                "name": self.target.name,
                "uid": self.target.uid,
            },
            "operations": None if self.operations is None else [dict(op) for op in self.operations],
            "previous_revision": previous,
            "diff": [entry.to_dict() for entry in self.diff],
            "effect": {"result": self.effect.result, "detail": self.effect.detail},
            "dry_run": self.dry_run.to_dict(),
            "unsafe": [flag.to_dict() for flag in self.unsafe],
            "approvable": self.approvable,
            "not_approvable_reason": self.not_approvable_reason,
            "rule_rank": self.rule_rank,
            "restarts_pods": self.restarts_pods,
            "works_when": self.works_when,
            "hold_s": self.hold_s,
            "wait_s": self.wait_s,
            "undo_summary": self.undo_summary,
        }


@dataclass(frozen=True)
class Tried:
    """A change that was made for the same finding or incident, and undone because it did not work."""

    action: str
    target: Target
    operations: tuple[Mapping[str, Any], ...] | None
    revision: str | None  # previous_revision: the uid of the ReplicaSet it went back to
    at: str  # when the change was made
    detail: str  # why it was judged not to work
    no_room: bool = False  # no node had room for a new pod, so a memory limit was never reached


@dataclass(frozen=True)
class Dropped:
    """A change that was considered and left out, with the reason a person gets to read."""

    action: str
    title: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class Plan:
    """What could repair one finding or incident. No candidate is a complete answer: there is no fix."""

    candidates: tuple[Candidate, ...]  # A1 first
    dropped: tuple[Dropped, ...]
    order_seed: int

    @cached_property
    def for_fixer(self) -> tuple[Candidate, ...]:
        """The candidates that only wait for their dry run. The others are advice."""
        return tuple(c for c in self.candidates if c.refusal is None)

    @cached_property
    def plan_hash(self) -> str | None:
        return plan_hash([c.for_fixer() for c in self.for_fixer]) if self.for_fixer else None

    @property
    def first_by_rule(self) -> Candidate | None:
        return min(self.candidates, key=lambda c: c.rule_rank, default=None)

    def candidate(self, candidate_id: str | None) -> Candidate | None:
        return next((c for c in self.candidates if c.id == candidate_id), None)

    def with_dry_runs(self, results: Mapping[str, DryRun]) -> Plan:
        """The same plan with what the fixer found out, by candidate id."""
        return dataclasses.replace(
            self,
            candidates=tuple(
                dataclasses.replace(c, dry_run=results.get(c.id, c.dry_run)) for c in self.candidates
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        """The parts of the §11 fix that come from the plan."""
        return {
            "plan_hash": self.plan_hash,
            "candidates": [c.to_dict() for c in self.candidates],
            "dropped": [d.to_dict() for d in self.dropped],
        }


# ---------------------------------------------------------------- what the operator allows


@dataclass(frozen=True)
class Policy:
    """`remediation.fix.namespaces`, `objects` and `actions`. Without a list nothing can be approved, so
    every candidate is advice only."""

    allow: AllowList | None = None
    actions: frozenset[str] = frozenset(ACTIONS)
    pull_requests: bool = False  # `remediation.mode: pull-request`: there is a way for a GitOps object

    def why_not(self, action: str, target: Target) -> str | None:
        """Why the operator does not let KubePulse make this change, or None."""
        if self.allow is None:
            return "KubePulse may change nothing in this cluster, so this is advice only"
        if reason := self.allow.why_not(target):
            return reason
        if action not in self.actions:
            return f"the action {action} is switched off here"
        return None

    def names(self, target: Target) -> bool:
        """Whether the operator listed this very object."""
        ref = ObjectRef(target.api_version, target.kind, target.namespace, target.name)
        return self.allow is not None and ref in self.allow.objects


ADVICE_ONLY: Final = Policy()

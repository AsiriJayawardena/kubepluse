"""The `RemediationFix` resource as the fixer reads it (docs/specs/crds.md), and the hash of a plan.

Core computes `spec.planHash` with the same `plan_hash`: two implementations could disagree about a
detail, and then every approval would be refused.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from kubepulse.snapshot.formats import api_group, canonical_json

# status.phase
GUARD: Final = "kubepulse-fixer-guard"  # the admission policy that limits the fixer (the chart installs it)

PENDING: Final = "Pending"
CHECKED: Final = "Checked"
APPLYING: Final = "Applying"
VERIFYING: Final = "Verifying"
UNDOING: Final = "Undoing"
DONE: Final = "Done"
SUPERSEDED: Final = "Superseded"
UNDO_FAILED: Final = "UndoFailed"
REFUSED: Final = "Refused"
PHASES: Final = (
    PENDING,
    CHECKED,
    APPLYING,
    VERIFYING,
    UNDOING,
    DONE,
    SUPERSEDED,
    UNDO_FAILED,
    REFUSED,
)
# The fixer may have changed the object, and the fix has not ended.
IN_HAND: Final = frozenset({APPLYING, VERIFYING, UNDOING})
ENDED: Final = frozenset({DONE, SUPERSEDED, UNDO_FAILED, REFUSED})

PREVIOUS_REVISION: Final = "previous_revision"


class BadFix(ValueError):
    """A resource the fixer cannot read. The CRD's schema prevents it, so this is a second lock."""


@dataclass(frozen=True)
class Target:
    api_version: str
    kind: str
    namespace: str  # "" for a cluster-scoped object
    name: str
    uid: str

    @property
    def group(self) -> str:
        return api_group(self.api_version)

    @property
    def version(self) -> str:
        return self.api_version.rpartition("/")[2]


@dataclass(frozen=True)
class Revision:
    """A ReplicaSet, which stands for the pod template it holds."""

    replica_set: str
    uid: str


@dataclass(frozen=True)
class Candidate:
    id: str
    action: str
    target: Target
    operations: tuple[Mapping[str, Any], ...] | None
    previous_revision: Revision | None  # the ReplicaSet to go back to
    replaces: Revision | None  # the current one when the plan was made
    hold_s: int
    wait_s: int


@dataclass(frozen=True)
class Approval:
    candidate_id: str
    plan_hash: str
    at: datetime


@dataclass(frozen=True)
class Applied:
    candidate_id: str
    intent_at: datetime
    at: datetime | None  # None until the fixer knows that the write arrived
    undo_operations: tuple[Mapping[str, Any], ...]
    undo_revision: Revision | None
    undo_at: datetime | None
    extra_s: int  # how much of the wait was added after outages of the API server


@dataclass(frozen=True)
class Fix:
    name: str
    uid: str
    resource_version: str
    created: str
    plan_hash: str
    expires_at: datetime
    candidates: tuple[Candidate, ...]
    approval: Approval | None = None
    verdict: str | None = None
    undo_requests: int = 0  # spec.undoRequest.count, 0 without one
    withdrawn: bool = False
    phase: str = PENDING
    checks: Mapping[str, str] = field(default_factory=dict)  # candidate id -> pass | fail
    applied: Applied | None = None
    undo_answers: int = 0  # the undoRequest.count that status.undo answers
    status: Mapping[str, Any] = field(default_factory=dict)  # as stored; the next write starts from it

    def candidate(self, candidate_id: str) -> Candidate | None:
        return next((c for c in self.candidates if c.id == candidate_id), None)


# ---------------------------------------------------------------- times


def parse_time(value: object) -> datetime:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise BadFix("a time in the resource cannot be read")
    return parsed.astimezone(UTC)


def format_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- the plan


def _map(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise BadFix(f"{where} is missing")
    return value


def _text(raw: Mapping[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise BadFix(f"{where}.{key} is missing")
    return value


def _seconds(raw: Mapping[str, Any], key: str, where: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BadFix(f"{where}.{key} is not a number of seconds")
    return value


def _revision(raw: Mapping[str, Any], where: str) -> Revision:
    return Revision(_text(raw, "replicaSet", where), _text(raw, "uid", where))


def parse_candidates(raw: object) -> tuple[Candidate, ...]:
    """`spec.candidates` of a RemediationFix; BadFix when it is not a plan."""
    if not isinstance(raw, Sequence) or isinstance(raw, str) or not raw:
        raise BadFix("spec.candidates is missing")
    out = []
    for index, item in enumerate(raw):
        where = f"spec.candidates[{index}]"
        entry = _map(item, where)
        target = _map(entry.get("target"), f"{where}.target")
        operations = entry.get("operations")
        revision = entry.get("previousRevision")
        action = _text(entry, "action", where)
        if (operations is None) == (revision is None) or (revision is None) == (action == PREVIOUS_REVISION):
            raise BadFix(f"{where} needs either operations or, for {PREVIOUS_REVISION}, previousRevision")
        previous = replaces = None
        if revision is not None:
            named = _map(revision, f"{where}.previousRevision")
            previous = _revision(named, f"{where}.previousRevision")
            replaces = _revision(
                _map(named.get("replaces"), f"{where}.previousRevision.replaces"),
                f"{where}.previousRevision.replaces",
            )
        out.append(
            Candidate(
                id=_text(entry, "id", where),
                action=action,
                target=Target(
                    api_version=_text(target, "apiVersion", f"{where}.target"),
                    kind=_text(target, "kind", f"{where}.target"),
                    namespace=str(target.get("namespace") or ""),
                    name=_text(target, "name", f"{where}.target"),
                    uid=_text(target, "uid", f"{where}.target"),
                ),
                operations=None
                if operations is None
                else tuple(_map(op, f"{where}.operations") for op in operations),
                previous_revision=previous,
                replaces=replaces,
                hold_s=_seconds(entry, "holdSeconds", where),
                wait_s=_seconds(entry, "waitSeconds", where),
            )
        )
    if len({c.id for c in out}) != len(out):
        raise BadFix("two candidates have the same id")
    return tuple(out)


def _whole_numbers(value: Any) -> Any:
    """`1.0` as `1`: the API server stores and returns whole numbers without the fraction."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Mapping):
        return {k: _whole_numbers(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_whole_numbers(v) for v in value]
    return value


def plan_hash(candidates: Sequence[Candidate]) -> str:
    """The sha256 of a plan (data-formats §11, `plan_hash`), as 64 hex digits.

    A null `value` in an operation is left out, because a null and an absent value mean the same.
    """

    def revision(of: Revision) -> dict[str, Any]:
        return {"replica_set": of.replica_set, "uid": of.uid}

    document = []
    for c in candidates:
        previous = None
        if c.previous_revision is not None and c.replaces is not None:
            previous = {**revision(c.previous_revision), "replaces": revision(c.replaces)}
        document.append(
            {
                "id": c.id,
                "action": c.action,
                "target": {
                    "apiVersion": c.target.api_version,
                    "kind": c.target.kind,
                    "namespace": c.target.namespace or None,
                    "name": c.target.name,
                    "uid": c.target.uid,
                },
                "operations": None
                if c.operations is None
                else [{k: v for k, v in op.items() if v is not None} for op in c.operations],
                "previous_revision": previous,
                "hold_s": c.hold_s,
                "wait_s": c.wait_s,
            }
        )
    return hashlib.sha256(canonical_json(_whole_numbers(document)).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- the whole resource


def _parse_applied(raw: Mapping[str, Any]) -> Applied:
    revision = raw.get("undoRevision")
    return Applied(
        candidate_id=_text(raw, "candidateId", "status.applied"),
        intent_at=parse_time(raw.get("intentAt")),
        at=parse_time(raw["at"]) if raw.get("at") else None,
        undo_operations=tuple(raw.get("undoOperations") or ()),
        undo_revision=None if revision is None else _revision(revision, "status.applied.undoRevision"),
        undo_at=parse_time(raw["undoAt"]) if raw.get("undoAt") else None,
        extra_s=int(raw.get("extraSeconds") or 0),
    )


def parse_fix(obj: Mapping[str, Any]) -> Fix:
    """One RemediationFix object of the API server; BadFix when it cannot be read."""
    try:
        return _parse_fix(obj)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise exc if isinstance(exc, BadFix) else BadFix("a part of it has the wrong form") from None


def _parse_fix(obj: Mapping[str, Any]) -> Fix:
    metadata = _map(obj.get("metadata"), "metadata")
    spec = _map(obj.get("spec"), "spec")
    status = obj.get("status") or {}
    approval = spec.get("approval")
    verdict = spec.get("verdict") or {}
    phase = str(status.get("phase") or PENDING)
    applied = None if status.get("applied") is None else _parse_applied(status["applied"])
    candidates = parse_candidates(spec.get("candidates"))
    if applied is not None:
        approved = None if approval is None else approval.get("candidateId")
        if applied.candidate_id != approved or approved not in {c.id for c in candidates}:
            raise BadFix("status.applied is not about the approved candidate")
    if phase in IN_HAND and applied is None:
        raise BadFix("status.applied is missing")
    if phase == VERIFYING and applied is not None and None in (applied.at, applied.undo_at):
        raise BadFix("status.applied does not say when the undo is due")
    return Fix(
        name=_text(metadata, "name", "metadata"),
        uid=_text(metadata, "uid", "metadata"),
        resource_version=_text(metadata, "resourceVersion", "metadata"),
        created=str(metadata.get("creationTimestamp") or ""),
        plan_hash=_text(spec, "planHash", "spec"),
        expires_at=parse_time(spec.get("expiresAt")),
        candidates=candidates,
        approval=None
        if approval is None
        else Approval(
            candidate_id=_text(approval, "candidateId", "spec.approval"),
            plan_hash=_text(approval, "planHash", "spec.approval"),
            at=parse_time(approval.get("at")),
        ),
        verdict=verdict.get("result"),
        undo_requests=int((spec.get("undoRequest") or {}).get("count") or 0),
        withdrawn=spec.get("withdrawn") is True,
        phase=phase,
        checks={c["candidateId"]: c["result"] for c in status.get("checks") or ()},
        applied=applied,
        undo_answers=int((status.get("undo") or {}).get("requestCount") or 0),
        status=status,
    )

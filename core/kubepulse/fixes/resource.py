"""The RemediationFix of a fix (crds.md): what core writes into it, and what the fixer says in its status.
Pure.

Core writes `spec` and never `status`. What the fixer says becomes parts of the record here (data-formats
§11), so nothing else in core has to know the form of the resource.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any, Final

from kubepulse.fixer import model as fixer
from kubepulse.fixer.model import (
    CHECKED,
    ENDED,
    GUARD,
    PENDING,
    UNDO_FAILED,
    Applied,
    BadFix,
    Fix,
    Target,
    format_time,
    parse_candidates,
    parse_fix,
    parse_time,
)
from kubepulse.fixes.model import DryRun, Plan
from kubepulse.service.crds import API_VERSION, REMEDIATION_FIXES

WITHDRAW: Final[Mapping[str, Any]] = {"spec": {"withdrawn": True}}
BEFORE_WRITE: Final = (PENDING, CHECKED)

# How long an ended resource stays in the cluster (crds.md, "Retention").
KEEP_FOR: Final = timedelta(days=7)
KEEP: Final = 50
KEEP_AT_LEAST: Final = timedelta(hours=1)  # the fixer counts the changes of the last hour from them

# A refusal by the policy that guards the fixer. Its message says in plain words what is not allowed.
_GUARDED: Final = re.compile(
    rf".*ValidatingAdmissionPolicy '{re.escape(GUARD)}'.* denied request: (?P<why>.+)", re.DOTALL
)


def name_of(fix_id: str) -> str:
    """`fx_3f1c…` as `fx-3f1c…`: a Kubernetes name has no underscore."""
    return fix_id.replace("_", "-")


def id_of(name: str) -> str:
    return name.replace("-", "_")


def key_of(target: Target) -> str:
    """`apps/Deployment/shop/web`, as in change records and incidents."""
    return f"{target.group}/{target.kind}/{target.namespace}/{target.name}"


# ---------------------------------------------------------------- what core writes


def manifest(
    fix_id: str, namespace: str, trigger: Mapping[str, Any], plan: Plan, expires_at: str
) -> dict[str, Any]:
    """The whole plan, written once. It holds only candidates that wait for nothing but their dry run."""
    return {
        "apiVersion": API_VERSION,
        "kind": REMEDIATION_FIXES.kind,
        "metadata": {
            "name": name_of(fix_id),
            "namespace": namespace,
            "labels": {"app.kubernetes.io/managed-by": "kubepulse-core"},
        },
        "spec": {
            "trigger": {"type": trigger["type"], "id": trigger["id"]},
            "planHash": plan.plan_hash,
            "expiresAt": expires_at,
            "candidates": [_without_nulls(c.resource()) for c in plan.for_fixer],
            "withdrawn": False,
        },
    }


def _without_nulls(candidate: dict[str, Any]) -> dict[str, Any]:
    """An operation without a value means the same as one with a null, and the API server drops the null."""
    if "operations" not in candidate:
        return candidate
    operations = [{k: v for k, v in op.items() if v is not None} for op in candidate["operations"]]
    return {**candidate, "operations": operations}


def approval_patch(approval: Mapping[str, Any], plan_hash: str) -> dict[str, Any]:
    """A person's decision, as a merge patch."""
    return {
        "spec": {
            "approval": {
                "candidateId": approval["candidate_id"],
                "planHash": plan_hash,
                "at": approval["at"],
                "by": approval["by"],
                "statedName": approval["stated_name"],
            }
        }
    }


def verdict(result: str, detail: str, at: str) -> dict[str, Any]:
    return {"verdict": {"result": result, "detail": detail, "at": at}}


def undo_request(by: str, count: int, at: str) -> dict[str, Any]:
    """`count` tells a new request from one that the fixer has answered."""
    return {"undoRequest": {"at": at, "by": by, "count": count}}


def as_the_fixer_reads(candidate: Mapping[str, Any]) -> fixer.Candidate:
    """A candidate of the record (§11) in the form that the fixer and `plan_hash` use."""
    previous = candidate["previous_revision"]
    change: dict[str, Any] = {"operations": candidate["operations"]}
    if previous is not None:
        replaces = {"replicaSet": previous["replaces"]["replica_set"], "uid": previous["replaces"]["uid"]}
        change = {
            "previousRevision": {
                "replicaSet": previous["replica_set"],
                "uid": previous["uid"],
                "replaces": replaces,
            }
        }
    [parsed] = parse_candidates(
        [
            {
                "id": candidate["id"],
                "action": candidate["action"],
                "target": candidate["target"],
                **change,
                "holdSeconds": candidate["hold_s"],
                "waitSeconds": candidate["wait_s"],
            }
        ]
    )
    return parsed


# ---------------------------------------------------------------- what the fixer says


def dry_runs(seen: Fix) -> dict[str, DryRun]:
    """What the fixer found out about each candidate, by id."""
    return {
        check["candidateId"]: DryRun(check["result"], _readable(str(check.get("detail") or "")))
        for check in seen.status.get("checks") or ()
    }


def _readable(detail: str) -> str:
    found = _GUARDED.fullmatch(detail)
    return detail if found is None else found["why"].strip()


def verification(seen: Fix, before: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The §11 `verification`: when the change was made, and when it is undone without a verdict. `before`
    is what the record holds. The verdict is core's own, so it stays."""
    applied = seen.applied
    if applied is None or applied.at is None or applied.undo_at is None:
        return None
    judged = before or {"verdict": None, "detail": "", "signals": []}
    return {
        "started_at": format_time(applied.at),
        "undo_at": format_time(applied.undo_at),
        "verdict": judged["verdict"],
        "detail": judged["detail"],
        "signals": judged["signals"],
    }


def undo(seen: Fix, before: Mapping[str, Any] | None, command: str | None) -> dict[str, Any] | None:
    """The §11 `undo`, or None while there is none. Who asked for it and who has seen its failure is in
    the record (`before`) only."""
    raw = seen.status.get("undo")
    if not raw:
        return None
    known, changed_by = before or {}, raw.get("changedBy")
    return {
        "reason": raw.get("reason"),
        "requested_by": known.get("requested_by"),
        "result": raw.get("result"),
        "started_at": raw.get("startedAt"),
        "completed_at": raw.get("completedAt"),
        "remaining": [
            {"path": field["path"], "now": field.get("now"), "before": field.get("before")}
            for field in raw.get("remaining") or ()
        ],
        "changed_by": changed_by and {"manager": changed_by.get("manager"), "at": changed_by.get("at")},
        "error": raw.get("error"),
        "command": command if seen.phase == UNDO_FAILED else None,
        "acknowledged": known.get("acknowledged"),
    }


def undo_command(applied: Applied, target: Target, revision: int | None) -> str:
    """What a person can run when the fixer cannot undo the change any more. The operations put an old
    value back only while the field holds the fix's value, so running them twice does no harm.
    `revision` is the number of the replaced ReplicaSet, None when core does not know it."""
    kind = target.kind.lower() + (f".{target.group}" if target.group else "")
    place = [f"{kind}/{target.name}", *(["-n", target.namespace] if target.namespace else [])]
    if applied.undo_revision is not None:
        # Without a number kubectl goes back to the revision before the current one: the replaced one.
        number = [] if revision is None else [f"--to-revision={revision}"]
        return shlex.join(["kubectl", "rollout", "undo", *place, *number])
    patch = json.dumps([dict(op) for op in applied.undo_operations], ensure_ascii=False)
    return shlex.join(["kubectl", "patch", *place, "--type=json", "-p", patch])


# ---------------------------------------------------------------- what can go


def outdated(objects: Iterable[Mapping[str, Any]], now: str) -> list[str]:
    """The names of the ended resources that are too old, or beyond the newest 50. One that cannot be read
    stays: it may be about a change that was made."""
    at, ended = parse_time(now), []
    for obj in objects:
        try:
            fix = parse_fix(obj)
            last = parse_time(fix.created) if fix.applied is None else fix.applied.intent_at
        except BadFix:
            continue
        if fix.phase in ENDED or (fix.phase in BEFORE_WRITE and (fix.withdrawn or at >= fix.expires_at)):
            ended.append((last, fix.name))
    newest_first = sorted(ended, reverse=True)
    return [
        name
        for place, (last, name) in enumerate(newest_first)
        if at - last > KEEP_FOR or (place >= KEEP and at - last > KEEP_AT_LEAST)
    ]

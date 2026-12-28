"""One change from the plan to the undo: what to send, what to store before it is sent, what the target
holds now, and what puts the old values back. Pure.

There are two kinds of change. Most are operations on single fields (`fields`). `previous_revision`
replaces the pod template of a Deployment (`revision`). Only this module knows both, so the loop does
not care which one it has in hand. `CannotChangeError` says why something cannot be done.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from kubepulse.fixer import revision, rights
from kubepulse.fixer.fields import (
    FIX,
    OLD,
    UNKNOWN,
    CannotChangeError,
    changed_object,
    from_operations,
    read,
    restore,
    to_operations,
    to_send,
    touched,
)
from kubepulse.fixer.model import Applied, Candidate
from kubepulse.fixer.privacy import ObjectView, cut
from kubepulse.remediation.gitops.jsonpatch import json_equal, parse_pointer
from kubepulse.snapshot.formats import canonical_json

# The ReplicaSets that a candidate names, None for one that no longer exists.
Sets = Mapping[str, Mapping[str, Any] | None]

SHORT: Final = 200
NOTHING: Final = "the change would change nothing"


def replica_sets(candidate: Candidate) -> tuple[str, ...]:
    """The ReplicaSets to read before anything here can work with this candidate."""
    return tuple(r.replica_set for r in (candidate.previous_revision, candidate.replaces) if r is not None)


def hidden_texts(obj: Mapping[str, Any], sets: Sets) -> set[str]:
    """What a message of the API server about this change may not show."""
    return set().union(*(ObjectView(o).hidden_texts() for o in (obj, *sets.values()) if o is not None))


# ---------------------------------------------------------------- before the write


def operations(candidate: Candidate, obj: Mapping[str, Any], sets: Sets) -> list[dict[str, Any]]:
    """What to send for this candidate, when it still fits the target."""
    if candidate.operations is None:
        template = revision.new_template(obj, candidate, sets)
        return [{"op": "replace", "path": revision.TEMPLATE, "value": template}]
    if json_equal(changed_object(obj, candidate.operations), obj):
        raise CannotChangeError(NOTHING)
    return to_send(candidate.operations)


def undo_of(
    candidate: Candidate, before: Mapping[str, Any], after: Mapping[str, Any], sets: Sets
) -> dict[str, Any]:
    """The undo as `status.applied` stores it. `after` is the API server's answer to the dry run or to the
    write. A change that could not be undone is refused here, so it fails its check already."""
    if (right := rights.gained(before, after)) is not None:  # by the undo, which goes from after to before
        raise CannotChangeError(f"the change could not be undone, because the fixer may not {right}")
    if candidate.previous_revision is not None and candidate.replaces is not None:
        earlier = sets.get(candidate.previous_revision.replica_set)
        if earlier is None or not revision.runs(after, earlier):
            raise CannotChangeError(
                "an admission webhook changes the pod template on the way, so nobody could tell later "
                "whether it is still the fix's"
            )
        replaced = candidate.replaces
        return {"undoRevision": {"replicaSet": replaced.replica_set, "uid": replaced.uid}}
    plan = candidate.operations or ()
    if not (fields := touched(before, after, plan)):
        raise CannotChangeError(NOTHING)
    planned, old, new = changed_object(before, plan), ObjectView(before), ObjectView(after)
    for field in fields:
        # A value the plan holds is stored already. One that a webhook made up is a new one.
        as_planned = json_equal(field.fix, read(planned, field.tokens))
        if old.hides(field.tokens) or not (as_planned or not new.hides(field.tokens)):
            raise CannotChangeError(
                f"{field.path} holds a value KubePulse never stores, so the change could not be undone"
            )
    return {"undoOperations": to_operations(fields)}


# ---------------------------------------------------------------- after the write


def holds(
    candidate: Candidate, applied: Applied, obj: Mapping[str, Any], sets: Sets
) -> list[tuple[list[str], str]]:
    """Each changed field: where it is now, and whose value it holds (`fields.FIX`, `OLD`...)."""
    if candidate.previous_revision is not None:
        fix = sets.get(candidate.previous_revision.replica_set)
        return [(parse_pointer(revision.TEMPLATE), revision.state(obj, fix, _replaced(applied, sets)))]
    return [
        (field.find(obj) or list(field.tokens), field.state(obj))
        for field in from_operations(applied.undo_operations)
    ]


def restoring(
    candidate: Candidate, applied: Applied, obj: Mapping[str, Any], sets: Sets
) -> list[dict[str, Any]]:
    """What puts the old values back, where the fix's values still are."""
    if candidate.previous_revision is None:
        return restore(obj, from_operations(applied.undo_operations))
    states = {state for _, state in holds(candidate, applied, obj, sets)}
    if UNKNOWN in states:
        name = candidate.previous_revision.replica_set
        raise CannotChangeError(
            f"the ReplicaSet {name} is gone, so nobody can tell what the Deployment runs now"
        )
    if (old := _replaced(applied, sets)) is None:
        gone = "of the undo" if applied.undo_revision is None else applied.undo_revision.replica_set
        raise CannotChangeError(f"the ReplicaSet {gone} is gone, and the old pod template with it")
    return [{"op": "replace", "path": revision.TEMPLATE, "value": revision.template_of(old)}]


def _replaced(applied: Applied, sets: Sets) -> Mapping[str, Any] | None:
    """The ReplicaSet the fix replaced, when it is still the same one."""
    wanted = applied.undo_revision
    found = None if wanted is None else sets.get(wanted.replica_set)
    if wanted is None or found is None or (found.get("metadata") or {}).get("uid") != wanted.uid:
        return None
    return found


def remaining(
    candidate: Candidate, applied: Applied, obj: Mapping[str, Any] | None, sets: Sets
) -> list[dict[str, str]]:
    """`status.undo.remaining`: the fields that still hold the fix's values, or that did when they could
    last be read. Other programs' values are not shown. An absent value has no text."""
    if candidate.previous_revision is not None:
        old = applied.undo_revision
        entry = {"path": revision.TEMPLATE, "now": f"ReplicaSet {candidate.previous_revision.replica_set}"}
        return [entry if old is None else {**entry, "before": f"ReplicaSet {old.replica_set}"}]
    out = []
    for field in from_operations(applied.undo_operations):
        if obj is None or field.state(obj) == FIX:
            texts = {"now": _short(field.fix), "before": _short(field.old)}
            out.append({"path": field.path, **{k: v for k, v in texts.items() if v is not None}})
    return out


def _short(value: Any) -> str | None:
    if value is None:
        return None
    return cut(value if isinstance(value, str) else canonical_json(value), SHORT)


def changed_by_others(found: list[tuple[list[str], str]], *, undoing: bool) -> list[list[str]]:
    """Of the result of `holds`, the fields that another program changed. Before the undo that includes
    one with the old value: the fixer has not put it back yet."""
    not_theirs = {FIX, UNKNOWN, OLD} if undoing else {FIX, UNKNOWN}
    return [tokens for tokens, state in found if state not in not_theirs]

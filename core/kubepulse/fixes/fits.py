"""Whether a plan still fits its target, as far as core's cluster cache shows it. Pure.

Core asks before it stores an approval, so a person hears at once that the object has changed. The fixer
asks the API server again right before the write, and its answer is the one that counts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from kubepulse.fixer import change
from kubepulse.fixer.decide import DELETING, GONE, GONE_TEXT, REPLACED
from kubepulse.fixer.fields import CannotChangeError
from kubepulse.fixer.model import Candidate, Revision
from kubepulse.fixer.revision import runs
from kubepulse.fixes.for_incidents import revision_number
from kubepulse.fixes.resource import key_of

ByKey = Callable[[str], Mapping[str, Any] | None]  # an object of the cache by its key


def why_not(candidate: Candidate, cached: ByKey) -> str | None:
    """Why the change does not fit its target any more, or None."""
    target = candidate.target
    obj = cached(key_of(target))
    metadata = (obj or {}).get("metadata") or {}
    if obj is None:
        return GONE_TEXT[GONE]
    if metadata.get("uid") != target.uid:
        return GONE_TEXT[REPLACED]
    if metadata.get("deletionTimestamp"):
        return GONE_TEXT[DELETING]
    if candidate.previous_revision is not None and candidate.replaces is not None:
        return _revision(candidate.previous_revision, candidate.replaces, obj, target.namespace, cached)
    try:
        change.operations(candidate, obj, {})
    except CannotChangeError as exc:
        return str(exc)
    return None


def _revision(
    wanted: Revision, replaces: Revision, deployment: Mapping[str, Any], namespace: str, cached: ByKey
) -> str | None:
    """The cache hides env literals, so two versions can look the same here. The number that the
    Deployment controller gives each version tells them apart."""
    earlier, current = (replica_set(revision, namespace, cached) for revision in (wanted, replaces))
    if earlier is None or current is None:
        gone = wanted if earlier is None else replaces
        return f"the ReplicaSet {gone.replica_set} of the plan no longer exists"
    if not runs(deployment, current) or revision_number(deployment) != revision_number(current):
        return "the Deployment runs another version than when the plan was made"
    return None


def replica_set(revision: Revision, namespace: str, cached: ByKey) -> Mapping[str, Any] | None:
    found = cached(f"apps/ReplicaSet/{namespace}/{revision.replica_set}")
    if found is None or (found.get("metadata") or {}).get("uid") != revision.uid:
        return None
    return found

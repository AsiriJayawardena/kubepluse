"""`previous_revision`: a Deployment gets the pod template of an earlier ReplicaSet back.

A pod template can hold values KubePulse must not keep, so nothing here returns one to be stored. The
status names two ReplicaSets, the one to go back to and the one it replaces, and the templates are read
from them again whenever they are needed. That is also how `kubectl rollout undo` works.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, Final

from kubepulse.fixer.fields import FIX, OLD, OTHER, UNKNOWN, CannotChangeError
from kubepulse.fixer.model import Candidate, Revision
from kubepulse.remediation.gitops.jsonpatch import json_equal

# The Deployment controller adds this label to the template of each ReplicaSet it creates.
HASH_LABEL: Final = "pod-template-hash"
TEMPLATE: Final = "/spec/template"


def template_of(replica_set: Mapping[str, Any]) -> dict[str, Any]:
    """The pod template a Deployment needs to run this ReplicaSet."""
    template: dict[str, Any] = copy.deepcopy(replica_set["spec"]["template"])
    labels = (template.get("metadata") or {}).get("labels") or {}
    labels.pop(HASH_LABEL, None)
    return template


def _without_nulls(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _without_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_without_nulls(v) for v in value]
    return value


def runs(deployment: Mapping[str, Any], replica_set: Mapping[str, Any]) -> bool:
    """Whether this is the Deployment's current ReplicaSet: both have the same pod template."""
    return json_equal(
        _without_nulls((deployment.get("spec") or {}).get("template")),
        _without_nulls(template_of(replica_set)),
    )


def _checked(
    deployment: Mapping[str, Any], wanted: Revision, found: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    name = wanted.replica_set
    metadata = (found or {}).get("metadata") or {}
    if found is None or metadata.get("uid") != wanted.uid:
        raise CannotChangeError(f"the ReplicaSet {name} of the plan no longer exists")
    owner = deployment["metadata"].get("uid")
    if not any(o.get("uid") == owner and o.get("controller") for o in metadata.get("ownerReferences") or ()):
        raise CannotChangeError(f"the ReplicaSet {name} does not belong to this Deployment")
    return found


def new_template(
    deployment: Mapping[str, Any], candidate: Candidate, sets: Mapping[str, Mapping[str, Any] | None]
) -> dict[str, Any]:
    """The template to write. CannotChangeError when the plan does not fit the Deployment as it is now.

    `sets` holds the two ReplicaSets of the plan by name, None for one that does not exist.
    """
    wanted, replaces = candidate.previous_revision, candidate.replaces
    if wanted is None or replaces is None or deployment.get("kind") != "Deployment":
        raise CannotChangeError("only a Deployment can go back to an earlier ReplicaSet")
    if (deployment.get("spec") or {}).get("revisionHistoryLimit") == 0:
        raise CannotChangeError("the Deployment keeps no old ReplicaSets, so the change could not be undone")
    earlier = _checked(deployment, wanted, sets.get(wanted.replica_set))
    current = _checked(deployment, replaces, sets.get(replaces.replica_set))
    if not runs(deployment, current):
        raise CannotChangeError("the Deployment runs another version than when the plan was made")
    if runs(deployment, earlier):
        raise CannotChangeError("the Deployment runs that version already")
    return template_of(earlier)


def state(deployment: Mapping[str, Any], fix: Mapping[str, Any] | None, old: Mapping[str, Any] | None) -> str:
    """What the Deployment runs now. `fix` and `old` are the two ReplicaSets, None when one is gone."""
    if fix is not None and runs(deployment, fix):
        return FIX
    if old is not None and runs(deployment, old):
        return OLD
    return OTHER if fix is not None else UNKNOWN

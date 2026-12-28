"""KubePulse custom resources (docs/specs/crds.md): the API group constant and CR helpers.

The group is kept in this one constant for Python (crds.md: "keep the group in one constant per
language plus charts/kubepulse/crds/").
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from kubepulse.service.discovery import ApiResource
from kubepulse.snapshot.formats import NODEFACTS_FORMAT, SnapshotError
from kubepulse.snapshot.nodefacts import NodeFacts

GROUP: Final = "kubepulse.example.io"
VERSION: Final = "v1alpha1"
API_VERSION: Final = f"{GROUP}/{VERSION}"

UPGRADE_ASSESSMENTS: Final = ApiResource(
    GROUP, VERSION, "upgradeassessments", "UpgradeAssessment", False, frozenset({"list", "watch"})
)
ROLLOUT_MONITORS: Final = ApiResource(
    GROUP, VERSION, "rolloutmonitors", "RolloutMonitor", False, frozenset({"list", "watch"})
)
NODE_FACTS: Final = ApiResource(GROUP, VERSION, "nodefacts", "NodeFacts", False, frozenset({"list", "watch"}))
NODE_REPORTS: Final = ApiResource(
    GROUP, VERSION, "nodereports", "NodeReport", False, frozenset({"list", "watch"})
)

# Only in core's own namespace, and only with `remediation.fix.enabled` (crds.md, "RemediationFix").
REMEDIATION_FIXES: Final = ApiResource(
    GROUP, VERSION, "remediationfixes", "RemediationFix", True, frozenset({"list", "watch"})
)

RERUN_ANNOTATION: Final = f"{GROUP}/rerun"

# Leader election and agent heartbeats (core-service skill; crds.md "Heartbeat").
LEADER_LEASE_NAME: Final = "kubepulse-core-leader"
AGENT_NAMESPACE: Final = "kubepulse-agent"
AGENT_LEASE_PREFIX: Final = "kubepulse-agent-"


def nodefacts_from_cr(obj: Mapping[str, Any]) -> NodeFacts:
    """Turn a `NodeFacts` object back into a §2 record: its status plus `node` and `format`.

    data-formats §2: the agent publishes the record without `node` and `format`; the object name
    gives the node. Raises SnapshotError when the status is not a valid record.
    """
    metadata = obj.get("metadata")
    name = metadata.get("name") if isinstance(metadata, Mapping) else None
    status = obj.get("status")
    if not isinstance(name, str) or not name:
        raise SnapshotError("NodeFacts object without a name")
    if not isinstance(status, Mapping):
        raise SnapshotError(f"NodeFacts {name} has no status yet")
    record = {**status, "node": name, "format": NODEFACTS_FORMAT}
    return NodeFacts.from_dict(record, default_source="agent")

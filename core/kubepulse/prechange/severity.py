"""Severity rules (graph-model skill, "Severity rules (implement exactly; document changes here)").

- Start from `entry.severity`.
- `selector_depends_on_label`: the selection becomes empty and the adapter is
  network-control-plane -> `critical`. The selection shrinks but stays non-empty -> one level lower.
  It grows (`NotIn` cases) -> `info`.
- `toleration_missing_for_taint`: `kube-system`, network or storage criticality -> one level up,
  capped at `high` (an entry already above `high` keeps its severity: the cap limits the bump, it
  never lowers the entry).
- Readiness rules (slice 2): `high` when they block a drain of a control-plane node.
- Clamp between `info` and `critical`.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Final

from kubepulse.kb.model import SEVERITIES, severity_rank

NETWORK_CONTROL_PLANE: Final = "network-control-plane"
ELEVATED_CRITICALITIES: Final = frozenset({"network", "storage", NETWORK_CONTROL_PLANE})
ELEVATED_NAMESPACES: Final = frozenset({"kube-system"})


def clamp(rank: int) -> str:
    return SEVERITIES[max(0, min(rank, len(SEVERITIES) - 1))]


def shift(severity: str, levels: int) -> str:
    return clamp(severity_rank(severity) + levels)


def max_severity(severities: Collection[str]) -> str | None:
    return max(severities, key=severity_rank) if severities else None


def selector_severity(
    entry_severity: str, before: Collection[str], after: Collection[str], criticality: str
) -> str:
    """Severity of a `selector_depends_on_label` finding for one selector field."""
    lost = set(before) - set(after)
    if not lost:
        return "info"  # the selection only grows
    if not after:
        return "critical" if criticality == NETWORK_CONTROL_PLANE else clamp(severity_rank(entry_severity))
    return shift(entry_severity, -1)


def toleration_severity(entry_severity: str, namespace: str, criticality: str) -> str:
    """Severity of a `toleration_missing_for_taint` finding for one workload."""
    if namespace in ELEVATED_NAMESPACES or criticality in ELEVATED_CRITICALITIES:
        bumped = min(severity_rank(entry_severity) + 1, severity_rank("high"))
        return clamp(max(bumped, severity_rank(entry_severity)))
    return clamp(severity_rank(entry_severity))

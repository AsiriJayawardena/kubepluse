"""Typed KB entries (docs/specs/data-formats.md §3.1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from kubepulse.kb.versions import ANY_UPGRADE, UPGRADE_CROSSES_VERSION, applies

SEVERITIES: Final = ("info", "low", "medium", "high", "critical")

# Check kinds as of Phase 1 slice 1 (the evaluator registry is `kubepulse.prechange.checks.CHECKS`; kinds
# without an evaluator load and validate but are listed under `skipped_kinds` in analysis output).
SLICE1_KINDS: Final = frozenset(
    {
        "selector_depends_on_label",
        "toleration_missing_for_taint",
        "api_removed",
        "field_removed",
        "default_changed",
        "manual",
    }
)
ALL_KINDS: Final = frozenset(
    SLICE1_KINDS
    | {
        "flag_removed",
        "node_requirement",
        "config_value",
        "component_version",
        "pdb_blocks_drain",
        "webhook_blocks_on_failure",
    }
)

MESSAGE_PLACEHOLDERS: Final = frozenset(
    {"object", "node", "value", "version", "label_key", "taint", "detail"}
)


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(severity)


@dataclass(frozen=True)
class Source:
    url: str
    kind: str
    retrieved: str
    quote: str | None = None


@dataclass(frozen=True)
class KBEntry:
    """One schema-valid KB entry."""

    id: str
    title: str
    component: str
    change_type: str
    trigger: str
    version: str | None
    severity: str
    check_kind: str
    params: Mapping[str, Any]
    message: str
    remediation_hint: str | None
    sources: tuple[Source, ...]
    review_status: str
    fixtures: Mapping[str, str]
    notes: str | None = None
    path: Path | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], path: Path | None = None) -> KBEntry:
        """Build from a schema-valid mapping."""
        applies_ = raw.get("applies") or {}
        check = raw["check"]
        return cls(
            id=raw["id"],
            title=raw["title"],
            component=raw["component"],
            change_type=raw["change_type"],
            trigger=applies_.get("trigger", UPGRADE_CROSSES_VERSION),
            version=applies_.get("version"),
            severity=raw["severity"],
            check_kind=check["kind"],
            params=dict(check.get("params") or {}),
            message=raw["message"],
            remediation_hint=raw.get("remediation_hint"),
            sources=tuple(
                Source(s["url"], s["kind"], s["retrieved"], s.get("quote")) for s in raw.get("sources") or []
            ),
            review_status=raw["review"]["status"],
            fixtures=dict(raw.get("fixtures") or {}),
            notes=raw.get("notes"),
            path=path,
            raw=raw,
        )

    @property
    def is_readiness(self) -> bool:
        return self.trigger == ANY_UPGRADE

    def applies_to(self, current: str, target: str) -> bool:
        return applies(self.trigger, self.version, current, target)

    @property
    def source_urls(self) -> list[str]:
        return [s.url for s in self.sources]

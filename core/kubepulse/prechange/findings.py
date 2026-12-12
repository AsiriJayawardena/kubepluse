"""Findings (`kubepulse-finding/v1`, docs/specs/data-formats.md §4)."""

from __future__ import annotations

import dataclasses
import hashlib
import string
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.graph.model import GraphError, ObjectRef
from kubepulse.kb.model import KBEntry, severity_rank

FINDING_FORMAT: Final = "kubepulse-finding/v1"
PHASE: Final = "pre-change"


def finding_id(kb_id: str, object_key: str, field: str | None) -> str:
    """`f_` + first 16 hex characters of sha256(kb_id + object key + field): stable across runs."""
    digest = hashlib.sha256((kb_id + object_key + (field or "")).encode("utf-8")).hexdigest()
    return f"f_{digest[:16]}"


class _SafeDict(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_message(template: str, values: Mapping[str, Any]) -> str:
    """Fill `{object}`, `{node}`, ... placeholders; unknown or missing ones stay as written."""
    try:
        return string.Formatter().vformat(template, (), _SafeDict(values))
    except (ValueError, IndexError, KeyError, AttributeError):
        return template


def object_label(ref: ObjectRef) -> str:
    return f"{ref.kind}/{ref.namespace}/{ref.name}" if ref.namespace else f"{ref.kind}/{ref.name}"


@dataclass(frozen=True)
class Finding:
    """One finding before serialization. Run-level fields are added by `to_dict`."""

    entry: KBEntry
    ref: ObjectRef
    field: str | None
    severity: str
    confidence: float
    evidence: Mapping[str, Any]
    message_values: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    # A template used instead of the entry's `message`, for findings the entry's text does not
    # describe (the `component_version` "unknown compatibility" finding). Same placeholders.
    message: str | None = None

    @property
    def id(self) -> str:
        return finding_id(self.entry.id, self.ref.key, self.field)

    def sort_key(self) -> tuple[int, str, str, str]:
        return (-severity_rank(self.severity), self.entry.id, self.ref.key, self.field or "")

    def to_dict(
        self, *, snapshot_id: str, current: str, target: str, kb_version: str, created_at: str
    ) -> dict[str, Any]:
        values = {
            "object": object_label(self.ref),
            "version": self.entry.version or target,
            "detail": self.evidence.get("detail", ""),
            **self.message_values,
        }
        return {
            "id": self.id,
            "kb_id": self.entry.id,
            "phase": PHASE,
            "category": self.entry.change_type,
            "severity": self.severity,
            "confidence": self.confidence,
            "object": self.ref.to_dict(),
            "field": self.field,
            "evidence": dict(self.evidence),
            "message": render_message(self.message or self.entry.message, values),
            "remediation_hint": self.entry.remediation_hint,
            "sources": self.entry.source_urls,
            "snapshot_id": snapshot_id,
            "current_version": current,
            "target_version": target,
            "kb_version": kb_version,
            "created_at": created_at,
        }


@dataclass(frozen=True)
class NotEvaluated:
    """An object a check saw but does not evaluate by design, counted in `coverage.not_evaluated`.

    Example: a webhook reached by `clientConfig.url` is outside the cluster (data-formats §3.2), so it
    gets no finding, but it is listed so the gap is never silent.
    """

    ref: ObjectRef
    field: str | None
    reason: str

    def sort_key(self) -> tuple[str, str, str]:
        return (self.ref.key, self.field or "", self.reason)

    def to_dict(self, kb_id: str) -> dict[str, Any]:
        return {"kb_id": kb_id, "object": self.ref.to_dict(), "field": self.field, "reason": self.reason}


@dataclass
class CheckResult:
    findings: list[Finding] = dataclasses.field(default_factory=list)
    errors: list[GraphError] = dataclasses.field(default_factory=list)
    not_evaluated: list[NotEvaluated] = dataclasses.field(default_factory=list)

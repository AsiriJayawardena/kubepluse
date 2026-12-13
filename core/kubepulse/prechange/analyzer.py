"""The pre-change analyzer: a pure function from (snapshot, KB entries, target) to findings (ADR-0002).

No cluster or network access. Output is deterministic for a given `generated_at`: finding ids are
content hashes, findings are sorted by severity (descending), kb_id, object key and field, and
errors by object key.

`findings.json` (data-formats §4) is `{format, generated_at, snapshot, current_version,
target_version, kb_version, findings[], errors[], skipped_kinds, coverage}`:
- `skipped_kinds`: `{check kind: [entry ids]}` for applicable entries whose kind has no evaluator.
  Every kind of the schema has one, so this stays `{}` for schema-valid entries; it is a guard for
  entries built in code, never silent;
- `coverage`: applicable, evaluated, fired, manual and skipped entry counts, plus `not_evaluated`:
  objects a check saw but does not evaluate by design (a webhook reached by `clientConfig.url`),
  as `[{kb_id, object, field, reason}]`, and `not_applicable`: `[{kb_id, reason}]` for entries whose
  version trigger holds but whose `applies.when_detected` / `unless_detected` condition does not
  (data-formats §3.2). Those are not counted in `applicable_entries` and never produce findings or errors.

Readiness entries (`applies.trigger: any_upgrade`) are applicable only with `include_readiness`;
without it they are neither evaluated nor counted as skipped.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from kubepulse.graph.graph import ContextGraph
from kubepulse.graph.model import GraphError
from kubepulse.kb.loader import select_entries
from kubepulse.kb.model import KBEntry
from kubepulse.kb.versions import VersionError, format_minor, parse_minor
from kubepulse.prechange.addons import ComponentParamsError, not_applicable_reason, parse_applicability
from kubepulse.prechange.checks import CHECKS, COVERAGE_ONLY_KINDS
from kubepulse.prechange.context import AnalysisContext, HelmRelease
from kubepulse.prechange.findings import FINDING_FORMAT, Finding, NotEvaluated
from kubepulse.prechange.severity import max_severity
from kubepulse.snapshot.formats import canonical_json, utc_now
from kubepulse.snapshot.model import Snapshot


class AnalysisInputError(ValueError):
    """The inputs cannot be analyzed (unknown current version, target before current, ...)."""


@dataclass
class AnalysisResult:
    snapshot: Snapshot
    current: str
    target: str
    kb_version: str
    generated_at: str
    findings: list[Finding] = field(default_factory=list)
    errors: list[GraphError] = field(default_factory=list)
    error_entries: dict[GraphError, str | None] = field(default_factory=dict)
    applicable: list[str] = field(default_factory=list)
    evaluated: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)
    skipped: dict[str, list[str]] = field(default_factory=dict)
    not_evaluated: list[tuple[str, NotEvaluated]] = field(default_factory=list)
    not_applicable: list[tuple[str, str]] = field(default_factory=list)

    @property
    def max_severity(self) -> str | None:
        return max_severity([f.severity for f in self.findings])

    @property
    def fired(self) -> list[str]:
        return sorted({f.entry.id for f in self.findings})

    def coverage(self) -> dict[str, Any]:
        return {
            "applicable_entries": len(self.applicable),
            "evaluated_entries": len(self.evaluated),
            "fired_entries": len(self.fired),
            "manual_entries": len(self.manual),
            "skipped_entries": sum(len(v) for v in self.skipped.values()),
            "fired": self.fired,
            "manual": sorted(self.manual),
            "not_evaluated": [item.to_dict(kb_id) for kb_id, item in self.not_evaluated],
            "not_applicable": [
                {"kb_id": kb_id, "reason": reason} for kb_id, reason in sorted(self.not_applicable)
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        meta = self.snapshot.meta
        return {
            "format": FINDING_FORMAT,
            "generated_at": self.generated_at,
            "snapshot": {
                "id": self.snapshot.id,
                "source": meta.source,
                "server_version": meta.server_version,
                "collected_at": meta.collected_at,
            },
            "current_version": self.current,
            "target_version": self.target,
            "kb_version": self.kb_version,
            "findings": [
                f.to_dict(
                    snapshot_id=self.snapshot.id,
                    current=self.current,
                    target=self.target,
                    kb_version=self.kb_version,
                    created_at=self.generated_at,
                )
                for f in self.findings
            ],
            "errors": [{**e.to_dict(), "kb_id": self.error_entries.get(e)} for e in self.errors],
            "skipped_kinds": {k: sorted(v) for k, v in sorted(self.skipped.items())},
            "coverage": self.coverage(),
        }

    def digest(self) -> str:
        """sha256 of the canonical JSON output (the determinism test compares these)."""
        return hashlib.sha256(canonical_json(self.to_dict()).encode("utf-8")).hexdigest()


def resolve_versions(snapshot: Snapshot, target: str, current: str | None = None) -> tuple[str, str]:
    """(current, target) as `1.NN`. Current comes from the argument, else the snapshot."""
    try:
        tgt = format_minor(parse_minor(target))
    except VersionError as exc:
        raise AnalysisInputError(f"--target: {exc}") from exc
    raw_current = current or snapshot.current_minor
    if raw_current is None:
        raise AnalysisInputError(
            "the snapshot does not record a Kubernetes version "
            "(meta.server_version or meta.current_version); pass --current 1.NN"
        )
    try:
        cur = format_minor(parse_minor(raw_current))
    except VersionError as exc:
        raise AnalysisInputError(f"current version: {exc}") from exc
    if parse_minor(tgt) < parse_minor(cur):
        raise AnalysisInputError(f"target {tgt} is older than the current version {cur}")
    if parse_minor(tgt)[0] != parse_minor(cur)[0]:
        raise AnalysisInputError(f"cannot analyze across major versions ({cur} -> {tgt})")
    return cur, tgt


def _with_file(finding: Finding, files: Mapping[str, str]) -> Finding:
    """Add `evidence.file` (the manifest file, relative to the manifests directory) for manifest objects."""
    path = files.get(finding.ref.key)
    if path is None or "file" in finding.evidence:
        return finding
    return dataclasses.replace(finding, evidence={**finding.evidence, "file": path})


def analyze(
    snapshot: Snapshot,
    entries: Sequence[KBEntry],
    *,
    target: str,
    current: str | None = None,
    include_readiness: bool = False,
    kb_version: str = "",
    generated_at: str | None = None,
    helm_releases: Iterable[HelmRelease] = (),
) -> AnalysisResult:
    """Evaluate every entry triggered by current -> target (plus any_upgrade with include_readiness)."""
    cur, tgt = resolve_versions(snapshot, target, current)
    graph = ContextGraph(snapshot)
    ctx = AnalysisContext(graph=graph, current=cur, target=tgt, helm_releases=tuple(helm_releases))
    result = AnalysisResult(
        snapshot=snapshot,
        current=cur,
        target=tgt,
        kb_version=kb_version,
        generated_at=generated_at or utc_now(),
    )
    errors: dict[GraphError, str | None] = dict.fromkeys(graph.errors)
    skipped: dict[str, list[str]] = defaultdict(list)
    findings: dict[str, Finding] = {}
    not_evaluated: set[tuple[str, NotEvaluated]] = set()
    for entry in sorted(
        select_entries(entries, cur, tgt, include_readiness=include_readiness), key=lambda e: e.id
    ):
        try:
            when, unless = parse_applicability(entry.when_detected, entry.unless_detected)
        except ComponentParamsError as exc:  # rejected by KB validation; only entries built in code get here
            raise AnalysisInputError(f"{entry.id}: {exc}") from exc
        reason = not_applicable_reason(when, unless, graph)
        if reason is not None:
            result.not_applicable.append((entry.id, reason))
            continue
        result.applicable.append(entry.id)
        if entry.check_kind in COVERAGE_ONLY_KINDS:
            result.manual.append(entry.id)
            continue
        check = CHECKS.get(entry.check_kind)
        if check is None:
            skipped[entry.check_kind].append(entry.id)
            continue
        result.evaluated.append(entry.id)
        outcome = check(entry, ctx)
        for finding in outcome.findings:
            findings.setdefault(finding.id, _with_file(finding, snapshot.object_files))
        for error in outcome.errors:
            errors.setdefault(error, entry.id)
        not_evaluated.update((entry.id, item) for item in outcome.not_evaluated)
    result.findings = sorted(findings.values(), key=Finding.sort_key)
    result.errors = sorted(errors, key=GraphError.sort_key)
    result.error_entries = errors
    result.skipped = dict(skipped)
    result.not_evaluated = sorted(not_evaluated, key=lambda pair: (pair[0], *pair[1].sort_key()))
    return result

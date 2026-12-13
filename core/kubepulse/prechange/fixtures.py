"""Run KB fixtures through the analyzer (`kubepulse kb validate` and the parametrized pytest cases).

Each fixture is analyzed against its own entry only, at the fixture's `current_version` ->
`target_version`:
- positive: every expectation in `expect.yaml` must match a distinct finding of the entry;
- negative: the entry must produce no finding;
- analyzer errors (for example `unparsed_selector`) fail the fixture: fixtures must be clean;
- readiness (`any_upgrade`) entries are always evaluated;
- `applies.when_detected` / `unless_detected` are honoured: a positive fixture must satisfy them (it fails
  with the reason otherwise), and a negative one may differ from the positive by failing them;
- an entry whose kind has no evaluator fails (a guard: every schema kind has one).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final, Literal

from kubepulse.kb.loader import Fixture, KnowledgeBase
from kubepulse.kb.model import KBEntry
from kubepulse.kb.versions import VersionError
from kubepulse.prechange.analyzer import AnalysisInputError, analyze
from kubepulse.prechange.checks import CHECKS, COVERAGE_ONLY_KINDS
from kubepulse.prechange.inputs import load_analysis_input
from kubepulse.snapshot.formats import SnapshotError

FIXTURE_TIME: Final = "1970-01-01T00:00:00Z"

Status = Literal["pass", "fail"]


@dataclass
class FixtureResult:
    entry_id: str
    polarity: str
    path: str
    status: Status
    problems: list[str] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "polarity": self.polarity,
            "path": self.path,
            "status": self.status,
            "problems": self.problems,
            "findings": len(self.findings),
        }


def run_fixture(entry: KBEntry, fixture: Fixture, *, rel_path: str | None = None) -> FixtureResult:
    out = FixtureResult(entry.id, fixture.polarity, rel_path or fixture.path.as_posix(), "pass")
    if entry.check_kind not in CHECKS and entry.check_kind not in COVERAGE_ONLY_KINDS:
        return _fail(out, f"check kind {entry.check_kind} has no evaluator")
    try:
        loaded = load_analysis_input(fixture.path)
    except (SnapshotError, OSError) as exc:
        return _fail(out, f"cannot load fixture: {exc}")
    snapshot = loaded.snapshot
    current, target = snapshot.meta.current_version, snapshot.meta.target_version
    if current is None or target is None:
        return _fail(out, "meta.yaml needs current_version and target_version")
    try:
        if not entry.applies_to(current, target):
            return _fail(out, f"fixture versions {current} -> {target} do not trigger the entry's applies")
        result = analyze(
            snapshot,
            [entry],
            target=target,
            include_readiness=True,
            generated_at=FIXTURE_TIME,
            helm_releases=loaded.helm_releases,
        )
    except (AnalysisInputError, VersionError) as exc:
        return _fail(out, str(exc))
    document = result.to_dict()
    if fixture.polarity == "positive":
        for kb_id, reason in result.not_applicable:
            if kb_id == entry.id:
                return _fail(out, f"the fixture does not satisfy the entry's applicability: {reason}")
    out.findings = [f for f in document["findings"] if f["kb_id"] == entry.id]
    for error in document["errors"]:
        out.problems.append(f"analyzer error {error['error']} on {error['object']}: {error['detail']}")
    if fixture.polarity == "negative":
        for finding in out.findings:
            out.problems.append(f"unexpected finding: {_describe(finding)}")
    else:
        unused = list(out.findings)
        for expected in fixture.expected:
            match = next((f for f in unused if expected.matches(f)), None)
            if match is None:
                got = "; ".join(_describe(f) for f in out.findings)
                out.problems.append(f"expected finding not produced: {expected.label} (got: {got or 'none'})")
            else:
                unused.remove(match)
    if out.problems:
        out.status = "fail"
    return out


def _describe(finding: dict[str, Any]) -> str:
    obj = finding["object"]
    ns = f"{obj['namespace']}/" if obj.get("namespace") else ""
    return f"{obj['kind']}/{ns}{obj['name']} field {finding['field']} ({finding['severity']})"


def _fail(out: FixtureResult, problem: str) -> FixtureResult:
    out.status = "fail"
    out.problems.append(problem)
    return out


def run_all(kb: KnowledgeBase) -> list[FixtureResult]:
    """Run the positive and negative fixture of every loaded entry, in entry order."""
    results = []
    for entry in kb.entries:
        for polarity in ("positive", "negative"):
            fixture = kb.fixtures.get(entry.id, {}).get(polarity)
            if fixture is None:
                continue  # reported as a load problem already
            results.append(run_fixture(entry, fixture, rel_path=entry.fixtures[polarity]))
    return results

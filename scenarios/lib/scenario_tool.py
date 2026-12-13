#!/usr/bin/env python3
"""Scenario helpers for scenarios/run.sh and testbed/tests/run.sh (Python 3.8+, PyYAML).

Commands:
  check-yaml SCENARIO_YAML           validate the scenario.yaml contract (fault-scenario skill);
                                     prints problems, exit 1 if any
  match-findings FINDINGS SCENARIO_YAML [--control]
                                     compare findings.json (data-formats section 4) with
                                     ground_truth.pre_change.expected_findings; prints one JSON
                                     line {"status": "matched|missed|no_expectations", ...}.
                                     With --control (control runs) the check is instead that no
                                     finding at high or above exists besides those listed in
                                     control.expected_findings: {"status": "clean|unexpected_high", ...}

The matcher only reports. It never edits ground truth (AGENTS.md: report misses instead).
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List

try:
    import yaml
except ImportError:  # pragma: no cover - doctor.sh checks for PyYAML
    yaml = None

SEVERITIES = ["info", "low", "medium", "high", "critical"]
FAULT_METHODS = {"fault-equivalent", "real-upgrade", "none", "not-injectable"}

# (dotted path, expected type) pairs every scenario.yaml must have.
REQUIRED = [
    ("id", str),
    ("name", str),
    ("summary", str),
    ("category", str),
    ("detection_modes", dict),
    ("testbed", dict),
    ("testbed.tier", int),
    ("testbed.profile", str),
    ("versions", dict),
    ("fault", dict),
    ("fault.method", str),
    ("fault.action", str),
    ("fault.equivalence", dict),
    ("fault.real_upgrade_validation", dict),
    ("ground_truth", dict),
    ("ground_truth.pre_change", dict),
    ("ground_truth.runtime", dict),
    ("control", dict),
    ("control.action", str),
    ("references", list),
    ("notes", list),
]


def emit(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))


def get(doc: Any, path: str) -> Any:
    cur = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(path)
        cur = cur[part]
    return cur


def load_yaml(path: str) -> Any:
    if yaml is None:
        raise SystemExit("scenario_tool: PyYAML is required (pip install pyyaml)")
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def check_yaml(path: str) -> List[str]:
    problems: List[str] = []
    doc = load_yaml(path)
    if not isinstance(doc, dict):
        return ["%s: not a mapping" % path]
    for key, typ in REQUIRED:
        try:
            value = get(doc, key)
        except KeyError:
            problems.append("missing %s" % key)
            continue
        if not isinstance(value, typ):
            problems.append("%s should be %s, got %s" % (key, typ.__name__, type(value).__name__))
    method = doc.get("fault", {}).get("method") if isinstance(doc.get("fault"), dict) else None
    if method is not None and method not in FAULT_METHODS:
        problems.append("fault.method %r not in %s" % (method, sorted(FAULT_METHODS)))
    if method == "fault-equivalent":
        eq = doc.get("fault", {}).get("equivalence") or {}
        if not eq.get("claim"):
            problems.append("fault-equivalent scenarios need fault.equivalence.claim")
        sources = eq.get("sources") or []
        if not sources:
            problems.append("fault-equivalent scenarios need fault.equivalence.sources")
        for i, src in enumerate(sources):
            if not isinstance(src, dict) or not src.get("url") or not src.get("quote"):
                problems.append("fault.equivalence.sources[%d] needs url and quote (or quote: UNVERIFIED)" % i)
    pre = doc.get("ground_truth", {}).get("pre_change") if isinstance(doc.get("ground_truth"), dict) else None
    if isinstance(pre, dict):
        for i, f in enumerate(pre.get("expected_findings") or []):
            for k in ("kb_id", "object", "min_severity"):
                if k not in f:
                    problems.append("expected_findings[%d] missing %s" % (i, k))
            if f.get("min_severity") not in SEVERITIES:
                problems.append("expected_findings[%d].min_severity must be one of %s" % (i, SEVERITIES))
    runtime = doc.get("ground_truth", {}).get("runtime") if isinstance(doc.get("ground_truth"), dict) else None
    if isinstance(runtime, dict) and runtime.get("impact") is not None:
        impact = runtime["impact"]
        for k in ("metric", "within_s", "expected"):
            if k not in impact:
                problems.append("ground_truth.runtime.impact missing %s" % k)
    return problems


def group_of(api_version: Any) -> str:
    if not isinstance(api_version, str) or "/" not in api_version:
        return ""
    return api_version.split("/", 1)[0]


def finding_matches(exp: Dict[str, Any], got: Dict[str, Any]) -> bool:
    if got.get("kb_id") != exp.get("kb_id"):
        return False
    eo, go = exp.get("object") or {}, got.get("object") or {}
    for k in ("kind", "name"):
        if eo.get(k) != go.get(k):
            return False
    if eo.get("namespace") and eo.get("namespace") != go.get("namespace"):
        return False
    if eo.get("apiVersion") and group_of(eo["apiVersion"]) != group_of(go.get("apiVersion")):
        return False
    if exp.get("field") and exp["field"] != got.get("field"):
        return False
    want = exp.get("min_severity")
    sev = got.get("severity")
    if want in SEVERITIES and (sev not in SEVERITIES or SEVERITIES.index(sev) < SEVERITIES.index(want)):
        return False
    return True


def match_findings(findings_path: str, scenario_path: str) -> Dict[str, Any]:
    with open(findings_path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    got = doc.get("findings", []) if isinstance(doc, dict) else []
    scenario = load_yaml(scenario_path) or {}
    expected = (((scenario.get("ground_truth") or {}).get("pre_change") or {}).get("expected_findings")) or []
    if not expected:
        return {"status": "no_expectations", "expected": 0, "findings": len(got), "matched": [], "missing": []}
    matched, missing = [], []
    for exp in expected:
        label = "%s %s/%s" % (exp.get("kb_id"), (exp.get("object") or {}).get("kind"), (exp.get("object") or {}).get("name"))
        (matched if any(finding_matches(exp, g) for g in got if isinstance(g, dict)) else missing).append(label)
    return {
        "status": "matched" if not missing else "missed",
        "expected": len(expected),
        "findings": len(got),
        "matched": matched,
        "missing": missing,
    }


def match_control(findings_path: str, scenario_path: str) -> Dict[str, Any]:
    """Control runs: no high-or-above finding other than the documented ones (scenarios.md S10)."""
    with open(findings_path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    got = [g for g in (doc.get("findings", []) if isinstance(doc, dict) else []) if isinstance(g, dict)]
    scenario = load_yaml(scenario_path) or {}
    allowed = ((scenario.get("control") or {}).get("expected_findings")) or []
    high = SEVERITIES.index("high")
    unexpected, documented = [], []
    n_high = 0
    for g in got:
        sev = g.get("severity")
        if sev not in SEVERITIES or SEVERITIES.index(sev) < high:
            continue
        n_high += 1
        label = "%s %s/%s (%s)" % (g.get("kb_id"), (g.get("object") or {}).get("kind"), (g.get("object") or {}).get("name"), sev)
        # a documented finding is matched on kb_id and object; its severity is not constrained
        is_documented = any(finding_matches(dict(a, min_severity="info"), g) for a in allowed if isinstance(a, dict))
        (documented if is_documented else unexpected).append(label)
    return {
        "status": "clean" if not unexpected else "unexpected_high",
        "mode": "control",
        "findings": len(got),
        "high_or_above": n_high,
        "documented": documented,
        "unexpected": unexpected,
    }


def main(argv: List[str]) -> int:
    if len(argv) == 2 and argv[0] == "check-yaml":
        problems = check_yaml(argv[1])
        for p in problems:
            sys.stderr.write("scenario.yaml: %s\n" % p)
        return 1 if problems else 0
    if len(argv) == 4 and argv[0] == "match-findings" and argv[3] == "--control":
        emit(json.dumps(match_control(argv[1], argv[2]), separators=(",", ":")))
        return 0
    if len(argv) == 3 and argv[0] == "match-findings":
        emit(json.dumps(match_findings(argv[1], argv[2]), separators=(",", ":")))
        return 0
    sys.stderr.write(__doc__ or "")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Determinism hashes (pre-registered in experiments/PREREG.md, E1 "Determinism").

- `findings_hash`: sha256 of the canonical JSON (sorted keys, no whitespace, UTF-8) of the findings list
  sorted by (`id`, `kb_id`), with each finding's `created_at` removed. This is the pre-registered
  criterion: two fresh `kubepulse analyze` processes on the same input must give the same value.
- `document_hash`: the same over the whole report (errors, coverage, skipped kinds included) without
  `generated_at`; reported alongside.
- `units_hash`: sha256 over a tool's sorted normalised unit keys; used for the baselines, whose output
  order is not specified.

Timestamps are removed because they are inputs (SOURCE_DATE_EPOCH is also fixed for every run); the two
processes run with different PYTHONHASHSEED values, so set-iteration order cannot hide behind one seed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

VOLATILE_FINDING_KEYS = ("created_at",)
VOLATILE_DOCUMENT_KEYS = ("generated_at",)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _strip(finding: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in finding.items() if k not in VOLATILE_FINDING_KEYS}


def sorted_findings(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    findings = [_strip(f) for f in doc.get("findings") or [] if isinstance(f, Mapping)]
    return sorted(findings, key=lambda f: (str(f.get("id")), str(f.get("kb_id"))))


def findings_hash(doc: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(sorted_findings(doc))).hexdigest()


def document_hash(doc: Mapping[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k not in VOLATILE_DOCUMENT_KEYS}
    body["findings"] = sorted_findings(doc)
    return hashlib.sha256(canonical(body)).hexdigest()


def units_hash(keys: Iterable[Iterable[str]]) -> str:
    return hashlib.sha256(canonical(sorted([list(k) for k in keys]))).hexdigest()

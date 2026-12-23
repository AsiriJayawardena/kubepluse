"""The determinism hashes are stable under reordering and timestamps, and change with content."""

from __future__ import annotations

import copy

from experiments.e1.determinism import document_hash, findings_hash, units_hash

DOC = {
    "format": "kubepulse-finding/v1",
    "generated_at": "2026-12-22T04:42:42Z",
    "findings": [
        {
            "id": "f_2",
            "kb_id": "k2",
            "severity": "medium",
            "object": {"kind": "CronJob", "name": "b"},
            "created_at": "2026-12-22T04:42:42Z",
        },
        {
            "id": "f_1",
            "kb_id": "k1",
            "severity": "high",
            "object": {"kind": "PodSecurityPolicy", "name": "a"},
            "created_at": "2026-12-22T04:42:42Z",
        },
    ],
    "errors": [],
    "coverage": {"applicable_entries": 2},
}


def test_findings_hash_ignores_order_key_order_and_timestamps() -> None:
    h = findings_hash(DOC)
    shuffled = copy.deepcopy(DOC)
    shuffled["findings"].reverse()
    shuffled["findings"][0] = dict(reversed(list(shuffled["findings"][0].items())))
    for f in shuffled["findings"]:
        f["created_at"] = "2030-01-01T00:00:00Z"
    shuffled["generated_at"] = "2030-01-01T00:00:00Z"
    assert findings_hash(shuffled) == h
    assert document_hash(shuffled) == document_hash(DOC)


def test_findings_hash_changes_with_content() -> None:
    changed = copy.deepcopy(DOC)
    changed["findings"][0]["severity"] = "critical"
    assert findings_hash(changed) != findings_hash(DOC)
    fewer = copy.deepcopy(DOC)
    fewer["findings"].pop()
    assert findings_hash(fewer) != findings_hash(DOC)


def test_document_hash_sees_errors_and_coverage() -> None:
    changed = copy.deepcopy(DOC)
    changed["coverage"]["applicable_entries"] = 3
    assert findings_hash(changed) == findings_hash(DOC)
    assert document_hash(changed) != document_hash(DOC)


def test_units_hash_is_order_independent() -> None:
    a = [("api_removed", "CronJob", "a", "x"), ("readiness", "PDB", "b", "y")]
    assert units_hash(a) == units_hash(list(reversed(a)))
    assert units_hash(a) != units_hash(a[:1])

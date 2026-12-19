"""Golden privacy test: the sample cluster must reduce to exactly the reviewed objects.jsonl.

The expected file was generated once from `conftest.sample_raw_objects()` and reviewed by hand.
To regenerate it after an intended change to the reduction rules (which needs an ADR), run
`KUBEPULSE_UPDATE_GOLDEN=1 uv run pytest tests/snapshot/test_golden.py` and review the diff line by line.
"""

from __future__ import annotations

import os
from pathlib import Path

from kubepulse.snapshot.writer import write_snapshot

from conftest import DATA_DIR, assert_no_canaries, sample_raw_objects

GOLDEN = DATA_DIR / "golden" / "sample-objects.jsonl"


def test_sample_cluster_matches_golden(tmp_path: Path) -> None:
    write_snapshot(tmp_path, sample_raw_objects(), source="kubectl", collected_at="2026-12-11T10:00:00Z")
    actual = (tmp_path / "objects.jsonl").read_bytes()
    if os.environ.get("KUBEPULSE_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_bytes(actual)
    assert actual == GOLDEN.read_bytes()
    assert_no_canaries(tmp_path)
    assert_no_canaries(GOLDEN.parent)

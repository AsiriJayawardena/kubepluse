"""The held-out incidents (PREREG E1.10) are complete and consistent.

These tests load the snapshots and read the declarations. They never run the analyzer: the files must be
committed before any tool sees them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from kubepulse.snapshot.reader import load_snapshot

ROOT = Path(__file__).resolve().parents[1] / "e1" / "incidents"
INCIDENTS = sorted(p for p in ROOT.iterdir() if p.is_dir())
CATEGORIES = {
    "api_removed",
    "label_removed",
    "taint_added",
    "flag_removed",
    "node_requirement",
    "field_removed",
    "default_changed",
    "config_value",
    "component_version",
    "readiness",
}
LABELS = {"kb_gap", "model_gap", "out_of_scope"}


def _incident(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((path / "incident.yaml").read_text(encoding="utf-8"))
    return data


def test_all_eleven_incidents_are_present() -> None:
    assert [p.name[:3] for p in INCIDENTS] == [f"H{i:02d}" for i in range(1, 12)]


@pytest.mark.parametrize("path", INCIDENTS, ids=lambda p: p.name)
def test_declaration_is_complete(path: Path) -> None:
    doc = _incident(path)
    assert path.name.startswith(doc["id"] + "-")
    assert doc["facts"]
    assert doc["assumptions"]
    assert any(source.get("quotes") for source in doc["sources"])
    for source in doc["sources"]:
        assert source["url"].startswith("https://")
        assert source["retrieved"]
        assert all(len(quote) <= 300 for quote in source.get("quotes", []))
    trigger = doc["trigger"]
    assert trigger["type"] in {"kubernetes", "addon"}
    assert trigger["category"] is None or trigger["category"] in CATEGORIES
    assert trigger["counts_as_detected"]
    miss = doc["if_not_detected"]
    assert miss["label"] in LABELS
    assert miss["reason"]
    assert (miss["check_kind"] is not None) == (miss["label"] == "kb_gap")


@pytest.mark.parametrize("path", INCIDENTS, ids=lambda p: p.name)
def test_snapshot_loads_and_holds_the_trigger(path: Path) -> None:
    doc = _incident(path)
    snapshot = load_snapshot(path)
    for key in doc["trigger"]["objects"]:
        assert snapshot.get(key) is not None, key
    assert snapshot.meta.current_version == doc["run"]["current"]
    assert snapshot.meta.target_version == doc["run"]["target"]
    if doc["trigger"]["type"] == "addon":
        assert doc["run"]["current"] == doc["run"]["target"]
    assert not snapshot.objects_of("Secret")
    assert not snapshot.nodefacts

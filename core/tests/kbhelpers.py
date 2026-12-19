"""KB entry files and analyzer inputs shared by the kb and prechange tests.

- `write_fixture` and `write_entry` write a KB entry (and its positive and negative fixtures) under a
  temporary KB root, for loader and analyzer tests that need entries on disk.
- `facts` and `snap` build a NodeFacts record and an in-memory fixture-form snapshot with records.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from kubepulse.snapshot.formats import FORMAT
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.writer import build_payload


def write_fixture(
    root: Path, entry_id: str, polarity: str, findings: list[dict[str, Any]] | None = None
) -> str:
    rel = f"fixtures/{entry_id}/{polarity}"
    directory = root / rel
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "meta.yaml").write_text(
        'current_version: "1.23"\ntarget_version: "1.24"\n', encoding="utf-8"
    )
    (directory / "objects.yaml").write_text("", encoding="utf-8")
    if findings is None:
        findings = (
            []
            if polarity == "negative"
            else [{"kb_id": entry_id, "object": {"kind": "BGPPeer", "name": "x"}, "min_severity": "high"}]
        )
    (directory / "expect.yaml").write_text(yaml.safe_dump({"findings": findings}), encoding="utf-8")
    return rel


def write_entry(root: Path, relpath: str, doc: Any, *, fixtures: bool = True) -> Path:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(doc, dict) and fixtures and isinstance(doc.get("id"), str):
        doc["fixtures"] = {
            "positive": write_fixture(root, doc["id"], "positive"),
            "negative": write_fixture(root, doc["id"], "negative"),
        }
    path.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def facts(node: str, **overrides: Any) -> dict[str, Any]:
    """A NodeFacts record: everything known and unremarkable unless overridden."""
    record: dict[str, Any] = {
        "format": "kubepulse-nodefacts/v1",
        "node": node,
        "source": "fixture",
        "cgroup": {"fs_type": "cgroup2fs", "version": "v2"},
        "runtime": {"name": "containerd", "version": "1.6.21"},
        "kernel": "6.8.0-45-generic",
        "kubelet": {
            "version": "v1.23.17",
            "config": {"cgroupDriver": "systemd"},
            "flags": ["--node-ip=10.0.0.5"],
        },
        "static_pods": [],
        "kernel_modules": ["br_netfilter", "overlay"],
    }
    record.update(overrides)
    return record


def snap(objects: list[dict[str, Any]], records: list[dict[str, Any]] | None = None) -> Snapshot:
    payload = build_payload(objects, records or [])
    meta = SnapshotMeta(format=FORMAT, id=payload.id, source="fixture", current_version="1.23")
    return Snapshot(
        meta=meta, objects=tuple(payload.objects), nodefacts=tuple(payload.nodefacts), form="fixture"
    )

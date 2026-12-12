"""Analyzer inputs besides a snapshot directory: `--from-manifests DIR` and opt-in Helm release identities.

- `load_manifests(DIR, nodes_from=SNAPSHOT)`: every `.yaml`, `.yml` and `.json` file under DIR (sorted,
  recursive) becomes objects; `List` objects are flattened and the snapshot reduction rules apply
  (Secrets are dropped, env values redacted). The API version comes from each manifest. Nodes,
  NodeFacts and the current version come from the optional `--nodes-from` snapshot.
- `load_helm_releases(SNAPSHOT_DIR)`: `helm-releases.jsonl` when present (data-formats §1).

Reading files is allowed here; no cluster or network access is (ADR-0002).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from kubepulse.kb.yamlio import YamlError, load_documents
from kubepulse.prechange.context import HelmRelease
from kubepulse.snapshot.formats import FORMAT, HELM_RELEASES_FILE, SnapshotFormatError, api_group
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.writer import build_payload

MANIFEST_SUFFIXES: Final = (".yaml", ".yml", ".json")


def _is_node(obj: Mapping[str, Any]) -> bool:
    return obj.get("kind") == "Node" and api_group(str(obj.get("apiVersion", ""))) == ""


def load_manifests(directory: str | Path, nodes_from: str | Path | None = None) -> Snapshot:
    root = Path(directory)
    if not root.is_dir():
        raise SnapshotFormatError(f"{root}: not a directory")
    raw: list[Any] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in MANIFEST_SUFFIXES):
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() == ".json":
            try:
                raw.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise SnapshotFormatError(f"{rel}: invalid JSON ({exc.__class__.__name__})") from exc
            continue
        try:
            raw.extend(load_documents(path))
        except YamlError as exc:
            raise SnapshotFormatError(f"{rel}: {exc}") from exc
    objects = [o for o in raw if isinstance(o, Mapping) and o.get("apiVersion") and o.get("kind")]
    skipped = len(raw) - len(objects)

    node_objects: list[Mapping[str, Any]] = []
    nodefacts: list[Any] = []
    server_version = None
    current_version = None
    node_versions: dict[str, str] = {}
    if nodes_from is not None:
        nodes_snapshot = load_snapshot(nodes_from)
        node_objects = [o for o in nodes_snapshot.objects if _is_node(o)]
        nodefacts = list(nodes_snapshot.nodefacts)
        server_version = nodes_snapshot.meta.server_version
        current_version = nodes_snapshot.meta.current_version
        node_versions = dict(nodes_snapshot.meta.node_versions)
        objects = [o for o in objects if not _is_node(o)]  # nodes come from the snapshot only

    payload = build_payload([*objects, *node_objects], nodefacts)
    warnings = list(payload.warnings)
    if skipped:
        warnings.append(f"{skipped} documents without apiVersion and kind were ignored")
    meta = SnapshotMeta(
        format=FORMAT,
        id=payload.id,
        source="manifests",
        server_version=server_version,
        node_versions=node_versions,
        warnings=tuple(sorted(warnings)),
        current_version=current_version,
    )
    return Snapshot(
        meta=meta,
        objects=tuple(payload.objects),
        nodefacts=tuple(payload.nodefacts),
        form="directory",
        path=root,
    )


def load_helm_releases(snapshot_dir: str | Path | None) -> tuple[HelmRelease, ...]:
    """Releases from `<snapshot>/helm-releases.jsonl`, or () when the file is absent."""
    if snapshot_dir is None:
        return ()
    path = Path(snapshot_dir) / HELM_RELEASES_FILE
    if not path.is_file():
        return ()
    releases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError as exc:
            raise SnapshotFormatError(f"{HELM_RELEASES_FILE}:{number}: invalid JSON") from exc
        if not isinstance(record, Mapping):
            raise SnapshotFormatError(f"{HELM_RELEASES_FILE}:{number}: not a JSON object")
        releases.append(HelmRelease.from_dict(record))
    return tuple(sorted(releases, key=lambda r: (r.namespace, r.name)))

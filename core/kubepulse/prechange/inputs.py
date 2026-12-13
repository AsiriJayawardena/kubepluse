"""Analyzer inputs: snapshot and fixture directories, `--from-manifests DIR` and Helm release identities.

- `load_manifests(DIR, nodes_from=SNAPSHOT)`: every `.yaml`, `.yml` and `.json` file under DIR (sorted,
  recursive) becomes objects; `List` objects are flattened and the snapshot reduction rules apply
  (Secrets are dropped, env values redacted), except that other never-collected kinds (Events,
  EndpointSlices, ...) are kept as identities only and `meta.redaction.manifest_identities` is set
  (ADR-0008). The API version comes from each manifest. Nodes,
  NodeFacts and the current version come from the optional `--nodes-from` snapshot. The snapshot's
  `object_files` maps each object to the file it came from.
- `load_helm_releases(SNAPSHOT_DIR)`: `helm-releases.jsonl` when present (data-formats §1).
- `load_analysis_input(DIR)`: what `analyze --snapshot` and the KB fixture runner read. A snapshot
  directory gives the snapshot plus `helm-releases.jsonl`. A fixture directory (`meta.yaml`) gives its
  `objects.yaml` and `nodefacts.yaml`, plus the optional `manifests/` (analysed as `--from-manifests`
  would, with the fixture as the node source) and `helm-releases.yaml` (a list of
  `{name, namespace, chart, manifest}` with the release's rendered manifest text; only the identities
  of its objects are kept, like a decoded Helm release).

Reading files is allowed here; no cluster or network access is (ADR-0002).
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from kubepulse.kb.yamlio import YamlError, load_documents, load_one, load_text_documents
from kubepulse.prechange.context import HelmManifest, HelmRelease
from kubepulse.snapshot.formats import (
    FIXTURE_META_FILE,
    FORMAT,
    HELM_RELEASES_FILE,
    MANIFEST_IDENTITIES_KEY,
    SnapshotFormatError,
    api_group,
    object_key,
)
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.reduce import flatten
from kubepulse.snapshot.writer import build_payload

MANIFEST_SUFFIXES: Final = (".yaml", ".yml", ".json")
FIXTURE_MANIFESTS_DIR: Final = "manifests"
FIXTURE_HELM_FILE: Final = "helm-releases.yaml"


def _is_node(obj: Mapping[str, Any]) -> bool:
    return obj.get("kind") == "Node" and api_group(str(obj.get("apiVersion", ""))) == ""


def _read_manifest_dir(root: Path) -> tuple[list[Any], dict[str, str]]:
    """Raw documents of every manifest file under `root`, and object key -> relative file name."""
    raw: list[Any] = []
    files: dict[str, str] = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in MANIFEST_SUFFIXES):
        rel = path.relative_to(root).as_posix()
        documents: list[Any]
        if path.suffix.lower() == ".json":
            try:
                documents = [json.loads(path.read_text(encoding="utf-8"))]
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise SnapshotFormatError(f"{rel}: invalid JSON ({exc.__class__.__name__})") from exc
        else:
            try:
                documents = load_documents(path)
            except YamlError as exc:
                raise SnapshotFormatError(f"{rel}: {exc}") from exc
        for obj in flatten(documents):
            if isinstance(obj, Mapping):
                try:
                    files.setdefault(object_key(obj), rel)
                except SnapshotFormatError:
                    continue  # not an object; counted among the ignored documents
        raw.extend(documents)
    return raw, files


def _identified(raw: list[Any]) -> tuple[list[Mapping[str, Any]], int]:
    objects = [o for o in raw if isinstance(o, Mapping) and o.get("apiVersion") and o.get("kind")]
    return objects, len(raw) - len(objects)


def load_manifests(directory: str | Path, nodes_from: str | Path | None = None) -> Snapshot:
    root = Path(directory)
    if not root.is_dir():
        raise SnapshotFormatError(f"{root}: not a directory")
    raw, files = _read_manifest_dir(root)
    objects, skipped = _identified(raw)

    node_objects: list[Mapping[str, Any]] = []
    nodefacts: list[NodeFacts] = []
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

    payload = build_payload([*objects, *node_objects], nodefacts, manifest_identities=True)
    warnings = list(payload.warnings)
    if skipped:
        warnings.append(f"{skipped} documents without apiVersion and kind were ignored")
    meta = SnapshotMeta(
        format=FORMAT,
        id=payload.id,
        source="manifests",
        server_version=server_version,
        node_versions=node_versions,
        redaction={MANIFEST_IDENTITIES_KEY: True} if payload.identities else {},
        warnings=tuple(sorted(warnings)),
        current_version=current_version,
    )
    kept = {object_key(o) for o in payload.objects}
    return Snapshot(
        meta=meta,
        objects=tuple(payload.objects),
        nodefacts=tuple(payload.nodefacts),
        form="directory",
        path=root,
        object_files={k: v for k, v in sorted(files.items()) if k in kept},
    )


def _helm_release(record: Mapping[str, Any]) -> HelmRelease:
    """One `{name, namespace, chart, manifest}` of `helm-releases.yaml` as a release of identities."""
    for key in ("name", "namespace", "chart", "manifest"):
        if not isinstance(record.get(key), str):
            raise SnapshotFormatError(f"{FIXTURE_HELM_FILE}: every release needs a string {key}")
    try:
        documents = load_text_documents(record["manifest"])
    except YamlError as exc:
        raise SnapshotFormatError(f"{FIXTURE_HELM_FILE}: release {record['name']}: {exc}") from exc
    manifests = []
    for obj in flatten(documents):
        if not isinstance(obj, Mapping):
            continue
        raw_metadata = obj.get("metadata")
        metadata: Mapping[str, Any] = raw_metadata if isinstance(raw_metadata, Mapping) else {}
        if not obj.get("apiVersion") or not obj.get("kind") or not metadata.get("name"):
            continue
        manifests.append(
            HelmManifest(
                api_version=str(obj["apiVersion"]),
                kind=str(obj["kind"]),
                namespace=str(metadata.get("namespace") or ""),
                name=str(metadata["name"]),
            )
        )
    return HelmRelease(record["name"], record["namespace"], record["chart"], tuple(manifests))


def _fixture_helm_releases(path: Path) -> tuple[HelmRelease, ...]:
    try:
        document = load_one(path)
    except YamlError as exc:
        raise SnapshotFormatError(f"{FIXTURE_HELM_FILE}: {exc}") from exc
    if document is None:
        return ()
    if not isinstance(document, list) or not all(isinstance(r, Mapping) for r in document):
        raise SnapshotFormatError(f"{FIXTURE_HELM_FILE}: expected a list of releases")
    return tuple(sorted((_helm_release(r) for r in document), key=lambda r: (r.namespace, r.name)))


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


@dataclass(frozen=True)
class AnalysisInput:
    """Everything `analyze` reads from one directory."""

    snapshot: Snapshot
    helm_releases: tuple[HelmRelease, ...] = ()


def _merge_fixture_manifests(base: Snapshot, manifests_dir: Path) -> Snapshot:
    raw, files = _read_manifest_dir(manifests_dir)
    objects, skipped = _identified(raw)
    if base.nodefacts or any(_is_node(o) for o in base.objects):
        objects = [o for o in objects if not _is_node(o)]  # the fixture is the node source
    clash = sorted({object_key(o) for o in objects if object_key(o) in base.by_key})
    if clash:
        raise SnapshotFormatError(
            f"{base.path.name if base.path else 'fixture'}: {clash[0]} is in both objects.yaml and "
            f"{FIXTURE_MANIFESTS_DIR}/{files.get(clash[0], '?')}"
        )
    # base.objects were reduced when the fixture loaded, so no never-collected object is among them:
    # every identity-only object here comes from manifests/ (ADR-0008).
    payload = build_payload([*base.objects, *objects], base.nodefacts, manifest_identities=True)
    warnings = [*base.meta.warnings, *payload.warnings]
    if skipped:
        warnings.append(f"{skipped} documents without apiVersion and kind were ignored")
    kept = {object_key(o) for o in payload.objects}
    redaction = dict(base.meta.redaction)
    if payload.identities:
        redaction[MANIFEST_IDENTITIES_KEY] = True
    meta = dataclasses.replace(
        base.meta, id=payload.id, redaction=redaction, warnings=tuple(sorted(set(warnings)))
    )
    return Snapshot(
        meta=meta,
        objects=tuple(payload.objects),
        nodefacts=tuple(payload.nodefacts),
        form=base.form,
        path=base.path,
        object_files={k: v for k, v in sorted(files.items()) if k in kept and k not in base.by_key},
    )


def load_analysis_input(directory: str | Path) -> AnalysisInput:
    """Load a snapshot or fixture directory with the Helm releases and manifests that belong to it."""
    root = Path(directory)
    snapshot = load_snapshot(root)
    if snapshot.form != "fixture" or not (root / FIXTURE_META_FILE).is_file():
        return AnalysisInput(snapshot, load_helm_releases(root))
    manifests_dir = root / FIXTURE_MANIFESTS_DIR
    if manifests_dir.is_dir():
        snapshot = _merge_fixture_manifests(snapshot, manifests_dir)
    helm_file = root / FIXTURE_HELM_FILE
    helm = _fixture_helm_releases(helm_file) if helm_file.is_file() else ()
    return AnalysisInput(snapshot, helm)

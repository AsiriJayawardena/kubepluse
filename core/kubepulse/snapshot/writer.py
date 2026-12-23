"""Snapshot v1 writer (docs/specs/data-formats.md §1). Standard library only.

`write_snapshot` reduces its input again (reduction is idempotent), sorts and de-duplicates objects,
redacts NodeFacts, writes `objects.jsonl` and `nodefacts.jsonl` as deterministic JSON lines, and
writes `meta.json` last, so a directory with `meta.json` is complete.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kubepulse.snapshot.formats import (
    FORMAT,
    META_FILE,
    NODEFACTS_FILE,
    NODEFACTS_SOURCES,
    OBJECTS_FILE,
    REDACTION_RECORD,
    SNAPSHOT_SOURCES,
    api_group,
    canonical_json,
    context_sha256_12,
    dumps_line,
    excluded_resources_for_meta,
    object_key,
    object_sort_key,
    snapshot_id,
    utc_now,
)
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reduce import reduce_objects


@dataclass(frozen=True)
class Payload:
    """The serialized content of a snapshot: what its id is computed from."""

    objects: list[dict[str, Any]]
    nodefacts: list[NodeFacts]
    objects_bytes: bytes
    nodefacts_bytes: bytes
    warnings: list[str]
    identities: int = 0  # manifest objects kept as identities only (ADR-0008)

    @property
    def id(self) -> str:
        return snapshot_id(self.objects_bytes, self.nodefacts_bytes)


def _sorted_unique(
    objects: Iterable[dict[str, Any]], warnings: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Objects in file order without duplicate keys, with their canonical JSON (serialized once)."""
    decorated = sorted(((object_sort_key(o), canonical_json(o), o) for o in objects), key=lambda t: t[:2])
    out: list[dict[str, Any]] = []
    texts: list[str] = []
    previous: tuple[str, str, str, str] | None = None
    for sort_key, text, obj in decorated:
        if sort_key == previous:
            warnings.append(f"duplicate object key {object_key(obj)}: kept one copy")
            continue
        previous = sort_key
        out.append(obj)
        texts.append(text)
    return out, texts


def build_payload(
    objects: Iterable[Any],
    nodefacts: Iterable[NodeFacts | Mapping[str, Any]] | None = None,
    *,
    manifest_identities: bool = False,
) -> Payload:
    """Reduce, sort, de-duplicate and serialize. Pure: the same input in any order gives the same bytes.

    `manifest_identities` is for objects read from manifest files only (ADR-0008); snapshot writers
    and readers never set it.
    """
    reduction = reduce_objects(objects, manifest_identities=manifest_identities)
    warnings = reduction.warnings()
    identities = reduction.identities
    sorted_objects, texts = _sorted_unique(reduction.objects, warnings)
    del reduction
    # The lines dumps_line would write, from the texts the sort already made.
    objects_bytes = "".join(f"{text}\n" for text in texts).encode("utf-8")
    del texts

    facts: list[NodeFacts] = []
    for record in nodefacts or ():
        parsed = record if isinstance(record, NodeFacts) else NodeFacts.from_dict(record)
        facts.append(parsed.redacted())
    decorated = sorted(((f.node, canonical_json(f.to_dict()), f) for f in facts), key=lambda t: t[:2])
    unique_facts: list[NodeFacts] = []
    for node, _, record in decorated:
        if unique_facts and unique_facts[-1].node == node:
            warnings.append(f"duplicate nodefacts for node {node}: kept one record")
            continue
        unique_facts.append(record)
    nodefacts_bytes = b"".join(dumps_line(f.to_dict()) for f in unique_facts)
    return Payload(sorted_objects, unique_facts, objects_bytes, nodefacts_bytes, warnings, identities)


def node_versions_from(objects: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """`{node name: kubeletVersion}` from Node objects."""
    versions: dict[str, str] = {}
    for obj in objects:
        if obj.get("kind") != "Node" or api_group(str(obj.get("apiVersion", ""))) != "":
            continue
        metadata = obj.get("metadata")
        status = obj.get("status")
        name = metadata.get("name") if isinstance(metadata, Mapping) else None
        node_info = status.get("nodeInfo") if isinstance(status, Mapping) else None
        version = node_info.get("kubeletVersion") if isinstance(node_info, Mapping) else None
        if isinstance(name, str) and isinstance(version, str):
            versions[name] = version
    return dict(sorted(versions.items()))


def resource_counts_from(objects: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Fallback counts keyed by `kind[.group]` in lower case (a form kubectl accepts as a resource).

    Producers that use discovery pass plural resource names (`pods`, `bgppeers.crd.projectcalico.org`)
    instead, as in the spec example.
    """
    counts: dict[str, int] = {}
    for obj in objects:
        group = api_group(str(obj.get("apiVersion", "")))
        name = str(obj.get("kind", "")).lower() + (f".{group}" if group else "")
        counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items()))


def write_snapshot(
    out_dir: str | os.PathLike[str],
    objects: Iterable[Any],
    *,
    source: str,
    nodefacts: Iterable[NodeFacts | Mapping[str, Any]] | None = None,
    collected_at: str | None = None,
    server_version: str | None = None,
    node_versions: Mapping[str, str] | None = None,
    context: str | None = None,
    resource_counts: Mapping[str, int] | None = None,
    warnings: Iterable[str] = (),
    overwrite: bool = False,
) -> dict[str, Any]:
    """Write a `kubepulse-snapshot/v1` directory and return its meta.json content.

    - `objects`: raw or reduced Kubernetes objects; `List` objects are flattened. Excluded kinds are
      dropped and reported in `warnings`.
    - `nodefacts`: NodeFacts records or their dict form; they are redacted before writing.
    - `context`: the kube context name; only its sha256 prefix is written (`context_sha256_12`).
    - `node_versions`: defaults to the kubelet versions of the Node objects.
    - `resource_counts`: defaults to counts per `kind[.group]` (see `resource_counts_from`).

    Raises FileExistsError if the directory already holds a snapshot and `overwrite` is False.
    """
    if source not in SNAPSHOT_SOURCES:
        raise ValueError(f"unknown snapshot source {source!r}; expected one of {SNAPSHOT_SOURCES}")
    path = Path(out_dir)
    if not overwrite and any((path / name).exists() for name in (META_FILE, OBJECTS_FILE, NODEFACTS_FILE)):
        raise FileExistsError(f"{path} already contains a snapshot")

    payload = build_payload(objects, nodefacts)
    for record in payload.nodefacts:
        if record.source not in NODEFACTS_SOURCES:
            raise ValueError(f"unknown nodefacts source {record.source!r} for node {record.node}")

    meta: dict[str, Any] = {
        "format": FORMAT,
        "id": payload.id,
        "source": source,
        "collected_at": collected_at or utc_now(),
        "server_version": server_version,
        "node_versions": dict(sorted((node_versions or node_versions_from(payload.objects)).items())),
        "context_sha256_12": context_sha256_12(context) if context else None,
        "resource_counts": dict(sorted((resource_counts or resource_counts_from(payload.objects)).items())),
        "excluded_resources": excluded_resources_for_meta(),
        "redaction": dict(REDACTION_RECORD),
        "warnings": sorted({*warnings, *payload.warnings}),
    }

    path.mkdir(parents=True, exist_ok=True)
    # meta.json marks a complete snapshot: remove an old one first, write the new one last.
    (path / META_FILE).unlink(missing_ok=True)
    (path / OBJECTS_FILE).write_bytes(payload.objects_bytes)
    nodefacts_path = path / NODEFACTS_FILE
    if payload.nodefacts:
        nodefacts_path.write_bytes(payload.nodefacts_bytes)
    elif nodefacts_path.exists():
        nodefacts_path.unlink()
    meta_text = json.dumps(meta, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    (path / META_FILE).write_bytes(meta_text.encode("utf-8"))
    return meta

"""In-memory snapshot model shared by the directory and fixture forms (Phase 0: dataclasses)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

from kubepulse.snapshot.formats import api_group, minor_of, object_key
from kubepulse.snapshot.nodefacts import NodeFacts

SnapshotForm = Literal["directory", "fixture"]


@dataclass(frozen=True)
class SnapshotMeta:
    """meta.json (directory form) or meta.yaml (fixture form), typed."""

    format: str
    id: str
    source: str
    collected_at: str | None = None
    server_version: str | None = None
    node_versions: dict[str, str] = field(default_factory=dict)
    context_sha256_12: str | None = None
    resource_counts: dict[str, int] = field(default_factory=dict)
    excluded_resources: tuple[str, ...] = ()
    redaction: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    # Fixture form only.
    description: str | None = None
    current_version: str | None = None
    target_version: str | None = None

    @property
    def current_minor(self) -> str | None:
        """`meta.current_version` for fixtures, else the minor of `meta.server_version`."""
        return minor_of(self.current_version) or minor_of(self.server_version)


@dataclass(frozen=True)
class Snapshot:
    """A loaded snapshot: sorted, reduced objects plus NodeFacts records."""

    meta: SnapshotMeta
    objects: tuple[dict[str, Any], ...]
    nodefacts: tuple[NodeFacts, ...]
    form: SnapshotForm
    path: Path | None = None
    # Object key -> the manifest file (relative to the manifests directory) the object came from.
    # Only manifest-based inputs (`--from-manifests`, a fixture's `manifests/`) fill it.
    object_files: Mapping[str, str] = field(default_factory=dict, compare=False, repr=False)

    @property
    def id(self) -> str:
        return self.meta.id

    @property
    def current_minor(self) -> str | None:
        return self.meta.current_minor

    @cached_property
    def by_key(self) -> Mapping[str, dict[str, Any]]:
        """Objects by `group/kind/namespace/name`."""
        return {object_key(obj): obj for obj in self.objects}

    @cached_property
    def nodefacts_by_node(self) -> Mapping[str, NodeFacts]:
        return {record.node: record for record in self.nodefacts}

    def get(self, key: str) -> dict[str, Any] | None:
        return self.by_key.get(key)

    def objects_of(self, kind: str, group: str = "") -> list[dict[str, Any]]:
        """All objects of one kind in one API group (empty group for core), in snapshot order."""
        return [
            obj
            for obj in self.objects
            if obj.get("kind") == kind and api_group(str(obj.get("apiVersion", ""))) == group
        ]

    def kind_counts(self) -> dict[str, int]:
        """Object counts keyed by `group/kind`."""
        counts: dict[str, int] = {}
        for obj in self.objects:
            key = f"{api_group(str(obj.get('apiVersion', '')))}/{obj.get('kind')}"
            counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items()))

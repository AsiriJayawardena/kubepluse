"""The cluster cache: reduced objects from every informer, and snapshots built from them.

- Objects are reduced **on ingest** (`snapshot.reduce.reduce_object`: managedFields, last-applied,
  the ConfigMap allowlist, env literals), so the cache never holds data a snapshot may not hold.
  List items arrive without `kind`/`apiVersion`; the informer fills them in before reduction.
- Listeners get every add, update and delete (the controllers' event fan-out). They run on the
  informer's thread and must only hand work over (for example `loop.call_soon_threadsafe`).
- `build_snapshot` gives a `snapshot.model.Snapshot` with the same content and meta as
  `testbed/snapshot.py` plus `snapshot.reader.load_snapshot` would give for the same objects:
  same reduction, ordering and id; `resource_counts` keyed by discovery names; warnings of the same
  form (`bgpfilters.crd.projectcalico.org: forbidden`). Only `source` (`informer`) and
  `collected_at` differ. `write_snapshot` writes it through `snapshot.writer.write_snapshot`.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from kubepulse.service.crds import NODE_FACTS, nodefacts_from_cr
from kubepulse.service.discovery import ApiResource
from kubepulse.service.metrics import INFORMER_EVENTS
from kubepulse.snapshot.formats import (
    FORMAT,
    META_FILE,
    REDACTION_RECORD,
    SnapshotError,
    api_group,
    context_sha256_12,
    excluded_resources_for_meta,
    object_key,
    utc_now,
)
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reduce import reduce_object
from kubepulse.snapshot.writer import build_payload, node_versions_from, write_snapshot

EventType = Literal["ADDED", "MODIFIED", "DELETED"]
NODES_NOT_COLLECTED = "nodes: not collected; node_versions is empty"


@dataclass(frozen=True)
class CacheEvent:
    type: EventType
    resource: str
    key: str
    obj: Mapping[str, Any]
    old: Mapping[str, Any] | None = None


Listener = Callable[[CacheEvent], None]


def ingest(resource: ApiResource, raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """Fill in kind/apiVersion for list items, then reduce. None when the object must be dropped."""
    obj = dict(raw)
    obj.setdefault("kind", resource.kind)
    obj.setdefault("apiVersion", resource.api_version)
    return reduce_object(obj)


@dataclass
class _ResourceState:
    resource: ApiResource
    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    listed: bool = False
    failure: str | None = None
    dropped: dict[str, int] = field(default_factory=dict)


def _drop_label(raw: Mapping[str, Any], resource: ApiResource) -> str:
    kind = raw.get("kind") if isinstance(raw.get("kind"), str) else resource.kind
    api_version = raw.get("apiVersion") if isinstance(raw.get("apiVersion"), str) else resource.api_version
    return f"{api_group(str(api_version))}/{kind}"


class ClusterCache:
    """Thread-safe in-memory store of reduced objects, keyed by resource name and object key."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[str, _ResourceState] = {}
        self._listeners: list[Listener] = []
        self.server_version: str | None = None
        self.discovery_warnings: list[str] = []
        # Set once the first discovery has registered every resource (see `synced`).
        self.discovered = False

    # ------------------------------------------------------------ registration and state

    def add_listener(self, listener: Listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def remove_listener(self, listener: Listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def register(self, resource: ApiResource) -> None:
        with self._lock:
            self._states.setdefault(resource.name, _ResourceState(resource))

    def unregister(self, name: str) -> None:
        with self._lock:
            self._states.pop(name, None)

    def resources(self) -> list[ApiResource]:
        with self._lock:
            return [s.resource for s in self._states.values()]

    def has_resource(self, name: str) -> bool:
        with self._lock:
            return name in self._states

    def mark_failed(self, name: str, reason: str) -> None:
        """The resource cannot be listed (forbidden, not found...). It counts as done, with a warning."""
        with self._lock:
            state = self._states.get(name)
            if state is not None:
                state.failure = reason

    def pending(self) -> list[str]:
        """Resources whose first list has not finished and that have not failed."""
        with self._lock:
            return sorted(n for n, s in self._states.items() if not s.listed and s.failure is None)

    def synced(self) -> bool:
        """Discovery has run once and every registered resource finished its first list (or failed)."""
        with self._lock:
            return self.discovered and not self.pending()

    # ------------------------------------------------------------ updates (informer threads)

    def _emit(self, events: list[CacheEvent]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for event in events:
            INFORMER_EVENTS.labels(resource=event.resource, type=event.type).inc()
            for listener in listeners:
                listener(event)

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        """Result of a full list: replace the resource's objects, emitting the differences."""
        events: list[CacheEvent] = []
        with self._lock:
            state = self._states.get(name)
            if state is None:
                return
            fresh: dict[str, dict[str, Any]] = {}
            dropped: dict[str, int] = {}
            for raw in raw_objects:
                reduced = ingest(state.resource, raw)
                if reduced is None:
                    label = _drop_label(raw, state.resource)
                    dropped[label] = dropped.get(label, 0) + 1
                    continue
                fresh[object_key(reduced)] = reduced
            for key, obj in fresh.items():
                old = state.objects.get(key)
                if old is None:
                    events.append(CacheEvent("ADDED", name, key, obj))
                elif old != obj:
                    events.append(CacheEvent("MODIFIED", name, key, obj, old))
            for key, old in state.objects.items():
                if key not in fresh:
                    events.append(CacheEvent("DELETED", name, key, old, old))
            state.objects = fresh
            state.dropped = dropped
            state.listed = True
            state.failure = None
        self._emit(events)

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:
        """One watch event (ADDED, MODIFIED or DELETED)."""
        events: list[CacheEvent] = []
        with self._lock:
            state = self._states.get(name)
            if state is None:
                return
            reduced = ingest(state.resource, raw)
            if reduced is None:
                return
            key = object_key(reduced)
            old = state.objects.get(key)
            if event_type == "DELETED":
                if old is not None:
                    del state.objects[key]
                    events.append(CacheEvent("DELETED", name, key, old, old))
            else:
                state.objects[key] = reduced
                events.append(CacheEvent("ADDED" if old is None else "MODIFIED", name, key, reduced, old))
        self._emit(events)

    # ------------------------------------------------------------ reads

    def get(self, name: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._states.get(name)
            return state.objects.get(key) if state is not None else None

    def list_objects(self, name: str) -> list[dict[str, Any]]:
        with self._lock:
            state = self._states.get(name)
            return list(state.objects.values()) if state is not None else []

    def counts(self) -> dict[str, int]:
        """Object counts per resource that has been listed."""
        with self._lock:
            return {n: len(s.objects) for n, s in sorted(self._states.items()) if s.listed}

    # ------------------------------------------------------------ snapshots

    def _collect(self) -> tuple[list[dict[str, Any]], dict[str, int], list[str], list[NodeFacts]]:
        objects: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        warnings: list[str] = list(self.discovery_warnings)
        nodefacts: list[NodeFacts] = []
        with self._lock:
            for name, state in sorted(self._states.items()):
                if state.failure is not None and not state.listed:
                    warnings.append(f"{name}: {state.failure}")
                    continue
                if not state.listed:
                    warnings.append(f"{name}: not synced")
                    continue
                values = list(state.objects.values())
                counts[name] = len(values)
                objects.extend(values)
                warnings.extend(
                    f"{name}: dropped {count} {what} object(s) during reduction"
                    for what, count in sorted(state.dropped.items())
                )
                if name == NODE_FACTS.name:
                    for cr in values:
                        try:
                            nodefacts.append(nodefacts_from_cr(cr))
                        except SnapshotError as exc:
                            metadata = cr.get("metadata")
                            node = metadata.get("name") if isinstance(metadata, Mapping) else "?"
                            warnings.append(f"nodefacts: {node}: skipped ({exc.__class__.__name__})")
        if "nodes" not in counts:
            warnings.append(NODES_NOT_COLLECTED)
        return objects, counts, warnings, nodefacts

    def build_snapshot(
        self,
        *,
        context: str | None = None,
        collected_at: str | None = None,
        excluded_resources: Iterable[str] = (),
    ) -> Snapshot:
        """A Snapshot of the cache, as `load_snapshot` would return it for `write_snapshot`'s output."""
        objects, counts, warnings, nodefacts = self._collect()
        payload = build_payload(objects, nodefacts)
        meta = SnapshotMeta(
            format=FORMAT,
            id=payload.id,
            source="informer",
            collected_at=collected_at or utc_now(),
            server_version=self.server_version,
            node_versions=node_versions_from(payload.objects),
            context_sha256_12=context_sha256_12(context) if context else None,
            resource_counts=dict(sorted(counts.items())),
            excluded_resources=tuple(meta_excluded_resources(excluded_resources)),
            redaction=dict(REDACTION_RECORD),
            warnings=tuple(sorted({*warnings, *payload.warnings})),
        )
        return Snapshot(
            meta=meta, objects=tuple(payload.objects), nodefacts=tuple(payload.nodefacts), form="directory"
        )


def meta_excluded_resources(extra: Iterable[str]) -> list[str]:
    """data-formats §1 `excluded_resources`, plus anything else `core.watch.excludeResources` names."""
    base = excluded_resources_for_meta()
    return base + sorted({e.strip().lower() for e in extra} - set(base))


def write_cache_snapshot(
    snapshot: Snapshot, out_dir: str | os.PathLike[str], *, context: str | None
) -> dict[str, Any]:
    """Write a snapshot built by `ClusterCache.build_snapshot` as a §1 directory. Returns meta.json.

    Goes through `snapshot.writer.write_snapshot`, so the files are byte-identical to any other
    producer's for the same objects. meta.json is then given the cache's `excluded_resources`
    (meta.json is not part of the id hash).
    """
    meta = snapshot.meta
    written = write_snapshot(
        out_dir,
        snapshot.objects,
        source="informer",
        nodefacts=snapshot.nodefacts or None,
        collected_at=meta.collected_at,
        server_version=meta.server_version,
        node_versions=meta.node_versions,
        context=context,
        resource_counts=meta.resource_counts,
        warnings=meta.warnings,
        overwrite=True,
    )
    if written["id"] != snapshot.id:  # pragma: no cover - build_payload is deterministic
        raise SnapshotError(f"snapshot id changed while writing ({snapshot.id} -> {written['id']})")
    if list(meta.excluded_resources) != written["excluded_resources"]:
        written["excluded_resources"] = list(meta.excluded_resources)
        text = json.dumps(written, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        path = Path(out_dir) / META_FILE
        tmp = path.with_name(META_FILE + ".tmp")
        tmp.write_bytes(text.encode("utf-8"))
        tmp.replace(path)
    return written

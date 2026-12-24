"""The cluster cache: reduced objects from every informer, and snapshots built from them.

- Objects are reduced **on ingest** (`snapshot.reduce.reduce_object`: managedFields, last-applied,
  the ConfigMap allowlist, env literals), so the cache never holds data a snapshot may not hold.
  List items arrive without `kind`/`apiVersion`; the informer fills them in before reduction.
- Listeners get every add, update and delete (the controllers' event fan-out). They run on the
  informer's thread and must only hand work over (for example `loop.call_soon_threadsafe`).
  Events of a resource's first list carry `initial=True`: they are the baseline, not changes.
- Next to each reduced object the cache keeps keyed digests of the values reduction hid
  (`changes.hidden.hidden_digests`: env literals, ConfigMap data outside the allowlist), so the
  change journal can tell that such a value changed without ever seeing it. Digests stay in memory
  and are never part of a snapshot.
- **Large-cluster mode** (data-formats §1, "Large-cluster mode (core's cache)"; config.md): with
  `large` true at ingest, a reduced object is also trimmed (`service.trim`) and compacted
  (`service.compact`: equal strings, integers and subtrees shared between objects), and a
  metadata-only kind arriving as `PartialObjectMetadata` takes its resource's kind and apiVersion.
  Cache objects are read-only for every consumer, in every mode. `compact_all` brings the objects
  already cached into that form when the mode turns on; a list that began before the switch is
  brought into it at its commit. Snapshots of a trimmed cache say so in `meta.redaction`.
- **Snapshots** start from `view()`: the references every resource holds, taken in one lock hold
  (a consistent cut; NodeFacts are parsed later, outside the lock). Stored objects are never
  changed: an update stores a new object (`tests/service/test_service_snapshot_stream.py` holds the
  cache to that), so the cut costs one pointer per object and later updates never reach it.
  `write_snapshot` streams the cut into a §1 directory (`snapshot.stream`: reduced again one object
  at a time, hashed and written line by line, moved into place when complete), so its transient
  heap is one object plus the sort keys. `build_snapshot` streams into the hash only and keeps the
  reduced copies, for callers that read a snapshot without writing it. Both give what
  `testbed/snapshot.py` plus `snapshot.reader.load_snapshot` give for the same objects: the same
  bytes, ordering and id as `snapshot.writer`; `resource_counts` keyed by discovery names; warnings
  of the same form (`bgpfilters.crd.projectcalico.org: forbidden`). Only `source` (`informer`) and
  `collected_at` differ.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from kubepulse.changes.hidden import hidden_digests
from kubepulse.service.compact import Compactor
from kubepulse.service.crds import NODE_FACTS, NODE_REPORTS, nodefacts_from_cr
from kubepulse.service.discovery import ApiResource
from kubepulse.service.metrics import CACHE_COMPACTIONS, INFORMER_EVENTS
from kubepulse.service.trim import PARTIAL_KINDS, partial_to_resource, trim_object
from kubepulse.snapshot.formats import (
    FORMAT,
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
from kubepulse.snapshot.stream import (
    NodeFactsOrder,
    ObjectOrder,
    StreamedPayload,
    stream_payload,
    write_directory,
)

EventType = Literal["ADDED", "MODIFIED", "DELETED"]
# Agent-owned custom resources never go into `objects.jsonl`: NodeFacts reach the snapshot through
# `nodefacts.jsonl` (flag values redacted by `snapshot.nodefacts`), and a NodeReport is runtime state
# that carries no desired configuration. Their CR status is not re-redacted on ingest, so keeping it
# out of the object list is what keeps unredacted agent data out of snapshot files.
AGENT_CRS = frozenset({NODE_FACTS.name, NODE_REPORTS.name})
NODES_NOT_COLLECTED = "nodes: not collected; node_versions is empty"
LARGE_CLUSTER_REDACTION_KEY = "large_cluster"  # meta.redaction, set when the cache was trimmed
COMPACT_CHUNK = 2000  # objects brought into the large-cluster form per lock hold by compact_all


@dataclass(frozen=True)
class CacheEvent:
    type: EventType
    resource: str
    key: str
    obj: Mapping[str, Any]
    old: Mapping[str, Any] | None = None
    initial: bool = False  # from the resource's first list: a baseline, not a change
    digests: Mapping[str, str] = field(default_factory=dict)  # hidden-value digests of `obj`
    old_digests: Mapping[str, str] = field(default_factory=dict)  # ... and of `old`


Listener = Callable[[CacheEvent], None]
NO_DIGESTS: Mapping[str, str] = {}


class LargeForm:
    """The large-cluster form of a reduced object: trimmed, then compacted (module docstring)."""

    def __init__(self, compactor: Compactor) -> None:
        self.compactor = compactor

    def apply(self, reduced: Mapping[str, Any]) -> dict[str, Any]:
        return self.compactor.compact(trim_object(reduced))


def ingest(resource: ApiResource, raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """Fill in kind/apiVersion for list items, then reduce. None when the object must be dropped."""
    reduced, _ = ingest_with_digests(resource, raw)
    return reduced


def ingest_with_digests(
    resource: ApiResource, raw: Mapping[str, Any], *, form: LargeForm | None = None
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """`ingest`, plus the keyed digests of the values the reduction hid (empty when dropped).

    With `form` (large-cluster mode) the reduced object is also trimmed and compacted. A
    `PartialObjectMetadata` (a metadata-only watch) takes the resource's kind and apiVersion in
    either mode, so one that arrives just after the mode turned off is still keyed right."""
    obj = dict(raw)
    if obj.get("kind") in PARTIAL_KINDS:
        obj = dict(partial_to_resource(obj, resource.kind, resource.api_version))
    obj.setdefault("kind", resource.kind)
    obj.setdefault("apiVersion", resource.api_version)
    reduced = reduce_object(obj)
    if reduced is None:
        return None, {}
    digests = hidden_digests(obj)
    return (form.apply(reduced) if form is not None else reduced), digests


def _list_events(
    name: str,
    fresh: Mapping[str, dict[str, Any]],
    digests: Mapping[str, Mapping[str, str]],
    old_objects: Mapping[str, dict[str, Any]],
    old_digest_map: Mapping[str, Mapping[str, str]],
    *,
    initial: bool,
) -> list[CacheEvent]:
    """The events a full list implies against the objects it replaces."""
    events: list[CacheEvent] = []
    for key, obj in fresh.items():
        old = old_objects.get(key)
        new_digests = digests.get(key, NO_DIGESTS)
        old_digests = old_digest_map.get(key, NO_DIGESTS)
        if old is None:
            events.append(CacheEvent("ADDED", name, key, obj, initial=initial, digests=new_digests))
        elif old != obj or old_digests != new_digests:
            events.append(
                CacheEvent(
                    "MODIFIED",
                    name,
                    key,
                    obj,
                    old,
                    initial=initial,
                    digests=new_digests,
                    old_digests=old_digests,
                )
            )
    for key, old in old_objects.items():
        if key not in fresh:
            old_digests = old_digest_map.get(key, NO_DIGESTS)
            events.append(
                CacheEvent(
                    "DELETED",
                    name,
                    key,
                    old,
                    old,
                    initial=initial,
                    digests=old_digests,
                    old_digests=old_digests,
                )
            )
    return events


@dataclass
class _ResourceState:
    resource: ApiResource
    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    digests: dict[str, dict[str, str]] = field(default_factory=dict)
    listed: bool = False
    failure: str | None = None
    dropped: dict[str, int] = field(default_factory=dict)


def _drop_label(raw: Mapping[str, Any], resource: ApiResource) -> str:
    kind = raw.get("kind") if isinstance(raw.get("kind"), str) else resource.kind
    api_version = raw.get("apiVersion") if isinstance(raw.get("apiVersion"), str) else resource.api_version
    return f"{api_group(str(api_version))}/{kind}"


class _ListStage:
    """A list in progress: each page is reduced as it arrives, so raw pages are not all held at once.

    Reduction runs outside the cache lock; `commit` takes the lock only for the swap.
    """

    def __init__(self, cache: ClusterCache, name: str, resource: ApiResource | None) -> None:
        self.cache = cache
        self.name = name
        self.resource = resource
        self.fresh: dict[str, dict[str, Any]] = {}
        self.digests: dict[str, dict[str, str]] = {}
        self.dropped: dict[str, int] = {}
        self.plain: set[str] = set()  # keys ingested while large-cluster mode was off
        self.any_large = False  # a page was ingested in the large-cluster form

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        resource = self.resource
        if resource is None:
            return
        form = self.cache.large_form()
        self.any_large = self.any_large or form is not None
        for raw in raw_objects:
            reduced, hidden = ingest_with_digests(resource, raw, form=form)
            if reduced is None:
                label = _drop_label(raw, resource)
                self.dropped[label] = self.dropped.get(label, 0) + 1
                continue
            key = object_key(reduced)
            self.fresh[key] = reduced
            if form is None:
                self.plain.add(key)
            else:
                self.plain.discard(key)
            if hidden:
                self.digests[key] = hidden

    def commit(self) -> None:
        if self.resource is not None:
            self.cache._swap(self)


class ClusterCache:
    """Thread-safe in-memory store of reduced objects, keyed by resource name and object key."""

    def __init__(
        self, *, large: Callable[[], bool] | None = None, compactor: Compactor | None = None
    ) -> None:
        """`large` says whether core's large-cluster mode is on (asked at every ingest); without it
        the cache never trims or compacts."""
        self._lock = threading.RLock()
        self._states: dict[str, _ResourceState] = {}
        self._listeners: list[Listener] = []
        self.server_version: str | None = None
        self.discovery_warnings: list[str] = []
        # Set once the first discovery has registered every resource (see `synced`).
        self.discovered = False
        self._large = large
        self._form = LargeForm(compactor or Compactor()) if large is not None else None
        # Resources that may hold objects in the large-cluster form: one leaves the set when a
        # whole list of it was taken in the plain form (the relist after the mode turned off).
        self._trimmed: set[str] = set()

    def large_form(self) -> LargeForm | None:
        """The large-cluster form when the mode is on now, else None."""
        if self._form is None or self._large is None or not self._large():
            return None
        return self._form

    @property
    def trimmed(self) -> bool:
        """Whether any cached object may be in the large-cluster form (snapshots then say so)."""
        with self._lock:
            return bool(self._trimmed)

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
            self._trimmed.discard(name)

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

    def begin_replace(self, name: str) -> _ListStage:
        """Start a full list of `name`: pages are reduced into a staging map, swapped in on commit."""
        with self._lock:
            state = self._states.get(name)
            resource = state.resource if state is not None else None
        return _ListStage(self, name, resource)

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        """Result of a full list: replace the resource's objects, emitting the differences."""
        stage = self.begin_replace(name)
        stage.add_page(raw_objects)
        stage.commit()

    def _swap(self, stage: _ListStage) -> None:
        """Swap a finished list in. Comparing it with the old objects is CPU work over the whole
        resource, so it runs outside the lock: readers on the event loop (`/readyz`, heartbeats)
        never wait for it. Only this resource's informer thread replaces or applies to its state,
        so the old map does not change meanwhile; a re-registration in between drops the swap."""
        name = stage.name
        fresh, digests, dropped = stage.fresh, stage.digests, stage.dropped
        form = self.large_form()
        if form is not None and stage.plain:  # the mode turned on while this list ran
            for key in stage.plain:
                fresh[key] = form.apply(fresh[key])
            stage.plain.clear()
        large = form is not None or stage.any_large
        with self._lock:
            state = self._states.get(name)
            if state is None or state.resource is not stage.resource:
                return
            initial = not state.listed
            old_objects, old_digest_map = state.objects, state.digests
        events = _list_events(name, fresh, digests, old_objects, old_digest_map, initial=initial)
        with self._lock:
            if self._states.get(name) is not state or state.objects is not old_objects:
                return  # re-registered, or swapped by another informer of the resource meanwhile
            state.objects = fresh
            state.digests = digests
            state.dropped = dropped
            state.listed = True
            state.failure = None
            if large:
                self._trimmed.add(name)
            else:
                self._trimmed.discard(name)
        self._emit(events)

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:
        """One watch event (ADDED, MODIFIED or DELETED). Reduction and the hidden-value digests
        run outside the lock (they deep-copy and hash the object); the lock covers the map update."""
        with self._lock:
            state = self._states.get(name)
            if state is None:
                return
            resource = state.resource
        form = self.large_form()
        reduced, hidden = ingest_with_digests(resource, raw, form=form)
        if reduced is None:
            return
        key = object_key(reduced)
        events: list[CacheEvent] = []
        with self._lock:
            if self._states.get(name) is not state:
                return  # unregistered or re-registered meanwhile
            if form is not None:
                self._trimmed.add(name)
            old = state.objects.get(key)
            old_digests = state.digests.get(key, NO_DIGESTS)
            if event_type == "DELETED":
                if old is not None:
                    del state.objects[key]
                    state.digests.pop(key, None)
                    events.append(
                        CacheEvent(
                            "DELETED", name, key, old, old, digests=old_digests, old_digests=old_digests
                        )
                    )
            else:
                state.objects[key] = reduced
                if hidden:
                    state.digests[key] = hidden
                else:
                    state.digests.pop(key, None)
                events.append(
                    CacheEvent(
                        "ADDED" if old is None else "MODIFIED",
                        name,
                        key,
                        reduced,
                        old,
                        digests=hidden or NO_DIGESTS,
                        old_digests=old_digests,
                    )
                )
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

    def count(self, name: str) -> int | None:
        """How many objects of one resource are cached; None before its first list."""
        with self._lock:
            state = self._states.get(name)
            return len(state.objects) if state is not None and state.listed else None

    # ------------------------------------------------------------ large-cluster mode

    def compact_all(self) -> int:
        """Bring every cached object into the large-cluster form (when the mode is on now).

        Objects are processed outside the lock in chunks; a chunk is swapped in under the lock,
        each object only if the cache still holds the same one (a newer version arrived through
        `apply` in its own form). No events: values a consumer reads do not change. Returns how
        many objects were replaced. Blocking; core runs it on a worker thread."""
        form = self.large_form()
        if form is None:
            return 0
        replaced = 0
        with self._lock:
            names = sorted(self._states)
        try:
            for name in names:
                with self._lock:
                    state = self._states.get(name)
                    items = list(state.objects.items()) if state is not None else []
                    if state is not None:
                        self._trimmed.add(name)
                for start in range(0, len(items), COMPACT_CHUNK):
                    chunk = items[start : start + COMPACT_CHUNK]
                    done = [(key, old, form.apply(old)) for key, old in chunk]
                    with self._lock:
                        if self._states.get(name) is not state or state is None:
                            break
                        for key, old, new in done:
                            if state.objects.get(key) is old:
                                state.objects[key] = new
                                replaced += 1
        except Exception:
            CACHE_COMPACTIONS.labels(result="error").inc()
            raise
        CACHE_COMPACTIONS.labels(result="ok").inc()
        return replaced

    # ------------------------------------------------------------ snapshots

    def view(self) -> CacheView:
        """A consistent cut of the cache (module docstring): references only, one lock hold."""
        objects: list[Mapping[str, Any]] = []
        nodefacts: list[Mapping[str, Any]] = []
        counts: dict[str, int] = {}
        with self._lock:
            warnings: list[str] = list(self.discovery_warnings)
            for name, state in sorted(self._states.items()):
                if state.failure is not None and not state.listed:
                    warnings.append(f"{name}: {state.failure}")
                    continue
                if not state.listed:
                    warnings.append(f"{name}: not synced")
                    continue
                counts[name] = len(state.objects)
                if name == NODE_FACTS.name:
                    nodefacts.extend(state.objects.values())
                elif name not in AGENT_CRS:
                    objects.extend(state.objects.values())
                warnings.extend(
                    f"{name}: dropped {count} {what} object(s) during reduction"
                    for what, count in sorted(state.dropped.items())
                )
            trimmed = bool(self._trimmed)
            server_version = self.server_version
        if "nodes" not in counts:
            warnings.append(NODES_NOT_COLLECTED)
        return CacheView(objects, nodefacts, counts, tuple(warnings), trimmed, server_version)

    def build_snapshot(
        self,
        *,
        context: str | None = None,
        collected_at: str | None = None,
        excluded_resources: Iterable[str] = (),
    ) -> Snapshot:
        """The cache as an in-memory Snapshot, equal to what `load_snapshot` reads back from the
        directory `write_snapshot` writes. Its objects are reduced copies (one per object, made while
        streaming into the id's hash); no text is held. Blocking."""
        view = self.view()
        stamp = collected_at or utc_now()
        warnings = list(view.warnings)
        payload = stream_payload(ObjectOrder(view.objects), _nodefacts_order(view, warnings), keep=True)
        doc = _meta_document(view, payload, warnings, stamp, context, excluded_resources)
        return _snapshot(doc, payload)

    def write_snapshot(
        self,
        parent: str | os.PathLike[str],
        *,
        name: str | None = None,
        context: str | None = None,
        collected_at: str | None = None,
        excluded_resources: Iterable[str] = (),
        keep: bool = False,
    ) -> WrittenSnapshot:
        """Stream the cache into the §1 directory `parent/<name>` (default: the snapshot id).

        The transient heap is one object plus the sort keys (`snapshot.stream`). The directory
        appears complete or not at all: a failure leaves no partial snapshot and leaves whatever
        was at the target as it was. With `keep`, the result also holds the Snapshot (as
        `build_snapshot` gives it, without a second pass). Blocking."""
        view = self.view()
        stamp = collected_at or utc_now()
        warnings = list(view.warnings)
        written = write_directory(
            parent,
            ObjectOrder(view.objects),
            _nodefacts_order(view, warnings),
            meta=lambda p: _meta_document(view, p, warnings, stamp, context, excluded_resources),
            name=name,
            keep=keep,
        )
        payload = written.payload
        return WrittenSnapshot(
            path=written.path,
            meta=written.meta,
            objects=payload.objects,
            nodefacts=payload.nodefacts,
            snapshot=_snapshot(written.meta, payload) if keep else None,
        )


@dataclass(frozen=True)
class CacheView:
    """`ClusterCache.view()`: what every listed resource held at one instant, as references."""

    objects: Sequence[Mapping[str, Any]]  # every resource's objects except the agent CRs
    nodefacts: Sequence[Mapping[str, Any]]  # the NodeFacts objects, parsed only while streaming
    counts: Mapping[str, int]  # objects per listed resource (agent CRs included)
    warnings: tuple[str, ...]  # discovery, sync and reduction warnings
    trimmed: bool  # some resource may hold large-cluster objects (`meta.redaction.large_cluster`)
    server_version: str | None


@dataclass(frozen=True)
class WrittenSnapshot:
    """What `ClusterCache.write_snapshot` wrote: the directory, its meta.json and counts, and the
    Snapshot when asked to keep it."""

    path: Path
    meta: dict[str, Any]
    objects: int
    nodefacts: int
    snapshot: Snapshot | None = None

    @property
    def id(self) -> str:
        return str(self.meta["id"])


def _cr_node(cr: Mapping[str, Any]) -> str | None:
    metadata = cr.get("metadata")
    name = metadata.get("name") if isinstance(metadata, Mapping) else None
    return name if isinstance(name, str) and name else None


def _nodefacts_order(view: CacheView, warnings: list[str]) -> NodeFactsOrder:
    """NodeFacts objects in file order; one that is not a valid record is left out with a warning."""

    def parse(cr: Mapping[str, Any]) -> NodeFacts | None:
        try:
            return nodefacts_from_cr(cr)
        except SnapshotError as exc:
            metadata = cr.get("metadata")
            node = metadata.get("name") if isinstance(metadata, Mapping) else "?"
            warnings.append(f"nodefacts: {node}: skipped ({exc.__class__.__name__})")
            return None

    return NodeFactsOrder(view.nodefacts, node=_cr_node, parse=parse)


def _meta_document(
    view: CacheView,
    payload: StreamedPayload,
    warnings: Iterable[str],
    collected_at: str,
    context: str | None,
    excluded_resources: Iterable[str],
) -> dict[str, Any]:
    """meta.json of a cache snapshot (`writer.write_snapshot`'s fields, with the cache's discovery
    counts, `excluded_resources` and redaction record)."""
    return {
        "format": FORMAT,
        "id": payload.id,
        "source": "informer",
        "collected_at": collected_at,
        "server_version": view.server_version,
        "node_versions": payload.node_versions,
        "context_sha256_12": context_sha256_12(context) if context else None,
        "resource_counts": dict(sorted(view.counts.items())),
        "excluded_resources": meta_excluded_resources(excluded_resources),
        "redaction": (
            {**REDACTION_RECORD, LARGE_CLUSTER_REDACTION_KEY: True}
            if view.trimmed
            else dict(REDACTION_RECORD)
        ),
        "warnings": sorted({*warnings, *payload.warnings}),
    }


def _snapshot(doc: Mapping[str, Any], payload: StreamedPayload) -> Snapshot:
    meta = SnapshotMeta(
        format=doc["format"],
        id=doc["id"],
        source=doc["source"],
        collected_at=doc["collected_at"],
        server_version=doc["server_version"],
        node_versions=dict(doc["node_versions"]),
        context_sha256_12=doc["context_sha256_12"],
        resource_counts=dict(doc["resource_counts"]),
        excluded_resources=tuple(doc["excluded_resources"]),
        redaction=dict(doc["redaction"]),
        warnings=tuple(doc["warnings"]),
    )
    return Snapshot(
        meta=meta,
        objects=tuple(payload.kept_objects),
        nodefacts=tuple(payload.kept_nodefacts),
        form="directory",
    )


def meta_excluded_resources(extra: Iterable[str]) -> list[str]:
    """data-formats §1 `excluded_resources`, plus anything else `core.watch.excludeResources` names."""
    base = excluded_resources_for_meta()
    return base + sorted({e.strip().lower() for e in extra} - set(base))

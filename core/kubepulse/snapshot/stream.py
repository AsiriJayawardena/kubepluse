"""Snapshot v1 files written one line at a time (docs/specs/data-formats.md §1).

`writer.build_payload` holds every reduced object, its canonical text, the joined text and the bytes
at once. A producer that already holds its objects (core's cluster cache, whose objects are
read-only) streams them instead, and gets the same bytes and id with a transient heap of one object
plus the order:

- `ObjectOrder` keeps one reference and its sort key (group, kind, namespace, name) per object,
  sorted, and counts what reduction drops as `reduce_objects` counts it. Nothing is copied.
- `stream_payload` then reduces one object at a time (`reduce_object` again: the writer's defence in
  depth, so a producer bug cannot leak), serializes it, feeds the line to the sha256 the id is cut
  from and to the file, and lets it go. Objects with the same key (one object served by two
  resources) are reduced together and the smallest canonical text is kept, with `build_payload`'s
  warning. `keep` holds the reduced copies, for a caller that reads the snapshot afterwards.
- `NodeFactsOrder` does the same for NodeFacts records, ordered by node.
- `write_directory` writes into a hidden temporary directory beside the target and moves it into
  place once complete (meta.json last), so a failed write leaves nothing visible and the snapshot
  that was there before stays as it was.

Standard library only, like `writer`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path
from typing import IO, Any

from kubepulse.snapshot.formats import (
    META_FILE,
    NODEFACTS_FILE,
    NODEFACTS_SOURCES,
    OBJECTS_FILE,
    SnapshotError,
    canonical_json,
    key_parts,
    object_key,
)
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reduce import drop_label, flatten, reduce_object
from kubepulse.snapshot.writer import node_versions_from

SortKey = tuple[str, str, str, str]
LineSink = Callable[[bytes], Any]
PARTIAL_PREFIX = ".partial-"  # temporary directories of writes in progress (or of a crashed writer)
WRITE_BUFFER = 1 << 20  # bytes buffered per file before a write reaches the OS
_FIRST = itemgetter(0)


def _runs(entries: list[tuple[Any, Any]]) -> Iterator[tuple[Any, list[tuple[Any, Any]]]]:
    """(key, entries) for each run of equal keys in a sorted list (a run is almost always one)."""
    i, n = 0, len(entries)
    while i < n:
        key = entries[i][0]
        j = i + 1
        while j < n and entries[j][0] == key:
            j += 1
        yield key, entries[i:j]
        i = j


def _reduced(obj: Any, key: SortKey) -> dict[str, Any]:
    reduced = reduce_object(obj)
    # Reduction never drops a kept object nor touches apiVersion, kind, namespace or name; the order
    # was taken from the input, so say so loudly if that ever stops being true.
    if reduced is None or key_parts(reduced) != key:  # pragma: no cover - see above
        raise SnapshotError("reduction changed an object's key while streaming")
    return reduced


class ObjectOrder:
    """The objects of one snapshot in `objects.jsonl` order, as references (module docstring)."""

    def __init__(self, objects: Iterable[Any]) -> None:
        entries: list[tuple[SortKey, Any]] = []
        dropped: dict[str, int] = {}
        groups: dict[str, str] = {}  # one string per API group, not one per object
        for obj in flatten(objects):
            label = drop_label(obj)
            if label is not None:
                dropped[label] = dropped.get(label, 0) + 1
                continue
            group, kind, namespace, name = key_parts(obj)
            entries.append(((groups.setdefault(group, group), kind, namespace, name), obj))
        entries.sort(key=_FIRST)  # stable: equal keys keep their input order, as in build_payload
        self.entries = entries
        self.dropped = dropped

    def __len__(self) -> int:
        return len(self.entries)

    def warnings(self) -> list[str]:
        """`ReductionResult.warnings` for what was dropped."""
        return [
            f"dropped {count} {what} object(s) during reduction"
            for what, count in sorted(self.dropped.items())
        ]

    def reduced(self, warnings: list[str]) -> Iterator[tuple[dict[str, Any], str]]:
        """(reduced object, canonical text) in file order, one object at a time. Duplicate keys keep
        the smallest text, and each copy left out appends `build_payload`'s warning."""
        for key, run in _runs(self.entries):
            if len(run) == 1:
                obj = _reduced(run[0][1], key)
                yield obj, canonical_json(obj)
                continue
            texts = sorted(((canonical_json(o), o) for o in (_reduced(e[1], key) for e in run)), key=_FIRST)
            warnings.extend(f"duplicate object key {object_key(o)}: kept one copy" for _, o in texts[1:])
            yield texts[0][1], texts[0][0]


def _record_node(record: Any) -> str | None:
    if isinstance(record, NodeFacts):
        node: Any = record.node
    elif isinstance(record, Mapping):
        node = record.get("node")
    else:
        return None  # parsed at once: NodeFacts.from_dict raises as build_payload would
    return node if isinstance(node, str) and node else None


def _parse_record(record: Any) -> NodeFacts:
    return record if isinstance(record, NodeFacts) else NodeFacts.from_dict(record)


class NodeFactsOrder:
    """NodeFacts sources in `nodefacts.jsonl` order (by node), parsed and redacted one at a time.

    `node` names a source's node without parsing it (None: the source is parsed now, so that its
    warning, or its own node, is known); `parse` gives the record, or None to leave the source out
    (the caller notes why)."""

    def __init__(
        self,
        sources: Iterable[Any],
        *,
        node: Callable[[Any], str | None],
        parse: Callable[[Any], NodeFacts | None],
    ) -> None:
        self.parse = parse
        entries: list[tuple[str, Any]] = []
        for source in sources:
            name = node(source)
            if name is None:
                record = parse(source)
                if record is None:
                    continue
                name, source = record.node, record
            entries.append((name, source))
        entries.sort(key=_FIRST)
        self.entries = entries

    @classmethod
    def records(cls, records: Iterable[NodeFacts | Mapping[str, Any]]) -> NodeFactsOrder:
        """For §2 records (NodeFacts or their dict form), as `build_payload` takes them."""
        return cls(records, node=_record_node, parse=_parse_record)

    def __len__(self) -> int:
        return len(self.entries)

    def redacted(self, warnings: list[str]) -> Iterator[tuple[NodeFacts, str]]:
        """(redacted record, canonical text) in file order; one record per node, the smallest text."""
        for node, run in _runs(self.entries):
            candidates: list[tuple[str, NodeFacts]] = []
            for _, source in run:
                record = source if isinstance(source, NodeFacts) else self.parse(source)
                if record is None:
                    continue
                if record.node != node:  # pragma: no cover - the node is the record's own
                    raise SnapshotError("a NodeFacts record changed its node while streaming")
                redacted = record.redacted()
                candidates.append((canonical_json(redacted.to_dict()), redacted))
            if not candidates:
                continue
            candidates.sort(key=_FIRST)
            warnings.extend(f"duplicate nodefacts for node {node}: kept one record" for _ in candidates[1:])
            yield candidates[0][1], candidates[0][0]


@dataclass
class StreamedPayload:
    """What `stream_payload` wrote: the id, and what `build_payload` reports besides the bytes."""

    id: str
    objects: int
    nodefacts: int
    warnings: list[str]
    node_versions: dict[str, str]
    kept_objects: list[dict[str, Any]] = field(default_factory=list)  # with `keep` only
    kept_nodefacts: list[NodeFacts] = field(default_factory=list)


def stream_payload(
    objects: ObjectOrder,
    nodefacts: NodeFactsOrder | None = None,
    *,
    objects_out: LineSink | None = None,
    nodefacts_out: LineSink | None = None,
    keep: bool = False,
    check_sources: bool = False,
) -> StreamedPayload:
    """Serialize `objects`, then `nodefacts`, line by line into the id's sha256 and the sinks.

    The bytes equal `build_payload`'s `objects_bytes` and `nodefacts_bytes` for the same input.
    `check_sources` raises ValueError for a NodeFacts source outside §2, as `write_snapshot` does."""
    digest = hashlib.sha256()
    warnings = objects.warnings()
    versions: dict[str, str] = {}
    kept_objects: list[dict[str, Any]] = []
    count = 0
    for obj, text in objects.reduced(warnings):
        line = (text + "\n").encode("utf-8")
        digest.update(line)
        if objects_out is not None:
            objects_out(line)
        if obj.get("kind") == "Node":
            versions.update(node_versions_from((obj,)))
        if keep:
            kept_objects.append(obj)
        count += 1
    kept_facts: list[NodeFacts] = []
    facts = 0
    for record, text in nodefacts.redacted(warnings) if nodefacts is not None else ():
        if check_sources and record.source not in NODEFACTS_SOURCES:
            raise ValueError(f"unknown nodefacts source {record.source!r} for node {record.node}")
        line = (text + "\n").encode("utf-8")
        digest.update(line)
        if nodefacts_out is not None:
            nodefacts_out(line)
        if keep:
            kept_facts.append(record)
        facts += 1
    return StreamedPayload(
        id=digest.hexdigest()[:16],
        objects=count,
        nodefacts=facts,
        warnings=warnings,
        node_versions=dict(sorted(versions.items())),
        kept_objects=kept_objects,
        kept_nodefacts=kept_facts,
    )


# ---------------------------------------------------------------- directories


class _LazyFile:
    """A file created at its first line: `nodefacts.jsonl` exists only when there are records."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle: IO[bytes] | None = None

    def write(self, data: bytes) -> None:
        if self.handle is None:
            self.handle = self.path.open("wb", buffering=WRITE_BUFFER)
        self.handle.write(data)

    def finish(self) -> None:
        if self.handle is not None:
            _sync(self.handle)

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()


def _sync(handle: IO[bytes]) -> None:
    handle.flush()
    os.fsync(handle.fileno())


def _meta_text(meta: Mapping[str, Any]) -> bytes:
    """meta.json exactly as `writer.write_snapshot` writes it."""
    return (json.dumps(meta, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _declared_id(directory: Path) -> str | None:
    try:
        meta = json.loads((directory / META_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    found = meta.get("id") if isinstance(meta, dict) else None
    return found if isinstance(found, str) else None


def _replace_files(tmp: Path, target: Path, snapshot_id: str) -> None:
    """Move the files of a complete snapshot from `tmp` into the existing directory `target`.

    The same id again (identical objects and nodefacts) swaps each file in place, meta.json last,
    so the directory is complete at every moment. Anything else first removes the old meta.json, so
    the directory reads as incomplete until the new one is in (`write_snapshot`'s rule). Files that
    are not part of a cache snapshot (`helm-releases.jsonl`) are left alone, as `write_snapshot`
    leaves them."""
    if _declared_id(target) != snapshot_id:
        (target / META_FILE).unlink(missing_ok=True)
    (tmp / OBJECTS_FILE).replace(target / OBJECTS_FILE)
    if (tmp / NODEFACTS_FILE).exists():
        (tmp / NODEFACTS_FILE).replace(target / NODEFACTS_FILE)
    else:
        (target / NODEFACTS_FILE).unlink(missing_ok=True)
    (tmp / META_FILE).replace(target / META_FILE)


def _publish(tmp: Path, target: Path, snapshot_id: str) -> None:
    """Move a complete snapshot from `tmp` to `target`: one directory rename when `target` is new."""
    if not target.exists():
        try:
            tmp.replace(target)
            return
        except OSError:
            if not target.is_dir():  # not a writer that got there first: a real failure
                raise
    _replace_files(tmp, target, snapshot_id)
    shutil.rmtree(tmp, ignore_errors=True)


@dataclass(frozen=True)
class WrittenDirectory:
    path: Path
    meta: dict[str, Any]
    payload: StreamedPayload


def write_directory(
    parent: str | os.PathLike[str],
    objects: ObjectOrder,
    nodefacts: NodeFactsOrder | None,
    *,
    meta: Callable[[StreamedPayload], Mapping[str, Any]],
    name: str | None = None,
    keep: bool = False,
) -> WrittenDirectory:
    """Stream a snapshot into `parent/<name>` (default: its id) and return what was written.

    `meta` builds meta.json from the streamed payload (its `id` must be the payload's). The files
    go to a hidden temporary directory under `parent` first and are fsynced, then moved into place
    (`_publish`). On any failure the temporary directory is removed and the target is untouched."""
    root = Path(parent)
    root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=PARTIAL_PREFIX, dir=root))
    try:
        facts = _LazyFile(tmp / NODEFACTS_FILE)
        try:
            with (tmp / OBJECTS_FILE).open("wb", buffering=WRITE_BUFFER) as handle:
                payload = stream_payload(
                    objects,
                    nodefacts,
                    objects_out=handle.write,
                    nodefacts_out=facts.write,
                    keep=keep,
                    check_sources=True,
                )
                _sync(handle)
            facts.finish()
        finally:
            facts.close()
        doc = dict(meta(payload))
        if doc.get("id") != payload.id:
            raise SnapshotError("meta.json must carry the streamed snapshot id")
        with (tmp / META_FILE).open("wb") as handle:
            handle.write(_meta_text(doc))
            _sync(handle)
        target = root / (name or payload.id)
        _publish(tmp, target, payload.id)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return WrittenDirectory(target, doc, payload)


def remove_partials(parent: str | os.PathLike[str], *, older_than: float, now: float | None = None) -> int:
    """Remove the temporary directories that writers stopped in the middle (a crash, a kill) left in
    `parent`, when older than `older_than` seconds. Returns how many were removed."""
    root = Path(parent)
    if not root.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - older_than
    removed = 0
    for path in root.iterdir():
        if not path.name.startswith(PARTIAL_PREFIX) or not path.is_dir():
            continue
        try:
            if path.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed += 1
    return removed

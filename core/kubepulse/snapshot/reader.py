"""Snapshot reader: directory form (meta.json + JSON lines) and fixture form (YAML).

Both load into `kubepulse.snapshot.model.Snapshot`.

- Directory form: the format must be `kubepulse-snapshot/v1` (unknown majors are rejected), the `id`
  must equal the hash of the raw `objects.jsonl` and `nodefacts.jsonl` bytes, and objects must be
  sorted by (group, kind, namespace, name) without duplicate keys. The reader never rewrites
  content: it checks what the producer wrote.
- Fixture form (`meta.yaml`, `objects.yaml`, `nodefacts.yaml`): objects go through the same
  reduction rules as real snapshots, then are sorted; the id is computed from their canonical JSON
  lines, so a fixture has a stable id too. YAML timestamps stay strings. Versions must be quoted
  strings, because YAML reads `1.10` as the float 1.1.

Only the fixture branch needs PyYAML, and it imports it lazily, so the directory branch stays
standard-library only.
"""

from __future__ import annotations

import functools
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kubepulse.snapshot.formats import (
    FIXTURE_META_FILE,
    FIXTURE_NODEFACTS_FILE,
    FIXTURE_OBJECTS_FILE,
    FORMAT,
    FORMAT_MAJOR,
    FORMAT_NAME,
    META_FILE,
    NODEFACTS_FILE,
    OBJECTS_FILE,
    SNAPSHOT_ID_RE,
    SnapshotFormatError,
    SnapshotIntegrityError,
    check_format,
    minor_of,
    object_key,
    object_sort_key,
    snapshot_id,
)
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.writer import build_payload


def load_snapshot(path: str | os.PathLike[str]) -> Snapshot:
    """Load a snapshot directory or a fixture directory. Raises a SnapshotError subclass on bad input."""
    root = Path(path)
    if not root.is_dir():
        raise SnapshotFormatError(f"{root}: not a directory")
    if (root / META_FILE).is_file():
        return load_directory(root)
    if (root / FIXTURE_META_FILE).is_file():
        return load_fixture(root)
    raise SnapshotFormatError(
        f"{root}: neither {META_FILE} (snapshot) nor {FIXTURE_META_FILE} (fixture) found"
    )


# ---------------------------------------------------------------- directory form


def _str_or_none(meta: Mapping[str, Any], key: str) -> str | None:
    value = meta.get(key)
    if value is None or isinstance(value, str):
        return value
    raise SnapshotFormatError(f"meta.{key}: expected a string or null")


def _str_map(meta: Mapping[str, Any], key: str) -> dict[str, str]:
    value = meta.get(key) or {}
    if isinstance(value, Mapping) and all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        return dict(value)
    raise SnapshotFormatError(f"meta.{key}: expected an object of strings")


def _int_map(meta: Mapping[str, Any], key: str) -> dict[str, int]:
    value = meta.get(key) or {}
    if isinstance(value, Mapping) and all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in value.items()
    ):
        return dict(value)
    raise SnapshotFormatError(f"meta.{key}: expected an object of integers")


def _str_list(meta: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = meta.get(key) or []
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise SnapshotFormatError(f"meta.{key}: expected a list of strings")


def _parse_lines(data: bytes, filename: str) -> list[dict[str, Any]]:
    if not data:
        return []
    if not data.endswith(b"\n"):
        raise SnapshotFormatError(f"{filename}: last line is not terminated by a newline")
    records: list[dict[str, Any]] = []
    for number, line in enumerate(data[:-1].split(b"\n"), start=1):
        if not line.strip():
            raise SnapshotFormatError(f"{filename}:{number}: empty line")
        try:
            record = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SnapshotFormatError(
                f"{filename}:{number}: invalid JSON ({exc.__class__.__name__})"
            ) from exc
        if not isinstance(record, dict):
            raise SnapshotFormatError(f"{filename}:{number}: not a JSON object")
        records.append(record)
    return records


def _check_order(objects: list[dict[str, Any]], filename: str) -> None:
    previous: tuple[str, str, str, str] | None = None
    for number, obj in enumerate(objects, start=1):
        try:
            current = object_sort_key(obj)
        except SnapshotFormatError as exc:
            raise SnapshotFormatError(f"{filename}:{number}: {exc}") from exc
        if previous is not None and current <= previous:
            what = "duplicate key" if current == previous else "objects out of order at"
            raise SnapshotFormatError(f"{filename}:{number}: {what} {object_key(obj)}")
        previous = current


def load_directory(root: Path) -> Snapshot:
    """Load and verify a `kubepulse-snapshot/v1` directory."""
    try:
        meta_raw = json.loads((root / META_FILE).read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotFormatError(f"{META_FILE}: invalid JSON ({exc.__class__.__name__})") from exc
    if not isinstance(meta_raw, dict):
        raise SnapshotFormatError(f"{META_FILE}: not a JSON object")
    fmt = check_format(meta_raw.get("format"), FORMAT_NAME, FORMAT_MAJOR)

    declared_id = meta_raw.get("id")
    if not isinstance(declared_id, str) or not SNAPSHOT_ID_RE.match(declared_id):
        raise SnapshotFormatError(f"{META_FILE}: id must be 16 lowercase hex characters")
    objects_path = root / OBJECTS_FILE
    if not objects_path.is_file():
        raise SnapshotFormatError(f"{root}: {OBJECTS_FILE} is missing")
    objects_bytes = objects_path.read_bytes()
    nodefacts_path = root / NODEFACTS_FILE
    nodefacts_bytes = nodefacts_path.read_bytes() if nodefacts_path.is_file() else b""
    actual_id = snapshot_id(objects_bytes, nodefacts_bytes)
    if actual_id != declared_id:
        raise SnapshotIntegrityError(
            f"snapshot id mismatch: meta.json says {declared_id}, content hashes to {actual_id}"
        )

    objects = _parse_lines(objects_bytes, OBJECTS_FILE)
    _check_order(objects, OBJECTS_FILE)
    nodefacts = tuple(NodeFacts.from_dict(r) for r in _parse_lines(nodefacts_bytes, NODEFACTS_FILE))

    source = meta_raw.get("source")
    if not isinstance(source, str) or not source:
        raise SnapshotFormatError(f"{META_FILE}: source must be a non-empty string")
    redaction = meta_raw.get("redaction") or {}
    if not isinstance(redaction, Mapping):
        raise SnapshotFormatError(f"{META_FILE}: redaction must be an object")
    meta = SnapshotMeta(
        format=fmt,
        id=declared_id,
        source=source,
        collected_at=_str_or_none(meta_raw, "collected_at"),
        server_version=_str_or_none(meta_raw, "server_version"),
        node_versions=_str_map(meta_raw, "node_versions"),
        context_sha256_12=_str_or_none(meta_raw, "context_sha256_12"),
        resource_counts=_int_map(meta_raw, "resource_counts"),
        excluded_resources=_str_list(meta_raw, "excluded_resources"),
        redaction=dict(redaction),
        warnings=_str_list(meta_raw, "warnings"),
        description=_str_or_none(meta_raw, "description"),
        current_version=_str_or_none(meta_raw, "current_version"),
        target_version=_str_or_none(meta_raw, "target_version"),
    )
    return Snapshot(meta=meta, objects=tuple(objects), nodefacts=nodefacts, form="directory", path=root)


# ---------------------------------------------------------------- fixture form

_FIXTURE_META_KEYS = frozenset(
    {"format", "description", "current_version", "target_version", "server_version", "node_versions"}
)


@functools.cache
def _yaml_loader() -> Any:
    """A SafeLoader that keeps timestamps as strings (Kubernetes objects carry RFC 3339 strings)."""
    import yaml  # lazy: the directory branch stays standard-library only

    base: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

    class _Loader(base):  # type: ignore[misc]
        pass

    _Loader.yaml_implicit_resolvers = {
        first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in base.yaml_implicit_resolvers.items()
    }
    return _Loader


def _load_yaml_documents(path: Path) -> list[Any]:
    import yaml  # lazy, see above

    try:
        with path.open(encoding="utf-8") as stream:
            # The loader is a SafeLoader subclass (see _yaml_loader).
            documents = yaml.load_all(stream, Loader=_yaml_loader())
            return [doc for doc in documents if doc is not None]
    except yaml.YAMLError as exc:
        raise SnapshotFormatError(f"{path.name}: invalid YAML ({exc.__class__.__name__})") from exc


def _version_field(meta: Mapping[str, Any], key: str, *, required: bool) -> str | None:
    value = meta.get(key)
    if value is None:
        if required:
            raise SnapshotFormatError(f"{FIXTURE_META_FILE}: {key} is required")
        return None
    if not isinstance(value, str):
        raise SnapshotFormatError(
            f'{FIXTURE_META_FILE}: {key} must be a quoted string like "1.23" (YAML reads 1.10 as 1.1)'
        )
    if key != "server_version" and minor_of(value) is None:
        raise SnapshotFormatError(f"{FIXTURE_META_FILE}: {key} {value!r} is not a Kubernetes version")
    return value


def load_fixture(root: Path) -> Snapshot:
    """Load a KB fixture directory (data-formats §1, "Fixture form")."""
    documents = _load_yaml_documents(root / FIXTURE_META_FILE)
    if len(documents) != 1 or not isinstance(documents[0], Mapping):
        raise SnapshotFormatError(f"{FIXTURE_META_FILE}: expected one mapping")
    meta_raw: Mapping[str, Any] = documents[0]
    unknown = sorted(set(map(str, meta_raw)) - _FIXTURE_META_KEYS)
    if unknown:
        raise SnapshotFormatError(f"{FIXTURE_META_FILE}: unknown keys {unknown}")
    if "format" in meta_raw:
        check_format(meta_raw["format"], FORMAT_NAME, FORMAT_MAJOR)
    description = meta_raw.get("description")
    if description is not None and not isinstance(description, str):
        raise SnapshotFormatError(f"{FIXTURE_META_FILE}: description must be a string")

    objects_path = root / FIXTURE_OBJECTS_FILE
    raw_objects = _load_yaml_documents(objects_path) if objects_path.is_file() else []
    for number, obj in enumerate(raw_objects, start=1):
        if not isinstance(obj, Mapping):
            raise SnapshotFormatError(f"{FIXTURE_OBJECTS_FILE}: document {number} is not a mapping")

    nodefacts_path = root / FIXTURE_NODEFACTS_FILE
    raw_facts: list[Any] = []
    if nodefacts_path.is_file():
        documents = _load_yaml_documents(nodefacts_path)
        if len(documents) > 1 or (documents and not isinstance(documents[0], list)):
            raise SnapshotFormatError(f"{FIXTURE_NODEFACTS_FILE}: expected one list of NodeFacts records")
        raw_facts = documents[0] if documents else []
    facts = [NodeFacts.from_dict(record, default_source="fixture") for record in raw_facts]

    payload = build_payload(raw_objects, facts)
    duplicates = [w for w in payload.warnings if w.startswith("duplicate")]
    if duplicates:
        raise SnapshotFormatError(f"{root.name}: {duplicates[0]}")

    node_versions = meta_raw.get("node_versions") or {}
    if not isinstance(node_versions, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in node_versions.items()
    ):
        raise SnapshotFormatError(f"{FIXTURE_META_FILE}: node_versions must map node names to strings")

    meta = SnapshotMeta(
        format=FORMAT,
        id=payload.id,
        source="fixture",
        server_version=_version_field(meta_raw, "server_version", required=False),
        node_versions=dict(sorted(node_versions.items())),
        warnings=tuple(sorted(payload.warnings)),
        description=description,
        current_version=_version_field(meta_raw, "current_version", required=True),
        target_version=_version_field(meta_raw, "target_version", required=False),
    )
    return Snapshot(
        meta=meta,
        objects=tuple(payload.objects),
        nodefacts=tuple(payload.nodefacts),
        form="fixture",
        path=root,
    )

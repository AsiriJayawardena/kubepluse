"""Every KB fixture, listed into core's cache, snapshots to the bytes `snapshot.writer` gives.

The cache streams its snapshots (`ClusterCache.write_snapshot`, `snapshot/stream.py`). For each
fixture's objects and NodeFacts, with large-cluster mode off and on, the streamed `objects.jsonl`,
`nodefacts.jsonl` and id equal `build_payload` over the same cached objects (what the cache wrote
before it streamed), and `build_snapshot` gives the same objects and records. meta.json against the
previous implementation is checked in `tests/service/test_service_snapshot_stream.py`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest

from kubepulse.service.cache import ClusterCache
from kubepulse.service.crds import NODE_FACTS, nodefacts_from_cr
from kubepulse.service.discovery import ApiResource
from kubepulse.snapshot.formats import NODEFACTS_FILE, OBJECTS_FILE
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.writer import build_payload

from conftest import REPO_ROOT

FIXTURES = REPO_ROOT / "kb" / "fixtures"


def fixture_dirs() -> list[Path]:
    return sorted(p.parent for p in FIXTURES.glob("*/*/expect.yaml"))


def nodefacts_object(record: NodeFacts) -> dict[str, Any]:
    status = {k: v for k, v in record.to_dict().items() if k not in ("node", "format")}
    return {
        "apiVersion": NODE_FACTS.api_version,
        "kind": "NodeFacts",
        "metadata": {"name": record.node},
        "status": status,
    }


def cache_of(
    objects: Iterable[Mapping[str, Any]], records: Iterable[NodeFacts], *, large: bool
) -> ClusterCache:
    cache = ClusterCache(large=lambda: large)
    resources: dict[tuple[str, str], tuple[ApiResource, list[Mapping[str, Any]]]] = {}
    for obj in objects:
        group, _, version = str(obj["apiVersion"]).rpartition("/")
        kind = str(obj["kind"])
        # One resource per version, so an object served at two versions is a duplicate key.
        plural = f"{kind.lower()}s-{version}"
        namespaced = bool((obj.get("metadata") or {}).get("namespace"))
        resource = ApiResource(group, version, plural, kind, namespaced)
        resources.setdefault((resource.name, str(obj["apiVersion"])), (resource, []))[1].append(obj)
    for resource, items in resources.values():
        cache.register(resource)
        cache.replace(resource.name, items)
    cache.register(NODE_FACTS)
    cache.replace(NODE_FACTS.name, [nodefacts_object(r) for r in records])
    cache.discovered = True
    return cache


@pytest.mark.parametrize("large", [False, True], ids=["off", "on"])
def test_every_kb_fixture_streams_the_writers_bytes(large: bool, tmp_path: Path) -> None:
    dirs = fixture_dirs()
    assert len(dirs) >= 300
    with_nodefacts = 0
    for number, directory in enumerate(dirs):
        snapshot = load_snapshot(directory)
        cache = cache_of(snapshot.objects, snapshot.nodefacts, large=large)
        view = cache.view()
        reference = build_payload(list(view.objects), [nodefacts_from_cr(cr) for cr in view.nodefacts])
        written = cache.write_snapshot(tmp_path, name=str(number))
        where = directory.relative_to(FIXTURES).as_posix()
        assert written.id == reference.id, where
        assert (written.path / OBJECTS_FILE).read_bytes() == reference.objects_bytes, where
        facts_file = written.path / NODEFACTS_FILE
        assert (facts_file.read_bytes() if facts_file.exists() else b"") == reference.nodefacts_bytes, where
        built = cache.build_snapshot()
        assert list(built.objects) == reference.objects, where
        assert list(built.nodefacts) == reference.nodefacts, where
        with_nodefacts += bool(reference.nodefacts)
    assert with_nodefacts > 20

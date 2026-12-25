"""Streamed cache snapshots (`ClusterCache.view`, `write_snapshot`, `build_snapshot`; `Snapshotter`).

- **Byte-identical:** `objects.jsonl`, `nodefacts.jsonl`, `meta.json` and the id equal the previous
  implementation's (kept below as `reference_*`: collect, `build_payload`, `write_snapshot`, then
  meta.json rewritten), on the golden data and on seeded synthetic clusters, with large-cluster
  mode off and on; `build_snapshot` and a kept `write_snapshot` give the reference Snapshot.
- **Consistency:** the cut is taken in one lock hold; an informer update or delete during a write
  gives the object as of the cut (never a mix), the hash in meta.json matches the files, and the
  next snapshot sees the change. Under concurrent updates and compaction no object is ever torn.
- **Immutability:** the cache never changes an object it has stored (updates, relists, compaction,
  mode switches and snapshots all leave a held reference as it was).
- **Failures:** an exception mid-write leaves no partial snapshot and the previous one intact.
- **Memory** (`slow`): a write's transient heap is the sort keys plus one object, not the texts.
"""

from __future__ import annotations

import copy
import gc
import hashlib
import json
import os
import random
import threading
import tracemalloc
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from kubepulse.service.cache import (
    AGENT_CRS,
    LARGE_CLUSTER_REDACTION_KEY,
    NODES_NOT_COLLECTED,
    ClusterCache,
    meta_excluded_resources,
)
from kubepulse.service.crds import NODE_FACTS, NODE_REPORTS, nodefacts_from_cr
from kubepulse.service.discovery import ApiResource
from kubepulse.service.scale import RESOURCES, fill_cache
from kubepulse.service.snapshots import Snapshotter
from kubepulse.snapshot import stream
from kubepulse.snapshot.formats import (
    FORMAT,
    META_FILE,
    NODEFACTS_FILE,
    OBJECTS_FILE,
    REDACTION_RECORD,
    SnapshotError,
    canonical_json,
    context_sha256_12,
    object_key,
    utc_now,
)
from kubepulse.snapshot.model import Snapshot, SnapshotMeta
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.stream import PARTIAL_PREFIX
from kubepulse.snapshot.synthetic import ClusterShape, pod
from kubepulse.snapshot.writer import build_payload, node_versions_from, write_snapshot
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import DATA_DIR, S1_POSITIVE, sample_raw_objects

CONTEXT = "kind-kubepulse-default"
STAMP = "2026-12-24T00:00:00Z"
EXCLUDED = ("secrets", "widgets.example.dev")

# ---------------------------------------------------------------- the previous implementation


def reference_collect(
    cache: ClusterCache,
) -> tuple[list[dict[str, Any]], dict[str, int], list[str], list[NodeFacts]]:
    """`ClusterCache._collect` as it was before streaming (verbatim)."""
    objects: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    warnings: list[str] = list(cache.discovery_warnings)
    nodefacts: list[NodeFacts] = []
    with cache._lock:
        for name, state in sorted(cache._states.items()):
            if state.failure is not None and not state.listed:
                warnings.append(f"{name}: {state.failure}")
                continue
            if not state.listed:
                warnings.append(f"{name}: not synced")
                continue
            values = list(state.objects.values())
            counts[name] = len(values)
            if name not in AGENT_CRS:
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


def reference_build(
    cache: ClusterCache, *, context: str | None, collected_at: str | None, excluded: Iterable[str]
) -> Snapshot:
    """`ClusterCache.build_snapshot` as it was before streaming (verbatim)."""
    objects, counts, warnings, nodefacts = reference_collect(cache)
    payload = build_payload(objects, nodefacts)
    meta = SnapshotMeta(
        format=FORMAT,
        id=payload.id,
        source="informer",
        collected_at=collected_at or utc_now(),
        server_version=cache.server_version,
        node_versions=node_versions_from(payload.objects),
        context_sha256_12=context_sha256_12(context) if context else None,
        resource_counts=dict(sorted(counts.items())),
        excluded_resources=tuple(meta_excluded_resources(excluded)),
        redaction=(
            {**REDACTION_RECORD, LARGE_CLUSTER_REDACTION_KEY: True}
            if cache.trimmed
            else dict(REDACTION_RECORD)
        ),
        warnings=tuple(sorted({*warnings, *payload.warnings})),
    )
    return Snapshot(
        meta=meta, objects=tuple(payload.objects), nodefacts=tuple(payload.nodefacts), form="directory"
    )


def reference_write(snapshot: Snapshot, out_dir: Path, *, context: str | None) -> dict[str, Any]:
    """`write_cache_snapshot` as it was before streaming (verbatim)."""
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
    assert written["id"] == snapshot.id
    rewrite = False
    if list(meta.excluded_resources) != written["excluded_resources"]:
        written["excluded_resources"] = list(meta.excluded_resources)
        rewrite = True
    if dict(meta.redaction) != written.get("redaction"):
        written["redaction"] = dict(meta.redaction)
        rewrite = True
    if rewrite:
        text = json.dumps(written, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        (out_dir / META_FILE).write_bytes(text.encode("utf-8"))
    return written


def files(path: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(path.iterdir())}


# ---------------------------------------------------------------- caches


def nodefacts_cr(
    name: str, *, flag: str = "t0k3n", status: bool = True, flag_files: bool = False
) -> dict[str, Any]:
    cr: dict[str, Any] = {
        "apiVersion": NODE_FACTS.api_version,
        "kind": "NodeFacts",
        "metadata": {"name": name},
    }
    if status:
        cr["status"] = {
            "source": "agent",
            "collected_at": "2026-12-24T00:00:00Z",
            "kernel": "6.8.0",
            "kubelet": {"version": "v1.33.5", "config": None, "flags": [f"--token-file={flag}", "--v=2"]},
            "static_pods": [{"component": "kube-apiserver", "image": "k8s/apiserver:v1.33.5", "flags": None}],
        }
        if flag_files:  # data-formats §2: where each kubelet flag comes from
            cr["status"]["kubelet"]["flag_files"] = [
                {
                    "file": "/var/lib/kubelet/kubeadm-flags.env",
                    "var": "KUBELET_KUBEADM_ARGS",
                    "flags": [f"--token-file={flag}"],
                },
                {"file": "/etc/default/kubelet", "var": "KUBELET_EXTRA_ARGS", "flags": ["--v=2"]},
            ]
    return cr


def resource_of(obj: Mapping[str, Any], taken: dict[str, str]) -> ApiResource:
    """A resource serving `obj`; a second version of a kind gets its own resource (a duplicate key)."""
    api_version = str(obj["apiVersion"])
    group, _, version = api_version.rpartition("/")
    plural = f"{str(obj['kind']).lower()}s"
    name = f"{plural}.{group}" if group else plural
    if taken.setdefault(name, api_version) != api_version:
        plural = f"{plural}-{version}"
    return ApiResource(
        group, version, plural, str(obj["kind"]), bool((obj.get("metadata") or {}).get("namespace"))
    )


def cache_of(
    objects: Iterable[Any], *, large: bool, nodefacts: Iterable[dict[str, Any]] = ()
) -> ClusterCache:
    """A synced cache that listed `objects` (raw; never-collected kinds have no resource), plus a
    forbidden resource, one still listing, discovery warnings and NodeFacts objects."""
    cache = ClusterCache(large=lambda: large)
    by_resource: dict[str, tuple[ApiResource, list[Any]]] = {}
    taken: dict[str, str] = {}
    for obj in objects:
        if not isinstance(obj, Mapping) or not obj.get("kind") or not obj.get("apiVersion"):
            continue
        if obj["kind"] in ("Secret", "Event", "Lease", "Endpoints", "EndpointSlice", "List") or str(
            obj["kind"]
        ).endswith("List"):
            continue
        resource = resource_of(obj, taken)
        by_resource.setdefault(resource.name, (resource, []))[1].append(obj)
    for resource, items in by_resource.values():
        cache.register(resource)
        cache.replace(resource.name, items)
    for resource in (NODE_FACTS, NODE_REPORTS):
        cache.register(resource)
    cache.replace(NODE_FACTS.name, list(nodefacts))
    cache.replace(
        NODE_REPORTS.name,
        [{"apiVersion": NODE_REPORTS.api_version, "kind": "NodeReport", "metadata": {"name": "w"}}],
    )
    forbidden = ApiResource("example.dev", "v1", "widgets", "Widget", True)
    pending = ApiResource("example.dev", "v1", "gadgets", "Gadget", True)
    cache.register(forbidden)
    cache.mark_failed(forbidden.name, "forbidden")
    cache.register(pending)
    cache.server_version = "v1.33.5"
    cache.discovery_warnings = ["api-resources: partial discovery (some API groups were unavailable)"]
    cache.discovered = True
    return cache


def golden_jsonl() -> list[dict[str, Any]]:
    lines = (DATA_DIR / "golden" / "sample-objects.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def kubectl_recorded() -> list[Any]:
    recorded = json.loads((DATA_DIR / "testbed" / "kubectl.json").read_text(encoding="utf-8"))
    return [item for listed in recorded["get"].values() for item in listed.get("items", [])]


def s1_fixture() -> list[Any]:
    return list(load_snapshot(S1_POSITIVE).objects)


def duplicates() -> list[Any]:
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "a"},
    }
    return [
        {**deployment, "spec": {"replicas": 3}},
        {**deployment, "apiVersion": "apps/v1beta2", "spec": {"replicas": 1}},  # same key, its own resource
    ]


GOLDEN = {
    "sample-raw": lambda: [*sample_raw_objects(), *duplicates()],
    "golden-jsonl": golden_jsonl,
    "kubectl-recorded": kubectl_recorded,
    "s1-fixture": s1_fixture,
}
NODEFACTS = [
    nodefacts_cr("w-2"),
    nodefacts_cr("w-1"),
    nodefacts_cr("cp-1"),
    nodefacts_cr("w-3", status=False),
    nodefacts_cr("w-4", flag_files=True),
]


def synthetic_cache(seed: int, *, large: bool) -> ClusterCache:
    shape = ClusterShape(nodes=8, pods=120, namespaces=4, pods_per_deployment=6, seed=seed)
    cache = ClusterCache(large=lambda: large)
    fill_cache(cache, shape)
    cache.register(NODE_FACTS)
    cache.replace(NODE_FACTS.name, [nodefacts_cr(f"node-{i:05d}") for i in range(shape.nodes)])
    return cache


def assert_identical(cache: ClusterCache, tmp_path: Path, *, context: str | None = CONTEXT) -> str:
    reference = reference_build(cache, context=context, collected_at=STAMP, excluded=EXCLUDED)
    reference_meta = reference_write(reference, tmp_path / "reference", context=context)
    written = cache.write_snapshot(
        tmp_path, name="streamed", context=context, collected_at=STAMP, excluded_resources=EXCLUDED, keep=True
    )
    assert files(written.path) == files(tmp_path / "reference")
    assert written.id == reference.id
    assert written.meta == reference_meta
    assert written.snapshot == reference
    assert (written.objects, written.nodefacts) == (len(reference.objects), len(reference.nodefacts))
    built = cache.build_snapshot(context=context, collected_at=STAMP, excluded_resources=EXCLUDED)
    assert built == reference
    assert load_snapshot(written.path) == replace(reference, path=written.path)
    return reference.id


# ---------------------------------------------------------------- byte-identical


@pytest.mark.parametrize("large", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_golden_snapshots_are_byte_identical_to_the_previous_writer(
    name: str, large: bool, tmp_path: Path
) -> None:
    cache = cache_of(GOLDEN[name](), large=large, nodefacts=NODEFACTS)
    assert_identical(cache, tmp_path)


@pytest.mark.parametrize("large", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_synthetic_snapshots_are_byte_identical_to_the_previous_writer(
    seed: int, large: bool, tmp_path: Path
) -> None:
    cache = synthetic_cache(seed, large=large)
    assert_identical(cache, tmp_path, context=None if seed else CONTEXT)
    assert ("large_cluster" in load_snapshot(tmp_path / "streamed").meta.redaction) is large


def test_an_empty_cache_is_byte_identical_too(tmp_path: Path) -> None:
    cache = ClusterCache()
    cache.discovered = True
    assert_identical(cache, tmp_path)
    assert NODEFACTS_FILE not in files(tmp_path / "streamed")


def test_the_cut_holds_references_and_parses_nothing_under_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = synthetic_cache(0, large=False)
    under_lock: list[bool] = []
    real = nodefacts_from_cr

    def watching(cr: Mapping[str, Any]) -> NodeFacts:
        under_lock.append(cache._lock._is_owned())  # type: ignore[attr-defined]
        return real(cr)

    monkeypatch.setattr("kubepulse.service.cache.nodefacts_from_cr", watching)
    view = cache.view()
    assert not under_lock  # the view holds the NodeFacts objects; they are parsed while streaming
    cached = {id(o) for name in cache.counts() for o in cache.list_objects(name)}
    assert all(id(o) in cached for o in [*view.objects, *view.nodefacts])  # references, not copies
    assert len(view.objects) + len(view.nodefacts) == sum(cache.counts().values())
    assert view.counts == cache.counts()
    cache.build_snapshot()
    assert under_lock == [False] * len(view.nodefacts)


# ---------------------------------------------------------------- consistency


def pod_version(i: int, version: int) -> dict[str, Any]:
    """Pod i at `version`: three fields that always agree, so a torn object would show."""
    v = str(version)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": f"p{i:04d}", "namespace": "ns", "labels": {"v": v}, "annotations": {"v": v}},
        "spec": {
            "containers": [{"name": "c", "image": f"img:{v}", "env": [{"name": "K", "value": "secret"}]}]
        },
    }


def pods_cache(count: int, *, large: bool = False) -> ClusterCache:
    cache = ClusterCache(large=lambda: large)
    cache.register(RESOURCES["pods"])
    cache.replace("pods", [pod_version(i, 0) for i in range(count)])
    cache.discovered = True
    return cache


def test_an_update_or_delete_during_the_write_gives_the_object_as_of_the_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = pods_cache(50)
    expected = reference_build(cache, context=None, collected_at=STAMP, excluded=())
    real = stream.reduce_object
    calls = {"n": 0}

    def changing(obj: Mapping[str, Any], **kwargs: Any) -> dict[str, Any] | None:
        calls["n"] += 1
        if calls["n"] == 5:  # p0004 is being written; later pods change under the writer
            cache.apply("pods", "MODIFIED", pod_version(30, 1))
            cache.apply("pods", "DELETED", pod_version(40, 0))
            cache.apply("pods", "ADDED", pod_version(99, 1))
            cache.apply("pods", "MODIFIED", pod_version(2, 1))  # one already written
        return real(obj, **kwargs)

    monkeypatch.setattr(stream, "reduce_object", changing)
    written = cache.write_snapshot(tmp_path, name="during", collected_at=STAMP, keep=True)
    monkeypatch.setattr(stream, "reduce_object", real)
    content = files(written.path)
    assert hashlib.sha256(content[OBJECTS_FILE]).hexdigest()[:16] == written.id == expected.id
    assert written.snapshot is not None
    assert written.snapshot.objects == expected.objects  # the cut: neither new versions nor the delete
    assert load_snapshot(written.path).id == written.id  # meta.json's hash matches the file
    after = cache.build_snapshot()
    keys = {object_key(o): o for o in after.objects}
    assert keys["/Pod/ns/p0030"]["metadata"]["labels"]["v"] == "1"
    assert "/Pod/ns/p0040" not in keys
    assert "/Pod/ns/p0099" in keys


@pytest.mark.parametrize("large", [False, True], ids=["off", "on"])
def test_concurrent_updates_and_compaction_never_tear_an_object(large: bool, tmp_path: Path) -> None:
    count = 120
    cache = pods_cache(count, large=large)
    versions: dict[str, set[str]] = {f"p{i:04d}": {"0"} for i in range(count)}
    stop = threading.Event()

    def informer() -> int:
        rng = random.Random(1)
        version = 0
        while not stop.is_set():
            version += 1
            i = rng.randrange(count)
            versions[f"p{i:04d}"].add(str(version))
            cache.apply("pods", "DELETED" if rng.random() < 0.1 else "MODIFIED", pod_version(i, version))
            if large and version % 97 == 0:
                cache.compact_all()
        return version

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(informer)
        try:
            for n in range(6):
                written = cache.write_snapshot(tmp_path, name=f"s{n}")
                loaded = load_snapshot(written.path)  # the hash and the order hold
                assert loaded.id == written.id
                for obj in loaded.objects:
                    meta = obj["metadata"]
                    v = meta["labels"]["v"]
                    assert meta["annotations"]["v"] == v
                    assert obj["spec"]["containers"][0]["image"] == f"img:{v}"
                    assert obj["spec"]["containers"][0]["env"][0]["value"] == "<redacted>"
                    assert v in versions[meta["name"]]
        finally:
            stop.set()
        assert running.result(timeout=30) > 6  # the informer ran (and raised nothing)


# ---------------------------------------------------------------- immutability


def test_the_cache_never_changes_an_object_once_stored(tmp_path: Path) -> None:
    mode = {"large": False}
    cache = ClusterCache(large=lambda: mode["large"])
    shape = ClusterShape(nodes=4, pods=40, namespaces=2, pods_per_deployment=4)
    fill_cache(cache, shape)
    held: list[tuple[Mapping[str, Any], str]] = []
    cache.add_listener(lambda e: held.append((e.obj, canonical_json(e.obj))))  # what listeners get

    def hold() -> None:
        for name in cache.counts():
            held.extend((obj, canonical_json(obj)) for obj in cache.list_objects(name))

    hold()
    for i in range(10):
        cache.apply("pods", "MODIFIED", {**pod(i, shape), "spec": {"nodeName": "elsewhere"}})
    cache.apply("pods", "DELETED", pod(11, shape))
    cache.apply("pods", "ADDED", {**pod(12, shape), "metadata": {"name": "fresh", "namespace": "team-0000"}})
    hold()
    cache.replace("pods", [pod(i, shape) for i in range(0, shape.pods, 2)])  # a relist with fewer pods
    mode["large"] = True
    cache.compact_all()
    hold()
    stage = cache.begin_replace("nodes")  # a list that began in the mode and commits in it
    stage.add_page(copy.deepcopy([dict(o) for o in cache.list_objects("nodes")]))
    stage.commit()
    cache.write_snapshot(tmp_path, name="on")
    cache.build_snapshot()
    mode["large"] = False
    fill_cache(cache, shape)  # every resource relisted in the plain form
    cache.write_snapshot(tmp_path, name="off")
    hold()
    assert held
    for obj, text in held:
        assert canonical_json(obj) == text


# ---------------------------------------------------------------- the snapshotter


def snapshotter(tmp_path: Path, cache: ClusterCache, *, keep: int = 3) -> tuple[Snapshotter, Store]:
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    store = Store(engine)
    return Snapshotter(cache, store, tmp_path / "data", keep=keep, context=CONTEXT), store


def errors_counted(trigger: str) -> float:
    labels = {"trigger": trigger, "result": "error"}
    return REGISTRY.get_sample_value("kubepulse_core_snapshots_total", labels) or 0.0


def test_take_returns_what_it_wrote_and_write_returns_its_meta(tmp_path: Path) -> None:
    cache = synthetic_cache(0, large=True)
    snaps, store = snapshotter(tmp_path, cache)
    taken = snaps.take("assessment")
    path = snaps.root / taken.id
    assert load_snapshot(path) == replace(taken, path=path)
    meta = snaps.write("scheduled")
    assert isinstance(meta, dict)  # no Snapshot: the scheduled loop holds nothing afterwards
    assert meta["id"] == taken.id  # the same cache gives the same id; the directory is rewritten
    assert store.get_snapshot(taken.id) is not None
    assert [p.name for p in snaps.root.iterdir()] == [taken.id]
    assert snaps.load(taken.id).id == taken.id


def test_a_failed_write_leaves_the_previous_snapshot_and_nothing_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = pods_cache(80)
    snaps, store = snapshotter(tmp_path, cache)
    first = snaps.write("scheduled")
    before = files(snaps.root / first["id"])
    cache.apply("pods", "MODIFIED", pod_version(3, 7))
    real = stream.canonical_json
    calls = {"n": 0}

    def failing(value: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 40:
            raise OSError("no space left on device")
        return real(value)

    monkeypatch.setattr(stream, "canonical_json", failing)
    errors = errors_counted("scheduled")
    with pytest.raises(OSError, match="no space"):
        snaps.write("scheduled")
    assert errors_counted("scheduled") == errors + 1
    assert [p.name for p in snaps.root.iterdir()] == [first["id"]]
    assert files(snaps.root / first["id"]) == before
    assert [s["id"] for s in store.list_snapshots(limit=10).items] == [first["id"]]
    monkeypatch.setattr(stream, "canonical_json", real)
    second = snaps.write("scheduled")
    assert second["id"] != first["id"]
    assert load_snapshot(snaps.root / second["id"]).id == second["id"]


def test_partials_a_stopped_process_left_are_removed_by_the_next_write(tmp_path: Path) -> None:
    cache = pods_cache(5)
    snaps, _ = snapshotter(tmp_path, cache)
    snaps.root.mkdir(parents=True)
    stale = snaps.root / f"{PARTIAL_PREFIX}crashed"
    stale.mkdir()
    (stale / OBJECTS_FILE).write_bytes(b"{")
    old = stale.stat().st_mtime - 2 * 3600
    os.utime(stale, (old, old))
    meta = snaps.write("scheduled")
    assert [p.name for p in snaps.root.iterdir()] == [meta["id"]]


# ---------------------------------------------------------------- memory


def write_peak(tmp_path: Path, pods: int) -> tuple[int, int, int]:
    """(objects, transient heap peak, objects.jsonl bytes) of one write of a large-mode cache."""
    shape = ClusterShape(nodes=max(1, pods // 160), pods=pods, namespaces=max(1, pods // 320))
    cache = ClusterCache(large=lambda: True)
    fill_cache(cache, shape)
    gc.collect()
    tracemalloc.start()
    try:
        written = cache.write_snapshot(tmp_path, name=str(pods))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return written.objects, peak, (written.path / OBJECTS_FILE).stat().st_size


@pytest.mark.slow
def test_a_write_needs_the_sort_keys_and_one_object_not_the_texts(tmp_path: Path) -> None:
    small, large = write_peak(tmp_path, 640), write_peak(tmp_path, 6400)
    (n1, p1, s1), (n2, p2, s2) = small, large
    assert n1 >= 900, n1
    assert 9000 <= n2 <= 11000, n2
    per_object = (p2 - p1) / (n2 - n1)
    assert per_object < 400, per_object  # a reference and a sort key each; an object's line is ~4 KB
    assert p2 / p1 < (n2 / n1) / 2, (p1, p2)  # sublinear: the fixed part (a buffer, one object) dominates
    assert p2 < 0.1 * s2, (p2, s2)  # the old writer held the texts, the joined text and the bytes
    del s1

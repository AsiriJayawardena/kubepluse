"""Streamed snapshot files (`snapshot/stream.py`) against `writer.build_payload`, the reference.

- the same input in any order gives the same `objects.jsonl` and `nodefacts.jsonl` bytes, id,
  warnings and reduced objects as `build_payload`: raw input with Secrets, Lists and canaries, the
  golden objects, the recorded kubectl lists, duplicates, unkeyable items and synthetic clusters;
- `drop_label` drops exactly what `reduce_object` drops, and names it as `reduce_objects` does;
- the stream reduces every object again (defence in depth): unreduced input never reaches a file;
- `write_directory` is atomic: a failure mid-write leaves no partial snapshot and the previous one
  intact; the same id again swaps files without a moment where the directory is incomplete;
- temporary directories that a stopped writer left are removed once old enough.
"""

from __future__ import annotations

import copy
import json
import os
import random
from pathlib import Path
from typing import Any

import pytest

from kubepulse.snapshot import stream
from kubepulse.snapshot.formats import META_FILE, NODEFACTS_FILE, OBJECTS_FILE, REDACTED, SnapshotFormatError
from kubepulse.snapshot.nodefacts import NodeFacts
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.reduce import drop_label, reduce_object
from kubepulse.snapshot.stream import (
    PARTIAL_PREFIX,
    NodeFactsOrder,
    ObjectOrder,
    remove_partials,
    stream_payload,
    write_directory,
)
from kubepulse.snapshot.synthetic import ClusterShape, node, pod, replicaset
from kubepulse.snapshot.writer import build_payload, node_versions_from

from conftest import CANARIES, DATA_DIR, assert_no_canaries, sample_raw_objects

SHAPE = ClusterShape(nodes=6, pods=60, namespaces=3, pods_per_deployment=5)


def golden_objects() -> list[dict[str, Any]]:
    lines = (DATA_DIR / "golden" / "sample-objects.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def kubectl_lists() -> list[dict[str, Any]]:
    recorded = json.loads((DATA_DIR / "testbed" / "kubectl.json").read_text(encoding="utf-8"))
    return list(recorded["get"].values())


def synthetic(seed: int) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = [node(i, SHAPE) for i in range(SHAPE.nodes)]
    objects += [pod(i, SHAPE) for i in range(SHAPE.pods)]
    objects += [replicaset(d, r, SHAPE) for d in range(SHAPE.deployments) for r in range(2)]
    random.Random(seed).shuffle(objects)
    return objects


def with_duplicates() -> list[Any]:
    """Same keys with other content (one object served at two versions), exact copies, and items
    nothing can key."""
    base = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "web", "namespace": "a"}}
    return [
        {**base, "spec": {"replicas": 3}},
        {**base, "apiVersion": "apps/v1beta2", "spec": {"replicas": 1}},
        {**base, "spec": {"replicas": 2}},
        copy.deepcopy(base),
        copy.deepcopy(base),
        {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "n1"}, "status": {}},
        {"apiVersion": "v1", "kind": "Node", "metadata": {"name": "n1"}, "status": {}},
        "not an object",
        7,
        {"kind": "Pod", "metadata": {"name": "no-api-version"}},
        {"apiVersion": "v1", "kind": "Pod", "metadata": {}},
        {"apiVersion": "example.dev/v1", "kind": "Secret", "metadata": {"name": "s"}},
        {"apiVersion": "custom.metrics.k8s.io/v1beta1", "kind": "Metric", "metadata": {"name": "m"}},
        {
            "apiVersion": "v1",
            "kind": "List",
            "items": [{"apiVersion": "v1", "kind": "List", "items": [base]}],
        },
    ]


def facts(node_name: str, collected_at: str, *, flag: str = "t0k3n") -> dict[str, Any]:
    return {
        "format": "kubepulse-nodefacts/v1",
        "node": node_name,
        "source": "agent",
        "collected_at": collected_at,
        "kubelet": {"version": "v1.33.5", "config": None, "flags": [f"--token-file={flag}", "--v=2"]},
        "static_pods": None,
    }


def facts_with_flag_files(node_name: str, collected_at: str, *, flag: str = "t0k3n") -> dict[str, Any]:
    """`facts` with the env-file assignment of each flag (data-formats §2, `kubelet.flag_files`)."""
    record = facts(node_name, collected_at, flag=flag)
    record["kubelet"]["flag_files"] = [
        {
            "file": "/var/lib/kubelet/kubeadm-flags.env",
            "var": "KUBELET_KUBEADM_ARGS",
            "flags": [f"--token-file={flag}"],
        },
        {"file": "/etc/default/kubelet", "var": "KUBELET_EXTRA_ARGS", "flags": []},
        {"file": "/etc/default/kubelet", "var": "KUBELET_EXTRA_ARGS", "flags": ["--v=2"]},
    ]
    return record


NODEFACTS: list[Any] = [
    facts("w-2", "2026-12-24T00:00:00Z"),
    facts("w-1", "2026-12-24T00:00:01Z"),
    facts("w-1", "2026-12-24T00:00:00Z"),  # a duplicate node: the smaller text is kept
    NodeFacts.from_dict(facts("cp-1", "2026-12-24T00:00:00Z")),
    facts_with_flag_files("w-3", "2026-12-24T00:00:00Z"),
    NodeFacts.from_dict(facts_with_flag_files("w-4", "2026-12-24T00:00:00Z")),
    facts_with_flag_files("w-4", "2026-12-24T00:00:01Z"),  # the duplicate with provenance
]

INPUTS = {
    "sample-raw": lambda: sample_raw_objects(),
    "golden": golden_objects,
    "kubectl-lists": kubectl_lists,
    "duplicates": with_duplicates,
    "synthetic-0": lambda: synthetic(0),
    "synthetic-1": lambda: [*synthetic(1), *with_duplicates()],
}


def streamed(objects: list[Any], records: list[Any], *, keep: bool = True) -> tuple[bytes, bytes, Any]:
    lines: list[bytes] = []
    fact_lines: list[bytes] = []
    payload = stream_payload(
        ObjectOrder(objects),
        NodeFactsOrder.records(records),
        objects_out=lines.append,
        nodefacts_out=fact_lines.append,
        keep=keep,
    )
    return b"".join(lines), b"".join(fact_lines), payload


@pytest.mark.parametrize("name", sorted(INPUTS))
def test_the_stream_writes_what_build_payload_writes(name: str) -> None:
    objects = INPUTS[name]()
    records = NODEFACTS if name != "golden" else []
    reference = build_payload(copy.deepcopy(objects), copy.deepcopy(records))
    before = copy.deepcopy(objects)
    objects_bytes, nodefacts_bytes, payload = streamed(objects, records)
    assert objects_bytes == reference.objects_bytes
    assert nodefacts_bytes == reference.nodefacts_bytes
    assert payload.id == reference.id
    assert sorted(payload.warnings) == sorted(reference.warnings)
    assert payload.kept_objects == reference.objects
    assert payload.kept_nodefacts == reference.nodefacts
    assert payload.node_versions == node_versions_from(reference.objects)
    assert (payload.objects, payload.nodefacts) == (len(reference.objects), len(reference.nodefacts))
    assert objects == before  # the input is only read


def test_input_order_does_not_change_the_bytes() -> None:
    objects = [*synthetic(2), *with_duplicates(), *sample_raw_objects()]
    first, facts_first, _ = streamed(objects, NODEFACTS)
    for seed in range(3):
        shuffled = list(objects)
        random.Random(seed).shuffle(shuffled)
        records = list(NODEFACTS)
        random.Random(seed).shuffle(records)
        assert streamed(shuffled, records)[:2] == (first, facts_first)


def test_flag_files_are_streamed_redacted_and_only_where_known() -> None:
    _, nodefacts_bytes, payload = streamed([], NODEFACTS)
    lines = {
        json.loads(line)["node"]: json.loads(line) for line in nodefacts_bytes.decode("utf-8").splitlines()
    }
    assert "t0k3n" not in nodefacts_bytes.decode("utf-8")
    assert "flag_files" not in lines["w-1"]["kubelet"]
    for name in ("w-3", "w-4"):
        kubelet = lines[name]["kubelet"]
        assert kubelet["flag_files"][0]["flags"] == [f"--token-file={REDACTED}"]
        assert [f for item in kubelet["flag_files"] for f in item["flags"]] == kubelet["flags"]
    kept = {record.node: record for record in payload.kept_nodefacts}
    assert kept["w-3"].kubelet.flag_files is not None
    assert kept["w-1"].kubelet.flag_files is None


def test_without_keep_nothing_is_held() -> None:
    _, _, payload = streamed(synthetic(3), NODEFACTS, keep=False)
    assert payload.kept_objects == []
    assert payload.kept_nodefacts == []
    assert payload.objects == len(build_payload(synthetic(3)).objects)


def test_drop_label_drops_exactly_what_reduction_drops() -> None:
    for obj in [*with_duplicates(), *sample_raw_objects(), *golden_objects(), None, [], {"items": []}]:
        reduced = reduce_object(obj) if isinstance(obj, dict) else None
        assert (drop_label(obj) is None) == (reduced is not None), obj


def test_unreduced_input_is_reduced_again_while_streaming(tmp_path: Path) -> None:
    raw = sample_raw_objects()  # canaries in env literals, ConfigMap data, last-applied, managedFields
    written = write_directory(tmp_path, ObjectOrder(raw), None, meta=meta_of)
    assert_no_canaries(written.path)
    assert REDACTED in (written.path / OBJECTS_FILE).read_text(encoding="utf-8")
    assert not any(c in json.dumps(written.payload.warnings) for c in CANARIES)


def test_a_malformed_nodefacts_record_fails_as_in_build_payload() -> None:
    bad = {"format": "kubepulse-nodefacts/v1", "node": "x", "source": "agent", "cgroup": "nope"}
    with pytest.raises(SnapshotFormatError):
        build_payload([], [bad])
    with pytest.raises(SnapshotFormatError):
        stream_payload(ObjectOrder([]), NodeFactsOrder.records([bad]))
    with pytest.raises(SnapshotFormatError):
        NodeFactsOrder.records(["not a record"])


def test_an_unknown_nodefacts_source_fails_a_write_as_write_snapshot_does(tmp_path: Path) -> None:
    bad = {**facts("w-1", "2026-12-24T00:00:00Z"), "source": "somewhere"}
    with pytest.raises(ValueError, match="unknown nodefacts source"):
        write_directory(tmp_path, ObjectOrder([]), NodeFactsOrder.records([bad]), meta=meta_of)
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- directories


def meta_of(payload: Any) -> dict[str, Any]:
    return {
        "format": "kubepulse-snapshot/v1",
        "id": payload.id,
        "source": "informer",
        "collected_at": "2026-12-24T00:00:00Z",
        "warnings": sorted(set(payload.warnings)),
    }


def tree(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def test_a_directory_is_written_complete_and_loads(tmp_path: Path) -> None:
    written = write_directory(
        tmp_path, ObjectOrder(synthetic(4)), NodeFactsOrder.records(NODEFACTS), meta=meta_of
    )
    assert written.path == tmp_path / written.payload.id
    loaded = load_snapshot(written.path)  # checks the id against the bytes, and the order
    assert loaded.id == written.payload.id
    assert json.loads((written.path / META_FILE).read_text(encoding="utf-8")) == written.meta
    assert [p.name for p in tmp_path.iterdir()] == [written.payload.id]  # no temporary left


def test_a_snapshot_without_nodefacts_has_no_nodefacts_file(tmp_path: Path) -> None:
    written = write_directory(tmp_path, ObjectOrder(golden_objects()), None, meta=meta_of, name="s")
    assert sorted(p.name for p in written.path.iterdir()) == [META_FILE, OBJECTS_FILE]


class Boom(RuntimeError):
    pass


def test_a_failure_mid_write_leaves_nothing_visible_and_the_previous_snapshot_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = write_directory(
        tmp_path, ObjectOrder(synthetic(5)), NodeFactsOrder.records(NODEFACTS), meta=meta_of
    )
    before = tree(tmp_path)
    real = stream.canonical_json
    calls = {"n": 0}

    def failing(value: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 40:  # well inside objects.jsonl, after some lines reached the file
            raise Boom("disk went away")
        return real(value)

    monkeypatch.setattr(stream, "canonical_json", failing)
    other = [*synthetic(6), *golden_objects()]
    for name in (None, first.path.name):  # a new snapshot, and a rewrite of the existing one
        calls["n"] = 0
        with pytest.raises(Boom):
            write_directory(
                tmp_path, ObjectOrder(other), NodeFactsOrder.records(NODEFACTS), meta=meta_of, name=name
            )
        assert tree(tmp_path) == before
        assert not [p for p in tmp_path.iterdir() if p.name.startswith(PARTIAL_PREFIX)]
    monkeypatch.setattr(stream, "canonical_json", real)

    def broken_meta(payload: Any) -> dict[str, Any]:
        raise Boom("meta")

    with pytest.raises(Boom):
        write_directory(tmp_path, ObjectOrder(synthetic(6)), None, meta=broken_meta)
    assert tree(tmp_path) == before
    load_snapshot(first.path)


def test_the_same_id_again_replaces_files_and_is_complete_throughout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    objects = synthetic(7)
    first = write_directory(tmp_path, ObjectOrder(objects), NodeFactsOrder.records(NODEFACTS), meta=meta_of)
    seen: list[str] = []
    real_replace = os.replace

    def watching(src: Any, dst: Any) -> None:
        real_replace(src, dst)
        if Path(dst).parent == first.path:
            seen.append(load_snapshot(first.path).id)  # complete and consistent after every swap

    monkeypatch.setattr(stream.os, "replace", watching)

    def later(payload: Any) -> dict[str, Any]:
        return {**meta_of(payload), "collected_at": "2026-12-24T01:00:00Z"}

    again = write_directory(tmp_path, ObjectOrder(objects), NodeFactsOrder.records(NODEFACTS), meta=later)
    assert again.path == first.path
    assert seen == [first.payload.id] * 3  # objects, nodefacts, meta.json
    assert load_snapshot(first.path).meta.collected_at == "2026-12-24T01:00:00Z"
    assert [p.name for p in tmp_path.iterdir()] == [first.payload.id]


def test_another_snapshot_under_an_existing_name_reads_as_incomplete_until_its_meta_is_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_directory(
        tmp_path, ObjectOrder(synthetic(8)), NodeFactsOrder.records(NODEFACTS), meta=meta_of, name="s"
    )
    (tmp_path / "s" / "helm-releases.jsonl").write_bytes(b"")
    metas: list[bool] = []
    real_replace = os.replace

    def watching(src: Any, dst: Any) -> None:
        if Path(dst).parent == tmp_path / "s":
            metas.append((tmp_path / "s" / META_FILE).exists())
        real_replace(src, dst)

    monkeypatch.setattr(stream.os, "replace", watching)
    written = write_directory(tmp_path, ObjectOrder(golden_objects()), None, meta=meta_of, name="s")
    assert metas == [False, False]  # the old meta.json went first: objects.jsonl, then the new meta
    assert sorted(p.name for p in written.path.iterdir()) == ["helm-releases.jsonl", META_FILE, OBJECTS_FILE]
    assert NODEFACTS_FILE not in {p.name for p in written.path.iterdir()}
    assert load_snapshot(written.path).id == written.payload.id


def test_partials_left_by_a_stopped_writer_are_removed_once_old(tmp_path: Path) -> None:
    stale = tmp_path / f"{PARTIAL_PREFIX}old"
    stale.mkdir()
    (stale / OBJECTS_FILE).write_bytes(b"{}\n")
    fresh = tmp_path / f"{PARTIAL_PREFIX}new"
    fresh.mkdir()
    kept = tmp_path / "0123456789abcdef"
    kept.mkdir()
    old = stale.stat().st_mtime - 7200
    os.utime(stale, (old, old))
    assert remove_partials(tmp_path, older_than=3600) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([fresh.name, kept.name])
    assert remove_partials(tmp_path / "missing", older_than=0) == 0

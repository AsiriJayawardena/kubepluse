"""Writer and reader: round trip, determinism, id verification, format versions and the fixture form."""

from __future__ import annotations

import json
import random
import textwrap
from pathlib import Path
from typing import Any

import pytest

from kubepulse.snapshot.formats import (
    REDACTED,
    SnapshotFormatError,
    SnapshotIntegrityError,
    UnsupportedFormatError,
    object_key,
    object_sort_key,
    snapshot_id,
)
from kubepulse.snapshot.nodefacts import FlagFile, KubeletFacts, NodeFacts, joined_flags
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.writer import write_snapshot

from conftest import assert_no_canaries, node, sample_raw_objects

FACTS = [
    NodeFacts(
        node="worker-1",
        source="kind-docker-exec",
        kubelet=KubeletFacts(version="v1.23.17", flags=("--kubeconfig=/etc/kubernetes/kubelet.conf",)),
    ),
    NodeFacts(node="cp-1", source="kind-docker-exec", kernel_modules=("overlay",)),
]


def write(
    tmp_path: Path, objects: list[Any], name: str = "snap", **kwargs: Any
) -> tuple[Path, dict[str, Any]]:
    out = tmp_path / name
    kwargs.setdefault("source", "kubectl")
    kwargs.setdefault("collected_at", "2026-12-11T10:00:00Z")
    kwargs.setdefault("server_version", "v1.23.17")
    meta = write_snapshot(out, objects, **kwargs)
    return out, meta


# ---------------------------------------------------------------- writer output


def test_writer_layout_and_meta(tmp_path: Path) -> None:
    out, meta = write(tmp_path, sample_raw_objects(), nodefacts=FACTS, context="kind-kubepulse-calico-rr")
    assert sorted(p.name for p in out.iterdir()) == ["meta.json", "nodefacts.jsonl", "objects.jsonl"]
    on_disk = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert on_disk == meta
    assert meta["format"] == "kubepulse-snapshot/v1"
    assert meta["id"] == snapshot_id(
        (out / "objects.jsonl").read_bytes(), (out / "nodefacts.jsonl").read_bytes()
    )
    assert meta["source"] == "kubectl"
    assert meta["server_version"] == "v1.23.17"
    assert meta["node_versions"] == {"cp-1": "v1.23.17", "worker-1": "v1.23.17"}
    assert len(meta["context_sha256_12"]) == 12
    assert "kind-kubepulse-calico-rr" not in (out / "meta.json").read_text(encoding="utf-8")
    assert meta["excluded_resources"][:3] == ["secrets", "events", "events.events.k8s.io"]
    assert meta["redaction"]["env_values"] is True
    assert meta["redaction"]["configmap_data"] == "allowlist"
    assert meta["redaction"]["managed_fields"] == "reduced"
    assert meta["resource_counts"]["configmap"] == 5
    assert meta["resource_counts"]["bgppeer.crd.projectcalico.org"] == 1
    assert any("Secret" in w for w in meta["warnings"])


def test_objects_jsonl_is_sorted_canonical_lf(tmp_path: Path) -> None:
    out, _ = write(tmp_path, sample_raw_objects())
    data = (out / "objects.jsonl").read_bytes()
    assert b"\r" not in data
    assert data.endswith(b"\n")
    lines = data.decode("utf-8").splitlines()
    objs = [json.loads(line) for line in lines]
    assert [object_sort_key(o) for o in objs] == sorted(object_sort_key(o) for o in objs)
    for line, obj in zip(lines, objs, strict=True):
        assert line == json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def test_no_canary_reaches_disk(tmp_path: Path) -> None:
    out, _ = write(tmp_path, sample_raw_objects(), nodefacts=FACTS)
    assert_no_canaries(out)
    text = (out / "objects.jsonl").read_text(encoding="utf-8")
    assert '"kind":"Secret"' not in text
    assert '"kind":"Event"' not in text
    assert '"kind":"Lease"' not in text
    nodefacts = (out / "nodefacts.jsonl").read_text(encoding="utf-8")
    assert "/etc/kubernetes/kubelet.conf" not in nodefacts
    assert f"--kubeconfig={REDACTED}" in nodefacts


def test_nodefacts_given_as_dicts_are_parsed_and_redacted(tmp_path: Path) -> None:
    record = {"node": "n1", "source": "vm-ssh", "kubelet": {"flags": ["--tls-private-key-file=/x/k.key"]}}
    out, _ = write(tmp_path, [node("n1")], nodefacts=[record])
    line = json.loads((out / "nodefacts.jsonl").read_text(encoding="utf-8"))
    assert line["kubelet"]["flags"] == [f"--tls-private-key-file={REDACTED}"]
    assert line["format"] == "kubepulse-nodefacts/v1"


def test_no_nodefacts_file_without_facts(tmp_path: Path) -> None:
    out, meta = write(tmp_path, [node("n1")])
    assert not (out / "nodefacts.jsonl").exists()
    assert meta["id"] == snapshot_id((out / "objects.jsonl").read_bytes())


def test_writer_refuses_to_overwrite(tmp_path: Path) -> None:
    out, _ = write(tmp_path, [node("n1")], nodefacts=FACTS)
    with pytest.raises(FileExistsError):
        write_snapshot(out, [node("n2")], source="kubectl")
    meta = write_snapshot(out, [node("n2")], source="kubectl", overwrite=True)
    assert not (out / "nodefacts.jsonl").exists()
    assert load_snapshot(out).id == meta["id"]


def test_writer_rejects_unknown_sources(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="snapshot source"):
        write_snapshot(tmp_path / "a", [], source="scraper")
    with pytest.raises(ValueError, match="nodefacts source"):
        write_snapshot(tmp_path / "b", [], source="kubectl", nodefacts=[NodeFacts(node="n", source="guess")])


def test_duplicate_keys_are_collapsed_with_a_warning(tmp_path: Path) -> None:
    a = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "w", "namespace": "x"}}
    b = {"apiVersion": "apps/v1beta2", "kind": "Deployment", "metadata": {"name": "w", "namespace": "x"}}
    out1, meta1 = write(tmp_path, [a, b], name="one")
    _, meta2 = write(tmp_path, [b, a], name="two")
    assert meta1["id"] == meta2["id"]
    assert len(load_snapshot(out1).objects) == 1
    assert any("duplicate object key apps/Deployment/x/w" in w for w in meta1["warnings"])


def test_explicit_counts_and_versions_win(tmp_path: Path) -> None:
    _, meta = write(
        tmp_path,
        [node("n1")],
        resource_counts={"nodes": 1, "pods": 0},
        node_versions={"n1": "v1.24.0"},
        warnings=["b: forbidden", "a: forbidden", "a: forbidden"],
    )
    assert meta["resource_counts"] == {"nodes": 1, "pods": 0}
    assert meta["node_versions"] == {"n1": "v1.24.0"}
    assert meta["warnings"] == ["a: forbidden", "b: forbidden"]


# ---------------------------------------------------------------- determinism


def test_same_objects_in_shuffled_order_give_the_same_id(tmp_path: Path) -> None:
    ids = set()
    contents = set()
    for seed in range(5):
        objects = sample_raw_objects()
        facts = list(FACTS)
        random.Random(seed).shuffle(objects)
        random.Random(seed).shuffle(facts)
        out, meta = write(
            tmp_path, objects, name=f"s{seed}", nodefacts=facts, collected_at=f"2026-12-1{seed}T00:00:00Z"
        )
        ids.add(meta["id"])
        contents.add((out / "objects.jsonl").read_bytes() + (out / "nodefacts.jsonl").read_bytes())
    assert len(ids) == 1
    assert len(contents) == 1


def test_dict_key_order_does_not_change_the_id(tmp_path: Path) -> None:
    a = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "x", "labels": {"a": "1", "b": "2"}}}
    b = {"metadata": {"labels": {"b": "2", "a": "1"}, "name": "x"}, "kind": "Namespace", "apiVersion": "v1"}
    assert write(tmp_path, [a], name="a")[1]["id"] == write(tmp_path, [b], name="b")[1]["id"]


def test_content_change_changes_the_id(tmp_path: Path) -> None:
    a = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "x"}}
    b = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "y"}}
    assert write(tmp_path, [a], name="a")[1]["id"] != write(tmp_path, [b], name="b")[1]["id"]


# ---------------------------------------------------------------- reader: directory form


def test_round_trip(tmp_path: Path) -> None:
    out, meta = write(tmp_path, sample_raw_objects(), nodefacts=FACTS, context="ctx")
    snap = load_snapshot(out)
    assert snap.form == "directory"
    assert snap.id == meta["id"]
    assert snap.meta.server_version == "v1.23.17"
    assert snap.current_minor == "1.23"
    assert snap.meta.node_versions == meta["node_versions"]
    assert snap.meta.resource_counts == meta["resource_counts"]
    assert list(snap.meta.warnings) == meta["warnings"]
    assert [f.node for f in snap.nodefacts] == ["cp-1", "worker-1"]
    assert snap.nodefacts_by_node["worker-1"].kubelet.flags == (f"--kubeconfig={REDACTED}",)
    peer = snap.get("crd.projectcalico.org/BGPPeer//peer-with-route-reflectors")
    assert peer is not None
    assert peer["spec"]["peerSelector"] == "has(node-role.kubernetes.io/master)"
    assert [object_key(o) for o in snap.objects_of("Node")] == ["/Node//cp-1", "/Node//worker-1"]
    assert snap.kind_counts()["/ConfigMap"] == 5

    # Writing the loaded snapshot again reproduces the same bytes and id.
    again = write_snapshot(tmp_path / "again", snap.objects, source="kubectl", nodefacts=snap.nodefacts)
    assert again["id"] == snap.id
    assert (tmp_path / "again" / "objects.jsonl").read_bytes() == (out / "objects.jsonl").read_bytes()


KUBEADM_ENV = "/var/lib/kubelet/kubeadm-flags.env"
DEFAULT_ENV = "/etc/default/kubelet"
PROVENANCE = (
    FlagFile(
        KUBEADM_ENV,
        "KUBELET_KUBEADM_ARGS",
        ("--kubeconfig=/etc/kubernetes/kubelet.conf", "--node-ip=10.0.0.5"),
    ),
    FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ()),
    FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ("--pod-infra-container-image=registry.k8s.io/pause:3.10",)),
)


def facts_with_provenance(name: str = "worker-2") -> NodeFacts:
    return NodeFacts(
        node=name,
        source="vm-ssh",
        kubelet=KubeletFacts(version="v1.34.3", flags=joined_flags(PROVENANCE), flag_files=PROVENANCE),
    )


def test_flag_files_round_trip(tmp_path: Path) -> None:
    out, meta = write(
        tmp_path, [node("worker-1"), node("worker-2")], nodefacts=[*FACTS, facts_with_provenance()]
    )
    snap = load_snapshot(out)
    assert snap.id == meta["id"]
    loaded = snap.nodefacts_by_node["worker-2"]
    assert loaded.kubelet.flag_files == (
        FlagFile(KUBEADM_ENV, "KUBELET_KUBEADM_ARGS", (f"--kubeconfig={REDACTED}", "--node-ip=10.0.0.5")),
        FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ()),
        FlagFile(
            DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ("--pod-infra-container-image=registry.k8s.io/pause:3.10",)
        ),
    )
    assert loaded.kubelet.flag_files is not None
    assert joined_flags(loaded.kubelet.flag_files) == loaded.kubelet.flags
    lines = {
        json.loads(line)["node"]: json.loads(line)
        for line in (out / "nodefacts.jsonl").read_text(encoding="utf-8").splitlines()
    }
    assert lines["worker-2"]["kubelet"]["flag_files"][1] == {
        "file": DEFAULT_ENV,
        "var": "KUBELET_EXTRA_ARGS",
        "flags": [],
    }
    # A record without provenance is written as before, without the key.
    assert "flag_files" not in lines["worker-1"]["kubelet"]
    assert snap.nodefacts_by_node["worker-1"].kubelet.flag_files is None
    assert "/etc/kubernetes/kubelet.conf" not in (out / "nodefacts.jsonl").read_text(encoding="utf-8")

    again = write_snapshot(tmp_path / "again", snap.objects, source="kubectl", nodefacts=snap.nodefacts)
    assert again["id"] == snap.id
    assert (tmp_path / "again" / "nodefacts.jsonl").read_bytes() == (out / "nodefacts.jsonl").read_bytes()


def test_records_without_flag_files_keep_their_bytes_and_ids(tmp_path: Path) -> None:
    """The field is optional: a snapshot of records that do not carry it hashes as it always did."""
    out, meta = write(tmp_path, [node("worker-1")], nodefacts=FACTS)
    text = (out / "nodefacts.jsonl").read_text(encoding="utf-8")
    assert "flag_files" not in text
    assert text.splitlines()[1] == (
        '{"boot_id":null,"cgroup":{"fs_type":null,"version":null},"cni":{"config_files":null,"mtu":null},'
        '"collected_at":null,"format":"kubepulse-nodefacts/v1","kernel":null,"kernel_modules":null,'
        '"kubelet":{"config":null,"flags":["--kubeconfig=<redacted>"],"version":"v1.23.17"},"node":"worker-1",'
        '"os_image":null,"runtime":{"name":null,"version":null},"source":"kind-docker-exec","static_pods":null}'
    )
    assert load_snapshot(out).id == meta["id"]


def test_a_record_whose_flag_files_disagree_with_its_flags_does_not_load(tmp_path: Path) -> None:
    out, _ = write(tmp_path, [node("worker-2")], nodefacts=[facts_with_provenance()])
    path = out / "nodefacts.jsonl"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["kubelet"]["flags"] = record["kubelet"]["flags"][:-1]
    path.write_bytes((json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
    rewrite_meta(out, id=snapshot_id((out / "objects.jsonl").read_bytes(), path.read_bytes()))
    with pytest.raises(SnapshotFormatError, match=r"kubelet\.flag_files"):
        load_snapshot(out)


def test_tampered_objects_fail_id_verification(tmp_path: Path) -> None:
    out, _ = write(tmp_path, [node("n1"), node("n2")])
    path = out / "objects.jsonl"
    path.write_bytes(path.read_bytes().replace(b"n2", b"n3"))
    with pytest.raises(SnapshotIntegrityError, match="id mismatch"):
        load_snapshot(out)


def test_tampered_nodefacts_fail_id_verification(tmp_path: Path) -> None:
    out, _ = write(tmp_path, [node("n1")], nodefacts=FACTS)
    (out / "nodefacts.jsonl").unlink()
    with pytest.raises(SnapshotIntegrityError):
        load_snapshot(out)


def rewrite_meta(out: Path, **changes: Any) -> None:
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    meta.update(changes)
    (out / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


@pytest.mark.parametrize("fmt", ["kubepulse-snapshot/v2", "kubepulse-snapshot/v0"])
def test_unknown_major_version_is_rejected(tmp_path: Path, fmt: str) -> None:
    out, _ = write(tmp_path, [node("n1")])
    rewrite_meta(out, format=fmt)
    with pytest.raises(UnsupportedFormatError):
        load_snapshot(out)


def test_minor_version_is_accepted(tmp_path: Path) -> None:
    out, _ = write(tmp_path, [node("n1")])
    rewrite_meta(out, format="kubepulse-snapshot/v1.1", future_field={"x": 1})
    assert load_snapshot(out).meta.format == "kubepulse-snapshot/v1.1"


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "other/v1"},
        {"format": None},
        {"id": "XYZ"},
        {"id": None},
        {"source": None},
        {"node_versions": {"n1": 1}},
        {"resource_counts": {"pods": "3"}},
        {"warnings": "oops"},
        {"server_version": 1.23},
        {"redaction": ["env_values"]},
    ],
)
def test_malformed_meta_is_rejected(tmp_path: Path, changes: dict[str, Any]) -> None:
    out, _ = write(tmp_path, [node("n1")])
    rewrite_meta(out, **changes)
    with pytest.raises(SnapshotFormatError):
        load_snapshot(out)


def rewrite_objects(out: Path, data: bytes) -> None:
    """Replace objects.jsonl and fix the id, so that only the structural check can fail."""
    (out / "objects.jsonl").write_bytes(data)
    rewrite_meta(out, id=snapshot_id(data))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (
            b'{"apiVersion":"v1","kind":"Node","metadata":{"name":"b"}}\n'
            b'{"apiVersion":"v1","kind":"Node","metadata":{"name":"a"}}\n',
            "out of order",
        ),
        (
            b'{"apiVersion":"v1","kind":"Node","metadata":{"name":"a"}}\n'
            b'{"apiVersion":"v1","kind":"Node","metadata":{"name":"a"}}\n',
            "duplicate",
        ),
        (b'{"apiVersion":"v1","kind":"Node","metadata":{"name":"a"}}', "newline"),
        (b'{"apiVersion":"v1","kind":"Node","metadata":{"name":"a"}}\n\n', "empty line"),
        (b"[1]\n", "not a JSON object"),
        (b"{nope\n", "invalid JSON"),
        (b'{"apiVersion":"v1","kind":"Node","metadata":{}}\n', "metadata.name"),
    ],
)
def test_malformed_objects_are_rejected(tmp_path: Path, data: bytes, message: str) -> None:
    out, _ = write(tmp_path, [node("n1")])
    rewrite_objects(out, data)
    with pytest.raises(SnapshotFormatError, match=message):
        load_snapshot(out)


def test_empty_snapshot_is_valid(tmp_path: Path) -> None:
    out, meta = write(tmp_path, [])
    snap = load_snapshot(out)
    assert snap.objects == ()
    assert snap.id == meta["id"] == snapshot_id(b"")


@pytest.mark.parametrize("make", ["missing", "file", "empty-dir", "no-objects"])
def test_not_a_snapshot(tmp_path: Path, make: str) -> None:
    target = tmp_path / "x"
    if make == "file":
        target.write_text("x", encoding="utf-8")
    elif make == "empty-dir":
        target.mkdir()
    elif make == "no-objects":
        out, _ = write(tmp_path, [node("n1")], name="x")
        (out / "objects.jsonl").unlink()
    with pytest.raises(SnapshotFormatError):
        load_snapshot(target)


# ---------------------------------------------------------------- reader: fixture form


def write_fixture(root: Path, meta: str, objects: str | None = None, nodefacts: str | None = None) -> Path:
    root.mkdir(parents=True)
    (root / "meta.yaml").write_text(textwrap.dedent(meta), encoding="utf-8")
    if objects is not None:
        (root / "objects.yaml").write_text(textwrap.dedent(objects), encoding="utf-8")
    if nodefacts is not None:
        (root / "nodefacts.yaml").write_text(textwrap.dedent(nodefacts), encoding="utf-8")
    return root


S1_META = """\
    description: Route reflectors selected by the master label (S1 positive)
    current_version: "1.23"
    target_version: "1.24"
"""
S1_OBJECTS = """\
    apiVersion: crd.projectcalico.org/v1
    kind: BGPPeer
    metadata:
      name: peer-with-route-reflectors
      creationTimestamp: 2023-03-14T10:00:00Z
    spec:
      nodeSelector: all()
      peerSelector: has(node-role.kubernetes.io/master)
    ---
    apiVersion: v1
    kind: Node
    metadata:
      name: cp-1
      labels:
        node-role.kubernetes.io/master: ""
    status:
      nodeInfo: {kubeletVersion: v1.23.17, containerRuntimeVersion: "containerd://1.6.4"}
    ---
    apiVersion: v1
    kind: ConfigMap
    metadata: {name: app, namespace: shop}
    data: {password: hunter2}
    ---
    apiVersion: v1
    kind: Secret
    metadata: {name: s, namespace: shop}
    stringData: {password: hunter2}
"""
S1_NODEFACTS = """\
    - node: cp-1
      cgroup: {fs_type: cgroup2fs, version: v2}
      kubelet:
        flags: ["--kubeconfig=/etc/kubernetes/kubelet.conf", "--node-ip=172.18.0.2"]
"""


def test_fixture_form_loads(tmp_path: Path) -> None:
    root = write_fixture(tmp_path / "fx", S1_META, S1_OBJECTS, S1_NODEFACTS)
    snap = load_snapshot(root)
    assert snap.form == "fixture"
    assert snap.meta.source == "fixture"
    assert snap.meta.description is not None
    assert snap.meta.current_version == "1.23"
    assert snap.meta.target_version == "1.24"
    assert snap.current_minor == "1.23"
    assert [object_key(o) for o in snap.objects] == [
        "/ConfigMap/shop/app",
        "/Node//cp-1",
        "crd.projectcalico.org/BGPPeer//peer-with-route-reflectors",
    ]
    peer = snap.get("crd.projectcalico.org/BGPPeer//peer-with-route-reflectors")
    assert peer is not None
    # YAML timestamps stay strings, as in objects from the API.
    assert peer["metadata"]["creationTimestamp"] == "2023-03-14T10:00:00Z"
    assert snap.get("/Node//cp-1") is not None
    # The fixture goes through the same reduction rules as a real snapshot.
    cm = snap.get("/ConfigMap/shop/app")
    assert cm == {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "app", "namespace": "shop"},
        "kubepulseRedactedKeys": ["password"],
    }
    assert any("Secret" in w for w in snap.meta.warnings)
    assert snap.nodefacts[0].source == "fixture"
    assert snap.nodefacts[0].cgroup.version == "v2"
    assert snap.nodefacts[0].kubelet.flags == (f"--kubeconfig={REDACTED}", "--node-ip=172.18.0.2")


def test_fixture_id_is_stable_and_order_independent(tmp_path: Path) -> None:
    a = load_snapshot(write_fixture(tmp_path / "a", S1_META, S1_OBJECTS, S1_NODEFACTS))
    reordered = "\n---\n".join(reversed(textwrap.dedent(S1_OBJECTS).split("\n---\n")))
    b = load_snapshot(write_fixture(tmp_path / "b", S1_META, reordered, S1_NODEFACTS))
    assert a.id == b.id
    assert a.objects == b.objects


def test_fixture_and_directory_forms_load_into_the_same_model(tmp_path: Path) -> None:
    fixture = load_snapshot(write_fixture(tmp_path / "fx", S1_META, S1_OBJECTS, S1_NODEFACTS))
    meta = write_snapshot(tmp_path / "dir", fixture.objects, source="fixture", nodefacts=fixture.nodefacts)
    directory = load_snapshot(tmp_path / "dir")
    assert meta["id"] == fixture.id == directory.id
    assert directory.objects == fixture.objects
    assert directory.nodefacts == fixture.nodefacts


def test_fixture_nodefacts_with_flag_files(tmp_path: Path) -> None:
    nodefacts = """\
        - node: cp-1
          kubelet:
            flags: ["--kubeconfig=/etc/kubernetes/kubelet.conf", "--v=2"]
            flag_files:
              - {file: /var/lib/kubelet/kubeadm-flags.env, var: KUBELET_KUBEADM_ARGS,
                 flags: ["--kubeconfig=/etc/kubernetes/kubelet.conf"]}
              - {file: /etc/default/kubelet, var: KUBELET_EXTRA_ARGS, flags: ["--v=2"]}
    """
    fixture = load_snapshot(write_fixture(tmp_path / "fx", S1_META, S1_OBJECTS, nodefacts))
    assert fixture.nodefacts[0].kubelet.flag_files == (
        FlagFile(KUBEADM_ENV, "KUBELET_KUBEADM_ARGS", (f"--kubeconfig={REDACTED}",)),
        FlagFile(DEFAULT_ENV, "KUBELET_EXTRA_ARGS", ("--v=2",)),
    )
    write_snapshot(tmp_path / "dir", fixture.objects, source="fixture", nodefacts=fixture.nodefacts)
    directory = load_snapshot(tmp_path / "dir")
    assert directory.id == fixture.id
    assert directory.nodefacts == fixture.nodefacts


def test_fixture_without_objects_or_nodefacts(tmp_path: Path) -> None:
    snap = load_snapshot(write_fixture(tmp_path / "fx", S1_META))
    assert snap.objects == ()
    assert snap.nodefacts == ()


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        ('current_version: 1.23\ntarget_version: "1.24"\n', "quoted string"),
        ('current_version: "1.10"\ntarget_version: 1.10\n', "quoted string"),
        ('target_version: "1.24"\n', "current_version is required"),
        ('current_version: "one"\n', "not a Kubernetes version"),
        ('current_version: "1.23"\ncurent_version: "1.23"\n', "unknown keys"),
        ('current_version: "1.23"\ndescription: [a]\n', "description"),
        ("- a\n- b\n", "one mapping"),
        ('current_version: "1.23"\nnode_versions: {cp-1: 1}\n', "node_versions"),
    ],
)
def test_malformed_fixture_meta(tmp_path: Path, meta: str, message: str) -> None:
    root = write_fixture(tmp_path / "fx", meta)
    with pytest.raises(SnapshotFormatError, match=message):
        load_snapshot(root)


def test_fixture_with_unknown_major_is_rejected(tmp_path: Path) -> None:
    root = write_fixture(tmp_path / "fx", 'format: kubepulse-snapshot/v9\ncurrent_version: "1.23"\n')
    with pytest.raises(UnsupportedFormatError):
        load_snapshot(root)


@pytest.mark.parametrize(
    ("objects", "nodefacts", "message"),
    [
        ("- a\n- b\n", None, "not a mapping"),
        ("a: [\n", None, "invalid YAML"),
        (
            "apiVersion: v1\nkind: Node\nmetadata: {name: a}\n---\n"
            "apiVersion: v1\nkind: Node\nmetadata: {name: a}\n",
            None,
            "duplicate",
        ),
        (None, "node: a\n", "one list"),
        (None, "- {source: fixture}\n", "without node"),
        (None, '- {node: a, kubelet: {flags: ["--v=2"], flag_files: []}}\n', "concatenated in order"),
        (None, "- {node: a, kubelet: {flag_files: [{file: /etc/default/kubelet}]}}\n", "flag_files"),
    ],
)
def test_malformed_fixture_content(
    tmp_path: Path, objects: str | None, nodefacts: str | None, message: str
) -> None:
    root = write_fixture(tmp_path / "fx", S1_META, objects, nodefacts)
    with pytest.raises(SnapshotFormatError, match=message):
        load_snapshot(root)

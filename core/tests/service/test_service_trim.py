"""Large-cluster trimming (data-formats §1, "Large-cluster mode (core's cache)"; `service/trim.py`).

- the trimmed fields go, everything else stays, the input is never changed, trimming is idempotent;
- managedFields of objects the journal never records keep one {manager, apiVersion} per pair;
- the CNI bookkeeping kinds become metadata, and a PartialObjectMetadata gets its resource's kind;
- no KB entry reads a trimmed field (so a new check cannot silently read nothing in large clusters);
- the analyzer gives the same findings for trimmed and untrimmed objects: every KB fixture, the S1
  golden snapshot, and a synthetic cloud cluster with findings planted in trimmed objects.
"""

from __future__ import annotations

import copy
import functools
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from kubepulse.graph.adapters import POD_SPEC_PATHS
from kubepulse.graph.paths import parse_path
from kubepulse.kb.loader import KnowledgeBase, load_kb
from kubepulse.prechange.analyzer import analyze
from kubepulse.prechange.inputs import load_analysis_input
from kubepulse.service.compact import Compactor
from kubepulse.service.trim import (
    CONTAINER_STATUS_TRIMMED,
    METADATA_ONLY_KINDS,
    TRIMMED_PATHS,
    metadata_form,
    partial_to_resource,
    slim_managed_fields,
    trim_object,
)
from kubepulse.snapshot.model import Snapshot
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.reduce import reduce_object
from kubepulse.snapshot.synthetic import ClusterShape, node, pod, replicaset
from kubepulse.snapshot.writer import build_payload, write_snapshot

from conftest import REPO_ROOT, S1_NEGATIVE, S1_POSITIVE, SCHEMA_PATH, TEST_KB

KB_ROOT = REPO_ROOT / "kb"
REPO_SCHEMA = KB_ROOT / "schema" / "kb-entry.schema.json"
SHAPE = ClusterShape(nodes=6, pods=40, namespaces=3, pods_per_deployment=4)


@functools.cache
def repo_kb() -> KnowledgeBase:
    return load_kb(KB_ROOT, schema_path=REPO_SCHEMA if REPO_SCHEMA.is_file() else SCHEMA_PATH)


def reduced(obj: dict[str, Any]) -> dict[str, Any]:
    out = reduce_object(obj)
    assert out is not None
    return out


# ---------------------------------------------------------------- the rules


def test_a_node_loses_its_image_and_volume_lists_and_keeps_the_rest() -> None:
    original = reduced(node(3, SHAPE))
    before = copy.deepcopy(original)
    trimmed = trim_object(original)
    assert original == before  # pure
    status = trimmed["status"]
    for field in ("images", "volumesAttached", "volumesInUse"):
        assert field in original["status"]
        assert field not in status
    for field in ("conditions", "nodeInfo", "addresses", "allocatable", "capacity", "runtimeHandlers"):
        assert status[field] == original["status"][field]
    assert trimmed["metadata"] == original["metadata"]  # a Node is recorded by the journal
    assert trimmed["spec"] is original["spec"]  # unchanged parts are shared, not copied
    assert trim_object(trimmed) is trimmed  # idempotent


def test_a_pod_keeps_what_incidents_and_checks_read() -> None:
    original = reduced(pod(5, SHAPE))
    trimmed = trim_object(original)
    status = trimmed["status"]
    assert "hostIPs" not in status
    assert "podIPs" not in status
    assert status["hostIP"] == original["status"]["hostIP"]
    assert status["podIP"] == original["status"]["podIP"]
    for entry, full in zip(status["containerStatuses"], original["status"]["containerStatuses"], strict=True):
        for field in CONTAINER_STATUS_TRIMMED:
            assert field not in entry
        assert {"allocatedResources", "resources", "user", "volumeMounts", "imageID", "containerID"} <= set(
            full
        )
        for field in ("name", "image", "ready", "restartCount", "started", "state", "lastState"):
            assert entry[field] == full[field]
    assert status["conditions"] == original["status"]["conditions"]
    assert trimmed["spec"] is original["spec"]
    assert trim_object(trimmed) is trimmed


def test_managed_fields_of_objects_the_journal_skips_keep_one_entry_per_manager_and_version() -> None:
    obj = reduced(pod(1, SHAPE))  # controlled by its ReplicaSet
    obj["metadata"]["managedFields"] = [
        {"manager": "kube-controller-manager", "operation": "Update", "apiVersion": "v1", "time": "t1"},
        {"manager": "kubelet", "operation": "Update", "apiVersion": "v1", "time": "t2"},
        {"manager": "kube-controller-manager", "operation": "Update", "apiVersion": "v1", "time": "t3"},
        {"manager": "old-tool", "operation": "Apply", "apiVersion": "v1beta1", "time": "t0"},
    ]
    trimmed = trim_object(obj)
    assert trimmed["metadata"]["managedFields"] == [
        {"manager": "kube-controller-manager", "apiVersion": "v1"},
        {"manager": "kubelet", "apiVersion": "v1"},
        {"manager": "old-tool", "apiVersion": "v1beta1"},
    ]
    assert obj["metadata"]["managedFields"][0]["time"] == "t1"  # the input is unchanged
    bare = reduced(pod(2, SHAPE))
    del bare["metadata"]["ownerReferences"]  # a bare pod: the journal records it, keep everything
    assert trim_object(bare)["metadata"] == bare["metadata"]


def test_slim_managed_fields_keeps_present_keys_only_and_never_merges_unhashable_values() -> None:
    entries: list[Any] = [
        {"apiVersion": "v1"},
        {"apiVersion": "v1"},
        "junk",
        {"manager": ["x"], "apiVersion": "v1"},
    ]
    assert slim_managed_fields(entries) == [{"apiVersion": "v1"}, {"manager": ["x"], "apiVersion": "v1"}]


@pytest.mark.parametrize(("group", "kind"), sorted(METADATA_ONLY_KINDS))
def test_cni_bookkeeping_kinds_become_metadata(group: str, kind: str) -> None:
    obj = {
        "apiVersion": f"{group}/v1",
        "kind": kind,
        "metadata": {
            "name": "x",
            "managedFields": [
                {"manager": "calico", "operation": "Update", "apiVersion": f"{group}/v1", "time": "t"}
            ],
        },
        "spec": {"handleID": "k8s-pod-network.abc", "block": "10.0.0.0/26"},
        "status": {"allocations": [1, 2, 3]},
    }
    trimmed = trim_object(obj)
    assert trimmed == {
        "apiVersion": f"{group}/v1",
        "kind": kind,
        "metadata": {"name": "x", "managedFields": [{"manager": "calico", "apiVersion": f"{group}/v1"}]},
    }
    assert trim_object(trimmed) is trimmed
    assert metadata_form(trimmed) == trimmed


def test_a_partial_object_takes_its_resources_kind_and_a_full_object_is_left_alone() -> None:
    partial = {"kind": "PartialObjectMetadata", "apiVersion": "meta.k8s.io/v1", "metadata": {"name": "h"}}
    assert partial_to_resource(partial, "IPAMHandle", "crd.projectcalico.org/v1") == {
        "kind": "IPAMHandle",
        "apiVersion": "crd.projectcalico.org/v1",
        "metadata": {"name": "h"},
    }
    assert partial_to_resource({"metadata": {"name": "h"}}, "IPAMHandle", "crd.projectcalico.org/v1")[
        "kind"
    ] == ("IPAMHandle")
    full = {
        "kind": "IPAMHandle",
        "apiVersion": "crd.projectcalico.org/v1",
        "metadata": {"name": "h"},
        "spec": {},
    }
    assert partial_to_resource(full, "IPAMHandle", "crd.projectcalico.org/v1") is full


def test_other_kinds_are_not_trimmed() -> None:
    for obj in (reduced(replicaset(0, 1, SHAPE)),):
        trimmed = trim_object(obj)
        assert trimmed["spec"] is obj["spec"]
        assert trimmed["status"] is obj["status"]
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "s"},
        "spec": {"clusterIP": "1.2.3.4"},
    }
    assert trim_object(service) is service


# ---------------------------------------------------------------- no KB entry reads a trimmed field


def _segments(path: str) -> tuple[tuple[str, str], ...]:
    return tuple(parse_path(path))


def _overlaps(read: str, trimmed: str) -> bool:
    a, b = _segments(read), _segments(trimmed)
    n = min(len(a), len(b))
    return a[:n] == b[:n]  # one is a prefix of the other: reading it reads (part of) a trimmed field


def _kb_paths(kb: KnowledgeBase) -> list[tuple[str, str, str]]:
    """(entry id, kind, full dot path from the object root) of every field a KB check reads."""
    out: list[tuple[str, str, str]] = []
    for entry in kb.entries:
        params = entry.params
        if entry.check_kind in ("field_removed", "default_changed"):
            for kind in params.get("kinds") or []:
                path = str(params["path"])
                if params.get("path_mode") == "pod_spec":
                    prefixes = [p for (g, k), p in POD_SPEC_PATHS.items() if k == kind]
                    out.extend((entry.id, kind, f"{p}.{path}") for p in prefixes)
                else:
                    out.append((entry.id, kind, path))
        elif entry.check_kind == "node_requirement" and params.get("source") == "node_status":
            out.append((entry.id, "Node", str(params["field"])))
            unless = params.get("unless")
            if isinstance(unless, dict):
                out.append((entry.id, "Node", str(unless["field"])))
    return out


def test_no_kb_entry_reads_a_field_large_cluster_mode_trims() -> None:
    kb = repo_kb()
    read = _kb_paths(kb)
    assert len(read) > 50  # the KB's path-reading entries are all here
    clashes = []
    for entry_id, kind, path in read:
        for (_, trimmed_kind), trimmed_paths in TRIMMED_PATHS.items():
            if trimmed_kind not in (kind, "*"):
                continue
            clashes += [(entry_id, path, t) for t in trimmed_paths if _overlaps(path, t)]
    assert clashes == []


def test_the_lint_would_catch_an_entry_reading_a_trimmed_field() -> None:
    assert _overlaps("status.containerStatuses[].imageID", "status.containerStatuses[].imageID")
    assert _overlaps("status.images", "status.images")
    assert _overlaps("status", "status.images")  # a parent reads it too
    assert not _overlaps("status.nodeInfo.kernelVersion", "status.images")


# ---------------------------------------------------------------- the analyzer sees no difference


def trimmed_snapshot(snapshot: Snapshot) -> Snapshot:
    """The snapshot a large-cluster cache would give: trimmed and compacted objects."""
    compactor = Compactor()
    return replace(snapshot, objects=tuple(compactor.compact(trim_object(o)) for o in snapshot.objects))


def _analysis(snapshot: Snapshot, entries: Any, target: str, **kwargs: Any) -> dict[str, Any]:
    result = analyze(
        snapshot,
        entries,
        target=target,
        include_readiness=True,
        generated_at="1970-01-01T00:00:00Z",
        **kwargs,
    )
    return result.to_dict()


def test_every_kb_fixture_gives_the_same_findings_trimmed_and_untrimmed() -> None:
    kb = repo_kb()
    compared = with_findings = 0
    for entry in kb.entries:
        for polarity in ("positive", "negative"):
            fixture = kb.fixtures.get(entry.id, {}).get(polarity)
            if fixture is None:
                continue
            loaded = load_analysis_input(fixture.path)
            snapshot = loaded.snapshot
            target = snapshot.meta.target_version
            assert target is not None
            plain = _analysis(snapshot, [entry], target, helm_releases=loaded.helm_releases)
            trim = _analysis(trimmed_snapshot(snapshot), [entry], target, helm_releases=loaded.helm_releases)
            assert trim == plain, f"{entry.id} {polarity}"
            compared += 1
            with_findings += bool(plain["findings"])
    assert compared >= 300
    assert with_findings > 50


@pytest.mark.parametrize("path", [S1_POSITIVE, S1_NEGATIVE], ids=["s1-positive", "s1-negative"])
def test_the_s1_golden_snapshot_gives_the_same_analysis_trimmed(path: Path) -> None:
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    snapshot = load_analysis_input(path).snapshot
    assert _analysis(trimmed_snapshot(snapshot), kb.entries, "1.24") == _analysis(
        snapshot, kb.entries, "1.24"
    )


def planted_cluster() -> list[dict[str, Any]]:
    """A small synthetic cloud cluster plus findings planted in what trimming touches: an old API
    version in the managedFields of a controlled object, old container runtimes on nodes with image
    lists, a removed volume plugin in pod specs whose statuses are trimmed, and a PDB that blocks."""
    objects: list[dict[str, Any]] = [node(i, SHAPE) for i in range(SHAPE.nodes)]
    objects += [pod(i, SHAPE) for i in range(SHAPE.pods)]
    objects += [replicaset(d, r, SHAPE) for d in range(SHAPE.deployments) for r in range(2)]
    objects[0]["status"]["nodeInfo"]["containerRuntimeVersion"] = "containerd://1.6.20"
    gitrepo = pod(7, SHAPE)
    gitrepo["spec"]["volumes"].append({"name": "src", "gitRepo": {"repository": "https://example.com/x"}})
    objects.append({**gitrepo, "metadata": {**gitrepo["metadata"], "name": "with-gitrepo"}})
    claim_fields = [
        {"manager": "kube-controller-manager", "operation": "Update", "apiVersion": v, "time": t}
        for v, t in (
            ("resource.k8s.io/v1beta1", "2026-12-01T00:00:00Z"),
            ("resource.k8s.io/v1beta1", "2026-12-02T00:00:00Z"),
        )
    ] + [{"manager": "kubelet", "operation": "Update", "apiVersion": "resource.k8s.io/v1beta1", "time": "x"}]
    objects.append(
        {
            "apiVersion": "resource.k8s.io/v1",
            "kind": "ResourceClaim",
            "metadata": {
                "name": "gpu-claim",
                "namespace": "team-0000",
                "ownerReferences": [
                    {"apiVersion": "v1", "kind": "Pod", "name": "p", "uid": "u", "controller": True}
                ],
                "managedFields": claim_fields,
            },
            "spec": {"devices": {"requests": [{"name": "gpu", "exactly": {"deviceClassName": "gpu"}}]}},
        }
    )
    objects.append(
        {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": {"name": "strict", "namespace": "team-0000"},
            "spec": {"minAvailable": "100%", "selector": {"matchLabels": {"app": "svc-00000"}}},
            "status": {"disruptionsAllowed": 0},
        }
    )
    return objects


def test_a_synthetic_cluster_with_planted_findings_analyzes_the_same_trimmed(tmp_path: Path) -> None:
    kb = repo_kb()
    payload = build_payload(planted_cluster())
    write_snapshot(tmp_path / "plain", payload.objects, source="fixture", overwrite=True)
    plain_snapshot = load_snapshot(tmp_path / "plain")
    trimmed = trimmed_snapshot(plain_snapshot)
    write_snapshot(tmp_path / "trimmed", trimmed.objects, source="fixture", overwrite=True)
    trimmed_loaded = load_snapshot(tmp_path / "trimmed")  # a valid §1 snapshot
    assert trimmed_loaded.objects == trimmed.objects
    found_any = set()
    for current, target in (("1.33", "1.36"), ("1.31", "1.35")):
        plain = _analysis(plain_snapshot, kb.entries, target, current=current)
        trim = _analysis(trimmed_loaded, kb.entries, target, current=current)
        # A written trimmed snapshot has other bytes, so another id; nothing else may differ.
        assert [{**f, "snapshot_id": None} for f in trim["findings"]] == [
            {**f, "snapshot_id": None} for f in plain["findings"]
        ]
        assert trim["findings"]
        assert _analysis(trimmed, kb.entries, target, current=current) == plain
        assert trim["coverage"] == plain["coverage"]
        assert trim["errors"] == plain["errors"]
        found_any |= {f["kb_id"] for f in plain["findings"]}
    assert any("pdb" in k for k in found_any)
    assert len(found_any) >= 3, found_any

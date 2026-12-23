"""Large-cluster trimming against the KB and the analyzer (data-formats §1, "Large-cluster mode
(core's cache)"; `service/trim.py`, whose rules are tested in `tests/service/test_service_trim.py`).

- no KB entry reads a trimmed field, so a new check cannot silently read nothing in large clusters
  (here, so that a KB change runs it);
- the analyzer gives the same findings for trimmed and untrimmed objects: every KB fixture, the S1
  golden snapshot, and a synthetic cloud cluster with findings planted in trimmed objects.
"""

from __future__ import annotations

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
from kubepulse.service.trim import TRIMMED_PATHS, trim_object
from kubepulse.snapshot.model import Snapshot
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.synthetic import ClusterShape, node, pod, replicaset
from kubepulse.snapshot.writer import build_payload, write_snapshot

from conftest import REPO_ROOT, S1_NEGATIVE, S1_POSITIVE, SCHEMA_PATH, TEST_KB

KB_ROOT = REPO_ROOT / "kb"
REPO_SCHEMA = KB_ROOT / "schema" / "kb-entry.schema.json"
SHAPE = ClusterShape(nodes=6, pods=40, namespaces=3, pods_per_deployment=4)


@functools.cache
def repo_kb() -> KnowledgeBase:
    return load_kb(KB_ROOT, schema_path=REPO_SCHEMA if REPO_SCHEMA.is_file() else SCHEMA_PATH)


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

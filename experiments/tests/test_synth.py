"""The synthetic snapshot generator is seeded, exact in size, and writes valid snapshots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from experiments.e1 import synth


def _blob(s: synth.Synth) -> str:
    return json.dumps([s.objects, s.nodefacts], sort_keys=True)


def test_same_seed_same_cluster_and_different_seed_differs() -> None:
    a = synth.generate(600, 7)
    b = synth.generate(600, 7)
    c = synth.generate(600, 8)
    assert _blob(a) == _blob(b)
    assert _blob(a) != _blob(c)


@pytest.mark.parametrize("n", [200, 333, 1000, 2500])
def test_exact_object_count(n: int) -> None:
    s = synth.generate(n, 3)
    assert len(s.objects) == n
    assert len({(o["kind"], o["metadata"].get("namespace"), o["metadata"]["name"]) for o in s.objects}) == n


def test_shape_scales_with_size() -> None:
    small, large = synth.generate(1000, 1), synth.generate(5000, 1)
    nodes = lambda s: sum(1 for o in s.objects if o["kind"] == "Node")  # noqa: E731
    pods = lambda s: sum(1 for o in s.objects if o["kind"] == "Pod")  # noqa: E731
    assert nodes(small) == 6
    assert nodes(large) == 33
    assert pods(large) > 4 * pods(small)
    assert len(large.nodefacts) == nodes(large)


def test_plants_and_versions() -> None:
    api = synth.generate(400, 1, plants=["api-1.25", "readiness"])
    assert (api.current, api.target, api.server_version) == ("1.24", "1.25", "v1.24.17")
    assert {(e.kind, e.name) for e in api.expected} == {
        ("CronJob", "legacy-report"),
        ("PodDisruptionBudget", "legacy-pdb"),
        ("PodDisruptionBudget", "ssa-pdb"),
        ("PodSecurityPolicy", "legacy-psp"),
        ("PodDisruptionBudget", "solo"),
        ("ValidatingWebhookConfiguration", "solo-webhook"),
    }
    assert api.manifests
    kubeadm = synth.generate(400, 1, plants=["kubeadm-1.24"])
    assert (kubeadm.current, kubeadm.target) == ("1.23", "1.24")
    cp = next(o for o in kubeadm.objects if o["kind"] == "Node")
    assert "node-role.kubernetes.io/master" in cp["metadata"]["labels"]
    assert synth.generate(400, 1).expected == []


def test_bad_arguments_are_refused() -> None:
    with pytest.raises(ValueError, match="different current versions"):
        synth.generate(400, 1, plants=["api-1.25", "kubeadm-1.24"])
    with pytest.raises(ValueError, match="unknown plants"):
        synth.generate(400, 1, plants=["nope"])
    with pytest.raises(ValueError, match="below"):
        synth.generate(20, 1)


def test_written_snapshot_is_valid_and_reproducible(tmp_path: Path) -> None:
    from kubepulse.snapshot.reader import load_snapshot

    a = synth.write_synthetic(tmp_path / "a", 300, 11, plants=["api-1.25"])
    b = synth.write_synthetic(tmp_path / "b", 300, 11, plants=["api-1.25"])
    assert a["snapshot_id"] == b["snapshot_id"]
    for name in ("objects.jsonl", "nodefacts.jsonl", "meta.json"):
        assert (tmp_path / "a" / "snapshot" / name).read_bytes() == (
            tmp_path / "b" / "snapshot" / name
        ).read_bytes()
    snap = load_snapshot(tmp_path / "a" / "snapshot")
    assert snap.meta.id == a["snapshot_id"]
    assert len(snap.objects) == 300
    assert sorted(p.name for p in (tmp_path / "a" / "manifests").iterdir()) == sorted(
        synth._plant_manifests()
    )
    info = json.loads((tmp_path / "a" / "synthetic.json").read_text(encoding="utf-8"))
    assert info["seed"] == 11
    assert info["plants"] == ["api-1.25"]

"""Scale budgets of large-cluster mode, on small synthetic clusters (`service/scale.py`).

The full-size figures (5,000 nodes, 150,000 pods) come from `python -m kubepulse.service.scale`;
these tests hold the same measurements at a size that runs in seconds, as ratios and bytes, never
wall-clock times (core-service skill, "Testing"):
- the cache's heap per object with the mode on is a fraction of the mode off (pods: under 30%);
- a snapshot of a trimmed cache is valid, smaller, and its objects carry the large-cluster mark;
- per window, the mode cuts requests (joins once per time chunk) and a rollout frame's points.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kubepulse.service import scale
from kubepulse.service.cache import ClusterCache
from kubepulse.service.scale import fill_cache, markdown, measure_memory, measure_queries, report
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.synthetic import ClusterShape

pytestmark = pytest.mark.slow

SHAPE = ClusterShape(nodes=20, pods=600, namespaces=10)


def test_the_large_form_holds_pods_in_under_a_third_of_the_memory() -> None:
    off = measure_memory(SHAPE, large=False)
    on = measure_memory(SHAPE, large=True)
    pods_off = off["resources"]["pods"]["bytes_per_object"]
    pods_on = on["resources"]["pods"]["bytes_per_object"]
    assert pods_on < 0.3 * pods_off, (pods_on, pods_off)
    nodes_off = off["resources"]["nodes"]["bytes_per_object"]
    assert on["resources"]["nodes"]["bytes_per_object"] < 0.5 * nodes_off
    assert on["total_bytes"] < 0.35 * off["total_bytes"]


def test_a_trimmed_snapshot_is_valid_smaller_and_marked(tmp_path: Path) -> None:
    sizes = {}
    for large in (False, True):
        cache = ClusterCache(large=lambda large=large: large)
        fill_cache(cache, SHAPE)
        snapshot = cache.build_snapshot(collected_at="2026-12-23T00:00:00Z")
        out = cache.write_snapshot(tmp_path, name=str(large), collected_at="2026-12-23T00:00:00Z").path
        loaded = load_snapshot(out)  # what `kubepulse snapshot validate` checks
        assert loaded.id == snapshot.id
        assert len(loaded.objects) == sum(SHAPE.counts().values())
        assert ("large_cluster" in loaded.meta.redaction) is large
        sizes[large] = (out / "objects.jsonl").stat().st_size
    assert sizes[True] < 0.9 * sizes[False]  # trimming; compaction shares memory, not bytes


def test_the_mode_cuts_requests_and_a_rollouts_points_at_5000_nodes() -> None:
    queries = measure_queries(5000)
    assert queries["always_on_on"]["points"] == queries["always_on_off"]["points"]  # every node, per node
    assert queries["always_on_on"]["requests"] < 0.7 * queries["always_on_off"]["requests"]
    assert queries["rollout_on"]["points"] < 0.15 * queries["rollout_off"]["points"]


def test_the_report_runs_end_to_end_at_a_small_scale() -> None:
    shape = ClusterShape(nodes=500, pods=15_000)
    doc = report(shape, 0.02, snapshot=True, trace_snapshot=True, maps=[SHAPE])
    assert doc["memory_on"]["full_shape_bytes"]["total"] < doc["memory_off"]["full_shape_bytes"]["total"]
    assert doc["snapshot_on"]["objects"] == doc["snapshot_off"]["objects"]
    assert "| pods |" in markdown(doc)
    off, on = doc["map"]
    assert (off["level"], off["bytes"], off["gzip_bytes"]) == (on["level"], on["bytes"], on["gzip_bytes"])
    assert "| pods (off) | 20 | 600 |" in markdown(doc)


def test_the_map_can_be_measured_with_the_mode_on_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(scale, "MAP_SHAPES", ())
    size = ["--nodes", "20", "--pods", "600"]
    assert scale.main(["--map-only", "--large-only", *size]) == 0
    printed = capsys.readouterr().out
    assert "| pods (on) | 20 | 600 |" in printed
    assert "(off)" not in printed
    with pytest.raises(SystemExit):
        scale.main(["--large-only", *size])

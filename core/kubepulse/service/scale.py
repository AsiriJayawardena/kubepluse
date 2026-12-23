"""Core's scale report: cache memory, snapshot build time and query volume at large-cluster sizes.

    cd core && uv run python -m kubepulse.service.scale [--nodes 5000] [--pods 150000]
        [--scale 0.05] [--out FILE] [--no-snapshot]

Builds a synthetic cluster (`snapshot.synthetic`: cloud-sized Nodes and Pods with status,
conditions and full managedFields, Deployments, ReplicaSets, Services, ConfigMaps, Namespaces),
feeds it page by page through `ClusterCache` the way an informer does (each page through a JSON
round trip, so strings are not shared between pages, as with real API answers), and reports, with
large-cluster mode off and on (config.md, "Large-cluster mode (core)"):

- **memory**: the Python heap the cache holds, per resource and per object (tracemalloc: the
  allocations still live after the list; interpreter overhead is not included, so it is a lower
  bound for RSS);
- **snapshot**: the time `build_snapshot` takes, and (with tracing) its transient heap peak;
- **queries**: requests and points per window of the always-on frame and of a watched rollout's
  frame, through the real `FeatureExtractor` against a counting store that answers nothing.

`--scale` builds that fraction of the cluster and extrapolates linearly per object, for machines
that cannot hold the full size; the report says which figures were measured and which extrapolated.
Nothing is written to disk except `--out`. Generated data is never kept.
"""

from __future__ import annotations

import argparse
import functools
import gc
import json
import math
import platform
import sys
import time
import tracemalloc
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from kubepulse.runtime.features import FeatureExtractor, load_catalogue, rate_window_seconds
from kubepulse.service.cache import ClusterCache
from kubepulse.service.discovery import ApiResource
from kubepulse.service.promql import Series
from kubepulse.snapshot.synthetic import ClusterShape, pages

RESOURCES: dict[str, ApiResource] = {
    "nodes": ApiResource("", "v1", "nodes", "Node", False),
    "pods": ApiResource("", "v1", "pods", "Pod", True),
    "deployments.apps": ApiResource("apps", "v1", "deployments", "Deployment", True),
    "replicasets.apps": ApiResource("apps", "v1", "replicasets", "ReplicaSet", True),
    "services": ApiResource("", "v1", "services", "Service", True),
    "configmaps": ApiResource("", "v1", "configmaps", "ConfigMap", True),
    "namespaces": ApiResource("", "v1", "namespaces", "Namespace", False),
}
MIB = 1024 * 1024


def _round_trip(page: list[dict[str, Any]]) -> list[dict[str, Any]]:
    decoded: list[dict[str, Any]] = json.loads(json.dumps(page, separators=(",", ":")))
    return decoded


def fill_cache(cache: ClusterCache, shape: ClusterShape, names: Iterable[str] = RESOURCES) -> None:
    """List every resource of `shape` into `cache`, page by page, as an informer does."""
    for name in names:
        cache.register(RESOURCES[name])
    for name in names:
        stage = cache.begin_replace(name)
        for page in pages(name, shape):
            stage.add_page(_round_trip(page))
        stage.commit()
    cache.discovered = True


def measure_memory(shape: ClusterShape, *, large: bool) -> dict[str, Any]:
    """The cache's live heap per resource after listing `shape` (tracemalloc)."""
    gc.collect()
    tracemalloc.start()
    cache = ClusterCache(large=lambda: large)
    per: dict[str, dict[str, float]] = {}
    for name in RESOURCES:
        cache.register(RESOURCES[name])
    for name in RESOURCES:
        gc.collect()
        before = tracemalloc.get_traced_memory()[0]
        stage = cache.begin_replace(name)
        for page in pages(name, shape):
            stage.add_page(_round_trip(page))
            del page
        stage.commit()
        del stage
        gc.collect()
        used = tracemalloc.get_traced_memory()[0] - before
        count = cache.count(name) or 0
        per[name] = {"objects": count, "bytes": used, "bytes_per_object": used / count if count else 0.0}
    total = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    del cache
    gc.collect()
    return {"total_bytes": total, "resources": per}


def measure_snapshot(shape: ClusterShape, *, large: bool, trace: bool) -> dict[str, Any]:
    """`build_snapshot` time over a filled cache, and with `trace` its transient heap peak."""
    cache = ClusterCache(large=lambda: large)
    fill_cache(cache, shape)
    gc.collect()
    started = time.perf_counter()
    snapshot = cache.build_snapshot(collected_at="2026-12-23T00:00:00Z")
    seconds = time.perf_counter() - started
    objects = len(snapshot.objects)
    del snapshot
    out: dict[str, Any] = {"seconds": seconds, "objects": objects}
    if trace:
        gc.collect()
        tracemalloc.start()
        base = tracemalloc.get_traced_memory()[0]
        snapshot = cache.build_snapshot(collected_at="2026-12-23T00:00:00Z")
        out["peak_bytes_above_cache"] = tracemalloc.get_traced_memory()[1] - base
        del snapshot
        tracemalloc.stop()
    return out


class CountingStore:
    """A metrics store that answers nothing and counts requests and the points they would return."""

    def __init__(self, nodes: int) -> None:
        self.nodes = nodes
        self.requests = 0
        self.points = 0

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        self.requests += 1
        points = int((end - start) // step) + 1
        if "node=~" in expr:
            series = expr.split("node=~", 1)[1].split('"', 2)[1].count("|") + 1
        elif expr.startswith("max(") or "node" not in expr:
            series = 1
        else:
            series = self.nodes
        self.points += series * points
        return []


def measure_queries(
    nodes: int, *, window_seconds: int = 60, rollout_hours: float = 12.0, sample: int = 128
) -> dict[str, Any]:
    """Requests and points per window: the always-on frame, and a watched rollout's frame with the
    mode off (every node over the rollout's span) and on (base frame plus the sample frame)."""
    catalogue = load_catalogue()
    names = [f"node-{i:05d}" for i in range(nodes)]
    base_lookback = 3600 + 2 * window_seconds  # holt-winters and isolation-forest refit hourly
    pre = (30 + 1) * window_seconds
    rollout_lookback = min(int(rollout_hours * 3600) + pre, 24 * 3600)
    out: dict[str, Any] = {"nodes": nodes, "window_seconds": window_seconds, "rollout_hours": rollout_hours}
    now = 1_800_000_000.0
    for label, large, lookback in (
        ("always_on_off", False, base_lookback),
        ("always_on_on", True, base_lookback),
        ("rollout_off", False, rollout_lookback),
    ):
        store = CountingStore(nodes)
        extractor = FeatureExtractor(
            store,
            window_seconds=window_seconds,
            catalogue=catalogue,
            nodes=lambda: names,
            large=functools.partial(bool, large),
        )
        extractor.extract(now - lookback, now)
        out[label] = {"requests": store.requests, "points": store.points}
    store = CountingStore(nodes)
    extractor = FeatureExtractor(
        store, window_seconds=window_seconds, catalogue=catalogue, nodes=lambda: names, large=lambda: True
    )
    extractor.extract(now - base_lookback, now)
    sampled = names[: min(nodes, 2 * sample)]  # a typical union of the median and cohort samples
    features = sorted(catalogue.rollout_features | catalogue.mask_features)
    extractor.extract_sample(now - rollout_lookback, now, nodes=sampled, features=features)
    out["rollout_on"] = {"requests": store.requests, "points": store.points, "sampled_nodes": len(sampled)}
    out["rate_window_seconds"] = rate_window_seconds(window_seconds)
    return out


def _extrapolate(memory: dict[str, Any], full: ClusterShape) -> dict[str, float]:
    counts = full.counts()
    per = {n: r["bytes_per_object"] * counts[n] for n, r in memory["resources"].items()}
    return {**per, "total": sum(per.values())}


def report(shape: ClusterShape, scale: float, *, snapshot: bool, trace_snapshot: bool) -> dict[str, Any]:
    measured = shape.scaled(scale) if scale != 1.0 else shape
    doc: dict[str, Any] = {
        "format": "kubepulse-scale-report/v1",
        "python": platform.python_version(),
        "full_shape": shape.counts(),
        "measured_shape": measured.counts(),
        "scale": scale,
        "method": (
            "tracemalloc heap of ClusterCache after an informer-like list of synthetic objects "
            "(kubepulse.snapshot.synthetic; each page through a JSON round trip); figures for the "
            "full shape are measured per object and multiplied when scale < 1"
        ),
    }
    for mode, large in (("off", False), ("on", True)):
        memory = measure_memory(measured, large=large)
        doc[f"memory_{mode}"] = {**memory, "full_shape_bytes": _extrapolate(memory, shape)}
        if snapshot:
            timing = measure_snapshot(measured, large=large, trace=trace_snapshot)
            factor = 1.0 / scale if scale else 1.0
            timing["full_shape_seconds_linear"] = timing["seconds"] * factor
            if "peak_bytes_above_cache" in timing:
                timing["full_shape_peak_bytes_linear"] = timing["peak_bytes_above_cache"] * factor
            doc[f"snapshot_{mode}"] = timing
    doc["queries"] = measure_queries(shape.nodes)
    return doc


def markdown(doc: dict[str, Any]) -> str:
    lines = [
        f"# Core scale report (scale {doc['scale']}, full shape {doc['full_shape']})",
        "",
        "| Resource | objects (full) | off: B/object | on: B/object | off: MiB (full) | on: MiB (full) |",
        "|---|---|---|---|---|---|",
    ]
    off, on = doc["memory_off"], doc["memory_on"]
    for name, counts in doc["full_shape"].items():
        a, b = off["resources"][name], on["resources"][name]
        lines.append(
            f"| {name} | {counts} | {a['bytes_per_object']:.0f} | {b['bytes_per_object']:.0f} | "
            f"{off['full_shape_bytes'][name] / MIB:.0f} | {on['full_shape_bytes'][name] / MIB:.0f} |"
        )
    total_off, total_on = off["full_shape_bytes"]["total"] / MIB, on["full_shape_bytes"]["total"] / MIB
    lines.append(f"| total | | | | {total_off:.0f} | {total_on:.0f} |")
    for mode in ("off", "on"):
        snap = doc.get(f"snapshot_{mode}")
        if snap:
            peak = snap.get("full_shape_peak_bytes_linear")
            lines.append(
                f"\nSnapshot ({mode}): {snap['seconds']:.2f} s for {snap['objects']} objects measured, "
                f"about {snap['full_shape_seconds_linear']:.0f} s at the full shape"
                + (f", transient peak about {peak / MIB:.0f} MiB" if peak else "")
            )
    q = doc["queries"]
    lines.append("\n| Frame | requests/window | points/window |\n|---|---|---|")
    for label in ("always_on_off", "always_on_on", "rollout_off", "rollout_on"):
        lines.append(f"| {label} | {q[label]['requests']} | {q[label]['points']:,} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m kubepulse.service.scale", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument("--nodes", type=int, default=5000)
    parser.add_argument("--pods", type=int, default=150_000)
    parser.add_argument(
        "--scale", type=float, default=1.0, help="build this fraction and extrapolate (0 < s <= 1)"
    )
    parser.add_argument("--out", help="write the JSON report here (default: markdown summary on stdout only)")
    parser.add_argument("--no-snapshot", action="store_true", help="skip the snapshot timing")
    parser.add_argument("--trace-snapshot", action="store_true", help="also measure the snapshot's heap peak")
    args = parser.parse_args(argv)
    if not 0 < args.scale <= 1 or math.isnan(args.scale):
        parser.error("--scale must be in (0, 1]")
    shape = replace(ClusterShape(), nodes=args.nodes, pods=args.pods)
    doc = report(shape, args.scale, snapshot=not args.no_snapshot, trace_snapshot=args.trace_snapshot)
    if args.out:
        with Path(args.out).open("w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=2, sort_keys=True)
            handle.write("\n")
    sys.stdout.write(markdown(doc))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

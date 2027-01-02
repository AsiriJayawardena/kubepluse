"""Core's scale report: cache memory, snapshot build time and query volume at large-cluster sizes.

    cd core && uv run python -m kubepulse.service.scale [--nodes 5000] [--pods 150000]
        [--scale 0.05] [--out FILE] [--no-snapshot] [--no-map | --map-only]

Builds a synthetic cluster (`snapshot.synthetic`: cloud-sized Nodes and Pods with status,
conditions and full managedFields, Deployments, ReplicaSets, Services, ConfigMaps, Namespaces),
feeds it page by page through `ClusterCache` the way an informer does (each page through a JSON
round trip, so strings are not shared between pages, as with real API answers), and reports, with
large-cluster mode off and on (config.md, "Large-cluster mode (core)"):

- **memory**: the Python heap the cache holds, per resource and per object (tracemalloc: the
  allocations still live after the list; interpreter overhead is not included, so it is a lower
  bound for RSS);
- **snapshot**: the time of each snapshot path, and (with `--trace-snapshot`) its heap peak above
  the cache: `write` (the streamed directory a scheduled snapshot writes, `ClusterCache.write_snapshot`),
  `take` (the same, keeping the reduced objects an UpgradeAssessment analyses) and `build` (in memory
  only, for remediation packs); the snapshots go to a temporary directory that is removed;
- **map**: the time of one build of the cluster map (api.md "Map") and the size of its answer, plain and
  compressed, for the cluster and for the largest clusters of the two closer levels. Some pods crash and
  some nodes are cordoned, so its lists are as long as they get;
- **queries**: requests and points per window of the always-on frame and of a watched rollout's
  frame, through the real `FeatureExtractor` against a counting store that answers nothing.

`--scale` builds that fraction of the cluster and extrapolates linearly per object, for machines
that cannot hold the full size; the report says which figures were measured and which extrapolated.
For `write` the linear figure is an upper bound: its peak is a fixed part (a 1 MiB write buffer, one
object) plus a sort key and a reference per object. Nothing is kept on disk except `--out`.
Generated data is never kept.
"""

from __future__ import annotations

import argparse
import functools
import gc
import json
import math
import platform
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from kubepulse.runtime.features import FeatureExtractor, load_catalogue, rate_window_seconds
from kubepulse.service.cache import ClusterCache
from kubepulse.service.clustermap import MapInputs, build_map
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


def fill_cache(
    cache: ClusterCache,
    shape: ClusterShape,
    names: Iterable[str] = RESOURCES,
    change: Callable[[str, list[dict[str, Any]]], None] | None = None,
) -> None:
    """List every resource of `shape` into `cache`, page by page, as an informer does. `change` may alter
    the objects of a page first."""
    for name in names:
        cache.register(RESOURCES[name])
    for name in names:
        stage = cache.begin_replace(name)
        for page in pages(name, shape):
            objects = _round_trip(page)
            if change is not None:
                change(name, objects)
            stage.add_page(objects)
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


SNAPSHOT_PATHS = ("write", "take", "build")
STAMP = "2026-12-23T00:00:00Z"


def measure_snapshot(shape: ClusterShape, *, large: bool, trace: bool) -> dict[str, Any]:
    """Each snapshot path's time over a filled cache, and with `trace` its transient heap peak.

    Top-level `seconds` and `peak_bytes_above_cache` are the `write` path's (what a scheduled
    snapshot costs); `paths` holds all three."""
    cache = ClusterCache(large=lambda: large)
    fill_cache(cache, shape)
    out: dict[str, Any] = {"paths": {}}
    with tempfile.TemporaryDirectory(prefix="kubepulse-scale-") as tmp:
        runs: dict[str, Callable[[str], Any]] = {
            "write": lambda name: cache.write_snapshot(tmp, name=name, collected_at=STAMP),
            "take": lambda name: cache.write_snapshot(tmp, name=name, collected_at=STAMP, keep=True),
            "build": lambda name: cache.build_snapshot(collected_at=STAMP),
        }
        for path in SNAPSHOT_PATHS:
            gc.collect()
            started = time.perf_counter()
            result = runs[path](f"{path}-timed")
            entry: dict[str, Any] = {"seconds": time.perf_counter() - started}
            if path == "write":
                out["objects"] = result.objects
                out["file_bytes"] = (result.path / "objects.jsonl").stat().st_size
            del result
            if trace:
                gc.collect()
                tracemalloc.start()
                try:
                    result = runs[path](f"{path}-traced")
                    entry["peak_bytes_above_cache"] = tracemalloc.get_traced_memory()[1]
                    del result
                finally:
                    tracemalloc.stop()
            out["paths"][path] = entry
    write = out["paths"]["write"]
    out["seconds"] = write["seconds"]
    if "peak_bytes_above_cache" in write:
        out["peak_bytes_above_cache"] = write["peak_bytes_above_cache"]
    return out


MAP_SHAPES = (ClusterShape(nodes=500, pods=15_000), ClusterShape(nodes=60, pods=1500, namespaces=50))


def _trouble(resource: str, page: list[dict[str, Any]]) -> None:
    """Every 40th pod crashes and every 50th node is cordoned."""
    if resource == "nodes":
        for node in page[::50]:
            node["spec"]["unschedulable"] = True
    elif resource == "pods":
        for pod in page[::40]:
            waiting = {"reason": "CrashLoopBackOff", "message": "back-off 5m0s restarting failed container"}
            pod["status"]["containerStatuses"][0].update(ready=False, state={"waiting": waiting})
            for condition in pod["status"]["conditions"]:
                if condition["type"] in ("Ready", "ContainersReady"):
                    condition.update(status="False", reason="ContainersNotReady")


def measure_map(shape: ClusterShape, *, large: bool) -> dict[str, Any]:
    """One build of the cluster map over a filled cache: its time, and the size of the answer."""
    cache = ClusterCache(large=lambda: large)
    fill_cache(cache, shape, change=_trouble)
    inputs = MapInputs(cache=cache, now=datetime.fromisoformat(STAMP))
    gc.collect()
    started = time.perf_counter()
    answer = build_map(inputs).answer
    return {
        "large": large,
        "nodes": shape.nodes,
        "pods": shape.pods,
        "level": json.loads(answer.body)["level"],
        "seconds": time.perf_counter() - started,
        "bytes": len(answer.body),
        "gzip_bytes": len(answer.compressed),
    }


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


def report(
    shape: ClusterShape,
    scale: float,
    *,
    snapshot: bool,
    trace_snapshot: bool,
    maps: Sequence[ClusterShape] = (),
) -> dict[str, Any]:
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
            for entry in (timing, *timing["paths"].values()):
                entry["full_shape_seconds_linear"] = entry["seconds"] * factor
                if "peak_bytes_above_cache" in entry:
                    entry["full_shape_peak_bytes_linear"] = entry["peak_bytes_above_cache"] * factor
            doc[f"snapshot_{mode}"] = timing
    doc["queries"] = measure_queries(shape.nodes)
    doc["map"] = [measure_map(s, large=large) for s in maps for large in (False, True)]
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
    snaps = [(mode, doc[f"snapshot_{mode}"]) for mode in ("off", "on") if doc.get(f"snapshot_{mode}")]
    if snaps:
        lines.append(
            "\n| Snapshot | objects | s measured | s full (linear) "
            "| peak MiB measured | peak MiB full (linear) |"
        )
        lines.append("|---|---|---|---|---|---|")
    for mode, snap in snaps:
        for path in SNAPSHOT_PATHS:
            entry = snap["paths"][path]
            peak = entry.get("peak_bytes_above_cache")
            full = entry.get("full_shape_peak_bytes_linear")
            lines.append(
                f"| {path} ({mode}) | {snap['objects']} | {entry['seconds']:.2f} | "
                f"{entry['full_shape_seconds_linear']:.0f} | "
                + (
                    f"{peak / MIB:.1f} | {full / MIB:.0f} |"
                    if peak is not None and full is not None
                    else "| |"
                )
            )
    q = doc["queries"]
    lines.append("\n| Frame | requests/window | points/window |\n|---|---|---|")
    for label in ("always_on_off", "always_on_on", "rollout_off", "rollout_on"):
        lines.append(f"| {label} | {q[label]['requests']} | {q[label]['points']:,} |")
    return "\n".join(lines) + "\n" + map_markdown(doc["map"])


def map_markdown(rows: Sequence[dict[str, Any]]) -> str:
    if not rows:
        return ""
    lines = ["\n| Map | nodes | pods | s to build | kB | kB compressed |", "|---|---|---|---|---|---|"]
    for row in rows:
        mode = "on" if row["large"] else "off"
        lines.append(
            f"| {row['level']} ({mode}) | {row['nodes']} | {row['pods']} | {row['seconds']:.2f} | "
            f"{row['bytes'] / 1000:.0f} | {row['gzip_bytes'] / 1000:.0f} |"
        )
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
    parser.add_argument(
        "--trace-snapshot", action="store_true", help="also measure each snapshot path's heap peak"
    )
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--no-map", action="store_true", help="skip the cluster map")
    which.add_argument("--map-only", action="store_true", help="measure only the cluster map, not scaled up")
    parser.add_argument(
        "--large-only",
        action="store_true",
        help="with --map-only: only with large-cluster mode on (the full size needs about 6 GiB with it off)",
    )
    args = parser.parse_args(argv)
    if args.large_only and not args.map_only:
        parser.error("--large-only needs --map-only")
    if not 0 < args.scale <= 1 or math.isnan(args.scale):
        parser.error("--scale must be in (0, 1]")
    shape = replace(ClusterShape(), nodes=args.nodes, pods=args.pods)
    maps = () if args.no_map else (shape.scaled(args.scale), *MAP_SHAPES)
    if args.map_only:
        modes = (True,) if args.large_only else (False, True)
        doc: dict[str, Any] = {"map": [measure_map(s, large=large) for s in maps for large in modes]}
        text = map_markdown(doc["map"])
    else:
        doc = report(
            shape, args.scale, snapshot=not args.no_snapshot, trace_snapshot=args.trace_snapshot, maps=maps
        )
        text = markdown(doc)
    if args.out:
        with Path(args.out).open("w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=2, sort_keys=True)
            handle.write("\n")
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

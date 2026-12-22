"""A synthetic metrics store for the refit scale and golden tests (no cluster, no files).

Every (feature, node, timestamp) has one deterministic value, whatever the query's range, step or
node batch, so a frame extracted at a coarse step or in node batches holds exactly the samples a
single query would have returned. It answers the PromQL of `runtime/features.yaml`:

- in process (`query_range`, a `features.RangeClient`), for fast golden replays;
- over HTTP (`respond`, for `promqlstub.StubStore`), which also records the size of every answer.

Node matchers are understood as the extractor writes them: `node!=""` (every node), `node="x"`
and `node=~"a|b"` (RE2-style alternation, matched in full).
"""

from __future__ import annotations

import json
import math
import re
import threading
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

import numpy as np
import numpy.typing as npt

from kubepulse.service.promql import Series
from promqlstub import Response

STEP: Final = 60
DAY: Final = 86_400

# (a marker in the PromQL text, feature, entity kind); the first marker found wins, so the two
# restart features whose queries also read the restarts counter come before pod_restart_rate.
MARKERS: Final = (
    ("kube_node_status_condition", "node_ready", "node"),
    ('reason="OOMKilled"', "oom_kills_rate", "node"),
    ("max by (node) (increase(kube_pod_container_status_restarts_total", "container_restarts_max", "node"),
    ("kube_pod_container_status_restarts_total", "pod_restart_rate", "node"),
    ("sum by (node) (last_over_time(kube_pod_status_phase", "pending_pods", "node"),
    ("sum(last_over_time(kube_pod_status_phase", "pending_pods", "cluster"),
    ('probe="cross_node_pod"', "probe_cross_node_success", "node"),
    ('probe="dns"', "probe_dns_success", "node"),
    ('probe="large_payload"', "probe_large_payload_success", "node"),
    ("k8s_node_cpu_usage", "cpu_saturation", "node"),
    ("k8s_node_memory_working_set", "memory_pressure", "node"),
    ("kubepulse_upgrade_window", "upgrade_window", "node"),
)
_MATCHER = re.compile(r'node(!=|=~|=)"((?:[^"\\]|\\.)*)"')

Array = npt.NDArray[np.float64]


@dataclass(frozen=True)
class Fault:
    """`feature` of `node` (or the cluster, node "cluster") reads `value` in [start, end)."""

    node: str
    feature: str
    start: float
    end: float
    value: float


def _unquote(text: str) -> str:
    out, escaped = [], False
    for char in text:
        if escaped:
            out.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        else:
            out.append(char)
    return "".join(out)


def _unit(key: int, index: npt.NDArray[np.int64]) -> Array:
    """Uniform [0, 1) per index: a splitmix64 hash, so every value is independent of the query."""
    x = index.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15) + np.uint64(key)
    x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    x = x ^ (x >> np.uint64(31))
    return (x >> np.uint64(11)).astype(np.float64) / float(1 << 53)


@dataclass
class SyntheticStore:
    nodes: Sequence[str]
    data_start: float  # no sample before this time (a store that holds data since then)
    seed: int = 0
    season_seconds: int = DAY  # the period of cpu_saturation's daily cycle
    faults: Sequence[Fault] = ()
    sizes: list[int] = field(default_factory=list)  # bytes of every HTTP answer
    queries: list[tuple[str, float, float, float]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # ------------------------------------------------------------ values

    def values(self, feature: str, entity: str, ts: Array) -> Array:
        key = zlib.crc32(f"{feature}|{entity}|{self.seed}".encode())
        index = np.rint(ts / STEP).astype(np.int64)
        u = _unit(key, index)
        if feature == "node_ready":
            out = np.ones(ts.size)
        elif feature == "pod_restart_rate":
            out = np.where(u > 0.98, 0.5, 0.0)
        elif feature == "container_restarts_max":
            out = np.where(u > 0.98, 1.0, 0.0)  # a restart now and then, below the restart rule
        elif feature == "oom_kills_rate":
            out = np.zeros(ts.size)  # no OOM kill: 0, never a missing row (features.yaml)
        elif feature == "pending_pods":
            out = np.floor(u * 3.0) if entity == "cluster" else np.zeros(ts.size)
        elif feature.startswith("probe_"):
            out = np.clip(0.99 + 0.01 * (u - 0.5), 0.0, 1.0)
        elif feature == "cpu_saturation":
            phase = (zlib.crc32(entity.encode()) % 360) * math.pi / 180.0
            out = 0.3 + 0.05 * np.sin(2.0 * math.pi * ts / self.season_seconds + phase) + 0.01 * (u - 0.5)
        elif feature == "memory_pressure":
            out = 0.5 + 0.01 * (u - 0.5)
        elif feature == "upgrade_window":
            out = np.zeros(ts.size)
        else:  # pragma: no cover - the markers name every feature
            raise KeyError(feature)
        for fault in self.faults:
            if fault.node == entity and fault.feature == feature:
                out = np.where((ts >= fault.start) & (ts < fault.end), fault.value, out)
        return out

    # ------------------------------------------------------------ queries

    def _parse(self, expr: str) -> tuple[str, str, list[str]]:
        found = next(((f, k) for marker, f, k in MARKERS if marker in expr), None)
        if found is None:
            raise ValueError("unknown query")
        feature, kind = found
        if kind == "cluster":
            return feature, kind, ["cluster"]
        match = _MATCHER.search(expr)
        if match is None or (match[1] == "!=" and match[2] == ""):
            return feature, kind, list(self.nodes)
        value = _unquote(match[2])
        if match[1] == "=":
            return feature, kind, [n for n in self.nodes if n == value]
        pattern = re.compile(value)
        return feature, kind, [n for n in self.nodes if pattern.fullmatch(n)]

    def _grid(self, start: float, end: float, step: float) -> Array:
        count = math.floor((end - start) / step + 1e-9) + 1
        grid = start + step * np.arange(max(0, count), dtype=np.float64)
        return grid[grid >= self.data_start]

    def series(
        self, expr: str, start: float, end: float, step: float
    ) -> list[tuple[dict[str, str], Array, Array]]:
        feature, kind, entities = self._parse(expr)
        with self._lock:
            self.queries.append((expr, start, end, step))
        grid = self._grid(start, end, step)
        out = []
        for entity in entities:
            labels = {} if kind == "cluster" else {"node": entity}
            out.append((labels, grid, self.values(feature, entity, grid)))
        return out

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        """`features.RangeClient`, in process."""
        return [
            Series(labels, list(zip(ts.tolist(), values.tolist(), strict=True)))
            for labels, ts, values in self.series(expr, start, end, step)
            if ts.size
        ]

    def respond(self, path: str, params: dict[str, str]) -> Response:
        """`promqlstub.Responder`: a Prometheus range answer, its size recorded."""
        if not path.endswith("/query_range"):
            return 404, b"{}", 0.0
        found = self.series(
            params["query"], float(params["start"]), float(params["end"]), float(params["step"])
        )
        result = [
            {
                "metric": labels,
                "values": [[t, repr(v)] for t, v in zip(ts.tolist(), values.tolist(), strict=True)],
            }
            for labels, ts, values in found
            if ts.size
        ]
        body = json.dumps(
            {"status": "success", "data": {"resultType": "matrix", "result": result}}, separators=(",", ":")
        ).encode()
        with self._lock:
            self.sizes.append(len(body))
        return 200, body, 0.0


def node_names(count: int) -> list[str]:
    """`count` node names like a real cluster's (dots included, so regex escaping matters)."""
    return [f"ip-10-0-{i // 250}-{i % 250}.ec2.internal" for i in range(count)]


def expected_points(nodes: Iterable[str], features: int, seconds: float, step: float) -> int:
    return sum(1 for _ in nodes) * features * (int(seconds // step) + 1)

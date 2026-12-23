"""A probe-only metrics store and NodeReport builders for the NodeReport fallback tests
(data-formats §5, "NodeReport fallback"; service/probereports.py).

S5 on kind (2026-12-23): CoreDNS was broken from 07:38:55 to 07:49:41. Core still reached the store
by the Service's ClusterIP, but the agents' otelcol sidecars could not resolve the store's name and
queued their samples, so the store answered every query without fresh probe samples. Meanwhile the
agents kept writing their NodeReports (`dnsSuccess: 0`) through the API server.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.frame import epoch_seconds
from kubepulse.runtime.types import FeatureFrame
from kubepulse.service.cache import CacheEvent
from kubepulse.service.crds import GROUP, NODE_REPORTS
from kubepulse.service.promql import PromqlError, Series

WINDOW = 60
T0 = 1_797_415_200.0  # 2026-12-16T10:00:00Z, on the 60 s grid
NODES = ("worker-1", "worker-2", "worker-3")
# Runtime feature -> the canary's `probe` label (runtime/features.yaml).
PROBES: Mapping[str, str] = {
    "probe_cross_node_success": "cross_node_pod",
    "probe_dns_success": "dns",
    "probe_large_payload_success": "large_payload",
}


def at(i: int) -> float:
    """The end of window `i` on the grid."""
    return T0 + i * WINDOW


def stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ProbeStore:
    """A `features.RangeClient` that holds only probe ratios: (feature, node) -> {window end: value}.

    Every other query answers an empty matrix, as a store with no samples does. `down` fails every
    query as unavailable (the store unreachable); `failing` features fail with kind `query`.
    """

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], dict[float, float]] = {}
        self.down = False
        self.failing: set[str] = set()
        self.queries = 0

    def put(self, feature: str, nodes: Iterable[str], windows: Iterable[int], value: float) -> None:
        for node in nodes:
            series = self.values.setdefault((feature, node), {})
            for i in windows:
                series[at(i)] = value

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        self.queries += 1
        if self.down:
            raise PromqlError("unavailable", "the metrics store is unreachable")
        found: list[Series] = []
        for feature, probe in PROBES.items():
            if f'probe="{probe}"' not in expr:
                continue
            if feature in self.failing:
                raise PromqlError("query", "the query failed")
            for (name, node), points in sorted(self.values.items()):
                if name != feature:
                    continue
                inside = [
                    (t, v) for t, v in sorted(points.items()) if start <= t <= end and (t - start) % step == 0
                ]
                if inside:
                    found.append(Series(labels={"node": node}, points=inside))
        return found


def report_object(
    node: str,
    reported_at: float,
    *,
    dns: float | None = None,
    large: float | None = None,
    cross: float | None = None,
    raw_reported_at: Any = None,
) -> dict[str, Any]:
    """A NodeReport as the agent writes it (crds.md): absent ratios are left out of `probes`."""
    probes: dict[str, Any] = {}
    for field, value in (("crossNodeSuccess", cross), ("dnsSuccess", dns), ("largePayloadSuccess", large)):
        if value is not None:
            probes[field] = value
    status: dict[str, Any] = {
        "agentVersion": "0.3.0",
        "reportedAt": raw_reported_at if raw_reported_at is not None else stamp(reported_at),
        "conditions": [{"type": "Reporting", "status": "True", "reason": "Ok"}],
    }
    if probes:
        status["probes"] = probes
    return {
        "apiVersion": f"{GROUP}/v1alpha1",
        "kind": "NodeReport",
        "metadata": {"name": node, "uid": f"r-{node}"},
        "status": status,
    }


def report_event(obj: Mapping[str, Any], *, type: str = "MODIFIED", initial: bool = False) -> CacheEvent:
    name = obj["metadata"]["name"]
    return CacheEvent(
        type=type,  # type: ignore[arg-type]
        resource=NODE_REPORTS.name,
        key=f"{GROUP}/NodeReport//{name}",
        obj=obj,
        initial=initial,
    )


class FitSpy(HoltWintersDetector):
    """holt-winters (refit every window, two minutes of history) that records the clean history each
    fit receives from the engine."""

    def __init__(self) -> None:
        super().__init__(
            window_seconds=WINDOW,
            params=HoltWintersParams(
                seasonal_periods=2, min_history_minutes=2, history_hours=1, refit_minutes=1
            ),
        )
        self.seen: list[FeatureFrame] = []

    def fit(self, history: FeatureFrame, *, seed: int, step: int | None = None, stop: Any = None) -> None:
        self.seen.append(history.copy())
        super().fit(history, seed=seed, step=step, stop=stop)


def fitted_points(frame: FeatureFrame, feature: str) -> set[tuple[str, float]]:
    """(node, epoch seconds) of the frame's rows of `feature`."""
    rows = frame[frame["feature"] == feature]
    return set(zip(rows["entity"].tolist(), epoch_seconds(rows).tolist(), strict=True))

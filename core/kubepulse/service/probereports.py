"""The probe ratios of each node's recent NodeReports, for the NodeReport fallback (data-formats §5).

The agents' otelcol sidecars remote-write the probe ratios to the metrics store by its DNS name, so a
cluster DNS outage stops fresh probe samples while the store still answers core (S5, kind,
2026-12-23). The agent writes its `NodeReport` through the API server, which it reaches by address,
and core caches it. `ProbeReports` is a cache listener on every replica (a leader change keeps the
history) that keeps, per node, the `reportedAt` and the three ratios of its recent reports, and
`window_values` turns them into one value per window for the extractor (`features.FallbackSource`):

- A report's ratio holds from its `reportedAt` until the next report, and at most `max_age_seconds`
  after it. The agent writes at once when a ratio moves by more than 0.2 and rewrites a quiet report
  every `agent.reportSeconds` (crds.md "Change plus max age"), so core uses
  `reportSeconds + 2 x heartbeatSeconds`: one missed check of slack. A stale report covers nothing.
- The window's value is the time-weighted mean over the part of (end - span, end] the reports
  cover, and only when they cover at least half of it: one report of a single failed round does not
  read as a window of 0 (the 2026-12-19 probe lesson, data-formats §5 `probe_*_success`).
- An absent ratio (crds.md "Missing sections") covers nothing; a malformed one is treated as absent.

The listener runs on informer threads and `window_values` on the detection loop's worker thread,
so the history sits behind a lock. Everything is in memory and bounded: at most `MAX_PER_NODE`
reports per node, none older than `RETENTION_SECONDS` before the node's newest.
"""

from __future__ import annotations

import bisect
import logging
import math
import sys
import threading
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final

from kubepulse.service.cache import CacheEvent
from kubepulse.service.crds import NODE_REPORTS

log = logging.getLogger(__name__)

SOURCE: Final = "nodereport"
# Runtime feature (runtime/features.yaml) -> NodeReport `status.probes` field (crds.md).
FIELDS: Final[Mapping[str, str]] = {
    "probe_cross_node_success": "crossNodeSuccess",
    "probe_dns_success": "dnsSuccess",
    "probe_large_payload_success": "largePayloadSuccess",
}
FEATURES: Final = tuple(FIELDS)
MIN_COVERAGE: Final = 0.5  # of the window's span
RETENTION_SECONDS: Final = 900.0
MAX_PER_NODE: Final = 128


def max_age_seconds(report_seconds: int, heartbeat_seconds: int) -> float:
    """How long after its `reportedAt` a report's ratios stand for the node (module docstring)."""
    return float(report_seconds + 2 * heartbeat_seconds)


def _ratio(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and 0.0 <= number <= 1.0 else None


def _reported_at(status: Mapping[str, Any]) -> float | None:
    raw = status.get("reportedAt")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def parse_report(obj: Mapping[str, Any]) -> tuple[float, tuple[float | None, ...]] | None:
    """(reportedAt in POSIX seconds, the ratios in `FEATURES` order) of a NodeReport, or None when
    it has no usable `reportedAt`."""
    status = obj.get("status")
    if not isinstance(status, Mapping):
        return None
    at = _reported_at(status)
    if at is None:
        return None
    probes = status.get("probes")
    probes = probes if isinstance(probes, Mapping) else {}
    return at, tuple(_ratio(probes.get(FIELDS[feature])) for feature in FEATURES)


class ProbeReports:
    """Per node, the probe ratios of its recent NodeReports (module docstring). Thread-safe."""

    source = SOURCE
    features: frozenset[str] = frozenset(FEATURES)

    def __init__(self, *, max_age_seconds: float) -> None:
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be above 0")
        self.max_age = float(max_age_seconds)
        self._lock = threading.Lock()
        # node -> (reportedAt times, sorted; ratio tuples, aligned with the times)
        self._reports: dict[str, tuple[list[float], list[tuple[float | None, ...]]]] = {}
        self.malformed = 0  # reports without a usable reportedAt, ignored

    def on_cache_event(self, event: CacheEvent) -> None:
        """Cache listener (informer threads): NodeReport events only."""
        if event.resource != NODE_REPORTS.name:
            return
        metadata = event.obj.get("metadata")
        name = metadata.get("name") if isinstance(metadata, Mapping) else None
        if not isinstance(name, str) or not name:
            return
        if event.type == "DELETED":
            with self._lock:
                self._reports.pop(name, None)
            return
        parsed = parse_report(event.obj)
        if parsed is None:
            with self._lock:
                self.malformed += 1
            return
        at, values = parsed
        with self._lock:
            times, ratios = self._reports.setdefault(sys.intern(name), ([], []))
            index = bisect.bisect_left(times, at)
            if index < len(times) and times[index] == at:
                ratios[index] = values  # the same write seen again (a relist), or a later read of it
            else:
                times.insert(index, at)
                ratios.insert(index, values)
            cut = bisect.bisect_left(times, times[-1] - RETENTION_SECONDS)
            cut = max(cut, len(times) - MAX_PER_NODE)
            if cut > 0:
                del times[:cut]
                del ratios[:cut]

    def nodes(self) -> list[str]:
        with self._lock:
            return sorted(self._reports)

    def window_values(self, end: float, span: float) -> dict[str, dict[str, float]]:
        """feature -> node -> the time-weighted mean of the reported ratio over (end - span, end],
        for the nodes whose reports cover at least half of it (module docstring)."""
        start = end - span
        out: dict[str, dict[str, float]] = {feature: {} for feature in FEATURES}
        if span <= 0:
            return out
        with self._lock:
            # Only the reports that can reach into the window: written in (start - max_age, end].
            history: dict[str, tuple[list[float], list[tuple[float | None, ...]], float]] = {}
            for node, (times, ratios) in self._reports.items():
                lo = bisect.bisect_right(times, start - self.max_age)
                hi = bisect.bisect_right(times, end)
                if lo < hi:
                    nxt = times[hi] if hi < len(times) else math.inf
                    history[node] = (times[lo:hi], ratios[lo:hi], nxt)
        for node, (times, ratios, nxt) in sorted(history.items()):
            covered = [0.0] * len(FEATURES)
            weighted = [0.0] * len(FEATURES)
            for i, at in enumerate(times):
                until = min(times[i + 1] if i + 1 < len(times) else nxt, at + self.max_age)
                overlap = min(until, end) - max(at, start)
                if overlap <= 0:
                    continue
                for j, value in enumerate(ratios[i]):
                    if value is not None:
                        covered[j] += overlap
                        weighted[j] += value * overlap
            for j, feature in enumerate(FEATURES):
                if covered[j] >= MIN_COVERAGE * span:
                    out[feature][node] = round(weighted[j] / covered[j], 6)
        return out

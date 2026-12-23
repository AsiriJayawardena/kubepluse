"""Core's large-cluster mode switch (config.md, "Large-cluster mode (core)").

`off` keeps the small-cluster behaviour everywhere, `on` is on from the start, and `auto` follows
the number of Nodes in core's cache with hysteresis: on when the count reaches the threshold, off
again only when it falls below 90% of it (the agent's rule, `agent/internal/largecluster`), so a
cluster at the threshold does not flip. Under `auto` the mode is off until the first count.

`observe(nodes)` takes a count (core calls it from a cache listener on the `nodes` informer's
thread); listeners added with `on_change` run after a switch, outside the lock, on that thread.
Each replica decides from its own cache. `/readyz` `checks.large_cluster` is `report()` (api.md,
"Readiness"); `kubepulse_core_large_cluster_mode` follows `active`.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any, Final

from kubepulse.service.metrics import LARGE_CLUSTER_MODE
from kubepulse.service.settings import CoreLargeClusterConfig

log = logging.getLogger(__name__)

OFF_FRACTION: Final = 0.9

Listener = Callable[[bool], None]


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts is not None else None


class LargeClusterMode:
    """The mode and its hysteresis. Thread-safe."""

    def __init__(self, config: CoreLargeClusterConfig, *, clock: Callable[[], float] = time.time) -> None:
        self.setting = config.mode
        self.threshold = config.auto_threshold_nodes
        self.sample_nodes = config.sample_nodes
        self._clock = clock
        self._lock = threading.Lock()
        self._listeners: list[Listener] = []
        self._active = config.mode == "on"
        self.nodes: int | None = None
        self.since: float | None = None
        self.switches = 0
        LARGE_CLUSTER_MODE.set(1 if self._active else 0)

    @property
    def threshold_off(self) -> int:
        """The smallest count that keeps an active `auto` mode on: 90% of the threshold, rounded up."""
        return math.ceil(OFF_FRACTION * self.threshold)

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def __call__(self) -> bool:
        return self.active

    def on_change(self, listener: Listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def decide(self, active: bool, nodes: int) -> bool:
        """The `auto` rule: on at the threshold, off below 90% of it."""
        if active:
            return nodes >= OFF_FRACTION * self.threshold
        return nodes >= self.threshold

    def observe(self, nodes: int) -> bool | None:
        """Record a Node count. Returns the new state when the mode switched, else None."""
        with self._lock:
            self.nodes = nodes
            if self.setting != "auto":
                return None
            active = self.decide(self._active, nodes)
            if active == self._active:
                return None
            self._active = active
            self.since = self._clock()
            self.switches += 1
            LARGE_CLUSTER_MODE.set(1 if active else 0)
            listeners = list(self._listeners)
        log.info("large-cluster mode %s at %d nodes", "on" if active else "off", nodes)
        for listener in listeners:
            try:
                listener(active)
            except Exception as exc:  # noqa: BLE001 - one listener must not stop the others
                log.warning("large-cluster mode listener failed (%s)", exc.__class__.__name__)
        return active

    def report(self) -> dict[str, Any]:
        """`checks.large_cluster` (api.md, "Readiness")."""
        with self._lock:
            auto = self.setting == "auto"
            return {
                "mode": self.setting,
                "active": self._active,
                "nodes": self.nodes,
                "threshold_on": self.threshold if auto else None,
                "threshold_off": self.threshold_off if auto else None,
                "since": _iso(self.since),
                "switches": self.switches,
                "sample_nodes": self.sample_nodes,
            }

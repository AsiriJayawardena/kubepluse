"""The fixer's own metrics (api.md, "Self-metrics"). They have their own registry, because the modules
the fixer shares with core register core's metrics in the default one."""

from __future__ import annotations

from collections import Counter as Tally
from collections.abc import Iterable
from typing import Final

from prometheus_client import CollectorRegistry, Counter, Gauge, generate_latest

from kubepulse.fixer.model import IN_HAND, Fix

APPLIED: Final = "applied"
REFUSED: Final = "refused"  # a clear no: nothing was changed
UNCLEAR: Final = "unclear"  # no answer: the fixer looks at the object


class FixerMetrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.writes = Counter(
            "kubepulse_fixer_writes",
            "Changes and undos sent to a target, without dry runs",
            ["kind", "result"],
            registry=self.registry,
        )
        self.undos = Counter(
            "kubepulse_fixer_undo",
            "Ended undos: restored, superseded (someone else had changed the fields) or failed",
            ["result"],
            registry=self.registry,
        )
        self.phase = Gauge(
            "kubepulse_fixer_phase",
            "Fixes that are being written, watched or undone, by phase",
            ["phase"],
            registry=self.registry,
        )
        for result in ("restored", "superseded", "failed"):
            self.undos.labels(result)
        self.show([])

    def show(self, fixes: Iterable[Fix]) -> None:
        phases = Tally(fix.phase for fix in fixes)
        for phase in IN_HAND:
            self.phase.labels(phase).set(phases[phase])

    def text(self) -> bytes:
        return generate_latest(self.registry)

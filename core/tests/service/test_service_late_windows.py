"""Late windows (`service/detections.py`; config.md "The evaluation loop"; data-formats §5 "Late
windows"; api.md "Runtime detections").

S5 (kind, 2026-12-22): core could not reach the metrics store during a DNS outage, 51 of 58
windows were skipped, and the agents' queued samples reached the store after recovery but were
never scored. Covered here with a fake engine and extractor on a 60 s grid:

- windows skipped while the store is down are kept and scored once it answers, oldest first, before
  the current window, each with its own window `ts`, `late: true` and `evaluated_at`;
- a kept window that still finds the store down ends the replay, and the current window is skipped
  without a second round of failing queries;
- the bounds: `maxMinutes` (too old), `maxWindows` (the newest kept), `0` (nothing kept);
- a late window that fails otherwise is dropped, and the rest are still scored;
- a new leader term starts with nothing kept;
- the store's incident input reads late detections by when they were scored.

The recommendation sequence after a replay (real engine, rollout context) is in
test_service_rollouts.py, next to the harness it needs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from kubepulse.runtime.engine import FitPlan
from kubepulse.runtime.frame import align_down, iso
from kubepulse.runtime.types import Detection, DetectorCost, Signal
from kubepulse.service.detections import DetectionLoop
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.promql import PromqlError
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import DetectionFilter, Store

T0 = 1_797_415_200.0  # 2026-12-16T10:00:00Z, on the 60 s grid
WINDOW = 60


def at(i: int) -> float:
    return T0 + i * WINDOW


def counter(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


class WindowEngine:
    """Stands in for `RuntimeEngine`: one detection per window end (the extractor hands it the end),
    and the order in which window ends were scored."""

    def __init__(self) -> None:
        self.scored: list[float] = []
        self.fail_at: set[float] = set()
        self.errors: dict[str, str] = {}
        self.investigate = 0.6
        self.last_fit_step: int | None = None

    def refit_due(self, now: float) -> bool:
        return False

    def history_seconds(self) -> int:
        return 3600

    def lookback_seconds(self) -> int:
        return 3 * WINDOW

    def fit_plan(self, nodes: int) -> FitPlan:
        return FitPlan(WINDOW, (), 0)

    def restore_flags(self, detections: list[dict[str, Any]], now: float) -> int:
        return 0

    def evaluate(self, window: float) -> list[Detection]:
        if window in self.fail_at:
            raise ValueError("a broken window")
        self.scored.append(window)
        return [
            Detection(
                id=f"d_{int(window):016x}",
                ts=iso(window),
                detector="rules",
                mode="baseline",
                entity_kind="node",
                entity="worker-1",
                risk=0.9,
                contributing_signals=(Signal("probe_dns_success", "worker-1", -0.9, 1.0),),
                explanation="probe_dns_success is 0.00 (rule < 0.5)",
            )
        ]

    def costs(self) -> dict[str, DetectorCost]:
        return {}


class Store503:
    """A `features.FrameSource` whose store can go down; returns the aligned window end."""

    def __init__(self) -> None:
        self.down = False
        self.calls: list[float] = []
        self.errors: dict[str, str] = {}

    def extract(
        self,
        start: float,
        end: float,
        *,
        step: int | None = None,
        features: Collection[str] | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> Any:
        self.calls.append(end)
        if self.down:
            raise PromqlError("unavailable", "the metrics store is unreachable")
        return align_down(end, WINDOW)


class Rig:
    def __init__(self, tmp_path: Path, **backfill: int) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        self.store = Store(engine)
        self.engine = WindowEngine()
        self.extractor = Store503()
        self.now = at(0)
        self.published: list[tuple[str, dict[str, Any]]] = []
        runtime = parse_settings(
            {
                "agent": {"enabled": False},
                "collection": {"prometheusUrl": "http://127.0.0.1:9"},
                "intelligence": {
                    "runtime": {
                        "windowSeconds": WINDOW,
                        "detectors": [{"name": "rules"}],
                        "backfill": backfill,
                    }
                },
            }
        ).intelligence.runtime
        self.loop = DetectionLoop(
            runtime,
            store=self.store,
            promql=None,
            heartbeats=HeartbeatTracker(30),
            node_names=lambda: ["worker-1"],
            drain_states=lambda: {},
            publish=lambda event, data: self.published.append((event, dict(data))),
            clock=lambda: self.now,
            engine=self.engine,  # type: ignore[arg-type]
            extractor=self.extractor,
        )

    def window(self, i: int, *, down: bool = False) -> str:
        self.now = at(i)
        self.extractor.down = down
        return asyncio.run(self.loop.run_window())

    def stored(self) -> dict[str, dict[str, Any]]:
        return {d["ts"]: d for d in self.store.list_detections(DetectionFilter(), limit=500).items}

    def close(self) -> None:
        self.loop.close()
        self.store.close()


@pytest.fixture
def rig(tmp_path: Path) -> Any:
    r = Rig(tmp_path)
    yield r
    r.close()


# ---------------------------------------------------------------- skipped, then scored late


def test_skipped_windows_are_scored_late_oldest_first_with_their_own_ts(rig: Rig) -> None:
    late_before = counter("kubepulse_core_detector_windows_total", result="late")
    assert rig.window(0) == "ok"
    for i in (1, 2, 3):
        assert rig.window(i, down=True) == "skipped_metrics_store"
    report = rig.loop.report()
    assert report["backfill"] == {"pending": 3, "oldest": iso(at(1)), "scored": 0}
    assert report["consecutive_failures"] == 3

    assert rig.window(4) == "ok"  # the store is back
    assert rig.engine.scored == [at(i) for i in range(5)]  # the kept windows first, in order
    stored = rig.stored()
    assert sorted(stored) == [iso(at(i)) for i in range(5)]
    for i in (1, 2, 3):  # the window's own ts; scored (evaluated) at window 4
        assert (stored[iso(at(i))]["late"], stored[iso(at(i))]["evaluated_at"]) == (True, iso(at(4)))
    assert (stored[iso(at(0))]["late"], stored[iso(at(0))]["evaluated_at"]) == (False, iso(at(0)))
    assert (stored[iso(at(4))]["late"], stored[iso(at(4))]["evaluated_at"]) == (False, iso(at(4)))
    events = [data for name, data in rig.published if name == "detection.created"]
    assert [(e["ts"], e["late"]) for e in events] == [
        (iso(at(0)), False),
        (iso(at(1)), True),
        (iso(at(2)), True),
        (iso(at(3)), True),
        (iso(at(4)), False),
    ]
    report = rig.loop.report()
    assert report["backfill"] == {"pending": 0, "oldest": None, "scored": 3}
    assert (report["last_result"], report["consecutive_failures"], report["windows"]) == ("ok", 0, 5)
    assert report["last_window_at"] == iso(at(4))  # the current window, never a late one
    assert counter("kubepulse_core_detector_windows_total", result="late") - late_before == 3


def test_a_kept_window_that_still_finds_the_store_down_ends_the_replay(rig: Rig) -> None:
    assert rig.window(1, down=True) == "skipped_metrics_store"
    assert rig.extractor.calls == [at(1)]
    assert rig.window(2, down=True) == "skipped_metrics_store"
    # One request round: the kept window failed, so the current one was not queried as well.
    assert rig.extractor.calls == [at(1), at(1)]
    assert rig.loop.report()["backfill"]["pending"] == 2
    assert rig.loop.consecutive_failures == 2
    assert rig.window(3) == "ok"
    assert rig.engine.scored == [at(1), at(2), at(3)]


def test_a_late_window_that_fails_otherwise_is_dropped_and_the_rest_are_scored(rig: Rig) -> None:
    errors = counter("kubepulse_core_detector_late_windows_dropped_total", reason="error")
    for i in (1, 2, 3):
        rig.window(i, down=True)
    rig.engine.fail_at = {at(2)}
    assert rig.window(4) == "ok"
    assert rig.engine.scored == [at(1), at(3), at(4)]
    assert rig.loop.report()["backfill"] == {"pending": 0, "oldest": None, "scored": 2}
    assert counter("kubepulse_core_detector_late_windows_dropped_total", reason="error") - errors == 1
    rig.engine.fail_at = set()
    rig.window(5)
    assert rig.engine.scored[-1] == at(5)  # never retried
    assert at(2) not in rig.engine.scored


# ---------------------------------------------------------------- bounds


def test_windows_older_than_max_minutes_are_dropped(tmp_path: Path) -> None:
    rig = Rig(tmp_path, maxMinutes=5)
    too_old = counter("kubepulse_core_detector_late_windows_dropped_total", reason="too_old")
    try:
        rig.window(1, down=True)
        rig.window(2, down=True)
        rig.window(3, down=True)
        assert rig.window(7) == "ok"  # 6 min after window 1, 5 after 2, 4 after 3
        assert rig.engine.scored == [at(2), at(3), at(7)]
        assert counter("kubepulse_core_detector_late_windows_dropped_total", reason="too_old") - too_old == 1
        rig.window(8, down=True)
        assert rig.window(30) == "ok"  # 22 minutes later: nothing left to score
        assert rig.engine.scored[-1] == at(30)
        assert at(8) not in rig.engine.scored
    finally:
        rig.close()


def test_at_most_max_windows_are_kept_the_newest(tmp_path: Path) -> None:
    rig = Rig(tmp_path, maxWindows=2)
    capped = counter("kubepulse_core_detector_late_windows_dropped_total", reason="capped")
    try:
        for i in (1, 2, 3, 4):
            rig.window(i, down=True)
        assert rig.loop.report()["backfill"] == {"pending": 2, "oldest": iso(at(3)), "scored": 0}
        assert rig.window(5) == "ok"
        assert rig.engine.scored == [at(3), at(4), at(5)]
        assert counter("kubepulse_core_detector_late_windows_dropped_total", reason="capped") - capped == 2
    finally:
        rig.close()


def test_max_minutes_zero_keeps_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path, maxMinutes=0)
    try:
        rig.window(1, down=True)
        assert rig.loop.report()["backfill"]["pending"] == 0
        assert rig.window(2) == "ok"
        assert rig.engine.scored == [at(2)]
    finally:
        rig.close()


def test_the_backfill_bounds_are_validated() -> None:
    from kubepulse.service.settings import ConfigError

    for bad in ({"maxMinutes": -1}, {"maxMinutes": 1441}, {"maxWindows": 0}, {"maxWindows": 1441}):
        with pytest.raises((ConfigError, ValueError)):
            parse_settings({"intelligence": {"runtime": {"backfill": bad}}})
    for bad_address in ({"mode": "ip"}, {"maxStaleMinutes": 0}, {"maxStaleMinutes": 1441}):
        with pytest.raises((ConfigError, ValueError)):
            parse_settings({"collection": {"storeAddress": bad_address}})


# ---------------------------------------------------------------- leader terms


def test_a_new_term_starts_with_nothing_kept(rig: Rig) -> None:
    rig.window(1, down=True)
    rig.window(2, down=True)
    assert rig.loop.report()["backfill"]["pending"] == 2
    rig.now = at(3)
    rig.extractor.down = False

    async def one_term() -> None:
        task = asyncio.create_task(rig.loop.run())
        deadline = asyncio.get_running_loop().time() + 10
        while at(3) not in rig.engine.scored:
            assert asyncio.get_running_loop().time() < deadline, "the term scored no window"
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(one_term(), timeout=30))
    assert rig.engine.scored == [at(3)]  # the previous term's skipped windows are not scored again
    assert rig.loop.report()["backfill"] == {"pending": 0, "oldest": None, "scored": 0}


# ---------------------------------------------------------------- the incident input


def test_the_incident_input_reads_late_detections_by_when_they_were_scored(rig: Rig) -> None:
    rig.window(0)
    for i in range(1, 8):
        rig.window(i, down=True)
    rig.window(8)
    # Three windows before window 8: only window 8 by `ts`, plus the seven late ones scored at 8.
    recent = rig.store.recent_detections(since_ts=iso(at(5)), min_risk=0.6, limit=100)
    assert sorted(d["ts"] for d in recent) == [iso(at(i)) for i in range(1, 9)]
    assert {d["ts"] for d in recent if not d["late"]} == {iso(at(8))}

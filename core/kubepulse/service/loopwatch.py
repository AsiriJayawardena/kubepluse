"""Event-loop health: lag, a stall watchdog and garbage-collection pauses (core-service skill).

Everything core serves (`/healthz`, `/readyz`, the API, SSE) runs on one asyncio event loop, so
any synchronous work on it, or anything that holds the GIL for long, stalls all of them at once.

- **Lag:** a task sleeps `TICK` seconds over and over and records how late it woke
  (`kubepulse_core_event_loop_lag_seconds`).
- **Watchdog:** a thread checks the task's heartbeat. When the loop has not run for `STALL_AFTER`
  seconds it counts a stall (`kubepulse_core_event_loop_stalls_total`) and logs, once per stall,
  where the loop thread is: code locations only (`path:function:line`, innermost first), never
  variable values, so the log stays free of object content.
- **GC:** collections are timed through `gc.callbacks` (`kubepulse_core_gc_pause_seconds`); one
  that pauses every thread for `STALL_AFTER` seconds or more is logged with its generation.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any, Final

from kubepulse.service.metrics import EVENT_LOOP_LAG, EVENT_LOOP_STALLS, GC_PAUSE

log = logging.getLogger(__name__)

TICK: Final = 0.25
STALL_AFTER: Final = 1.0
STACK_FRAMES: Final = 15
_PATH_ROOTS: Final = ("site-packages/", "kubepulse/", "lib/python")


def _short(filename: str) -> str:
    path = filename.replace("\\", "/")
    for root in _PATH_ROOTS:
        at = path.rfind(root)
        if at != -1:
            return path[at:] if root == "kubepulse/" else path[at + len(root) :]
    return path.rsplit("/", 1)[-1]


def thread_stack(thread_id: int, limit: int = STACK_FRAMES) -> list[str]:
    """Where a thread is, innermost frame first, as `path:function:line` (no source, no values)."""
    frame = sys._current_frames().get(thread_id)  # the documented way to sample another thread
    if frame is None:
        return []
    frames = traceback.extract_stack(frame, limit=limit)
    return [f"{_short(f.filename)}:{f.name}:{f.lineno}" for f in reversed(frames)]


class LoopWatch:
    """Measures the event loop it runs on. `run()` is a task; `stop()` ends the watchdog thread."""

    def __init__(
        self,
        *,
        tick: float = TICK,
        stall_after: float = STALL_AFTER,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tick = tick
        self.stall_after = stall_after
        self._clock = clock
        self._beat = clock()
        self._thread_id: int | None = None
        self._stop = threading.Event()
        self._watchdog: threading.Thread | None = None
        self.max_lag = 0.0
        self.last_stall: list[str] | None = None  # the last stall's stack, for tests and debugging

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        self._thread_id = threading.get_ident()
        self._beat = self._clock()
        self._stop.clear()
        self._watchdog = threading.Thread(target=self._watch, name="loop-watchdog", daemon=True)
        self._watchdog.start()
        try:
            while True:
                due = loop.time() + self.tick
                self._beat = self._clock()
                await asyncio.sleep(self.tick)
                lag = max(0.0, loop.time() - due)
                self.max_lag = max(self.max_lag, lag)
                EVENT_LOOP_LAG.observe(lag)
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        reported = False
        while not self._stop.wait(self.tick):
            blocked = self._clock() - self._beat - self.tick
            if blocked < self.stall_after:
                reported = False
                continue
            if reported or self._thread_id is None:
                continue
            reported = True
            EVENT_LOOP_STALLS.inc()
            where = thread_stack(self._thread_id)
            self.last_stall = where
            log.warning(
                "event loop blocked for %.1fs; the loop thread is at %s",
                blocked,
                " <- ".join(where) or "an unknown location",
            )


# ---------------------------------------------------------------- garbage collection

_gc_started: float | None = None
_gc_installed = False


def _gc_callback(phase: str, info: dict[str, Any]) -> None:
    global _gc_started
    if phase == "start":
        _gc_started = time.perf_counter()
        return
    if _gc_started is None:
        return
    paused = time.perf_counter() - _gc_started
    _gc_started = None
    generation = str(info.get("generation", "?"))
    GC_PAUSE.labels(generation=generation).observe(paused)
    if paused >= STALL_AFTER:
        log.warning("garbage collection (generation %s) paused every thread for %.1fs", generation, paused)


def install_gc_timing() -> None:
    """Time every cyclic collection (once per process)."""
    global _gc_installed
    if not _gc_installed:
        gc.callbacks.append(_gc_callback)
        _gc_installed = True


def uninstall_gc_timing() -> None:
    global _gc_installed
    with contextlib.suppress(ValueError):
        gc.callbacks.remove(_gc_callback)
    _gc_installed = False

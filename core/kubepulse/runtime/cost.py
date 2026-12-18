"""Per-detector cost: CPU seconds, peak RSS and latency per window (detector-plugin skill).

CPU time is the calling thread's (`time.thread_time`), so other core threads (informers, the API)
are not charged to the detector; native threads a library starts on its own are not counted either.
Peak RSS is the process's high-water mark, so it bounds a detector's memory from above.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from kubepulse.runtime.types import DetectorCost

if sys.platform == "win32":  # developer machines; core itself runs on Linux

    def peak_rss_mb() -> float | None:
        """The process's peak working set in MiB, or None when Windows does not say."""
        import ctypes
        from ctypes import wintypes

        class _Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.argtypes = []
        query = kernel32.K32GetProcessMemoryInfo
        query.restype = wintypes.BOOL
        query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
        ok = query(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        return round(counters.PeakWorkingSetSize / 2**20, 1) if ok else None

else:

    def peak_rss_mb() -> float | None:
        """The process's peak resident set size in MiB (`getrusage`)."""
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB, macOS bytes.
        return round(peak / (2**20 if sys.platform == "darwin" else 2**10), 1)


class CostMeter:
    """Accumulates a detector's cost; `measure("score")` wraps one window, `measure("fit")` one fit.

    `clock="process"` charges the whole process's CPU time instead of the calling thread's: for a
    detector whose library computes on its own thread pool (torch with more than one thread). In
    the service that also counts other threads, so it bounds the detector's CPU from above.
    """

    def __init__(self, clock: Literal["thread", "process"] = "thread") -> None:
        self._cost = DetectorCost()
        self._cpu = time.thread_time if clock == "thread" else time.process_time

    @contextmanager
    def measure(self, kind: Literal["score", "fit"]) -> Iterator[None]:
        cpu0, wall0 = self._cpu(), time.perf_counter()
        try:
            yield
        finally:
            cpu = self._cpu() - cpu0
            wall_ms = (time.perf_counter() - wall0) * 1000.0
            c = self._cost
            if kind == "score":
                self._cost = DetectorCost(
                    cpu_seconds=round(cpu, 6),
                    peak_rss_mb=peak_rss_mb(),
                    latency_ms=round(wall_ms, 3),
                    windows=c.windows + 1,
                    fit_cpu_seconds=c.fit_cpu_seconds,
                    fit_latency_ms=c.fit_latency_ms,
                    fits=c.fits,
                )
            else:
                self._cost = DetectorCost(
                    cpu_seconds=c.cpu_seconds,
                    peak_rss_mb=peak_rss_mb(),
                    latency_ms=c.latency_ms,
                    windows=c.windows,
                    fit_cpu_seconds=round(cpu, 6),
                    fit_latency_ms=round(wall_ms, 3),
                    fits=c.fits + 1,
                )

    def snapshot(self) -> DetectorCost:
        return self._cost

"""Run `kubepulse analyze` in this process and report its cost (E1 "Cost").

    cd core && uv run --frozen python ../experiments/e1/costprobe.py METRICS.json -- analyze --snapshot ...

This is a standalone script (standard library plus `kubepulse`), so it runs in core's environment with
nothing from `experiments` on the path. It writes `{exit, import_s, analyze_s, total_s, peak_rss_bytes,
rss_source}` to METRICS.json:

- `import_s`: importing `kubepulse.cli`; `analyze_s`: `kubepulse.cli.main(argv)` (load the snapshot and the
  KB, analyse, write the report); `total_s` = both. Interpreter start-up and `uv run` are outside these and
  are measured by the caller as the process wall time.
- `peak_rss_bytes`: the peak resident set of this process. Windows: `PeakWorkingSetSize` from
  `GetProcessMemoryInfo`; Linux: `ru_maxrss` (KiB) * 1024; macOS: `ru_maxrss` (bytes).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def peak_rss_bytes() -> tuple[int | None, str]:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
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

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        handle = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return int(counters.PeakWorkingSetSize), "win32:PeakWorkingSetSize"
        return None, "win32:GetProcessMemoryInfo failed"
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return int(peak), "getrusage:ru_maxrss(bytes)"
    return int(peak) * 1024, "getrusage:ru_maxrss(KiB)"


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[2] != "--":
        sys.stderr.write("usage: costprobe.py METRICS.json -- <kubepulse arguments>\n")
        return 2
    metrics_path = Path(sys.argv[1])
    argv = sys.argv[3:]
    t0 = time.perf_counter()
    from kubepulse.cli import main as kubepulse_main

    t1 = time.perf_counter()
    code = kubepulse_main(argv)
    t2 = time.perf_counter()
    peak, source = peak_rss_bytes()
    metrics = {
        "exit": code,
        "import_s": round(t1 - t0, 4),
        "analyze_s": round(t2 - t1, 4),
        "total_s": round(t2 - t0, 4),
        "peak_rss_bytes": peak,
        "rss_source": source,
    }
    metrics_path.write_text(json.dumps(metrics, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if code in (0, 3) else code


if __name__ == "__main__":
    raise SystemExit(main())

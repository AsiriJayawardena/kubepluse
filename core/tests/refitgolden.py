"""The small-cluster refit golden (tests/data/runtime/refit-small-cluster.json).

`record()` drives the leader's detection loop (`DetectionLoop._work`, the real engine and extractor)
over a 3-node synthetic cluster for two hours of windows, with three refits and three faults, and
returns what came out: each refit's Holt-Winters metadata and each window's detections. The golden
file was recorded with this module against the code before the refit memory change (HEAD 8d03f8e,
2026-12-17), so `test_runtime_refit_scale.py` checks that the change leaves small clusters exactly
as they were. Regenerate it only for a deliberate behaviour change, and say so in the commit.

Regenerated on 2026-12-20 for two deliberate changes (data-formats §5, "Bad direction" and
"Definition fingerprints"): every Holt-Winters series gained `fingerprint`, and every explanation
gained its direction note (`falling is bad`). A diff of the old and new documents showed nothing
else moved: the same 28 detections with the same ids, risks and signals, and the same refits.

Regenerated again on 2026-12-21 for "No bare selectors" (data-formats §5): the queries of five
features changed, so their fingerprints did. The diff touches only `fingerprint` lines.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any, Final

from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector, HoltWintersParams
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.features import FeatureExtractor, drain_state_provider, heartbeat_provider
from kubepulse.service.detections import DetectionLoop
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.settings import parse_settings
from syntheticstore import Fault, SyntheticStore

from conftest import DATA_DIR

GOLDEN: Final = DATA_DIR / "runtime" / "refit-small-cluster.json"
STEP: Final = 60
T0: Final = 1_765_792_800.0  # 2025-12-15T10:00:00Z
NODES: Final = ("w-a.internal", "w-b.internal", "w-c.internal")
WINDOWS: Final = range(180, 301)  # refits at 180, 240 and 300 (refit_minutes 60)
PARAMS: Final = HoltWintersParams(
    seasonal_periods=60, trend=False, min_history_minutes=60, history_hours=6, refit_minutes=60
)
FAULTS: Final = (
    Fault("w-b.internal", "probe_cross_node_success", T0 + 200 * STEP, T0 + 215 * STEP, 0.5),
    Fault("cluster", "pending_pods", T0 + 230 * STEP, T0 + 236 * STEP, 20.0),
    Fault("w-a.internal", "cpu_saturation", T0 + 260 * STEP, T0 + 270 * STEP, 0.6),
)


class _Reporting:
    state = "reporting"


class _Tracker:
    def status(self, node: str, now: float | None = None) -> _Reporting:
        return _Reporting()


def store() -> SyntheticStore:
    return SyntheticStore(NODES, data_start=T0, seed=7, season_seconds=3600, faults=FAULTS)


def record(windows: range = WINDOWS, **extractor_options: Any) -> dict[str, Any]:
    """Run the scenario over `windows` (a prefix of WINDOWS gives a prefix of the golden);
    `extractor_options` go to the FeatureExtractor (batching tests)."""
    clock = {"now": T0}
    detector = HoltWintersDetector(window_seconds=STEP, params=PARAMS)
    engine = RuntimeEngine([RulesDetector(), detector], window_seconds=STEP, seed=0)
    extractor = FeatureExtractor(
        store(),
        window_seconds=STEP,
        providers={
            "heartbeat": heartbeat_provider(_Tracker(), lambda: NODES),
            "drain_state": drain_state_provider(lambda: dict.fromkeys(NODES, (False, False))),
        },
        clock=lambda: clock["now"],
        **extractor_options,
    )
    settings = parse_settings({"intelligence": {"runtime": {"windowSeconds": STEP}}})
    loop = DetectionLoop(
        settings.intelligence.runtime,
        store=None,  # type: ignore[arg-type] - _work never touches the store
        promql=None,
        heartbeats=HeartbeatTracker(30),
        node_names=lambda: list(NODES),
        drain_states=lambda: {},
        publish=lambda event, data: None,
        engine=engine,
        extractor=extractor,
    )
    refits: dict[str, Any] = {}
    scored: dict[str, Any] = {}
    for i in windows:
        now = T0 + i * STEP
        clock["now"] = now
        outcome = loop._work(now)  # the loop's one window, synchronously
        if outcome.fit_seconds is not None:
            metadata = detector.metadata()
            refits[str(i)] = {"skipped": metadata["skipped"], "series": metadata["series"]}
        scored[str(i)] = outcome.detections
    return {"refits": refits, "windows": scored}


def load() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(GOLDEN.read_text(encoding="utf-8"))
    return document


def differences(got: Any, want: Any, path: str = "") -> list[str]:
    """Where two documents differ. Numbers may differ by 1% (or 0.001): the optimizer behind a fit ends
    a little differently on Linux and on Windows (0.23% at most when measured on 2026-12-27). Names,
    texts, ids and the number of entries must be equal."""
    if isinstance(got, dict) and isinstance(want, dict):
        keys = sorted({*got, *want})
        return [d for k in keys for d in differences(got.get(k), want.get(k), f"{path}/{k}")]
    if isinstance(got, list) and isinstance(want, list) and len(got) == len(want):
        return [
            d for i, pair in enumerate(zip(got, want, strict=True)) for d in differences(*pair, f"{path}/{i}")
        ]
    if type(got) in (int, float) and type(want) in (int, float):
        return [] if math.isclose(got, want, rel_tol=0.01, abs_tol=0.001) else [f"{path}: {got} != {want}"]
    return [] if got == want else [f"{path}: {got!r} != {want!r}"]


def write(document: Mapping[str, Any]) -> None:
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")

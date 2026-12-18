"""Offline replay: score a stored FeatureFrame window by window, as the leader loop would.

ADR-0006 runs Toto and Chronos "offline first", and E2 replays every detector on stored runs without
a cluster (experiment-run skill). `replay` walks a frame on the window grid and, at each window end,
does what `service/detections.py` does with a metrics store:

- when a refit is due: the fit plan for the frame's node count (`RuntimeEngine.fit_plan`), the
  history `[now - history, now]` at the fit step with the plan's features, then `engine.fit`;
- the lookback `[now - lookback, now]` at the window step, then `engine.evaluate`.

The slices are those the extractor would return: start and end aligned down to the step, both
inclusive; at a fit step coarser than the window only the queried features' points on its grid
(provider-backed features keep every sample, as the extractor's provider cache does). So a frame
exported from the store gives the same detections as the live path (`test_runtime_replay.py`).

With a RolloutContext (the final one of a run, e.g. from scenario step events) each window sees
`context_at(ctx, now)`: the steps begun by then, those ending later still open, and the cohorts by
the fault-equivalent rule (a node is upgraded once its `node_upgrade`, `node_replace` or
`cp_upgrade` step has ended). It also gets the recommendation, as the RolloutMonitor loop does.

Cost: every window reports each detector's CPU seconds, latency and the process's peak RSS for that
window, for the detectors that scored it; `summary()` aggregates them (E2's cost per window).

Files (`read_frame`, `write_frame`): JSON Lines (`.jsonl`, `.json`; one row object per line with
`ts` as an ISO 8601 string or POSIX seconds), CSV, or Parquet when pyarrow is installed (it is not
a core dependency). Nothing here touches a cluster or the network.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

import numpy as np
import pandas as pd

from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.frame import (
    COLUMNS,
    align_down,
    empty_frame,
    ensure_normalized,
    epoch_seconds,
    iso,
    normalize,
)
from kubepulse.runtime.rollout import UPGRADE_STEPS, epoch
from kubepulse.runtime.types import Detection, DetectorCost, FeatureFrame, Recommendation, RolloutContext

RUN_IDS: Final = "run_ids"


class ReplayError(ValueError):
    """The frame file cannot be read (format, columns or a missing optional reader)."""


# ---------------------------------------------------------------- files


def read_frame(path: Path) -> FeatureFrame:
    """A normalised FeatureFrame from a JSON Lines, CSV or Parquet file (module docstring)."""
    suffix = path.suffix.lower()
    try:
        if suffix in (".jsonl", ".json", ".ndjson"):
            rows = []
            with path.open(encoding="utf-8") as handle:
                for number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        raise ReplayError(f"line {number} of the frame file is not JSON") from None
            raw = pd.DataFrame(rows, columns=list(COLUMNS)) if rows else empty_frame()
        elif suffix == ".csv":
            raw = pd.read_csv(path)
        elif suffix == ".parquet":
            try:
                raw = pd.read_parquet(path)
            except ImportError:
                raise ReplayError("reading Parquet needs pyarrow, which core does not install") from None
        else:
            raise ReplayError("the frame file must end in .jsonl, .json, .csv or .parquet")
    except OSError as exc:
        raise ReplayError(f"cannot read the frame file ({exc.strerror or exc.__class__.__name__})") from None
    if not raw.empty and "ts" in raw.columns and pd.api.types.is_numeric_dtype(raw["ts"]):
        raw = raw.assign(ts=pd.to_datetime(raw["ts"].astype("float64"), unit="s", utc=True))
    try:
        return normalize(raw)
    except ValueError as exc:
        raise ReplayError(str(exc)) from None


def write_frame(frame: FeatureFrame, path: Path) -> None:
    """Write `frame` as JSON Lines (`ts` ISO 8601 with milliseconds) or Parquet (by suffix)."""
    frame = ensure_normalized(frame)
    if path.suffix.lower() == ".parquet":
        frame.to_parquet(path, index=False)  # needs pyarrow
        return
    seconds = epoch_seconds(frame)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for t, kind, entity, feature, value in zip(
            seconds.tolist(),
            frame["entity_kind"].tolist(),
            frame["entity"].tolist(),
            frame["feature"].tolist(),
            frame["value"].tolist(),
            strict=True,
        ):
            row = {"ts": t, "entity_kind": kind, "entity": entity, "feature": feature, "value": value}
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")


# ---------------------------------------------------------------- rollout context per window


def context_at(ctx: RolloutContext, now: float) -> RolloutContext | None:
    """`ctx` as it was known at `now` (module docstring); None before it started or after it ended."""
    if now < epoch(ctx.started_at) or (ctx.ended_at is not None and now > epoch(ctx.ended_at)):
        return None
    steps = []
    upgraded: set[str] = set()
    for step in ctx.steps:
        if epoch(step.ts_start) > now:
            continue
        ended = step.ts_end is not None and epoch(step.ts_end) <= now
        steps.append(step if ended else replace(step, ts_end=None))
        if ended and step.kind in UPGRADE_STEPS:
            upgraded.add(step.node)
    nodes = [*ctx.cohorts.get("upgraded", ()), *ctx.cohorts.get("pending", ())]
    return replace(
        ctx,
        ended_at=None,
        steps=tuple(steps),
        cohorts={
            "upgraded": tuple(n for n in nodes if n in upgraded),
            "pending": tuple(n for n in nodes if n not in upgraded),
        },
    )


# ---------------------------------------------------------------- replay


@dataclass(frozen=True)
class WindowResult:
    ts: str
    detections: tuple[Detection, ...]
    costs: Mapping[str, DetectorCost]  # the detectors that scored this window
    fitted: tuple[str, ...] = ()
    fit_costs: Mapping[str, DetectorCost] = field(default_factory=dict)
    recommendation: Recommendation | None = None


@dataclass
class ReplayResult:
    windows: list[WindowResult]

    def detections(self) -> list[Detection]:
        return [d for w in self.windows for d in w.detections]

    def summary(self) -> dict[str, dict[str, Any]]:
        """Per detector: windows scored, CPU seconds and latency per window (mean, p95, max), the
        largest peak RSS, and the refits' CPU seconds (total, max)."""
        out: dict[str, dict[str, Any]] = {}
        names = sorted({n for w in self.windows for n in (*w.costs, *w.fit_costs)})
        for name in names:
            scored = [w.costs[name] for w in self.windows if name in w.costs]
            fits = [w.fit_costs[name] for w in self.windows if name in w.fit_costs]
            cpu = np.array([c.cpu_seconds for c in scored]) if scored else np.zeros(0)
            latency = np.array([c.latency_ms for c in scored]) if scored else np.zeros(0)
            rss = [c.peak_rss_mb for c in [*scored, *fits] if c.peak_rss_mb is not None]
            out[name] = {
                "windows": len(scored),
                "cpu_seconds_per_window": _stats(cpu),
                "latency_ms_per_window": _stats(latency),
                "peak_rss_mb": max(rss) if rss else None,
                "fits": len(fits),
                "fit_cpu_seconds_total": round(sum(c.fit_cpu_seconds for c in fits), 6),
                "fit_cpu_seconds_max": round(max((c.fit_cpu_seconds for c in fits), default=0.0), 6),
            }
        return out


def _stats(values: np.ndarray[Any, Any]) -> dict[str, float]:
    if values.size == 0:
        return {"mean": 0.0, "p95": 0.0, "max": 0.0}
    return {
        "mean": round(float(values.mean()), 6),
        "p95": round(float(np.quantile(values, 0.95)), 6),
        "max": round(float(values.max()), 6),
    }


def _slice(frame: FeatureFrame, seconds: np.ndarray[Any, Any], start: float, end: float) -> FeatureFrame:
    keep = (seconds >= start) & (seconds <= end)
    return frame[keep].reset_index(drop=True)


def window_ends(
    frame: FeatureFrame, step: int, start: float | None = None, end: float | None = None
) -> list[float]:
    """The window ends to score: every `step` from `start` (default: the frame's first window) to
    `end` (default: its last), aligned down to the step."""
    seconds = epoch_seconds(ensure_normalized(frame))
    if seconds.size == 0:
        return []
    first = align_down(start if start is not None else float(seconds.min()), step)
    last = align_down(end if end is not None else float(seconds.max()), step)
    count = math.floor((last - first) / step) + 1
    return [first + i * step for i in range(max(0, count))]


def replay(
    frame: FeatureFrame,
    engine: RuntimeEngine,
    *,
    ends: Iterable[float] | None = None,
    ctx: RolloutContext | None = None,
    refit: bool = True,
) -> ReplayResult:
    """Score `frame` at each window end in `ends` (default: every window of the frame) with `engine`
    (module docstring). `frame.attrs["run_ids"]` reaches the models' metadata as their fit runs."""
    frame = ensure_normalized(frame)
    seconds = epoch_seconds(frame)
    run_ids = list(frame.attrs.get(RUN_IDS, []))
    step = engine.window_seconds
    provided = {f.name for f in engine.catalogue.features if f.provider is not None}
    nodes = int(frame.loc[frame["entity_kind"] == "node", "entity"].nunique()) if not frame.empty else 0
    results: list[WindowResult] = []
    windows_before = {name: cost.windows for name, cost in engine.costs().items()}
    fits_before = {name: cost.fits for name, cost in engine.costs().items()}
    for now in ends if ends is not None else window_ends(frame, step):
        context = context_at(ctx, now) if ctx is not None else None
        fitted: list[str] = []
        if refit and engine.refit_due(now):
            plan = engine.fit_plan(nodes)
            history = _slice(
                frame,
                seconds,
                align_down(now - engine.history_seconds(), plan.step),
                align_down(now, plan.step),
            )
            history = history[history["feature"].isin(plan.features)]
            if plan.step != step:
                ts = epoch_seconds(history)
                on_grid = np.mod(ts, plan.step) == 0
                history = history[on_grid | history["feature"].isin(provided).to_numpy()]
            history = history.reset_index(drop=True)
            history.attrs[RUN_IDS] = run_ids
            fitted = engine.fit(history, now=now, ctx=context, step=plan.step)
        lookback = engine.lookback_seconds(context, now)
        window = _slice(frame, seconds, align_down(now - lookback, step), align_down(now, step))
        found = engine.evaluate(window, context)
        recommendation = engine.recommend(context, found) if context is not None else None
        costs = engine.costs()
        scored = {n: c for n, c in costs.items() if c.windows > windows_before.get(n, 0)}
        refitted = {n: c for n, c in costs.items() if c.fits > fits_before.get(n, 0)}
        windows_before = {n: c.windows for n, c in costs.items()}
        fits_before = {n: c.fits for n, c in costs.items()}
        results.append(WindowResult(iso(now), tuple(found), scored, tuple(fitted), refitted, recommendation))
    return ReplayResult(results)

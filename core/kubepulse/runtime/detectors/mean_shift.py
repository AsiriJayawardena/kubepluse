"""Step mode's method, `mean-shift`: did the cluster change when a rollout step began?

data-formats §5, "Step mode". For every rollout feature (`rollout: true` in features.yaml):

- **Cluster series:** the feature's own cluster series when it has one (`pending_pods`), else the
  per-window median over nodes. Nodes inside their own upgrade step (`Spans.upgrade`) are left out:
  they are expected to misbehave. Churn features are also left out while any node is drain-masked,
  as the cluster's `pending_pods` is (drains reschedule pods onto the other nodes).
- **Change points:** the steps' start times, one per time; steps that share a start are one change
  point, named after the step that acts first (`cp_upgrade`, `node_upgrade`, `node_replace`,
  `node_drain`, `node_cordon`, `node_uncordon`).
- **Score** at window end `e` for a change point `s`: reference = the points in
  `(s - preWindows, s]`, at least 5; `m` = their median, `scale = max(1.4826 x MAD, noise_floor)`.
  Signed in the feature's `bad_direction` (`low` or `high` for every rollout feature), so a move in
  the good direction never scores (data-formats §5, "Bad direction"):
  - `z_mean` = the mean of the post-step points within `stepHorizonWindows` of `s`, minus `m`,
    over `scale`: the change began within the horizon;
  - `z_now` = the smaller of the last two post-step points' deviations: it still holds;
  - `score = min(z_mean, z_now)` when both are positive. It needs two post-step windows, so a break
    at the step is found two windows after it, and a one-window dip scores 0.
  - **Onset guard:** when the last reference point already deviates by `ONSET_SIGMAS`, the change
    began before this step and it is not blamed on it.
- **Attribution:** per feature the change point with the highest score (ties: the latest). Risk is
  `risk.sigma_risk(score)`. One cluster detection per window, its `step_id` from its top signal.

No model and no randomness: `fit` does nothing, and the same window gives the same detection.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

import numpy as np
import pandas as pd

from kubepulse.runtime.cost import CostMeter
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, ensure_normalized, epoch_seconds, iso, latest_ts
from kubepulse.runtime.masking import in_spans, rows_by_entity, spans_for
from kubepulse.runtime.risk import Evidence, build_detection, fmt, movement, sigma_risk
from kubepulse.runtime.rollout import RolloutParams, Spans, epoch
from kubepulse.runtime.types import Detection, DetectorCost, FeatureFrame, Mode, RolloutContext, RolloutStep

MAD_TO_SIGMA: Final = 1.4826
MIN_REFERENCE_POINTS: Final = 5
ONSET_SIGMAS: Final = 4.0
CHANGE_POINT_PRIORITY: Final = (
    "cp_upgrade",
    "node_upgrade",
    "node_replace",
    "node_drain",
    "node_cordon",
    "node_uncordon",
)


@dataclass(frozen=True)
class Shift:
    score: float  # in sigmas, bad direction; 0 = nothing
    expected: float  # the reference median
    latest: float
    z_mean: float  # signed in the feature's unit direction
    z_latest: float


def change_points(ctx: RolloutContext, end: float) -> list[tuple[float, RolloutStep]]:
    """One (start, step) per distinct step start at or before `end`, sorted by time."""
    rank = {kind: i for i, kind in enumerate(CHANGE_POINT_PRIORITY)}
    chosen: dict[float, RolloutStep] = {}
    for step in ctx.steps:
        start = epoch(step.ts_start)
        if start > end:
            continue
        current = chosen.get(start)
        key = (rank.get(step.kind, len(rank)), step.node)
        if current is None or key < (rank.get(current.kind, len(rank)), current.node):
            chosen[start] = step
    return sorted(chosen.items(), key=lambda item: item[0])


def robust_scale(reference: FloatArray, floor: float) -> tuple[float, float]:
    """(median, max(1.4826 x MAD, floor)) of `reference`."""
    median = float(np.median(reference))
    return median, max(MAD_TO_SIGMA * float(np.median(np.abs(reference - median))), floor)


class MeanShiftDetector:
    name = "mean-shift"
    modes: frozenset[Mode] = frozenset({"step"})

    def __init__(self, params: RolloutParams | None = None, catalogue: Catalogue | None = None) -> None:
        self.params = params or RolloutParams()
        self.catalogue = catalogue or load_catalogue()
        self._meter = CostMeter()

    def fit(self, history: FeatureFrame, *, seed: int) -> None:
        """No model: the reference is the window before each step."""

    def cost(self) -> DetectorCost:
        return self._meter.snapshot()

    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
        if mode not in self.modes:
            raise ValueError(f"{self.name} does not support mode {mode}")
        with self._meter.measure("score"):
            if ctx is None:
                return []
            return self._score(ensure_normalized(window), ctx)

    # ------------------------------------------------------------ internals

    def _score(self, frame: FeatureFrame, ctx: RolloutContext) -> list[Detection]:
        end = latest_ts(frame)
        if end is None:
            return []
        points = change_points(ctx, end)
        if not points:
            return []
        spans = spans_for(ctx, end, self.params)
        found: list[tuple[Evidence, RolloutStep]] = []
        for feature in sorted(self.catalogue.rollout_features):
            ts, values = self.cluster_series(frame, feature, spans)
            if ts.size == 0 or ts[-1] != end:
                continue  # no value in the latest window: nothing to judge, never imputed
            best: tuple[Shift, float, RolloutStep] | None = None
            for start, step in points:
                shift = self._shift(ts, values, start, feature)
                if shift is None or shift.score <= 0:
                    continue
                if best is None or shift.score >= best[0].score:
                    best = (shift, start, step)
            if best is None:
                continue
            shift, _, step = best
            risk = sigma_risk(shift.score)
            if risk <= 0:
                continue
            phrase = (  # the Greek sigma is deliberate: explanations are read by people
                f"{feature} {movement(shift.latest, shift.expected)} {fmt(shift.latest)} after step "
                f"{step.id} ({step.kind} on {step.node}) (expected {fmt(shift.expected)}; "
                f"{self.catalogue.bad_note(feature)}; {shift.z_mean:+.1f}σ on average since the step, "  # noqa: RUF001
                f"{shift.z_latest:+.1f}σ now)"  # noqa: RUF001
            )
            found.append(
                (
                    Evidence(feature=feature, risk=risk, delta=shift.latest - shift.expected, phrase=phrase),
                    step,
                )
            )
        if not found:
            return []
        top = sorted(found, key=lambda item: (-item[0].risk, item[0].feature))[0][1]
        detection = build_detection(
            detector=self.name,
            mode="step",
            entity_kind="cluster",
            entity="cluster",
            ts=iso(end),
            evidence=[e for e, _ in found],
            lead="changed when a rollout step began",
            rollout_id=ctx.rollout_id,
            step_id=top.id,
        )
        return [detection] if detection is not None else []

    def cluster_series(
        self, frame: FeatureFrame, feature: str, spans: Spans
    ) -> tuple[FloatArray, FloatArray]:
        """The feature's cluster series (module docstring), sorted by time."""
        definition = self.catalogue.get(feature)
        rows = frame[frame["feature"] == feature]
        if "cluster" in definition.queries:
            own = rows[rows["entity_kind"] == "cluster"]
            return epoch_seconds(own), own["value"].to_numpy(dtype=np.float64)
        rows = rows[rows["entity_kind"] == "node"]
        if rows.empty:
            return np.empty(0), np.empty(0)
        ts = epoch_seconds(rows)
        entities = rows["entity"].to_numpy()
        keep = np.ones(ts.shape, dtype=bool)
        if spans.upgrade:  # grouped once: the cost follows the rows, not rows times nodes
            for node, mine in rows_by_entity(entities, np.arange(ts.size)).items():
                node_spans = spans.upgrade.get(node)
                if node_spans:
                    keep[mine] &= ~in_spans(node_spans, ts[mine])
        if feature in self.catalogue.churn_features and spans.any_churn:
            keep &= ~in_spans(spans.any_churn, ts)
        if not keep.any():
            return np.empty(0), np.empty(0)
        medians = pd.Series(rows["value"].to_numpy(dtype=np.float64)[keep]).groupby(ts[keep]).median()
        return medians.index.to_numpy(dtype=np.float64), medians.to_numpy(dtype=np.float64)

    def _shift(self, ts: FloatArray, values: FloatArray, start: float, feature: str) -> Shift | None:
        window = self.params.window_seconds
        reference = values[(ts > start - self.params.pre_windows * window) & (ts <= start)]
        after = ts > start
        post_ts, post = ts[after], values[after]
        if reference.size < MIN_REFERENCE_POINTS or post.size < 2:
            return None
        sign = self.catalogue.bad_sign(feature)
        if sign == 0:
            return None  # `both` is refused on rollout features (one-sided test)
        expected, scale = robust_scale(reference, self.catalogue.noise_floor(feature))
        if sign * (reference[-1] - expected) / scale >= ONSET_SIGMAS:
            return None  # the change began before this step
        onset = post[post_ts <= start + self.params.step_horizon_windows * window]
        if onset.size == 0:
            return None
        mean = float(onset.mean())
        z_mean = sign * (mean - expected) / scale
        z_now = min(sign * (post[-1] - expected) / scale, sign * (post[-2] - expected) / scale)
        score = min(z_mean, z_now) if z_mean > 0 and z_now > 0 else 0.0
        if not math.isfinite(score):
            return None
        return Shift(
            score=score,
            expected=expected,
            latest=float(post[-1]),
            z_mean=(mean - expected) / scale,
            z_latest=(float(post[-1]) - expected) / scale,
        )

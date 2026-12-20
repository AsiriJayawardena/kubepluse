"""Cohort mode's method, `did`: do upgraded nodes behave worse than pending ones now?

data-formats §5, "Cohort mode". Difference-in-differences per rollout feature (`rollout: true`):

- **Per node:** `pre` = the median of its points in `(started_at - preWindows, started_at]` (at
  least 5); a node without them (it joined during the rollout) takes the median `pre` of the nodes
  that have one. `post` = the median of its points in the last `cohortPostWindows` windows after
  its own steps settled (end + grace), at least a majority of them. `delta = post - pre`. A node
  still in its steps (open, or within the grace) is left out of both cohorts. Churn features
  leave out windows in which any node is drain-masked.
- **Spread:** `s = max(1.4826 x MAD of the pending nodes' deltas, noise_floor)`: the pending cohort is
  the control group.
- **Shared-shift guard:** when the pending cohort's median delta is itself at least
  `SHARED_SIGMAS x s` (either direction), the change is cluster-wide (the S1 lesson): cohort mode
  says nothing about this feature and leaves it to step and baseline modes.
- **Cohort statistic:** `T = mean(upgraded deltas) - mean(pending deltas)`, signed in the feature's
  `bad_direction` (`low` or `high` for every rollout feature), so an upgraded cohort that improves
  relative to the pending one never scores (data-formats §5, "Bad direction").
  `z_T = T / (s x sqrt(1/n_u + 1/n_p))`, with a one-sided permutation p-value over node
  labels: every arrangement when there are at most `permutations` of them, else `permutations`
  seeded random arrangements and `p = (1 + count) / (1 + permutations)`.
- **Per upgraded node:** `z_u = (delta_u - median pending delta) / (s x sqrt(1 + 1/n_p))` in the bad
  direction, with the exact rank p-value among itself and the pending nodes. A node is named only
  when `z_u >= MIN_NODE_SIGMAS`.
- **Gates:** a p-value gates its z only when the cluster has enough nodes for it to reach `alpha`
  (`1 / arrangements <= alpha`); in a small cluster (kind: 4 nodes, at least p = 0.25) the z-score
  carries the decision and the explanation shows p.
- **Risk:** `sigma_risk(max(z_u if its gate passes, z_T if its gate passes))`, per named node, one
  detection per node with `step_id` its latest upgrade step.

Seeded: the random arrangements come from `numpy.random.default_rng([seed, crc32(feature), end])`,
so the same window and seed give the same p-value.
"""

from __future__ import annotations

import itertools
import math
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np

from kubepulse.runtime.cost import CostMeter
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, ensure_normalized, iso, latest_ts, series
from kubepulse.runtime.masking import in_spans, spans_for
from kubepulse.runtime.risk import Evidence, build_detection, fmt, sigma_risk
from kubepulse.runtime.rollout import RolloutParams, epoch, upgrade_step_of
from kubepulse.runtime.types import Detection, DetectorCost, FeatureFrame, Mode, RolloutContext

MAD_TO_SIGMA: Final = 1.4826
MIN_REFERENCE_POINTS: Final = 5
SHARED_SIGMAS: Final = 4.0
MIN_NODE_SIGMAS: Final = 2.0
CHUNK: Final = 100


@dataclass(frozen=True)
class Permutation:
    p: float
    arrangements: int  # how many label arrangements exist
    sampled: bool

    @property
    def smallest(self) -> float:
        """The smallest p-value this test can give."""
        return 1.0 / (self.arrangements if not self.sampled else self.arrangements + 1)


def permutation_p(values: FloatArray, treated: int, *, limit: int, rng: np.random.Generator) -> Permutation:
    """One-sided p of `mean(values[:treated]) - mean(values[treated:])` over label arrangements.

    `values` are signed so that larger is a move in the bad direction; the first `treated` are the
    upgraded nodes.
    """
    n = values.size
    total = math.comb(n, treated)
    observed = values[:treated].sum()
    everything = values.sum()

    def statistic(treated_sum: FloatArray | float) -> FloatArray:
        return np.asarray(treated_sum / treated - (everything - treated_sum) / (n - treated))

    threshold = float(statistic(observed)) - 1e-12
    if total <= limit:
        sums = np.array([values[list(c)].sum() for c in itertools.combinations(range(n), treated)])
        count = int((statistic(sums) >= threshold).sum())
        return Permutation(p=count / total, arrangements=total, sampled=False)
    count = 0
    remaining = limit
    while remaining > 0:
        rows = min(CHUNK, remaining)
        picks = np.argpartition(rng.random((rows, n)), treated - 1, axis=1)[:, :treated]
        count += int((statistic(values[picks].sum(axis=1)) >= threshold).sum())
        remaining -= rows
    return Permutation(p=(1 + count) / (1 + limit), arrangements=limit, sampled=True)


class DidDetector:
    name = "did"
    modes: frozenset[Mode] = frozenset({"cohort"})

    def __init__(
        self, params: RolloutParams | None = None, catalogue: Catalogue | None = None, *, seed: int = 0
    ) -> None:
        self.params = params or RolloutParams()
        self.catalogue = catalogue or load_catalogue()
        self.seed = seed
        self._meter = CostMeter()

    def fit(self, history: FeatureFrame, *, seed: int) -> None:
        """No model; the seed drives the permutation test."""
        self.seed = seed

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
        upgraded = tuple(ctx.cohorts.get("upgraded", ()))
        pending = tuple(ctx.cohorts.get("pending", ()))
        if end is None or not upgraded or not pending:
            return []
        evidence: dict[str, list[Evidence]] = {}
        for feature in sorted(self.catalogue.rollout_features):
            for node, item in self._feature(frame, ctx, feature, end, upgraded, pending).items():
                evidence.setdefault(node, []).append(item)
        detections = []
        for node in sorted(evidence):
            step = upgrade_step_of(ctx, node, end)
            found = build_detection(
                detector=self.name,
                mode="cohort",
                entity_kind="node",
                entity=node,
                ts=iso(end),
                evidence=evidence[node],
                lead="is worse than the pending cohort since the rollout began",
                rollout_id=ctx.rollout_id,
                step_id=step.id if step is not None else None,
            )
            if found is not None:
                detections.append(found)
        return detections

    def deltas(self, frame: FeatureFrame, ctx: RolloutContext, feature: str, end: float) -> dict[str, float]:
        """Per eligible node, post minus pre (module docstring); {} when no node has a reference."""
        params = self.params
        window = params.window_seconds
        start = epoch(ctx.started_at)
        spans = spans_for(ctx, end, params)
        churn = feature in self.catalogue.churn_features and bool(spans.any_churn)
        need_post = params.cohort_post_windows // 2 + 1
        pre: dict[str, float] = {}
        post: dict[str, float] = {}
        for (kind, node, _), (ts, values) in series(frame, [feature]).items():
            if kind != "node":
                continue
            if churn:
                keep = ~in_spans(spans.any_churn, ts)
                ts, values = ts[keep], values[keep]
            reference = values[(ts > start - params.pre_windows * window) & (ts <= start)]
            if reference.size >= MIN_REFERENCE_POINTS:
                pre[node] = float(np.median(reference))
            settled = spans.settled.get(node, -math.inf)
            if settled >= end:
                continue  # still in its steps
            low = max(end - params.cohort_post_windows * window, settled)
            recent = values[(ts > low) & (ts <= end)]
            if recent.size >= need_post:
                post[node] = float(np.median(recent))
        if not pre:
            return {}
        fallback = float(np.median(list(pre.values())))
        return {node: post[node] - pre.get(node, fallback) for node in post}

    def _feature(
        self,
        frame: FeatureFrame,
        ctx: RolloutContext,
        feature: str,
        end: float,
        upgraded: Sequence[str],
        pending: Sequence[str],
    ) -> dict[str, Evidence]:
        sign = self.catalogue.bad_sign(feature)
        if sign == 0:
            return {}  # `both` is refused on rollout features (one-sided test)
        delta = self.deltas(frame, ctx, feature, end)
        treated = [n for n in upgraded if n in delta]
        control = [n for n in pending if n in delta]
        if not treated or not control:
            return {}
        d_control = np.array([delta[n] for n in control])
        median_control = float(np.median(d_control))
        spread = MAD_TO_SIGMA * float(np.median(np.abs(d_control - median_control)))
        scale = max(spread, self.catalogue.noise_floor(feature))
        if abs(median_control) / scale >= SHARED_SIGMAS:
            return {}  # the pending cohort moved too: cluster-wide, not cohort-specific
        signed = np.array([sign * delta[n] for n in [*treated, *control]])
        n_u, n_p = len(treated), len(control)
        cohort_t = float(signed[:n_u].mean() - signed[n_u:].mean())
        z_cohort = cohort_t / (scale * math.sqrt(1.0 / n_u + 1.0 / n_p))
        rng = np.random.default_rng([self.seed, zlib.crc32(feature.encode()), int(end)])
        test = permutation_p(signed, n_u, limit=self.params.permutations, rng=rng)
        alpha = self.params.alpha
        cohort_ok = test.p <= alpha or test.smallest > alpha
        signed_control = signed[n_u:]
        node_scale = scale * math.sqrt(1.0 + 1.0 / n_p)
        out: dict[str, Evidence] = {}
        for i, node in enumerate(treated):
            z_node = float((signed[i] - np.median(signed_control)) / node_scale)
            if z_node < MIN_NODE_SIGMAS:
                continue
            rank_p = (1 + int((signed_control >= signed[i]).sum())) / (n_p + 1)
            node_ok = rank_p <= alpha or 1.0 / (n_p + 1) > alpha
            z = max(z_node if node_ok else 0.0, z_cohort if cohort_ok else 0.0)
            risk = sigma_risk(z)
            if risk <= 0:
                continue
            did = delta[node] - median_control
            verb = "fell" if did < 0 else "rose"
            phrase = (  # the Greek sigma is deliberate: explanations are read by people
                f"{feature} {verb} by {fmt(abs(did))} relative to the pending nodes since the rollout "
                f"began ({self.catalogue.bad_note(feature)}; it moved {fmt(delta[node])} against "
                f"{fmt(median_control)} on pending nodes; difference {sign * z_node:+.1f}σ, "  # noqa: RUF001
                f"upgraded cohort {sign * z_cohort:+.1f}σ, "  # noqa: RUF001
                f"permutation p={test.p:.2g} over {n_u + n_p} nodes)"
            )
            out[node] = Evidence(feature=feature, risk=risk, delta=did, phrase=phrase)
        return out

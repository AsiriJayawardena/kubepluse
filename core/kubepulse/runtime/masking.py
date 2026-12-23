"""Drain masking (detector-plugin skill; data-formats §5, "Drain masking inputs").

Drains cause restarts and pending pods by design, and the evicted pods land on other nodes. Before
any detector sees a frame, the pod-churn features (`churn: true` in features.yaml) of **every** node,
and of the cluster, are dropped while a mask input (`upgrade_window`, `drain_state`) is 1 on any
node and for the churn grace after: at least the rate window, `max(120 s, max(2 x windowSeconds,
120 s))` (`drain_grace_seconds`). The mask inputs themselves are removed: they are never scored.

The agent clears its upgrade window 10 minutes after the last reason stops holding
(agent-protocol.md), so on agent nodes the mask already outlasts the grace period.

**During a rollout** (`apply_rollout_mask`, data-formats §5 "Masking during rollouts"), the
RolloutContext's steps mask too, so replays without mask inputs in the frame behave the same:
- the churn features of every node, and of the cluster, from each step's start to its end plus the
  churn grace (open steps: through the window);
- `node_ready` and `agent_silent` of a node inside its own upgrade step (`cp_upgrade`,
  `node_upgrade`, `node_replace`) until the step ends plus `upgrade_grace_seconds`, and at most
  `max_upgrade_mask_seconds` after it began, so a node that never comes back fires again;
- `agent_silent` on every node during a `cp_upgrade` (a single API server restarts).

`drain_drop` and `rollout_drop` return the rows to drop as a boolean array over a normalised frame,
so the engine's fit can combine them with its other exclusions and copy the history once.

**Large-cluster mode** (data-formats §5, "Large-cluster mode"): a sample frame carries each mask
input once for the whole cluster, with entity kind `cluster` (1 while any node's is 1). A cluster
mask row counts like any node's. No catalogue mask has a cluster query, so other frames never hold
one. Per-node work groups the rows by node once (`rows_by_entity`), so its cost grows with the
rows, not with rows times nodes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import numpy as np
import numpy.typing as npt
import pandas as pd

from kubepulse.runtime.features import Catalogue, load_catalogue, rate_window_seconds
from kubepulse.runtime.frame import FloatArray, ensure_normalized, epoch_seconds, latest_ts
from kubepulse.runtime.rollout import RolloutParams, Span, Spans, rollout_spans
from kubepulse.runtime.types import FeatureFrame, RolloutContext

DRAIN_GRACE_SECONDS: Final = 120
UPGRADE_MASKED: Final = ("node_ready", "agent_silent")

BoolArray = npt.NDArray[np.bool_]


def drain_grace_seconds(window_seconds: int) -> int:
    """The churn grace: at least the rate window, so a rate() row never spans the drain's end."""
    return max(DRAIN_GRACE_SECONDS, rate_window_seconds(window_seconds))


def _within(masked: FloatArray, ts: FloatArray, grace: float) -> BoolArray:
    """For each `ts`: is there a masked timestamp in [ts - grace, ts]? `masked` must be sorted."""
    if masked.size == 0 or ts.size == 0:
        return np.zeros(ts.shape, dtype=bool)
    index = np.searchsorted(masked, ts, side="right") - 1
    found = index >= 0
    nearest = masked[np.clip(index, 0, None)]
    return np.asarray(found & (ts - nearest <= grace), dtype=bool)


def rows_by_entity(
    entities: npt.NDArray[np.object_], rows: npt.NDArray[np.intp]
) -> dict[str, npt.NDArray[np.intp]]:
    """`rows` (indices into `entities`) grouped by entity, each group in ascending order."""
    if rows.size == 0:
        return {}
    codes, uniques = pd.factorize(entities[rows])
    order = np.argsort(codes, kind="stable")
    bounds = np.searchsorted(codes[order], np.arange(len(uniques) + 1))
    return {str(name): rows[order[bounds[i] : bounds[i + 1]]] for i, name in enumerate(uniques)}


def masked_nodes(frame: FeatureFrame, catalogue: Catalogue | None = None) -> dict[str, FloatArray]:
    """Per node, the sorted timestamps (POSIX seconds) at which a mask input is 1."""
    catalogue = catalogue or load_catalogue()
    rows = frame[
        frame["feature"].isin(catalogue.mask_features)
        & (frame["entity_kind"] == "node")
        & (frame["value"] >= 0.5)
    ]
    if rows.empty:
        return {}
    ts = epoch_seconds(rows)
    entities = rows["entity"].to_numpy()
    out: dict[str, FloatArray] = {}
    for node in sorted(set(entities.tolist())):
        out[str(node)] = np.unique(ts[entities == node])
    return out


def drain_drop(frame: FeatureFrame, catalogue: Catalogue, *, grace_seconds: float) -> BoolArray:
    """Rows of `frame` (normalised) that drain masking drops: the mask inputs, and every churn row
    within `grace_seconds` after a time at which any node's mask input is 1 (a `cluster` mask row,
    which only large-cluster sample frames hold, stands for every node)."""
    if frame.empty:
        return np.zeros(0, dtype=bool)
    features = frame["feature"]
    is_mask = features.isin(catalogue.mask_features).to_numpy()
    drop = is_mask.copy()  # pandas 3: views are read-only
    values = frame["value"].to_numpy(dtype=np.float64)
    kinds = frame["entity_kind"].to_numpy()
    on = is_mask & ((kinds == "node") | (kinds == "cluster")) & (values >= 0.5)
    if not on.any():
        return drop
    seconds = epoch_seconds(frame)
    any_node = np.unique(seconds[on])
    churn = features.isin(catalogue.churn_features).to_numpy()
    if churn.any():
        drop[churn] |= _within(any_node, seconds[churn], grace_seconds)
    return drop


def apply_drain_mask(
    frame: FeatureFrame, catalogue: Catalogue | None = None, *, grace_seconds: float = DRAIN_GRACE_SECONDS
) -> FeatureFrame:
    """`frame` (normalised) without masked churn rows and without the mask inputs."""
    catalogue = catalogue or load_catalogue()
    frame = ensure_normalized(frame)
    if frame.empty:
        return frame
    drop = drain_drop(frame, catalogue, grace_seconds=grace_seconds)
    if not drop.any():
        return frame
    return frame[~drop].reset_index(drop=True)


def merge_spans(spans: Sequence[Span]) -> tuple[FloatArray, FloatArray]:
    """The union of closed spans as sorted, disjoint (starts, ends)."""
    if not spans:
        empty = np.empty(0, dtype=np.float64)
        return empty, empty
    ordered = sorted(spans)
    starts, ends = [ordered[0][0]], [ordered[0][1]]
    for start, stop in ordered[1:]:
        if start <= ends[-1]:
            ends[-1] = max(ends[-1], stop)
        else:
            starts.append(start)
            ends.append(stop)
    return np.asarray(starts, dtype=np.float64), np.asarray(ends, dtype=np.float64)


def in_spans(spans: Sequence[Span], ts: FloatArray) -> BoolArray:
    """For each `ts`: does a closed span contain it? (One binary search per point.)"""
    if not spans or ts.size == 0:
        return np.zeros(ts.shape, dtype=bool)
    starts, ends = merge_spans(spans)
    index = np.searchsorted(starts, ts, side="right") - 1
    found = index >= 0
    return np.asarray(found & (ts <= ends[np.clip(index, 0, None)]), dtype=bool)


def spans_for(ctx: RolloutContext, end: float, params: RolloutParams | None = None) -> Spans:
    """The rollout's mask and transition spans up to `end` (rollout.Spans)."""
    params = params or RolloutParams()
    return rollout_spans(ctx, end, params, drain_grace=drain_grace_seconds(params.window_seconds))


def rollout_drop(
    frame: FeatureFrame,
    ctx: RolloutContext,
    *,
    params: RolloutParams | None = None,
    catalogue: Catalogue | None = None,
    end: float | None = None,
) -> BoolArray:
    """Rows of `frame` (normalised) that the rollout's steps explain (module docstring)."""
    drop = np.zeros(len(frame), dtype=bool)
    if frame.empty or not ctx.steps:
        return drop
    catalogue = catalogue or load_catalogue()
    end = end if end is not None else latest_ts(frame)
    assert end is not None  # noqa: S101 - the frame is not empty
    spans = spans_for(ctx, end, params)
    ts = epoch_seconds(frame)
    kinds = frame["entity_kind"].to_numpy()
    entities = frame["entity"].to_numpy()
    features = frame["feature"].to_numpy()
    on_node = kinds == "node"
    upgrade_rows = on_node & np.isin(features, UPGRADE_MASKED)
    if spans.upgrade and upgrade_rows.any():
        for node, rows in rows_by_entity(entities, np.flatnonzero(upgrade_rows)).items():
            node_spans = spans.upgrade.get(node)
            if node_spans:
                drop[rows] |= in_spans(node_spans, ts[rows])
    if spans.silent_all:
        rows = on_node & (features == "agent_silent")
        drop[rows] |= in_spans(spans.silent_all, ts[rows])
    churn = np.isin(features, list(catalogue.churn_features))
    if churn.any() and spans.any_churn:
        drop[churn] |= in_spans(spans.any_churn, ts[churn])
    return drop


def apply_rollout_mask(
    frame: FeatureFrame,
    ctx: RolloutContext | None,
    *,
    params: RolloutParams | None = None,
    catalogue: Catalogue | None = None,
    end: float | None = None,
) -> FeatureFrame:
    """`frame` (normalised) without the rows the rollout's steps explain (module docstring).

    `end` (POSIX seconds) is the evaluation time, the frame's latest timestamp by default: open
    steps mask up to it. Without a context the frame is returned unchanged.
    """
    frame = ensure_normalized(frame)
    if ctx is None or frame.empty or not ctx.steps:
        return frame
    drop = rollout_drop(frame, ctx, params=params, catalogue=catalogue, end=end)
    if not drop.any():
        return frame
    return frame[~drop].reset_index(drop=True)

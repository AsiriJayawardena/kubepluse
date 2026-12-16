"""Drain masking (detector-plugin skill; data-formats §5, "Drain masking inputs").

Drains cause restarts and pending pods by design. Before any detector sees a frame, the pod-churn
features (`churn: true` in features.yaml) of a node are dropped while one of its mask inputs
(`upgrade_window`, `drain_state`) is 1 and for `grace_seconds` after (`[cordon, uncordon + 2 min]`).
The cluster-level churn features are dropped while any node is masked. The mask inputs themselves
are removed: they are never scored.

The agent clears its upgrade window 10 minutes after the last reason stops holding
(agent-protocol.md), so on agent nodes the mask already outlasts the grace period.

**During a rollout** (`apply_rollout_mask`, data-formats §5 "Masking during rollouts"), the
RolloutContext's steps mask too, so replays without mask inputs in the frame behave the same:
- a node's churn features from each of its steps' start to its end plus 120 s (open steps: through
  the window), and the cluster's churn features while any node's are masked;
- `node_ready` and `agent_silent` of a node inside its own upgrade step (`cp_upgrade`,
  `node_upgrade`, `node_replace`) until the step ends plus `upgrade_grace_seconds`, and at most
  `max_upgrade_mask_seconds` after it began, so a node that never comes back fires again;
- `agent_silent` on every node during a `cp_upgrade` (a single API server restarts).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import numpy as np

from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, ensure_normalized, epoch_seconds, latest_ts
from kubepulse.runtime.rollout import RolloutParams, Span, Spans, rollout_spans
from kubepulse.runtime.types import FeatureFrame, RolloutContext

DRAIN_GRACE_SECONDS: Final = 120
UPGRADE_MASKED: Final = ("node_ready", "agent_silent")


def _within(masked: FloatArray, ts: FloatArray, grace: float) -> np.ndarray:
    """For each `ts`: is there a masked timestamp in [ts - grace, ts]? `masked` must be sorted."""
    if masked.size == 0 or ts.size == 0:
        return np.zeros(ts.shape, dtype=bool)
    index = np.searchsorted(masked, ts, side="right") - 1
    found = index >= 0
    nearest = masked[np.clip(index, 0, None)]
    return found & (ts - nearest <= grace)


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


def apply_drain_mask(
    frame: FeatureFrame, catalogue: Catalogue | None = None, *, grace_seconds: float = DRAIN_GRACE_SECONDS
) -> FeatureFrame:
    """`frame` (normalised) without masked churn rows and without the mask inputs."""
    catalogue = catalogue or load_catalogue()
    frame = ensure_normalized(frame)
    if frame.empty:
        return frame
    per_node = masked_nodes(frame, catalogue)
    drop = frame["feature"].isin(catalogue.mask_features).to_numpy().copy()  # pandas 3: views are read-only
    if per_node:
        churn = frame["feature"].isin(catalogue.churn_features).to_numpy()
        ts = epoch_seconds(frame)
        kinds = frame["entity_kind"].to_numpy()
        entities = frame["entity"].to_numpy()
        for node, masked in per_node.items():
            rows = churn & (kinds == "node") & (entities == node)
            if rows.any():
                drop[rows] |= _within(masked, ts[rows], grace_seconds)
        any_node = np.unique(np.concatenate(list(per_node.values())))
        cluster_rows = churn & (kinds == "cluster")
        if cluster_rows.any():
            drop[cluster_rows] |= _within(any_node, ts[cluster_rows], grace_seconds)
    return frame[~drop].reset_index(drop=True)


def in_spans(spans: Sequence[Span], ts: FloatArray) -> np.ndarray:
    """For each `ts`: does a closed span contain it?"""
    inside = np.zeros(ts.shape, dtype=bool)
    for start, stop in spans:
        inside |= (ts >= start) & (ts <= stop)
    return inside


def spans_for(ctx: RolloutContext, end: float, params: RolloutParams | None = None) -> Spans:
    """The rollout's mask and transition spans up to `end` (rollout.Spans)."""
    return rollout_spans(ctx, end, params or RolloutParams(), drain_grace=DRAIN_GRACE_SECONDS)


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
    catalogue = catalogue or load_catalogue()
    end = end if end is not None else latest_ts(frame)
    assert end is not None  # noqa: S101 - the frame is not empty
    spans = spans_for(ctx, end, params)
    ts = epoch_seconds(frame)
    kinds = frame["entity_kind"].to_numpy()
    entities = frame["entity"].to_numpy()
    features = frame["feature"].to_numpy()
    on_node = kinds == "node"
    drop = np.zeros(len(frame), dtype=bool)
    upgrade_rows = on_node & np.isin(features, UPGRADE_MASKED)
    for node, node_spans in spans.upgrade.items():
        rows = upgrade_rows & (entities == node)
        if rows.any():
            drop[rows] |= in_spans(node_spans, ts[rows])
    if spans.silent_all:
        rows = on_node & (features == "agent_silent")
        drop[rows] |= in_spans(spans.silent_all, ts[rows])
    churn = np.isin(features, list(catalogue.churn_features))
    for node, node_spans in spans.churn.items():
        rows = churn & on_node & (entities == node)
        if rows.any():
            drop[rows] |= in_spans(node_spans, ts[rows])
    cluster_rows = churn & (kinds == "cluster")
    if cluster_rows.any() and spans.any_churn:
        drop[cluster_rows] |= in_spans(spans.any_churn, ts[cluster_rows])
    return frame[~drop].reset_index(drop=True)

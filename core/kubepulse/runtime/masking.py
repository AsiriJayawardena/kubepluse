"""Drain masking (detector-plugin skill; data-formats §5, "Drain masking inputs").

Drains cause restarts and pending pods by design. Before any detector sees a frame, the pod-churn
features (`churn: true` in features.yaml) of a node are dropped while one of its mask inputs
(`upgrade_window`, `drain_state`) is 1 and for `grace_seconds` after (`[cordon, uncordon + 2 min]`).
The cluster-level churn features are dropped while any node is masked. The mask inputs themselves
are removed: they are never scored.

The agent clears its upgrade window 10 minutes after the last reason stops holding
(agent-protocol.md), so on agent nodes the mask already outlasts the grace period.
"""

from __future__ import annotations

from typing import Final

import numpy as np

from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, ensure_normalized, epoch_seconds
from kubepulse.runtime.types import FeatureFrame

DRAIN_GRACE_SECONDS: Final = 120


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

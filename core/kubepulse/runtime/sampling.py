"""Node samples for step and cohort modes in large-cluster mode (data-formats §5, "Large-cluster mode").

At 5,000 nodes the modes' methods would read every node's rollout features back to before the
rollout began. In core's large-cluster mode they read a sample instead:

- the **median sample** (`mean-shift`): the `size` current nodes first in hash order, a uniform
  sample whose per-window median estimates the cluster's median without favouring a cohort;
- the **cohort sample** (`did`): the `size` pending nodes first in hash order that are not in their
  steps, and `size` upgraded nodes whose steps have settled: the ceil(`size`/2) that settled last
  (ties in hash order), then the rest first in hash order. A cohort with at most `size` eligible
  nodes is taken whole, so the first upgraded nodes are always compared.

The hash order is the first 8 bytes of a BLAKE2b digest of the node name (ties by name): stable
across windows, restarts and replicas, so the same nodes are read window after window and a
detection does not come and go with the sample. Pure: no cluster or store access.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Collection, Iterable
from dataclasses import dataclass

import pandas as pd

from kubepulse.runtime.masking import spans_for
from kubepulse.runtime.rollout import RolloutParams
from kubepulse.runtime.types import FeatureFrame, RolloutContext


def hash_key(node: str) -> tuple[bytes, str]:
    """A node's place in the stable sample order."""
    return hashlib.blake2b(node.encode("utf-8"), digest_size=8).digest(), node


def first_in_hash_order(nodes: Iterable[str], size: int) -> list[str]:
    return sorted(set(nodes), key=hash_key)[: max(0, size)]


@dataclass(frozen=True)
class RolloutSample:
    """The nodes each mode's method reads in one window."""

    median: frozenset[str]  # mean-shift's cluster median
    cohort: frozenset[str]  # did's upgraded and pending nodes

    @property
    def nodes(self) -> tuple[str, ...]:
        """Every node the sample frame needs, sorted."""
        return tuple(sorted(self.median | self.cohort))


def rollout_sample(
    ctx: RolloutContext,
    *,
    end: float,
    size: int,
    params: RolloutParams | None = None,
) -> RolloutSample:
    """The median and cohort samples for the window ending at `end` (module docstring)."""
    params = params or RolloutParams()
    upgraded = set(ctx.cohorts.get("upgraded", ()))
    pending = set(ctx.cohorts.get("pending", ()))
    settled = spans_for(ctx, end, params).settled  # as cohort mode reads it

    def eligible(names: Iterable[str]) -> list[str]:
        return [n for n in names if settled.get(n, -math.inf) < end]

    median = first_in_hash_order(upgraded | pending, size)
    pending_pick = first_in_hash_order(eligible(pending), size)
    ready = eligible(upgraded)
    if len(ready) <= size:
        upgraded_pick = ready
    else:
        recent = sorted(ready, key=lambda n: (-settled.get(n, -math.inf), *hash_key(n)))[
            : math.ceil(size / 2)
        ]
        chosen = set(recent)
        upgraded_pick = recent + first_in_hash_order(
            (n for n in ready if n not in chosen), size - len(recent)
        )
    return RolloutSample(median=frozenset(median), cohort=frozenset(pending_pick) | frozenset(upgraded_pick))


def only_nodes(frame: FeatureFrame, nodes: Collection[str]) -> FeatureFrame:
    """`frame` without the node rows of nodes outside `nodes` (cluster rows stay)."""
    if frame.empty:
        return frame
    keep = (frame["entity_kind"] != "node") | frame["entity"].isin(list(nodes))
    if bool(keep.all()):
        return frame
    out: pd.DataFrame = frame[keep].reset_index(drop=True)
    out.attrs = dict(frame.attrs)
    return out

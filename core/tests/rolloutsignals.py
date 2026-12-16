"""Synthetic rollouts for the rollout-mode tests: healthy clusters, steps, contexts and node histories.

Everything is seeded and on the 60 s grid of `runtimesignals` (window i is at `ts(i)`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace

import numpy as np

from kubepulse.runtime.engine import RuntimeEngine, evaluate
from kubepulse.runtime.frame import iso
from kubepulse.runtime.rollout import NodeListSnapshot, NodeState, RolloutParams
from kubepulse.runtime.types import Detection, Detector, FeatureFrame, RolloutContext, RolloutStep
from runtimesignals import STEP, Array, Key, between, node, noise, probe, ts

NODES = ("cp-1", "w1", "w2", "w3")
PROBES = ("probe_cross_node_success", "probe_dns_success", "probe_large_payload_success")
CLUSTER_PENDING: Key = ("cluster", "cluster", "pending_pods")
LOOKBACK = 120 * STEP  # covers the pre-rollout reference (30 windows) and every step in these tests


def healthy_cluster(n: int, *, nodes: Sequence[str] = NODES, seed: int = 0) -> dict[Key, Array]:
    """`n` windows of a quiet cluster: probes just under 1, Ready, agents reporting, little churn."""
    series: dict[Key, Array] = {}
    for i, name in enumerate(nodes):
        for j, feature in enumerate(PROBES):
            series[node(name, feature)] = probe(n, seed=seed + 100 * i + j)
        series[node(name, "node_ready")] = np.ones(n)
        series[node(name, "agent_silent")] = np.zeros(n)
        series[node(name, "pod_restart_rate")] = np.clip(noise(n, 0.05, seed + 100 * i + 7), 0.0, None)
        series[node(name, "pending_pods")] = np.zeros(n)
    series[CLUSTER_PENDING] = np.zeros(n)
    return series


def step(kind: str, name: str, start: int, end: int | None = None) -> RolloutStep:
    """A step from window `start` to window `end` (None: still open)."""
    return RolloutStep(
        id=f"s_{kind}_{name}_{start}",
        kind=kind,
        node=name,
        ts_start=iso(ts(start)),
        ts_end=iso(ts(end)) if end is not None else None,
    )


def upgrade(name: str, at: int, *, down: int = 0) -> list[RolloutStep]:
    """kubectl drain at `at`, the upgrade from `at + 1` for `down` windows, uncordon right after."""
    up_end = at + 1 + down
    return [
        step("node_cordon", name, at, up_end + 1),
        step("node_drain", name, at, at + 1),
        step("node_upgrade", name, at + 1, up_end),
        step("node_uncordon", name, up_end + 1, up_end + 1),
    ]


def context(
    steps: Iterable[RolloutStep],
    *,
    upgraded: Sequence[str],
    pending: Sequence[str],
    started: int,
    rollout_id: str = "r_test",
) -> RolloutContext:
    ordered = sorted(steps, key=lambda s: (s.ts_start, s.kind, s.node))
    return RolloutContext(
        rollout_id=rollout_id,
        kind="manual",
        from_version="1.33",
        to_version="1.34",
        started_at=iso(ts(started)),
        steps=tuple(ordered),
        cohorts={"upgraded": tuple(upgraded), "pending": tuple(pending)},
    )


def run(
    full: FeatureFrame,
    ctx: RolloutContext | None,
    indices: Iterable[int],
    *,
    detectors: Sequence[Detector],
    params: RolloutParams | None = None,
) -> dict[int, list[Detection]]:
    """`evaluate` at each window over a lookback frame (no fits: for detectors without a model)."""
    return {
        i: evaluate(between(full, ts(i) - LOOKBACK, ts(i)), ctx, detectors=detectors, params=params)
        for i in indices
    }


def replay_rollout(
    eng: RuntimeEngine,
    full: FeatureFrame,
    indices: Iterable[int],
    ctx_at: Callable[[int], RolloutContext | None],
) -> dict[int, tuple[list[Detection], str | None]]:
    """Drive the engine like the RolloutMonitor loop: refit, evaluate with the context, recommend."""
    out: dict[int, tuple[list[Detection], str | None]] = {}
    for i in indices:
        now = ts(i)
        ctx = ctx_at(i)
        if eng.refit_due(now):
            eng.fit(between(full, now - eng.history_seconds(), now), now=now, ctx=ctx)
        found = eng.evaluate(between(full, now - eng.lookback_seconds(ctx, now), now), ctx)
        action = eng.recommend(ctx, found).action if ctx is not None else None
        out[i] = (found, action)
    return out


def of_mode(found: Mapping[int, list[Detection]], mode: str) -> dict[int, list[Detection]]:
    return {i: [d for d in ds if d.mode == mode] for i, ds in found.items()}


# ---------------------------------------------------------------- node histories (rollout context)


def node_state(name: str, version: str = "v1.23.17", **fields: object) -> NodeState:
    return replace(NodeState(name=name, kubelet_version=version, ready=True), **fields)  # type: ignore[arg-type]


def control_plane(name: str, version: str = "v1.23.17") -> NodeState:
    images = tuple(
        (component, f"registry.k8s.io/{component}:{version}")
        for component in ("kube-apiserver", "kube-controller-manager", "kube-scheduler")
    )
    return node_state(name, version, control_plane=True, static_pod_images=images)


class History:
    """Node-list snapshots built by applying changes at window indices."""

    def __init__(self, *nodes: NodeState) -> None:
        self.state: dict[str, NodeState] = {n.name: n for n in nodes}
        self.snapshots: list[NodeListSnapshot] = []

    def at(
        self, i: int, changes: Mapping[str, Mapping[str, object] | NodeState | None] | None = None
    ) -> History:
        """Apply `changes` (node -> fields, a new NodeState, or None to remove it) and snapshot at ts(i)."""
        for name, change in (changes or {}).items():
            if change is None:
                self.state.pop(name, None)
            elif isinstance(change, NodeState):
                self.state[name] = change
            else:
                self.state[name] = replace(self.state[name], **change)  # type: ignore[arg-type]
        self.snapshots.append(NodeListSnapshot(ts(i), tuple(self.state[k] for k in sorted(self.state))))
        return self


def static_images(
    version: str, components: Sequence[str]
) -> Callable[[NodeState], tuple[tuple[str, str], ...]]:
    def apply(state: NodeState) -> tuple[tuple[str, str], ...]:
        current = dict(state.static_pod_images)
        for component in components:
            current[component] = f"registry.k8s.io/{component}:{version}"
        return tuple(sorted(current.items()))

    return apply

"""Runtime formats (docs/specs/data-formats.md §5) and the detector protocol (detector-plugin skill).

A detector is fitted on history (`fit`), scores a window (`score`) in one of its modes, and reports
what that cost (`cost`). Detectors are stateless between `fit` calls except for their model, so
scoring the same window twice gives the same detections.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

import pandas as pd

Mode = Literal["baseline", "cohort", "step"]
EntityKind = Literal["node", "workload", "cluster"]
MODES: tuple[Mode, ...] = ("step", "cohort", "baseline")

# Long format: ts (UTC), entity_kind, entity, feature, value (kubepulse.runtime.frame).
FeatureFrame = pd.DataFrame


@dataclass(frozen=True)
class Signal:
    """One contributing signal: `delta` in the feature's unit, `weight` its share of the evidence.

    `source` names where the signal's value at the detection's window came from when it was not the
    metrics store (`nodereport`: data-formats §5, "NodeReport fallback"); None for the store. The
    §5 document carries it only when set, so documents without it are unchanged.
    """

    feature: str
    entity: str
    delta: float
    weight: float
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "feature": self.feature,
            "entity": self.entity,
            "delta": self.delta,
            "weight": self.weight,
        }
        if self.source is not None:
            doc["source"] = self.source
        return doc


@dataclass(frozen=True)
class Detection:
    """A Detection (§5). `rollout_id` and `step_id` are None for always-on detections."""

    id: str
    ts: str
    detector: str
    mode: Mode
    entity_kind: EntityKind
    entity: str
    risk: float
    contributing_signals: tuple[Signal, ...]
    explanation: str
    rollout_id: str | None = None
    step_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """The §5 JSON shape, keys in spec order."""
        return {
            "id": self.id,
            "ts": self.ts,
            "detector": self.detector,
            "mode": self.mode,
            "entity_kind": self.entity_kind,
            "entity": self.entity,
            "risk": self.risk,
            "contributing_signals": [s.to_dict() for s in self.contributing_signals],
            "explanation": self.explanation,
            "rollout_id": self.rollout_id,
            "step_id": self.step_id,
        }


@dataclass(frozen=True)
class DetectorCost:
    """What a detector cost (detector-plugin skill: cpu_seconds, peak_rss_mb, latency_ms per window).

    `cpu_seconds` and `latency_ms` are for the latest `score` call (one window); `fit_*` for the
    latest `fit`. CPU time is the calling thread's. `peak_rss_mb` is the process's peak resident set
    so far (None where the platform does not report it), so it bounds the detector's memory from above.
    """

    cpu_seconds: float = 0.0
    peak_rss_mb: float | None = None
    latency_ms: float = 0.0
    windows: int = 0
    fit_cpu_seconds: float = 0.0
    fit_latency_ms: float = 0.0
    fits: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_seconds": self.cpu_seconds,
            "peak_rss_mb": self.peak_rss_mb,
            "latency_ms": self.latency_ms,
            "windows": self.windows,
            "fit_cpu_seconds": self.fit_cpu_seconds,
            "fit_latency_ms": self.fit_latency_ms,
            "fits": self.fits,
        }


StepKind = Literal["cp_upgrade", "node_cordon", "node_drain", "node_upgrade", "node_uncordon", "node_replace"]
RolloutKind = Literal["kubeadm", "managed-nodepool", "cluster-api", "manual"]
Action = Literal["continue", "investigate", "pause"]


@dataclass(frozen=True)
class RolloutStep:
    """One step (§5). `ts_end` is None while the step is still going on."""

    id: str
    kind: str  # cp_upgrade | node_cordon | node_drain | node_upgrade | node_uncordon | node_replace
    node: str
    ts_start: str
    ts_end: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "node": self.node,
            "ts_start": self.ts_start,
            "ts_end": self.ts_end,
        }


@dataclass(frozen=True)
class RolloutContext:
    """The RolloutContext (§5), from `kubepulse.runtime.rollout.build_rollout_context`.

    Always-on evaluation passes None. `cohorts` maps `upgraded` and `pending` to node names.
    """

    rollout_id: str
    kind: str  # kubeadm | managed-nodepool | cluster-api | manual
    from_version: str
    to_version: str
    started_at: str
    ended_at: str | None = None
    steps: tuple[RolloutStep, ...] = ()
    cohorts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """The §5 JSON shape, keys in spec order."""
        return {
            "rollout_id": self.rollout_id,
            "kind": self.kind,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "steps": [s.to_dict() for s in self.steps],
            "cohorts": {
                "upgraded": list(self.cohorts.get("upgraded", ())),
                "pending": list(self.cohorts.get("pending", ())),
            },
        }


@dataclass(frozen=True)
class Recommendation:
    """A Recommendation (§5) for one rollout window, after hysteresis.

    `action` is the recommendation; `state` is what this window's risk alone says (the level before
    hysteresis); `since` is when `action` last changed. `reasons` are detection ids.
    """

    rollout_id: str
    ts: str | None
    action: Action
    risk: float
    reasons: tuple[str, ...]
    state: Action
    since: str | None

    def to_dict(self) -> dict[str, Any]:
        """The §5 JSON shape, keys in spec order."""
        return {
            "rollout_id": self.rollout_id,
            "ts": self.ts,
            "action": self.action,
            "risk": self.risk,
            "reasons": list(self.reasons),
            "hysteresis": {"state": self.state, "since": self.since},
        }


class Detector(Protocol):
    """The detector protocol (detector-plugin skill)."""

    name: str
    modes: frozenset[Mode]

    def fit(self, history: FeatureFrame, *, seed: int) -> None: ...

    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]: ...

    def cost(self) -> DetectorCost: ...


class Interrupted(Exception):  # a control-flow signal, not an error
    """A refit or an extraction was stopped by its stop flag (shutdown or leadership loss).

    Nothing was replaced: the previous models stay and the refit is still due.
    """


StopFlag = Callable[[], bool]  # True once the work should stop; checked between queries and series


@runtime_checkable
class Scheduled(Protocol):
    """A detector with a model the leader refits on a schedule (holt-winters; not rules).

    Its `fit` also takes `step` (the fit step in seconds, a multiple of the window; data-formats §5
    "Fit history") and `stop` (a StopFlag checked between series; raises `Interrupted`).
    """

    @property
    def refit_seconds(self) -> int: ...

    @property
    def history_seconds(self) -> int: ...

    @property
    def fit_features(self) -> frozenset[str]:
        """The features `fit` models; the refit extracts only these plus the mask inputs."""
        ...

    def fit_steps(self) -> tuple[int, ...]:
        """The fit steps the detector accepts, finest (the window) first."""
        ...

    def fit(
        self, history: FeatureFrame, *, seed: int, step: int | None = None, stop: StopFlag | None = None
    ) -> None: ...

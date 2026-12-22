"""The `rules` detector: static thresholds, and E2's "static alert rules" baseline.

The thresholds are fixed here and documented in the detector-plugin skill, with their sources:

- `probe_* < 0.5` and `node_ready == 0`: the design's rule list (detector-plugin skill).
- `agent_silent == 1`: crds.md defines silence as a Lease older than its own
  `leaseDurationSeconds` (3 x the effective interval, which large-cluster mode scales).
- `oom_kills_rate > 0`: any OOM kill. The design's rule list, and the condition of
  awesome-prometheus-alerts' "Kubernetes container oom killer" (a restart while the last termination
  reason is `OOMKilled`, at least 1, no `for:`).
- `container_restarts_max >= 3`: one container restarting at least 3 times within the rate window
  (2 minutes at the defaults). UNVERIFIED as a published threshold: the published crash-loop rules
  (kube-prometheus `KubePodCrashLooping`, awesome-prometheus-alerts "Kubernetes pod crash looping")
  read the `CrashLoopBackOff` waiting reason with a `for:` hold, and the older count-based ones do
  not carry over to a rule without `for:` (detector-plugin skill, "`rules` as built"). The count
  comes from the kubelet's documented back-off (10 s, doubling, capped at 300 s): a third restart
  inside 2 minutes needs back-to-back failures, which one reboot or one liveness kill never gives.
- `eviction_failures > 3/5m` joins once its feature exists (data-formats §5, v1 availability).

A rule looks only at the latest window: no `for:` duration and no history. Hysteresis belongs to
the recommendation. Risk follows `risk.rule_risk`: 0.6 at the threshold, 1.0 at `far`, the end of
the feature's range, or for an unbounded count a saturation point (uncalibrated until E2's
calibration): 5 OOM kills per minute on one node, 6 restarts of one container (twice the
threshold).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from kubepulse.runtime.cost import CostMeter
from kubepulse.runtime.frame import ensure_normalized, iso, latest_ts, series
from kubepulse.runtime.risk import Evidence, build_detection, fmt, rule_risk
from kubepulse.runtime.types import Detection, DetectorCost, EntityKind, FeatureFrame, Mode, RolloutContext


@dataclass(frozen=True)
class Rule:
    feature: str
    op: Literal["<", ">", ">="]
    threshold: float
    far: float  # the end of the feature's range on the firing side (or a saturation point): risk 1.0
    text: str  # the rule as documented, for explanations

    def past(self, value: float) -> float | None:
        """How far past the threshold `value` is (0 to 1), or None when the rule does not fire."""
        if self.op == "<":
            if value >= self.threshold:
                return None
            return (self.threshold - value) / (self.threshold - self.far)
        if value < self.threshold or (self.op == ">" and value == self.threshold):
            return None
        return (value - self.threshold) / (self.far - self.threshold)


RULES: Final = (
    Rule("probe_cross_node_success", "<", 0.5, 0.0, "< 0.5"),
    Rule("probe_dns_success", "<", 0.5, 0.0, "< 0.5"),
    Rule("probe_large_payload_success", "<", 0.5, 0.0, "< 0.5"),
    Rule("node_ready", "<", 0.5, 0.0, "== 0"),  # the series is 0 or 1
    Rule("agent_silent", ">", 0.5, 1.0, "== 1"),  # the series is 0 or 1
    Rule("oom_kills_rate", ">", 0.0, 5.0, "> 0, any OOM kill"),
    # >= 3, not > 2: Prometheus' increase() extrapolates, so two restarts can read 2.1.
    Rule("container_restarts_max", ">=", 3.0, 6.0, ">= 3 restarts of one container"),
)


class RulesDetector:
    name = "rules"
    modes: frozenset[Mode] = frozenset({"baseline"})

    def __init__(self, rules: tuple[Rule, ...] = RULES) -> None:
        self.rules: Mapping[str, Rule] = {r.feature: r for r in rules}
        self._meter = CostMeter()

    def fit(self, history: FeatureFrame, *, seed: int) -> None:
        """Static thresholds: nothing to fit."""

    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
        if mode not in self.modes:
            raise ValueError(f"{self.name} does not support mode {mode}")
        with self._meter.measure("score"):
            return self._score(ensure_normalized(window))

    def _score(self, window: FeatureFrame) -> list[Detection]:
        end = latest_ts(window)
        if end is None:
            return []
        stamp = iso(end)
        by_entity: dict[tuple[EntityKind, str], list[Evidence]] = {}
        for (kind, entity, feature), (ts, values) in series(window, self.rules).items():
            if ts[-1] != end:  # no value in the latest window: nothing to judge, never imputed
                continue
            rule = self.rules[feature]
            value = float(values[-1])
            past = rule.past(value)
            if past is None:
                continue
            phrase = f"{feature} is {fmt(value)} (rule {rule.text})"
            key: tuple[EntityKind, str] = (kind, entity)  # type: ignore[assignment]
            by_entity.setdefault(key, []).append(
                Evidence(feature=feature, risk=rule_risk(past), delta=value - rule.threshold, phrase=phrase)
            )
        detections = []
        for (kind, entity), evidence in sorted(by_entity.items()):
            found = build_detection(
                detector=self.name,
                mode="baseline",
                entity_kind=kind,
                entity=entity,
                ts=stamp,
                evidence=evidence,
                lead="breaks static alert rules",
            )
            if found is not None:
                detections.append(found)
        return detections

    def cost(self) -> DetectorCost:
        return self._meter.snapshot()

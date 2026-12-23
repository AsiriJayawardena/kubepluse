"""Risk mapping, contributing signals, explanations and ids for Detections (data-formats §5).

The mappings are the uncalibrated v1 defaults. E2 replaces them with a per-detector empirical-CDF
calibration on control runs (experiment-run skill), so that `investigate` and `pause` mean the same
for every detector.

- `rule_risk`: a rule that fires gives 0.6 + 0.4 x d, d in [0, 1] = how far past the threshold the
  value is, as a fraction of the distance from the threshold to the end of the feature's range.
- `sigma_risk`: piecewise linear through (2, 0), (4, 0.6), (6, 0.8), (10, 1.0) in the sustained
  deviation s (in sigmas): `investigate` (0.6) = 4 sigma for two windows, `pause` (0.8) = 6 sigma.
- `sustained_bad`: the sustained deviation counts only in the feature's `bad_direction`
  (data-formats §5, "Bad direction"): a move in the good direction is never risk.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

import numpy as np

from kubepulse.runtime.frame import FilledRows
from kubepulse.runtime.types import Detection, EntityKind, Mode, Signal

MIN_REPORTED_RISK: Final = 0.3
MAX_SIGNALS: Final = 3
RULE_FLOOR: Final = 0.6
SIGMA_ANCHORS: Final = ((2.0, 0.0), (4.0, 0.6), (6.0, 0.8), (10.0, 1.0))
# Where a filled value came from, for the explanation's second sentence (data-formats §5, Detection).
SOURCE_TEXT: Final = {"nodereport": "the node's NodeReport"}


def rule_risk(past_fraction: float) -> float:
    """Risk of a rule that fires, `past_fraction` of the way from its threshold to the range end."""
    return round(RULE_FLOOR + (1.0 - RULE_FLOOR) * float(np.clip(past_fraction, 0.0, 1.0)), 4)


def sigma_risk(sustained_sigmas: float) -> float:
    """Risk of a sustained standardised deviation (piecewise linear through SIGMA_ANCHORS)."""
    xs = [x for x, _ in SIGMA_ANCHORS]
    ys = [y for _, y in SIGMA_ANCHORS]
    return round(float(np.interp(abs(sustained_sigmas), xs, ys)), 4)


def sustained_bad(z_previous: float, z_last: float, bad_direction: str) -> float:
    """`min(|z_previous|, |z_last|)` when both windows deviate the same way and that way is bad for
    the feature (`low`: both below, `high`: both above, `both`: either), else 0."""
    if bad_direction == "low":
        same_bad_side = z_previous < 0 and z_last < 0
    elif bad_direction == "high":
        same_bad_side = z_previous > 0 and z_last > 0
    else:
        same_bad_side = (z_previous > 0 and z_last > 0) or (z_previous < 0 and z_last < 0)
    return min(abs(z_previous), abs(z_last)) if same_bad_side else 0.0


def movement(value: float, reference: float) -> str:
    """`fell to`, `rose to` or `stayed at`: which way `value` moved from `reference`."""
    return "fell to" if value < reference else "rose to" if value > reference else "stayed at"


def detection_id(detector: str, mode: str, entity_kind: str, entity: str, ts: str) -> str:
    digest = hashlib.sha256("\x00".join((detector, mode, entity_kind, entity, ts)).encode()).hexdigest()
    return f"d_{digest[:16]}"


@dataclass(frozen=True)
class Evidence:
    """One feature's contribution to an entity's detection; `phrase` goes into the explanation."""

    feature: str
    risk: float
    delta: float
    phrase: str


def _subject(entity_kind: EntityKind, entity: str) -> str:
    if entity_kind == "cluster":
        return "The cluster"
    return f"{entity_kind.capitalize()} {entity}"


def build_detection(
    *,
    detector: str,
    mode: Mode,
    entity_kind: EntityKind,
    entity: str,
    ts: str,
    evidence: Sequence[Evidence],
    lead: str,
    rollout_id: str | None = None,
    step_id: str | None = None,
) -> Detection | None:
    """One Detection for an entity from its features' evidence; None when nothing crossed.

    Risk = the largest feature risk. Signals: the top 3 by risk then feature name; weight = the
    feature's risk over the sum of every crossing feature's risk.
    """
    crossing = [e for e in evidence if e.risk > 0]
    if not crossing:
        return None
    ranked = sorted(crossing, key=lambda e: (-e.risk, e.feature))
    total = sum(e.risk for e in ranked)
    top = ranked[:MAX_SIGNALS]
    signals = tuple(
        Signal(feature=e.feature, entity=entity, delta=round(e.delta, 6), weight=round(e.risk / total, 3))
        for e in top
    )
    more = len(ranked) - len(top)
    explanation = f"{_subject(entity_kind, entity)} {lead}: " + "; ".join(e.phrase for e in top)
    explanation += f" (and {more} more)." if more else "."
    return Detection(
        id=detection_id(detector, mode, entity_kind, entity, ts),
        ts=ts,
        detector=detector,
        mode=mode,
        entity_kind=entity_kind,
        entity=entity,
        risk=ranked[0].risk,
        contributing_signals=signals,
        explanation=explanation,
        rollout_id=rollout_id,
        step_id=step_id,
    )


def piecewise_risk(value: float, anchors: Sequence[tuple[float, float]]) -> float:
    """Risk piecewise linear through `anchors` ((x, risk) pairs, x increasing), flat outside them."""
    xs = [x for x, _ in anchors]
    ys = [y for _, y in anchors]
    return round(float(np.interp(value, xs, ys)), 4)


@dataclass(frozen=True)
class Attribution:
    """One feature's share of a detection whose risk comes from the whole entity (multivariate
    detectors): `weight` is given, not derived from a per-feature risk."""

    feature: str
    delta: float
    weight: float
    phrase: str


def entity_detection(
    *,
    detector: str,
    mode: Mode,
    entity_kind: EntityKind,
    entity: str,
    ts: str,
    risk: float,
    attributions: Sequence[Attribution],
    lead: str,
    rollout_id: str | None = None,
    step_id: str | None = None,
) -> Detection:
    """A Detection with an entity-level `risk` and the top 3 attributions by weight (then name)."""
    ranked = sorted(attributions, key=lambda a: (-a.weight, a.feature))
    top = ranked[:MAX_SIGNALS]
    signals = tuple(
        Signal(feature=a.feature, entity=entity, delta=round(a.delta, 6), weight=round(a.weight, 3))
        for a in top
    )
    more = len(ranked) - len(top)
    explanation = f"{_subject(entity_kind, entity)} {lead}: " + "; ".join(a.phrase for a in top)
    explanation += f" (and {more} more)." if more else "."
    return Detection(
        id=detection_id(detector, mode, entity_kind, entity, ts),
        ts=ts,
        detector=detector,
        mode=mode,
        entity_kind=entity_kind,
        entity=entity,
        risk=round(risk, 4),
        contributing_signals=signals,
        explanation=explanation,
        rollout_id=rollout_id,
        step_id=step_id,
    )


def fmt(value: float) -> str:
    """A short number for explanations: 3 significant digits, no exponent for everyday values."""
    return f"{value:.3g}"


def _names(features: Sequence[str]) -> str:
    if len(features) <= 2:
        return " and ".join(features)
    return ", ".join(features[:-1]) + f" and {features[-1]}"


def with_sources(detection: Detection, filled: FilledRows | None) -> Detection:
    """`detection` with `source` on each signal whose value at the detection's window was filled
    (data-formats §5, "NodeReport fallback"), and a fixed sentence naming them after the
    explanation; the detection itself when none was. The id, risk and order are unchanged."""
    if not filled:
        return detection
    at = datetime.fromisoformat(detection.ts.replace("Z", "+00:00")).timestamp()
    signals: list[Signal] = []
    by_source: dict[str, list[str]] = {}
    for signal in detection.contributing_signals:
        source = filled.source((detection.entity_kind, signal.entity, signal.feature), at)
        if source is not None:
            signal = dataclasses.replace(signal, source=source)
            by_source.setdefault(source, []).append(signal.feature)
        signals.append(signal)
    if not by_source:
        return detection
    sentences = [
        f"{_names(features)} came from {SOURCE_TEXT.get(source, source)}: "
        "the metrics store had no sample for this window."
        for source, features in sorted(by_source.items())
    ]
    return dataclasses.replace(
        detection,
        contributing_signals=tuple(signals),
        explanation=" ".join([detection.explanation, *sentences]),
    )

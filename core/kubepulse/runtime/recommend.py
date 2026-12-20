"""Attribution, rollout risk and recommendations with hysteresis (data-formats §5, "Recommendation").

**Attribution (the S8 rule).** Only detections tied to the rollout affect its recommendation:
- step- and cohort-mode detections, which carry `rollout_id` and `step_id` by construction;
- a baseline-mode detection on a node, when the node has an upgrade step (`cp_upgrade`,
  `node_upgrade`, `node_replace`) that started at or before the detection and ended at most
  `stepHorizonWindows` before it (or is still open), and one of its signals is a rollout feature
  moving in its bad direction (`bad_direction` in features.yaml). It gets that step's id.
Every other detection keeps `rollout_id` and `step_id` null. It is still reported (incidents use
it), but it never changes a RolloutMonitor's recommendation.

**Risk.** Per window: the maximum over tied detections of `weight[mode] x risk` (weights
`intelligence.runtime.rollout.weights`: step 1.0, cohort 1.0, baseline 0.75), 0 when none is tied.
The level is `pause` at or above `thresholds.pause`, `investigate` at or above
`thresholds.investigate`, else `continue`.

**Hysteresis.** The action rises to the highest level that each of the last `raiseWindows`
windows reached, and falls, once each of the last `clearWindows` windows was below it, to the
highest level among them. `reasons` are the ids of this window's tied detections at or above
`investigate` (weighted), strongest first; while the action holds above `continue` without
them, the reasons that raised it are kept.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.rollout import UPGRADE_STEPS, RolloutParams, epoch
from kubepulse.runtime.types import Action, Detection, Recommendation, RolloutContext

LEVELS: Final[tuple[Action, ...]] = ("continue", "investigate", "pause")
_RANK: Final = {level: i for i, level in enumerate(LEVELS)}


def _bad_rollout_move(catalogue: Catalogue, feature: str, delta: float) -> bool:
    return feature in catalogue.rollout_features and catalogue.is_bad(feature, delta)


def attribute(
    detections: Iterable[Detection],
    ctx: RolloutContext,
    *,
    params: RolloutParams | None = None,
    catalogue: Catalogue | None = None,
) -> list[Detection]:
    """The detections with `rollout_id` and `step_id` set on those tied to `ctx` (module docstring)."""
    params = params or RolloutParams()
    catalogue = catalogue or load_catalogue()
    horizon = params.step_horizon_windows * params.window_seconds
    upgrades: dict[str, list[tuple[float, float | None, str]]] = {}
    for step in ctx.steps:
        if step.kind in UPGRADE_STEPS:
            stop = epoch(step.ts_end) if step.ts_end is not None else None
            upgrades.setdefault(step.node, []).append((epoch(step.ts_start), stop, step.id))
    out = []
    for detection in detections:
        if detection.mode != "baseline":
            out.append(detection if detection.rollout_id else replace(detection, rollout_id=ctx.rollout_id))
            continue
        tied = None
        if detection.entity_kind == "node" and any(
            _bad_rollout_move(catalogue, s.feature, s.delta) for s in detection.contributing_signals
        ):
            at = epoch(detection.ts)
            for start, stop, step_id in sorted(upgrades.get(detection.entity, ())):
                if start <= at and (stop is None or at <= stop + horizon):
                    tied = step_id  # the latest matching step wins
        out.append(replace(detection, rollout_id=ctx.rollout_id, step_id=tied) if tied else detection)
    return out


def rollout_risk(
    detections: Iterable[Detection], rollout_id: str, weights: Mapping[str, float]
) -> tuple[float, list[tuple[float, Detection]]]:
    """(window risk, [(weighted risk, detection)] strongest first) over detections tied to the rollout."""
    ranked = sorted(
        (
            (round(float(weights.get(d.mode, 0.0)) * d.risk, 4), d)
            for d in detections
            if d.rollout_id == rollout_id
        ),
        key=lambda item: (-item[0], item[1].id),
    )
    return (ranked[0][0] if ranked else 0.0), ranked


def level_of(risk: float, *, investigate: float, pause: float) -> Action:
    if risk >= pause:
        return "pause"
    if risk >= investigate:
        return "investigate"
    return "continue"


@dataclass(frozen=True)
class HysteresisState:
    """What the hysteresis remembers between windows; persist it to survive a leader change."""

    action: Action = "continue"
    since: str | None = None
    levels: tuple[Action, ...] = ()  # the latest raw levels, newest last
    reasons: tuple[str, ...] = ()


def advance(
    state: HysteresisState,
    level: Action,
    reasons: Sequence[str],
    ts: str | None,
    *,
    raise_windows: int,
    clear_windows: int,
) -> HysteresisState:
    """The state after one more window at raw `level` (module docstring). Pure."""
    levels = (*state.levels, level)[-max(raise_windows, clear_windows) :]
    action = state.action
    if len(levels) >= raise_windows:
        held = min(levels[-raise_windows:], key=_RANK.__getitem__)
        if _RANK[held] > _RANK[action]:
            action = held
    if action == state.action and len(levels) >= clear_windows:
        recent = max(levels[-clear_windows:], key=_RANK.__getitem__)
        if _RANK[recent] < _RANK[action]:
            action = recent
    since = ts if action != state.action or state.since is None else state.since
    if action == "continue":
        kept: tuple[str, ...] = ()
    else:
        kept = tuple(reasons) or state.reasons
    return HysteresisState(action=action, since=since, levels=levels, reasons=kept)


class Recommender:
    """Hysteresis per rollout. Call `update` once per window from one thread (the monitor loop)."""

    def __init__(
        self,
        *,
        investigate: float = 0.6,
        pause: float = 0.8,
        raise_windows: int = 2,
        clear_windows: int = 5,
        weights: Mapping[str, float] | None = None,
    ) -> None:
        self.investigate = investigate
        self.pause = pause
        self.raise_windows = raise_windows
        self.clear_windows = clear_windows
        self.weights = dict(weights) if weights is not None else dict(RolloutParams().weights)
        self._states: dict[str, HysteresisState] = {}

    def state(self, rollout_id: str) -> HysteresisState:
        return self._states.get(rollout_id, HysteresisState())

    def restore(self, rollout_id: str, state: HysteresisState) -> None:
        self._states[rollout_id] = state

    def forget(self, rollout_id: str) -> None:
        self._states.pop(rollout_id, None)

    def update(
        self, ctx: RolloutContext, detections: Iterable[Detection], ts: str | None = None
    ) -> Recommendation:
        """The recommendation for this window. `ts` defaults to the newest detection's window."""
        found = list(detections)
        if ts is None and found:
            ts = max(d.ts for d in found)
        risk, ranked = rollout_risk(found, ctx.rollout_id, self.weights)
        level = level_of(risk, investigate=self.investigate, pause=self.pause)
        reasons = [d.id for weighted, d in ranked if weighted >= self.investigate]
        state = advance(
            self.state(ctx.rollout_id),
            level,
            reasons,
            ts,
            raise_windows=self.raise_windows,
            clear_windows=self.clear_windows,
        )
        self._states[ctx.rollout_id] = state
        return Recommendation(
            rollout_id=ctx.rollout_id,
            ts=ts,
            action=state.action,
            risk=risk,
            reasons=state.reasons,
            state=level,
            since=state.since,
        )

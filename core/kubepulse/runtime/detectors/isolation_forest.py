"""The `isolation-forest` detector: baseline and cohort modes on multivariate node vectors.

Isolation Forest (Liu, Ting and Zhou, ICDM 2008) as scikit-learn's `IsolationForest` (the class
PyOD's `IForest` wraps; ADR-0006 amendment 2026-12-18). Seeded with the engine's seed and run on one
thread, so the same history and window give the same detections.

**Vectors.** Each node at each window is a vector of its `baseline: true` features (features.yaml),
standardised against the node's OWN clean history: `z = (x - median) / scale`, with `scale =
max(1.4826 x MAD, noise_floor / 2)` per (node, feature). A dead zone then drops ordinary noise:
`v = sign(z) x max(|z| - deadzone_sigmas, 0)`, so a feature contributes only once it leaves
`deadzone_sigmas` (2) scales of its own median, and never for a deviation below its noise floor.
Without the dead zone the forest spends most of its splits on harmless noise in the features that
did not move, and an anomaly in two of seven features scores like an ordinary point; with the full
noise floor as the scale, quiet features never leave the dead zone in clean history and the forest
has nothing to split on (both measured on synthetic data while building this, 2026-12-18).

**Forests.** One forest per feature set, pooled over the nodes (each node is still compared with
its own history through its standardisation, and the cost of a window does not grow with one model
per node):
- `full`: the baseline features that at least half the eligible nodes have a baseline for;
- `steady`: `full` without the pod-churn features (`churn: true`). Drain masking drops churn rows,
  so during drains and rollouts a node is scored on its steady vector instead of not at all.
A set needs at least 2 features. The cluster entity has one baseline feature and is not scored.

**Fit** (`fit`, every `refit_minutes` on the trailing `history_hours`; the engine has already left
out drain windows, flagged points and the newest window, so the forest never learns the window it
scores):
- Only points on the fit-step grid. A node needs `min_history_minutes` of observed points of a
  feature for that feature's baseline, and as many complete vectors for a forest; with less it is
  not scored by that forest (too little history gives no score, never a false alarm).
- At most `MAX_TRAIN_ROWS` vectors (a seeded sample beyond that). `n_estimators` trees of
  `min(max_samples, rows)` vectors each, `random_state` = the seed.
- On the training vectors themselves: `t` = the (1 - contamination) quantile of the isolation
  scores and `m` = their maximum. A forest whose vectors are all equal (every point inside the
  dead zone) cannot split: it is kept as `constant` and scores nothing.

**Score.** The isolation score `s` is scikit-learn's `-score_samples` (in (0, 1], about 0.5 for an
ordinary point). The excess `e = (s - t) / (m - t)`: 0 at the contamination quantile of clean
history, 1 at the most unusual clean vector.
- **Only bad-direction deviations count** (data-formats §5, "Bad direction"). An isolation forest
  has no notion of direction, so before a vector is scored each standardised deviation in its
  feature's good direction is set to 0 (as if the feature sat at the node's clean median; `both`
  keeps either side), then the dead zone applies. The forests are trained on the two-sided clean
  vectors, unchanged, so a bad-direction anomaly scores exactly as before, while an improvement
  (a probe that stops failing, CPU that falls) can neither raise the score nor be named. Zeroing
  at the input rather than only dropping good features from the explanation matters: otherwise a
  large improvement would raise the score and a bystander feature just past its dead zone would
  take the blame. A node with no feature beyond the dead zone in its bad direction gets no
  detection.
- Baseline: the sustained excess `min(e_t-1, e_t)` of the node's last two windows, each scored with
  the `full` forest when every full feature is present in both, else `steady`. Risk is piecewise
  linear through (0, 0), (1, 0.6), (1.5, 0.8), (2, 1.0) (`EXCESS_ANCHORS`): `investigate` means
  more unusual than every clean vector for two windows in a row. A one-window spike scores 0.
- Cohort (with a rollout context): per node, the median excess over its last `cohortPostWindows`
  windows after its steps settled (a majority present). When the pending cohort's median excess
  is itself at least `SHARED_EXCESS` (1), the change is cluster-wide (the S1 lesson): no cohort
  detection. Else each upgraded node's risk is the anchors at `e_u - max(e_pending, 0)`, and it is
  reported only when its strongest attributed feature is a rollout feature (drains move CPU and
  memory between nodes by design). `step_id` is its upgrade step.

**Explanation** (per-feature deviation, not path attribution): the features of the scoring forest
ranked by `|z|` at the latest window. The signals are those beyond the dead zone in their bad
direction, `weight = |z| / sum |z|` over them, `delta = observed - the node's clean median`; with
none, there is no detection. Each phrase says which way the feature moved and that it is bad.

**Definition fingerprints** (data-formats §5): the fit keeps the fingerprint of every feature it
has a baseline for. When any of them differs from the catalogue's, the whole fit stops scoring (a
forest mixes every feature), and `discard_stale` (called by the engine's `refit_due`) drops it so
the engine refits at once.

**Known limits.** A feature that never left its dead zone in clean history gives the forest nothing
to split on, so a deviation on it alone is invisible to this detector; `rules` and `holt-winters`
cover single-feature drops. The isolation score saturates: a vector far outside the training range
scores like the most extreme training vector in that direction, so risk measures how unusual the
combination is, not how far it went.

Metadata (no pickles; the forests are refit from the store at start-up) goes to
`<data_dir>/models/isolation-forest/<cluster>/metadata.json`.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

import numpy as np

from kubepulse.runtime.cost import CostMeter
from kubepulse.runtime.detectors import params as checks
from kubepulse.runtime.detectors.params import ParamError
from kubepulse.runtime.features import Catalogue, load_catalogue
from kubepulse.runtime.frame import FloatArray, ensure_normalized, iso, latest_ts, series
from kubepulse.runtime.risk import Attribution, entity_detection, fmt, movement, piecewise_risk
from kubepulse.runtime.rollout import RolloutParams, upgrade_step_of
from kubepulse.runtime.types import (
    Detection,
    DetectorCost,
    FeatureFrame,
    Interrupted,
    Mode,
    RolloutContext,
    StopFlag,
)

if TYPE_CHECKING:
    from sklearn.ensemble import IsolationForest

log = logging.getLogger(__name__)

NAME: Final = "isolation-forest"
MAD_TO_SIGMA: Final = 1.4826
SCALE_FLOOR_FRACTION: Final = 0.5  # the scale is at least half the noise floor
MIN_FEATURES: Final = 2
MIN_TRAIN_ROWS: Final = 32
MAX_TRAIN_ROWS: Final = 200_000
MAX_FIT_STEP_SECONDS: Final = 900  # data-formats §5, "Fit history"
EXCESS_ANCHORS: Final = ((0.0, 0.0), (1.0, 0.6), (1.5, 0.8), (2.0, 1.0))
SHARED_EXCESS: Final = 1.0
METADATA_FORMAT: Final = "kubepulse-isolation-forest-metadata/v1"
METADATA_FILE: Final = "metadata.json"

ForestName = Literal["full", "steady"]
FOREST_ORDER: Final[tuple[ForestName, ...]] = ("full", "steady")  # the first one that applies scores


@dataclass(frozen=True)
class IsolationForestParams:
    """`intelligence.runtime.detectors[isolation-forest].params` (config.md, "Runtime detectors")."""

    contamination: float = 0.01
    n_estimators: int = 100
    max_samples: int = 256
    deadzone_sigmas: float = 2.0
    min_history_minutes: int = 120
    history_hours: int = 72
    refit_minutes: int = 60

    @classmethod
    def from_mapping(cls, params: Mapping[str, object]) -> IsolationForestParams:
        values: dict[str, Any] = {}
        for key, raw in params.items():
            if key == "contamination":
                values[key] = checks.number(NAME, key, raw, above=0.0, high=0.5)
            elif key == "deadzone_sigmas":
                values[key] = checks.number(NAME, key, raw, low=0.0, high=10.0)
            elif key == "n_estimators":
                values[key] = checks.integer(NAME, key, raw, low=10, high=1000)
            elif key == "max_samples":
                values[key] = checks.integer(NAME, key, raw, low=16, high=65536)
            elif key in ("min_history_minutes", "history_hours", "refit_minutes"):
                values[key] = checks.integer(NAME, key, raw, low=1)
            else:
                raise ParamError(f"{NAME} has no param {key}")
        built = cls(**values)
        if built.history_hours * 60 < built.min_history_minutes:
            raise ParamError(f"{NAME} history_hours must cover min_history_minutes")
        return built

    def to_dict(self) -> dict[str, Any]:
        return {
            "contamination": self.contamination,
            "n_estimators": self.n_estimators,
            "max_samples": self.max_samples,
            "deadzone_sigmas": self.deadzone_sigmas,
            "min_history_minutes": self.min_history_minutes,
            "history_hours": self.history_hours,
            "refit_minutes": self.refit_minutes,
        }


@dataclass(frozen=True)
class Baseline:
    """A node's clean-history centre and scale for one feature."""

    median: float
    scale: float
    points: int


@dataclass
class Forest:
    name: ForestName
    features: tuple[str, ...]
    nodes: frozenset[str]  # nodes with enough complete vectors: the ones this forest scores
    rows: int
    status: Literal["fitted", "constant"]
    threshold: float = 0.0  # t: the (1 - contamination) quantile of the training scores
    top: float = 0.0  # m: the largest training score
    median_score: float = 0.0
    model: IsolationForest | None = None

    def excess(self, scores: FloatArray) -> FloatArray:
        return np.asarray((scores - self.threshold) / (self.top - self.threshold), dtype=np.float64)

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "features": list(self.features),
            "nodes": sorted(self.nodes),
            "rows": self.rows,
            "status": self.status,
            "threshold": _round(self.threshold),
            "top": _round(self.top),
            "median_score": _round(self.median_score),
        }


@dataclass(frozen=True)
class _Scored:
    """One node's vector at one time, scored."""

    forest: Forest
    ts: float
    values: tuple[float, ...]
    score: float
    excess: float


@dataclass
class _Fit:
    forests: dict[ForestName, Forest] = field(default_factory=dict)
    baselines: dict[tuple[str, str], Baseline] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    fit_end: float | None = None
    fit_step: int = 60
    fingerprints: dict[str, str] = field(default_factory=dict)  # feature -> definition at fit time


def _round(value: float) -> float:
    return float(f"{value:.10g}")


def _safe_component(name: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "._-" else "_" for c in name).strip("._")
    return cleaned or "default"


class IsolationForestDetector:
    name = NAME
    modes: frozenset[Mode] = frozenset({"baseline", "cohort"})

    def __init__(
        self,
        *,
        window_seconds: int,
        params: IsolationForestParams | None = None,
        catalogue: Catalogue | None = None,
        data_dir: Path | None = None,
        cluster: str = "",
        rollout: RolloutParams | None = None,
    ) -> None:
        self.step = window_seconds
        self.params = params or IsolationForestParams()
        self.catalogue = catalogue or load_catalogue()
        self.rollout = rollout or RolloutParams(window_seconds=window_seconds)
        self.model_dir = (
            data_dir / "models" / NAME / _safe_component(cluster) if data_dir is not None else None
        )
        self.seed = 0
        self._fit = _Fit(fit_step=window_seconds)
        self._meter = CostMeter()

    # ------------------------------------------------------------ engine hooks

    def configure_rollout(self, params: RolloutParams) -> None:
        """The engine's rollout parameters (cohort mode's windows and the settle grace)."""
        self.rollout = params

    @property
    def forests(self) -> Mapping[ForestName, Forest]:
        return self._fit.forests

    @property
    def baselines(self) -> Mapping[tuple[str, str], Baseline]:
        return self._fit.baselines

    @property
    def skipped(self) -> Mapping[str, str]:
        return self._fit.skipped

    # ------------------------------------------------------------ schedule (types.Scheduled)

    @property
    def refit_seconds(self) -> int:
        return self.params.refit_minutes * 60

    @property
    def history_seconds(self) -> int:
        return self.params.history_hours * 3600

    @property
    def fit_features(self) -> frozenset[str]:
        return self.catalogue.baseline_features

    def fit_steps(self) -> tuple[int, ...]:
        """Every multiple of the window up to `MAX_FIT_STEP_SECONDS` (the forest needs no grid)."""
        steps = [k * self.step for k in range(1, MAX_FIT_STEP_SECONDS // self.step + 1)]
        return tuple(steps) or (self.step,)

    def _min_points(self, step: int) -> int:
        return max(2, math.ceil(self.params.min_history_minutes * 60 / step))

    # ------------------------------------------------------------ fit

    def fit(
        self, history: FeatureFrame, *, seed: int, step: int | None = None, stop: StopFlag | None = None
    ) -> None:
        """Fit the baselines and forests on `history` (clean, from the engine). Replaces them all;
        `stop` is checked between nodes and forests (raises `Interrupted`, the old fit stays)."""
        fit_step = int(step or self.step)
        if fit_step % self.step:
            raise ValueError("the fit step must be a multiple of the window")
        with self._meter.measure("fit"):
            frame = ensure_normalized(history)
            end = latest_ts(frame)
            fitted = _Fit(fit_end=end, fit_step=fit_step)
            if end is not None:
                self._fit_into(fitted, frame, end, fit_step, seed, stop)
            self._fit, self.seed = fitted, seed  # one assignment: a score sees the old or the new fit
            self._persist(history, end)

    def _fit_into(
        self, fitted: _Fit, frame: FeatureFrame, end: float, fit_step: int, seed: int, stop: StopFlag | None
    ) -> None:
        start = end - self.history_seconds
        min_points = self._min_points(fit_step)
        grids: dict[str, dict[str, tuple[FloatArray, FloatArray]]] = {}
        seen: set[str] = set()
        for (kind, node, feature), (ts, values) in series(frame, self.catalogue.baseline_features).items():
            if kind != "node":
                continue
            seen.add(node)
            keep = ts > start
            if fit_step != self.step:
                keep &= np.mod(ts, fit_step) == 0
            if int(keep.sum()) < min_points:
                continue
            ts, values = ts[keep], values[keep]
            median = float(np.median(values))
            spread = MAD_TO_SIGMA * float(np.median(np.abs(values - median)))
            scale = max(spread, SCALE_FLOOR_FRACTION * self.catalogue.noise_floor(feature))
            fitted.baselines[(node, feature)] = Baseline(median, scale, int(values.size))
            grids.setdefault(node, {})[feature] = (ts, values)
        nodes = sorted(grids)
        fitted.fingerprints = self.catalogue.fingerprints({feature for _, feature in fitted.baselines})
        for node in sorted(seen - set(grids)):
            fitted.skipped[node] = "insufficient_history"
        if not nodes:
            return
        order = [f.name for f in self.catalogue.features if f.baseline]
        counts = {f: sum(1 for n in nodes if f in grids[n]) for f in order}
        full = tuple(f for f in order if 2 * counts[f] >= len(nodes) and counts[f] > 0)
        sets: list[tuple[ForestName, tuple[str, ...]]] = []
        if len(full) >= MIN_FEATURES:
            sets.append(("full", full))
        steady = tuple(f for f in full if f not in self.catalogue.churn_features)
        if len(steady) >= MIN_FEATURES and steady != full:
            sets.append(("steady", steady))
        for name, features in sets:
            if stop is not None and stop():
                raise Interrupted(f"{NAME} fit stopped")
            forest = self._fit_forest(name, features, grids, fitted.baselines, min_points, seed, stop)
            if forest is not None:
                fitted.forests[name] = forest
        for node in nodes:
            if not any(node in f.nodes for f in fitted.forests.values()):
                fitted.skipped[node] = "insufficient_history"

    def _fit_forest(
        self,
        name: ForestName,
        features: tuple[str, ...],
        grids: Mapping[str, Mapping[str, tuple[FloatArray, FloatArray]]],
        baselines: Mapping[tuple[str, str], Baseline],
        min_points: int,
        seed: int,
        stop: StopFlag | None,
    ) -> Forest | None:
        blocks: list[FloatArray] = []
        members: list[str] = []
        for node in sorted(grids):
            if stop is not None and stop():
                raise Interrupted(f"{NAME} fit stopped")
            columns = grids[node]
            if any(f not in columns for f in features):
                continue
            matrix = _complete_rows(columns, features)
            if matrix.shape[0] < min_points:
                continue
            centre = np.array([baselines[(node, f)].median for f in features])
            scale = np.array([baselines[(node, f)].scale for f in features])
            blocks.append(self._transform((matrix - centre) / scale))
            members.append(node)
        if not blocks:
            return None
        x = np.concatenate(blocks)
        rows = int(x.shape[0])
        if rows < MIN_TRAIN_ROWS:
            return None
        if rows > MAX_TRAIN_ROWS:
            pick = np.sort(np.random.default_rng([seed, rows]).choice(rows, MAX_TRAIN_ROWS, replace=False))
            x = x[pick]
            rows = MAX_TRAIN_ROWS
        nodes = frozenset(members)
        if float(np.ptp(x, axis=0).max()) <= 0.0:
            return Forest(name, features, nodes, rows, "constant")
        from sklearn.ensemble import IsolationForest

        model = IsolationForest(
            n_estimators=self.params.n_estimators,
            max_samples=min(self.params.max_samples, rows),
            contamination="auto",
            random_state=seed,
            n_jobs=1,
        ).fit(x)
        scores = -np.asarray(model.score_samples(x), dtype=np.float64)
        threshold = float(np.quantile(scores, 1.0 - self.params.contamination))
        top = float(scores.max())
        if top - threshold <= 1e-9:
            return Forest(name, features, nodes, rows, "constant", threshold, top, float(np.median(scores)))
        return Forest(name, features, nodes, rows, "fitted", threshold, top, float(np.median(scores)), model)

    def _transform(self, z: FloatArray) -> FloatArray:
        dead = self.params.deadzone_sigmas
        return np.asarray(np.sign(z) * np.maximum(np.abs(z) - dead, 0.0), dtype=np.float64)

    def _bad_only(self, z: FloatArray, features: Sequence[str]) -> FloatArray:
        """`z` (rows x features) with each deviation in its feature's good direction set to 0."""
        directions = [self.catalogue.bad_direction(f) for f in features]
        low = np.array([-np.inf if d in ("low", "both") else 0.0 for d in directions])
        high = np.array([np.inf if d in ("high", "both") else 0.0 for d in directions])
        return np.asarray(np.clip(z, low, high), dtype=np.float64)

    # ------------------------------------------------------------ definition fingerprints

    def stale_features(self) -> frozenset[str]:
        """Features the current fit has a baseline for whose definition the catalogue changed."""
        current = self.catalogue.fingerprints()
        return frozenset(f for f, fp in self._fit.fingerprints.items() if current.get(f) != fp)

    def discard_stale(self) -> frozenset[str]:
        """Drop the whole fit when any of its features' definitions changed (its forests mix every
        feature) and return those features; the engine then refits at once."""
        stale = self.stale_features()
        if stale:
            old = self._fit
            members = sorted({n for f in old.forests.values() for n in f.nodes} | set(old.skipped))
            self._fit = _Fit(fit_step=old.fit_step, skipped=dict.fromkeys(members, "definition_changed"))
        return stale

    # ------------------------------------------------------------ score

    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]:
        if mode not in self.modes:
            raise ValueError(f"{self.name} does not support mode {mode}")
        with self._meter.measure("score"):
            frame = ensure_normalized(window)
            if mode == "cohort":
                return self._cohort(frame, ctx) if ctx is not None else []
            return self._baseline(frame)

    def _usable(self, end: float | None) -> _Fit | None:
        fit = self._fit
        if end is None or fit.fit_end is None or not any(f.status == "fitted" for f in fit.forests.values()):
            return None
        if end - fit.fit_end > self.history_seconds:
            return None  # stale; the next refit replaces it
        current = self.catalogue.fingerprints()
        if any(current.get(f) != fp for f, fp in fit.fingerprints.items()):
            return None  # fitted under another definition of a feature: never scores
        return fit

    def _values(self, frame: FeatureFrame, times: Sequence[float]) -> dict[str, dict[str, FloatArray]]:
        """Per node and baseline feature, the values at `times` (NaN where there is no row)."""
        grid = np.asarray(times, dtype=np.float64)
        out: dict[str, dict[str, FloatArray]] = {}
        for (kind, node, feature), (ts, values) in series(frame, self.catalogue.baseline_features).items():
            if kind != "node":
                continue
            found = np.full(grid.size, np.nan)
            index = np.searchsorted(ts, grid)
            inside = index < ts.size
            hit = np.zeros(grid.size, dtype=bool)
            hit[inside] = ts[index[inside]] == grid[inside]
            found[hit] = values[index[hit]]
            out.setdefault(node, {})[feature] = found
        return out

    def _score_nodes(
        self,
        fit: _Fit,
        values: Mapping[str, Mapping[str, FloatArray]],
        times: Sequence[float],
        *,
        together: bool,
    ) -> dict[str, list[_Scored | None]]:
        """Each node's vectors at `times`, scored. With `together`, every time must use the same
        forest (the full one when all of them have every full feature, else steady)."""
        picks: dict[str, list[Forest | None]] = {}
        for node, columns in values.items():
            if together:
                picks[node] = [self._forest_for(fit, node, columns, range(len(times)))] * len(times)
            else:
                picks[node] = [self._forest_for(fit, node, columns, [i]) for i in range(len(times))]
        batches: dict[ForestName, list[tuple[str, int, FloatArray]]] = {}
        for node, choices in picks.items():
            for i, forest in enumerate(choices):
                if forest is None:
                    continue
                raw = np.array([values[node][f][i] for f in forest.features])
                centre = np.array([fit.baselines[(node, f)].median for f in forest.features])
                scale = np.array([fit.baselines[(node, f)].scale for f in forest.features])
                batches.setdefault(forest.name, []).append((node, i, (raw - centre) / scale))
        out: dict[str, list[_Scored | None]] = {node: [None] * len(times) for node in picks}
        for name, items in batches.items():
            forest = fit.forests[name]
            assert forest.model is not None  # noqa: S101 - only fitted forests are picked
            z = self._bad_only(np.vstack([item[2] for item in items]), forest.features)
            scores = -np.asarray(forest.model.score_samples(self._transform(z)), dtype=np.float64)
            excess = forest.excess(scores)
            for (node, i, _), score, e in zip(items, scores.tolist(), excess.tolist(), strict=True):
                observed = tuple(float(values[node][f][i]) for f in forest.features)
                out[node][i] = _Scored(forest, float(times[i]), observed, float(score), float(e))
        return out

    def _forest_for(
        self, fit: _Fit, node: str, columns: Mapping[str, FloatArray], at: Sequence[int]
    ) -> Forest | None:
        for name in FOREST_ORDER:
            forest = fit.forests.get(name)
            if forest is None or forest.status != "fitted" or node not in forest.nodes:
                continue
            present = (f in columns and not np.isnan(columns[f][list(at)]).any() for f in forest.features)
            if all(present):
                return forest
        return None

    def _baseline(self, frame: FeatureFrame) -> list[Detection]:
        end = latest_ts(frame)
        fit = self._usable(end)
        if fit is None or end is None:
            return []
        times = (end - self.step, end)
        scored = self._score_nodes(fit, self._values(frame, times), times, together=True)
        detections = []
        for node in sorted(scored):
            previous, last = scored[node]
            if previous is None or last is None:
                continue
            sustained = min(previous.excess, last.excess)
            risk = piecewise_risk(sustained, EXCESS_ANCHORS)
            if risk <= 0:
                continue
            attributions = self._attribute(fit, node, last)
            if not attributions:
                continue  # nothing moved past its dead zone in its bad direction
            detections.append(
                entity_detection(
                    detector=self.name,
                    mode="baseline",
                    entity_kind="node",
                    entity=node,
                    ts=iso(end),
                    risk=risk,
                    attributions=attributions,
                    lead=f"is unlike its own history, {self._phrase(last.forest, sustained)}",
                )
            )
        return detections

    def _cohort(self, frame: FeatureFrame, ctx: RolloutContext) -> list[Detection]:
        from kubepulse.runtime.masking import spans_for

        end = latest_ts(frame)
        fit = self._usable(end)
        upgraded = set(ctx.cohorts.get("upgraded", ()))
        pending = set(ctx.cohorts.get("pending", ()))
        if fit is None or end is None or not upgraded or not pending:
            return []
        post = self.rollout.cohort_post_windows
        need = post // 2 + 1
        times = tuple(end - (post - 1 - i) * self.step for i in range(post))
        spans = spans_for(ctx, end, self.rollout)
        scored = self._score_nodes(fit, self._values(frame, times), times, together=False)
        excess: dict[str, float] = {}
        latest: dict[str, _Scored] = {}
        for node, items in scored.items():
            if node not in upgraded and node not in pending:
                continue
            settled = spans.settled.get(node, -math.inf)
            if settled >= end:
                continue  # still in its steps
            kept = [s for s in items if s is not None and s.ts > settled]
            if len(kept) < need:
                continue
            excess[node] = float(np.median([s.excess for s in kept]))
            latest[node] = kept[-1]
        control = [excess[n] for n in sorted(pending) if n in excess]
        if not control:
            return []
        shared = float(np.median(control))
        if shared >= SHARED_EXCESS:
            return []  # the pending cohort is unusual too: cluster-wide, not cohort-specific
        detections = []
        for node in sorted(n for n in upgraded if n in excess):
            difference = excess[node] - max(shared, 0.0)
            risk = piecewise_risk(difference, EXCESS_ANCHORS)
            if risk <= 0:
                continue
            attributions = self._attribute(fit, node, latest[node])
            if not attributions:
                continue  # nothing moved past its dead zone in its bad direction
            strongest = max(attributions, key=lambda a: (a.weight, a.feature))
            if not self._rollout_risk(strongest.feature, strongest.delta):
                continue  # not a rollout risk: CPU or memory moved most
            step = upgrade_step_of(ctx, node, end)
            detections.append(
                entity_detection(
                    detector=self.name,
                    mode="cohort",
                    entity_kind="node",
                    entity=node,
                    ts=iso(end),
                    risk=risk,
                    attributions=attributions,
                    lead=(
                        f"is unlike its own history since its upgrade while the pending cohort is not "
                        f"(median isolation excess {excess[node]:.2f} against {shared:.2f} on "
                        f"{len(control)} pending nodes)"
                    ),
                    rollout_id=ctx.rollout_id,
                    step_id=step.id if step is not None else None,
                )
            )
        return detections

    def _rollout_risk(self, feature: str, delta: float) -> bool:
        """A rollout feature moving in its bad direction (attributions only list bad moves)."""
        return feature in self.catalogue.rollout_features and self.catalogue.is_bad(feature, delta)

    def _phrase(self, forest: Forest, sustained: float) -> str:
        if sustained >= 1.0:
            where = "more isolated than any clean-history vector"
        else:
            where = f"among the most isolated {self.params.contamination:.0%} of clean-history vectors"
        return f"{where} for two windows (isolation forest on its {forest.name} vector)"

    def _attribute(self, fit: _Fit, node: str, scored: _Scored) -> list[Attribution]:
        """Per-feature deviation from the node's clean median, for the features beyond the dead
        zone in their bad direction (module docstring, Explanation); [] when there is none."""
        dead = self.params.deadzone_sigmas
        bad = []
        for feature, value in zip(scored.forest.features, scored.values, strict=True):
            base = fit.baselines[(node, feature)]
            z = (value - base.median) / base.scale
            if abs(z) > dead and self.catalogue.is_bad(feature, z):
                bad.append((feature, value, base.median, z))
        total = sum(abs(item[3]) for item in bad)
        return [
            Attribution(
                feature=feature,
                delta=value - median,
                weight=abs(z) / total,
                phrase=(
                    f"{feature} {movement(value, median)} {fmt(value)} (typical {fmt(median)}; "
                    f"{self.catalogue.bad_note(feature)}; {z:+.1f} scales)"
                ),
            )
            for feature, value, median, z in bad
        ]

    # ------------------------------------------------------------ cost and metadata

    def cost(self) -> DetectorCost:
        return self._meter.snapshot()

    def metadata(self, history: FeatureFrame | None = None) -> dict[str, Any]:
        import sklearn

        fit = self._fit
        run_ids = list(history.attrs.get("run_ids", [])) if history is not None else []
        return {
            "format": METADATA_FORMAT,
            "detector": self.name,
            "fitted_through": iso(fit.fit_end) if fit.fit_end is not None else None,
            "window_seconds": self.step,
            "fit_step_seconds": fit.fit_step,
            "params": self.params.to_dict(),
            "seed": self.seed,
            "fit_runs": run_ids,
            "versions": {"scikit-learn": sklearn.__version__, "numpy": np.__version__},
            "forests": [fit.forests[k].metadata() for k in sorted(fit.forests)],
            "fingerprints": dict(sorted(fit.fingerprints.items())),
            "skipped": dict(sorted(fit.skipped.items())),
            "baselines": [
                {
                    "node": node,
                    "feature": feature,
                    "median": _round(b.median),
                    "scale": _round(b.scale),
                    "points": b.points,
                }
                for (node, feature), b in sorted(fit.baselines.items())
            ],
        }

    def _persist(self, history: FeatureFrame, end: float | None) -> None:
        if self.model_dir is None:
            return
        try:
            self.model_dir.mkdir(parents=True, exist_ok=True)
            target = self.model_dir / METADATA_FILE
            temporary = target.with_suffix(".json.tmp")
            temporary.write_text(
                json.dumps(self.metadata(history), indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )
            temporary.replace(target)
        except OSError as exc:
            log.warning("%s: cannot write model metadata (%s)", NAME, exc.strerror or exc.__class__.__name__)


def _complete_rows(
    columns: Mapping[str, tuple[FloatArray, FloatArray]], features: Sequence[str]
) -> FloatArray:
    """The rows (times) at which every one of `features` has a value, as a (rows x features) matrix."""
    common: FloatArray | None = None
    for feature in features:
        ts = columns[feature][0]
        common = ts if common is None else np.intersect1d(common, ts, assume_unique=True)
    if common is None or common.size == 0:
        return np.empty((0, len(features)))
    out = np.empty((common.size, len(features)))
    for j, feature in enumerate(features):
        ts, values = columns[feature]
        out[:, j] = values[np.searchsorted(ts, common)]
    return out

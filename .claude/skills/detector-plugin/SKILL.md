---
name: detector-plugin
description: Interface and rules for KubePulse's runtime intelligence - the Detector protocol and registry, feature extraction from PromQL and the Events store, rollout-context building, step, cohort and baseline modes, the rules, Holt-Winters, Isolation Forest, Toto and Chronos detectors, risk aggregation and hysteresis, drain masking, leakage-free fitting, explanations, evaluation hooks and cost measurement. Use when working in core/kubepulse/runtime or on E2.
---

# Runtime detectors (RQ2)

The formats (FeatureFrame, RolloutContext, Detection, Recommendation) are in `docs/specs/data-formats.md` §5, and the configuration is under `intelligence.runtime` in `docs/specs/config.md`.

## Protocol and registry

```python
class Detector(Protocol):
    name: str
    modes: frozenset[Literal["baseline", "cohort", "step"]]
    def fit(self, history: FeatureFrame, *, seed: int) -> None: ...
    def score(self, window: FeatureFrame, ctx: RolloutContext | None, mode: str) -> list[Detection]: ...
    def cost(self) -> DetectorCost: ...   # cpu_seconds, peak_rss_mb, latency_ms per window
```

- Detectors register by name in `kubepulse.runtime.registry` and are configured from `intelligence.runtime.detectors` (`build_detectors`; the rules for names and params are in config.md, "Runtime detectors").
- Detectors are stateless between `fit` calls except for their model, so `score` is pure: the same window gives the same detections. Persist models under `/data/models/<detector>/<cluster>/`.
- Detectors with a model also expose `refit_seconds` and `history_seconds` (`types.Scheduled`); the engine uses them for the refit schedule.

**Built so far (Phase 2 slice 3a).** Baseline mode, always on, with `rules` and `holt-winters`.

| Module | Holds |
|---|---|
| `runtime/types.py` | `Detection`, `Signal`, `DetectorCost`, `RolloutContext`, the `Detector` and `Scheduled` protocols |
| `runtime/frame.py` | FeatureFrame helpers: `normalize` (or `ensure_normalized`, which skips the work for frames it produced), `series`, `from_rows` |
| `runtime/features.yaml`, `features.py` | Catalogue v1, `build_query`, `FeatureExtractor` and the `heartbeat_provider` and `drain_state_provider` adapters |
| `runtime/masking.py` | `apply_drain_mask` |
| `runtime/risk.py` | `rule_risk`, `sigma_risk`, `build_detection` (top 3 signals, weights, explanation, id) |
| `runtime/cost.py` | `CostMeter`: thread CPU time, wall latency, process peak RSS |
| `runtime/registry.py` | `build_detectors`, `register`, `DetectorConfigError` |
| `runtime/detectors/rules.py`, `holt_winters.py` | The two detectors |
| `runtime/engine.py` | `evaluate()` (pure) and `RuntimeEngine` (schedule, clean-history fits) |

The always-on entry point, for the leader loop (blocking calls: run them with `asyncio.to_thread`):

```python
engine = RuntimeEngine.from_settings(settings.intelligence.runtime, cluster=..., data_dir=...)
extractor = FeatureExtractor(promql_client, window_seconds=..., providers={
    "heartbeat": heartbeat_provider(tracker, node_names), "drain_state": drain_state_provider(states)})
every windowSeconds:
    now = time.time()
    if engine.refit_due(now):
        engine.fit(extractor.extract(now - engine.history_seconds(), now), now=now)
    detections = engine.evaluate(extractor.extract(now - engine.lookback_seconds(), now))
```

`evaluate(window, ctx=None, *, detectors, catalogue=None, modes=MODES, min_risk=0.3, on_error=None)` is the pure function behind `RuntimeEngine.evaluate`. A context is accepted, but step and cohort modes are not built yet.

## Features

- `core/kubepulse/runtime/features.yaml` maps each feature to PromQL templates by entity kind (with `$node` and `$window` variables) or to a provider (core supplies `agent_silent` and `drain_state`). It also marks the features baseline detectors model, the pod-churn features, the mask inputs, and each baseline feature's `noise_floor`. Unavailable features are listed there with the reason (data-formats §5, v1 column).
- `features.py` runs one range query per (feature, entity kind) for all nodes at once (step = `windowSeconds`, at most 10,000 points per query), drops NaN, never imputes, and returns a FeatureFrame. A failing query leaves its feature out (`extractor.errors`); if the store is unreachable for every query, it raises. Events-store counts are not joined yet.
- Offline mode exports Parquet per run (`results/e2/.../features.parquet`), so E2 replays without a cluster. Not built yet.

## Rollout context

- **Sources:** the node informer (kubelet version changes, `spec.unschedulable`), agent upgrade windows (`NodeReport`), static-pod image changes, node add/remove (managed node-pool surge), and Tier 2 `step_*` events during experiments.
- **Kind detection:**
  - kubeadm: control-plane static images change first, then nodes in sequence
  - managed node pool: new nodes join with the new version while old ones are cordoned and removed
  - Cluster API: Machine objects, if the CRDs are present
  - manual: anything else
- **Cohorts:** `upgraded` = nodes on `toVersion`; `pending` = the rest.

## Modes

| Mode | Question | Method | Catches | Blind to |
|---|---|---|---|---|
| `step` | Did the cluster change when step k began? | Pre/post windows around each `step.ts_start` on cluster-level features: robust z-score of the mean shift, or CUSUM / Bayesian online change points | Cluster-wide breaks triggered by a step (S1, S5) | Slow, delayed effects |
| `cohort` | Do upgraded nodes behave worse than pending ones now? | Difference-in-differences per feature: (upgraded post − pre) − (pending post − pre), standardized; permutation p-value over node labels | Node-local regressions (S4, runtime or kubelet config) | Breaks that hit both cohorts (S1) |
| `baseline` | Is this entity unlike its own history? | A detector-specific model fit on clean history | Drift, resource pressure (S7) | Changes masked by normal variance |

**Drain masking.** Exclude a node's pod-churn features (restarts, pending pods) from `[cordon, uncordon + 2 min]`, or add the drain indicator as a covariate. Drains cause churn by design. Built as exclusion: `apply_drain_mask` drops a node's churn rows while `upgrade_window` (agent) or `drain_state` (core's cache) is 1 and for 120 s after. It drops the cluster's `pending_pods` while any node is masked, and it applies to fits and scores alike. `node_ready` and `agent_silent` are **not** masked, so a node reboot inside an upgrade window still fires the rules (decide this in the rollout slice; S10 must stay below `investigate`).

## Detectors

| Name | Library | Use |
|---|---|---|
| `rules` | built-in | Static thresholds (`probe_* < 0.5`, `node_ready == 0`, `oom_kills_rate > 0`, `eviction_failures > 3/5m`). This doubles as E2's "static alert rules" baseline |
| `holt-winters` | statsmodels `ExponentialSmoothing` | Baseline mode; residual z-score; daily seasonality when the history allows |

**`rules` as built.** Active: `probe_cross_node_success`, `probe_dns_success` and `probe_large_payload_success` `< 0.5`, `node_ready == 0`, `agent_silent == 1`. `oom_kills_rate > 0` and `eviction_failures > 3/5m` join when their features exist. Only the latest window is judged (no `for:`), and a missing sample never fires. Risk is `0.6 + 0.4 × d`, where `d` is how far past the threshold the value is, as a fraction of the distance to the end of the range. No params: the thresholds are frozen in code and documented here, as E2 needs for the baseline.

**`holt-winters` as built** (params in config.md):
- One model per (entity, feature) for the `baseline: true` features, nodes and the cluster.
- No model, and so no score, below `min_history_minutes` of observed points. A constant series gets a constant model. Interior gaps are filled linearly for the fit only, and sigma comes from observed points only.
- Seasonality only with 2 full seasons observed, using statsmodels' heuristic initialisation. The trend is off unless `trend: true`.
- Scoring follows new points from the fitted end state with the parameters fixed. This is the statsmodels recursion, and a test checks parity. Updates are clipped to ±3 scale, so a fault keeps standing out.
- `z = residual / max(1.4826 × MAD, noise_floor)`. The sustained score is `min(|z_t|, |z_t−1|)` with the same sign. Risk is piecewise linear through (2, 0), (4, 0.6), (6, 0.8), (10, 1). A one-window spike scores 0.
- Metadata (fit window, points, alpha, beta, gamma, sigma, seed, statsmodels and numpy versions, `fit_runs` from `history.attrs["run_ids"]`) goes to `<data-dir>/models/holt-winters/<cluster>/metadata.json`. Models are refit from the store at start-up, not loaded.

**Clean-history fits** (`RuntimeEngine.fit`). A fit leaves out the drain-masked rows, the history's newest window (it is scored before it is learned), and every point a detection at or above `investigate` named. The window before each such point goes too, because the sustained score used it. Flags are forgotten after `history_hours`, so a fault lasting longer than that becomes the new normal.
| `isolation-forest` | PyOD `IForest` (seeded) | Baseline and cohort, on multivariate feature vectors |
| `toto` | Datadog Toto (Apache-2.0; weights `Datadog/Toto-Open-Base-1.0`; ~151M parameters) | Forecaster; anomaly score = standardized residual against the predictive interval. Offline first; CPU cost measured |
| `chronos` | Chronos family (amazon-science; pick a small variant) | Same as `toto` |

Install the foundation models as optional extras (`uv sync --extra tsfm`). The chart can mount model weights from a PVC or download them at start-up.

## Risk and recommendation

- Per detection: `risk ∈ [0,1]`. Per window: cluster risk = max over detections, weighted by mode (step and cohort count more during an active rollout).
- Recommendation thresholds come from `intelligence.runtime.thresholds` (`investigate`, `pause`), with hysteresis: raise after `raiseWindows` consecutive windows, clear after `clearWindows`.
- Explanations list the top 3 contributing signals as `(feature, entity, delta, weight)` with a sentence template. No LLM is needed here.

## Outside rollouts

- Core also calls `runtime.evaluate(window, None)` every window, with rules and baseline mode only (core-service skill).
- Every detection at or above `investigate` goes to the incident controller (data-formats §9). Only detections tied to an active rollout's steps or cohorts affect a RolloutMonitor recommendation, which is the S8 attribution rule.
- Keep `contributing_signals` precise. They become the incident's `D` evidence items and, when no rule matches, its likely cause.

## Rules for research validity

- Fit on **control runs and clean history only**, and record the fitting run ids in the detector's model metadata.
- Seed everything. Report cost per window for every detector.
- Never tune per scenario. One configuration per detector across all E2 scenarios. Choose it on control runs, then freeze it.

## Tests

Synthetic-signal unit tests covering:
- a step drop at a known step (step mode detects within 2 windows)
- one bad node in the upgraded cohort (cohort detects; step stays quiet)
- a cluster-wide drop at step 1 (step detects; cohort raises **no** cohort-specific detection)
- seasonal noise without faults (no detection above `investigate`)
- churn during a drain window (no detection thanks to masking)

Baseline mode (built) also covers:
- a step drop on one node's probe: rules in the same window, holt-winters within 2 windows, including a drop to 0.6 that the static rules cannot see
- a slow drift
- constant, gappy and too-short series
- a stale model
- determinism with a seed
- metadata and cost
- registry behaviour
- the PromQL text of every query

The helpers are in `core/tests/runtimesignals.py`. `replay()` drives a `RuntimeEngine` the way the leader loop does.

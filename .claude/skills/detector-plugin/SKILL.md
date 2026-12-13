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

- Detectors register by name in `kubepulse.runtime.registry` and are configured from `intelligence.runtime.detectors`.
- Detectors are stateless between `fit` calls except for their model. Persist models under `/data/models/<detector>/<cluster>/`.

## Features

- `core/kubepulse/runtime/features.yaml` maps each feature to a PromQL template (with `$node` and `$window` variables), an entity kind and an aggregation.
- `features.py` runs range queries in batches (step = `windowSeconds`), joins Events-store counts, and returns a FeatureFrame.
- Offline mode exports Parquet per run (`results/e2/.../features.parquet`), so E2 replays without a cluster.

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

**Drain masking.** Exclude a node's pod-churn features (restarts, pending pods) from `[cordon, uncordon + 2 min]`, or add the drain indicator as a covariate. Drains cause churn by design.

## Detectors

| Name | Library | Use |
|---|---|---|
| `rules` | built-in | Static thresholds (`probe_* < 0.5`, `node_ready == 0`, `oom_kills_rate > 0`, `eviction_failures > 3/5m`). This doubles as E2's "static alert rules" baseline |
| `holt-winters` | statsmodels `ExponentialSmoothing` | Baseline mode; residual z-score; daily seasonality when the history allows |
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

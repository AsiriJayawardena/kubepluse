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
- Detectors with a model also expose `refit_seconds`, `history_seconds`, `fit_features` and `fit_steps()` (`types.Scheduled`), and their `fit` takes `step` (the fit step) and `stop` (a stop flag checked between series; it raises `types.Interrupted` and keeps the previous models). The engine uses them for the refit schedule and the fit plan.

**Built so far.** Phase 2 slice 3a: baseline mode, always on, with `rules` and `holt-winters`. Slice 3b (track R1, library only): rollout context, step and cohort modes, masking during rollouts, attribution and recommendations with hysteresis. Slice 3b track R2 wires them into core (`service/rollouts.py`, `service/detections.py`): the node history, the RolloutMonitor controller, the store and `/api/v1/rollouts` (core-service skill, "RolloutMonitor as built"). Slice 3c (2026-12-18): `isolation-forest` (baseline and cohort, default on), the optional forecasters `chronos` and `toto`, pinned model fetching, and offline replay of stored frames.

| Module | Holds |
|---|---|
| `runtime/types.py` | `Detection`, `Signal`, `DetectorCost`, `RolloutContext`, `RolloutStep`, `Recommendation`, the `Detector` and `Scheduled` protocols |
| `runtime/frame.py` | FeatureFrame helpers: `normalize` (or `ensure_normalized`, which skips the work for frames it produced), `series`, `from_rows`, and `Block`/`from_blocks` (the extractor's columnar path, equal to `normalize` of the same rows); `FilledRows` (`attrs["kubepulse.sources"]`: rows that came from the NodeReport fallback), `filled_rows`, `rows_at` |
| `runtime/features.yaml`, `features.py` | Catalogue v1 (with `rollout`, `bad_direction` and a definition `fingerprint` per feature; `Catalogue.is_bad`, `bad_sign`, `bad_note`, `fingerprints`), `build_query`, `nodes_matcher`, `FeatureExtractor`, the `heartbeat_provider` and `drain_state_provider` adapters, and the `FallbackSource` protocol (core's `service/probereports.ProbeReports`) |
| `runtime/rollout.py` | `NodeState`, `NodeListSnapshot`, `RolloutSpec`, `StepEvent`, `RolloutParams`, `build_rollout_context` (pure), version helpers (`version_precedence`: semver order), `rollout_spans` |
| `runtime/masking.py` | `apply_drain_mask`, `apply_rollout_mask`, their row masks `drain_drop` and `rollout_drop`, `drain_grace_seconds` |
| `runtime/risk.py` | `rule_risk`, `sigma_risk`, `sustained_bad` (two windows on the feature's bad side), `movement` (`fell to`/`rose to`), `piecewise_risk`, `build_detection` (top 3 signals, weights, explanation, id), `entity_detection` (entity-level risk with given weights: multivariate detectors), `with_sources` (marks filled signals: `source` plus the explanation's second sentence) |
| `runtime/cost.py` | `CostMeter`: thread (or, for torch with several threads, process) CPU time, wall latency, process peak RSS |
| `runtime/registry.py` | `build_detectors`, `register`, `DetectorConfigError`; optional detectors that cannot run are logged once and skipped |
| `runtime/detectors/params.py` | `ParamError` and the typed param checks every configured detector uses |
| `runtime/detectors/rules.py`, `holt_winters.py`, `isolation_forest.py` | Configured detectors that always run when enabled (`isolation-forest` also has a cohort mode) |
| `runtime/detectors/forecaster.py` | `ForecasterDetector` (`chronos`, `toto`), the `Forecaster` protocol, `ChronosBackend`, `TotoBackend`, `availability` |
| `runtime/models.py` | `PINS` (pinned Hugging Face revisions with sizes and sha256), `fetch`, `read_pin`, `missing_files` |
| `runtime/replay.py` | `read_frame`, `write_frame`, `replay` (the leader loop over a stored frame, with cost per window), `context_at` |
| `runtime/detectors/mean_shift.py`, `did.py` | The modes' reference methods: `mean-shift` (step), `did` (cohort). Not configured under `detectors`; an enabled mode always runs its method |
| `runtime/recommend.py` | `attribute` (the S8 rule), `rollout_risk`, `advance` (pure hysteresis), `HysteresisState`, `Recommender` |
| `runtime/engine.py` | `evaluate()` (pure) and `RuntimeEngine` (schedule, `fit_plan`, clean-history fits, `restore_flags`, mode methods, `recommend`, `build_context`; `refit_due` discards models fitted under a changed feature definition, `use_catalogue`) |

The always-on entry point, for the leader loop (blocking calls: run them on one worker thread):

```python
engine = RuntimeEngine.from_settings(settings.intelligence.runtime, cluster=..., data_dir=...)
extractor = FeatureExtractor(promql_client, window_seconds=..., nodes=node_names, providers={
    "heartbeat": heartbeat_provider(tracker, node_names), "drain_state": drain_state_provider(states)})
engine.restore_flags(store.flag_sources(since_ts=..., min_risk=engine.investigate), now)  # each leader term
every windowSeconds:
    now = time.time()
    if engine.refit_due(now):
        plan = engine.fit_plan(len(node_names()))      # fit step and features (data-formats §5, "Fit history")
        history = extractor.extract(now - engine.history_seconds(), now, step=plan.step,
                                    features=plan.features, stop=term_stop.is_set)
        engine.fit(history, now=now, step=plan.step, stop=term_stop.is_set)
    detections = engine.evaluate(extractor.extract(now - engine.lookback_seconds(), now))
```

`evaluate(window, ctx=None, *, detectors, catalogue=None, modes=MODES, min_risk=0.3, on_error=None, params=None, grace_seconds=None)` is the pure function behind `RuntimeEngine.evaluate`. Without a context it is exactly the always-on evaluation. With one, it also rollout-masks the frame, scores step and cohort modes (for the detectors that support them), and ties detections to the rollout.

The rollout entry point, for the RolloutMonitor loop (the wiring track):

```python
history: list[NodeListSnapshot]   # appended on every node or NodeReport change, at the event time
ctx = engine.build_context(history, spec=RolloutSpec(...) or None, step_events=(), cluster_api=crds_present, now=now)
if ctx is not None and ctx.ended_at is None:
    frame = extractor.extract(now - engine.lookback_seconds(ctx, now), now)
    if engine.refit_due(now):
        engine.fit(extractor.extract(now - engine.history_seconds(), now), now=now, ctx=ctx)
    detections = engine.evaluate(frame, ctx)          # replaces the always-on call for this window
    recommendation = engine.recommend(ctx, detections)  # once per window; .to_dict() is §5
```

Persist `engine.recommender.state(rollout_id)` (a `HysteresisState`) with the RolloutMonitor and `restore` it after a leader change. Tests drive this with `rolloutsignals.replay_rollout`.

## Features

- `core/kubepulse/runtime/features.yaml` maps each feature to PromQL templates by entity kind or to a provider (core supplies `agent_silent` and `drain_state`). The template variables are `$node`, `$window` (the `rate()` range, max(2 × windowSeconds, 120 s)) and `$span` (the window's own range for `*_over_time()` of a gauge, max(windowSeconds, 30 s)). Both ranges stay the same at a coarser fit step. It also marks the features baseline detectors model, the pod-churn features, the mask inputs, and each baseline feature's `noise_floor`. Unavailable features are listed there with the reason (data-formats §5, v1 column).
- **Probe features average the window** (data-formats §5, `probe_*_success`): `avg_over_time(kubepulse_probe_success_ratio{…}[$span])`, the mean of the window's rounds. A window with no sample has no row, and nothing carries over from an earlier window. Never use a bare gauge selector for a per-round ratio. VictoriaMetrics' `default_rollup` and Prometheus' lookback both return the last round alone, and `dns` and `large_payload` are 0 or 1 per round. On a loaded kind cluster (2026-12-19, a control observation) one timed-out probe read as a window of 0 and broke `probe_* < 0.5` at risk 1.0. `tests/runtime/test_runtime_probe_features.py` replays this over raw samples with both stores' semantics: one or two failed rounds, a collector gap, a canary restart, nothing to start, a real and a flapping failure.
- **Bad direction** (data-formats §5, "Bad direction"; `bad_direction` in features.yaml): every signal feature has `low`, `high` or `both`, validated at load (a feature without one fails the catalogue; masks have none; rollout features are `low` or `high`, because step and cohort modes are one-sided). Probes and `node_ready` are `low`; `pod_restart_rate`, `container_restarts_max`, `oom_kills_rate`, `pending_pods`, `cpu_saturation`, `memory_pressure` and `agent_silent` are `high`. **A deviation in the good direction never counts toward risk** in any detector or mode that scores deviations, and every explanation phrase says which way the feature moved and that the move is bad (`fell to 0.6 (expected 0.99; falling is bad; …)`, from `risk.movement` and `Catalogue.bad_note`). `risk.sustained_bad` is the shared two-window rule. Why: on kind on 2026-12-20, `holt-winters` raised `probe_dns_success rose to 1 (expected 0.779; +6.3σ and +4.4σ …)` on worker2 at risk 0.64; the node incident it opened swallowed the real S15 outage six minutes later. The model really did expect about 0.77 with the noise floor as its scale (a DNS history with one failed round in four), so the two-sided score was "right" about the deviation and wrong about the risk.
- **Definition fingerprints** (data-formats §5): `FeatureDef.fingerprint` hashes name, unit, queries or provider, and the window semantics (`rate_window_seconds`, `span_seconds` sampled at 8 window sizes) of the template variables the queries use. `holt-winters` keeps it per series and `isolation-forest` per fit (in memory and metadata). A model under another fingerprint never scores; the engine's `refit_due` calls each detector's `discard_stale()` and refits at once. Flags carry the fingerprint they were set under and are pruned when it changes; restored flags take the current one (detections carry none). No history cut-off: refits re-query raw series with the current definition (the 2026-12-19 probe change read the same per-round series). When a raw series changes meaning, rename it instead. In a running core this cannot trigger today (bundled catalogue, in-memory models refit at start-up); `RuntimeEngine.use_catalogue` and the tests exercise it, and it guards any later model loading or catalogue reload.
- `features.py` runs one range query per (feature, entity kind) (step = `windowSeconds`, or the fit step for refits; at most 10,000 points per series per query), drops NaN, never imputes, and returns a FeatureFrame. A failing query leaves its feature out (`extractor.errors`, reported in `/readyz` `checks.detectors.feature_errors`); if the store is unreachable for every query, it raises. Events-store counts are not joined yet.
- **Feature sources.** Three, and the frame says which: the metrics store (PromQL, the default); core's providers (`agent_silent` from the heartbeat tracker, `drain_state` from the cache), sampled when a window is due and kept 2 hours; and the **NodeReport fallback** (data-formats §5; `intelligence.runtime.nodeReportFallback`, on by default) for `probe_dns_success`, `probe_large_payload_success` and `probe_cross_node_success` only.
  - **Why:** the agents' otelcol sidecars write to the store by its DNS name, so in S5 (kind, 2026-12-23) the store answered core but had no fresh probe samples, and `rules` went quiet after 3 windows of an 11-minute DNS outage. The `NodeReport` goes through the API server by address and kept saying `dnsSuccess: 0`.
  - **How:** `FeatureExtractor(fallback=...)` asks the source for the present window's values at the window step (`window_values(end, span)`), keeps those of nodes the store has no row of at the window's end (every node when the feature's query failed or the store did not answer, for the late score), and adds kept values to later window-step frames only where the store still has no row. A store value always wins, and coarse refit frames never get fills. Filled rows go in `frame.attrs["kubepulse.sources"]` (`FilledRows`; it survives row filters and is never deep-copied).
  - **Value** (`service/probereports.py`): the time-weighted mean of the node's reported ratios over the window's span, each report counting from `reportedAt` until the next one and at most `agent.reportSeconds + 2 × heartbeatSeconds` after it, only when at least half the span is covered. So a stale report fills nothing, and one report of a single failed round does not read as a window of 0 (the 2026-12-19 lesson above). `crossNodeSuccess` is the lower of the host and pod paths, so a filled `probe_cross_node_success` can read lower than the store's pod-path feature.
  - **Scored, never fitted:** `evaluate` scores filled rows like any other and `with_sources` marks the detection's signals whose point at its window was filled (`source: "nodereport"` and the sentence `probe_dns_success came from the node's NodeReport: the metrics store had no sample for this window.`). `RuntimeEngine.fit` drops filled rows like drain windows and flagged points (`rows_at`). holt-winters follows a filled point with its fixed parameters and clamped updates on a copy of the state, and the forecasters see filled points as context; neither ever fits one.
  - **Replay:** stored frames carry no source, and frames exported from the store have none of these rows, so a replay does not reproduce detections from filled values. Record the switch in an E2 run manifest.
  - Tests: `tests/runtime/test_runtime_fallback.py` (extractor and engine), `tests/service/test_service_probereports.py`, `tests/service/test_service_fallback.py` (the S5 sequence through the loop), with `tests/probefallback.py`.
- **Bounded answers** (data-formats §5, "Node batches"): a node query covers every node while its estimated answer (48 bytes per point) fits 4 MiB; otherwise the cache's nodes are queried in sorted batches of at most 64 with `node=~"…"` (regex-escaped), and long ranges are split further. Any failing batch leaves the whole feature out. Each series becomes a `frame.Block` (two numpy arrays) at once.
- **Fit history** (`RuntimeEngine.fit_plan`): only `fit_features` (baseline) plus the mask inputs, at the finest step from `fit_steps()` (multiples of the window that divide the season, at most 15 min) that keeps the history within 1,000,000 points. 60 s up to 28 nodes at the defaults, 480 s at 200. Measured at 200 nodes and 72 h (2026-12-17, synthetic store in another process): peak RSS growth 1,481 MiB before (with the 16 MiB cap lifted; with it, every node query failed `too_large`), 127 MiB after; `test_runtime_refit_scale.py` holds it under 250 MiB.
- Offline: `kubepulse replay` scores a stored frame (JSON Lines, CSV, or Parquet with pyarrow) window by window like the leader loop. Exporting each E2 run's frame as Parquet (`results/e2/.../features.parquet`) is not built yet.

## Rollout context

- **Sources:** the node informer (kubelet version changes, `spec.unschedulable`), agent upgrade windows (`NodeReport`), static-pod image changes, node add/remove (managed node-pool surge), and Tier 2 `step_*` events during experiments.
- **Kind detection:**
  - kubeadm: control-plane static images change first, then nodes in sequence
  - managed node pool: new nodes join with the new version while old ones are cordoned and removed
  - Cluster API: Machine objects, if the CRDs are present
  - manual: anything else
- **Cohorts:** `upgraded` = nodes on `toVersion`, plus (with a RolloutMonitor's `spec.cohorts.upgradedSelector`) the nodes whose labels match; `pending` = the rest.

**As built** (`rollout.build_rollout_context`; the rules are in data-formats §5, "Rollout evaluation"):
- A pure function of node-list snapshots (`NodeState`: kubelet version, unschedulable, Ready, control-plane, `NodeReport` upgrade window, `NodeFacts` static-pod images), an optional `RolloutSpec` (an explicit RolloutMonitor) and optional `StepEvent`s (Tier 2 `step_*` events, fault-equivalent replays). It returns the latest rollout, ongoing or ended, or None.
- **Start:** a kubelet version change, a node joining on a newer version, or a Kubernetes static-pod image change on a control-plane node. It reaches back to the changed node's cordon or NotReady run (at most 1 h). A cordon, an outage or history that starts diverged is not a start.
- **Steps:** derived per node from consecutive snapshots: `cp_upgrade` (static-pod changes, merged within 10 min), `node_cordon` (cordon to uncordon), `node_drain` (cordon to upgrade start: node lists don't show evictions), `node_upgrade` (NotReady-while-cordoned or version change, to Ready), `node_uncordon`, and `node_replace` (join to Ready, or leave). Explicit events are added as given. Ids hash (kind, node, start), so they are stable as history grows.
- **Kind:** cluster-api if `cluster_api=True`; kubeadm when a `cp_upgrade` precedes other nodes' steps; managed-nodepool when nodes are replaced; else manual.
- **End:** every node on `to_version`, schedulable, not NotReady, with no active upgrade window, held for `endGraceMinutes`.
- **Fault-equivalent replays** (S1, S4 on Tier 1, where versions never change): pass a `RolloutSpec` and `StepEvent`s. A node whose explicit `node_upgrade`/`node_replace` event has ended counts as upgraded.
- **Cohorts from node labels** (2026-12-23; crds.md "Cohorts from node labels", data-formats §5): `RolloutSpec.upgraded_selector` (a `graph.selectors.LabelSelector`, parsed by `rollout.upgraded_selector`, which refuses empty selectors) is matched against `NodeState.labels`, which holds only the keys some monitor's selector names. With it:
  - `upgraded` is the union of the version rule and the matching nodes; a node that stops matching is `pending` again;
  - a node that starts matching gets a `node_upgrade` as if its version changed then (from the NotReady run just before, else an instant; ending at the match, or at Ready), and the `node_upgrade` it already had in the cordon it is still in is extended instead of a second one (`_NodeSteps.matched`), so `did` has a time anchor;
  - without a target (no `toVersion`, no version change since the start) `to_version` = `from_version` (as observed), and the version rule is off whenever `from_version` is on `to_version`;
  - the end needs every node matching instead of every node on `to_version`;
  - the start and the rollout id are unchanged (a monitor starts at its creation; the id never hashes the spec's content).
  Without a selector the output is the reference builder's byte for byte (`tests/runtime/test_runtime_rollout_selector.py`, with label noise in random histories).
- **Known gap:** in a manual in-place upgrade without a cordon, the first node's reboot is recognised only once its new version shows. The context then reaches back, but detections already sent in real time stay untied.

## Modes

| Mode | Question | Method | Catches | Blind to |
|---|---|---|---|---|
| `step` | Did the cluster change when step k began? | Pre/post windows around each `step.ts_start` on cluster-level features: robust z-score of the mean shift, or CUSUM / Bayesian online change points | Cluster-wide breaks triggered by a step (S1, S5) | Slow, delayed effects |
| `cohort` | Do upgraded nodes behave worse than pending ones now? | Difference-in-differences per feature: (upgraded post − pre) − (pending post − pre), standardized; permutation p-value over node labels | Node-local regressions (S4, runtime or kubelet config) | Breaks that hit both cohorts (S1) |
| `baseline` | Is this entity unlike its own history? | A detector-specific model fit on clean history | Drift, resource pressure (S7) | Changes masked by normal variance |

**Drain masking.** Exclude a node's pod-churn features (restarts, pending pods) from `[cordon, uncordon + 2 min]`, or add the drain indicator as a covariate. Drains cause churn by design. Built as exclusion: `apply_drain_mask` drops the churn rows of **every** node, and the cluster's, while `upgrade_window` (agent) or `drain_state` (core's cache) is 1 on any node and for the churn grace after, because evicted pods land on other nodes. The grace is `drain_grace_seconds(windowSeconds)` = max(120 s, the rate window), so 120 s at the defaults; a fit at a coarser step F adds F − windowSeconds, since its mask inputs were sampled every F. It applies to fits and scores alike. Outside a rollout, `node_ready` and `agent_silent` are never masked.

**Masking during rollouts** (`apply_rollout_mask`, applied whenever `evaluate` or `fit` gets a context):
- Every node's churn (and the cluster's) during each step plus the churn grace, so replays without mask inputs behave like the live path.
- `node_ready` and `agent_silent` of a node inside its own `cp_upgrade`/`node_upgrade`/`node_replace`, until the step ends plus `upgradeGraceSeconds` (180), and at most `maxUpgradeMaskMinutes` (10) after it began. This closes the D1 gap: a reboot during its upgrade step raises nothing, but a node that never comes back (S9) fires after the cap, tied to its open step.
- `agent_silent` on every node during a `cp_upgrade` (a single API server restarts).
- A node NotReady outside its own steps (S15 during a rollout) still fires, untied.

**Step mode as built** (`mean-shift`): a robust z-score of the mean shift, chosen over CUSUM because it needs no tuning of a drift constant and explains itself as "fell to x, expected m".
- The input is a cluster series per rollout feature: the per-window median over nodes not in their own upgrade, or the feature's own cluster series.
- The reference is the `preWindows` (30) up to the step: median and max(1.4826 × MAD, noise_floor).
- The score is min(the mean of the post-step points within `stepHorizonWindows` (15), the smaller of the last two post-step points), both in the feature's bad direction. It finds a break two windows after the step and ignores one-window dips.
- A change already visible at the step's last reference point is not blamed on it (onset guard). Steps that share a start are one change point.

**Cohort mode as built** (`did`): a difference-in-differences of each node's post median (the last `cohortPostWindows` (5) after its steps settled) against its pre-rollout median.
- The scale is the pending cohort's robust spread, floored by noise_floor.
- **Shared-shift guard:** a pending-cohort median shift of 4 scales or more means cluster-wide (S1): no cohort detection.
- The cohort test is z_T with a seeded one-sided permutation p over node labels (exact when there are at most `permutations` arrangements). The node test is z_u with an exact rank p.
- A p-value gates only when the cluster has enough nodes for it to reach `alpha`; on kind the z-score decides and the explanation shows p.
- One detection per upgraded node with z_u ≥ 2.
- New nodes (surge) use the cluster's pre-rollout median as their reference. Nodes still in their steps are left out.

**Large-cluster mode** (core's `core.largeCluster`; data-formats §5 "Large-cluster mode"; config.md). At 5,000 nodes a per-node query returns 5,000 series per feature per window, and a rollout's frame reaches back to before its start, so core samples nodes for the modes' methods instead of aggregating in the store.
- **Why sampling, not store-side aggregation.** `did` needs each node's own delta (post minus pre, over its own settled windows), the MAD of the pending deltas, a permutation over node labels and per-node naming. A per-cohort quantile or mean computed by the store (a recording rule, or `on(node) group_left` against a cohort series core exports) gives none of that, and the cohort mean of medians is not the median of deltas. Step mode's median must leave out each node's points inside its own upgrade step, which changes per window; core does not remote-write such a series. A stable sample keeps both methods' math unchanged.
- **Samples** (`runtime/sampling.py`, `rollout_sample(ctx, end=, size=, params=)`): the median sample is the `size` nodes first in BLAKE2b hash order (uniform, for `mean-shift`); the cohort sample is the `size` eligible pending nodes first in hash order plus `size` settled upgraded nodes, the ⌈size/2⌉ that settled last then hash order (for `did`). Cohorts at most `size` are taken whole.
- **Frames.** `FeatureExtractor.extract_sample(start, end, nodes=, features=engine.sample_features())` reads the sampled nodes' rollout features over the rollout's span, each mask input once as a `cluster` row (`max(...)` over every node, `drain_state` the maximum of the kept samples), and takes no new provider or fallback samples. `RuntimeEngine.evaluate(window, ctx, sample=SampleFrame(frame, sample))` gives `mean-shift` the median sample's rows and `did` the cohort sample's (`evaluate(..., frames=)`); configured detectors (baseline, and `isolation-forest`'s cohort mode, which reads only each node's latest settled windows) score the base frame over the always-on lookback. `drain_drop` treats a `cluster` mask row as any node's. Node queries joining through `kube_pod_info` (`group_left`) go once per time chunk over every node instead of once per node batch.
- **Trade-off** (tests in `tests/runtime/test_runtime_sampling.py`): with `size` at least the cluster's node count the detections are identical; a cohort-wide regression gives the same recommendation from a 16-node sample of 200 nodes; a node that breaks right after its upgrade is among the newest settled and is compared as before. The documented difference: a fault that starts on an upgraded node after it left the newest half, outside the hash sample and past `stepHorizonWindows`, is not named by cohort mode and its baseline detection is not tied, so the recommendation stays `continue` where every node gave `pause` (the incident path still sees the detection). The median of a uniform sample of `n` has a standard error of about 1.25 σ/√n, absorbed by the reference MAD; `z_T` uses the sampled counts, so it is valid for the sample and smaller than over every node.
- **Cost at 5,000 nodes** (`python -m kubepulse.service.scale`): a 12-hour rollout's window reads 4.6 M points instead of 41.4 M; the always-on window 578 requests instead of 870, the same 3.47 M points (baseline scoring stays per node).
- Per-node rollout masks and step mode's medians group rows by node once (`masking.rows_by_entity`): the old loop compared every row with every node (O(rows × nodes)).

## Detectors

| Name | Library | Use |
|---|---|---|
| `rules` | built-in | Static thresholds (`probe_* < 0.5`, `node_ready == 0`, `agent_silent == 1`, `oom_kills_rate > 0`, `container_restarts_max >= 3`, later `eviction_failures > 3/5m`). This doubles as E2's "static alert rules" baseline |
| `holt-winters` | statsmodels `ExponentialSmoothing` | Baseline mode; residual z-score; daily seasonality when the history allows |

**`rules` as built.** Active: `probe_cross_node_success`, `probe_dns_success` and `probe_large_payload_success` `< 0.5`, `node_ready == 0`, `agent_silent == 1`, `oom_kills_rate > 0` and `container_restarts_max >= 3` (2026-12-22, from S7). `eviction_failures > 3/5m` joins when its feature exists. Only the latest window is judged (no `for:`), and a missing sample never fires. A probe feature is the mean of the window's rounds, so it fires when more than half of them failed: a total failure fires within two windows of its onset (in the first window when it starts early enough), and three failed rounds in four read 0.25 (risk 0.8). Risk is `0.6 + 0.4 × d`, where `d` is how far past the threshold the value is, as a fraction of the distance to the end of the range; for the two counts, which have no range end, a saturation point (5 OOM kills a minute; 6 restarts, twice the threshold), uncalibrated until E2's ECDF calibration. No params: the thresholds are frozen in code and documented here, as E2 needs for the baseline.

Where the thresholds come from (E2 must report this for the baseline):

| Rule | Source | Status |
|---|---|---|
| `probe_* < 0.5`, `node_ready == 0` | The design's rule list | KubePulse's |
| `agent_silent == 1` | crds.md "Heartbeat": a Lease older than its own `leaseDurationSeconds` | KubePulse's |
| `oom_kills_rate > 0` | The design's rule list, and awesome-prometheus-alerts' "Kubernetes container oom killer" (samber/awesome-prometheus-alerts `_data/rules.yml`, master on 2026-12-22, and unchanged at commit 4d26719, 2022-04-18): `(kube_pod_container_status_restarts_total - kube_pod_container_status_restarts_total offset 10m >= 1) and ignoring (reason) min_over_time(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}[10m]) == 1`, description "has been OOMKilled {{ $value }} times in the last 10 minutes", no `for:`. kube-prometheus' Kubernetes rules (manifests/kubernetesControlPlane-prometheusRule.yaml on main, read 2026-12-22) have no OOM alert; its other rule files were not checked. | Published condition (any OOM kill); our range is the rate window instead of 10 minutes |
| `container_restarts_max >= 3` | **UNVERIFIED** as a published threshold (see below) | KubePulse's, from the kubelet's back-off |

Why the restart rule has no published threshold:
- The current published crash-loop rules read the waiting reason, not a count. kube-prometheus `KubePodCrashLooping` (manifests/kubernetesControlPlane-prometheusRule.yaml on main, generated from kubernetes-mixin `alerts/apps_alerts.libsonnet`, both read 2026-12-22): `max_over_time(kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff", job="kube-state-metrics"}[5m]) >= 1` with `for: 15m`, severity warning. awesome-prometheus-alerts "Kubernetes pod crash looping": the same expression with `for: 2m`.
- The older count-based ones do not carry over to a rule without `for:`. kube-prometheus v0.4.0 (manifests/prometheus-rules.yaml): `rate(kube_pod_container_status_restarts_total{job="kube-state-metrics"}[15m]) * 60 * 5 > 0` with `for: 15m` ("is restarting {{ printf "%.2f" $value }} times / 5 minutes"): without its hold it fires on any single restart. awesome-prometheus-alerts at commit 4d26719 (2022-04-18): `increase(kube_pod_container_status_restarts_total[1m]) > 3` with `for: 2m`: the kubelet's back-off allows at most 3 restarts of one container in any minute, so it fires only when `increase()`'s extrapolation pushes 3 above 3.
- So the count is ours, from the kubelet's documented back-off (Kubernetes docs, Pod lifecycle, "Container restarts", read 2026-12-22): "the kubelet restarts them with an exponential backoff delay (10s, 20s, 40s, …), that is capped at 300 seconds (5 minutes)". A third restart inside the 2-minute rate window needs back-to-back failures (at least 30 s of back-off between the first and the third), which one node reboot (every container restarts once: 1) or one liveness kill never gives. A crash loop's opening burst reaches it (S7's fault run had 6 restarts within about 342 s of the first kill, so runs of about 6 s: restarts 16 s and 26 s apart, 3 in the first window); after the burst a loop restarts about every 5 minutes and the rule goes quiet, while the incident engine's `crash_loop` and `oom` rows keep the incident open. `>= 3` rather than `> 2` because Prometheus' `increase()` extrapolates, so two restarts can read 2.1. With the alpha feature gate `ReduceDefaultCrashLoopBackOffDecay` (back-off from 1 s, capped at 60 s), loops restart faster and reach it sooner.
- A crash loop slower than about 45 s per run never reaches 3 in 2 minutes: the `KubePodCrashLooping` condition (a `crashloop_containers` feature from `kube_pod_container_status_waiting_reason`, STABLE in v2.21.0) would catch it, and is the next candidate if E2 wants the published rule as written.

The two features behind the new rules (data-formats §5, v1 definitions; `features.yaml`) are **rule-only**: neither `baseline` nor `rollout`. `pod_restart_rate` already models restarts per node for `holt-winters` and `isolation-forest`; a second restart feature would make the forest count every restart burst twice, and both are zero in nearly every clean window, so a model has little to learn. Refits do not read them, so the fit plan and the golden are unchanged. A detection on them is never tied to a rollout, so it reaches incidents but never a recommendation. `container_restarts_max` is churn (masked during drains; its range is the rate window, which the churn grace covers); `oom_kills_rate` is never masked. To let the models read them, set `baseline: true` and expect the fit-plan numbers (60 s up to 28 nodes, 480 s at 200) to move.

**`holt-winters` as built** (params in config.md):
- One model per (entity, feature) for the `baseline: true` features, nodes and the cluster.
- No model, and so no score, below `min_history_minutes` of observed points. A constant series gets a constant model. Interior gaps are filled linearly for the fit only, and sigma comes from observed points only.
- Seasonality only with 2 full seasons observed, using statsmodels' heuristic initialisation. The trend is off unless `trend: true`.
- Scoring follows new points from the fitted end state with the parameters fixed. This is the statsmodels recursion, and a test checks parity. Updates are clipped to ±3 scale, so a fault keeps standing out.
- `z = residual / max(1.4826 × MAD, noise_floor)`. The sustained score is `min(|z_t|, |z_t−1|)` when both are on the feature's bad side (`risk.sustained_bad`), else 0. Risk is piecewise linear through (2, 0), (4, 0.6), (6, 0.8), (10, 1). A one-window spike scores 0.
- **Fit step** (config.md, holt-winters): a fit at a step F coarser than the window W uses only the F-grid points; `min_history_minutes` and seasonality count on that grid. The model is then converted for scoring every W (`to_scoring_step`): `α_W = 1 − (1 − α_F)^(W/F)`, likewise β, the trend × W/F, the seasonal states interpolated periodically from the F phases to the W phases with γ unchanged, and σ kept. At F = W nothing is converted. The metadata keeps the fitted (F) parameters and seasonal periods, plus `fit_step_seconds`.
- Metadata (fit window, fit step, points, alpha, beta, gamma, sigma, `fingerprint` per series, seed, statsmodels and numpy versions, `fit_runs` from `history.attrs["run_ids"]`) goes to `<data-dir>/models/holt-winters/<cluster>/metadata.json`. Models are refit from the store at start-up, not loaded.

**Clean-history fits** (`RuntimeEngine.fit`). A fit leaves out the drain-masked rows, the history's newest window (it is scored before it is learned), the rows the NodeReport fallback filled (`frame.filled_rows`, "Features" above: scored, never fitted), and every point a detection at or above `investigate` named. The window before each such point goes too, because the sustained score used it. At a coarser fit step F, a flagged time marks the first F-grid point at or after it. Flags are forgotten after `history_hours`, so a fault lasting longer than that becomes the new normal. The exclusions are one boolean mask over the history (`drain_drop`, `rollout_drop`, and an `isin` over integer series-and-time keys for flags), so the history is copied once.

- **Flags survive restarts.** When a leader term starts, `service/detections.py` reads the stored detections of the last history at or above `investigate` (`Store.flag_sources`) and passes them to `RuntimeEngine.restore_flags` before the term's first fit. A due refit waits until that read succeeds. No migration: the detections table is the record.
- **Stop flag.** Each leader term has its own `threading.Event`, set when the term ends or core shuts down. The extraction checks it between queries, and the engine and `holt-winters` between detectors and series. `Interrupted` ends the window; the previous models stay, and the refit is still due.
| `isolation-forest` | scikit-learn `IsolationForest` 1.10.0 (seeded; PyOD's `IForest` wraps it, ADR-0006 amendment) | Baseline and cohort, on multivariate per-node vectors. Default on |
| `toto` | Datadog Toto (`toto-ts`, Apache-2.0; weights `Datadog/Toto-Open-Base-1.0`, 151M parameters, Apache-2.0) | Forecaster; anomaly score = standardized residual against the predictive interval. Optional, offline first. Not installable beside core (UNVERIFIED, never run) |
| `chronos` | `chronos-forecasting` 3.0.0 (amazon-science, Apache-2.0) with Chronos-Bolt tiny or small weights (Apache-2.0) | Same as `toto`. Optional (the `foundation` extra), offline first |

Sources, licences, revisions and sizes: `docs/research/foundation-forecasters.md`. The foundation models are the `foundation` extra (`cd core && uv sync --extra foundation`: chronos-forecasting plus CPU-only torch); the default install and image do not include it. Weights are never downloaded at start-up: `kubepulse models fetch NAME --dest DIR` fetches a pinned revision with sizes and sha256 checked, and the chart mounts that directory as `modelPath` (not built in the chart yet).

**`isolation-forest` as built** (params in config.md; `isolation_forest.py` docstring):
- **Vectors:** per node and window, the `baseline: true` features, each standardised against the node's own clean history, `z = (x − median) / max(1.4826 × MAD, noise_floor / 2)`, then a dead zone `v = sign(z) × max(|z| − deadzone_sigmas, 0)` (2). Without the dead zone, noise in the features that did not move dilutes an anomaly in two of seven features into an ordinary score; with the full noise floor as the scale, quiet features never leave the dead zone and the forest has nothing to split on (both measured while building it).
- **Forests:** pooled over nodes, one for the `full` vector (features that at least half the eligible nodes have) and one `steady` vector without the churn features, which scores a node while drain masking drops its churn. At least 2 features; the cluster entity is not scored. Training vectors are complete rows on the fit grid, at most 200,000 (seeded sample). Fit steps: every multiple of the window up to 15 minutes, so `holt-winters` decides the grid when both run.
- **Score:** `s = −score_samples`; `t` = the training scores' (1 − contamination) quantile, `m` = their maximum; excess `e = (s − t) / (m − t)`. Baseline: sustained `min(e_t−1, e_t)`, risk through (0, 0), (1, 0.6), (1.5, 0.8), (2, 1.0). A forest whose vectors are all equal is `constant` and scores nothing.
- **Cohort:** per node, the median excess over its last `cohortPostWindows` settled windows (a majority present); silent when the pending median is ≥ 1 (cluster-wide, S1); an upgraded node's risk is the anchors at `e_u − max(e_pending, 0)`, reported only when its strongest signal is a rollout feature (CPU and memory move with drains).
- **Bad direction:** each standardised deviation in its feature's good direction is set to 0 before the dead zone and the forest (`_bad_only`); training is unchanged (two-sided). So an improvement can neither raise the score nor be named, and a bad-direction anomaly scores as before. Zeroing at the input, not only dropping good features from the explanation, was measured on 2026-12-20: with two-sided scoring, three probes recovering from 0.78 to 1.0 on one node raised risk 0.82 to 1.0 over three seeds, each time blaming CPU, memory or pending-pods noise just past its dead zone; zeroed, nothing.
- **Explanation:** per-feature deviation (not path attribution): features beyond the dead zone **in their bad direction**, ranked by `|z|`, weight `|z| / Σ|z|`, delta = observed − node median. None: no detection.
- **Known limits, measured:** the score saturates near the most isolated clean vector, so magnitude beyond the training range does not raise it. On synthetic busy nodes, two features moving 5 noise floors together scored 0.20 to 0.75 over five seeds (reported, rarely `investigate`); three features scored 0.79 to 1.0. A feature that never left its dead zone in clean history is invisible to the forest. Rules and `holt-winters` cover single-feature faults. E2's per-detector ECDF calibration replaces this mapping.
- Metadata (forests with thresholds, per-node baselines, `fingerprints` by feature, seed, fit runs, scikit-learn and numpy versions) to `<data-dir>/models/isolation-forest/<cluster>/metadata.json`; no pickles.

**`chronos` and `toto` as built** (`forecaster.py`):
- Zero-shot: `fit` records the seed only, and they are not `Scheduled`. Their `context_seconds` (`(context_windows + 2) × window`) extends the engine's lookback.
- Per (entity, feature) of the `baseline` features, nodes and cluster: a series with values at both scored windows and `min_history_minutes` of observed context is scored. The context is the `context_windows` grid points before the two scored windows (never the scored ones), NaN for missing. One batched 2-step forecast gives q0.1, q0.5, q0.9; `scale = max((q0.9 − q0.1) / 2.563, noise_floor)`; `z = (observed − q0.5) / scale`; sustained in the bad direction and mapped as `holt-winters` (`sustained_bad`, `sigma_risk`). Nothing is fitted, so nothing is invalidated by a definition change.
- Backends behind the `Forecaster` protocol: `ChronosBackend` (`BaseChronosPipeline.from_pretrained(modelPath, device_map=device, dtype=float32)`, `predict_quantiles`; NaN handled by the pipeline's own mask) and `TotoBackend` (each entity's features as the variates of one `MaskedTimeseries`; leading NaN as padding, interior NaN carried forward for the context; quantiles from `num_samples` seeded samples). Tests use a fake.
- Unavailable (libraries, weights, or a load failure): logged once with the reason class, never a path; the detector then scores nothing. `threads` torch threads (default 1); with more, process CPU time is charged.

**Offline replay** (`replay.py`, `kubepulse replay --frame FILE [--config FILE] [--detector NAME] [--model-path DIR] [--context FILE] [--start TS] [--end TS] [--seed N] [--run-id ID] [--per-window] [--out FILE]`): walks the frame's window grid and at each end refits when due (fit plan, history slice at the fit step with the plan's features) and evaluates the lookback slice, exactly as `service/detections.py` does from the store. With a RolloutContext JSON, each window sees `context_at(ctx, now)` and a recommendation. The report (`kubepulse-replay/v1`) lists the detections, recommendations and `cost` per detector (CPU seconds and latency per window: mean, p95, max; peak RSS; refits). Frames: JSON Lines, CSV, or Parquet with pyarrow (data-formats §5, "Stored frames"). Parquet export from E2 runs is not built yet.

**Cost as measured** (synthetic data only, `detector_cost.py` in the build session's scratchpad: 3 nodes × 9 features plus the cluster's pending pods; Intel i5-10300H, 8 logical CPUs, Windows 11, Python 3.12, torch 2.16.0+cpu, 2026-12-19):

| Detector | Per window: CPU s mean (p95) | Latency ms mean (p95) | Peak RSS | Load or refit |
|---|---|---|---|---|
| `chronos` Chronos-Bolt tiny, 22 series × 512 context, 1 thread | 0.17 (0.20) | 171 (215) | 449 MiB (85 MiB before load) | load 13 s wall, 11.6 s CPU (mostly importing torch and transformers) |
| `chronos` Chronos-Bolt small, same, 1 thread | 0.71 (0.92) | 739 (1,014) | 611 MiB | load 9.6 s wall, 9.3 s CPU |
| `chronos` Chronos-Bolt small, same, 4 threads (process CPU) | 1.38 (1.56) | 419 (581) | 613 MiB | load 8.5 s |
| `isolation-forest` 3 nodes, 72 h history at 60 s (12,960 vectors) | 0.010 (0.016) | 12 (14) | 177 MiB | refit 2.5 s CPU (first fit includes importing scikit-learn) |
| `isolation-forest` 200 nodes, 72 h at a 420 s fit step (123,400 vectors) | 0.077 (0.094) | 79 (103) | +193 MiB over the synthetic frame | refit 5.1 s CPU |

No detection fired in the 30 measured windows of each case. Toto: not measured (not installable beside core). The real-model test (`KUBEPULSE_TEST_CHRONOS_MODEL=DIR`, foundation extra) passes with Chronos-Bolt tiny and small: a drop at window 380 is found by 381 and nothing fires before it.

## Risk and recommendation

- Per detection: `risk ∈ [0,1]`. Per window: cluster risk = max over detections, weighted by mode (step and cohort count more during an active rollout).
- Recommendation thresholds come from `intelligence.runtime.thresholds` (`investigate`, `pause`), with hysteresis: raise after `raiseWindows` consecutive windows, clear after `clearWindows`.
- Explanations list the top 3 contributing signals as `(feature, entity, delta, weight)` with a sentence template. No LLM is needed here.

**As built** (`recommend.py`; weights in `intelligence.runtime.rollout.weights`):
- Window risk = max over **tied** detections of weight[mode] × risk: step 1.0, cohort 1.0, tied baseline 0.75. So a node that never came back after its upgrade (rules 1.0) gives `investigate`, not `pause`.
- Level by thresholds.
- Hysteresis: the action rises to the highest level each of the last `raiseWindows` windows reached, and falls, once each of the last `clearWindows` windows was below it, to the highest level among them.
- `reasons` = this window's tied detection ids at or above `investigate`, kept while clearing.
- `hysteresis.state` = the raw level of this window; `since` = when the action last changed.
- `advance()` is the pure step. `Recommender` keeps one `HysteresisState` per rollout id (`state`, `restore`, `forget`).

## Outside rollouts

- Core also calls `runtime.evaluate(window, None)` every window, with rules and baseline mode only (core-service skill).
- Every detection at or above `investigate` goes to the incident controller (data-formats §9). Only detections tied to an active rollout's steps or cohorts affect a RolloutMonitor recommendation, which is the S8 attribution rule.
- **Tying, as built** (`recommend.attribute`): step and cohort detections are tied by construction. A baseline detection is tied when all of these hold:
  - it is on a node;
  - that node has an upgrade step that started at or before the detection and ended at most `stepHorizonWindows` before it (or is open);
  - one of its signals is a rollout feature moving in its bad direction. A drained node's CPU falling is not.

  Everything else keeps `rollout_id` and `step_id` null.
- Keep `contributing_signals` precise. They become the incident's `D` evidence items and, when no rule matches, its likely cause.

## Rules for research validity

- Fit on **control runs and clean history only**, and record the fitting run ids in the detector's model metadata.
- Seed everything. Report cost per window for every detector.
- Never tune per scenario. One configuration per detector across all E2 scenarios. Choose it on control runs, then freeze it.

## Tests

Where they live and what to run:
- Detector, feature, engine and rollout-context tests are in `core/tests/runtime/`; the detection loop, rollouts and the node history are in `core/tests/service/`. Synthetic signals come from the top-level helpers `runtimesignals.py` (with `FrameExtractor`, the fake metrics store) and `rolloutsignals.py`.
- While working: `make test-core-affected` (a change under `kubepulse/runtime/` also runs `api`, `cli` and `service`), or one folder with `make test-core-pkg PKG=runtime`. `make test-core-quick` skips the scale tests marked `slow` (the 200-node refit, the 2,000-node history).
- At handoff: the affected tests with their fan-out, plus `cd core && uv run ruff check . && uv run ruff format --check . && uv run mypy kubepulse`. The full suite (`cd core && uv run pytest -q`) runs once before a commit or when asked.

Synthetic-signal unit tests covering:
- a step drop at a known step (step mode detects within 2 windows)
- one bad node in the upgraded cohort (cohort detects; step stays quiet)
- a cluster-wide drop at step 1 (step detects; cohort raises **no** cohort-specific detection)
- seasonal noise without faults (no detection above `investigate`)
- churn during a drain window (no detection thanks to masking)

The rollout slice (built: `test_runtime_modes.py`, `test_runtime_rollout.py`, `test_runtime_recommend.py`) covers all of those, plus:
- a break that began before a step, and a one-window dip after one (not blamed)
- a surge node against the pre-rollout level
- nodes still in their steps are left out
- a cohort-wide regression in a 30-node cluster (sampled permutation p)
- seeded determinism
- a reboot inside its upgrade step (masked; without the context the rules fire at 1.0)
- an upgrade step that never ends (fires after the cap, tied)
- `cp_upgrade` masking agent silence everywhere
- the seasonal test runs a whole rolling upgrade with a real reboot, and the recommendation stays `continue`
- rollout context: kubeadm, nodepool surge, manual, patch upgrades, Cluster API, non-starts, explicit monitor and step events, two rollouts, end and grace reset, stable ids
- hysteresis timing (raise after 2, clear after 5, step-down), weights, attribution, S8, and the §5 shape

Baseline mode (built) also covers:
- a step drop on one node's probe: rules in the same window, holt-winters within 2 windows, including a drop to 0.6 that the static rules cannot see
- a slow drift
- constant, gappy and too-short series
- a stale model
- determinism with a seed
- metadata and cost
- registry behaviour
- the PromQL text of every query
- churn on a node that is not drained while another node drains (masked), and churn after the grace plus the rate window (detected)
- semver ordering of versions: `rc.9` before `rc.10`, a pre-release before its release, build metadata never newer

OOM kills and restarts (2026-12-22; `test_runtime_rules.py`, `test_runtime_feature_gaps.py`, `test_runtime_features.py`):
- S7's shape: one container OOM-killed, then crash-looping under the kubelet's back-off (runs of 6 s): both rules fire in the window of the first kill (risk 0.72), the restart rule only during the opening burst, the OOM rule while kills stay in the rate window; a node with no OOM kill reads 0 and raises nothing
- below the rules: a loop restarting once per back-off cap, two restarts in a window (also 2.2, as Prometheus extrapolates), and a node reboot restarting 12 containers once each (the node's `pod_restart_rate` is high; the worst container restarted once)
- drain masking: `container_restarts_max` masked on every node while any node drains, firing again after the grace; `oom_kills_rate` fires during the drain; without the drain the masked restarts fire
- a missing sample in the latest window judges nothing; the risk mapping and deltas of both rules; every rule's feature exists and fires only on its bad side
- the PromQL over raw samples, on both stores' semantics (the gap harness learned `increase()` and `or on (...)`): only restarts of OOM-killed containers count; an OOM kill long ago (the reason gauge still 1, no restart) and a container with no reason series both read 0; the worst container, not the node's sum; no row in a collector gap and rows again after it
- the catalogue: both rule-only (`baseline` and `rollout` false), the worst container churn and OOM kills not, units, noise floors, bad direction, and their fingerprints follow `$span` and `$window`

Slice 3c (`test_runtime_isolation_forest.py`, `test_runtime_forecaster.py`, `test_runtime_replay.py`):
- `isolation-forest`: two features moving together reported within 2 windows, three reaching `investigate` within 2; a one-window spike scores nothing; seasonal noise (CPU, memory and pending pods on a cycle) stays below `investigate`; drain churn masked (and detected on every node without the mask); the steady vector still scores during a drain; too little history and a late node give no score; seeded determinism (and the seed reaches the forest); cost and metadata; a stale model; a constant forest; cohort: S4 shape named, the S1 shape not a cohort story, a CPU shift on an upgraded node not a rollout risk; params; fit steps; a coarse fit step
- forecasters (fake backend): a step drop within 2 windows, a one-window spike, the interval-to-scale mapping and the noise floor, scored windows never in the context, NaN reaches the backend unimputed, too little history (no forecast call), seed and determinism, unavailable and failed loads (logged once, no path), a wrong forecast shape (an engine error), the engine's lookback, cost and metadata, params; opt-in real models (`KUBEPULSE_TEST_CHRONOS_MODEL`, `KUBEPULSE_TEST_TOTO_MODEL`)
- replay: the live loop (`DetectionLoop._work` over the synthetic store, with rules, holt-winters and isolation-forest) and the replay of its exported JSON Lines frame give identical detections per window; frame files; the window grid; `context_at`; the `replay` command; `models fetch` against a mock transport (checked, refused, kept)

Refits at scale (`test_runtime_refit_scale.py`; review 2026-12-17):
- a 200-node, 72-hour refit against a synthetic metrics store over HTTP, in a fresh interpreter: no answer over the 4 MiB budget, every feature present, peak RSS growth under 250 MiB (before the change: 1,481 MiB with the cap lifted, every node query `too_large` with it)
- a 3-node golden (`tests/data/runtime/refit-small-cluster.json`, recorded with the code before the change by `refitgolden.py`): three refits and every detection identical, with one query per feature and with forced node batches. Regenerate it only for a deliberate behaviour change (done once, 2026-12-20: `fingerprint` per series and the explanations' direction note; a diff showed the same 28 detections, ids, risks and signals)
- the fit plan per cluster size, coarse-step models (a drop found within 2 windows, the conversion), node batches and escaping, a failing batch, the columnar frame, flags on a coarse grid, restored flags after a restart, the stop flag, and the coarse drain grace
- in `test_service_detections.py`: a term ending mid-refit frees the worker at once, flags restored from the store before the first fit (and a refit held back while that read fails), and `feature_errors` and `fit_step_seconds` in the report

Bad direction and definition fingerprints (`test_runtime_bad_direction.py`, `test_runtime_fingerprints.py`; 2026-12-20):
- per detector (`holt-winters`, the forecasters with the fake backend, `isolation-forest` over three seeds, `mean-shift`, `did`): a success feature rising raises nothing and falling detects within 2 windows; a saturation feature (CPU, memory, restarts, pending pods) rising detects and falling raises nothing; explanations name the direction and say it is bad
- `isolation-forest`: an improvement with a bystander just past its dead zone raises nothing (why good deviations are zeroed at the input)
- the live case replayed through rules, holt-winters, isolation-forest and a forecaster together: DNS success climbing from about 0.78 to 1.0 raises nothing, while the model's expectation (about 0.77, scale = noise floor) shows a two-sided score would have reached `investigate`
- the catalogue table, `sustained_bad`, every rule firing on its feature's bad side, and validation (missing, invalid, on a mask, `both` on a rollout feature)
- fingerprints: the spec's recipe recomputed independently; they change with the query (the pre-2026-12-19 DNS query), the unit, the provider and the window semantics of the variables used, and not with documentation, `noise_floor`, `bad_direction` or flags
- a `holt-winters` model fitted under the old DNS definition stops scoring at once (the cross-node model goes on), is discarded by `refit_due` before its hour is up, and scores again after the refit; a renamed series waits for `min_history_minutes`; an `isolation-forest` fit stops scoring as a whole and is refitted; flags under the old definition are pruned, restored flags take the current one
- a mutation check run while building it: with two-sided scoring put back, 12 of the direction tests fail; with discarding switched off, 4 fingerprint tests fail

The helpers are in `core/tests/runtimesignals.py`, `core/tests/rolloutsignals.py` and, for refits at scale, `core/tests/syntheticstore.py` (a deterministic store for any node, feature and time, in process or over HTTP):
- `replay()` drives a `RuntimeEngine` the way the leader loop does, and `replay_rollout()` the way the RolloutMonitor loop will.
- `FakeForecaster` (in `runtimesignals.py`) stands in for a Chronos or Toto backend.
- `History` builds node-list snapshots.
- `upgrade()` gives a node's cordon, drain, upgrade and uncordon steps.

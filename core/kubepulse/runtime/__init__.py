"""Runtime intelligence: features, rollout context, detectors, modes and recommendations (Phase 2).

Built:
- the feature catalogue and extractor (`features`) and drain masking (`masking`);
- the `rules`, `holt-winters` and `isolation-forest` detectors and the optional `chronos` and `toto`
  forecasters (`detectors`), their registry (`registry`), pinned model weights (`models`), and risk
  and explanations (`risk`);
- the rollout context (`rollout.build_rollout_context`), masking during rollouts
  (`masking.apply_rollout_mask`), and step and cohort modes (`detectors.mean_shift`, `detectors.did`);
- attribution and recommendations with hysteresis (`recommend`);
- evaluation (`engine.evaluate`, `engine.RuntimeEngine`): always-on without a context, and every
  mode with one;
- offline replay of stored frames (`replay`).

See the detector-plugin skill and data-formats §5. Import the submodules directly: this package
imports nothing, so pandas, statsmodels and scikit-learn load only when runtime code is used (torch only
when a forecaster scores its first window).
"""

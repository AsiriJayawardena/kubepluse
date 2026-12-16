"""Runtime intelligence: features, rollout context, detectors, modes and recommendations (Phase 2).

Built: the feature catalogue and extractor (`features`), drain masking (`masking`), the `rules` and
`holt-winters` detectors (`detectors`), their registry (`registry`), risk and explanations (`risk`)
and the always-on evaluation (`engine.evaluate`, `engine.RuntimeEngine`). Rollout context, step
and cohort modes, and recommendations with hysteresis are the next slice. See the detector-plugin
skill. Import the submodules directly: this package imports nothing, so pandas and statsmodels load
only when runtime code is used.
"""

"""holt-winters (baseline mode) on synthetic signals: step drops, seasonal noise, constant and gappy
series, too little history, the statsmodels recursion, determinism, metadata and cost."""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import numpy as np
import pytest
from statsmodels.tsa.holtwinters import ExponentialSmoothing

from kubepulse.runtime.detectors.holt_winters import (
    HoltWintersDetector,
    HoltWintersParams,
    ParamError,
    _State,
    run_filter,
)
from kubepulse.runtime.risk import sigma_risk
from runtimesignals import (
    STEP,
    between,
    engine,
    frame_of,
    hw,
    node,
    noise,
    probe,
    replay,
    seasonal,
    ts,
)

CROSS = node("w1", "probe_cross_node_success")
CPU = node("w1", "cpu_saturation")


def first_detection(
    detector: HoltWintersDetector, values: np.ndarray, fit_until: int, scan: range
) -> int | None:
    for t in scan:
        window = frame_of({CROSS: values[fit_until : t + 1]}, start=fit_until)
        if any(d.risk >= 0.6 for d in detector.score(window, None, "baseline")):
            return t
    return None


# ---------------------------------------------------------------- detection


def test_step_drop_on_one_probe_is_detected_within_two_windows() -> None:
    """0.99 -> 0.6: above the static 0.5 threshold, so only the baseline model can see it."""
    values = probe(240, seed=1)
    drop = 200
    values[drop:] = 0.6 + noise(40, 0.005, 2)
    detector = hw()
    detector.fit(frame_of({CROSS: values[:180]}), seed=0)
    found = first_detection(detector, values, 180, range(181, 240))
    assert found is not None
    assert drop <= found <= drop + 1


def test_step_detection_reports_the_feature_and_a_negative_delta() -> None:
    values = probe(200, seed=3)
    values[190:] = 0.55
    detector = hw()
    detector.fit(frame_of({CROSS: values[:180]}), seed=0)
    (detection,) = detector.score(frame_of({CROSS: values[180:192]}, start=180), None, "baseline")
    assert detection.entity_kind == "node"
    assert detection.entity == "w1"
    assert detection.risk >= 0.8  # (0.55 - 0.99) / 0.05 is about 9 sigma
    (signal,) = detection.contributing_signals
    assert signal.feature == "probe_cross_node_success"
    assert signal.delta == pytest.approx(0.55 - 0.99, abs=0.02)
    assert signal.weight == 1.0
    assert "fell to 0.55" in detection.explanation
    assert detection.rollout_id is None
    assert detection.step_id is None


def test_a_single_bad_window_is_not_a_sustained_deviation() -> None:
    values = probe(200, seed=4)
    values[190] = 0.6
    detector = hw()
    detector.fit(frame_of({CROSS: values[:180]}), seed=0)
    for t in range(181, 200):
        assert detector.score(frame_of({CROSS: values[180 : t + 1]}, start=180), None, "baseline") == []


def test_a_slow_drift_is_detected_once_it_is_large() -> None:
    """Resource pressure (S7): memory creeping up 1 % of allocatable per window."""
    key = node("w1", "memory_pressure")
    values = 0.4 + noise(300, 0.005, 5)
    values[180:] += 0.01 * np.arange(1, 121)
    detector = hw()
    detector.fit(frame_of({key: values[:180]}), seed=0)
    hits = [
        t
        for t in range(181, 300)
        if any(
            d.risk >= 0.6
            for d in detector.score(frame_of({key: values[180 : t + 1]}, start=180), None, "baseline")
        )
    ]
    assert hits, "the drift was never detected"
    assert hits[0] < 230  # within 50 windows (0.5 of allocatable) of the drift starting


# ---------------------------------------------------------------- no false alarms


def test_seasonal_noise_raises_nothing_at_investigate_over_a_long_span() -> None:
    """10 hours, 4 nodes, 3 features each, a 2-hour season; refits every hour like the leader."""
    period, n = 120, 600
    series = {}
    for i, name in enumerate(("w1", "w2", "w3", "w4")):
        series[node(name, "cpu_saturation")] = seasonal(
            n, base=0.35, amplitude=0.15, period=period, sd=0.01, seed=10 + i, phase=i
        )
        series[node(name, "memory_pressure")] = seasonal(
            n, base=0.5, amplitude=0.05, period=period, sd=0.005, seed=20 + i, phase=i
        )
        flaky = probe(n, seed=30 + i)
        flaky[np.random.default_rng(40 + i).choice(n, 6, replace=False)] = 0.75  # lone failed rounds
        series[node(name, "probe_cross_node_success")] = flaky
    eng = engine(seasonal_periods=period, min_history_minutes=120, history_hours=6, refit_minutes=60)
    results = replay(eng, frame_of(series), range(120, n))
    detections = [d for found in results.values() for d in found]
    assert [d for d in detections if d.risk >= 0.6] == []
    node_hours = 4 * (n - 120) / 60
    assert len(detections) / node_hours < 0.1  # reported (risk >= 0.3) detections per node-hour
    detector = eng.detectors[1]
    assert isinstance(detector, HoltWintersDetector)
    assert any(m.seasonal for m in detector.models.values()), "seasonality never started"


# ---------------------------------------------------------------- constant, gappy, short series


def test_constant_series_gets_a_constant_model_and_the_noise_floor() -> None:
    detector = hw()
    detector.fit(frame_of({CROSS: [1.0] * 180}), seed=0)
    model = detector.models[CROSS]
    assert model.status == "constant"
    assert model.sigma == 0.0
    assert model.scale == 0.05
    small = frame_of({CROSS: [0.97] * 5}, start=180)
    assert detector.score(small, None, "baseline") == []
    (big,) = detector.score(frame_of({CROSS: [0.7] * 5}, start=180), None, "baseline")
    assert big.risk == sigma_risk(6.0)


def test_gappy_series_fits_on_observed_points_and_stays_quiet() -> None:
    values = seasonal(400, base=0.4, amplitude=0.05, period=1440, sd=0.01, seed=6)
    rng = np.random.default_rng(7)
    values[rng.choice(300, 90, replace=False)] = np.nan
    values[150:190] = np.nan  # a 40-minute hole
    detector = hw()
    detector.fit(frame_of({CPU: values[:300]}), seed=0)
    model = detector.models[CPU]
    assert model.status == "fitted"
    observed_at = np.flatnonzero(np.isfinite(values[:300]))
    assert model.n_points == observed_at[-1] - observed_at[0] + 1  # first to last observation
    assert model.n_observed == int(np.isfinite(values[:300]).sum())
    assert model.sigma > 0.005  # from observed points only: filled points would shrink it
    for t in range(301, 400):
        assert detector.score(frame_of({CPU: values[300 : t + 1]}, start=300), None, "baseline") == []


def test_no_score_when_the_latest_window_has_no_sample() -> None:
    values = probe(200, seed=8)
    values[185:] = 0.1
    detector = hw()
    detector.fit(frame_of({CROSS: values[:180]}), seed=0)
    window = values[180:190].copy()
    window[-1] = np.nan
    other = node("w2", "probe_cross_node_success")
    frame = frame_of({CROSS: window, other: probe(10, seed=9)}, start=180)
    assert detector.score(frame, None, "baseline") == []


def test_too_little_history_means_no_model_and_no_score() -> None:
    values = probe(140, seed=11)
    values[110:] = 0.55
    detector = hw(min_history_minutes=120)
    detector.fit(frame_of({CROSS: values[:100]}), seed=0)
    assert CROSS not in detector.models
    assert detector.skipped[CROSS] == "insufficient_history"
    assert detector.score(frame_of({CROSS: values[100:140]}, start=100), None, "baseline") == []


def test_seasonality_starts_only_with_two_full_seasons() -> None:
    values = seasonal(300, base=0.4, amplitude=0.1, period=60, sd=0.01, seed=12)
    short = hw(seasonal_periods=60, min_history_minutes=60)
    short.fit(frame_of({CPU: values[:100]}), seed=0)
    assert short.models[CPU].seasonal is False
    long = hw(seasonal_periods=60, min_history_minutes=60)
    long.fit(frame_of({CPU: values[:130]}), seed=0)
    assert long.models[CPU].seasonal is True
    assert long.models[CPU].state.season.size == 60


def test_a_stale_model_does_not_score() -> None:
    detector = hw(history_hours=3)
    detector.fit(frame_of({CROSS: probe(180, seed=13)}), seed=0)
    far = 180 + 3 * 60 + 5
    window = frame_of({CROSS: [0.1, 0.1]}, start=far)
    assert detector.score(window, None, "baseline") == []


# ---------------------------------------------------------------- the recursion is statsmodels'


@pytest.mark.parametrize(
    ("trend", "seasonal_on"), [(None, None), ("add", None), (None, "add"), ("add", "add")]
)
def test_run_filter_matches_statsmodels_fitted_values(trend: str | None, seasonal_on: str | None) -> None:
    period = 24
    t = np.arange(4 * period)
    y = 10 + 0.01 * t + 2 * np.sin(2 * np.pi * t / period) + noise(t.size, 0.3, 14)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = ExponentialSmoothing(
            y,
            trend=trend,
            seasonal=seasonal_on,
            seasonal_periods=period if seasonal_on else None,
            initialization_method="heuristic" if seasonal_on else "estimated",
        )
        result = model.fit(smoothing_seasonal=0.3) if seasonal_on else model.fit()
    p = result.params
    state = _State(
        float(p["initial_level"]),
        float(p["initial_trend"]) if trend else 0.0,
        np.asarray(p["initial_seasons"], dtype=np.float64).copy() if seasonal_on else np.empty(0),
    )
    forecasts = run_filter(
        y,
        state,
        alpha=float(p["smoothing_level"]),
        beta=float(p["smoothing_trend"]) if trend else 0.0,
        gamma=float(p["smoothing_seasonal"]) if seasonal_on else 0.0,
        first_index=0,
    )
    np.testing.assert_allclose(forecasts, result.fittedvalues, rtol=0, atol=1e-9)


def test_missing_points_carry_the_state_forward() -> None:
    state = _State(5.0, 0.5, np.empty(0))
    forecasts = run_filter(np.array([np.nan, np.nan]), state, alpha=0.5, beta=0.5, gamma=0.0, first_index=0)
    assert forecasts.tolist() == [5.5, 6.0]
    assert (state.level, state.trend) == (6.0, 0.5)


# ---------------------------------------------------------------- determinism, metadata, cost


def test_same_data_and_seed_give_identical_models_and_detections(tmp_path: Path) -> None:
    values = seasonal(300, base=0.4, amplitude=0.1, period=60, sd=0.01, seed=15)
    values[280:] += 0.4
    history = frame_of({CPU: values[:240]})
    window = frame_of({CPU: values[240:290]}, start=240)
    outputs = []
    for run in ("a", "b"):
        detector = HoltWintersDetector(
            window_seconds=STEP,
            params=HoltWintersParams(seasonal_periods=60, min_history_minutes=60),
            data_dir=tmp_path / run,
            cluster="kind",
        )
        detector.fit(history, seed=7)
        detections = [d.to_dict() for d in detector.score(window, None, "baseline")]
        metadata = (tmp_path / run / "models" / "holt-winters" / "kind" / "metadata.json").read_bytes()
        outputs.append((detections, metadata))
    assert outputs[0] == outputs[1]
    assert outputs[0][0], "the shift was not detected"
    # Scoring is pure: the same window again gives the same detections.
    again = [d.to_dict() for d in detector.score(window, None, "baseline")]
    assert again == outputs[1][0]


def test_metadata_records_fit_window_parameters_seed_and_versions(tmp_path: Path) -> None:
    import statsmodels

    detector = HoltWintersDetector(window_seconds=STEP, data_dir=tmp_path, cluster="kind kubepulse/1")
    history = frame_of(
        {CPU: 0.4 + noise(180, 0.01, 16), CROSS: [1.0] * 180, node("w2", "cpu_saturation"): [0.3] * 50}
    )
    history.attrs["run_ids"] = ["control-01", "control-02"]
    detector.fit(history, seed=3)
    path = tmp_path / "models" / "holt-winters" / "kind_kubepulse_1" / "metadata.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["format"] == "kubepulse-holt-winters-metadata/v1"
    assert document["seed"] == 3
    assert document["fit_runs"] == ["control-01", "control-02"]
    assert document["versions"]["statsmodels"] == statsmodels.__version__
    assert document["params"] == {
        "seasonal_periods": 1440,
        "trend": False,
        "min_history_minutes": 120,
        "history_hours": 72,
        "refit_minutes": 60,
    }
    assert document["fitted_through"] == "2025-12-15T12:59:00Z"
    assert document["skipped"] == {"insufficient_history": 1}
    cpu = next(s for s in document["series"] if s["feature"] == "cpu_saturation")
    assert cpu["fit_start"] == "2025-12-15T10:00:00Z"
    assert cpu["n_points"] == 180
    assert cpu["status"] == "fitted"
    assert 0 <= cpu["alpha"] <= 1
    assert cpu["sigma"] > 0
    assert {s["status"] for s in document["series"]} == {"fitted", "constant"}


def test_cost_is_reported_for_fit_and_score() -> None:
    detector = hw()
    assert detector.cost().windows == 0
    detector.fit(frame_of({CROSS: probe(180, seed=17)}), seed=0)
    detector.score(frame_of({CROSS: probe(3, seed=18)}, start=180), None, "baseline")
    cost = detector.cost()
    assert cost.windows == 1
    assert cost.fits == 1
    assert cost.latency_ms > 0
    assert cost.fit_latency_ms > 0
    assert cost.cpu_seconds >= 0
    assert cost.peak_rss_mb is not None
    assert cost.peak_rss_mb > 0
    assert set(cost.to_dict()) == {
        "cpu_seconds",
        "peak_rss_mb",
        "latency_ms",
        "windows",
        "fit_cpu_seconds",
        "fit_latency_ms",
        "fits",
    }


def test_only_baseline_mode_is_supported() -> None:
    with pytest.raises(ValueError, match="does not support mode step"):
        hw().score(frame_of({CROSS: [1.0]}), None, "step")


# ---------------------------------------------------------------- params


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"seasonal_periods": 1}, "at least 2"),
        ({"seasonal_periods": True}, "must be an integer"),
        ({"refit_minutes": 1.5}, "must be an integer"),
        ({"trend": "yes"}, "must be a boolean"),
        ({"alpha": 0.3}, "has no param alpha"),
        ({"history_hours": 1, "min_history_minutes": 120}, "must cover"),
    ],
)
def test_bad_params_are_refused(params: dict[str, object], message: str) -> None:
    with pytest.raises(ParamError, match=message):
        HoltWintersParams.from_mapping(params)


def test_history_between_is_exclusive_of_the_start() -> None:
    frame = frame_of({CROSS: [1.0, 1.0, 1.0]})
    assert len(between(frame, ts(0), ts(2))) == 2

"""The forecaster detectors (`chronos`, `toto`) on synthetic signals, without downloading a model.

A fake backend stands behind the same `Forecaster` protocol: it forecasts each series' last observed
value with an interval from the context's robust spread. That checks the residual scoring, the
interval-to-scale mapping, the explanation, the context rule and the unavailable paths. The opt-in
tests at the end run the real models: set `KUBEPULSE_TEST_CHRONOS_MODEL` (or `..._TOTO_MODEL`) to a
directory from `kubepulse models fetch`, in an environment with the foundation extra.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import math
import os
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from kubepulse.runtime.detectors.forecaster import (
    QUANTILES,
    Z_80,
    ForecasterDetector,
    ForecasterParams,
    ForecasterUnavailable,
    backend_loader,
)
from kubepulse.runtime.engine import RuntimeEngine
from kubepulse.runtime.frame import FloatArray, SeriesKey
from kubepulse.runtime.types import Detection
from runtimesignals import STEP, Array, Key, between, frame_of, node, noise, probe, ts

PARAMS = ForecasterParams(context_windows=64, min_history_minutes=30)
DROP: Key = node("w1", "probe_cross_node_success")


class FakeForecaster:
    """Median = the median of the last 16 observed context values; 80% interval = +- Z_80/2 robust
    sigmas of the context (at least `min_sigma`). Records every call."""

    model_id = "fake@0"

    def __init__(self, *, min_sigma: float = 0.0) -> None:
        self.min_sigma = min_sigma
        self.calls: list[tuple[list[SeriesKey], FloatArray, FloatArray, int, int]] = []

    def forecast(
        self,
        keys: Sequence[SeriesKey],
        contexts: FloatArray,
        timestamps: FloatArray,
        *,
        horizon: int,
        seed: int,
    ) -> FloatArray:
        self.calls.append((list(keys), contexts.copy(), timestamps.copy(), horizon, seed))
        out = np.empty((len(keys), len(QUANTILES), horizon))
        for i, row in enumerate(contexts):
            seen = row[~np.isnan(row)]
            level = float(np.median(seen[-16:]))
            sigma = max(1.4826 * float(np.median(np.abs(seen - np.median(seen)))), self.min_sigma)
            out[i, 0, :] = level - sigma * Z_80 / 2
            out[i, 1, :] = level
            out[i, 2, :] = level + sigma * Z_80 / 2
        return out


def detector(
    fake: FakeForecaster, *, params: ForecasterParams = PARAMS, name: str = "chronos"
) -> ForecasterDetector:
    return ForecasterDetector(name, window_seconds=STEP, loader=lambda: fake, params=params)


def quiet(n: int, *, seed: int = 0) -> dict[Key, Array]:
    series: dict[Key, Array] = {}
    for i, name in enumerate(("w1", "w2")):
        series[node(name, "probe_cross_node_success")] = probe(n, seed=seed + i, sd=0.01)
        series[node(name, "cpu_saturation")] = 0.3 + noise(n, 0.02, seed + 10 + i)
    return series


def scores(det: ForecasterDetector, series: dict[Key, Array], indices: range) -> dict[int, list[Detection]]:
    full = frame_of(series)
    return {
        i: det.score(between(full, ts(i) - det.context_seconds, ts(i)), None, "baseline") for i in indices
    }


def test_a_step_drop_is_detected_within_two_windows() -> None:
    series = quiet(200)
    series[DROP][150:] = 0.6
    found = scores(detector(FakeForecaster()), series, range(140, 160))
    assert all(found[i] == [] for i in range(140, 151))
    (detection,) = found[151]
    assert (detection.detector, detection.mode, detection.entity_kind, detection.entity) == (
        "chronos",
        "baseline",
        "node",
        "w1",
    )
    assert detection.risk >= 0.8
    (signal,) = detection.contributing_signals
    assert signal.feature == "probe_cross_node_success"
    assert signal.delta == pytest.approx(0.6 - float(np.median(series[DROP][134:150])), abs=1e-6)
    assert "misses its chronos forecast" in detection.explanation
    assert "80% interval" in detection.explanation
    assert detection.rollout_id is None


def test_a_one_window_spike_scores_nothing() -> None:
    series = quiet(200)
    series[DROP][150] = 0.2
    found = scores(detector(FakeForecaster()), series, range(148, 156))
    assert all(ds == [] for ds in found.values())


def test_the_interval_becomes_the_scale_floored_by_the_noise_floor() -> None:
    """Observed 5 scales above the median for both windows: z = 5, risk sigma_risk(5) = 0.7. The
    fake's interval is 2 restarts/min wide per sigma; with a zero-width interval the noise floor
    (0.5 restarts/min) is the scale."""
    restarts = node("w1", "pod_restart_rate")
    series = {restarts: np.full(100, 1.0)}
    series[restarts][98:] = 1.0 + 5 * 2.0
    (wide,) = scores(detector(FakeForecaster(min_sigma=2.0)), series, range(99, 100))[99]
    assert wide.risk == pytest.approx(0.7)
    series[restarts][98:] = 1.0 + 5 * 0.5
    (narrow,) = scores(detector(FakeForecaster()), series, range(99, 100))[99]
    assert narrow.risk == pytest.approx(0.7)
    assert narrow.contributing_signals[0].delta == pytest.approx(2.5)


def test_the_scored_windows_are_never_in_the_context() -> None:
    series = quiet(200)
    series[DROP][150:] = 0.6
    fake = FakeForecaster()
    scores(detector(fake), series, range(151, 152))
    ((keys, contexts, timestamps, horizon, _),) = fake.calls
    assert horizon == 2
    assert contexts.shape == (len(keys), PARAMS.context_windows)
    assert timestamps[-1] == ts(149)  # the context ends before the two scored windows (150, 151)
    assert timestamps[0] == ts(149 - PARAMS.context_windows + 1)
    row = contexts[keys.index(DROP)]
    assert float(np.nanmin(row)) > 0.9  # the drop is not in it


def test_missing_points_reach_the_backend_as_nan_never_imputed() -> None:
    series = quiet(200)
    series[DROP][120:130] = math.nan
    fake = FakeForecaster()
    scores(detector(fake), series, range(160, 161))
    keys, contexts, timestamps, _, _ = fake.calls[0]
    row = contexts[keys.index(DROP)]
    missing = np.isnan(row)
    assert int(missing.sum()) == 10
    assert set(timestamps[missing].tolist()) == {ts(i) for i in range(120, 130)}


def test_too_little_history_gives_no_score_and_no_forecast() -> None:
    series = quiet(20)  # 18 context points < 30 minutes
    series[DROP][18:] = 0.2
    fake = FakeForecaster()
    found = scores(detector(fake), series, range(19, 20))
    assert found[19] == []
    assert fake.calls == []


def test_scores_are_deterministic_and_the_seed_reaches_the_backend() -> None:
    series = quiet(200, seed=4)
    series[DROP][150:] = 0.5
    runs = []
    for _ in range(2):
        fake = FakeForecaster()
        det = detector(fake)
        det.fit(frame_of(series), seed=9)
        runs.append([d.to_dict() for ds in scores(det, series, range(145, 160)).values() for d in ds])
        assert {call[4] for call in fake.calls} == {9}
    assert runs[0] == runs[1]
    assert runs[0]


def test_an_unavailable_backend_is_logged_once_and_scores_nothing(caplog: pytest.LogCaptureFixture) -> None:
    def missing() -> FakeForecaster:
        raise ForecasterUnavailable("the Python package chronos is not installed (the foundation extra)")

    det = ForecasterDetector("chronos", window_seconds=STEP, loader=missing, params=PARAMS)
    series = quiet(200)
    series[DROP][150:] = 0.2
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.detectors.forecaster"):
        found = scores(det, series, range(150, 160))
    assert all(ds == [] for ds in found.values())
    assert [r.getMessage() for r in caplog.records] == [
        "detector chronos is unavailable: the Python package chronos is not installed "
        "(the foundation extra); it scores nothing"
    ]
    assert det.unavailable is not None
    assert det.metadata()["unavailable"] == det.unavailable
    assert det.cost().windows == 10


def test_a_model_that_fails_to_load_disables_only_this_detector(caplog: pytest.LogCaptureFixture) -> None:
    def broken() -> FakeForecaster:
        raise RuntimeError("bad safetensors header in C:/secret/path")

    det = ForecasterDetector("toto", window_seconds=STEP, loader=broken, params=PARAMS)
    series = quiet(200)
    eng = RuntimeEngine([det], window_seconds=STEP)
    with caplog.at_level(logging.WARNING):
        assert eng.evaluate(between(frame_of(series), ts(199) - eng.lookback_seconds(), ts(199))) == []
    assert det.unavailable == "loading the model failed (RuntimeError)"
    assert "secret" not in caplog.text
    assert eng.errors == {}


def test_a_backend_with_the_wrong_shape_is_an_error_the_engine_survives() -> None:
    class Wrong(FakeForecaster):
        def forecast(self, keys, contexts, timestamps, *, horizon, seed):  # type: ignore[no-untyped-def]
            return np.zeros((len(keys), 2, horizon))

    det = detector(Wrong())
    eng = RuntimeEngine([det], window_seconds=STEP)
    series = quiet(200)
    assert eng.evaluate(between(frame_of(series), ts(199) - eng.lookback_seconds(), ts(199))) == []
    assert eng.errors == {"chronos": "ValueError"}


def test_the_engine_reads_back_over_the_context() -> None:
    det = detector(FakeForecaster(), params=ForecasterParams(context_windows=512))
    eng = RuntimeEngine([det], window_seconds=STEP)
    assert det.context_seconds == 514 * STEP
    assert eng.lookback_seconds() == 514 * STEP + 2 * STEP
    assert eng.refit_due(0.0) is False  # zero-shot: nothing to refit


def test_cost_and_metadata(tmp_path: Path) -> None:
    fake = FakeForecaster()
    det = ForecasterDetector(
        "chronos", window_seconds=STEP, loader=lambda: fake, params=PARAMS, data_dir=tmp_path
    )
    scores(det, quiet(200), range(150, 153))
    cost = det.cost()
    assert cost.windows == 3
    assert cost.latency_ms > 0
    assert cost.fits == 0
    document = json.loads((tmp_path / "models" / "chronos" / "default" / "metadata.json").read_text())
    assert document["model"] == "fake@0"
    assert document["quantiles"] == [0.1, 0.5, 0.9]
    assert document["params"]["context_windows"] == 64


def test_params() -> None:
    assert ForecasterParams.from_mapping("toto", {"num_samples": 32, "threads": 2}).num_samples == 32
    with pytest.raises(ValueError, match="chronos has no param num_samples"):
        ForecasterParams.from_mapping("chronos", {"num_samples": 32})
    with pytest.raises(ValueError, match="at most 4096"):
        ForecasterParams.from_mapping("chronos", {"context_windows": 5000})


# ---------------------------------------------------------------- opt-in: the real models


def _real(env: str, package: str) -> Path:
    raw = os.environ.get(env)
    if not raw:
        pytest.skip(f"set {env} to a model directory to run the real model")
    if importlib.util.find_spec("torch") is None or importlib.util.find_spec(package) is None:
        pytest.skip(f"the {package} package is not installed (foundation extra)")
    return Path(raw)


@pytest.mark.parametrize(
    ("env", "family"), [("KUBEPULSE_TEST_CHRONOS_MODEL", "chronos"), ("KUBEPULSE_TEST_TOTO_MODEL", "toto")]
)
def test_the_real_model_finds_a_synthetic_step(env: str, family: str) -> None:
    path = _real(env, family)
    params = ForecasterParams(context_windows=256, min_history_minutes=60, num_samples=64)
    loader = backend_loader(family, path, device="cpu", params=params)  # type: ignore[arg-type]
    det = ForecasterDetector(family, window_seconds=STEP, loader=loader, params=params)
    series = quiet(400, seed=3)
    series[DROP][380:] = 0.5
    found = scores(det, series, range(370, 383))
    assert det.unavailable is None
    assert all(found[i] == [] for i in range(370, 380)), "no detection before the step"
    named = [d for i in (381, 382) for d in found[i] if d.entity == "w1"]
    assert named
    assert named[0].risk >= 0.6
    assert named[0].contributing_signals[0].feature == "probe_cross_node_success"

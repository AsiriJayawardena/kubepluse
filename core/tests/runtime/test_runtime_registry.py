"""Detector registry: built-in, optional (unavailable), disabled and invalid entries (config.md)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from kubepulse.runtime import registry
from kubepulse.runtime.detectors.forecaster import ForecasterDetector
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
from kubepulse.runtime.detectors.isolation_forest import IsolationForestDetector
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.registry import BuildContext, DetectorConfigError, build_detectors, params_of
from kubepulse.service.settings import DetectorConfig, Settings, parse_settings


@pytest.fixture(autouse=True)
def fresh_log_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_logged_unavailable", set())


def test_default_settings_build_rules_holt_winters_and_isolation_forest(tmp_path: Path) -> None:
    detectors = build_detectors(
        Settings().intelligence.runtime.detectors,
        BuildContext(window_seconds=60, cluster="kind", data_dir=tmp_path),
    )
    assert [type(d) for d in detectors] == [RulesDetector, HoltWintersDetector, IsolationForestDetector]
    hw = detectors[1]
    assert isinstance(hw, HoltWintersDetector)
    assert hw.model_dir == tmp_path / "models" / "holt-winters" / "kind"
    assert params_of(hw) == {
        "seasonal_periods": 1440,
        "trend": False,
        "min_history_minutes": 120,
        "history_hours": 72,
        "refit_minutes": 60,
    }


def test_the_default_isolation_forest_params(tmp_path: Path) -> None:
    (forest,) = [
        d
        for d in build_detectors(Settings().intelligence.runtime.detectors, BuildContext(data_dir=tmp_path))
        if isinstance(d, IsolationForestDetector)
    ]
    assert params_of(forest) == {
        "contamination": 0.01,
        "n_estimators": 100,
        "max_samples": 256,
        "deadzone_sigmas": 2.0,
        "min_history_minutes": 120,
        "history_hours": 72,
        "refit_minutes": 60,
    }
    assert forest.model_dir == tmp_path / "models" / "isolation-forest" / "default"


def test_disabled_entries_are_skipped_silently(caplog: pytest.LogCaptureFixture) -> None:
    configs = [
        DetectorConfig(name="rules", enabled=False),
        DetectorConfig(name="toto", model_path="/models/toto", device="cpu", enabled=False),
    ]
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.registry"):
        assert build_detectors(configs) == []
    assert caplog.records == []


def test_an_unavailable_forecaster_is_logged_once_and_never_fails(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """No weights under modelPath (and, in the default environment, no foundation extra)."""
    settings = parse_settings(
        {
            "intelligence": {
                "runtime": {
                    "detectors": [
                        {"name": "chronos", "modelPath": str(tmp_path / "missing"), "device": "cpu"},
                        {"name": "toto", "modelPath": str(tmp_path), "params": {"num_samples": 32}},
                    ]
                }
            }
        }
    )
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.registry"):
        assert build_detectors(settings.intelligence.runtime.detectors) == []
        assert build_detectors(settings.intelligence.runtime.detectors) == []
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert messages[0].startswith("detector chronos is unavailable: ")
    assert messages[1].startswith("detector toto is unavailable: ")
    assert all(str(tmp_path) not in m for m in messages)  # reasons never name a path


def test_an_available_forecaster_is_built_without_loading_its_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(registry, "availability", lambda family, path: None)
    (built,) = build_detectors(
        [DetectorConfig(name="chronos", model_path=str(tmp_path), params={"context_windows": 256})],
        BuildContext(window_seconds=60),
    )
    assert isinstance(built, ForecasterDetector)
    assert built.name == "chronos"
    assert built.context_seconds == (256 + 2) * 60
    assert params_of(built) == {
        "context_windows": 256,
        "min_history_minutes": 120,
        "num_samples": 64,
        "threads": 1,
    }
    assert built.unavailable is None
    assert built._backend is None


@pytest.mark.parametrize(
    ("configs", "message"),
    [
        ([DetectorConfig(name="prophet")], "unknown detector prophet"),
        ([DetectorConfig(name="prophet", enabled=False)], "unknown detector prophet"),
        ([DetectorConfig(name="rules"), DetectorConfig(name="rules")], "listed twice"),
        ([DetectorConfig(name="rules", params={"threshold": 0.4})], "takes no params"),
        ([DetectorConfig(name="rules", model_path="/m")], "takes no modelPath"),
        ([DetectorConfig(name="holt-winters", params={"seasonal_period": 1440})], "no param seasonal_period"),
        ([DetectorConfig(name="holt-winters", params={"refit_minutes": 0})], "at least 1"),
        ([DetectorConfig(name="holt-winters", device="cuda")], "takes no modelPath or device"),
        ([DetectorConfig(name="isolation-forest", model_path="/m")], "takes no modelPath or device"),
        ([DetectorConfig(name="isolation-forest", params={"contamination": 0.9})], "at most 0.5"),
        ([DetectorConfig(name="isolation-forest", params={"trees": 9})], "no param trees"),
        (
            [DetectorConfig(name="chronos", model_path="/m", params={"num_samples": 9})],
            "no param num_samples",
        ),
        ([DetectorConfig(name="toto", model_path="/m", params={"context_windows": 8})], "at least 16"),
        ([DetectorConfig(name="toto", model_path="/m", params={"threads": "2"})], "must be an integer"),
    ],
)
def test_bad_entries_stop_start_up(configs: list[DetectorConfig], message: str) -> None:
    with pytest.raises(DetectorConfigError, match=message):
        build_detectors(configs)


def test_registry_names() -> None:
    assert registry.registered() == ["chronos", "holt-winters", "isolation-forest", "rules", "toto"]
    assert registry.known() == ["chronos", "holt-winters", "isolation-forest", "rules", "toto"]
    with pytest.raises(ValueError, match="already known"):
        registry.register("toto", lambda config, context: RulesDetector())


def test_register_adds_a_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_FACTORIES", dict(registry._FACTORIES))
    registry.register("static-copy", lambda config, context: RulesDetector())
    (built,) = build_detectors([DetectorConfig(name="static-copy")])
    assert isinstance(built, RulesDetector)

"""Detector registry: built-in, not-yet-implemented, disabled and invalid entries (config.md)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from kubepulse.runtime import registry
from kubepulse.runtime.detectors.holt_winters import HoltWintersDetector
from kubepulse.runtime.detectors.rules import RulesDetector
from kubepulse.runtime.registry import BuildContext, DetectorConfigError, build_detectors, params_of
from kubepulse.service.settings import DetectorConfig, Settings, parse_settings


@pytest.fixture(autouse=True)
def fresh_log_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_logged_not_implemented", set())


def test_default_settings_build_rules_and_holt_winters(tmp_path: Path) -> None:
    detectors = build_detectors(
        Settings().intelligence.runtime.detectors,
        BuildContext(window_seconds=60, cluster="kind", data_dir=tmp_path),
    )
    assert [type(d) for d in detectors] == [RulesDetector, HoltWintersDetector]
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


def test_not_implemented_detectors_are_logged_once_and_never_fail(caplog: pytest.LogCaptureFixture) -> None:
    configs = Settings().intelligence.runtime.detectors
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.registry"):
        build_detectors(configs)
        build_detectors(configs)
    messages = [r.getMessage() for r in caplog.records]
    assert messages == ["detector isolation-forest is not implemented yet; it is accepted and skipped"]


def test_disabled_entries_are_skipped_silently(caplog: pytest.LogCaptureFixture) -> None:
    configs = [
        DetectorConfig(name="rules", enabled=False),
        DetectorConfig(name="toto", model_path="/models/toto", device="cpu", enabled=False),
    ]
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.registry"):
        assert build_detectors(configs) == []
    assert caplog.records == []


def test_enabling_a_foundation_model_is_accepted_but_not_run(caplog: pytest.LogCaptureFixture) -> None:
    settings = parse_settings(
        {
            "intelligence": {
                "runtime": {"detectors": [{"name": "chronos", "modelPath": "/m", "device": "cpu"}]}
            }
        }
    )
    with caplog.at_level(logging.WARNING, logger="kubepulse.runtime.registry"):
        assert build_detectors(settings.intelligence.runtime.detectors) == []
    assert "chronos is not implemented yet" in caplog.text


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
    ],
)
def test_bad_entries_stop_start_up(configs: list[DetectorConfig], message: str) -> None:
    with pytest.raises(DetectorConfigError, match=message):
        build_detectors(configs)


def test_registry_names() -> None:
    assert registry.registered() == ["holt-winters", "rules"]
    assert registry.known() == ["chronos", "holt-winters", "isolation-forest", "rules", "toto"]
    with pytest.raises(ValueError, match="already known"):
        registry.register("toto", lambda config, context: RulesDetector())


def test_register_adds_a_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_FACTORIES", dict(registry._FACTORIES))
    registry.register("static-copy", lambda config, context: RulesDetector())
    (built,) = build_detectors([DetectorConfig(name="static-copy")])
    assert isinstance(built, RulesDetector)

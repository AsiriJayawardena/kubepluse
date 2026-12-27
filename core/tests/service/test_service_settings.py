"""Core config (docs/specs/config.md): the chart's values tree loads, unknown keys are refused."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from kubepulse.incidents.engine import HUMAN_MANAGERS, MAINTENANCE_MAX_AGE_HOURS, IncidentConfig
from kubepulse.service.settings import ConfigError, Settings, load_settings, parse_settings

from conftest import CORE_DIR, REPO_ROOT

VALUES = REPO_ROOT / "charts" / "kubepulse" / "values.yaml"
DEV_CONFIG = CORE_DIR / "dev" / "config.yaml"
# config.md "Chart-only values": core-configmap.yaml omits these from config.yaml.
CHART_ONLY_KEYS = ("images", "hostPaths", "platform")
CHART_ONLY_PATHS = (("remediation", "localModel"),)  # nested chart-only keys (hack/chart_checks.py)


def test_chart_values_tree_loads_and_matches_defaults() -> None:
    """The chart renders the values tree, minus the chart-only keys, into config.yaml."""
    values = yaml.safe_load(VALUES.read_text(encoding="utf-8"))
    for key in CHART_ONLY_KEYS:
        values.pop(key, None)
    for parent, key in CHART_ONLY_PATHS:
        (values.get(parent) or {}).pop(key, None)
    settings = parse_settings(values)
    defaults = Settings()
    # Every key the chart sets equals the model's default, except values the chart deliberately
    # overrides (the pinned otelcol image).
    dumped = settings.model_dump(by_alias=True)
    expected = defaults.model_dump(by_alias=True)
    dumped["agent"]["otelcol"]["image"] = expected["agent"]["otelcol"]["image"]
    assert dumped == expected


def test_defaults_mirror_config_md() -> None:
    s = Settings()
    assert s.core.watch.exclude_resources[0] == "secrets"
    assert s.dashboard.auth.mode == "none"
    assert s.core.snapshots.keep == 48
    assert s.agent.heartbeat_seconds == 10
    assert s.intelligence.pre_change.include_readiness is True
    assert s.global_.cluster_name == ""
    assert s.incidents.explain == "on_demand"
    assert s.core.changes.controller_managers == ["kube-controller-manager", "kube-scheduler", "kubelet"]
    # incidents.maintenance: the engine's own defaults are the same (it never imports settings).
    assert s.incidents.maintenance.human_managers == list(HUMAN_MANAGERS)
    assert s.incidents.maintenance.max_age_hours == MAINTENANCE_MAX_AGE_HOURS == 24
    engine_config = IncidentConfig.from_settings(s.incidents)
    assert engine_config == IncidentConfig()
    assert parse_settings(
        {"incidents": {"maintenance": {"humanManagers": ["oc"], "maxAgeHours": 6}}}
    ).incidents.maintenance.human_managers == ["oc"]
    with pytest.raises(ConfigError):
        parse_settings({"incidents": {"maintenance": {"maxAgeHours": 0}}})


def test_secrets_are_excluded_even_when_config_omits_them() -> None:
    s = parse_settings({"core": {"watch": {"excludeResources": ["events"]}}})
    assert "secrets" in s.excluded_resources()
    assert "events" in s.excluded_resources()


@pytest.mark.parametrize(
    "document",
    [
        {"bogus": 1},
        {"core": {"bogus": 1}},
        {"core": {"snapshots": {"intervalMinute": 5}}},
        {"intelligence": {"runtime": {"detectors": [{"name": "rules", "extra": True}]}}},
        {"dashboard": {"auth": {"mode": "basic"}}},
        {
            "remediation": {
                "gitops": {"pathMapping": [{"match": {"kind": "Deployment", "other": 1}, "path": "x"}]}
            }
        },
        {"remediation": {"provider": {"address": {"mode": "ip"}}}},
        {"remediation": {"provider": {"address": {"maxStaleMinutes": 0}}}},
        {"remediation": {"provider": {"address": {"maxStaleMinutes": 1441}}}},
    ],
)
def test_unknown_keys_and_bad_values_are_errors(document: dict[str, object]) -> None:
    with pytest.raises(ConfigError, match="invalid configuration"):
        parse_settings(document)


def test_errors_do_not_echo_values() -> None:
    with pytest.raises(ConfigError) as info:
        parse_settings({"collection": {"mode": "https://secret.example/token=abc"}})
    assert "secret.example" not in str(info.value)
    assert "collection.mode" in str(info.value)


def test_empty_file_means_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("", encoding="utf-8")
    assert load_settings(path) == Settings()


def test_not_a_mapping_and_bad_yaml(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="mapping"):
        load_settings(path)
    path.write_text("core: [\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_settings(path)
    with pytest.raises(ConfigError, match="cannot read"):
        load_settings(tmp_path / "missing.yaml")


def test_dev_config_loads() -> None:
    settings = load_settings(DEV_CONFIG)
    assert settings.core.snapshots.keep == 8
    assert settings.dashboard.auth.mode == "none"


def test_camel_case_keys_and_aliases() -> None:
    s = parse_settings(
        {
            "global": {"clusterName": "lab", "imagePullSecrets": ["a", {"name": "b"}]},
            "agent": {"otelcol": {"queueSizeMiB": 64}},
            "remediation": {"gitops": {"pathMapping": [{"match": {"name_regex": "^web"}, "path": "p"}]}},
        }
    )
    assert s.global_.cluster_name == "lab"
    assert s.agent.otelcol.queue_size_mi_b == 64
    assert s.remediation.gitops.path_mapping[0].match.name_regex == "^web"

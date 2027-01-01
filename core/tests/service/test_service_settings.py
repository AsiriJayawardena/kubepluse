"""Core config (docs/specs/config.md): the chart's values tree loads, unknown keys are refused."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from kubepulse.fixer.allow import MAX_PER_HOUR, AllowList
from kubepulse.fixes.model import ACTIONS
from kubepulse.fixes.policy import choose_config
from kubepulse.incidents.engine import HUMAN_MANAGERS, MAINTENANCE_MAX_AGE_HOURS, IncidentConfig
from kubepulse.remediation.analysis_jobs import analysis_config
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


def fix_settings(**fix: object) -> Settings:
    return parse_settings({"remediation": {"fix": fix}})


def test_approved_fixes_are_off_by_default() -> None:
    fix = Settings().remediation.fix
    assert fix.enabled is False
    assert fix.paused is False
    assert (fix.namespaces, fix.objects, fix.actions) == ([], [], [])
    assert fix.model is True
    assert fix.max_per_hour == MAX_PER_HOUR == 4  # the fixer's own default
    assert fix.approval_ttl_minutes == 60


def test_the_second_try_is_off_and_plain_is_not_a_setting() -> None:
    """`plain` only compares, on the command line (config.md, "The second try")."""
    assert parse_settings({}).remediation.suggest.second_try == "off"
    asked = parse_settings({"remediation": {"suggest": {"secondTry": "reason"}}})
    assert asked.remediation.suggest.second_try == "reason"
    with pytest.raises(ConfigError):
        parse_settings({"remediation": {"suggest": {"secondTry": "plain"}}})


@pytest.mark.parametrize(
    ("switch", "agent", "sent", "warned"),
    [
        (False, {"logTemplates": {"enabled": True}}, False, False),
        (True, {"logTemplates": {"enabled": True}}, True, False),
        (True, {}, False, True),
        (True, {"enabled": False, "logTemplates": {"enabled": True}}, False, True),
    ],
)
def test_log_patterns_need_their_own_switch_and_an_agent_that_reads_logs(
    switch: bool, agent: dict[str, object], sent: bool, warned: bool
) -> None:
    """A switch without an agent that reads logs has no effect, and it does not stop core."""
    settings = parse_settings({"agent": agent, "remediation": {"grounding": {"logPatterns": switch}}})
    assert (settings.log_patterns, settings.log_patterns_without_logs) == (sent, warned)
    assert choose_config(settings).log_patterns is analysis_config(settings).log_patterns is sent


def test_log_patterns_are_off_by_default() -> None:
    assert Settings().remediation.grounding.log_patterns is False
    assert Settings().log_patterns is False


def test_the_listed_objects_read_like_the_flags_of_the_fixer() -> None:
    fix = fix_settings(
        enabled=True,
        namespaces=["shop"],
        objects=[
            {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "kube-system", "name": "coredns"},
            {
                "apiVersion": "crd.projectcalico.org/v1",
                "kind": "BGPPeer",
                "name": "my-peer",
                "resource": "bgppeers",
            },
        ],
    ).remediation.fix
    flags = [str(o) for o in fix.objects]
    assert flags == ["v1/ConfigMap/kube-system/coredns", "crd.projectcalico.org/v1/BGPPeer//my-peer"]
    allowed = AllowList.from_flags(fix.namespaces, flags, own_namespace="kubepulse-system")
    assert allowed.namespaces == {"shop"}
    assert {str(o) for o in allowed.objects} == set(flags)


def test_every_action_of_the_plan_can_be_listed_and_no_other() -> None:
    assert fix_settings(actions=list(ACTIONS)).remediation.fix.actions == list(ACTIONS)
    with pytest.raises(ConfigError, match=r"remediation\.fix\.actions"):
        fix_settings(actions=["delete_everything"])


@pytest.mark.parametrize(
    "fix",
    [
        {"autoApprove": True},  # nothing approves by itself (ADR-0011), so no key asks for it
        {"objects": [{"apiVersion": "v1", "kind": "ConfigMap", "name": "a", "verbs": ["delete"]}]},
        {"objects": [{"kind": "ConfigMap", "name": "a"}]},
        {"maxPerHour": 0},
        {"maxPerHour": 21},
        {"approvalTtlMinutes": 4},
        {"approvalTtlMinutes": 1441},
    ],
)
def test_unknown_or_unbounded_fix_settings_stop_core(fix: dict[str, object]) -> None:
    with pytest.raises(ConfigError, match=r"remediation\.fix\."):
        fix_settings(**fix)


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

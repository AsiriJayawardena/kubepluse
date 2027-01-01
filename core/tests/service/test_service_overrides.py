"""Runtime settings overrides (`service/overrides.py`; config.md "Runtime overrides"; api.md "Settings").

Covered: the writable table matches config.md and the model, merging and validation (types, bounds,
masks only added, the detector registry, the API key file), start-up resolution that skips and
reports bad overrides, live versus restart keys and `pending_restart`, and the served tree never
carrying a credential (URL user-info and query values masked).
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from kubepulse.service.overrides import (
    URL_KEYS,
    WRITABLE,
    WRITABLE_KEYS,
    NotWritableError,
    OverrideError,
    OverrideState,
    check_change,
    config_tree,
    endpoint_of,
    get_path,
    mask_url,
    merge,
    public_tree,
    resolve,
    value_schema,
)
from kubepulse.service.settings import Settings, parse_settings

from conftest import REPO_ROOT

CANARY_PASSWORD = "CANARY-url-password-9f1e"  # noqa: S105 - a canary, not a credential
CANARY_TOKEN = "CANARY-url-token-77ab"  # noqa: S105


def stored(**values: Any) -> dict[str, dict[str, Any]]:
    """`Store.settings_overrides` documents for dotted keys written with `__` for `.`."""
    return {
        k.replace("__", "."): {"value": v, "updated_at": "2026-12-20T10:00:00Z", "updated_by": "token"}
        for k, v in values.items()
    }


@pytest.fixture
def config() -> Settings:
    return parse_settings({"intelligence": {"runtime": {"detectors": [{"name": "rules"}]}}})


# ---------------------------------------------------------------- the table


def test_pausing_is_the_only_part_of_the_approved_fixes_that_changes_at_run_time(config: Settings) -> None:
    assert [k for k in WRITABLE if k.startswith("remediation.fix.")] == ["remediation.fix.paused"]
    assert WRITABLE["remediation.fix.paused"].applies == "live"
    fix = config_tree(config)["remediation"]["fix"]
    others = {f"remediation.fix.{key}": value for key, value in fix.items() if key != "paused"}
    assert "remediation.fix.enabled" in others
    for key, value in others.items():
        with pytest.raises(NotWritableError):
            check_change(config, {}, {key: value}, [])
    # Neither value of the switch turns on what the chart left off.
    for paused in (True, False):
        changed = check_change(config, {}, {"remediation.fix.paused": paused}, [])
        assert changed.remediation.fix.paused is paused
        assert changed.remediation.fix.enabled is False


def test_the_writable_table_matches_config_md_in_order_and_applies() -> None:
    text = (REPO_ROOT / "docs/specs/config.md").read_text(encoding="utf-8")
    section = text.split("## Runtime overrides", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| `([A-Za-z.]+)` \| (live|restart) \|", section, flags=re.MULTILINE)
    assert rows == [(k.key, k.applies) for k in WRITABLE_KEYS]


def test_every_writable_key_names_a_leaf_of_the_model_with_a_schema(config: Settings) -> None:
    tree = config_tree(config)
    for key in WRITABLE:
        get_path(tree, key)  # KeyError when the path is wrong
        schema = value_schema(key)
        assert schema, key
    assert value_schema("remediation.mode")["enum"] == ["none", "advise", "pull-request"]
    assert value_schema("intelligence.runtime.thresholds.pause") == {
        "maximum": 1,
        "minimum": 0,
        "type": "number",
    }


def test_no_writable_key_is_a_credential_a_url_or_a_secret_name() -> None:
    for key in WRITABLE:
        for segment in (s.lower() for s in key.split(".")):
            assert not segment.endswith(("secret", "url", "dsn", "password", "apikey")), key
            assert segment not in ("token", "repo", "host", "baseurl"), key
        assert key not in URL_KEYS


# ---------------------------------------------------------------- validation


def test_merge_applies_overrides_over_the_file(config: Settings) -> None:
    merged = merge(config, {"remediation.mode": "none", "remediation.provider.seed": 7})
    assert merged.remediation.mode == "none"
    assert merged.remediation.provider.seed == 7
    assert config.remediation.mode == "advise"  # the file's settings are untouched


def test_invalid_values_name_the_key_and_never_echo_the_value(config: Settings) -> None:
    with pytest.raises(OverrideError) as caught:
        check_change(
            config, {}, {"remediation.provider.maxTokens": -12345, "incidents.explain": "sometimes"}, []
        )
    problems = dict(caught.value.problems)
    assert set(problems) == {"remediation.provider.maxTokens", "incidents.explain"}
    assert "-12345" not in str(caught.value)
    assert "sometimes" not in str(caught.value)


def test_a_mask_override_can_only_add_masks(config: Settings) -> None:
    assert check_change(
        config, {}, {"remediation.redaction.mask": ["ips", "hostnames", "tokens", "uuids"]}, []
    )
    with pytest.raises(OverrideError) as caught:
        check_change(config, {}, {"remediation.redaction.mask": ["ips"]}, [])
    [(key, message)] = caught.value.problems
    assert key == "remediation.redaction.mask"
    assert "hostnames" in message
    assert "tokens" in message


def test_the_detector_list_goes_through_the_registry(config: Settings) -> None:
    accepted = check_change(
        config, {}, {"intelligence.runtime.detectors": [{"name": "rules"}, {"name": "holt-winters"}]}, []
    )
    assert [d.name for d in accepted.intelligence.runtime.detectors] == ["rules", "holt-winters"]
    for bad in (
        [{"name": "nope"}],
        [{"name": "rules", "params": {"x": 1}}],
        [{"name": "rules"}, {"name": "rules"}],
    ):
        with pytest.raises(OverrideError) as caught:
            check_change(config, {}, {"intelligence.runtime.detectors": bad}, [])
        assert caught.value.problems[0][0] == "intelligence.runtime.detectors"


def test_keys_outside_the_table_are_not_writable(config: Settings) -> None:
    with pytest.raises(NotWritableError) as caught:
        check_change(
            config, {}, {"remediation.provider.baseUrl": "https://elsewhere.example", "core.replicas": 2}, []
        )
    assert caught.value.keys == ["core.replicas", "remediation.provider.baseUrl"]
    with pytest.raises(NotWritableError):  # where core connects is as chart-only as the endpoint itself
        check_change(config, {}, {"remediation.provider.address.mode": "dns"}, [])
    with pytest.raises(NotWritableError):  # what leaves the cluster is decided in the chart (ADR-0014)
        check_change(config, {}, {"remediation.grounding.logPatterns": True}, [])
    with pytest.raises(NotWritableError):
        check_change(config, {}, {}, ["dashboard.auth.mode"])
    # A stored key that is no longer writable can still be reset (cleaning up after a chart change).
    assert check_change(config, {"core.replicas": 2}, {}, ["core.replicas"]) == config


def test_mode_needs_the_key_file_when_a_key_secret_is_set() -> None:
    hosted = parse_settings(
        {"remediation": {"provider": {"baseUrl": "https://llm.example/v1", "apiKeySecret": "llm-key"}}}
    )
    with pytest.raises(OverrideError) as caught:
        check_change(hosted, {}, {"remediation.mode": "advise"}, [], key_file_present=False)
    assert caught.value.problems[0][0] == "remediation.mode"
    assert check_change(hosted, {}, {"remediation.mode": "none"}, [], key_file_present=False)
    assert check_change(hosted, {}, {"remediation.mode": "advise"}, [], key_file_present=True)


def test_an_already_rejected_stored_override_does_not_block_a_change(config: Settings) -> None:
    stale = {"remediation.redaction.mask": ["ips"], "core.replicas": 3}  # both rejected at start-up
    result = check_change(config, stale, {"remediation.mode": "none"}, [])
    assert result.remediation.mode == "none"
    assert result.remediation.redaction.mask == config.remediation.redaction.mask


# ---------------------------------------------------------------- resolution


def test_resolve_skips_and_reports_bad_overrides_one_at_a_time(config: Settings) -> None:
    result = resolve(
        config,
        {
            "core.replicas": 2,
            "remediation.mode": "none",
            "remediation.limits.perFinding": 0,
            "intelligence.runtime.detectors": [{"name": "nope"}],
            "incidents.openAfterSeconds": 30,
        },
    )
    assert result.applied == {"incidents.openAfterSeconds": 30, "remediation.mode": "none"}
    assert set(result.rejected) == {
        "core.replicas",
        "remediation.limits.perFinding",
        "intelligence.runtime.detectors",
    }
    assert result.settings.incidents.open_after_seconds == 30
    assert result.settings.remediation.limits.per_finding == config.remediation.limits.per_finding


def test_start_up_applies_restart_keys_and_later_only_live_keys(config: Settings) -> None:
    state = OverrideState(config, stored(intelligence__runtime__thresholds__pause=0.9))
    assert state.settings.intelligence.runtime.thresholds.pause == 0.9
    assert state.pending_restart() == []

    later = stored(intelligence__runtime__thresholds__pause=0.95, remediation__mode="none")
    changed = state.refresh(later)
    assert changed is not None
    assert changed.remediation.mode == "none"
    assert changed.intelligence.runtime.thresholds.pause == 0.9  # restart: what start-up applied
    assert state.pending_restart() == ["intelligence.runtime.thresholds.pause"]
    assert state.refresh(later) is None  # nothing new

    state.refresh(stored(remediation__mode="none"))  # the restart override reset
    assert state.settings.intelligence.runtime.thresholds.pause == 0.9  # still until a restart
    assert state.pending_restart() == ["intelligence.runtime.thresholds.pause"]


def test_the_view_marks_origins_overrides_and_rejections(config: Settings) -> None:
    state = OverrideState(
        config,
        stored(remediation__provider__model="qwen2.5-1.5b-instruct", core__replicas=2),
    )
    state.refresh(
        {
            **stored(remediation__provider__model="qwen2.5-1.5b-instruct", core__replicas=2),
            **stored(incidents__resolveAfterMinutes=5),
        }
    )
    view = state.view(writes_enabled=True)
    fields = {f["key"]: f for f in view["fields"]}
    assert [f["key"] for f in view["fields"]] == [k.key for k in WRITABLE_KEYS]
    model = fields["remediation.provider.model"]
    assert (model["origin"], model["value"], model["config_value"]) == (
        "override",
        "qwen2.5-1.5b-instruct",
        "local-model-name",
    )
    assert model["override"]["updated_by"] == "token"
    assert fields["remediation.mode"]["origin"] == "config"
    assert fields["remediation.mode"]["override"] is None
    resolve_after = fields["incidents.resolveAfterMinutes"]
    assert (resolve_after["origin"], resolve_after["value"], resolve_after["pending_restart"]) == (
        "config",
        10,
        True,
    )
    assert resolve_after["override"]["value"] == 5
    assert view["rejected"] == [{"key": "core.replicas", "reason": "not writable at run time; reset it"}]
    assert view["writes_enabled"] is True


# ---------------------------------------------------------------- nothing secret leaves


def test_url_settings_are_served_without_user_info_or_query_values() -> None:
    settings = parse_settings(
        {
            "collection": {
                "prometheusUrl": f"https://kp:{CANARY_PASSWORD}@prom.example:9090/select?token={CANARY_TOKEN}",
                "remoteWriteUrl": f"https://prom.example/api/v1/write#{CANARY_TOKEN}",
            },
            "remediation": {"gitops": {"repo": f"git:{CANARY_PASSWORD}@github.com:org/repo"}},
        }
    )
    tree = public_tree(settings)
    text = str(tree)
    assert CANARY_PASSWORD not in text
    assert CANARY_TOKEN not in text
    assert (
        tree["collection"]["prometheusUrl"] == "https://<redacted>@prom.example:9090/select?token=<redacted>"
    )
    assert tree["remediation"]["gitops"]["repo"] == "<redacted>@github.com:org/repo"
    assert tree["remediation"]["provider"]["apiKeySecret"] == ""  # Secret names only, never a key


def test_mask_url_leaves_plain_urls_alone() -> None:
    assert (
        mask_url("http://kubepulse-vm.kubepulse-system.svc:8428")
        == "http://kubepulse-vm.kubepulse-system.svc:8428"
    )
    assert mask_url("org/repo") == "org/repo"


def test_endpoint_is_scheme_host_and_port_only() -> None:
    assert (
        endpoint_of(f"https://u:{CANARY_PASSWORD}@LLM.example:8443/v1?k={CANARY_TOKEN}")
        == "https://llm.example:8443"
    )
    assert endpoint_of("http://kubepulse-llm.kubepulse-system.svc:8080/v1") == (
        "http://kubepulse-llm.kubepulse-system.svc:8080"
    )
    assert endpoint_of("http://[fd00::1]/v1") == "http://[fd00::1]"
    assert endpoint_of("not a url") == ""

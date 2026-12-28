"""The PromQL client against a stub HTTP store: success, empty, 5xx retries, timeouts, bad answers."""

from __future__ import annotations

import base64
import logging
import os
import socket
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from prometheus_client import REGISTRY

from kubepulse.cli import build_parser
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.metrics_auth import BasicAuthFiles
from kubepulse.service.promql import PromqlClient, PromqlError, validate_url
from kubepulse.service.series import (
    AVAILABILITY_INTERVAL,
    AVAILABILITY_RETRY,
    AVAILABILITY_SETTLED,
    CATALOGUE,
    PING_TIMEOUT,
    FeatureAvailability,
    InvalidSeriesRequest,
    PingState,
    SeriesService,
    check_availability,
    next_availability_check,
    parse_step,
    plan_range,
    selector,
)
from kubepulse.service.serve import ServeError, check_metrics_auth
from promqlstub import StubStore, ok, recorded

FAST = RetryPolicy(attempts=3, base_seconds=0.001, max_seconds=0.002)


def client(url: str, **kwargs: object) -> PromqlClient:
    return PromqlClient(url, timeout=kwargs.pop("timeout", 2.0), retry=FAST, sleep=lambda _: None, **kwargs)  # type: ignore[arg-type]


def counter(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_range_query_parses_the_recorded_matrix_and_drops_nan_and_inf() -> None:
    with StubStore(lambda path, params: ok("range_one_node.json")) as store:
        series = client(store.url).query_range(
            'max by (node) (k8s_node_cpu_usage{node="cp-1"})', 1765792800, 1765793040, 60
        )
    assert len(series) == 1
    assert series[0].labels == {"node": "cp-1"}
    assert series[0].points == [(1765792800.0, 0.25), (1765792860.0, 0.31), (1765793040.0, 0.4)]
    path, params = store.requests[0]
    assert path == "/api/v1/query_range"
    assert params["step"] == "60"
    assert params["start"] == "1765792800.000"
    assert 'node="cp-1"' in params["query"]


def test_instant_query_and_an_empty_result() -> None:
    with StubStore(
        lambda path, params: ok("instant_count.json" if "up" in params["query"] else "instant_empty.json")
    ) as s:
        c = client(s.url)
        assert [x.value for x in c.query("count(up)")] == [7.0]
        assert c.query("count(nothing)") == []


def test_empty_matrix_is_an_empty_list_not_an_error() -> None:
    with StubStore(lambda path, params: ok("range_empty.json")) as store:
        assert client(store.url).query_range("x", 0, 60, 15) == []


def test_5xx_is_retried_and_then_succeeds() -> None:
    answers = iter([(503, b"busy", 0.0), (500, b"", 0.0), ok("instant_count.json")])
    with StubStore(lambda path, params: next(answers)) as store:
        samples = client(store.url).query("count(up)")
        assert len(store.requests) == 3
    assert samples[0].value == 7.0


def test_persistent_5xx_gives_up_after_the_attempts_with_kind_unavailable() -> None:
    before = counter("kubepulse_core_promql_errors_total", op="query", kind="unavailable")
    with StubStore(lambda path, params: (502, b"", 0.0)) as store:
        with pytest.raises(PromqlError) as err:
            client(store.url).query("count(up)")
        assert len(store.requests) == 3
    assert err.value.kind == "unavailable"
    assert counter("kubepulse_core_promql_errors_total", op="query", kind="unavailable") == before + 3


def test_a_4xx_answer_is_final_and_not_retried() -> None:
    with StubStore(lambda path, params: (400, recorded("error_bad_query.json"), 0.0)) as store:
        with pytest.raises(PromqlError) as err:
            client(store.url).query("sum(")
        assert len(store.requests) == 1
    assert err.value.kind == "query"
    assert "parse error" not in str(err.value)  # the store's text is not passed on


def test_status_error_in_a_200_body_is_a_query_error() -> None:
    body = recorded("error_bad_query.json")
    with StubStore(lambda path, params: (200, body, 0.0)) as store, pytest.raises(PromqlError) as err:
        client(store.url).query("sum(")
    assert err.value.kind == "query"


def test_a_slow_store_times_out_and_is_retried() -> None:
    with StubStore(lambda path, params: (200, recorded("instant_count.json"), 1.0)) as store:
        with pytest.raises(PromqlError) as err:
            client(store.url, timeout=0.15).query("count(up)")
        assert len(store.requests) == 3
    assert err.value.kind == "timeout"


def test_a_closed_port_is_unavailable() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(PromqlError) as err:
        client(f"http://127.0.0.1:{port}", timeout=0.3).query("count(up)")
    # Windows answers a closed port with a timeout instead of a reset; both are retried and become a 503.
    assert err.value.kind in ("unavailable", "timeout")
    assert str(port) not in str(err.value)


@pytest.mark.parametrize(
    "body",
    [b"<html>", b"[]", b'{"status":"success"}', b'{"status":"success","data":{"resultType":"vector"}}'],
)
def test_malformed_answers_are_bad_response_or_query(body: bytes) -> None:
    with StubStore(lambda path, params: (200, body, 0.0)) as store, pytest.raises(PromqlError) as err:
        client(store.url).query("count(up)")
    assert err.value.kind in ("bad_response", "query")


def test_a_matrix_for_an_instant_query_is_rejected() -> None:
    with StubStore(lambda path, params: ok("range_empty.json")) as store, pytest.raises(PromqlError) as err:
        client(store.url).query("x")
    assert err.value.kind == "bad_response"


def test_ping_is_one_attempt() -> None:
    with StubStore(lambda path, params: (503, b"", 0.0)) as store:
        assert client(store.url).ping() is False
        assert len(store.requests) == 1
    with StubStore(lambda path, params: ok("instant_count.json")) as store:
        assert client(store.url).ping() is True


def test_request_metrics_count_ok_calls() -> None:
    before = counter("kubepulse_core_promql_requests_total", op="query_range", result="ok")
    with StubStore(lambda path, params: ok("range_empty.json")) as store:
        client(store.url).query_range("x", 0, 60, 15)
    assert counter("kubepulse_core_promql_requests_total", op="query_range", result="ok") == before + 1
    assert counter("kubepulse_core_promql_request_seconds_count", op="query_range") >= 1


@pytest.mark.parametrize("url", ["", "ftp://x", "not a url", "http://"])
def test_bad_urls_are_rejected_without_echo(url: str) -> None:
    with pytest.raises(ValueError, match="http or https") as err:
        validate_url(url)
    assert url not in str(err.value) or url == ""


def test_base_url_keeps_a_path_prefix() -> None:
    with StubStore(lambda path, params: ok("instant_count.json")) as store:
        client(store.url + "/prom/").query("count(up)")
    assert store.requests[0][0] == "/prom/api/v1/query"


# ---------------------------------------------------------------- availability


def test_availability_marks_missing_and_available_per_presence_selector() -> None:
    def respond(path: str, params: dict[str, str]) -> tuple[int, bytes, float]:
        return ok("instant_empty.json" if "kube_pod" in params["query"] else "instant_count.json")

    with StubStore(respond) as store:
        result = check_availability(client(store.url))
    assert result.reachable is True
    assert result.state["node_cpu"] == "available"
    assert result.state["pod_restarts"] == "missing"
    assert result.missing() == ["pod_restarts"]
    # one query per distinct presence selector, not per feature
    assert len(store.requests) == len({f.presence for f in CATALOGUE.values()})


def test_availability_is_unknown_when_the_store_is_down() -> None:
    with StubStore(lambda path, params: (503, b"", 0.0)) as store:
        result = check_availability(client(store.url))
    assert result.reachable is False
    assert result.missing() == []
    assert set(result.state.values()) == {"unknown"}
    assert len(store.requests) == 2  # two attempts at the first selector, then it gives up on the rest


def test_the_next_check_comes_soon_until_a_new_install_has_its_data() -> None:
    complete = FeatureAvailability(dict.fromkeys(CATALOGUE, "available"), reachable=True)
    waiting = FeatureAvailability({**complete.state, "pod_restarts": "missing"}, reachable=True)
    assert next_availability_check(FeatureAvailability(), 0) == AVAILABILITY_RETRY  # no check yet
    assert next_availability_check(FeatureAvailability(reachable=False), 1e6) == AVAILABILITY_RETRY
    assert next_availability_check(waiting, 60) == AVAILABILITY_RETRY
    assert next_availability_check(waiting, AVAILABILITY_SETTLED) == AVAILABILITY_INTERVAL
    assert next_availability_check(complete, 60) == AVAILABILITY_INTERVAL


# ---------------------------------------------------------------- catalogue and planning


def test_every_catalogue_query_is_built_for_cluster_and_node() -> None:
    for feature in CATALOGUE.values():
        assert feature.build(None, "300s", "30s")
        node_query = feature.build("cp-1", "300s", "30s")
        assert 'node="cp-1"' in node_query
        assert 'node=""' not in feature.build(None, "300s", "30s")


def test_node_names_are_escaped_into_the_matcher() -> None:
    assert selector("m", 'a"b\\c', probe="dns") == 'm{probe="dns",node="a\\"b\\\\c"}'


def test_catalogue_has_the_named_features_and_exact_promql() -> None:
    names = set(CATALOGUE)
    assert {
        "probe_success:cross_node_host",
        "probe_success:cross_node_pod",
        "probe_success:dns",
        "probe_success:large_payload",
        "probe_latency_p95",
        "node_cpu",
        "node_memory",
        "pod_restarts",
    } <= names
    # The probe ratios average the step's rounds over {s}: never a bare selector, which reads the
    # last 15 s round alone (api.md "Series catalogue"; data-formats §5 probe_*_success).
    assert CATALOGUE["probe_success:dns"].build("n1", "300s", "60s") == (
        'avg by (node) (avg_over_time(kubepulse_probe_success_ratio{probe="dns",node="n1"}[60s]))'
    )
    for probe in ("cross_node_host", "cross_node_pod", "dns", "large_payload"):
        query = CATALOGUE[f"probe_success:{probe}"].build(None, "300s", "30s")
        assert (
            query == f'avg by (node) (avg_over_time(kubepulse_probe_success_ratio{{probe="{probe}"}}[30s]))'
        )
    assert CATALOGUE["probe_latency_p95"].build(None, "300s", "30s") == (
        "histogram_quantile(0.95, sum by (node, le) (rate(kubepulse_probe_latency_seconds_bucket[300s])))"
    )
    assert CATALOGUE["pod_restarts"].build("n1", "600s", "600s") == (
        "sum by (node) (increase(kube_pod_container_status_restarts_total[600s]) "
        '* on (namespace, pod) group_left(node) max by (namespace, pod, node) (kube_pod_info{node="n1"}))'
    )


def test_probe_failure_rates_divide_failures_by_attempts_per_node() -> None:
    """agent-protocol.md "Probe failures": increase(failures) / increase(attempts) over {w}, per
    node, for each probe and optionally one reason (the denominator never takes the reason)."""
    assert CATALOGUE["probe_failure_rate:dns"].build("n1", "300s", "30s") == (
        'sum by (node) (increase(kubepulse_probe_failures_total{probe="dns",node="n1"}[300s])) '
        '/ sum by (node) (increase(kubepulse_probe_attempts_total{probe="dns",node="n1"}[300s]))'
    )
    assert CATALOGUE["probe_failure_rate:cross_node_pod:timeout"].build(None, "600s", "600s") == (
        "sum by (node) "
        '(increase(kubepulse_probe_failures_total{probe="cross_node_pod",reason="timeout"}[600s])) '
        '/ sum by (node) (increase(kubepulse_probe_attempts_total{probe="cross_node_pod"}[600s]))'
    )
    rates = {n for n in CATALOGUE if n.startswith("probe_failure_rate:")}
    probes = ("cross_node_host", "cross_node_pod", "dns", "large_payload")
    reasons = ("timeout", "dns", "refused", "http_status", "other")
    assert rates == {f"probe_failure_rate:{p}" for p in probes} | {
        f"probe_failure_rate:{p}:{r}" for p in probes for r in reasons
    }
    for name in rates:
        assert CATALOGUE[name].unit == "ratio"
        assert CATALOGUE[name].presence.startswith("kubepulse_probe_attempts_total{")


def test_the_span_follows_the_step_with_a_30_second_floor() -> None:
    assert plan_range(None, NOW, 15, NOW).span == "30s"
    assert plan_range(None, NOW, 60, NOW).span == "60s"
    assert plan_range(None, NOW, 100_000_000, NOW).span == "3600s"  # capped with the step


NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def test_default_window_is_one_hour_with_a_reasonable_step() -> None:
    plan = plan_range(None, None, None, NOW)
    assert (plan.end - plan.start).total_seconds() == 3600
    assert plan.step == 15
    assert plan.window == "300s"


def test_step_is_raised_so_a_range_returns_at_most_1000_points() -> None:
    start = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)  # exactly 7 days
    plan = plan_range(start, NOW, 1, NOW)
    span = (plan.end - plan.start).total_seconds()
    assert span / plan.step + 1 <= 1000
    assert plan.step == 606
    default = plan_range(start, NOW, None, NOW)
    assert span / default.step + 1 <= 1000


def test_a_larger_requested_step_is_kept_and_widens_the_rate_window() -> None:
    plan = plan_range(None, NOW, 600, NOW)
    assert plan.step == 600
    assert plan.window == "600s"


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [(None, None), ("", None), ("30", 30), ("30s", 30), ("5m", 300), ("1h", 3600), ("1.5m", 90)],
)
def test_parse_step(raw: str | None, seconds: float | None) -> None:
    assert parse_step(raw) == seconds


@pytest.mark.parametrize("raw", ["0", "0s", "-5", "abc", "5d", "1e3", "5 m"])
def test_parse_step_rejects(raw: str) -> None:
    with pytest.raises(InvalidSeriesRequest):
        parse_step(raw)


def test_plan_rejects_reversed_and_oversized_windows() -> None:
    with pytest.raises(InvalidSeriesRequest, match="after"):
        plan_range(NOW, datetime(2026, 12, 15, 11, 0, tzinfo=UTC), None, NOW)
    with pytest.raises(InvalidSeriesRequest, match="7 days"):
        plan_range(datetime(2026, 12, 7, 11, 59, tzinfo=UTC), NOW, None, NOW)


# ---------------------------------------------------------------- step cap (review finding 11)


def test_a_huge_step_is_capped_at_the_window_and_keeps_the_rate_window_bounded() -> None:
    plan = plan_range(None, NOW, 100_000_000, NOW)  # one hour asked with a step of ~3 years
    assert plan.step == 3600
    assert plan.window == "3600s"
    week = plan_range(datetime(2026, 12, 8, 12, 0, tzinfo=UTC), NOW, 10**12, NOW)
    assert week.step == 7 * 86400
    assert week.window == f"{7 * 86400}s"
    tiny = plan_range(datetime(2026, 12, 15, 11, 59, 50, tzinfo=UTC), NOW, None, NOW)
    assert tiny.step == 10  # the default 15 s step is capped at the 10 s window too


def test_a_step_too_large_for_a_float_is_refused() -> None:
    with pytest.raises(InvalidSeriesRequest):
        parse_step("9" * 400)


# ---------------------------------------------------------------- metrics-store credentials

BASIC_OK = "Basic " + base64.b64encode(b"kubepulse:s3cr3t-metrics-pw").decode()


def auth_dir(
    tmp_path: Path,
    username: str = "kubepulse",
    password: str = "s3cr3t-metrics-pw",  # noqa: S107 - a test credential
) -> Path:
    directory = tmp_path / "metrics-auth"
    directory.mkdir(exist_ok=True)
    (directory / "username").write_text(username + "\n", encoding="utf-8")
    (directory / "password").write_text(password + "\n", encoding="utf-8")
    return directory


def test_basic_auth_is_sent_on_every_request(tmp_path: Path) -> None:
    files = BasicAuthFiles(auth_dir(tmp_path))
    files.check()
    with StubStore(lambda path, params: ok("instant_count.json"), require_auth=BASIC_OK) as store:
        c = client(store.url, auth=files.header)
        assert [x.value for x in c.query("count(up)")] == [7.0]
        assert c.ping(timeout=1.0) is True
    assert store.authorization == [BASIC_OK, BASIC_OK]


@pytest.mark.parametrize("presented", ["missing", "wrong"])
def test_missing_or_wrong_credentials_are_refused_without_echo(
    tmp_path: Path, presented: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    auth = None
    if presented == "wrong":
        files = BasicAuthFiles(auth_dir(tmp_path, password="not-the-pw-123"))  # noqa: S106 - test value
        files.check()
        auth = files.header
    with StubStore(lambda path, params: ok("instant_count.json"), require_auth=BASIC_OK) as store:
        c = client(store.url, auth=auth)
        with pytest.raises(PromqlError) as info:
            c.query("count(up)")
        assert c.ping(timeout=1.0) is False
    assert info.value.kind == "query"
    assert "refused the credentials (401)" in str(info.value)
    for secret in ("s3cr3t-metrics-pw", "not-the-pw-123", "Basic "):
        assert secret not in str(info.value)
        assert secret not in caplog.text
    assert len(store.requests) == 2  # a refused credential is final: not retried


def test_rotated_credentials_are_used_without_a_restart(tmp_path: Path) -> None:
    directory = auth_dir(tmp_path)
    files = BasicAuthFiles(directory)
    files.check()
    rotated = "Basic " + base64.b64encode(b"kubepulse:rotated-pw-456").decode()
    with StubStore(lambda path, params: ok("instant_count.json"), require_auth=BASIC_OK) as store:
        c = client(store.url, auth=files.header)
        c.query("count(up)")
        store.require_auth = rotated
        (directory / "password").write_text("rotated-pw-456", encoding="utf-8")
        os.utime(directory / "password", ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
        c.query("count(up)")
    assert store.authorization == [BASIC_OK, rotated]


def test_a_broken_rotation_keeps_the_last_credentials(tmp_path: Path) -> None:
    directory = auth_dir(tmp_path)
    files = BasicAuthFiles(directory)
    files.check()
    (directory / "password").write_text("", encoding="utf-8")
    assert files.header() == BASIC_OK


def test_the_credentials_never_follow_a_redirect(tmp_path: Path) -> None:
    files = BasicAuthFiles(auth_dir(tmp_path))
    files.check()
    with StubStore(lambda path, params: ok("instant_count.json")) as elsewhere:
        target = f"{elsewhere.url}/api/v1/query"
        with StubStore(lambda path, params: (302, b"", 0.0)) as store:
            store.redirect_to = target
            c = client(store.url, auth=files.header)
            with pytest.raises(PromqlError):
                c.query("count(up)")
    assert elsewhere.requests == []
    assert repr(c) == "PromqlClient(auth=True, routed=False)"
    assert "s3cr3t" not in repr(files)


@pytest.mark.parametrize("broken", ["missing-dir", "missing-password", "empty-username"])
def test_unusable_credentials_refuse_start_up_without_naming_them(tmp_path: Path, broken: str) -> None:
    directory = auth_dir(tmp_path)
    if broken == "missing-dir":
        directory = tmp_path / "nowhere"
    elif broken == "missing-password":
        (directory / "password").unlink()
    else:
        (directory / "username").write_text("  \n", encoding="utf-8")
    with pytest.raises(ServeError) as info:
        check_metrics_auth(directory)
    assert str(tmp_path) not in str(info.value)
    assert "s3cr3t" not in str(info.value)
    check_metrics_auth(None)  # unset: no credentials, nothing to check


def test_the_serve_flag_parses() -> None:
    args = build_parser().parse_args(["serve", "--metrics-auth-dir", "/etc/kubepulse/metrics-auth"])
    assert args.metrics_auth_dir == "/etc/kubepulse/metrics-auth"
    assert build_parser().parse_args(["serve"]).metrics_auth_dir is None


# ---------------------------------------------------------------- readiness ping (review finding 4)


def test_the_ping_is_bounded_single_flight_and_cached() -> None:
    with StubStore(lambda path, params: (200, recorded("instant_count.json"), 5.0)) as store:
        series = SeriesService(client(store.url, timeout=10.0))
        assert series.last_ping() == PingState()  # nothing yet: not ok, never pinged
        results: list[PingState] = []
        first = threading.Thread(target=lambda: results.append(series.ping()))
        started = time.monotonic()
        first.start()
        time.sleep(0.2)
        second = series.ping()  # while the first is in flight: returns the last state at once
        assert time.monotonic() - started < 0.5
        assert second.at is None
        first.join(timeout=5)
        took = time.monotonic() - started
    assert took < PING_TIMEOUT + 0.8  # bounded by the ping timeout, not the client's 10 s
    assert results[0].ok is False
    assert results[0].at is not None
    assert not series.last_ping().fresh_ok()
    assert len([p for p, _ in store.requests if p == "/api/v1/query"]) == 1

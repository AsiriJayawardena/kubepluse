"""Feature catalogue v1 (data-formats §5): availability, the PromQL text, and extraction against a
stub metrics store (batched range queries, step = windowSeconds, chunking, errors, providers)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kubepulse.runtime.features import (
    CatalogueError,
    FeatureExtractor,
    build_query,
    chunks,
    drain_state_provider,
    heartbeat_provider,
    load_catalogue,
    node_matcher,
    parse_catalogue,
    rate_window_seconds,
    span_seconds,
)
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.promql import PromqlClient, PromqlError
from promqlstub import Response, StubStore
from runtimesignals import T0

FAST = RetryPolicy(attempts=2, base_seconds=0.001, max_seconds=0.002)


def client(url: str) -> PromqlClient:
    return PromqlClient(url, timeout=2.0, retry=FAST, sleep=lambda _: None)


def matrix(*series: tuple[dict[str, str], list[tuple[float, str]]]) -> Response:
    result = [
        {"metric": labels, "values": [[ts, value] for ts, value in points]} for labels, points in series
    ]
    body = {"status": "success", "data": {"resultType": "matrix", "result": result}}
    return 200, json.dumps(body).encode(), 0.0


EMPTY = matrix()


# ---------------------------------------------------------------- the catalogue


def test_catalogue_v1_availability_matches_the_spec() -> None:
    catalogue = load_catalogue()
    assert catalogue.names(role="signal") == [
        "node_ready",
        "pod_restart_rate",
        "container_restarts_max",
        "oom_kills_rate",
        "pending_pods",
        "probe_cross_node_success",
        "probe_dns_success",
        "probe_large_payload_success",
        "cpu_saturation",
        "memory_pressure",
        "agent_silent",
    ]
    assert catalogue.names(role="mask") == ["upgrade_window", "drain_state"]
    unavailable = {u.name for u in catalogue.unavailable}
    assert unavailable == {
        "pod_restart_rate",  # workload entities only
        "net_drops_rate",
        "tcp_retrans_rate",
        "logtpl_error_rate",
        "logtpl_new_templates",
        "apiserver_p99_latency",
        "etcd_p99_latency",
        "eviction_failures",
        "webhook_failures",
        "image_pull_failures",
    }
    assert all(u.reason for u in catalogue.unavailable)
    # oom_kills_rate is never masked: drains and reboots do not OOM-kill containers.
    assert catalogue.churn_features == {"pod_restart_rate", "container_restarts_max", "pending_pods"}
    assert catalogue.get("pending_pods").entity_kinds == ("cluster", "node")
    assert catalogue.get("agent_silent").provider == "heartbeat"
    assert all(catalogue.noise_floor(name) > 0 for name in catalogue.baseline_features)


def test_the_restart_and_oom_features_are_rule_only() -> None:
    """data-formats §5: `container_restarts_max` and `oom_kills_rate` feed the rules detector only. Not
    baseline (refits, the fit plan and the forecasters never read them; pod_restart_rate already models
    restarts) and not rollout (step and cohort modes skip them, and a detection on them is never tied
    to a rollout). The worst container is churn (masked while any node drains); OOM kills never are."""
    catalogue = load_catalogue()
    for name in ("container_restarts_max", "oom_kills_rate"):
        feature = catalogue.get(name)
        assert feature.entity_kinds == ("node",)
        assert feature.provider is None
        assert (feature.role, feature.baseline, feature.rollout, feature.bad_direction) == (
            "signal",
            False,
            False,
            "high",
        )
        assert feature.noise_floor > 0
    assert catalogue.get("container_restarts_max").churn
    assert not catalogue.get("oom_kills_rate").churn
    assert catalogue.get("container_restarts_max").unit == "restarts"
    assert catalogue.get("oom_kills_rate").unit == "kills/min"


def test_promql_text_for_every_query() -> None:
    queries = {(name, kind): expr for name, kind, expr in FeatureExtractor(None, window_seconds=60).queries()}
    assert queries == {
        (
            "node_ready",
            "node",
        ): (
            "max by (node) (last_over_time("
            'kube_node_status_condition{condition="Ready",status="true",node!=""}[60s]))'
        ),
        ("pod_restart_rate", "node"): (
            "60 * sum by (node) (rate(kube_pod_container_status_restarts_total[120s]) "
            "* on (namespace, pod) group_left(node) max by (namespace, pod, node) "
            '(last_over_time(kube_pod_info{node!=""}[60s])))'
        ),
        ("container_restarts_max", "node"): (
            "max by (node) (increase(kube_pod_container_status_restarts_total[120s]) "
            "* on (namespace, pod) group_left(node) max by (namespace, pod, node) "
            '(last_over_time(kube_pod_info{node!=""}[60s])))'
        ),
        ("oom_kills_rate", "node"): (
            "60 * sum by (node) (rate(kube_pod_container_status_restarts_total[120s]) "
            "* on (namespace, pod, container, uid) group_left() max by (namespace, pod, container, uid) "
            '(last_over_time(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}[60s])) '
            "* on (namespace, pod) group_left(node) max by (namespace, pod, node) "
            '(last_over_time(kube_pod_info{node!=""}[60s]))) '
            "or on (node) "
            "0 * sum by (node) (rate(kube_pod_container_status_restarts_total[120s]) "
            "* on (namespace, pod) group_left(node) max by (namespace, pod, node) "
            '(last_over_time(kube_pod_info{node!=""}[60s])))'
        ),
        ("pending_pods", "node"): (
            'sum by (node) (last_over_time(kube_pod_status_phase{phase="Pending"}[60s]) '
            "* on (namespace, pod) group_left(node) max by (namespace, pod, node) "
            '(last_over_time(kube_pod_info{node!=""}[60s])))'
        ),
        ("pending_pods", "cluster"): 'sum(last_over_time(kube_pod_status_phase{phase="Pending"}[60s]))',
        ("probe_cross_node_success", "node"): (
            "avg by (node) (avg_over_time("
            'kubepulse_probe_success_ratio{probe="cross_node_pod",node!=""}[60s]))'
        ),
        ("probe_dns_success", "node"): (
            'avg by (node) (avg_over_time(kubepulse_probe_success_ratio{probe="dns",node!=""}[60s]))'
        ),
        ("probe_large_payload_success", "node"): (
            "avg by (node) (avg_over_time("
            'kubepulse_probe_success_ratio{probe="large_payload",node!=""}[60s]))'
        ),
        ("cpu_saturation", "node"): (
            'max by (node) (avg_over_time(k8s_node_cpu_usage{node!=""}[60s])) '
            "/ on (node) max by (node) "
            '(last_over_time(kube_node_status_allocatable{resource="cpu",node!=""}[60s]))'
        ),
        ("memory_pressure", "node"): (
            'max by (node) (last_over_time(k8s_node_memory_working_set{node!=""}[60s])) '
            "/ on (node) max by (node) "
            '(last_over_time(kube_node_status_allocatable{resource="memory",node!=""}[60s]))'
        ),
        ("upgrade_window", "node"): (
            'max by (node) (last_over_time(kubepulse_upgrade_window{node!=""}[60s]))'
        ),
    }


def test_node_matcher_quotes_and_escapes() -> None:
    assert node_matcher(None) == 'node!=""'
    assert node_matcher('w"1\\x') == 'node="w\\"1\\\\x"'
    feature = load_catalogue().get("probe_dns_success")
    query = build_query(feature, "node", window_seconds=60, node="worker-1")
    assert query == (
        'avg by (node) (avg_over_time(kubepulse_probe_success_ratio{probe="dns",node="worker-1"}[60s]))'
    )


def test_rate_window_is_two_windows_but_at_least_two_minutes() -> None:
    assert rate_window_seconds(15) == 120
    assert rate_window_seconds(60) == 120
    assert rate_window_seconds(300) == 600


def test_span_is_the_window_but_at_least_two_agent_scrapes() -> None:
    assert span_seconds(1) == 30
    assert span_seconds(15) == 30
    assert span_seconds(30) == 30
    assert span_seconds(60) == 60
    assert span_seconds(300) == 300
    feature = load_catalogue().get("probe_large_payload_success")
    assert build_query(feature, "node", window_seconds=300).endswith("[300s]))")
    assert build_query(feature, "node", window_seconds=15).endswith("[30s]))")


def test_probe_features_average_their_window_and_keep_it_at_a_coarse_fit_step() -> None:
    """data-formats §5, `probe_*_success`: the mean of the window's rounds, never the last round
    alone, over the same span whatever the query step, so a coarse refit reads the scored feature."""
    catalogue = load_catalogue()
    probes = [f.name for f in catalogue.features if f.name.startswith("probe_")]
    assert probes == ["probe_cross_node_success", "probe_dns_success", "probe_large_payload_success"]
    for name in probes:
        assert catalogue.get(name).queries["node"].startswith("avg by (node) (avg_over_time(")
    with StubStore(lambda path, params: EMPTY) as store:
        extractor = FeatureExtractor(client(store.url), window_seconds=60, clock=lambda: 0.0)
        extractor.extract(T0, T0 + 3600, step=480, features=probes)
    assert len(store.requests) == 3
    for _, params in store.requests:
        assert params["step"] == "480"
        assert params["query"].endswith("[60s]))")


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        ({"queries": {"node": "up{$nodes}"}}, "bad template variable"),
        ({"queries": {"node": "up"}, "provider": "heartbeat"}, "either queries or a provider"),
        ({}, "either queries or a provider"),
        ({"queries": {"node": "up"}, "baseline": True}, "noise_floor above 0"),
        ({"queries": {"node": "up"}, "role": "mask", "churn": True}, "never scored"),
        ({"queries": {"pod": "up"}}, "node"),  # not an entity kind
        ({"queries": {"node": "up"}, "bad_direction": None}, "needs bad_direction"),
        ({"queries": {"node": "up"}, "bad_direction": "down"}, "bad_direction"),
        ({"queries": {"node": "up"}, "role": "mask"}, "has no bad_direction"),
        (
            {"queries": {"node": "up"}, "rollout": True, "noise_floor": 0.1, "bad_direction": "both"},
            "one-sided",
        ),
    ],
)
def test_bad_catalogue_entries_are_refused(entry: dict[str, Any], reason: str) -> None:
    feature = {"name": "x", "description": "d", "unit": "u", "source": "s", "bad_direction": "low", **entry}
    with pytest.raises(CatalogueError, match=reason):
        parse_catalogue({"version": 1, "features": [feature]})


def test_a_signal_feature_without_a_bad_direction_fails_the_bundled_catalogue() -> None:
    """data-formats §5, "Bad direction": validated at load, so a feature added without one fails."""
    data = load_catalogue().model_dump()
    next(f for f in data["features"] if f["name"] == "memory_pressure").pop("bad_direction")
    with pytest.raises(CatalogueError, match="memory_pressure: a signal feature needs bad_direction"):
        parse_catalogue(data)
    for direction in ("low", "high", "both"):
        feature = {"name": "x", "description": "d", "unit": "u", "source": "s", "bad_direction": direction}
        parsed = parse_catalogue({"version": 1, "features": [{**feature, "queries": {"node": "up"}}]})
        assert parsed.bad_direction("x") == direction


def test_chunks_cover_the_range_without_overlap() -> None:
    assert list(chunks(0, 600, 60, max_points=4)) == [(0, 180), (240, 420), (480, 600)]
    assert list(chunks(0, 0, 60)) == [(0, 0)]


# ---------------------------------------------------------------- extraction


def test_extract_runs_one_range_query_per_feature_and_kind() -> None:
    def respond(path: str, params: dict[str, str]) -> Response:
        query = params["query"]
        if "kube_node_status_condition" in query:
            return matrix(
                ({"node": "w1"}, [(T0, "1"), (T0 + 60, "1")]),
                ({"node": "w2"}, [(T0, "1"), (T0 + 60, "NaN")]),
                ({}, [(T0, "1")]),  # no node label: dropped
            )
        if query.startswith("sum(last_over_time(kube_pod_status_phase"):
            return matrix(({}, [(T0, "3"), (T0 + 60, "4")]))
        return EMPTY

    with StubStore(respond) as store:
        extractor = FeatureExtractor(client(store.url), window_seconds=60, clock=lambda: 0.0)
        frame = extractor.extract(T0 + 30, T0 + 90)
    assert {p for p, _ in store.requests} == {"/api/v1/query_range"}
    assert len(store.requests) == len(extractor.queries()) == 12
    for _, params in store.requests:
        assert (params["start"], params["end"], params["step"]) == (f"{T0:.3f}", f"{T0 + 60:.3f}", "60")
    assert list(frame.columns) == ["ts", "entity_kind", "entity", "feature", "value"]
    rows = {(r.entity_kind, r.entity, r.feature, r.ts.timestamp(), r.value) for r in frame.itertuples()}
    assert rows == {
        ("node", "w1", "node_ready", T0, 1.0),
        ("node", "w1", "node_ready", T0 + 60, 1.0),
        ("node", "w2", "node_ready", T0, 1.0),  # the NaN sample is no row, never imputed
        ("cluster", "cluster", "pending_pods", T0, 3.0),
        ("cluster", "cluster", "pending_pods", T0 + 60, 4.0),
    }
    assert str(frame["ts"].dtype).startswith("datetime64")
    assert str(frame["ts"].dt.tz) == "UTC"
    assert extractor.errors == {}


def test_long_ranges_are_split_into_chunks() -> None:
    with StubStore(lambda path, params: EMPTY) as store:
        extractor = FeatureExtractor(
            client(store.url), window_seconds=60, max_points_per_query=5, clock=lambda: 0.0
        )
        extractor.extract(T0, T0 + 11 * 60)  # 12 points
    per_query = len(store.requests) // len(extractor.queries())
    assert per_query == 3


def test_a_failing_query_leaves_only_its_feature_out() -> None:
    def respond(path: str, params: dict[str, str]) -> Response:
        if "k8s_node_cpu_usage" in params["query"]:
            return 400, b'{"status":"error"}', 0.0
        if "kubepulse_probe_success_ratio" in params["query"]:
            return matrix(({"node": "w1"}, [(T0, "0.9")]))
        return EMPTY

    with StubStore(respond) as store:
        extractor = FeatureExtractor(client(store.url), window_seconds=60, clock=lambda: 0.0)
        frame = extractor.extract(T0, T0)
    assert extractor.errors == {"cpu_saturation/node": "query"}
    assert set(frame["feature"]) == {
        "probe_cross_node_success",
        "probe_dns_success",
        "probe_large_payload_success",
    }


def test_an_unreachable_store_raises() -> None:
    with StubStore(lambda path, params: (503, b"", 0.0)) as store:
        extractor = FeatureExtractor(client(store.url), window_seconds=60, clock=lambda: 0.0)
        with pytest.raises(PromqlError) as info:
            extractor.extract(T0, T0)
    assert info.value.kind == "unavailable"


class FakeStatus:
    def __init__(self, state: str) -> None:
        self.state = state


class FakeTracker:
    def __init__(self, states: dict[str, str]) -> None:
        self.states = states

    def status(self, node: str, now: float | None = None) -> FakeStatus:
        return FakeStatus(self.states.get(node, "missing"))


def test_providers_supply_agent_silent_and_drain_state_for_present_windows() -> None:
    tracker = FakeTracker({"w1": "reporting", "w2": "silent"})
    clock = {"now": T0 + 65.0}
    extractor = FeatureExtractor(
        None,
        window_seconds=60,
        providers={
            "heartbeat": heartbeat_provider(tracker, lambda: ["w1", "w2", "w3"]),
            "drain_state": drain_state_provider(lambda: {"w1": (True, False), "w2": (False, False)}),
        },
        clock=lambda: clock["now"],
    )
    first = extractor.extract(T0, T0 + 65)
    rows = {(r.entity, r.feature, r.ts.timestamp(), r.value) for r in first.itertuples()}
    assert rows == {
        ("w1", "agent_silent", T0 + 60, 0.0),
        ("w2", "agent_silent", T0 + 60, 1.0),  # w3 has no Lease: no row
        ("w1", "drain_state", T0 + 60, 1.0),
        ("w2", "drain_state", T0 + 60, 0.0),
    }
    tracker.states["w2"] = "reporting"
    clock["now"] = T0 + 125.0
    second = extractor.extract(T0, T0 + 125)
    silent = {
        (r.entity, r.ts.timestamp()): r.value for r in second.itertuples() if r.feature == "agent_silent"
    }
    assert silent == {
        ("w1", T0 + 60): 0.0,
        ("w2", T0 + 60): 1.0,
        ("w1", T0 + 120): 0.0,
        ("w2", T0 + 120): 0.0,
    }
    # A replay of the past takes no new sample.
    clock["now"] = T0 + 86_400.0
    assert extractor.extract(T0 - 600, T0 - 60).empty

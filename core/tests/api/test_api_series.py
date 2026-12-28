"""`/series`, `/nodes/{name}/series`, `/series/features` and `/readyz` `checks.metrics_store`.

The metrics store is a stub HTTP server answering recorded PromQL JSON; the cluster is the fake
API server with the S1 objects (node `cp-1`). No cluster is needed.
"""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from kubepulse.api.app import create_app
from kubepulse.api.auth import Authenticator
from kubepulse.kb.loader import load_kb
from kubepulse.service import series
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.promql import PromqlClient
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store
from promqlstub import StubStore, ok

from conftest import S1_POSITIVE, SCHEMA_PATH, TEST_KB
from kubefake import KUBEPULSE_CRDS, FakeKubeClient

TOKEN = "s3cr3t-test-token"  # noqa: S105 - test token
FROM = "2026-12-15T11:00:00Z"
TO = "2026-12-15T12:00:00Z"
RANGE = f"from={FROM}&to={TO}"


def poll(predicate: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def build(
    tmp_path: Path,
    store: StubStore | None,
    *,
    auth: Authenticator | None = None,
    timeout: float = 2.0,
) -> tuple[CoreService, Store, Any]:
    text = (S1_POSITIVE / "objects.yaml").read_text(encoding="utf-8")
    fake = FakeKubeClient([d for d in yaml.safe_load_all(text) if d], extra_resources=KUBEPULSE_CRDS)
    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    findings = Store(engine)
    options = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=None,
        identity="test",
        leader_elect=False,
        informer_kwargs={"retry_failed_seconds": 0.05},
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    promql = (
        PromqlClient(
            store.url,
            timeout=timeout,
            retry=RetryPolicy(attempts=2, base_seconds=0.001, max_seconds=0.002),
            sleep=lambda _: None,
        )
        if store
        else None
    )
    core = CoreService(
        parse_settings({"agent": {"enabled": False}, "intelligence": {"runtime": {"enabled": False}}}),
        options,
        fake,
        findings,
        kb,
        promql,
    )
    return core, findings, create_app(core, auth or Authenticator("none"))


@pytest.fixture
def stores(tmp_path: Path) -> Iterator[list[Store]]:
    opened: list[Store] = []
    yield opened
    for s in opened:
        s.close()


def start(
    tmp_path: Path, stores: list[Store], store: StubStore | None, **kwargs: Any
) -> tuple[CoreService, Any]:
    core, findings, app = build(tmp_path, store, **kwargs)
    stores.append(findings)
    return core, app


def healthy(path: str, params: dict[str, str]) -> tuple[int, bytes, float]:
    """A store that has every series: a one-node matrix for node queries, three nodes otherwise."""
    if path.endswith("/query_range"):
        return ok("range_one_node.json" if 'node="cp-1"' in params["query"] else "range_three_nodes.json")
    return ok("instant_count.json")


def test_node_series_returns_points_with_rfc3339_timestamps(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(healthy) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: core.cache.get("nodes", "/Node//cp-1") is not None)
            response = client.get(f"/api/v1/nodes/cp-1/series?feature=node_cpu&{RANGE}&step=60")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body == {
            "feature": "node_cpu",
            "unit": "cores",
            "from": FROM,
            "to": TO,
            "step": 60,
            "points": [
                ["2025-12-15T10:00:00Z", 0.25],
                ["2025-12-15T10:01:00Z", 0.31],
                ["2025-12-15T10:04:00Z", 0.4],
            ],
        }
        query = next(p for path, p in stub.requests if path.endswith("/query_range"))
        assert query["query"] == 'max by (node) (k8s_node_cpu_usage{node="cp-1"})'
        assert query["step"] == "60"


def test_cluster_series_has_one_series_per_node_sorted_and_skips_unlabelled(
    tmp_path: Path, stores: list[Store]
) -> None:
    with StubStore(healthy) as stub:
        _, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            response = client.get(f"/api/v1/series?feature=probe_success:dns&{RANGE}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unit"] == "ratio"
    assert [s["node"] for s in body["series"]] == ["cp-1", "worker-1", "worker-2"]
    assert body["series"][2]["points"][1][1] == 0.5
    assert body["step"] == 15  # default for a 1 h window


def test_an_empty_result_is_200_with_no_points(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(lambda path, params: ok("range_empty.json")) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: core.cache.get("nodes", "/Node//cp-1") is not None)
            node = client.get(f"/api/v1/nodes/cp-1/series?feature=node_memory&{RANGE}")
            cluster = client.get(f"/api/v1/series?feature=node_memory&{RANGE}")
    assert node.status_code == 200
    assert node.json()["points"] == []
    assert cluster.status_code == 200
    assert cluster.json()["series"] == []


def test_step_is_bounded_and_the_effective_value_is_returned(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(healthy) as stub:
        _, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/series?feature=node_cpu&from=2026-12-08T12:00:00Z&to=2026-12-15T12:00:00Z&step=1"
            )
        assert response.status_code == 200
        assert response.json()["step"] == 606
        sent = next(p for path, p in stub.requests if path.endswith("/query_range"))
        assert sent["step"] == "606"
        assert "[606s]" not in sent["query"]  # node_cpu has no rate window


def test_pod_restarts_uses_a_rate_window_at_least_as_wide_as_the_step(
    tmp_path: Path, stores: list[Store]
) -> None:
    with StubStore(healthy) as stub:
        _, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            client.get(f"/api/v1/series?feature=pod_restarts&{RANGE}&step=10m")
        sent = next(p for path, p in stub.requests if path.endswith("/query_range"))
    assert "increase(kube_pod_container_status_restarts_total[600s])" in sent["query"]


@pytest.mark.parametrize(
    "query",
    [
        "feature=nope",
        "feature=node_cpu&step=0",
        "feature=node_cpu&step=abc",
        f"feature=node_cpu&from={TO}&to={FROM}",
        "feature=node_cpu&from=2026-12-01T00:00:00Z&to=2026-12-15T00:00:00Z",
        "feature=node_cpu&from=2026-12-15T11:00:00",
        "feature=node_cpu&from=yesterday",
    ],
)
def test_bad_parameters_are_400_problems_that_do_not_echo_input(
    tmp_path: Path, stores: list[Store], query: str
) -> None:
    with StubStore(healthy) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: core.cache.get("nodes", "/Node//cp-1") is not None)
            for path in ("/api/v1/series", "/api/v1/nodes/cp-1/series"):
                response = client.get(f"{path}?{query}")
                assert response.status_code == 400, (path, response.text)
                assert response.headers["content-type"].startswith("application/problem+json")
                assert response.json()["type"].endswith("/invalid-parameter")
                assert "yesterday" not in response.text
                assert "nope" not in response.text
        assert [p for p, _ in stub.requests if p.endswith("/query_range")] == []


def test_missing_feature_is_422_and_unknown_node_is_404(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(healthy) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: core.cache.get("nodes", "/Node//cp-1") is not None)
            assert client.get("/api/v1/series").status_code == 422
            assert client.get("/api/v1/nodes/cp-1/series").status_code == 422
            missing = client.get("/api/v1/nodes/ghost/series?feature=node_cpu")
            assert missing.status_code == 404
            assert missing.headers["content-type"].startswith("application/problem+json")
            # a hostile node name cannot reach the query
            assert client.get('/api/v1/nodes/a"b/series?feature=node_cpu').status_code == 422
        assert stub.requests == [] or all(not p.endswith("/query_range") for p, _ in stub.requests)


def test_store_errors_map_to_problems(tmp_path: Path, stores: list[Store]) -> None:
    mode = {"answer": (503, b"", 0.0)}
    with StubStore(lambda path, params: mode["answer"]) as stub:
        _, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            down = client.get(f"/api/v1/series?feature=node_cpu&{RANGE}")
            assert down.status_code == 503
            assert down.headers["content-type"].startswith("application/problem+json")
            assert down.json()["type"].endswith("/metrics-store-unavailable")
            mode["answer"] = (400, b'{"status":"error","error":"secret-looking text"}', 0.0)
            rejected = client.get(f"/api/v1/series?feature=node_cpu&{RANGE}")
            assert rejected.status_code == 502
            assert rejected.json()["type"].endswith("/metrics-store-error")
            assert "secret-looking" not in rejected.text
            mode["answer"] = (200, b"<html>", 0.0)
            assert client.get(f"/api/v1/series?feature=node_cpu&{RANGE}").status_code == 502


def test_a_timeout_is_503(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(lambda path, params: (200, b"{}", 1.0)) as stub:
        _, app = start(tmp_path, stores, stub, timeout=0.1)
        with TestClient(app) as client:
            response = client.get(f"/api/v1/series?feature=node_cpu&{RANGE}")
    assert response.status_code == 503


def test_without_a_metrics_store_the_series_endpoints_answer_501(tmp_path: Path, stores: list[Store]) -> None:
    _, app = start(tmp_path, stores, None)
    with TestClient(app) as client:
        response = client.get(f"/api/v1/series?feature=node_cpu&{RANGE}")
        assert response.status_code == 501
        assert response.json()["type"].endswith("/metrics-store-not-configured")
        features = client.get("/api/v1/series/features")
        assert features.status_code == 200
        assert {i["availability"] for i in features.json()["items"]} == {"unknown"}


def test_features_list_reports_availability_after_the_startup_check(
    tmp_path: Path, stores: list[Store]
) -> None:
    def respond(path: str, params: dict[str, str]) -> tuple[int, bytes, float]:
        return ok("instant_empty.json" if "kube_pod" in params["query"] else "instant_count.json")

    with StubStore(respond) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: core.series.availability.checked_at is not None)
            body = client.get("/api/v1/series/features").json()
    by_name = {i["feature"]: i for i in body["items"]}
    assert by_name["node_cpu"]["availability"] == "available"
    assert by_name["pod_restarts"]["availability"] == "missing"
    assert by_name["probe_success:dns"]["unit"] == "ratio"
    assert body["checked_at"].endswith("Z")
    assert "probe_latency_p95" in by_name


def test_a_store_that_comes_up_after_core_is_checked_again(
    tmp_path: Path, stores: list[Store], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(series, "AVAILABILITY_RETRY", 0.05)
    up = threading.Event()

    def respond(path: str, params: dict[str, str]) -> tuple[int, bytes, float]:
        return ok("instant_count.json") if up.is_set() else (503, b"", 0.0)

    with StubStore(respond) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app):
            poll(lambda: core.series.availability.reachable is False)
            up.set()
            poll(lambda: set(core.series.availability.state.values()) == {"available"})


def test_readyz_reports_missing_series_without_blocking(tmp_path: Path, stores: list[Store]) -> None:
    def respond(path: str, params: dict[str, str]) -> tuple[int, bytes, float]:
        return ok("instant_empty.json" if "kube_pod" in params["query"] else "instant_count.json")

    with StubStore(respond) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: client.get("/readyz").status_code == 200)
            poll(lambda: core.series.availability.checked_at is not None)
            body = client.get("/readyz").json()
    check = body["checks"]["metrics_store"]
    assert body["ready"] is True
    assert check["ok"] is True
    assert check["checked"] is True
    assert check["configured"] is True
    assert check["missing"] == ["pod_restarts"]
    assert check["checked_at"].endswith("Z")


def test_readyz_stays_ready_and_reports_a_configured_store_that_is_down(
    tmp_path: Path, stores: list[Store]
) -> None:
    # api.md: the metrics store never gates readiness; core degrades and reports it.
    with StubStore(lambda path, params: (503, b"", 0.0)) as stub:
        _, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: client.get("/readyz").status_code == 200)
            response = client.get("/readyz")
            series = client.get("/api/v1/series?feature=node_cpu")
    assert response.status_code == 200
    assert response.json()["ready"] is True
    # Only the series endpoints fail: 503 unavailable or 502 store error, per api.md.
    assert series.status_code in (502, 503)
    assert series.headers["content-type"].startswith("application/problem+json")
    check = response.json()["checks"]["metrics_store"]
    assert check["ok"] is False
    assert check["checked"] is True
    assert response.json()["checks"]["store"]["ok"] is True
    assert response.json()["checks"]["informers"]["synced"] is True


@pytest.mark.slow  # about 20 s
def test_readyz_never_waits_for_a_hanging_metrics_store(tmp_path: Path, stores: list[Store]) -> None:
    # Review finding 4: the store accepts connections and never answers. Readiness must read the
    # background ping's cached result, answer well within the probe timeout, and stay ready.
    with StubStore(lambda path, params: (200, b"{}", 30.0)) as stub:
        _, app = start(tmp_path, stores, stub, timeout=10.0)
        with TestClient(app) as client:
            poll(lambda: client.get("/readyz").status_code == 200)
            took = []
            for _ in range(5):
                started = time.monotonic()
                response = client.get("/readyz")
                took.append(time.monotonic() - started)
                assert response.status_code == 200
                started = time.monotonic()
                assert client.get("/healthz").status_code == 200
                took.append(time.monotonic() - started)
            check = response.json()["checks"]["metrics_store"]
            pings = [p for p, q in stub.requests if q.get("query") == "vector(1)"]
    # Before the fix each /readyz waited up to 5 s on a ping of its own. Now every answer comes far
    # inside the 3 s probe timeout, and all but one (a scheduling outlier on a busy machine) within
    # 200 ms.
    assert max(took) < 1.0, took
    assert sum(t >= 0.2 for t in took) <= 1, took
    assert check["ok"] is False  # no answer yet: never "ok" without a live answer
    assert len(pings) == 1  # single flight: probes never start pings of their own


def test_core_queries_and_pings_with_the_metrics_auth_credentials(
    tmp_path: Path, stores: list[Store]
) -> None:
    # --metrics-auth-dir: core builds its PromQL client from the config with basic auth, and the
    # /readyz ping, the availability check and the series queries all authenticate.
    auth = tmp_path / "metrics-auth"
    auth.mkdir()
    (auth / "username").write_text("kubepulse", encoding="utf-8")
    (auth / "password").write_text("vm-pw-0123456789", encoding="utf-8")
    expected = "Basic " + base64.b64encode(b"kubepulse:vm-pw-0123456789").decode()
    with StubStore(healthy, require_auth=expected) as stub:
        text = (S1_POSITIVE / "objects.yaml").read_text(encoding="utf-8")
        fake = FakeKubeClient([d for d in yaml.safe_load_all(text) if d], extra_resources=KUBEPULSE_CRDS)
        engine = sqlite_engine(tmp_path / "kubepulse.db")
        upgrade(engine)
        findings = Store(engine)
        stores.append(findings)
        settings = parse_settings(
            {
                "agent": {"enabled": False},
                "collection": {"mode": "existing-prometheus", "prometheusUrl": stub.url},
                "intelligence": {"runtime": {"enabled": False}},
            }
        )
        options = RuntimeOptions(
            data_dir=tmp_path / "data",
            namespace=None,
            identity="test",
            leader_elect=False,
            informer_kwargs={"retry_failed_seconds": 0.05},
            metrics_auth_dir=auth,
        )
        kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
        core = CoreService(settings, options, fake, findings, kb)
        with TestClient(create_app(core, Authenticator("none"))) as client:
            poll(lambda: core.series.last_ping().at is not None)
            poll(lambda: core.series.availability.checked_at is not None)
            check = client.get("/readyz").json()["checks"]["metrics_store"]
            series = client.get(f"/api/v1/series?feature=node_cpu&{RANGE}")
    assert check["ok"] is True
    assert check["missing"] == []
    assert series.status_code == 200
    assert stub.authorization
    assert set(stub.authorization) == {expected}


def test_readyz_reports_when_the_last_ping_ran(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(healthy) as stub:
        core, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            poll(lambda: core.series.last_ping().at is not None)
            check = client.get("/readyz").json()["checks"]["metrics_store"]
    assert check["ok"] is True
    assert check["pinged_at"].endswith("Z")


def test_a_huge_step_is_capped_at_the_window(tmp_path: Path, stores: list[Store]) -> None:
    with StubStore(healthy) as stub:
        _, app = start(tmp_path, stores, stub)
        with TestClient(app) as client:
            response = client.get(f"/api/v1/series?feature=probe_latency_p95&{RANGE}&step=100000000")
    assert response.status_code == 200, response.text
    assert response.json()["step"] == 3600
    # Only this request's query: background loops (runtime evaluation) may query the store too.
    [(_, params)] = [
        r
        for r in stub.requests
        if r[0].endswith("/query_range") and "kubepulse_probe_latency_seconds_bucket" in r[1]["query"]
    ]
    assert params["step"] == "3600"
    assert "[3600s]" in params["query"]


def test_readyz_without_a_metrics_store_is_unchecked_and_ready(tmp_path: Path, stores: list[Store]) -> None:
    _, app = start(tmp_path, stores, None)
    with TestClient(app) as client:
        poll(lambda: client.get("/readyz").status_code == 200)
        check = client.get("/readyz").json()["checks"]["metrics_store"]
    assert check == {"ok": True, "checked": False, "configured": False}


def test_series_follow_the_auth_mode(tmp_path: Path, stores: list[Store]) -> None:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    with StubStore(healthy) as stub:
        core, app = start(tmp_path, stores, stub, auth=Authenticator("token", token_file))
        with TestClient(app) as client:
            poll(lambda: core.cache.get("nodes", "/Node//cp-1") is not None)
            for path in (
                f"/api/v1/series?feature=node_cpu&{RANGE}",
                f"/api/v1/nodes/cp-1/series?feature=node_cpu&{RANGE}",
                "/api/v1/series/features",
            ):
                assert client.get(path).status_code == 401
                assert client.get(path, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
        assert [p for p, _ in stub.requests if p.endswith("/query_range")] != []


def test_openapi_documents_the_series_routes() -> None:
    from kubepulse.api.app import openapi_document

    paths = openapi_document()["paths"]
    assert {"/api/v1/series", "/api/v1/series/features", "/api/v1/nodes/{name}/series"} <= set(paths)
    schema = openapi_document()["components"]["schemas"]["NodeSeriesOut"]
    assert "from" in schema["properties"]

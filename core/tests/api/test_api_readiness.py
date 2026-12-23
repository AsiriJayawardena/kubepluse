"""`/readyz` `checks` schemas (api.md "Readiness") against what core really returns.

The route serves the checks as core builds them; the `ReadinessChecks` model only types the OpenAPI
document. These tests keep the two in step: every check validates, and each model has exactly the
fields its check returns, so a field added on one side and not the other fails here, not in a probe.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from incidentcore import Replica, make_store
from kubepulse.api.app import openapi_document
from kubepulse.api.models import (
    BackfillCheck,
    DetectorCostReport,
    DetectorsCheck,
    FallbackCheck,
    MetricsStoreAddress,
    MetricsStoreCheck,
    ReadinessChecks,
    RolloutTrackingCheck,
)
from kubepulse.kb.loader import load_kb
from kubepulse.runtime.types import DetectorCost
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.promql import PromqlClient
from kubepulse.service.settings import parse_settings

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

METRICS_ONLY = frozenset({"missing", "checked_at", "pinged_at", "address"})  # absent without a metrics store


@pytest.fixture
def replica(tmp_path: Path) -> Iterator[Replica]:
    r = Replica(tmp_path)
    yield r
    r.close()


def assert_same_fields(
    model: type[BaseModel], data: Mapping[str, Any], *, optional: frozenset[str] = frozenset()
) -> None:
    fields = set(model.model_fields)
    assert set(data) <= fields, (model.__name__, set(data) - fields)
    assert fields - set(data) <= optional, (model.__name__, fields - set(data))


def test_every_check_validates_and_has_exactly_the_model_fields(replica: Replica) -> None:
    readiness = asyncio.run(replica.core.readiness())
    checks = readiness.checks
    ReadinessChecks.model_validate(checks)
    assert_same_fields(ReadinessChecks, checks)
    for name, info in ReadinessChecks.model_fields.items():
        annotation = info.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            optional = METRICS_ONLY if annotation is MetricsStoreCheck else frozenset()
            assert_same_fields(annotation, checks[name], optional=optional)
    assert_same_fields(RolloutTrackingCheck, checks["detectors"]["rollout"])
    assert_same_fields(BackfillCheck, checks["detectors"]["backfill"])
    assert_same_fields(FallbackCheck, checks["detectors"]["fallback"])
    # data-formats §5 "NodeReport fallback": on by default; nothing filled before a window.
    assert checks["detectors"]["fallback"] == {"enabled": True, "filled": {}}


def test_the_configured_metrics_store_and_detector_shapes(tmp_path: Path) -> None:
    core = CoreService(
        parse_settings(
            {"agent": {"enabled": False}, "intelligence": {"runtime": {"detectors": [{"name": "rules"}]}}}
        ),
        RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False),
        FakeKubeClient(),
        make_store(tmp_path / "store"),
        load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False),
        PromqlClient("http://127.0.0.1:9"),  # never called: /readyz only reads the last ping
    )
    try:
        checks = asyncio.run(core.readiness()).checks
        assert_same_fields(MetricsStoreCheck, checks["metrics_store"])
        assert set(checks["metrics_store"]) == set(MetricsStoreCheck.model_fields)
        # A client given to core has no resolver: no mode (config.md, "Reaching the metrics store").
        assert checks["metrics_store"]["address"] == {"mode": None, "stale_seconds": None}
        assert_same_fields(MetricsStoreAddress, checks["metrics_store"]["address"])
        assert_same_fields(DetectorsCheck, checks["detectors"])
        ReadinessChecks.model_validate(checks)
    finally:
        core.detections.close()
        core.incidents.close()


def test_the_detector_cost_schema_matches_the_runtime_cost() -> None:
    cost = DetectorCost(cpu_seconds=0.5, peak_rss_mb=None, latency_ms=12.0, windows=3).to_dict()
    assert set(DetectorCostReport.model_fields) == set(cost)
    DetectorCostReport.model_validate(cost)


def test_the_route_serves_the_same_json_as_before(replica: Replica) -> None:
    with replica.client() as client:
        response = client.get("/readyz")
    body = response.json()
    assert set(body) == {"ready", "checks"}
    assert body["checks"]["metrics_store"] == {"ok": True, "checked": False, "configured": False}
    assert isinstance(body["checks"]["leader"], bool)


def test_the_openapi_document_types_each_check() -> None:
    schemas = openapi_document()["components"]["schemas"]
    checks = schemas["ReadinessChecks"]["properties"]
    assert set(checks) == {
        "informers",
        "store",
        "metrics_store",
        "leader",
        "loops",
        "detectors",
        "incidents",
        "events",
        "large_cluster",
    }
    assert schemas["Readiness"]["properties"]["checks"]["$ref"].endswith("/ReadinessChecks")
    assert "costs" in schemas["DetectorsCheck"]["properties"]


def test_the_large_cluster_check_reports_the_mode(replica: Replica) -> None:
    checks = asyncio.run(replica.core.readiness()).checks
    assert checks["large_cluster"] == {
        "mode": "auto",
        "active": False,
        "nodes": checks["large_cluster"]["nodes"],
        "threshold_on": 500,
        "threshold_off": 450,
        "since": None,
        "switches": 0,
        "sample_nodes": 128,
    }

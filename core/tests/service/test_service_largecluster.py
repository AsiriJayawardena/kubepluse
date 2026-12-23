"""Core's large-cluster mode switch (config.md, "Large-cluster mode (core)"; `service/largecluster.py`).

- `auto` turns on at the threshold and off only below 90% of it (the agent's hysteresis);
  `on` and `off` never change; listeners hear each switch; the self-metric follows;
- the settings' defaults and bounds; `/readyz` `checks.large_cluster` is in `test_api_readiness.py`;
- end to end over a fake API server: a cluster that reaches the threshold gets a trimmed, compacted
  cache and metadata-only CNI bookkeeping, snapshots say so, and when it shrinks every informer
  relists, so the cache and snapshots are as with the mode off.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from incidentcore import make_store
from kubepulse.kb.loader import load_kb
from kubepulse.service.cache import ClusterCache
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.discovery import ApiResource
from kubepulse.service.informer import Informer
from kubepulse.service.largecluster import LargeClusterMode
from kubepulse.service.settings import ConfigError, CoreLargeClusterConfig, parse_settings
from kubepulse.service.trim import ACCEPT_METADATA_LIST, ACCEPT_METADATA_WATCH
from kubepulse.snapshot.synthetic import ClusterShape, node, pod

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient, wait_for


def metric() -> float | None:
    return REGISTRY.get_sample_value("kubepulse_core_large_cluster_mode")


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


# ---------------------------------------------------------------- the switch


def test_auto_turns_on_at_the_threshold_and_off_only_below_90_percent() -> None:
    clock = FakeClock()
    mode = LargeClusterMode(CoreLargeClusterConfig(), clock=clock)
    heard: list[bool] = []
    mode.on_change(heard.append)
    assert not mode.active
    assert mode.nodes is None
    assert metric() == 0
    steps = [(10, None), (499, None), (500, True), (600, None), (450, None), (451, None), (449, False)]
    steps += [(480, None), (499, None), (500, True), (450, None)]
    for nodes, switched in steps:
        clock.now += 60
        assert mode.observe(nodes) == switched, nodes
    assert heard == [True, False, True]
    assert mode.active
    assert metric() == 1
    report = mode.report()
    assert report == {
        "mode": "auto",
        "active": True,
        "nodes": 450,
        "threshold_on": 500,
        "threshold_off": 450,
        "since": "2027-01-15T08:10:00Z",  # the tenth count
        "switches": 3,
        "sample_nodes": 128,
    }


def test_the_off_threshold_rounds_up_like_the_agents_float_rule() -> None:
    mode = LargeClusterMode(CoreLargeClusterConfig(auto_threshold_nodes=15))
    assert mode.threshold_off == 14  # stays on while nodes >= 13.5
    assert mode.observe(15) is True
    assert mode.observe(14) is None
    assert mode.observe(13) is False


@pytest.mark.parametrize(("setting", "active"), [("on", True), ("off", False)])
def test_on_and_off_never_switch(setting: str, active: bool) -> None:
    mode = LargeClusterMode(CoreLargeClusterConfig(mode=setting))  # type: ignore[arg-type]
    assert mode.active is active
    assert metric() == (1 if active else 0)
    for nodes in (0, 10_000, 3):
        assert mode.observe(nodes) is None
    assert mode.active is active
    report = mode.report()
    assert report["threshold_on"] is None
    assert report["threshold_off"] is None
    assert report["nodes"] == 3


def test_a_failing_listener_does_not_stop_the_others() -> None:
    mode = LargeClusterMode(CoreLargeClusterConfig(auto_threshold_nodes=10))
    heard: list[bool] = []

    def broken(_: bool) -> None:
        raise RuntimeError("boom")

    mode.on_change(broken)
    mode.on_change(heard.append)
    assert mode.observe(10) is True
    assert heard == [True]


def test_settings_defaults_and_bounds() -> None:
    settings = parse_settings({})
    assert settings.core.large_cluster == CoreLargeClusterConfig(
        mode="auto", auto_threshold_nodes=500, sample_nodes=128
    )
    parsed = parse_settings(
        {"core": {"largeCluster": {"mode": "on", "autoThresholdNodes": 10, "sampleNodes": 2048}}}
    )
    assert parsed.core.large_cluster.mode == "on"
    for bad in (
        {"mode": "maybe"},
        {"autoThresholdNodes": 9},
        {"sampleNodes": 15},
        {"sampleNodes": 2049},
        {"x": 1},
    ):
        with pytest.raises(ConfigError, match=r"core\.largeCluster"):
            parse_settings({"core": {"largeCluster": bad}})


# ---------------------------------------------------------------- end to end over a fake API server

SHAPE = ClusterShape(nodes=12, pods=24, namespaces=2, pods_per_deployment=4)


def ipam_handle(i: int) -> dict[str, Any]:
    return {
        "apiVersion": "crd.projectcalico.org/v1",
        "kind": "IPAMHandle",
        "metadata": {"name": f"k8s-pod-network.{i:04d}"},
        "spec": {"handleID": f"k8s-pod-network.{i:04d}", "block": {"10.0.0.0/26": 1}},
    }


@pytest.fixture
def core(tmp_path: Path) -> Iterator[tuple[CoreService, FakeKubeClient]]:
    fake = FakeKubeClient()
    for i in range(SHAPE.nodes):
        fake.add(node(i, SHAPE))
    for i in range(SHAPE.pods):
        fake.add(pod(i, SHAPE))
    for i in range(3):
        fake.add(ipam_handle(i))
    settings = parse_settings(
        {
            "agent": {"enabled": False},
            "collection": {"prometheusUrl": ""},
            "core": {"largeCluster": {"autoThresholdNodes": 10}},
            "intelligence": {"runtime": {"detectors": [{"name": "rules"}]}},
        }
    )
    options = RuntimeOptions(
        data_dir=tmp_path / "data",
        namespace=None,
        identity="t",
        leader_elect=False,
        informer_kwargs={"retry_failed_seconds": 0.05},
    )
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    service = CoreService(settings, options, fake, make_store(tmp_path / "store"), kb)
    try:
        yield service, fake
    finally:
        service.factory.stop()
        service.detections.close()
        service.incidents.close()


def _pods(service: CoreService) -> list[dict[str, Any]]:
    return service.cache.list_objects("pods")


def _handles(service: CoreService) -> list[dict[str, Any]]:
    return service.cache.list_objects("ipamhandles.crd.projectcalico.org")


def test_a_cluster_at_the_threshold_gets_the_large_form_and_loses_it_when_it_shrinks(
    core: tuple[CoreService, FakeKubeClient],
) -> None:
    service, fake = core
    asyncio.run(service.refresh_discovery())
    wait_for(service.cache.synced)
    wait_for(lambda: service.large_cluster.active)
    # Trimmed and compacted (the pass after the switch, or ingest once it was on).
    wait_for(lambda: all("hostIPs" not in p["status"] for p in _pods(service)) and len(_pods(service)) == 24)
    tolerations = {id(p["spec"]["tolerations"]) for p in _pods(service)}
    assert len(tolerations) == 1  # one shared list for every pod
    # The metadata-only kind was relisted as PartialObjectMetadata and is kept as metadata.
    wait_for(lambda: any(a[2] == ACCEPT_METADATA_LIST for a in fake.accepts))
    wait_for(lambda: len(_handles(service)) == 3 and all("spec" not in h for h in _handles(service)))
    assert {h["kind"] for h in _handles(service)} == {"IPAMHandle"}
    wait_for(lambda: any(a[0] == "WATCH" and a[2] == ACCEPT_METADATA_WATCH for a in fake.accepts))
    assert all(path.endswith("ipamhandles") for _, path, _ in fake.accepts)  # nothing else asked for it
    snapshot = service.cache.build_snapshot()
    assert snapshot.meta.redaction.get("large_cluster") is True
    checks = asyncio.run(service.readiness()).checks["large_cluster"]
    assert checks["active"] is True
    assert checks["nodes"] == 12
    assert checks["switches"] == 1
    # A new watch event is ingested in the large form at once.
    fresh = pod(99, SHAPE)
    fake.add(fresh, event=True)
    wait_for(
        lambda: service.cache.get(
            "pods", f"/Pod/{fresh['metadata']['namespace']}/{fresh['metadata']['name']}"
        )
    )
    added = service.cache.get("pods", f"/Pod/{fresh['metadata']['namespace']}/{fresh['metadata']['name']}")
    assert added is not None
    assert "podIPs" not in added["status"]

    # Shrink to 8 nodes (below 90% of 10): the mode turns off and everything relists in full.
    for i in range(8, 12):
        gone = fake.get_object("", "nodes", node(i, SHAPE)["metadata"]["name"])
        assert gone is not None
        fake.update(gone, event_type="DELETED")
    wait_for(lambda: not service.large_cluster.active)
    wait_for(lambda: all("hostIPs" in p["status"] for p in _pods(service)) and len(_pods(service)) == 25)
    wait_for(lambda: len(_handles(service)) == 3 and all("spec" in h for h in _handles(service)))
    wait_for(lambda: not service.cache.trimmed)
    assert "large_cluster" not in service.cache.build_snapshot().meta.redaction
    assert service.large_cluster.report()["switches"] == 2


def test_the_mode_off_keeps_the_cache_exactly_as_before(tmp_path: Path) -> None:
    fake = FakeKubeClient()
    for i in range(SHAPE.nodes):
        fake.add(node(i, SHAPE))
    fake.add(pod(0, SHAPE))
    fake.add(ipam_handle(0))
    settings = parse_settings(
        {
            "agent": {"enabled": False},
            "collection": {"prometheusUrl": ""},
            "core": {"largeCluster": {"mode": "off", "autoThresholdNodes": 10}},
            "intelligence": {"runtime": {"detectors": [{"name": "rules"}]}},
        }
    )
    options = RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False)
    kb = load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False)
    service = CoreService(settings, options, fake, make_store(tmp_path / "store"), kb)
    try:
        asyncio.run(service.refresh_discovery())
        wait_for(service.cache.synced)
        assert not service.large_cluster.active
        assert fake.accepts == []
        (cached,) = _pods(service)
        assert "hostIPs" in cached["status"]
        assert "spec" in _handles(service)[0]
        assert "large_cluster" not in service.cache.build_snapshot().meta.redaction
    finally:
        service.factory.stop()
        service.detections.close()
        service.incidents.close()


# ---------------------------------------------------------------- the cache and the informers


PODS = ApiResource("", "v1", "pods", "Pod", True)


def test_a_list_that_began_before_the_switch_is_brought_into_the_large_form_at_its_commit() -> None:
    on = [False]
    cache = ClusterCache(large=lambda: on[0])
    cache.register(PODS)
    stage = cache.begin_replace("pods")
    stage.add_page([pod(0, SHAPE)])
    on[0] = True
    stage.add_page([pod(1, SHAPE)])
    stage.commit()
    cached = cache.list_objects("pods")
    assert len(cached) == 2
    assert all("hostIPs" not in p["status"] for p in cached)
    assert cached[0]["spec"]["tolerations"] is cached[1]["spec"]["tolerations"]
    assert cache.trimmed


def test_compact_all_brings_the_cache_into_the_large_form_without_events() -> None:
    on = [False]
    cache = ClusterCache(large=lambda: on[0])
    cache.register(PODS)
    cache.replace("pods", [pod(i, SHAPE) for i in range(6)])
    events: list[Any] = []
    cache.add_listener(events.append)
    assert cache.compact_all() == 0
    assert not cache.trimmed
    on[0] = True
    assert cache.compact_all() == 6
    assert all("podIPs" not in p["status"] for p in cache.list_objects("pods"))
    assert events == []
    assert cache.trimmed
    on[0] = False
    cache.replace("pods", [pod(i, SHAPE) for i in range(6)])  # the relist after the switch off
    assert not cache.trimmed
    assert all("podIPs" in p["status"] for p in cache.list_objects("pods"))


def test_relist_lists_again_without_counting_a_failure() -> None:
    fake = FakeKubeClient()
    for i in range(3):
        fake.add(pod(i, SHAPE))
    cache = ClusterCache()
    cache.register(PODS)
    informer = Informer(fake, PODS, cache, retry_failed_seconds=0.05)
    informer.start()
    try:
        wait_for(informer.synced.is_set)

        def lists() -> int:
            return sum(
                1 for m, p, q in fake.requests if m == "GET" and p.endswith("/pods") and "watch" not in q
            )

        wait_for(lambda: any(m == "WATCH" for m, _, _ in fake.requests))
        before = lists()
        informer.relist()
        wait_for(lambda: lists() > before)
        assert informer.failures == 0
        assert len(cache.list_objects("pods")) == 3
    finally:
        informer.stop()
        informer.join(2)

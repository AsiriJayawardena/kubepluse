"""Reaching the metrics store without cluster DNS (`service/storeaddress.py`; config.md "Reaching
the metrics store"; api.md `checks.metrics_store.address`).

S5 (a CoreDNS misconfiguration on kind, 2026-12-22): every node's DNS probe failed with NXDOMAIN and
core, which looked up `kubepulse-vm.kubepulse-system.svc` for every query, skipped 51 of 58 windows.

- with the store's DNS name failing, queries go to the Service's ClusterIP from the cache and succeed,
  with the URL's Host header and credentials, and DNS is never asked;
- a Service the cache lacks, a port it does not serve, an ExternalName or a headless Service (core
  never collects EndpointSlices, data-formats §1) falls back to DNS;
- DNS keeps the last good answer for `maxStaleMinutes`, asks again at most every 30 s while it fails,
  and fails as unavailable once the answer is too old;
- an address in the URL is used as it is;
- TLS keeps the URL's host name for SNI and the certificate check while connecting by address;
- `/readyz` reports the mode, never an address.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import ssl
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from kubepulse.kb.loader import load_kb
from kubepulse.service.cache import ClusterCache
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.discovery import ApiResource
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.promql import PromqlClient, PromqlError, Route
from kubepulse.service.settings import parse_settings
from kubepulse.service.storeaddress import RERESOLVE_SECONDS, StoreAddress, service_of
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store
from promqlstub import StubStore, ok

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient

SERVICES = ApiResource("", "v1", "services", "Service", True, frozenset({"list", "watch"}))
FAST = RetryPolicy(attempts=2, base_seconds=0.001, max_seconds=0.002)
NXDOMAIN = socket.gaierror(socket.EAI_NONAME, "Name or service not known")


def counter(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


class Resolver:
    """A stand-in for `socket.getaddrinfo`: answers from `answers`, or raises `error`; counts calls."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.error: OSError | None = None
        self.calls: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        self.calls.append((host, port))
        if self.error is not None:
            raise self.error
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in self.answers]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def service(
    name: str = "kubepulse-vm",
    namespace: str = "kubepulse-system",
    *,
    cluster_ip: str = "127.0.0.1",
    ports: tuple[int, ...] = (8428,),
    kind: str = "ClusterIP",
) -> dict[str, Any]:
    spec: dict[str, Any] = {"type": kind, "clusterIP": cluster_ip, "ports": [{"port": p} for p in ports]}
    if kind == "ExternalName":
        spec = {"type": kind, "externalName": "metrics.example.test"}
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": namespace, "uid": f"uid-{name}"},
        "spec": spec,
    }


def cache_with(*services: dict[str, Any]) -> ClusterCache:
    cache = ClusterCache()
    cache.register(SERVICES)
    cache.replace("services", list(services))
    return cache


def routed_client(url: str, route: Callable[[], Route | None], **kwargs: Any) -> PromqlClient:
    return PromqlClient(url, timeout=2.0, retry=FAST, sleep=lambda _: None, route=route, **kwargs)


# ---------------------------------------------------------------- which hosts name a Service


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("kubepulse-vm.kubepulse-system.svc", ("kubepulse-system", "kubepulse-vm")),
        ("kubepulse-vm.kubepulse-system.svc.cluster.local", ("kubepulse-system", "kubepulse-vm")),
        ("prometheus-server.monitoring.svc.corp.internal.", ("monitoring", "prometheus-server")),
        ("Prometheus.Monitoring.SVC", ("monitoring", "prometheus")),
        ("prometheus.monitoring", None),  # ambiguous with an external host: DNS
        ("prometheus.example.com", None),
        ("svc.example.com", None),
        ("10.96.0.10", None),
    ],
)
def test_only_svc_host_names_are_looked_up_in_the_cache(host: str, expected: tuple[str, str] | None) -> None:
    assert service_of(host) == expected


# ---------------------------------------------------------------- the Service from the cache


def test_with_the_store_dns_failing_queries_go_to_the_cached_cluster_ip_and_succeed() -> None:
    resolver = Resolver()
    resolver.error = NXDOMAIN  # S5: CoreDNS answers NXDOMAIN
    with StubStore(lambda path, params: ok("instant_count.json"), require_auth="Basic dXNlcjpwYXNz") as stub:
        url = f"http://kubepulse-vm.kubepulse-system.svc:{stub.port}"
        address = StoreAddress(url, objects=cache_with(service(ports=(stub.port,))), resolve=resolver)
        client = routed_client(url, address, auth=lambda: "Basic dXNlcjpwYXNz")
        assert [s.value for s in client.query("count(up)")] == [7.0]
        assert client.ping() is True
    assert resolver.calls == []  # the cache answered: DNS was never asked
    assert stub.hosts == [f"kubepulse-vm.kubepulse-system.svc:{stub.port}"] * 2  # the URL's host
    assert stub.authorization == ["Basic dXNlcjpwYXNz"] * 2
    assert address.report() == {"mode": "service", "stale_seconds": None}
    assert counter("kubepulse_core_metrics_store_address", mode="service") == 1
    assert counter("kubepulse_core_metrics_store_address", mode="dns") == 0


@pytest.mark.parametrize(
    "cached",
    [
        pytest.param(None, id="not-in-the-cache"),
        pytest.param(service(ports=(9090,)), id="port-not-served"),
        pytest.param(service(kind="ExternalName"), id="external-name"),
        pytest.param(service(name="other"), id="another-service"),
        pytest.param(service(cluster_ip="None"), id="headless"),  # EndpointSlices are never collected
    ],
)
def test_anything_the_cache_cannot_answer_falls_back_to_dns(cached: dict[str, Any] | None) -> None:
    resolver = Resolver("127.0.0.1")
    with StubStore(lambda path, params: ok("instant_count.json")) as stub:
        url = f"http://kubepulse-vm.kubepulse-system.svc:{stub.port}"
        cache = cache_with(*([cached] if cached is not None else []))
        address = StoreAddress(url, objects=cache, resolve=resolver)
        assert [s.value for s in routed_client(url, address).query("count(up)")] == [7.0]
    assert resolver.calls == [("kubepulse-vm.kubepulse-system.svc", stub.port)]
    assert address.report()["mode"] == "dns"


def test_dns_mode_never_reads_the_cache() -> None:
    resolver = Resolver("127.0.0.1")
    url = "http://kubepulse-vm.kubepulse-system.svc:8428"
    address = StoreAddress(url, mode="dns", objects=cache_with(service()), resolve=resolver)
    assert address() == Route(("127.0.0.1",), 8428, "dns")
    assert len(resolver.calls) == 1


def test_the_cache_is_read_per_request_so_a_new_cluster_ip_is_followed() -> None:
    url = "http://kubepulse-vm.kubepulse-system.svc:8428"
    cache = cache_with(service(cluster_ip="10.96.0.20"))
    address = StoreAddress(url, objects=cache, resolve=Resolver())
    assert address() == Route(("10.96.0.20",), 8428, "service")
    cache.replace("services", [service(cluster_ip="10.96.0.21")])
    assert address() == Route(("10.96.0.21",), 8428, "service")


# ---------------------------------------------------------------- DNS with the last good answer


def test_dns_keeps_the_last_good_answer_for_max_stale_and_asks_again_every_30_s() -> None:
    clock, resolver = Clock(), Resolver("192.0.2.10")
    address = StoreAddress(
        "http://prometheus.example.test:9090", max_stale_seconds=600, resolve=resolver, clock=clock
    )
    assert address() == Route(("192.0.2.10",), 9090, "dns")
    failures = counter("kubepulse_core_metrics_store_dns_failures_total")

    resolver.error = NXDOMAIN
    clock.now += 100
    assert address() == Route(("192.0.2.10",), 9090, "dns_cached")
    assert address.report() == {"mode": "dns_cached", "stale_seconds": 100}
    clock.now += RERESOLVE_SECONDS - 1
    assert address().mode == "dns_cached"
    assert len(resolver.calls) == 2  # held: the failing resolver was not asked again
    clock.now += 2
    assert address().mode == "dns_cached"
    assert len(resolver.calls) == 3  # 30 s on: asked again, still failing
    assert counter("kubepulse_core_metrics_store_dns_failures_total") - failures == 2

    clock.now = 1000.0 + 601  # the answer is now older than maxStaleMinutes
    with pytest.raises(PromqlError) as info:
        address()
    assert info.value.kind == "unavailable"
    assert "192.0.2" not in str(info.value)  # never an address in a message

    resolver.error = None
    resolver.answers = ["192.0.2.11"]
    assert address() == Route(("192.0.2.11",), 9090, "dns")  # resolution works again: a fresh answer


def test_without_any_answer_a_dns_failure_is_an_unreachable_store() -> None:
    resolver = Resolver()
    resolver.error = NXDOMAIN
    url = "http://prometheus.example.test:9090"
    client = routed_client(url, StoreAddress(url, resolve=resolver))
    with pytest.raises(PromqlError) as info:
        client.query("count(up)")
    assert info.value.kind == "unavailable"
    assert len(resolver.calls) == FAST.attempts  # each attempt asks once


def test_an_address_in_the_url_is_used_as_it_is() -> None:
    resolver = Resolver()
    with StubStore(lambda path, params: ok("instant_count.json")) as stub:
        address = StoreAddress(stub.url, objects=cache_with(service()), resolve=resolver)
        assert address() is None  # the client connects to the URL's address itself
        assert [s.value for s in routed_client(stub.url, address).query("count(up)")] == [7.0]
    assert resolver.calls == []
    assert address.report() == {"mode": "address", "stale_seconds": None}


def test_a_route_that_fails_unexpectedly_is_an_unreachable_store_not_a_crash() -> None:
    def broken() -> Route | None:
        raise KeyError("bug")

    with pytest.raises(PromqlError) as info:
        routed_client("http://kubepulse-vm.kubepulse-system.svc:8428", broken).query("count(up)")
    assert info.value.kind == "unavailable"


# ---------------------------------------------------------------- TLS keeps the host name


def certificate(directory: Path, host: str) -> tuple[Path, Path]:
    """A self-signed certificate for `host` (openssl; the test is skipped without it)."""
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl is not installed")
    cert, key = directory / f"{host}.crt", directory / f"{host}.key"
    subprocess.run(  # noqa: S603 - fixed arguments, a test-only certificate
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            f"/CN={host}",
            "-addext",
            f"subjectAltName=DNS:{host}",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return cert, key


def tls_stub(cert: Path, key: Path) -> StubStore:
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    return StubStore(lambda path, params: ok("instant_count.json"), tls=server)


def test_tls_verifies_the_url_host_name_while_connecting_by_address(tmp_path: Path) -> None:
    host = "metrics.example.test"  # never resolvable: the route gives the address
    cert, key = certificate(tmp_path, host)
    with tls_stub(cert, key) as stub:
        url = f"https://{host}:{stub.port}"
        route = Route(("127.0.0.1",), stub.port, "dns_cached")
        trusted = ssl.create_default_context(cafile=str(cert))
        client = routed_client(url, lambda: route, ssl_context=trusted)
        assert [s.value for s in client.query("count(up)")] == [7.0]
    assert stub.hosts == [f"{host}:{stub.port}"]


def test_a_certificate_for_another_host_is_refused_even_at_the_right_address(tmp_path: Path) -> None:
    cert, key = certificate(tmp_path, "other.example.test")
    with tls_stub(cert, key) as stub:
        url = f"https://metrics.example.test:{stub.port}"
        trusted = ssl.create_default_context(cafile=str(cert))
        route = Route(("127.0.0.1",), stub.port, "service")
        with pytest.raises(PromqlError) as info:
            routed_client(url, lambda: route, ssl_context=trusted).query("count(up)")
    assert info.value.kind == "unavailable"
    assert stub.requests == []  # no request was sent over the unverified connection


# ---------------------------------------------------------------- core wiring and /readyz


def test_core_builds_the_resolver_and_readyz_reports_the_mode(tmp_path: Path) -> None:
    with StubStore(lambda path, params: ok("instant_count.json")) as stub:
        settings = parse_settings(
            {
                "agent": {"enabled": False},
                "collection": {"prometheusUrl": f"http://kubepulse-vm.kubepulse-system.svc:{stub.port}"},
                "intelligence": {"runtime": {"detectors": [{"name": "rules"}]}},
            }
        )
        (tmp_path / "store").mkdir()
        engine = sqlite_engine(tmp_path / "store" / "kubepulse.db")
        upgrade(engine)
        core = CoreService(
            settings,
            RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False),
            FakeKubeClient(),
            Store(engine),
            load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False),
        )
        try:
            assert core.store_address is not None
            core.cache.register(SERVICES)
            core.cache.replace("services", [service(ports=(stub.port,))])
            assert core.series.ping().ok is True
            checks = asyncio.run(core.readiness()).checks
            assert checks["metrics_store"]["address"] == {"mode": "service", "stale_seconds": None}
            assert "127.0.0.1" not in str(checks["metrics_store"])  # the mode, never the address
        finally:
            core.detections.close()
            core.incidents.close()
            core.store.close()
    assert stub.hosts == [f"kubepulse-vm.kubepulse-system.svc:{stub.port}"]

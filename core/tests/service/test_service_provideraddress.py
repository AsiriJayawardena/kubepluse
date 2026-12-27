"""Reaching the model provider without cluster DNS (`service/provideraddress.py`; config.md "Reaching
the model provider"; api.md `kubepulse_core_provider_address`).

The resolver is the metrics store's (`service/address.py`; test_service_storeaddress.py covers it).
Here the same rules hold for core's provider client, against a real server on 127.0.0.1:

- with cluster DNS down (S5), a cached Service is reached at its ClusterIP, with the URL's Host header
  and the key, and DNS is never asked;
- a headless Service, an ExternalName, one the cache lacks or a port it does not serve goes to DNS;
- while DNS fails, the last good answer is used for `maxStaleMinutes`, then the request fails as one
  audited transport error that names no address;
- a hosted https endpoint keeps its TLS server name and certificate check at whatever address answers;
- core builds one resolver, and a provider rebuilt by a runtime override keeps using it.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import ssl
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from prometheus_client import REGISTRY

from kubepulse.kb.loader import load_kb
from kubepulse.remediation import openai_compatible
from kubepulse.remediation.openai_compatible import OpenAICompatibleProvider
from kubepulse.remediation.provider import LLMProvider, ProviderError
from kubepulse.service.address import RERESOLVE_SECONDS
from kubepulse.service.cache import ClusterCache
from kubepulse.service.core import CoreService, RuntimeOptions
from kubepulse.service.discovery import ApiResource
from kubepulse.service.provideraddress import ProviderAddress
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store

from conftest import SCHEMA_PATH, TEST_KB
from kubefake import FakeKubeClient
from openaistub import StubProvider, completion

SERVICES = ApiResource("", "v1", "services", "Service", True, frozenset({"list", "watch"}))
MODEL_HOST = "kubepulse-llm.kubepulse-system.svc"
ANSWER = '{"status": "ok"}'
KEY = "sk-test-0123456789abcdefghijkl"  # a fake key; never a real credential


class Dns:
    """The resolver's `socket.getaddrinfo`: answers `addresses`, or NXDOMAIN when there are none."""

    def __init__(self, *addresses: str) -> None:
        self.addresses = addresses
        self.asked: list[str] = []

    def __call__(self, host: str, port: int, **kwargs: Any) -> list[tuple[Any, ...]]:
        self.asked.append(host)
        if not self.addresses:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in self.addresses]


def model_service(port: int, **spec: Any) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "kubepulse-llm", "namespace": "kubepulse-system", "uid": "uid-llm"},
        "spec": {"type": "ClusterIP", "clusterIP": "127.0.0.1", "ports": [{"port": port}], **spec},
    }


def cache_with(*services: dict[str, Any]) -> ClusterCache:
    cache = ClusterCache()
    cache.register(SERVICES)
    cache.replace("services", list(services))
    return cache


def port_of(stub: StubProvider) -> int:
    return int(stub.server.server_address[1])


def ask(url: str, route: ProviderAddress) -> str:
    """One answer from the provider at `url`, reached the way core reaches it."""
    client = OpenAICompatibleProvider(
        base_url=url, model="m", timeout_seconds=20, api_key=lambda: KEY, route=route
    )
    return answer(client)


def answer(provider: LLMProvider) -> str:
    messages: Any = [{"role": "user", "content": "PROMPT-TEXT"}]
    result = asyncio.run(provider.complete(messages, {}, temperature=0.2, max_tokens=900, seed=None))
    return result.content


def modes(metric: str = "kubepulse_core_provider_address") -> list[str]:
    """The modes whose gauge is 1: exactly one, once a request was addressed."""
    known = ("service", "dns", "dns_cached", "address")
    return [mode for mode in known if REGISTRY.get_sample_value(metric, {"mode": mode}) == 1]


# ---------------------------------------------------------------- an in-cluster Service


@pytest.mark.parametrize("host", [MODEL_HOST, f"{MODEL_HOST}.cluster.local"])
def test_with_cluster_dns_down_the_model_is_reached_at_its_cluster_ip(host: str) -> None:
    dns = Dns()  # S5: every name is NXDOMAIN
    with StubProvider([completion(ANSWER)]) as stub:
        url = f"http://{host}:{port_of(stub)}/v1"
        route = ProviderAddress(url, objects=cache_with(model_service(port_of(stub))), resolve=dns)
        assert ask(url, route) == ANSWER
    assert dns.asked == []
    [request] = stub.requests
    assert request.headers["host"] == f"{host}:{port_of(stub)}"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert modes() == ["service"]


@pytest.mark.parametrize(
    "spec",
    [
        pytest.param(None, id="not-in-the-cache"),
        pytest.param({"clusterIP": "None"}, id="headless"),
        pytest.param({"type": "ExternalName", "externalName": "llm.example.test"}, id="external-name"),
        pytest.param({"ports": [{"port": 9}]}, id="port-not-served"),
    ],
)
def test_what_the_cache_cannot_answer_goes_to_dns(spec: dict[str, Any] | None) -> None:
    dns = Dns("127.0.0.1")
    with StubProvider([completion(ANSWER)]) as stub:
        url = f"http://{MODEL_HOST}:{port_of(stub)}/v1"
        services = [] if spec is None else [model_service(port_of(stub), **spec)]
        assert ask(url, ProviderAddress(url, objects=cache_with(*services), resolve=dns)) == ANSWER
    assert dns.asked == [MODEL_HOST]
    assert modes() == ["dns"]


def test_dns_mode_never_reads_the_cache() -> None:
    dns = Dns("127.0.0.1")
    with StubProvider([completion(ANSWER)]) as stub:
        url = f"http://{MODEL_HOST}:{port_of(stub)}/v1"
        cache = cache_with(model_service(port_of(stub), clusterIP="192.0.2.1"))
        assert ask(url, ProviderAddress(url, mode="dns", objects=cache, resolve=dns)) == ANSWER
    assert dns.asked == [MODEL_HOST]


# ---------------------------------------------------------------- DNS and addresses


def test_the_last_good_answer_serves_while_dns_fails_until_it_is_too_old() -> None:
    now = [1000.0]
    dns = Dns("127.0.0.1")
    with StubProvider([completion(ANSWER)]) as stub:
        url = f"http://llm.example.test:{port_of(stub)}/v1"
        route = ProviderAddress(url, max_stale_seconds=600, resolve=dns, clock=lambda: now[0])
        assert ask(url, route) == ANSWER
        dns.addresses = ()  # DNS breaks
        now[0] += RERESOLVE_SECONDS
        assert ask(url, route) == ANSWER
        assert modes() == ["dns_cached"]
        now[0] += 600
        with pytest.raises(ProviderError) as info:
            ask(url, route)
        assert len(stub.requests) == 2
    assert info.value.kind == "transport"
    [attempt] = info.value.attempts
    assert attempt.outcome == "transport_error"
    assert [x for x in ("127.0.0.1", "llm.example.test", KEY) if x in f"{info.value} {attempt}"] == []


def test_a_first_address_that_refuses_is_followed_by_one_that_answers() -> None:
    with StubProvider([completion(ANSWER)]) as stub:
        url = f"http://llm.example.test:{port_of(stub)}/v1"
        # The stub listens on 127.0.0.1 only, so nothing answers at 127.0.0.2.
        assert ask(url, ProviderAddress(url, resolve=Dns("127.0.0.2", "127.0.0.1"))) == ANSWER
    assert len(stub.requests) == 1


def test_an_address_in_the_url_is_used_as_it_is() -> None:
    dns = Dns()
    with StubProvider([completion(ANSWER)]) as stub:
        route = ProviderAddress(stub.base_url, objects=cache_with(model_service(port_of(stub))), resolve=dns)
        assert ask(stub.base_url, route) == ANSWER
    assert dns.asked == []
    assert stub.requests[0].headers["host"] == urlsplit(stub.base_url).netloc
    assert modes() == ["address"]


def test_the_stores_metric_is_not_the_providers() -> None:
    before = modes("kubepulse_core_metrics_store_address")
    ProviderAddress("http://192.0.2.1:8080/v1")()
    ProviderAddress("http://llm.example.test:8080/v1", resolve=Dns("192.0.2.1"))()
    assert modes() == ["dns"]
    assert modes("kubepulse_core_metrics_store_address") == before


# ---------------------------------------------------------------- a hosted https endpoint


def hosted(
    stub: StubProvider, directory: Path, certificate_for: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make `stub` serve https with a certificate for one host name, which the client trusts (openssl;
    the test is skipped without it)."""
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl is not installed")
    cert, key = directory / "tls.crt", directory / "tls.key"
    subject = ["-subj", f"/CN={certificate_for}", "-addext", f"subjectAltName=DNS:{certificate_for}"]
    files = ["-keyout", str(key), "-out", str(cert)]
    subprocess.run(  # noqa: S603 - fixed arguments, a test-only certificate
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", *files, *subject],
        check=True,
        capture_output=True,
        timeout=60,
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    stub.server.socket = server.wrap_socket(stub.server.socket, server_side=True)
    trusted = ssl.create_default_context(cafile=str(cert))
    monkeypatch.setattr(openai_compatible, "_tls_context", lambda: trusted)


def test_a_hosted_endpoint_is_verified_by_its_name_at_the_address_dns_gave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = StubProvider([completion(ANSWER)])
    hosted(stub, tmp_path, "llm.example.test", monkeypatch)
    with stub:
        url = f"https://llm.example.test:{port_of(stub)}/v1"
        assert ask(url, ProviderAddress(url, objects=cache_with(), resolve=Dns("127.0.0.1"))) == ANSWER
    assert stub.requests[0].headers["host"] == f"llm.example.test:{port_of(stub)}"


def test_a_certificate_for_another_name_is_refused_before_anything_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = StubProvider([completion(ANSWER)])
    hosted(stub, tmp_path, "other.example.test", monkeypatch)
    with stub:
        url = f"https://llm.example.test:{port_of(stub)}/v1"
        with pytest.raises(ProviderError) as info:
            ask(url, ProviderAddress(url, resolve=Dns("127.0.0.1")))
    assert info.value.kind == "transport"
    assert stub.requests == []  # neither the key nor the prompt


# ---------------------------------------------------------------- core's wiring


def test_core_gives_its_provider_the_resolver_and_a_rebuilt_provider_keeps_it(tmp_path: Path) -> None:
    def settings(port: int, model: str) -> Any:
        return parse_settings(
            {
                "agent": {"enabled": False},
                "intelligence": {"runtime": {"detectors": [{"name": "rules"}]}},
                "remediation": {"provider": {"baseUrl": f"http://{MODEL_HOST}:{port}/v1", "model": model}},
            }
        )

    engine = sqlite_engine(tmp_path / "kubepulse.db")
    upgrade(engine)
    with StubProvider([completion(ANSWER)]) as stub:
        core = CoreService(
            settings(port_of(stub), "first"),
            RuntimeOptions(data_dir=tmp_path / "data", namespace=None, identity="t", leader_elect=False),
            FakeKubeClient(),
            Store(engine),
            load_kb(TEST_KB, schema_path=SCHEMA_PATH, check_fixtures=False),
        )
        try:
            core.cache.register(SERVICES)
            core.cache.replace("services", [model_service(port_of(stub))])
            # The host resolves nowhere, so each answer proves that the cached Service was used.
            assert answer(core.remediations.providers["openai-compatible"]) == ANSWER
            core.remediations.reconfigure(settings(port_of(stub), "second"))
            assert answer(core.remediations.providers["openai-compatible"]) == ANSWER
            assert answer(core.analyses.providers["openai-compatible"]) == ANSWER  # "Explain with AI"
            assert core.provider_address.report() == {"mode": "service", "stale_seconds": None}
        finally:
            core.detections.close()
            core.incidents.close()
            core.store.close()
    assert [request.body["model"] for request in stub.requests] == ["first", "second", "second"]
    assert {request.headers["host"] for request in stub.requests} == {f"{MODEL_HOST}:{port_of(stub)}"}

"""The provider client's `route` (config.md, "Reaching the model provider"): where a request connects,
and what must not change with it.

Core's route is `service/provideraddress.py`; its tests (tests/service/test_service_provideraddress.py)
use real sockets and TLS. Here the route is a plain function, and the network is a stand-in that
records every connection attempt.

- Only the address changes: the Host header and the TLS server name stay the URL's.
- The addresses are tried in order while connecting fails, never once a request may have been sent.
- However many addresses it takes, a request is one audited attempt within `timeoutSeconds`.
- No error, message or audit field names a host, an address, the key or the prompt.
"""

from __future__ import annotations

import asyncio
import functools
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
import pytest

from kubepulse.remediation.openai_compatible import (
    CONNECT_SECONDS,
    ConnectionRoute,
    OpenAICompatibleProvider,
)
from kubepulse.remediation.provider import Message, ProviderError, ProviderResult

from openaistub import StubProvider, completion, error

HOST = "kubepulse-llm.kubepulse-system.svc"
BASE_URL = f"http://{HOST}:8080/v1"
MESSAGES: list[Message] = [{"role": "user", "content": "PROMPT-TEXT"}]
ANSWER = '{"status": "ok"}'
KEY = "sk-test-0123456789abcdefghijkl"  # a fake key; never a real credential


@dataclass(frozen=True)
class To:
    """A route's answer: the addresses to try, in order."""

    addresses: tuple[str, ...]


@dataclass
class Network:
    """httpx's transport, replaced: an address in `failing` raises, any other host answers."""

    failing: dict[str, Exception] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host in self.failing:
            raise self.failing[request.url.host]
        return httpx.Response(200, content=completion(ANSWER).body)

    @property
    def tried(self) -> list[str]:
        return [request.url.host for request in self.requests]


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Network:
    fake = Network()
    client = functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(fake))
    monkeypatch.setattr(httpx, "AsyncClient", client)
    return fake


def provider(
    route: Callable[[], ConnectionRoute | None] | None, *, base_url: str = BASE_URL, timeout: float = 300
) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        base_url=base_url, model="m", timeout_seconds=timeout, api_key=lambda: KEY, route=route
    )


def to(*addresses: str) -> Callable[[], To]:
    return lambda: To(addresses)


def call(p: OpenAICompatibleProvider) -> ProviderResult:
    return asyncio.run(p.complete(MESSAGES, {}, temperature=0.2, max_tokens=900, seed=None))


def fails(p: OpenAICompatibleProvider) -> ProviderError:
    with pytest.raises(ProviderError) as info:
        call(p)
    text = f"{info.value} {info.value.attempts}"
    assert [private for private in (HOST, "10.96.0.", KEY, "PROMPT-TEXT") if private in text] == []
    return info.value


# ---------------------------------------------------------------- only the address changes


@pytest.mark.parametrize(
    ("base_url", "host_header", "server_name"),
    [
        (BASE_URL, f"{HOST}:8080", HOST),
        ("https://api.example.com/v1", "api.example.com", "api.example.com"),
        ("https://api.example.com:8443/v1", "api.example.com:8443", "api.example.com"),
        ("https://b\u00fccher.example/v1", "xn--bcher-kva.example", "xn--bcher-kva.example"),
    ],
)
@pytest.mark.parametrize("address", ["10.96.0.20", "fd00::20"])
def test_the_connection_goes_to_the_address_and_the_url_keeps_its_host(
    network: Network, base_url: str, host_header: str, server_name: str, address: str
) -> None:
    assert call(provider(to(address), base_url=base_url)).content == ANSWER
    [request] = network.requests
    assert request.url == httpx.URL(f"{base_url}/chat/completions").copy_with(host=address)
    assert request.headers["host"] == host_header
    assert request.extensions["sni_hostname"] == server_name  # also what the certificate is checked for
    assert request.headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("route", [None, lambda: None], ids=["no-route", "the-url-holds-an-address"])
def test_without_an_address_the_request_goes_to_the_urls_host(
    network: Network, route: Callable[[], ConnectionRoute | None] | None
) -> None:
    assert call(provider(route)).content == ANSWER
    [request] = network.requests
    assert request.url == httpx.URL(f"{BASE_URL}/chat/completions")
    assert request.headers["host"] == f"{HOST}:8080"
    assert "sni_hostname" not in request.extensions


# ---------------------------------------------------------------- the addresses, in order


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout])
def test_the_next_address_is_tried_while_connecting_fails(
    network: Network, failure: type[httpx.TransportError]
) -> None:
    network.failing = {"10.96.0.20": failure("10.96.0.20 did not accept")}
    result = call(provider(to("10.96.0.20", "10.96.0.21", "10.96.0.22")))
    assert network.tried == ["10.96.0.20", "10.96.0.21"]  # the one that answered ends the search
    assert [a.outcome for a in result.attempts] == ["ok"]  # one request reached a server: one attempt


def test_an_address_that_never_answers_costs_little_while_another_is_left(network: Network) -> None:
    network.failing = {"10.96.0.20": httpx.ConnectTimeout("no answer")}
    call(provider(to("10.96.0.20", "10.96.0.21"), timeout=300))
    budgets = [request.extensions["timeout"] for request in network.requests]
    assert [budget["connect"] for budget in budgets] == [CONNECT_SECONDS, 300]
    assert [budget["read"] for budget in budgets] == [300, 300]  # a slow answer is not a dead address


@pytest.mark.parametrize(
    "failure", [httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError, httpx.ReadTimeout]
)
def test_a_request_that_may_have_been_sent_is_not_repeated_at_the_next_address(
    network: Network, failure: type[httpx.TransportError]
) -> None:
    network.failing = {"10.96.0.20": failure("lost 10.96.0.20")}
    err = fails(provider(to("10.96.0.20", "10.96.0.21")))
    assert network.tried == ["10.96.0.20"]
    assert len(err.attempts) == 1


@pytest.mark.parametrize(
    ("last", "kind", "outcome"),
    [(httpx.ConnectError, "transport", "transport_error"), (httpx.ConnectTimeout, "timeout", "timeout")],
)
def test_when_no_address_accepts_it_is_one_audited_failure(
    network: Network, last: type[httpx.TransportError], kind: str, outcome: str
) -> None:
    network.failing = {"10.96.0.20": httpx.ConnectError("10.96.0.20"), "10.96.0.21": last("10.96.0.21")}
    err = fails(provider(to("10.96.0.20", "10.96.0.21")))
    assert network.tried == ["10.96.0.20", "10.96.0.21"]
    assert err.kind == kind
    assert [a.outcome for a in err.attempts] == [outcome]


# ---------------------------------------------------------------- the route itself


def no_address() -> To:
    raise OSError(f"{HOST} did not resolve (10.96.0.10)")


def a_bug() -> To:
    raise KeyError("10.96.0.20")


@pytest.mark.parametrize("route", [no_address, a_bug, to()], ids=["unresolved", "a-bug", "empty"])
def test_a_route_without_an_address_is_an_audited_transport_error(
    network: Network, route: Callable[[], To]
) -> None:
    err = fails(provider(route))
    assert network.requests == []  # never the URL's host instead: its name was just asked for
    assert err.kind == "transport"
    assert [a.outcome for a in err.attempts] == ["transport_error"]


def test_the_route_is_asked_for_every_request_and_never_on_the_event_loop() -> None:
    threads: list[int] = []

    def route() -> To:
        threads.append(threading.get_ident())
        return To(("127.0.0.1",))

    with StubProvider([error(429, retry_after="0"), completion(ANSWER)]) as stub:
        base_url = stub.base_url.replace("127.0.0.1", HOST)
        result = call(provider(route, base_url=base_url))
    assert [a.outcome for a in result.attempts] == ["http_429", "ok"]
    assert len(threads) == 2  # a retry may need another address
    assert threading.get_ident() not in threads  # DNS blocks: a slow lookup must not stall the API


def test_the_lookup_counts_towards_timeout_seconds() -> None:
    def slow() -> To:
        threading.Event().wait(1.0)
        return To(("127.0.0.1",))

    err = fails(provider(slow, timeout=0.2))
    assert err.kind == "timeout"
    [attempt] = err.attempts
    assert (attempt.outcome, attempt.latency_ms < 900) == ("timeout", True)

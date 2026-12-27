"""How core reaches an endpoint of its configuration when cluster DNS fails (config.md, "Reaching
the metrics store" and "Reaching the model provider").

`EndpointAddress` is the general resolver, and a client's `route`: asked before every request, it
returns the addresses to open the connection to, and the client keeps the URL (Host header, TLS
server name and certificate check) as it is. Each endpoint has a subclass with its own metric:
`service/storeaddress.py` for the metrics store, `service/provideraddress.py` for the model provider.

- `auto` and a URL host `<name>.<namespace>.svc[.<cluster domain>]`: the Service from core's cache.
  A ClusterIP that serves the URL's port over TCP is used. Anything else falls back to DNS: a
  headless Service (core never collects EndpointSlices, data-formats §1), an ExternalName, a
  Service the cache lacks, or a port the Service does not serve.
- DNS: core resolves the host itself and keeps the last good answer. While resolution fails, that
  answer is used as long as it is at most `maxStaleMinutes` old, and DNS is asked again at most every
  `RERESOLVE_SECONDS`, so a failing resolver is not asked by every request. Without a fresh enough
  answer the request fails (`_unresolved`).
- An address in the URL: None (the client connects to it directly).

Asking DNS blocks, so never call a route on the event loop. Thread-safe: the requests of one client
share one instance. Nothing here logs or reports an address; `report()` gives the mode and the
cached answer's age only.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal, Protocol, Self

from prometheus_client import Counter, Gauge

if TYPE_CHECKING:
    from kubepulse.service.settings import AddressConfig

RERESOLVE_SECONDS: Final = 30.0
SERVICES: Final = "services"

# How a request reached its endpoint (api.md, `checks.metrics_store.address`).
AddressMode = Literal["service", "dns", "dns_cached", "address"]
ADDRESS_MODES: Final[tuple[AddressMode, ...]] = ("service", "dns", "dns_cached", "address")

Resolve = Callable[..., list[tuple[Any, ...]]]


@dataclass(frozen=True)
class Route:
    """Where one request opens its TCP connection: `addresses` in order, each on `port`. The URL
    (Host header, TLS server name and certificate check) is not changed."""

    addresses: tuple[str, ...]
    port: int
    mode: AddressMode


class ObjectSource(Protocol):
    """What the resolver reads from core's cluster cache (`ClusterCache` satisfies it)."""

    def get(self, name: str, key: str) -> dict[str, Any] | None: ...


def _is_ip(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def service_of(host: str) -> tuple[str, str] | None:
    """(namespace, name) when `host` names an in-cluster Service: `<name>.<namespace>.svc`, or that
    followed by a cluster domain (`.cluster.local` or any other). None for any other host."""
    labels = host.rstrip(".").lower().split(".")
    if len(labels) >= 3 and labels[2] == "svc" and labels[0] and labels[1]:
        return labels[1], labels[0]
    return None


def _serves(spec: Mapping[str, Any], port: int) -> bool:
    """Does the Service serve `port` over TCP (`spec.ports[].port`; protocol TCP by default)?"""
    for entry in spec.get("ports") or ():
        if not isinstance(entry, Mapping):
            continue
        if entry.get("port") == port and (entry.get("protocol") or "TCP") == "TCP":
            return True
    return False


class EndpointAddress:
    """The `route` of one endpoint's client (module docstring). Call it for each request."""

    # The endpoint's own metrics, set by each subclass.
    gauge: ClassVar[Gauge]  # by mode: 1 for the last request's, 0 for the others
    dns_failures: ClassVar[Counter | None] = None

    def __init__(
        self,
        base_url: str,
        *,
        mode: Literal["auto", "dns"] = "auto",
        max_stale_seconds: float = 1800.0,
        objects: ObjectSource | None = None,
        resolve: Resolve = socket.getaddrinfo,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url.strip())
        host = parsed.hostname or ""
        self.host = host
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.max_stale = max_stale_seconds
        self._literal = _is_ip(host)
        self._service = service_of(host) if mode == "auto" and objects is not None else None
        self._objects = objects
        self._resolve = resolve
        self._clock = clock
        self._lock = threading.Lock()
        self._good: tuple[tuple[str, ...], float] | None = None  # the last good DNS answer, and when
        self._failed_at: float | None = None  # the last failed resolution since that answer
        self.mode: AddressMode | None = None  # how the last request was addressed
        self._stale: float | None = None  # the cached answer's age when the last request used it

    @classmethod
    def from_settings(cls, base_url: str, config: AddressConfig, *, objects: ObjectSource | None) -> Self:
        return cls(
            base_url, mode=config.mode, max_stale_seconds=config.max_stale_minutes * 60.0, objects=objects
        )

    def _unresolved(self) -> Exception:
        """What a request without any usable address raises. Its message never names the host."""
        return OSError("the host name could not be resolved")

    # ------------------------------------------------------------ the route

    def __call__(self) -> Route | None:
        if self._literal:
            self._note("address", None)
            return None
        if self._service is not None:
            route = self._from_cache(*self._service)
            if route is not None:
                self._note(route.mode, None)
                return route
        return self._from_dns()

    def _from_cache(self, namespace: str, name: str) -> Route | None:
        assert self._objects is not None  # noqa: S101 - set whenever _service is
        service = self._objects.get(SERVICES, f"/Service/{namespace}/{name}")
        if not isinstance(service, Mapping):
            return None
        spec = service.get("spec")
        if not isinstance(spec, Mapping) or spec.get("type") == "ExternalName":
            return None
        cluster_ip = spec.get("clusterIP")  # "None" for a headless Service: not an address
        if _is_ip(cluster_ip) and _serves(spec, self.port):
            return Route((str(cluster_ip),), self.port, "service")
        return None

    def _from_dns(self) -> Route:
        now = self._clock()
        with self._lock:
            good, failed_at = self._good, self._failed_at
        fresh = good if good is not None and now - good[1] <= self.max_stale else None
        if fresh is not None and failed_at is not None and now - failed_at < RERESOLVE_SECONDS:
            return self._cached(fresh[0], now - fresh[1])
        try:
            answers = self._resolve(self.host, self.port, type=socket.SOCK_STREAM)
            addresses = tuple(
                dict.fromkeys(
                    str(info[4][0])
                    for info in answers
                    if info[0] in (socket.AF_INET, socket.AF_INET6) and _is_ip(str(info[4][0]))
                )
            )
            if not addresses:
                raise OSError("no usable address in the answer")
        except (OSError, UnicodeError, IndexError, TypeError):  # socket.gaierror is an OSError
            if self.dns_failures is not None:
                self.dns_failures.inc()
            with self._lock:
                self._failed_at = now
            if fresh is not None:
                return self._cached(fresh[0], now - fresh[1])
            raise self._unresolved() from None
        with self._lock:
            self._good, self._failed_at = (addresses, now), None
        self._note("dns", None)
        return Route(addresses, self.port, "dns")

    def _cached(self, addresses: tuple[str, ...], age: float) -> Route:
        self._note("dns_cached", age)
        return Route(addresses, self.port, "dns_cached")

    # ------------------------------------------------------------ reporting

    def _note(self, mode: AddressMode, stale: float | None) -> None:
        with self._lock:
            changed = mode != self.mode
            self.mode, self._stale = mode, stale
        if changed:
            for each in ADDRESS_MODES:
                self.gauge.labels(mode=each).set(1 if each == mode else 0)

    def report(self) -> dict[str, Any]:
        """The last request's mode, and the age of the cached DNS answer it used (`dns_cached` only):
        `/readyz` `checks.metrics_store.address` for the store (api.md). Never an address."""
        with self._lock:
            mode, stale = self.mode, self._stale
        return {"mode": mode, "stale_seconds": round(stale) if stale is not None else None}

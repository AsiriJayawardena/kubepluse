"""How core reaches the metrics store when cluster DNS fails (config.md, "Reaching the metrics store").

`StoreAddress` is the PromQL client's `route` (`service/promql.py`): the shared resolver
(`service/address.py`: the Service's ClusterIP from core's cache, else DNS with the last good answer
kept) with the store's metrics. Without any usable address a request fails as `unavailable`.

Why (S5, kind, 2026-12-22): CoreDNS answered NXDOMAIN on every node, core looked up
`kubepulse-vm.kubepulse-system.svc` for each query, and 51 of 58 windows of the outage were skipped.

The detection worker, the series requests and the readiness ping share one instance.
"""

from __future__ import annotations

from kubepulse.service.address import RERESOLVE_SECONDS, EndpointAddress, ObjectSource, service_of
from kubepulse.service.metrics import METRICS_STORE_ADDRESS, METRICS_STORE_DNS_FAILURES
from kubepulse.service.promql import PromqlError

__all__ = ["RERESOLVE_SECONDS", "ObjectSource", "StoreAddress", "service_of"]


class StoreAddress(EndpointAddress):
    """The PromQL client's `route` (module docstring). Call it for each request."""

    gauge = METRICS_STORE_ADDRESS
    dns_failures = METRICS_STORE_DNS_FAILURES

    def _unresolved(self) -> PromqlError:
        return PromqlError("unavailable", "the metrics store's host name could not be resolved")

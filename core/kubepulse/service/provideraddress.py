"""How core reaches the model provider when cluster DNS fails (config.md, "Reaching the model provider").

`ProviderAddress` is the provider client's `route` (`remediation/openai_compatible.py`): the shared
resolver (`service/address.py`: the Service's ClusterIP from core's cache, else DNS with the last
good answer kept) with the provider's metric. Without any usable address it raises, and the client
records the request as a transport error.

Why: people ask for an explanation while cluster DNS is down (S5), and the model server inside the
cluster was only known by its Service's name.

Nothing pings the provider, so the last good DNS answer is as old as the last request. Core keeps one
instance for its whole life: a provider that a runtime override rebuilds still has that answer.
"""

from __future__ import annotations

from kubepulse.service.address import EndpointAddress
from kubepulse.service.metrics import PROVIDER_ADDRESS


class ProviderAddress(EndpointAddress):
    """The provider client's `route` (module docstring). Call it for each request."""

    gauge = PROVIDER_ADDRESS

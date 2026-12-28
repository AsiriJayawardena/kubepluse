"""`kubepulse fixer`: the process around the loop.

- **In a pod only.** There is no flag for a kubeconfig, so nobody can point this program at a cluster by
  hand. What it may change comes from the start-up flags (`allow`).
- **One Lease,** `kubepulse-fixer`, and one loop while it is held. Each time of holding it is a `_Term`
  with a new `Fixer`, and a term that is over stays over: a thread that still waits for an answer then
  sends nothing more, even when this pod leads again.
- **A clean stop.** On SIGTERM the step in hand ends, because it may be storing the result of a write.
  Then the Lease is given back, so the next pod starts at once.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import socket
from contextlib import suppress
from typing import Any, Final

from kubepulse import __version__
from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.api import FixerApi, LostLeaseError
from kubepulse.fixer.health import Health, serve
from kubepulse.fixer.loop import IDLE_S, Fixer
from kubepulse.fixer.metrics import FixerMetrics
from kubepulse.service import logs
from kubepulse.service.kube import KubeClient, RestKubeClient, in_cluster
from kubepulse.service.leader import LeaderElector, LeaseClient

log = logging.getLogger(__name__)

LEASE: Final = "kubepulse-fixer"
# How long a stop waits for the step in hand. The pod needs a longer terminationGracePeriodSeconds.
STOP_S: Final = 50.0


class StartError(Exception):
    """The fixer does not start, and this is why."""


class _Term:
    """One time of holding the Lease."""

    def __init__(self) -> None:
        self.over = asyncio.Event()  # no further step
        self.leads = True  # False: no further write either, also in the step in hand
        self.task: asyncio.Task[None] | None = None


class FixerProcess:
    def __init__(
        self, client: KubeClient, namespace: str, allowed: AllowList, identity: str, **elector: Any
    ) -> None:
        self.health = Health()
        self.metrics = FixerMetrics()
        self._client = client
        self._namespace = namespace
        self._allowed = allowed
        self._term: _Term | None = None
        self._stopping = False
        self._elector = LeaderElector(
            LeaseClient(client, namespace, LEASE),
            identity,
            on_started=self._start_term,
            on_stopped=self._end_term,
            on_contact=self.health.contact,
            **elector,
        )

    async def run(self, stop: asyncio.Event) -> None:
        """Until `stop` is set. Then the step in hand ends, and the Lease is given back."""
        give_back = asyncio.Event()
        elector = asyncio.create_task(self._elector.run(give_back))
        beat = asyncio.create_task(self._beat())
        await stop.wait()
        self._stopping = True
        if self._term is not None and self._term.task is not None:
            self._term.over.set()
            _, late = await asyncio.wait({self._term.task}, timeout=STOP_S)
            if late:
                log.warning("the step in hand did not end in %.0f s", STOP_S)
        give_back.set()
        await elector
        beat.cancel()

    async def _beat(self) -> None:
        while True:
            self.health.beat()
            await asyncio.sleep(1)

    async def _start_term(self) -> None:
        if self._stopping:
            return
        term = self._term = _Term()
        api = FixerApi(
            self._client, self._namespace, may_write=lambda: term.leads and self._elector.surely_leads()
        )
        self.health.step()
        self.health.leads = True
        fixer = Fixer(api, self._allowed, self.metrics, progress=self.health.step)
        term.task = asyncio.create_task(self._lead(fixer, term))

    async def _end_term(self) -> None:
        self.health.leads = False
        if self._term is not None:
            self._term.leads = False
            self._term.over.set()

    async def _lead(self, fixer: Fixer, term: _Term) -> None:
        while not term.over.is_set():
            try:
                pause = await asyncio.to_thread(fixer.round)
            except LostLeaseError:
                log.warning("the Lease was lost during a step, or its renewal is late; nothing is sent")
                pause = IDLE_S
            except Exception as exc:  # noqa: BLE001 - the next round may work, and an undo may wait for it
                log.error("unexpected %s in a round", exc.__class__.__name__)
                pause = IDLE_S
            self.health.lists, self.health.unguarded = fixer.reads, fixer.unguarded
            with suppress(TimeoutError):
                await asyncio.wait_for(term.over.wait(), timeout=pause)


async def _main(namespace: str, allowed: AllowList, port: int) -> None:
    stop, here = asyncio.Event(), asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: here.call_soon_threadsafe(stop.set))
    pod = os.environ.get("POD_NAME") or socket.gethostname()
    client = RestKubeClient.in_cluster()
    process = FixerProcess(client, namespace, allowed, f"{pod}_{secrets.token_hex(4)}")
    server = serve(process.health, process.metrics.text, port)
    log.info(
        "kubepulse fixer %s may change workloads in [%s] and [%s], %d changes an hour",
        __version__,
        ", ".join(sorted(allowed.namespaces)),
        ", ".join(sorted(map(str, allowed.objects))),
        allowed.max_per_hour,
    )
    try:
        await process.run(stop)
    finally:
        server.shutdown()


def run(namespace: str | None, allowed: AllowList, *, port: int, log_level: str) -> None:
    if not namespace:
        raise StartError("the namespace is not known: give --namespace, or set POD_NAMESPACE")
    if not in_cluster():
        raise StartError("the fixer runs only in a pod, with its own ServiceAccount")
    logs.configure(log_level)
    try:
        asyncio.run(_main(namespace, allowed, port))
    finally:
        logs.shutdown()

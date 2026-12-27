"""Leader election on a `coordination.k8s.io/v1` Lease (core-service skill, "Leader election").

- Lease `kubepulse-core-leader` in core's own namespace (from `POD_NAMESPACE`, never assumed).
- Lease duration 15 s, renew deadline 10 s, retry period 2 s.
- Acquire and renew with optimistic concurrency: every update carries the resourceVersion that was
  read, so two replicas can never both win (the loser gets 409 Conflict).
- Expiry is judged on this replica's monotonic clock from the moment it last *saw the record change*
  (as client-go does), not on the holder's `renewTime`, so clock skew between nodes does not matter.
- Losing the Lease (another holder, or no successful renew within the renew deadline) calls
  `on_stopped` at once; the caller cancels controller tasks within 2 s and keeps serving reads.
- The renew deadline is enforced even while a request is in flight (a split brain must not happen
  in Postgres mode, where several replicas may run): Lease calls use a short timeout and no retries
  (`retry=False`), each round is bounded with `asyncio.wait_for` to the time left before the
  deadline, a watchdog task stops leading at `last_renew + renew_deadline` whatever the round is
  doing, and Lease calls run on the elector's own single-thread executor, so a slow store call or
  snapshot diff cannot delay them. `last_renew` is the time the successful round *started*.
- On shutdown the holder releases the Lease (empty holder, 1 s duration) so a standby takes over
  without waiting for expiry.
- `on_contact` runs after every round the API server answered, held or not, before leadership changes:
  the agents' heartbeats are judged by it (`heartbeats.py`).

Implemented here (about 100 lines) instead of with the client library's leader-election module, so
cancellation and the asyncio integration are under test.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any, Final

from kubepulse.service.kube import KubeApiError, KubeClient, resource_path
from kubepulse.service.metrics import LEADER

log = logging.getLogger(__name__)

LEASE_DURATION: Final = 15.0
RENEW_DEADLINE: Final = 10.0
RETRY_PERIOD: Final = 2.0
LEASE_REQUEST_TIMEOUT: Final = 4.0
# Consecutive failed rounds after which /readyz lists the elector as failing.
PERSISTENT_ERRORS: Final = 5


def micro_time(now: datetime | None = None) -> str:
    """Kubernetes MicroTime: RFC 3339 with microseconds, UTC."""
    return (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class LeaseClient:
    """get/create/replace of one Lease."""

    def __init__(
        self,
        client: KubeClient,
        namespace: str,
        name: str,
        *,
        timeout: float = LEASE_REQUEST_TIMEOUT,
    ) -> None:
        self.client = client
        self.namespace = namespace
        self.name = name
        self.timeout = timeout

    def _path(self, name: str = "") -> str:
        return resource_path("coordination.k8s.io", "v1", "leases", namespace=self.namespace, name=name)

    def get(self) -> dict[str, Any] | None:
        try:
            doc = self.client.request("GET", self._path(self.name), timeout=self.timeout, retry=False)
        except KubeApiError as exc:
            if exc.status == 404:
                return None
            raise
        return doc if isinstance(doc, dict) else None

    def create(self, spec: dict[str, Any]) -> dict[str, Any]:
        body = {
            "apiVersion": "coordination.k8s.io/v1",
            "kind": "Lease",
            "metadata": {"name": self.name, "namespace": self.namespace},
            "spec": spec,
        }
        doc = self.client.request("POST", self._path(), body=body, timeout=self.timeout, retry=False)
        return doc if isinstance(doc, dict) else body

    def replace(self, lease: dict[str, Any]) -> dict[str, Any]:
        doc = self.client.request("PUT", self._path(self.name), body=lease, timeout=self.timeout, retry=False)
        return doc if isinstance(doc, dict) else lease


class Attempt(enum.Enum):
    HELD = "held"  # we hold the Lease (acquired or renewed)
    OTHER = "other"  # someone else holds a live Lease, or won the race
    ERROR = "error"  # the API server did not answer usefully


Callback = Callable[[], Awaitable[None]]


class LeaderElector:
    def __init__(
        self,
        leases: LeaseClient,
        identity: str,
        *,
        on_started: Callback,
        on_stopped: Callback,
        on_contact: Callable[[], None] | None = None,
        lease_duration: float = LEASE_DURATION,
        renew_deadline: float = RENEW_DEADLINE,
        retry_period: float = RETRY_PERIOD,
        monotonic: Callable[[], float] = time.monotonic,
        wall: Callable[[], str] = micro_time,
    ) -> None:
        self.leases = leases
        self.identity = identity
        self.on_started = on_started
        self.on_stopped = on_stopped
        self.on_contact = on_contact
        self.lease_duration = lease_duration
        self.renew_deadline = renew_deadline
        self.retry_period = retry_period
        self._monotonic = monotonic
        self._wall = wall
        self._observed: tuple[Any, ...] | None = None
        self._observed_at = 0.0
        self._last_renew = 0.0
        self.is_leader = False
        self.consecutive_errors = 0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="leader-lease")
        self._watchdog_task: asyncio.Task[None] | None = None

    def surely_leads(self) -> bool:
        """Whether the Lease is still ours by the clock alone. For a thread that is about to write: the
        event loop, and with it the watchdog, may be late (a frozen or throttled process)."""
        return self.is_leader and self._monotonic() - self._last_renew < self.renew_deadline

    def try_acquire_or_renew(self) -> Attempt:
        """One round against the API server. Blocking; run it in a thread."""
        try:
            lease = self.leases.get()
            now = self._wall()
            if lease is None:
                self.leases.create(
                    {
                        "holderIdentity": self.identity,
                        "leaseDurationSeconds": int(self.lease_duration),
                        "acquireTime": now,
                        "renewTime": now,
                        "leaseTransitions": 0,
                    }
                )
                return Attempt.HELD
            spec = dict(lease.get("spec") or {})
            holder = spec.get("holderIdentity") or ""
            metadata = lease.get("metadata") or {}
            observed = (holder, spec.get("renewTime"), metadata.get("resourceVersion"))
            if observed != self._observed:
                self._observed = observed
                self._observed_at = self._monotonic()
            duration = float(spec.get("leaseDurationSeconds") or self.lease_duration)
            if holder and holder != self.identity and self._monotonic() < self._observed_at + duration:
                return Attempt.OTHER
            if holder != self.identity:
                spec["acquireTime"] = now
                spec["leaseTransitions"] = int(spec.get("leaseTransitions") or 0) + 1
            spec.update(
                {
                    "holderIdentity": self.identity,
                    "leaseDurationSeconds": int(self.lease_duration),
                    "renewTime": now,
                }
            )
            self.leases.replace({**lease, "spec": spec})
            return Attempt.HELD
        except KubeApiError as exc:
            if exc.status == 409:
                return Attempt.OTHER
            log.warning("leader election: lease request failed (%s)", exc.status)
            return Attempt.ERROR
        except Exception as exc:  # noqa: BLE001 - a failed round is an ERROR, never a dead elector
            log.warning("leader election: unexpected %s in a lease round", exc.__class__.__name__)
            return Attempt.ERROR

    def release(self) -> None:
        """Give the Lease up if we hold it. Blocking; best effort."""
        try:
            lease = self.leases.get()
            if lease is None or (lease.get("spec") or {}).get("holderIdentity") != self.identity:
                return
            spec = dict(lease.get("spec") or {})
            spec.update({"holderIdentity": None, "leaseDurationSeconds": 1, "renewTime": self._wall()})
            self.leases.replace({**lease, "spec": spec})
        except KubeApiError as exc:
            log.warning("leader election: release failed (%s)", exc.status)
        except Exception as exc:  # noqa: BLE001 - best effort
            log.warning("leader election: release failed (%s)", exc.__class__.__name__)

    async def _in_executor(self, fn: Callable[[], Any], timeout: float) -> Any:
        """Run `fn` on the elector's own thread, giving up (not waiting) after `timeout`."""
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(self._executor, fn), timeout=max(0.0, timeout))

    async def _set_leader(self, leader: bool) -> None:
        if leader == self.is_leader:
            return
        self.is_leader = leader
        LEADER.set(1 if leader else 0)
        log.info("leader election: %s", "acquired leadership" if leader else "lost leadership")
        if leader:
            self._watchdog_task = asyncio.create_task(self._watchdog(), name="leader-watchdog")
        else:
            watchdog, self._watchdog_task = self._watchdog_task, None
            if watchdog is not None and watchdog is not asyncio.current_task():
                watchdog.cancel()
        await (self.on_started() if leader else self.on_stopped())

    async def _watchdog(self) -> None:
        """Stop leading at `last_renew + renew_deadline`, even while a Lease request is in flight."""
        while self.is_leader:
            remaining = self._last_renew + self.renew_deadline - self._monotonic()
            if remaining <= 0:
                log.warning("leader election: renew deadline passed; stepping down")
                await self._set_leader(False)
                return
            await asyncio.sleep(remaining)

    async def step(self) -> Attempt:
        """One round, then update leadership. Exposed for tests."""
        started = self._monotonic()
        if self.is_leader and started - self._last_renew > self.renew_deadline:
            await self._set_leader(False)  # missed the deadline: stop first, then compete again
        budget = self._last_renew + self.renew_deadline - started if self.is_leader else self.renew_deadline
        try:
            attempt: Attempt = await self._in_executor(self.try_acquire_or_renew, budget)
        except TimeoutError:
            attempt = Attempt.ERROR
            log.warning("leader election: lease round exceeded its time budget")
        if attempt is Attempt.ERROR:
            self.consecutive_errors += 1
        else:
            self.consecutive_errors = 0
            if self.on_contact is not None:
                self.on_contact()
        if attempt is Attempt.HELD:
            self._last_renew = started
            await self._set_leader(True)
        elif attempt is Attempt.OTHER or (
            self.is_leader and self._monotonic() - self._last_renew > self.renew_deadline
        ):
            await self._set_leader(False)
        return attempt

    async def run(self, stop: asyncio.Event) -> None:
        failures = 0
        try:
            while not stop.is_set():
                try:
                    await self.step()
                    failures = 0
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the elector must survive anything but a stop
                    failures += 1
                    self.consecutive_errors = max(self.consecutive_errors, failures)
                    log.warning("leader election: unexpected %s; continuing", exc.__class__.__name__)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=self.retry_period)
        finally:
            if self.is_leader:
                await self._set_leader(False)
                with contextlib.suppress(Exception):
                    await self._in_executor(self.release, LEASE_REQUEST_TIMEOUT * 2)
            self._executor.shutdown(wait=False)

"""Lease-based leader election against the fake API server (optimistic concurrency, expiry, release)."""

from __future__ import annotations

import asyncio
from typing import Any

from kubepulse.service.kube import KubeApiError
from kubepulse.service.leader import Attempt, LeaderElector, LeaseClient

from kubefake import FakeKubeClient

NS = "kubepulse-system"
NAME = "kubepulse-core-leader"


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def elector(
    fake: FakeKubeClient, identity: str, clock: Clock, log: list[str], *, contacts: bool = False
) -> LeaderElector:
    async def started() -> None:
        log.append(f"{identity}:start")

    async def stopped() -> None:
        log.append(f"{identity}:stop")

    counter = iter(range(10_000))
    return LeaderElector(
        LeaseClient(fake, NS, NAME),
        identity,
        on_started=started,
        on_stopped=stopped,
        on_contact=(lambda: log.append(f"{identity}:contact")) if contacts else None,
        monotonic=clock,
        wall=lambda: f"2026-12-13T10:00:{next(counter) % 60:02d}.000000Z",
    )


def lease(fake: FakeKubeClient) -> dict[str, Any]:
    obj = fake.get_object("coordination.k8s.io", "leases", NAME, NS)
    assert obj is not None
    return obj


def test_one_winner_renewals_and_takeover_after_expiry() -> None:
    fake = FakeKubeClient()
    clock = Clock()
    log: list[str] = []
    a = elector(fake, "core-a", clock, log)
    b = elector(fake, "core-b", clock, log)

    async def scenario() -> None:
        assert await a.step() is Attempt.HELD
        assert a.is_leader
        assert lease(fake)["spec"]["holderIdentity"] == "core-a"
        assert lease(fake)["spec"]["leaseDurationSeconds"] == 15
        assert await b.step() is Attempt.OTHER
        assert not b.is_leader
        clock.t += 2
        assert await a.step() is Attempt.HELD  # renew
        assert await b.step() is Attempt.OTHER  # b saw the record change: expiry restarts
        # a stops renewing; b takes over only once the record has been unchanged for 15 s.
        clock.t += 14
        assert await b.step() is Attempt.OTHER
        clock.t += 2
        assert await b.step() is Attempt.HELD
        assert b.is_leader
        spec = lease(fake)["spec"]
        assert spec["holderIdentity"] == "core-b"
        assert spec["leaseTransitions"] == 1
        # a learns it lost on its next round.
        assert await a.step() is Attempt.OTHER
        assert not a.is_leader

    asyncio.run(scenario())
    assert log == ["core-a:start", "core-b:start", "core-a:stop"]


def test_conflict_means_someone_else_won() -> None:
    fake = FakeKubeClient()
    clock = Clock()
    log: list[str] = []
    a = elector(fake, "core-a", clock, log)
    assert a.try_acquire_or_renew() is Attempt.HELD
    path = f"/apis/coordination.k8s.io/v1/namespaces/{NS}/leases/{NAME}"
    fake.fail_next("PUT", path, KubeApiError(409, "Conflict"))
    assert a.try_acquire_or_renew() is Attempt.OTHER


def test_leadership_lost_when_renewals_fail_past_the_deadline() -> None:
    fake = FakeKubeClient()
    clock = Clock()
    log: list[str] = []
    a = elector(fake, "core-a", clock, log)
    path = f"/apis/coordination.k8s.io/v1/namespaces/{NS}/leases/{NAME}"

    async def scenario() -> None:
        await a.step()
        assert a.is_leader
        for _ in range(6):
            clock.t += 2
            fake.fail_next("GET", path, KubeApiError(503, "ServiceUnavailable"))
            await a.step()
        assert not a.is_leader  # 12 s without a renewal > 10 s renew deadline

    asyncio.run(scenario())
    assert log == ["core-a:start", "core-a:stop"]


def test_a_thread_can_ask_the_clock_before_the_watchdog_ran() -> None:
    clock = Clock()
    a = elector(FakeKubeClient(), "core-a", clock, [])

    async def scenario() -> None:
        assert not a.surely_leads()
        await a.step()
        clock.t += a.renew_deadline - 1
        assert a.surely_leads()
        clock.t += 1  # the event loop is late: nobody has stepped down yet
        assert a.is_leader
        assert not a.surely_leads()

    asyncio.run(scenario())


def test_every_answered_round_is_a_contact_before_leadership_changes() -> None:
    """The heartbeat tracker needs to know of an outage before the loops that `on_started` starts read the
    agents' state; a round the API server did not answer is no contact."""
    fake = FakeKubeClient()
    clock = Clock()
    log: list[str] = []
    a = elector(fake, "core-a", clock, log, contacts=True)
    b = elector(fake, "core-b", clock, log, contacts=True)

    async def scenario() -> None:
        assert await a.step() is Attempt.HELD
        assert await b.step() is Attempt.OTHER  # the API server answered a follower too
        real = a.leases.get

        def refused() -> dict[str, Any]:
            raise KubeApiError(0, "connection refused")

        a.leases.get = refused  # type: ignore[method-assign]
        clock.t += 2
        assert await a.step() is Attempt.ERROR
        a.leases.get = real  # type: ignore[method-assign]
        clock.t += 2
        assert await a.step() is Attempt.HELD

    asyncio.run(scenario())
    assert log == ["core-a:contact", "core-a:start", "core-b:contact", "core-a:contact"]


def test_run_releases_the_lease_on_stop() -> None:
    fake = FakeKubeClient()
    clock = Clock()
    log: list[str] = []
    a = elector(fake, "core-a", clock, log)
    a.retry_period = 0.01

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(a.run(stop))
        for _ in range(100):
            if a.is_leader:
                break
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())
    spec = lease(fake)["spec"]
    assert spec["holderIdentity"] is None
    assert spec["leaseDurationSeconds"] == 1
    assert log == ["core-a:start", "core-a:stop"]
    # A standby takes the released Lease at once.
    b = elector(fake, "core-b", clock, log)
    assert b.try_acquire_or_renew() is Attempt.HELD

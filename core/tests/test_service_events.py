"""SSE broadcaster: ids, Last-Event-ID replay, the 10-minute buffer, fan-out and close."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from kubepulse.api.routes.stream import event_stream, format_event
from kubepulse.service.events import Broadcaster


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_replay_after_last_event_id() -> None:
    clock = Clock()
    b = Broadcaster(clock=clock)
    first = b.publish("finding.created", {"id": "f_1"})
    second = b.publish("finding.resolved", {"id": "f_1"})
    third = b.publish("assessment.updated", {"id": "ua-1"})
    assert first.id == f"{b.boot}-1"
    assert [e.id for e in b.replay(first.id)] == [second.id, third.id]
    assert b.replay(third.id) == []
    assert b.replay(None) == []
    # An id from another process cannot be placed: replay everything buffered.
    assert [e.id for e in b.replay("deadbeef-2")] == [first.id, second.id, third.id]
    assert [e.id for e in b.replay("garbage")] == [first.id, second.id, third.id]


def test_buffer_keeps_ten_minutes() -> None:
    clock = Clock()
    b = Broadcaster(clock=clock)
    old = b.publish("agent.silent", {"node": "w-1"})
    clock.now += 601
    new = b.publish("agent.recovered", {"node": "w-1"})
    assert [e.id for e in b.replay(f"{b.boot}-0")] == [new.id]
    assert old.id not in {e.id for e in b.replay("other-1")}


def test_unknown_event_type_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown event type"):
        Broadcaster().publish("finding.exploded", {})


def test_format_event_is_sse() -> None:
    b = Broadcaster()
    event = b.publish("finding.created", {"id": "f_1", "kb_id": "k"})
    assert (
        format_event(event) == f'id: {event.id}\nevent: finding.created\ndata: {{"id":"f_1","kb_id":"k"}}\n\n'
    )


def test_stream_replays_then_follows_then_heartbeats_and_ends_on_close() -> None:
    async def scenario() -> list[str]:
        b = Broadcaster()
        seen = b.publish("finding.created", {"id": "f_1"})
        b.publish("finding.created", {"id": "f_2"})
        sub = b.subscribe(seen.id)
        assert b.subscribers == 1
        chunks: list[str] = []

        async def consume() -> None:
            async for chunk in event_stream(b, sub, heartbeat=0.05):
                chunks.append(chunk)

        async def until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
            # Wait for a condition instead of fixed sleeps: under a loaded machine the consumer and
            # the heartbeat can run late, which made this test flaky in the full suite.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while not predicate():
                if loop.time() > deadline:
                    raise AssertionError(f"condition not reached; chunks so far: {chunks!r}")
                await asyncio.sleep(0.01)

        task = asyncio.create_task(consume())
        await until(lambda: len(chunks) >= 2)  # the retry hint and the replayed f_2
        b.publish("assessment.updated", {"id": "ua-1", "phase": "Completed"})
        await until(lambda: any("event: assessment.updated" in c for c in chunks))
        await until(lambda: ": heartbeat\n\n" in chunks)
        b.close()
        await asyncio.wait_for(task, timeout=2)
        assert b.subscribers == 0
        return chunks

    chunks = asyncio.run(scenario())
    assert chunks[0] == "retry: 5000\n\n"
    assert '"f_2"' in chunks[1]
    assert '"f_1"' not in "".join(chunks)
    # The followed event comes after the replay; a heartbeat may land before or after it.
    followed = next(i for i, c in enumerate(chunks) if "event: assessment.updated" in c)
    assert followed > 1
    assert ": heartbeat\n\n" in chunks

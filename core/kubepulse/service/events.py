"""In-process event broadcaster behind `/api/v1/stream` (docs/specs/api.md, "SSE events").

- Every event gets an id `<boot>-<seq>`: `boot` is random per process, `seq` counts up.
- The last 10 minutes of events stay in a ring buffer. A client reconnecting with `Last-Event-ID`
  gets every buffered event after that id. An id from another process (core restarted, or another
  replica) cannot be placed, so the client gets the whole buffer: events are notifications that
  are safe to see twice, and missing one would be worse.
- `publish` must run on the event loop; threads use `publish_threadsafe`.
- Payloads carry ids, names, kinds and counts only: never object specs or evidence.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from kubepulse.service.metrics import SSE_EVENTS, SSE_SUBSCRIBERS

EVENT_TYPES: Final = frozenset(
    {
        "finding.created",
        "finding.resolved",
        "assessment.updated",
        "rollout.updated",
        "recommendation.changed",
        "detection.created",
        "agent.silent",
        "agent.recovered",
        "remediation.updated",
        "fix.updated",
        "change.recorded",
        "incident.opened",
        "incident.updated",
        "incident.resolved",
        "analysis.updated",
        "settings.changed",
    }
)
RETENTION_SECONDS: Final = 600.0
SUBSCRIBER_QUEUE: Final = 1000


@dataclass(frozen=True)
class Event:
    id: str
    seq: int
    ts: float
    type: str
    data: Mapping[str, Any]


@dataclass(eq=False)  # identity hashing: subscriptions live in a set
class Subscription:
    queue: asyncio.Queue[Event | None]
    replay: list[Event] = field(default_factory=list)
    overflowed: bool = False


class Broadcaster:
    def __init__(
        self,
        *,
        retention_seconds: float = RETENTION_SECONDS,
        max_events: int = 50_000,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.boot = secrets.token_hex(4)
        self.retention_seconds = retention_seconds
        self._clock = clock
        self._buffer: deque[Event] = deque(maxlen=max_events)
        self._seq = 0
        self._subscribers: set[Subscription] = set()
        self.closed = False

    def _trim(self) -> None:
        cutoff = self._clock() - self.retention_seconds
        while self._buffer and self._buffer[0].ts < cutoff:
            self._buffer.popleft()

    def publish(self, event_type: str, data: Mapping[str, Any]) -> Event:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {event_type!r}")
        self._seq += 1
        event = Event(f"{self.boot}-{self._seq}", self._seq, self._clock(), event_type, dict(data))
        self._buffer.append(event)
        self._trim()
        SSE_EVENTS.labels(type=event_type).inc()
        for sub in list(self._subscribers):
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                sub.overflowed = True  # the stream ends; the client reconnects and replays
        return event

    def publish_threadsafe(
        self, loop: asyncio.AbstractEventLoop, event_type: str, data: Mapping[str, Any]
    ) -> None:
        loop.call_soon_threadsafe(self.publish, event_type, data)

    def replay(self, last_event_id: str | None) -> list[Event]:
        self._trim()
        if not last_event_id:
            return []
        boot, _, seq_text = last_event_id.partition("-")
        if boot == self.boot and seq_text.isdigit():
            seq = int(seq_text)
            return [e for e in self._buffer if e.seq > seq]
        return list(self._buffer)

    def subscribe(self, last_event_id: str | None = None) -> Subscription:
        sub = Subscription(asyncio.Queue(maxsize=SUBSCRIBER_QUEUE), self.replay(last_event_id))
        self._subscribers.add(sub)
        SSE_SUBSCRIBERS.set(len(self._subscribers))
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subscribers.discard(sub)
        SSE_SUBSCRIBERS.set(len(self._subscribers))

    def close(self) -> None:
        """End every stream (shutdown). New subscribers get their replay and then end."""
        self.closed = True
        for sub in list(self._subscribers):
            try:
                sub.queue.put_nowait(None)
            except asyncio.QueueFull:
                sub.overflowed = True

    @property
    def subscribers(self) -> int:
        return len(self._subscribers)

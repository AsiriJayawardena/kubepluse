"""`GET /api/v1/stream`: Server-Sent Events with `Last-Event-ID` replay and a 15 s heartbeat."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse

from kubepulse.api.deps import Core, Reader
from kubepulse.api.problems import responses
from kubepulse.service.events import Broadcaster, Event, Subscription

router = APIRouter(prefix="/api/v1", tags=["stream"])
HEARTBEAT_SECONDS = 15.0


def format_event(event: Event) -> str:
    data = json.dumps(event.data, separators=(",", ":"), ensure_ascii=False, default=str)
    return f"id: {event.id}\nevent: {event.type}\ndata: {data}\n\n"


async def event_stream(
    broadcaster: Broadcaster,
    sub: Subscription,
    *,
    heartbeat: float,
    disconnected: Request | None = None,
) -> AsyncIterator[str]:
    try:
        yield "retry: 5000\n\n"
        for event in sub.replay:
            yield format_event(event)
        while not broadcaster.closed:
            try:
                item = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat)
            except TimeoutError:
                if disconnected is not None and await disconnected.is_disconnected():
                    return
                yield ": heartbeat\n\n"
                continue
            if item is None or sub.overflowed:
                return
            yield format_event(item)
    finally:
        broadcaster.unsubscribe(sub)


@router.get(
    "/stream",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}, "description": "SSE stream"},
        **responses(401, 501),
    },
)
async def stream(
    core: Core,
    _: Reader,
    request: Request,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", max_length=64)] = None,
) -> StreamingResponse:
    sub = core.broadcaster.subscribe(last_event_id)
    heartbeat = float(getattr(request.app.state, "sse_heartbeat", HEARTBEAT_SECONDS))
    return StreamingResponse(
        event_stream(core.broadcaster, sub, heartbeat=heartbeat, disconnected=request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

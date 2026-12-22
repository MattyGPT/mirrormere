"""Server-Sent Events (SSE) publish/subscribe hub and FastAPI /api/events route."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(tags=["events"])

VALID_SSE_EVENTS = frozenset(
    {
        "theme_updated",
        "pipeline_progress",
        "asset_updated",
        "people_updated",
        "scan_progress",
        "settings_updated",
    }
)


def format_sse_message(event: str, payload: dict[str, Any]) -> str:
    """Format a named SSE event with compact JSON data."""
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return f"event: {event}\ndata: {encoded}\n\n"


class EventHub:
    """Thread-safe async pub/sub hub backing GET /api/events."""

    def __init__(self, *, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]] | None]] = set()
        self._closed = False
        self._has_subscribers = asyncio.Event()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Attach the running asyncio event loop so background threads can publish safely."""
        self._loop = loop
        self._closed = False
        self._has_subscribers = asyncio.Event()
        if self._subscribers:
            self._has_subscribers.set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    async def wait_for_subscribers(self) -> None:
        """Block without polling until at least one SSE subscriber is connected."""
        if self._subscribers:
            return
        await self._has_subscribers.wait()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[tuple[str, dict[str, Any]] | None]]:
        """Register an SSE client queue for the lifetime of an HTTP stream."""
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers.add(queue)
        self._has_subscribers.set()
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)
            if not self._subscribers:
                self._has_subscribers.clear()

    def _enqueue_nowait(self, item: tuple[str, dict[str, Any]] | None) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(item)

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        """Broadcast an SSE event safely from either the event loop thread or any worker thread."""
        if self._closed or not self._subscribers:
            return
        item = (event, payload)
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is not None and running_loop is self._loop:
            self._enqueue_nowait(item)
        elif self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._enqueue_nowait, item)

    def close(self) -> None:
        """Signal all active SSE subscribers to terminate cleanly."""
        self._closed = True
        self._has_subscribers.clear()
        if self._loop is not None and self._loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is self._loop:
                self._enqueue_nowait(None)
            else:
                self._loop.call_soon_threadsafe(self._enqueue_nowait, None)
        else:
            self._enqueue_nowait(None)


@router.get("/api/events")
async def stream_events(request: Request) -> StreamingResponse:
    """Stream live Mirrormere SSE events with periodic keepalive comments."""
    hub: EventHub = request.app.state.event_hub
    keepalive_sec: float = float(getattr(request.app.state, "sse_keepalive_sec", 15.0))

    async def event_generator() -> AsyncIterator[str]:
        async with hub.subscribe() as queue:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=keepalive_sec)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                event_name, payload = item
                yield format_sse_message(event_name, payload)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

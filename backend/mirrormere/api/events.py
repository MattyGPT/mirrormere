"""Server-Sent Events (SSE) publish/subscribe hub and FastAPI /api/events route."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(tags=["events"])

EVENT_JOURNAL_MAX_ROWS = 2_000

VALID_SSE_EVENTS = frozenset(
    {
        "theme_updated",
        "pipeline_progress",
        "asset_updated",
        "asset_deleted",
        "people_updated",
        "scan_progress",
        "settings_updated",
        "exif_write_progress",
        "denoise_progress",
        "import_progress",
    }
)


def publish_journal_event(
    conn: sqlite3.Connection,
    event_name: str,
    payload: dict[str, Any],
    *,
    max_rows: int = EVENT_JOURNAL_MAX_ROWS,
) -> int:
    """Append a durable cross-process SSE event to `event_journal` and prune beyond `max_rows`.

    Returns the monotonically increasing `seq` primary key.
    """
    payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    now_ms = int(time.time() * 1000)
    row = conn.execute(
        """
        INSERT INTO event_journal (event_name, payload_json, created_at_ms)
        VALUES (?, ?, ?)
        RETURNING seq
        """,
        (str(event_name), payload_json, now_ms),
    ).fetchone()
    seq = int(row["seq"])

    if max_rows > 0:
        cutoff = conn.execute(
            "SELECT seq FROM event_journal ORDER BY seq DESC LIMIT 1 OFFSET ?",
            (int(max_rows),),
        ).fetchone()
        if cutoff is not None:
            conn.execute(
                "DELETE FROM event_journal WHERE seq <= ?",
                (int(cutoff[0]),),
            )
    return seq


def get_latest_journal_seq(conn: sqlite3.Connection) -> int:
    """Return the highest `seq` currently in `event_journal` (0 if empty or table absent)."""
    try:
        row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM event_journal").fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0
    except sqlite3.OperationalError:
        return 0


def read_journal_events_since(
    conn: sqlite3.Connection,
    since_seq: int,
    *,
    limit: int = 500,
) -> list[tuple[int, str, dict[str, Any]]]:
    """Return ordered `(seq, event_name, payload)` tuples with `seq > since_seq`."""
    try:
        rows = conn.execute(
            """
            SELECT seq, event_name, payload_json
            FROM event_journal
            WHERE seq > ?
            ORDER BY seq ASC
            LIMIT ?
            """,
            (int(since_seq), max(1, int(limit))),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    out: list[tuple[int, str, dict[str, Any]]] = []
    for r in rows:
        try:
            parsed = json.loads(str(r["payload_json"]))
            payload = parsed if isinstance(parsed, dict) else {"value": parsed}
        except (ValueError, TypeError):
            payload = {}
        out.append((int(r["seq"]), str(r["event_name"]), payload))
    return out


def format_sse_message(
    event: str,
    payload: dict[str, Any],
    *,
    event_id: int | str | None = None,
) -> str:
    """Format a named SSE event with compact JSON data and optional `id:` frame."""
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if event_id is not None:
        return f"id: {event_id}\nevent: {event}\ndata: {encoded}\n\n"
    return f"event: {event}\ndata: {encoded}\n\n"


class EventHub:
    """Thread-safe async pub/sub hub backing GET /api/events."""

    def __init__(self, *, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]] | None]] = set()
        self._framed_subscribers: set[
            asyncio.Queue[tuple[int | None, str, dict[str, Any]] | None]
        ] = set()
        self._closed = False
        self._has_subscribers = asyncio.Event()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Attach the running asyncio event loop so background threads can publish safely."""
        self._loop = loop
        self._closed = False
        self._has_subscribers = asyncio.Event()
        if self._subscribers or self._framed_subscribers:
            self._has_subscribers.set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers) + len(self._framed_subscribers)

    async def wait_for_subscribers(self) -> None:
        """Block without polling until at least one SSE subscriber is connected."""
        if self._subscribers or self._framed_subscribers:
            return
        await self._has_subscribers.wait()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[tuple[str, dict[str, Any]] | None]]:
        """Register a subscriber queue receiving `(event_name, payload)` tuples."""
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
            if not self._subscribers and not self._framed_subscribers:
                self._has_subscribers.clear()

    @asynccontextmanager
    async def subscribe_frames(
        self,
    ) -> AsyncIterator[asyncio.Queue[tuple[int | None, str, dict[str, Any]] | None]]:
        """Register an SSE client queue receiving `(event_id, event_name, payload)` frames."""
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        queue: asyncio.Queue[tuple[int | None, str, dict[str, Any]] | None] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._framed_subscribers.add(queue)
        self._has_subscribers.set()
        try:
            yield queue
        finally:
            self._framed_subscribers.discard(queue)
            if not self._subscribers and not self._framed_subscribers:
                self._has_subscribers.clear()

    def _enqueue_nowait(
        self,
        item: tuple[int | None, str, dict[str, Any]] | None,
    ) -> None:
        plain_item = None if item is None else (item[1], item[2])
        for queue in list(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(plain_item)
        for fqueue in list(self._framed_subscribers):
            if fqueue.full():
                with suppress(asyncio.QueueEmpty):
                    fqueue.get_nowait()
            with suppress(asyncio.QueueFull):
                fqueue.put_nowait(item)

    def publish(
        self,
        event: str,
        payload: dict[str, Any],
        *,
        event_id: int | None = None,
    ) -> None:
        """Broadcast an SSE event safely from either the event loop thread or any worker thread."""
        if self._closed or (not self._subscribers and not self._framed_subscribers):
            return
        item = (event_id, event, payload)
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


def _parse_last_event_id(request: Request) -> int | None:
    raw = request.headers.get("last-event-id") or request.query_params.get("last_event_id")
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        val = int(cleaned)
        return val if val >= 0 else None
    except ValueError:
        return None


def _replay_journal_since(db: Any, since_seq: int) -> list[tuple[int, str, dict[str, Any]]]:
    with db.read_conn() as conn:
        return read_journal_events_since(conn, since_seq, limit=EVENT_JOURNAL_MAX_ROWS)


@router.get("/api/events")
async def stream_events(request: Request) -> StreamingResponse:
    """Stream live Mirrormere SSE events with `id: {seq}` frames and `Last-Event-ID` replay."""
    hub: EventHub = request.app.state.event_hub
    db = getattr(request.app.state, "db", None)
    keepalive_sec: float = float(getattr(request.app.state, "sse_keepalive_sec", 15.0))
    last_event_id = _parse_last_event_id(request)

    async def event_generator() -> AsyncIterator[str]:
        async with hub.subscribe_frames() as queue:
            yield ": connected\n\n"

            replayed_max_seq: int | None = last_event_id
            if last_event_id is not None and db is not None:
                missed = await asyncio.to_thread(_replay_journal_since, db, last_event_id)
                for seq, ev_name, payload in missed:
                    replayed_max_seq = seq
                    yield format_sse_message(ev_name, payload, event_id=seq)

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
                event_id, event_name, payload = item
                if (
                    event_id is not None
                    and replayed_max_seq is not None
                    and event_id <= replayed_max_seq
                ):
                    continue
                if event_id is not None:
                    replayed_max_seq = event_id
                yield format_sse_message(event_name, payload, event_id=event_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

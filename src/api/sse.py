"""
src/api/sse.py
~~~~~~~~~~~~~~
Shared Server-Sent Events (SSE) utilities for heartbeat framing, error frames,
disconnect probing, origin normalization, and active-connection gauges.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Request
from fastapi.responses import StreamingResponse

from core.metrics import get_metrics_registry

SERVER_INSTANCE_ID: str = uuid4().hex[:12]
_SSE_COUNTERS: dict[str, SSEConnectionCounter] = {}

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def parse_origin(origin_header: str | None) -> str | None:
    """Normalize an HTTP `Origin` header into `scheme://host[:port]`, or None if invalid."""
    if not origin_header:
        return None
    raw = str(origin_header).strip()
    if not raw or raw.lower() == "null":
        return None
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def format_sse_event(
    data: Any,
    *,
    event: str | None = None,
    ensure_ascii: bool = False,
) -> str:
    """Format a JSON-serializable payload as an SSE frame."""
    encoded = (
        data
        if isinstance(data, str)
        else json.dumps(data, ensure_ascii=ensure_ascii)
    )
    if event:
        return f"event: {event}\ndata: {encoded}\n\n"
    return f"data: {encoded}\n\n"


def format_sse_error(payload: Any, *, ensure_ascii: bool = False) -> str:
    """Format an SSE `event: error` frame."""
    return format_sse_event(payload, event="error", ensure_ascii=ensure_ascii)


def format_sse_comment(text: str = "heartbeat") -> str:
    """Format an SSE keepalive/status comment line."""
    return f": {text}\n\n"


async def is_client_disconnected(request: Request, *, timeout: float = 0.01) -> bool:
    """Non-blocking check whether the SSE client socket has disconnected."""
    with contextlib.suppress(TimeoutError):
        return bool(await asyncio.wait_for(request.is_disconnected(), timeout=timeout))
    return False


def create_sse_response(
    stream: AsyncIterator[str],
    *,
    headers: dict[str, str] | None = None,
) -> StreamingResponse:
    """Create a StreamingResponse configured with standard unbuffered SSE headers."""
    merged = dict(SSE_HEADERS)
    if headers:
        merged.update(headers)
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers=merged,
    )


class SSEConnectionCounter:
    """Tracks active SSE connections, caps, drops, and mirrors count into metrics."""

    def __init__(self, gauge_name: str, max_connections: int = 16) -> None:
        self._gauge_name = gauge_name
        self.max_connections = max(1, int(max_connections))
        self.active = 0
        self.dropped_frames = 0
        self.rejected_connections = 0
        self.total_connections = 0
        self.last_snapshot_latency_ms = 0.0
        _SSE_COUNTERS[gauge_name] = self

    def try_acquire(self) -> bool:
        if self.active >= self.max_connections:
            self.rejected_connections += 1
            get_metrics_registry().inc_counter(f"{self._gauge_name}.rejected", 1)
            return False
        self.active += 1
        self.total_connections += 1
        get_metrics_registry().set_gauge(self._gauge_name, float(self.active))
        return True

    def release(self) -> None:
        self.active = max(0, self.active - 1)
        get_metrics_registry().set_gauge(self._gauge_name, float(self.active))

    def record_drop(self, count: int = 1) -> None:
        self.dropped_frames += count
        get_metrics_registry().inc_counter(f"{self._gauge_name}.dropped", count)

    def record_snapshot_latency(self, elapsed_ms: float) -> None:
        self.last_snapshot_latency_ms = max(0.0, float(elapsed_ms))
        get_metrics_registry().set_gauge(
            f"{self._gauge_name}.snapshot_ms", self.last_snapshot_latency_ms
        )

    def stats(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "max_connections": self.max_connections,
            "dropped_frames": self.dropped_frames,
            "rejected_connections": self.rejected_connections,
            "total_connections": self.total_connections,
            "last_snapshot_latency_ms": round(self.last_snapshot_latency_ms, 2),
        }


def get_sse_stats() -> dict[str, dict[str, Any]]:
    """Return telemetry snapshot for all registered SSE connection counters."""
    return {name: counter.stats() for name, counter in _SSE_COUNTERS.items()}

"""Real-time market quote, TopBar indices, and alert SSE stream route."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from api.auth import require_auth
from api.rate_limit import rate_limit_read
from api.sse import (
    create_sse_response,
    format_sse_comment,
    format_sse_event,
    is_client_disconnected,
)
from core.metrics import get_metrics_registry
from core.security import validate_symbol

router = APIRouter()


@router.get(
    "/stream",
    dependencies=[Depends(require_auth), Depends(rate_limit_read)],
)
async def stream_market_updates(
    request: Request,
    symbols: str | None = Query(
        default=None,
        max_length=512,
        description="Comma-separated symbols to watch (max 30)",
    ),
    include_indices: bool = Query(default=True),
    include_alerts: bool = Query(default=True),
    interval_ms: int = Query(default=1000, ge=250, le=15000),
    max_events: int | None = Query(default=None, ge=1, le=1000),
) -> StreamingResponse:
    """
    Stream incremental market quotes, TopBar index updates, and real-time alert triggers
    via the single-collector `MarketStreamHub` & `AlertEventHub` fan-out.
    """
    from alerts.engine import get_alert_event_hub  # noqa: PLC0415
    from api.v1 import market as market_facade  # noqa: PLC0415
    from api.v1 import market_watchlist as mw  # noqa: PLC0415

    if not market_facade.acquire_market_sse_slot():
        raise HTTPException(status_code=429, detail="Too many concurrent market SSE connections.")
    get_metrics_registry().set_gauge(
        "sse.market_active", float(market_facade._active_market_sse_connections)
    )

    try:
        watch_symbols: list[str] = []
        if symbols and symbols.strip():
            watch_symbols = list(
                dict.fromkeys(validate_symbol(s) for s in symbols.split(",") if s.strip())
            )[:30]
        storage = await mw._facade_storage()
    except Exception:
        rem = market_facade.release_market_sse_slot()
        get_metrics_registry().set_gauge("sse.market_active", float(rem))
        raise
    interval_sec = max(0.25, min(15.0, float(interval_ms) / 1000.0))

    async def _indices_payload() -> dict[str, Any]:
        resp = await mw.get_global_indices_summary(symbols=None)
        return dict(resp.model_dump(mode="json"))

    stream_hub = mw.get_market_stream_hub()
    alert_hub = get_alert_event_hub()
    hub_q = alert_hub.subscribe() if include_alerts else None
    sub = stream_hub.subscribe(
        watch_symbols=watch_symbols,
        include_indices=include_indices,
        include_alerts=include_alerts,
        interval_sec=interval_sec,
        storage=storage,
        quote_collector=mw._collect_quote_snapshots,
        indices_summary_fn=_indices_payload,
    )

    def _format_alert(raw_ev: dict[str, Any]) -> str:
        ev_copy = dict(raw_ev)
        unread = ev_copy.pop("_unread_count", 0)
        return format_sse_event(
            {"event": ev_copy, "unread_count": int(unread)},
            event="alert_triggered",
        )

    async def _sse_generator() -> AsyncIterator[str]:
        last_heartbeat = time.monotonic()
        emitted = 0
        try:
            yield format_sse_comment("connected")
            while True:
                if await is_client_disconnected(request):
                    break

                if hub_q is not None:
                    while not hub_q.empty():
                        try:
                            ev = hub_q.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        yield _format_alert(ev)
                        emitted += 1
                        last_heartbeat = time.monotonic()
                        if max_events is not None and emitted >= max_events:
                            return

                while not sub.queue.empty():
                    try:
                        ev_name, payload = sub.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if ev_name == "__shutdown__":
                        return
                    yield format_sse_event(payload, event=ev_name)
                    emitted += 1
                    last_heartbeat = time.monotonic()
                    if max_events is not None and emitted >= max_events:
                        return

                wait_tasks: list[asyncio.Task[Any]] = [
                    asyncio.create_task(sub.queue.get(), name="mkt_hub_get")
                ]
                if hub_q is not None:
                    wait_tasks.append(asyncio.create_task(hub_q.get(), name="alert_hub_get"))
                wait_timeout = max(0.25, min(15.0, interval_sec))
                done: set[asyncio.Task[Any]] = set()
                pending: set[asyncio.Task[Any]] = set()
                try:
                    done, pending = await asyncio.wait(
                        wait_tasks, timeout=wait_timeout, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    unfinished = [t for t in (pending or wait_tasks) if not t.done()]
                    for t in unfinished:
                        t.cancel()
                    if unfinished:
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await asyncio.gather(*unfinished, return_exceptions=True)

                for d in done:
                    if d.cancelled():
                        continue
                    try:
                        res = d.result()
                    except asyncio.CancelledError:
                        continue
                    if d.get_name() == "alert_hub_get":
                        yield _format_alert(res)
                    else:
                        ev_name, payload = res
                        if ev_name == "__shutdown__":
                            return
                        yield format_sse_event(payload, event=ev_name)
                    emitted += 1
                    last_heartbeat = time.monotonic()
                    if max_events is not None and emitted >= max_events:
                        return

                now_mono = time.monotonic()
                if now_mono - last_heartbeat >= 15.0:
                    yield format_sse_comment("heartbeat")
                    last_heartbeat = now_mono
        except asyncio.CancelledError:
            raise
        finally:
            stream_hub.unsubscribe(sub)
            if hub_q is not None:
                alert_hub.unsubscribe(hub_q)
            rem = market_facade.release_market_sse_slot()
            get_metrics_registry().set_gauge("sse.market_active", float(rem))

    return create_sse_response(_sse_generator())

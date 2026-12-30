"""
src/api/market_stream_hub.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Single-collector in-memory pub/sub broadcast Hub for `/api/v1/market/stream` SSE.

Reuses the drop-oldest `asyncio.Queue` fan-out pattern from `AlertEventHub`:
- Spawns a single shared collector task lazily when the first subscriber connects.
- Sleeps/stops automatically when subscriber count drops to zero.
- Unions watched symbols across all subscribers into one batched storage read per tick.
- Fetches TopBar global indices summary once per tick when any subscriber requests it.
- Fans out incremental `quote_delta` and `indices_delta` frames per subscriber.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from core.log_stream import get_log_buffer
from core.version import APP_VERSION

logger = logging.getLogger("api.market_stream_hub")

QuoteCollectorFn = Callable[[Any, list[str]], Awaitable[list[dict[str, Any]]]]
IndicesSummaryFn = Callable[[], Awaitable[dict[str, Any]]]


@dataclass(eq=False)
class MarketSubscription:
    """Per-client subscription state registered with `MarketStreamHub`."""

    watch_symbols: frozenset[str]
    include_indices: bool
    include_alerts: bool
    interval_sec: float
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=128)
    )
    last_quotes: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    last_indices_sig: str = ""

    def push_frame(self, event_name: str, payload: dict[str, Any]) -> None:
        if self.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait((event_name, payload))


class MarketStreamHub:
    """Shared single-collector broadcast hub for live intraday quotes & TopBar indices."""

    def __init__(
        self,
        *,
        quote_collector: QuoteCollectorFn | None = None,
        indices_summary_fn: IndicesSummaryFn | None = None,
    ) -> None:
        self._subscribers: set[MarketSubscription] = set()
        self._collector_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._storage: Any = None
        self._quote_collector = quote_collector
        self._indices_summary_fn = indices_summary_fn
        self._last_status_emit_mono: float = 0.0
        self._last_status_error_count: int = -1
        self._last_collect_ok: bool = True
        self._seen_error_baseline: int = 0

    def configure(
        self,
        *,
        storage: Any | None = None,
        quote_collector: QuoteCollectorFn | None = None,
        indices_summary_fn: IndicesSummaryFn | None = None,
    ) -> None:
        if storage is not None:
            self._storage = storage
        if quote_collector is not None:
            self._quote_collector = quote_collector
        if indices_summary_fn is not None:
            self._indices_summary_fn = indices_summary_fn

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def is_collector_running(self) -> bool:
        return self._collector_task is not None and not self._collector_task.done()

    def subscribe(
        self,
        *,
        watch_symbols: list[str],
        include_indices: bool,
        include_alerts: bool,
        interval_sec: float,
        storage: Any,
        quote_collector: QuoteCollectorFn,
        indices_summary_fn: IndicesSummaryFn,
    ) -> MarketSubscription:
        self.configure(
            storage=storage,
            quote_collector=quote_collector,
            indices_summary_fn=indices_summary_fn,
        )
        sub = MarketSubscription(
            watch_symbols=frozenset(watch_symbols),
            include_indices=include_indices,
            include_alerts=include_alerts,
            interval_sec=max(0.25, min(15.0, float(interval_sec))),
        )
        self._subscribers.add(sub)
        self._ensure_collector_running()
        return sub

    def unsubscribe(self, sub: MarketSubscription) -> None:
        self._subscribers.discard(sub)
        if not self._subscribers:
            self._stop_event.set()
            if self._collector_task is not None and not self._collector_task.done():
                self._collector_task.cancel()
            self._collector_task = None

    async def shutdown(self) -> None:
        self._stop_event.set()
        subs = list(self._subscribers)
        task = self._collector_task
        self._collector_task = None
        self._subscribers.clear()
        for sub in subs:
            sub.push_frame("__shutdown__", {})
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _ensure_collector_running(self) -> None:
        if self._collector_task is not None and not self._collector_task.done():
            return
        self._stop_event.clear()
        self._collector_task = asyncio.create_task(self._collector_loop())

    async def collect_once(self) -> None:
        """Run one shared snapshot poll and fan out incremental deltas to subscribers."""
        subs = list(self._subscribers)
        if not subs:
            return

        collect_ok = True
        # 1. Union watched symbols across all active subscribers -> single batch read
        union_syms: list[str] = sorted(
            {sym for sub in subs for sym in sub.watch_symbols}
        )
        if union_syms and self._quote_collector is not None and self._storage is not None:
            try:
                snaps = await self._quote_collector(self._storage, union_syms)
            except Exception as exc:
                collect_ok = False
                logger.warning("MarketStreamHub quote collect failed: %s", exc, exc_info=True)
                snaps = []
            snap_by_sym = {str(s["symbol"]): s for s in snaps if s.get("symbol")}
            ts_str = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            for sub in subs:
                if not sub.watch_symbols:
                    continue
                changed: list[dict[str, Any]] = []
                for sym in sub.watch_symbols:
                    snap = snap_by_sym.get(sym)
                    if snap is None:
                        continue
                    sig = (
                        snap.get("last_price"),
                        snap.get("pct_change"),
                        snap.get("volume"),
                        snap.get("last_trade_date"),
                    )
                    if sub.last_quotes.get(sym) != sig:
                        sub.last_quotes[sym] = sig
                        changed.append(snap)
                if changed:
                    sub.push_frame("quote_delta", {"items": changed, "ts": ts_str})

        # 2. Fetch global indices summary once if any subscriber wants it
        wants_indices = any(sub.include_indices for sub in subs)
        if wants_indices and self._indices_summary_fn is not None:
            try:
                idx_data = await self._indices_summary_fn()
                idx_sig = json.dumps(idx_data, sort_keys=True, ensure_ascii=False)
                for sub in subs:
                    if not sub.include_indices:
                        continue
                    if idx_sig != sub.last_indices_sig:
                        sub.last_indices_sig = idx_sig
                        sub.push_frame("indices_delta", idx_data)
            except Exception as exc:
                collect_ok = False
                logger.warning("MarketStreamHub indices collect failed: %s", exc, exc_info=True)

        self._last_collect_ok = collect_ok
        # 3. Emit lightweight in-memory system_status frame (~20s cadence or on status/error change)
        now_mono = time.monotonic()
        try:
            err_count = int(get_log_buffer().query(level="ERROR", limit=1).get("error_count", 0))
        except Exception:
            err_count = self._last_status_error_count if self._last_status_error_count >= 0 else 0
        health_state = "live" if self._last_collect_ok else "degraded"
        unread_errors = max(0, err_count - self._seen_error_baseline)
        if (
            self._last_status_emit_mono <= 0.0
            or (now_mono - self._last_status_emit_mono) >= 20.0
            or err_count != self._last_status_error_count
            or not self._last_collect_ok
        ):
            self._last_status_emit_mono = now_mono
            self._last_status_error_count = err_count
            status_payload = {
                "status": health_state,
                "version": APP_VERSION,
                "error_count": err_count,
                "unread_error_count": unread_errors,
                "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            for sub in subs:
                sub.push_frame("system_status", status_payload)

    async def _collector_loop(self) -> None:
        try:
            while self._subscribers and not self._stop_event.is_set():
                await self.collect_once()
                if not self._subscribers or self._stop_event.is_set():
                    break
                sleep_sec = min(sub.interval_sec for sub in self._subscribers)
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=max(0.25, min(15.0, sleep_sec)),
                    )
                except TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("MarketStreamHub loop exited unexpectedly: %s", exc, exc_info=True)
        finally:
            if not self._subscribers:
                self._collector_task = None


_GLOBAL_MARKET_HUB = MarketStreamHub()


def get_market_stream_hub() -> MarketStreamHub:
    """Return process-wide shared `MarketStreamHub` singleton."""
    return _GLOBAL_MARKET_HUB

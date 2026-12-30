"""
storage/write_queue.py
~~~~~~~~~~~~~~~~~~~~~~
Bounded, backpressure-aware sequential disk-write queue for HDD I/O optimization.

Producers (multi-threaded / concurrent network fetch workers) push normalized,
validated MarketBar batches into a bounded queue. A single dedicated consumer
thread drains batches up to `batch_commit_size` or `batch_flush_seconds`,
consolidates Hot Tier Parquet writes, and commits SQLite metadata in one
ACID batch transaction — eliminating disk seek thrashing and lock contention.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.entities import DataRevisionRecord, MarketBar, Timeframe
from storage.intraday_store import IntradayHotStore
from storage.parquet_manager import ParquetStorageManager
from storage.sqlite_meta import SQLiteMetadataManager

logger = logging.getLogger(__name__)


@dataclass
class _WriteRequest:
    kind: str  # "write" | "flush" | "shutdown"
    bars: list[MarketBar] | None = None
    overwrite_existing: bool = False
    immediate: bool = False
    future: concurrent.futures.Future[Any] | None = None


class SequentialWriteQueue:
    """
    Single-consumer sequential writer decoupling concurrent fetch workers
    from physical Parquet + SQLite disk writes.
    """

    def __init__(
        self,
        parquet: ParquetStorageManager,
        sqlite: SQLiteMetadataManager,
        *,
        intraday: IntradayHotStore | None = None,
        max_size: int = 512,
        batch_commit_size: int = 50,
        batch_flush_seconds: float = 2.0,
        post_write_callback: Callable[[str, Timeframe], None] | None = None,
    ) -> None:
        self.parquet = parquet
        self.sqlite = sqlite
        self.intraday = intraday or IntradayHotStore(intraday_dir=parquet.intraday_dir)
        self.max_size = max(1, int(max_size))
        self.batch_commit_size = max(1, int(batch_commit_size))
        self.batch_flush_seconds = max(0.05, float(batch_flush_seconds))
        self._post_write_callback = post_write_callback

        self._queue: queue.Queue[_WriteRequest] = queue.Queue(maxsize=self.max_size)
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._running = False
        self._stop_requested = threading.Event()
        self._total_flushed_batches = 0
        self._total_flushed_rows = 0

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        """Start the single dedicated sequential disk-writer consumer thread."""
        with self._state_lock:
            if self.is_running:
                return
            self._running = True
            self._stop_requested.clear()
            self._thread = threading.Thread(
                target=self._consumer_loop,
                name="mie-hdd-seq-writer",
                daemon=True,
            )
            self._thread.start()

    def submit(
        self,
        bars: list[MarketBar],
        *,
        overwrite_existing: bool = False,
        immediate: bool = False,
        block: bool = True,
        timeout: float | None = None,
    ) -> concurrent.futures.Future[int]:
        """
        Enqueue bars onto the bounded sequential write queue (with backpressure).

        If `immediate=True`, the consumer flushes right after draining any already-queued
        items instead of waiting for `batch_flush_seconds`.
        """
        fut: concurrent.futures.Future[int] = concurrent.futures.Future()
        if not bars:
            fut.set_result(0)
            return fut

        if not self.is_running:
            self.start()

        req = _WriteRequest(
            kind="write",
            bars=list(bars),
            overwrite_existing=overwrite_existing,
            immediate=immediate,
            future=fut,
        )
        self._queue.put(req, block=block, timeout=timeout)
        return fut

    async def enqueue_async(
        self,
        bars: list[MarketBar],
        *,
        overwrite_existing: bool = False,
        immediate: bool = False,
    ) -> int:
        """Async wrapper applying non-blocking backpressure and returning written row count."""
        if not bars:
            return 0
        fut = await asyncio.to_thread(
            self.submit,
            bars,
            overwrite_existing=overwrite_existing,
            immediate=immediate,
            block=True,
        )
        return await asyncio.wrap_future(fut)

    async def enqueue_batch_async(
        self,
        batches: list[list[MarketBar]],
        *,
        overwrite_existing: bool = False,
        immediate: bool = False,
    ) -> list[int | Exception]:
        """Submit all batches to the single writer before awaiting per-batch receipts (B01)."""
        if not batches:
            return []

        def _submit_all() -> list[concurrent.futures.Future[int] | int | Exception]:
            submitted: list[concurrent.futures.Future[int] | int | Exception] = []
            for bars in batches:
                if not bars:
                    submitted.append(0)
                    continue
                try:
                    fut = self.submit(
                        bars,
                        overwrite_existing=overwrite_existing,
                        immediate=immediate,
                        block=True,
                    )
                    submitted.append(fut)
                except Exception as exc:
                    submitted.append(exc)
            return submitted

        submitted = await asyncio.to_thread(_submit_all)
        wait_indices: list[int] = []
        wait_futs: list[asyncio.Future[int]] = []
        results: list[int | Exception] = [0] * len(submitted)
        for idx, item in enumerate(submitted):
            if isinstance(item, concurrent.futures.Future):
                wait_indices.append(idx)
                wait_futs.append(asyncio.wrap_future(item))
            else:
                results[idx] = item

        if wait_futs:
            outcomes = await asyncio.gather(*wait_futs, return_exceptions=True)
            for idx, outcome in zip(wait_indices, outcomes, strict=True):
                if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
                    raise outcome
                results[idx] = int(outcome) if not isinstance(outcome, Exception) else outcome
        return results

    def flush(self, timeout: float = 30.0) -> None:
        """Wait until all currently queued write requests are safely flushed to disk."""
        if not self.is_running:
            return
        fut: concurrent.futures.Future[None] = concurrent.futures.Future()
        self._queue.put(_WriteRequest(kind="flush", future=fut))
        fut.result(timeout=timeout)

    async def flush_async(self, timeout: float = 30.0) -> None:
        """Asynchronously wait for all currently queued items to commit to disk."""
        if not self.is_running:
            return
        fut: concurrent.futures.Future[None] = concurrent.futures.Future()
        await asyncio.to_thread(self._queue.put, _WriteRequest(kind="flush", future=fut))
        await asyncio.wait_for(asyncio.wrap_future(fut), timeout=timeout)

    def shutdown(self, timeout: float = 15.0) -> None:
        """Drain all queued items and stop the writer thread cleanly."""
        with self._state_lock:
            if not self._running and self._thread is None:
                return
            self._running = False
            self._stop_requested.set()
            thread = self._thread

        if thread is not None and thread.is_alive():
            fut: concurrent.futures.Future[None] = concurrent.futures.Future()
            try:
                self._queue.put(_WriteRequest(kind="shutdown", future=fut), timeout=2.0)
                fut.result(timeout=max(1.0, timeout))
            except queue.Full:
                logger.warning(
                    "Write queue full during shutdown; falling back to stop event drain."
                )
            except Exception as exc:
                logger.warning("Write queue shutdown signal timed out: %s", exc)
            thread.join(timeout=max(1.0, timeout))

        with self._state_lock:
            self._thread = None

    async def shutdown_async(self, timeout: float = 15.0) -> None:
        """Asynchronous wrapper for graceful write-queue drain and shutdown."""
        await asyncio.to_thread(self.shutdown, timeout)

    def _consumer_loop(self) -> None:
        """Dedicated single-thread consumer accumulating batches before sequential disk flush."""
        batch: list[_WriteRequest] = []
        batch_started_at: float | None = None

        while True:
            flush_now = False
            post_flush_controls: list[_WriteRequest] = []
            stop_after_flush = False

            if batch:
                assert batch_started_at is not None
                elapsed = time.monotonic() - batch_started_at
                remaining = max(0.01, self.batch_flush_seconds - elapsed)
                try:
                    req = self._queue.get(timeout=remaining)
                except queue.Empty:
                    flush_now = True
                    req = None
            else:
                try:
                    req = self._queue.get(timeout=0.1)
                except queue.Empty:
                    if self._stop_requested.is_set():
                        break
                    continue

            if req is not None:
                if req.kind == "write":
                    if not batch:
                        batch_started_at = time.monotonic()
                    batch.append(req)
                    # Drain immediately available items up to batch_commit_size
                    while len(batch) < self.batch_commit_size:
                        try:
                            nxt = self._queue.get_nowait()
                        except queue.Empty:
                            break
                        if nxt.kind == "write":
                            batch.append(nxt)
                            if nxt.immediate:
                                flush_now = True
                        elif nxt.kind == "flush":
                            post_flush_controls.append(nxt)
                            flush_now = True
                            break
                        elif nxt.kind == "shutdown":
                            post_flush_controls.append(nxt)
                            flush_now = True
                            stop_after_flush = True
                            break
                    if req.immediate or len(batch) >= self.batch_commit_size:
                        flush_now = True
                elif req.kind == "flush":
                    post_flush_controls.append(req)
                    flush_now = True
                elif req.kind == "shutdown":
                    post_flush_controls.append(req)
                    flush_now = True
                    stop_after_flush = True

            if flush_now:
                if batch:
                    self._flush_batch(batch)
                    batch.clear()
                    batch_started_at = None
                for ctrl in post_flush_controls:
                    if ctrl.future is not None and not ctrl.future.done():
                        ctrl.future.set_result(None)
                if stop_after_flush:
                    break

    def _flush_batch(self, batch: list[_WriteRequest]) -> None:
        """Write accumulated daily + intraday batches sequentially on one consumer thread."""
        intraday_reqs = [
            req for req in batch if req.bars and req.bars[0].timeframe.is_intraday()
        ]
        daily_batch = [
            req for req in batch if not (req.bars and req.bars[0].timeframe.is_intraday())
        ]

        notified_pairs: list[tuple[str, Timeframe]] = []
        intraday_resolutions: list[tuple[_WriteRequest, int]] = []
        daily_resolutions: list[tuple[_WriteRequest, int]] = []

        for req in intraday_reqs:
            if not req.bars:
                continue
            try:
                written = self.intraday.write_bars(
                    req.bars, overwrite_existing=req.overwrite_existing
                )
                sym = req.bars[0].symbol.upper().strip()
                tf = req.bars[0].timeframe
                notified_pairs.append((sym, tf))
                intraday_resolutions.append((req, written))
            except Exception as exc:
                if req.future is not None and not req.future.done():
                    req.future.set_exception(exc)

        overwrite_groups: dict[bool, list[_WriteRequest]] = {False: [], True: []}
        for req in daily_batch:
            overwrite_groups[req.overwrite_existing].append(req)

        coverage_entries: list[dict[str, Any]] = []
        revisions: list[DataRevisionRecord] = []

        for overwrite_flag, reqs in overwrite_groups.items():
            if not reqs:
                continue
            symbol_batches = [req.bars for req in reqs if req.bars]
            try:
                results_map = self.parquet.write_bars_hot_batch(
                    symbol_batches,
                    overwrite_existing=overwrite_flag,
                )
            except Exception as exc:
                for req in reqs:
                    if req.future is not None and not req.future.done():
                        req.future.set_exception(exc)
                continue

            for req in reqs:
                if not req.bars:
                    daily_resolutions.append((req, 0))
                    continue
                sym = req.bars[0].symbol.upper().strip()
                tf = req.bars[0].timeframe
                res = results_map.get((sym, tf))
                written = res.new_rows_count if res is not None else 0
                if res is not None and res.revision is not None:
                    revisions.append(res.revision)
                is_noop = bool(
                    res is not None
                    and (getattr(res, "no_op", False) or (written == 0 and not res.sha256_hash))
                )
                if res is not None and not is_noop:
                    is_delta = (not overwrite_flag) and written > 0
                    coverage_entries.append(
                        {
                            "symbol": sym,
                            "timeframe": tf,
                            "start_date": res.start_date,
                            "end_date": res.end_date,
                            "row_count": written if is_delta else max(written, res.total_rows),
                            "row_count_is_delta": is_delta,
                            "file_path": res.final_path,
                            "file_hash": res.sha256_hash,
                            "quality_status": "PASS",
                        }
                    )
                notified_pairs.append((sym, tf))
                daily_resolutions.append((req, written))

        # Intraday Parquet writes succeeded independently of daily SQLite batch commits (STG-09).
        for req, written in intraday_resolutions:
            if req.future is not None and not req.future.done():
                req.future.set_result(written)

        if coverage_entries or revisions:
            try:
                self.sqlite.sync_batch_commit_writes(
                    coverage_entries=coverage_entries,
                    revisions=revisions,
                    ensure_placeholders=True,
                )
            except Exception as sql_err:
                logger.error("Batched SQLite commit failed in write queue: %s", sql_err)
                for req, _ in daily_resolutions:
                    if req.future is not None and not req.future.done():
                        req.future.set_exception(sql_err)
                return

        self._total_flushed_batches += 1
        self._total_flushed_rows += sum(int(e.get("row_count", 0)) for e in coverage_entries)

        if self._post_write_callback is not None:
            for sym, tf in notified_pairs:
                try:
                    self._post_write_callback(sym, tf)
                except Exception as cb_err:
                    logger.warning("Post-write callback error for %s: %s", sym, cb_err)

        for req, written in daily_resolutions:
            if req.future is not None and not req.future.done():
                req.future.set_result(written)

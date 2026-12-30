"""
src/acquisition/task_manager.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Asynchronous Acquisition Task Manager providing:
- Directive 1: Full SQLite persistence, heartbeat tracking, and zombie task detection
- Directive 5: Timeout sharding, 20-minute hard limit guard, and breakpoint resumption
- Non-blocking async queue with concurrency gating and cancellation tokens
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from acquisition.service import (
    AcquisitionService,
    NoNewBarsAvailableError,
    infer_market_from_symbol,
)
from acquisition.task_lifecycle import AcquisitionLifecycleMixin
from config import get_settings
from core.entities import Market, Timeframe
from core.market_profile import check_index_price_plausibility, is_index_symbol
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger("AcquisitionTaskManager")


class AcquisitionTaskManager(AcquisitionLifecycleMixin):
    """
    Manages background data acquisition tasks with SQLite state persistence,
    heartbeat monitoring, zombie task sweeping, and breakpoint recovery.
    """

    HEARTBEAT_INTERVAL_SECONDS = 5.0
    ZOMBIE_TIMEOUT_SECONDS = 120.0
    TASK_HARD_TIMEOUT_SECONDS = 1200.0  # 20 minutes maximum per task

    def __init__(
        self,
        service: AcquisitionService,
        storage: CompositeStorageEngine,
        concurrency: int = 2,
    ) -> None:
        self.service = service
        self.storage = storage
        self.concurrency = max(1, concurrency)
        self._cancellation_events: dict[str, asyncio.Event] = {}
        self._pause_events: dict[str, asyncio.Event] = {}
        self._running_tasks: dict[str, asyncio.Task[Any]] = {}
        self._task_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
        self._task_generations: OrderedDict[str, int] = OrderedDict()
        self._max_tracked_task_meta: int = 200

    def _evict_task_meta_if_needed(self) -> None:
        while len(self._task_locks) > self._max_tracked_task_meta:
            old_id, old_lock = next(iter(self._task_locks.items()))
            if old_id in self._running_tasks or old_lock.locked():
                self._task_locks.move_to_end(old_id)
                break
            self._task_locks.pop(old_id, None)
        while len(self._task_generations) > self._max_tracked_task_meta:
            old_id = next(iter(self._task_generations))
            if old_id in self._running_tasks:
                self._task_generations.move_to_end(old_id)
                break
            self._task_generations.pop(old_id, None)

    def _get_task_lock(self, task_id: str) -> asyncio.Lock:
        lock = self._task_locks.get(task_id)
        if lock is None:
            lock = asyncio.Lock()
            self._task_locks[task_id] = lock
            self._evict_task_meta_if_needed()
        else:
            self._task_locks.move_to_end(task_id)
        return lock

    def _bump_generation(self, task_id: str) -> int:
        gen = self._task_generations.get(task_id, 0) + 1
        self._task_generations[task_id] = gen
        self._task_generations.move_to_end(task_id)
        self._evict_task_meta_if_needed()
        return gen

    async def _await_existing_worker(self, task_id: str, *, timeout: float = 5.0) -> None:
        existing = self._running_tasks.get(task_id)
        if existing is not None and not existing.done():
            with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(existing), timeout=timeout)
            if not existing.done():
                existing.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await existing

    def generate_task_id(self) -> str:
        """Generate human-readable unique task identifier."""
        now_str = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        rand_suffix = uuid.uuid4().hex[:6]
        return f"acq_{now_str}_{rand_suffix}"

    async def create_task(
        self,
        symbols: list[str],
        timeframe: Timeframe = Timeframe.D1,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        params: dict[str, Any] | None = None,
        task_type: str = "acquisition",
        compute_device: str = "auto",
    ) -> str:
        """
        Create a new persistent acquisition task in SQLite.
        """
        now = datetime.now(UTC)
        start = start_date or datetime(now.year - 1, 1, 1, tzinfo=UTC)
        end = end_date or now

        task_id = self.generate_task_id()
        clean_symbols = list(dict.fromkeys(s.upper().strip() for s in symbols if s.strip()))

        await self.storage.sqlite.create_acquisition_task(
            task_id=task_id,
            symbols=clean_symbols,
            timeframe=timeframe.value,
            start_date=start.strftime("%Y-%m-%d"),
            end_date=end.strftime("%Y-%m-%d"),
            params=params or {},
            task_type=task_type,
            compute_device=compute_device,
        )

        self._cancellation_events[task_id] = asyncio.Event()
        self._pause_events[task_id] = asyncio.Event()
        logger.info(
            "Created persistent acquisition task %s with %d symbols (type=%s, device=%s)",
            task_id,
            len(clean_symbols),
            task_type,
            compute_device,
        )
        return task_id

    def start_background_task(self, task_id: str) -> None:
        """Launch background worker for task_id with monotonic generation fencing."""
        existing = self._running_tasks.get(task_id)
        if existing is not None and not existing.done():
            logger.warning(
                "Task %s already has a live worker; skipping duplicate launch.", task_id
            )
            return
        gen = self._bump_generation(task_id)
        self._cancellation_events[task_id] = asyncio.Event()
        self._pause_events[task_id] = asyncio.Event()
        task = asyncio.create_task(
            self._execute_task_pipeline(task_id, generation_id=gen)
        )
        self._running_tasks[task_id] = task

        def _cleanup_callback(fut: asyncio.Future[Any]) -> None:
            if self._running_tasks.get(task_id) is fut:
                self._running_tasks.pop(task_id, None)
                self._cancellation_events.pop(task_id, None)
                self._pause_events.pop(task_id, None)
                lock = self._task_locks.get(task_id)
                if lock is None or not lock.locked():
                    self._task_locks.pop(task_id, None)
                self._task_generations.pop(task_id, None)
            if not fut.cancelled():
                exc = fut.exception()
                if exc is not None:
                    logger.error(
                        "Background task %s failed with exception: %s",
                        task_id,
                        exc,
                    )

        task.add_done_callback(_cleanup_callback)

    async def execute_task_synchronous(
        self,
        task_id: str,
        progress_callback: Callable[[int, int, str, str], None] | None = None,
    ) -> dict[str, Any]:
        """
        Execute task synchronously (e.g. for CLI usage or blocking test drills).
        """
        async with self._get_task_lock(task_id):
            await self._await_existing_worker(task_id)
            gen = self._bump_generation(task_id)
            self._cancellation_events[task_id] = asyncio.Event()
            self._pause_events[task_id] = asyncio.Event()
        await self._execute_task_pipeline(
            task_id, progress_callback=progress_callback, generation_id=gen
        )
        status = await self.get_task_status(task_id)
        return status or {}

    async def cleanup_zombies(self) -> int:
        """
        Directive 1: Detect and clean up zombie tasks.
        """
        count: int = await self.storage.sqlite.cleanup_zombie_tasks(self.ZOMBIE_TIMEOUT_SECONDS)
        if count > 0:
            logger.warning("Cleaned up %d zombie acquisition tasks from SQLite", count)
        return int(count)

    async def get_task_status(self, task_id: str) -> dict[str, Any] | None:
        """Retrieve task details and item breakdown from SQLite."""
        from acquisition.task_status import build_acquisition_task_status

        task_rec: dict[str, Any] | None = await self.storage.sqlite.get_acquisition_task(task_id)
        if not task_rec:
            return None
        items = await self.storage.sqlite.get_acquisition_task_items(task_id)
        checkpoints = await self.storage.sqlite.get_acquisition_checkpoints(task_id)
        return build_acquisition_task_status(task_rec, items, checkpoints)

    # ------------------------------------------------------------------ #
    # Internal Execution Engine
    # ------------------------------------------------------------------ #

    async def _heartbeat_loop(self, task_id: str, cancel_ev: asyncio.Event) -> None:
        """Continuously update last_heartbeat_at while task is actively running."""
        try:
            while not cancel_ev.is_set():
                await self.storage.sqlite.update_acquisition_task_heartbeat(task_id)
                await asyncio.sleep(self.HEARTBEAT_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            pass

    async def _execute_task_pipeline(
        self,
        task_id: str,
        progress_callback: Callable[[int, int, str, str], None] | None = None,
        *,
        generation_id: int | None = None,
    ) -> None:
        """Core dual-track execution worker with checkpointing and generation fencing."""
        if generation_id is None:
            generation_id = self._task_generations.get(task_id, 0)

        def _is_stale_generation() -> bool:
            return self._task_generations.get(task_id, generation_id) != generation_id

        async with self._get_task_lock(task_id):
            if _is_stale_generation():
                logger.info(
                    "Skipping stale acquisition worker for %s (gen=%s)",
                    task_id,
                    generation_id,
                )
                return
            task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
            if not task_rec:
                logger.error("Cannot run task %s: not found in SQLite", task_id)
                return
            cur_status = str(task_rec.get("status", "")).upper()
            if cur_status in ("CANCELLED", "SUCCESS"):
                return
            cancel_ev = self._cancellation_events.setdefault(task_id, asyncio.Event())
            pause_ev = self._pause_events.setdefault(task_id, asyncio.Event())
            await self.storage.sqlite.update_acquisition_task_status(task_id, "RUNNING")

        # Start heartbeat
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(task_id, cancel_ev))

        timeframe = Timeframe(task_rec["timeframe"])
        start = datetime.strptime(task_rec["start_date"], "%Y-%m-%d").replace(tzinfo=UTC)
        end = datetime.strptime(task_rec["end_date"], "%Y-%m-%d").replace(tzinfo=UTC)
        params = task_rec.get("params", {})
        provider_pref = params.get("provider_preference")
        scope = str(params.get("scope") or "symbols").lower()
        date_mode = str(params.get("date_mode") or "custom").lower()
        force_refresh = bool(params.get("force_refresh", False))

        items = await self.storage.sqlite.get_acquisition_task_items(task_id)
        # Checkpoint filter: skip already completed/skipped items
        pending_items = [
            it for it in items if str(it["status"]).upper() not in ("SUCCESS", "SKIPPED")
        ]

        total_count = len(items)
        completed_count = len([it for it in items if str(it["status"]).upper() == "SUCCESS"])
        skipped_count = len([it for it in items if str(it["status"]).upper() == "SKIPPED"])
        failed_count = len([it for it in items if str(it["status"]).upper() == "FAILED"])

        acq_cfg = get_settings().acquisition
        effective_concurrency = max(
            1, min(int(acq_cfg.fetch_concurrency), max(1, self.concurrency))
        )
        semaphore = asyncio.Semaphore(effective_concurrency)
        use_deferred_hdd = (
            (
                getattr(self.storage, "effective_io_profile", "ssd") == "hdd"
                or len(pending_items) >= 10
            )
            and hasattr(self.storage, "flush_writes")
        )

        # Smart incremental & all_history pre-context
        coverage_map: dict[str, dict[str, Any]] = {}
        dirty_indices: set[str] = set()
        listed_date_map: dict[str, datetime] = {}
        if date_mode == "smart_incremental":
            coverage_map = await self.storage.sqlite.get_coverage_map(timeframe.value)
            for it in pending_items:
                idx_sym = str(it["symbol"]).upper().strip()
                if not is_index_symbol(idx_sym) or idx_sym not in coverage_map:
                    continue
                with contextlib.suppress(Exception):
                    existing_df = await self.storage.aread_tail(
                        idx_sym,
                        timeframe,
                        5,
                        columns=("symbol", "ts", "close"),
                    )
                    if not existing_df.is_empty():
                        raw_closes = existing_df["close"].to_list()
                        recent_closes = [float(v) for v in raw_closes if v is not None]
                        if recent_closes and not check_index_price_plausibility(
                            idx_sym, recent_closes
                        ):
                            logger.warning(
                                "Dirty index data detected for %s (recent closes=%s); "
                                "overriding incremental skip and forcing full refresh.",
                                idx_sym,
                                recent_closes,
                            )
                            dirty_indices.add(idx_sym)
        elif date_mode == "all_history":
            all_secs = await self.storage.sqlite.list_all_securities()
            for sec in all_secs:
                ld_raw = sec.get("listed_date")
                if ld_raw:
                    with contextlib.suppress(ValueError):
                        ld_dt = datetime.fromisoformat(str(ld_raw))
                        if ld_dt.tzinfo is None:
                            ld_dt = ld_dt.replace(tzinfo=UTC)
                        listed_date_map[str(sec["symbol"])] = ld_dt

        # Determine slow-lane vs fast-lane
        window_days = max(0, (end.date() - start.date()).days)
        is_history_slow_lane = date_mode == "all_history" or window_days > 14
        lane = "history" if is_history_slow_lane else "fast"

        # Shared batched progress flush state (flushes every 20 items or 0.5s)
        pending_item_updates: list[dict[str, Any]] = []
        item_flush_lock = asyncio.Lock()
        last_flush_mono = asyncio.get_running_loop().time()

        async def _flush_pending_item_updates(*, force: bool = False) -> None:
            nonlocal last_flush_mono
            async with item_flush_lock:
                if not pending_item_updates:
                    return
                now_mono = asyncio.get_running_loop().time()
                if (
                    not force
                    and len(pending_item_updates) < 20
                    and (now_mono - last_flush_mono) < 0.5
                ):
                    return
                batch = list(pending_item_updates)
                pending_item_updates.clear()
                last_flush_mono = now_mono
            if hasattr(self.storage.sqlite, "flush_acquisition_item_updates"):
                await self.storage.sqlite.flush_acquisition_item_updates(task_id, batch)
            else:
                for upd in batch:
                    await self.storage.sqlite.update_acquisition_task_item(
                        task_id=task_id,
                        symbol=upd["symbol"],
                        status=upd["status"],
                        row_count=upd.get("row_count", 0),
                        provider_used=upd.get("provider_used"),
                        source_interface=upd.get("source_interface"),
                        latency_ms=upd.get("latency_ms"),
                        error_message=upd.get("error_message"),
                        increment_attempts=bool(upd.get("increment_attempts", True)),
                    )

        async def _enqueue_item_update(upd: dict[str, Any]) -> None:
            async with item_flush_lock:
                pending_item_updates.append(upd)
                now_mono = asyncio.get_running_loop().time()
                should_flush = (
                    len(pending_item_updates) >= 20 or (now_mono - last_flush_mono) >= 0.5
                )
            if should_flush:
                await _flush_pending_item_updates(force=True)

        item_prev_status_map: dict[str, str] = {
            str(it["symbol"]).upper().strip(): str(it.get("status") or "PENDING").upper().strip()
            for it in items
        }

        # Dual-track Fast-Lane batch snapshot for scope=='all' incremental recent updates
        fast_lane_handled: set[str] = set()
        if (
            scope == "all"
            and not is_history_slow_lane
            and (not provider_pref or str(provider_pref).lower() == "auto")
            and pending_items
            and hasattr(self.service, "acquire_market_snapshot_fast_lane")
        ):
            by_market: dict[Market, set[str]] = {}
            for it in pending_items:
                sym = str(it["symbol"])
                mkt = infer_market_from_symbol(sym)
                by_market.setdefault(mkt, set()).add(sym)

            for mkt, target_syms in by_market.items():
                if cancel_ev.is_set() or pause_ev.is_set():
                    break
                try:
                    succeeded_map, _failed_map = (
                        await self.service.acquire_market_snapshot_fast_lane(
                            market=mkt,
                            trade_date=end,
                            target_symbols=target_syms,
                            deferred_write=True,
                        )
                    )
                    for sym, info in succeeded_map.items():
                        clean_s = str(sym).upper().strip()
                        await _enqueue_item_update(
                            {
                                "symbol": sym,
                                "status": "SUCCESS",
                                "prev_status": item_prev_status_map.get(clean_s, "PENDING"),
                                "row_count": int(info.get("row_count", 1)),
                                "provider_used": info.get("provider_used"),
                                "source_interface": info.get("source_interface"),
                                "latency_ms": info.get("latency_ms"),
                            }
                        )
                        item_prev_status_map[clean_s] = "SUCCESS"
                        fast_lane_handled.add(sym)
                        completed_count += 1
                        if progress_callback:
                            progress_callback(
                                completed_count + skipped_count, total_count, sym, "SUCCESS"
                            )
                    await _flush_pending_item_updates(force=True)
                except Exception as exc:
                    logger.info(
                        "Fast-lane snapshot unavailable for market %s (%s); using per-symbol lane.",
                        mkt.value,
                        exc,
                    )

        remaining_items = [it for it in pending_items if str(it["symbol"]) not in fast_lane_handled]

        failed_reasons: list[str] = []

        def _resolve_symbol_dates(sym: str) -> tuple[bool, datetime, datetime]:
            """Return `(should_skip, sym_start, sym_end)` using incremental or all-history mode."""
            sym_start = start
            sym_end = end
            if date_mode == "smart_incremental" and not force_refresh and sym not in dirty_indices:
                cov = coverage_map.get(sym)
                if cov and cov.get("end_date"):
                    try:
                        cov_end = date.fromisoformat(str(cov["end_date"])[:10])
                        if cov_end >= sym_end.date():
                            return True, sym_start, sym_end
                        sym_start = datetime.combine(
                            cov_end + timedelta(days=1), datetime.min.time(), tzinfo=UTC
                        )
                    except ValueError:
                        pass
            elif date_mode == "all_history":
                if sym in listed_date_map:
                    sym_start = max(listed_date_map[sym], datetime(1990, 12, 19, tzinfo=UTC))
                else:
                    sym_start = max(start, datetime(1990, 12, 19, tzinfo=UTC))
                max_years = int(acq_cfg.max_backfill_years or 0)
                if max_years > 0:
                    floor_dt = datetime(
                        sym_end.year - max_years, sym_end.month, sym_end.day, tzinfo=UTC
                    )
                    if sym_start < floor_dt:
                        sym_start = floor_dt
            if sym_start > sym_end:
                return True, sym_start, sym_end
            return False, sym_start, sym_end

        async def _process_item(item: dict[str, Any]) -> None:
            nonlocal completed_count, skipped_count, failed_count
            if cancel_ev.is_set() or pause_ev.is_set():
                return
            sym = str(item["symbol"])
            async with semaphore:
                if cancel_ev.is_set() or pause_ev.is_set():
                    return

                should_skip, sym_start, sym_end = _resolve_symbol_dates(sym)
                if should_skip:
                    clean_s = sym.upper().strip()
                    await _enqueue_item_update(
                        {
                            "symbol": sym,
                            "status": "SKIPPED",
                            "prev_status": item_prev_status_map.get(clean_s, "PENDING"),
                            "row_count": 0,
                            "error_message": "Already covered up to target end date",
                            "increment_attempts": False,
                        }
                    )
                    item_prev_status_map[clean_s] = "SKIPPED"
                    skipped_count += 1
                    if progress_callback:
                        progress_callback(
                            completed_count + skipped_count, total_count, sym, "SKIPPED"
                        )
                    return

                t0 = datetime.now(UTC)
                try:
                    bars, _spec, archive = await asyncio.wait_for(
                        self.service.acquire_bars(
                            symbol=sym,
                            timeframe=timeframe,
                            start=sym_start,
                            end=sym_end,
                            provider_preference=provider_pref,
                            deferred_write=use_deferred_hdd,
                            lane=lane,
                            overwrite_existing=(
                                force_refresh or sym.upper().strip() in dirty_indices
                            ),
                        ),
                        timeout=max(30.0, float(acq_cfg.request_timeout_seconds) * 2.0),
                    )
                    t1 = datetime.now(UTC)
                    lat = (t1 - t0).total_seconds() * 1000.0

                    clean_s = sym.upper().strip()
                    await _enqueue_item_update(
                        {
                            "symbol": sym,
                            "status": "SUCCESS",
                            "prev_status": item_prev_status_map.get(clean_s, "PENDING"),
                            "row_count": len(bars),
                            "provider_used": archive.provider_name,
                            "source_interface": archive.source_interface,
                            "latency_ms": lat,
                        }
                    )
                    item_prev_status_map[clean_s] = "SUCCESS"
                    completed_count += 1
                    if progress_callback:
                        progress_callback(
                            completed_count + skipped_count, total_count, sym, "SUCCESS"
                        )
                except NoNewBarsAvailableError as empty_err:
                    t1 = datetime.now(UTC)
                    lat = (t1 - t0).total_seconds() * 1000.0
                    clean_s = sym.upper().strip()
                    has_existing_cov = bool((coverage_map.get(sym) or {}).get("end_date"))
                    if (
                        date_mode == "smart_incremental"
                        and not force_refresh
                        and has_existing_cov
                        and sym not in dirty_indices
                    ):
                        logger.info(
                            "No newer bars available yet for %s in task %s (%s); marking SKIPPED.",
                            sym,
                            task_id,
                            empty_err,
                        )
                        await _enqueue_item_update(
                            {
                                "symbol": sym,
                                "status": "SKIPPED",
                                "prev_status": item_prev_status_map.get(clean_s, "PENDING"),
                                "row_count": 0,
                                "latency_ms": lat,
                                "error_message": (
                                    "No newer bars available yet from upstream provider"
                                ),
                                "increment_attempts": False,
                            }
                        )
                        item_prev_status_map[clean_s] = "SKIPPED"
                        skipped_count += 1
                        if progress_callback:
                            progress_callback(
                                completed_count + skipped_count, total_count, sym, "SKIPPED"
                            )
                        return
                    err_text = str(empty_err).strip() or type(empty_err).__name__
                    logger.warning(
                        "Acquisition failed for item %s in task %s: %s",
                        sym,
                        task_id,
                        err_text,
                    )
                    await _enqueue_item_update(
                        {
                            "symbol": sym,
                            "status": "FAILED",
                            "prev_status": item_prev_status_map.get(clean_s, "PENDING"),
                            "latency_ms": lat,
                            "error_message": err_text[:300],
                        }
                    )
                    item_prev_status_map[clean_s] = "FAILED"
                    failed_count += 1
                    failed_reasons.append(f"{sym}: {err_text[:140]}")
                    if progress_callback:
                        progress_callback(
                            completed_count + skipped_count,
                            total_count,
                            sym,
                            f"FAILED: {err_text}",
                        )
                except Exception as item_err:
                    t1 = datetime.now(UTC)
                    lat = (t1 - t0).total_seconds() * 1000.0
                    err_text = str(item_err).strip() or type(item_err).__name__
                    logger.warning(
                        "Acquisition failed for item %s in task %s: %s",
                        sym,
                        task_id,
                        err_text,
                    )
                    clean_s = sym.upper().strip()
                    await _enqueue_item_update(
                        {
                            "symbol": sym,
                            "status": "FAILED",
                            "prev_status": item_prev_status_map.get(clean_s, "PENDING"),
                            "latency_ms": lat,
                            "error_message": err_text[:300],
                        }
                    )
                    item_prev_status_map[clean_s] = "FAILED"
                    failed_count += 1
                    failed_reasons.append(f"{sym}: {err_text[:140]}")
                    if progress_callback:
                        progress_callback(
                            completed_count + skipped_count,
                            total_count,
                            sym,
                            f"FAILED: {err_text}",
                        )

        hard_timeout = self.TASK_HARD_TIMEOUT_SECONDS
        if hard_timeout >= 1200.0 and len(remaining_items) > 100:
            hard_timeout = max(hard_timeout, len(remaining_items) * 3.0)

        try:
            async with asyncio.timeout(hard_timeout):
                worker_coros = [_process_item(it) for it in remaining_items]
                if worker_coros:
                    await asyncio.gather(*worker_coros)
                if use_deferred_hdd or fast_lane_handled:
                    await self.storage.flush_writes()

        except TimeoutError:
            err_msg = (
                f"Task exceeded hard execution limit of {hard_timeout}s. "
                "Force stopped."
            )
            logger.error(err_msg)
            cancel_ev.set()
            async with self._get_task_lock(task_id):
                if _is_stale_generation():
                    return
                timeout_updates = [
                    {
                        "symbol": str(it["symbol"]),
                        "status": "FAILED",
                        "prev_status": item_prev_status_map.get(
                            str(it["symbol"]).upper().strip(), "PENDING"
                        ),
                        "error_message": err_msg[:300],
                    }
                    for it in remaining_items
                    if item_prev_status_map.get(str(it["symbol"]).upper().strip(), "PENDING")
                    not in ("SUCCESS", "SKIPPED", "FAILED")
                ]
                if timeout_updates:
                    with contextlib.suppress(Exception):
                        if hasattr(self.storage.sqlite, "flush_acquisition_item_updates"):
                            await self.storage.sqlite.flush_acquisition_item_updates(
                                task_id, timeout_updates
                            )
                await self.storage.sqlite.update_acquisition_task_status(
                    task_id, "FAILED", error_message=err_msg
                )
            return
        finally:
            with contextlib.suppress(Exception):
                await _flush_pending_item_updates(force=True)
            if use_deferred_hdd or fast_lane_handled:
                with contextlib.suppress(Exception):
                    await self.storage.flush_writes()
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

        # Final task status resolution under lock + generation fence
        async with self._get_task_lock(task_id):
            latest_rec = await self.storage.sqlite.get_acquisition_task(task_id)
            latest_status = str((latest_rec or {}).get("status", "")).upper()
            if _is_stale_generation() or latest_status in ("CANCELLED", "PAUSED"):
                logger.info(
                    "Preserving external terminal state '%s' for task %s (gen=%s)",
                    latest_status,
                    task_id,
                    generation_id,
                )
                return

            if pause_ev.is_set() and not cancel_ev.is_set():
                final_status = "PAUSED"
                err = "Paused at checkpoint by user request"
            elif cancel_ev.is_set():
                final_status = "CANCELLED"
                err = "Task was cancelled before completion"
            elif failed_count == 0 and (completed_count + skipped_count) >= total_count:
                final_status = "SUCCESS"
                err = None
            else:
                reason_summary = "; ".join(failed_reasons[:3])
                if not reason_summary:
                    failed_db = [
                        f"{fi['symbol']}: {fi['error_message']}"
                        for fi in items
                        if str(fi.get("status", "")).upper() == "FAILED" and fi.get("error_message")
                    ]
                    reason_summary = "; ".join(failed_db[:3])
                suffix = f" ({reason_summary})" if reason_summary else ""
                if completed_count > 0 and failed_count > 0:
                    final_status = "PARTIAL_SUCCESS"
                    err = f"{failed_count} of {total_count} symbols failed{suffix}"[:400]
                else:
                    final_status = "FAILED"
                    err = (
                        f"{failed_count} of {total_count} symbols failed{suffix}"
                        if skipped_count > 0
                        else f"All {total_count} symbols failed{suffix}"
                    )[:400]

            await self.storage.sqlite.update_acquisition_task_status(
                task_id=task_id,
                status=final_status,
                error_message=err,
            )
        logger.info(
            "Task %s finished with status '%s' (completed=%d, failed=%d, total=%d)",
            task_id,
            final_status,
            completed_count,
            failed_count,
            total_count,
        )

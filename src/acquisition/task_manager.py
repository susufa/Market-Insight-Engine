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
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from acquisition.service import AcquisitionService, infer_market_from_symbol
from config import get_settings
from core.entities import Market, Timeframe
from core.market_profile import check_index_price_plausibility, is_index_symbol
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger("AcquisitionTaskManager")


class AcquisitionTaskManager:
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
        """Launch background worker for task_id."""
        if task_id not in self._cancellation_events:
            self._cancellation_events[task_id] = asyncio.Event()
        if task_id not in self._pause_events:
            self._pause_events[task_id] = asyncio.Event()
        task = asyncio.create_task(self._execute_task_pipeline(task_id))
        self._running_tasks[task_id] = task

        def _cleanup_callback(fut: asyncio.Future[Any]) -> None:
            self._running_tasks.pop(task_id, None)
            self._cancellation_events.pop(task_id, None)
            self._pause_events.pop(task_id, None)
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
        if task_id not in self._cancellation_events:
            self._cancellation_events[task_id] = asyncio.Event()
        if task_id not in self._pause_events:
            self._pause_events[task_id] = asyncio.Event()
        await self._execute_task_pipeline(task_id, progress_callback=progress_callback)
        status = await self.get_task_status(task_id)
        return status or {}

    async def pause_task(self, task_id: str) -> bool:
        """Request graceful checkpoint pause of a running task."""
        task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
        if not task_rec:
            raise ValueError(f"Task '{task_id}' not found in database.")
        if task_id not in self._pause_events:
            self._pause_events[task_id] = asyncio.Event()
        self._pause_events[task_id].set()
        await self.storage.sqlite.update_acquisition_task_status(
            task_id=task_id,
            status="PAUSED",
            error_message="Paused at checkpoint by user request",
        )
        logger.info("Task %s pause requested", task_id)
        return True

    async def cancel_task(self, task_id: str) -> bool:
        """Request graceful cancellation of a running task."""
        if task_id in self._cancellation_events:
            self._cancellation_events[task_id].set()

        await self.storage.sqlite.update_acquisition_task_status(
            task_id=task_id,
            status="CANCELLED",
            error_message="User requested task cancellation",
        )
        logger.info("Task %s cancellation requested", task_id)
        return True

    async def shutdown(self, *, timeout_seconds: float = 5.0) -> None:
        """Request graceful cancellation and await running background acquisition tasks."""
        for ev in list(self._cancellation_events.values()):
            ev.set()

        pending = [t for t in list(self._running_tasks.values()) if not t.done()]
        for task in pending:
            task.cancel()

        if pending:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=max(0.1, timeout_seconds),
                )

        self._running_tasks.clear()
        self._cancellation_events.clear()
        self._pause_events.clear()

    async def resume_task(
        self,
        task_id: str,
        background: bool = True,
    ) -> bool:
        """
        Resume a paused, interrupted, or partially failed task from SQLite checkpoint.
        Skips already completed/skipped items and processes pending/failed/interrupted items.
        """
        task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
        if not task_rec:
            raise ValueError(f"Task '{task_id}' not found in database.")

        if task_rec["status"] == "SUCCESS":
            logger.info("Task %s already succeeded; nothing to resume.", task_id)
            return False

        await self.storage.sqlite.reset_failed_checkpoints(task_id, include_pending=True)
        self._cancellation_events[task_id] = asyncio.Event()
        self._pause_events[task_id] = asyncio.Event()
        if background:
            self.start_background_task(task_id)
        else:
            await self._execute_task_pipeline(task_id)
        return True

    async def retry_failed_task(
        self,
        task_id: str,
        background: bool = True,
    ) -> list[str]:
        """
        Reset only failed checkpoints for `task_id` and re-execute them without touching
        already completed or skipped symbols.
        """
        task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
        if not task_rec:
            raise ValueError(f"Task '{task_id}' not found in database.")

        failed_symbols = await self.storage.sqlite.reset_failed_checkpoints(
            task_id, include_pending=False
        )
        if not failed_symbols:
            return []

        self._cancellation_events[task_id] = asyncio.Event()
        self._pause_events[task_id] = asyncio.Event()
        if background:
            self.start_background_task(task_id)
        else:
            await self._execute_task_pipeline(task_id)
        return failed_symbols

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
        task_rec: dict[str, Any] | None = await self.storage.sqlite.get_acquisition_task(task_id)
        if not task_rec:
            return None
        items = await self.storage.sqlite.get_acquisition_task_items(task_id)
        checkpoints = await self.storage.sqlite.get_acquisition_checkpoints(task_id)
        chk_by_sym = {c["symbol"]: c for c in checkpoints}
        task_rec["items"] = items

        completed_count = len(
            [it for it in items if str(it.get("status", "")).upper() == "SUCCESS"]
        )
        skipped_count = len(
            [it for it in items if str(it.get("status", "")).upper() == "SKIPPED"]
        )
        failed_count = len(
            [it for it in items if str(it.get("status", "")).upper() == "FAILED"]
        )

        # Compute progress percentage & timing metrics
        total = int(task_rec["total_symbols"])
        done = completed_count + skipped_count + failed_count
        task_rec["progress_percent"] = (done / total * 100.0) if total > 0 else 100.0

        elapsed_seconds: float | None = None
        started_raw = task_rec.get("started_at") or task_rec.get("created_at")
        if started_raw:
            try:
                start_dt = datetime.fromisoformat(str(started_raw))
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=UTC)
                finished_raw = task_rec.get("finished_at")
                if finished_raw:
                    end_dt = datetime.fromisoformat(str(finished_raw))
                    if end_dt.tzinfo is None:
                        end_dt = end_dt.replace(tzinfo=UTC)
                else:
                    end_dt = datetime.now(UTC)
                elapsed_seconds = max(0.0, round((end_dt - start_dt).total_seconds(), 2))
            except ValueError:
                elapsed_seconds = None

        task_status = str(task_rec.get("status", "")).upper()
        terminal_statuses = {
            "SUCCESS",
            "FAILED",
            "CANCELLED",
            "PARTIAL_SUCCESS",
            "INTERRUPTED",
            "PAUSED",
        }
        if task_status in terminal_statuses:
            eta_seconds: float | None = 0.0 if task_status != "PAUSED" else None
        elif done > 0 and total > done and elapsed_seconds is not None and elapsed_seconds > 0:
            eta_seconds = round((elapsed_seconds / done) * (total - done), 2)
        else:
            eta_seconds = None

        symbols_per_minute: float | None = None
        if done > 0 and elapsed_seconds is not None and elapsed_seconds > 0.2:
            symbols_per_minute = round((done / elapsed_seconds) * 60.0, 2)

        failed_items: list[dict[str, Any]] = []
        for it in items:
            if str(it.get("status", "")).upper() == "FAILED":
                sym = str(it["symbol"])
                chk = chk_by_sym.get(sym, {})
                failed_items.append(
                    {
                        "symbol": sym,
                        "error_message": (
                            it.get("error_message") or chk.get("last_error") or "Unknown error"
                        ),
                        "attempts": int(chk.get("attempts", 1)),
                    }
                )

        current_symbol: str | None = None
        if task_status not in terminal_statuses:
            for item in items:
                if str(item.get("status", "")).upper() == "RUNNING":
                    current_symbol = str(item["symbol"])
                    break
            if current_symbol is None:
                for item in items:
                    if str(item.get("status", "")).upper() == "PENDING":
                        current_symbol = str(item["symbol"])
                        break

        task_rec["completed_count"] = completed_count
        task_rec["skipped_count"] = skipped_count
        task_rec["failed_count"] = failed_count
        task_rec["skipped_symbols"] = skipped_count
        task_rec["symbols_per_minute"] = symbols_per_minute
        task_rec["failed_items"] = failed_items
        task_rec["elapsed_seconds"] = elapsed_seconds
        task_rec["eta_seconds"] = eta_seconds
        task_rec["current_symbol"] = current_symbol
        return task_rec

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
    ) -> None:
        """Core dual-track execution worker with checkpointing and pause/resume guards."""
        task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
        if not task_rec:
            logger.error("Cannot run task %s: not found in SQLite", task_id)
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
                    existing_df = await self.storage.read_bars(
                        symbol=idx_sym,
                        timeframe=timeframe,
                        start=datetime(2010, 1, 1, tzinfo=UTC),
                        end=end + timedelta(days=1),
                    )
                    if not existing_df.is_empty():
                        raw_closes = existing_df.tail(5)["close"].to_list()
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
                        await self.storage.sqlite.update_acquisition_task_item(
                            task_id=task_id,
                            symbol=sym,
                            status="SUCCESS",
                            row_count=int(info.get("row_count", 1)),
                            provider_used=info.get("provider_used"),
                            source_interface=info.get("source_interface"),
                            latency_ms=info.get("latency_ms"),
                        )
                        fast_lane_handled.add(sym)
                        completed_count += 1
                        if progress_callback:
                            progress_callback(
                                completed_count + skipped_count, total_count, sym, "SUCCESS"
                            )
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
                    await self.storage.sqlite.update_acquisition_task_item(
                        task_id=task_id,
                        symbol=sym,
                        status="SKIPPED",
                        row_count=0,
                        error_message="Already covered up to target end date",
                        increment_attempts=False,
                    )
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

                    await self.storage.sqlite.update_acquisition_task_item(
                        task_id=task_id,
                        symbol=sym,
                        status="SUCCESS",
                        row_count=len(bars),
                        provider_used=archive.provider_name,
                        source_interface=archive.source_interface,
                        latency_ms=lat,
                    )
                    completed_count += 1
                    if progress_callback:
                        progress_callback(
                            completed_count + skipped_count, total_count, sym, "SUCCESS"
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
                    await self.storage.sqlite.update_acquisition_task_item(
                        task_id=task_id,
                        symbol=sym,
                        status="FAILED",
                        latency_ms=lat,
                        error_message=err_text[:300],
                    )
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
            await self.storage.sqlite.update_acquisition_task_status(
                task_id, "FAILED", error_message=err_msg
            )
            return
        finally:
            if use_deferred_hdd or fast_lane_handled:
                with contextlib.suppress(Exception):
                    await self.storage.flush_writes()
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

        # Final task status resolution (strict: completed==0 & failed>0 MUST be FAILED)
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

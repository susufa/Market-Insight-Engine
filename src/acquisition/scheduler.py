"""
src/acquisition/scheduler.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Calendar-aware scheduled update & maintenance orchestrator incorporating:
- Directive 7: Post-market publication buffer enforcement
- v0.9.3 Lifespan-managed background loop, startup catch-up, graceful drain,
  streaming compaction, intraday LRU pruning, retention GC + SQLite incremental_vacuum
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from acquisition.task_manager import AcquisitionTaskManager
from config import get_settings
from core.entities import Market, Timeframe
from core.market_profile import get_market_profile
from quality.calendar import TradingCalendar
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import infer_market_from_symbol
from storage.read_cache import CACHE_PREFIX_OVERVIEW, CACHE_PREFIX_STORAGE

logger = logging.getLogger("AcquisitionScheduler")


def _parse_cron_field(field: str, min_val: int, max_val: int) -> set[int]:
    """Parse a single 5-field cron token (`*`, `n`, `a-b`, `*/s`, `a,b`)."""
    out: set[int] = set()
    for part in str(field).strip().split(","):
        tok = part.strip()
        if not tok:
            raise ValueError(f"Empty cron token in '{field}'")
        step = 1
        if "/" in tok:
            tok, step_s = tok.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"Invalid cron step '{step_s}'")
        if tok == "*":
            lo, hi = min_val, max_val
        elif "-" in tok:
            lo_s, hi_s = tok.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
        else:
            val = int(tok)
            lo = hi = val
        if lo < min_val or hi > max_val or lo > hi:
            raise ValueError(f"Cron token '{part}' out of range [{min_val}, {max_val}]")
        out.update(range(lo, hi + 1, step))
    if not out:
        raise ValueError(f"No values resolved for cron field '{field}'")
    return out


def next_cron_run_after(
    cron_expr: str,
    after_utc: datetime,
    tz_name: str = "UTC",
) -> datetime | None:
    """Compute the next UTC trigger strictly after `after_utc` for a 5-field cron expression."""
    parts = str(cron_expr or "").strip().split()
    if len(parts) != 5:
        return None
    try:
        mins = _parse_cron_field(parts[0], 0, 59)
        hours = _parse_cron_field(parts[1], 0, 23)
        doms = _parse_cron_field(parts[2], 1, 31)
        mons = _parse_cron_field(parts[3], 1, 12)
        dows_raw = _parse_cron_field(parts[4], 0, 7)
        # Convert cron DOW (0/7=Sun, 1=Mon..6=Sat) -> Python weekday (0=Mon..6=Sun).
        dows = {(6 if d in (0, 7) else d - 1) for d in dows_raw}
        tz = ZoneInfo(tz_name)
    except Exception:
        return None

    ref = after_utc.replace(tzinfo=UTC) if after_utc.tzinfo is None else after_utc.astimezone(UTC)
    cand = ref.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    deadline = cand + timedelta(days=370)
    while cand <= deadline:
        if cand.month not in mons:
            # Advance to 1st of next month
            nxt_yr = cand.year + (1 if cand.month == 12 else 0)
            nxt_mon = 1 if cand.month == 12 else cand.month + 1
            cand = cand.replace(year=nxt_yr, month=nxt_mon, day=1, hour=0, minute=0)
            continue
        if cand.day not in doms or cand.weekday() not in dows:
            cand = (cand + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cand.hour not in hours:
            cand = (cand + timedelta(hours=1)).replace(minute=0)
            continue
        if cand.minute not in mins:
            cand += timedelta(minutes=1)
            continue
        return cand.astimezone(UTC)
    return None


class AcquisitionScheduler:
    """
    Automated synchronization and storage maintenance scheduler respecting trading
    calendars, official exchange publication buffers, and SQLite V12 job state.
    """

    _STORAGE_MAINTENANCE_JOBS: frozenset[str] = frozenset(
        {"auto_compaction", "retention_gc", "intraday_prune"}
    )
    _MARKET_TO_REGION: dict[Market, str] = {
        Market.CN_A: "CN",
        Market.INDEX: "CN",
        Market.CN_HK: "HK",
        Market.US: "US",
        Market.TW: "TW",
        Market.JP: "JP",
        Market.KR: "KR",
    }
    DEFAULT_BUFFER_MINUTES = 45

    def __init__(
        self,
        task_manager: AcquisitionTaskManager | None = None,
        market: Market = Market.CN_A,
        market_close_buffer_minutes: int = DEFAULT_BUFFER_MINUTES,
        *,
        storage: CompositeStorageEngine | None = None,
        storage_provider: Callable[[], Awaitable[CompositeStorageEngine]] | None = None,
        task_manager_provider: Callable[[], Awaitable[AcquisitionTaskManager]] | None = None,
        poll_interval_seconds: float = 30.0,
    ) -> None:
        self.task_manager = task_manager
        self.market = market
        self.buffer_minutes = max(0, market_close_buffer_minutes)
        self._storage = storage or (task_manager.storage if task_manager is not None else None)
        self._storage_provider = storage_provider
        self._task_manager_provider = task_manager_provider
        self._poll_interval = max(1.0, float(poll_interval_seconds))
        self._running = False
        self._stop_event = asyncio.Event()
        self._loop_task: asyncio.Task[Any] | None = None
        self._storage_maintenance_lock = asyncio.Lock()
        self._job_locks: dict[str, asyncio.Lock] = {}

    def _get_job_lock(self, job_id: str) -> asyncio.Lock:
        """Isolate locks per job; only storage maintenance jobs share one lock."""
        if job_id in self._STORAGE_MAINTENANCE_JOBS:
            return self._storage_maintenance_lock
        lock = self._job_locks.get(job_id)
        if lock is None:
            lock = asyncio.Lock()
            self._job_locks[job_id] = lock
        return lock

    async def _resolve_storage(self) -> CompositeStorageEngine:
        if self._storage is not None:
            return self._storage
        if self._storage_provider is not None:
            self._storage = await self._storage_provider()
            return self._storage
        if self.task_manager is not None:
            storage_obj: CompositeStorageEngine = self.task_manager.storage
            self._storage = storage_obj
            return storage_obj
        raise RuntimeError("AcquisitionScheduler has no storage configured.")

    async def _resolve_task_manager(self) -> AcquisitionTaskManager | None:
        if self.task_manager is not None:
            return self.task_manager
        if self._task_manager_provider is not None:
            self.task_manager = await self._task_manager_provider()
            return self.task_manager
        return None

    def _get_market_profile(self, market: Market | None = None) -> Any:
        eff = market or self.market
        region = self._MARKET_TO_REGION.get(eff, "CN")
        return get_market_profile(region)

    def _compute_next_run_iso(self, job: dict[str, Any], now_utc: datetime) -> str:
        cron_raw = str(job.get("cron_expr") or "").strip()
        if cron_raw:
            tz_name = (
                self._get_market_profile().timezone
                if str(job.get("job_id")) == "daily_market_sync"
                else "UTC"
            )
            nxt_cron = next_cron_run_after(cron_raw, now_utc, tz_name=tz_name)
            if nxt_cron is not None:
                return nxt_cron.strftime("%Y-%m-%dT%H:%M:%SZ")
        interval_s = max(60, int(job.get("interval_seconds") or 3600))
        return (now_utc + timedelta(seconds=interval_s)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def get_market_close_time(self, reference_dt_utc: datetime | None = None) -> time:
        """Return official exchange closing time converted to CST (DST-aware via ZoneInfo)."""
        profile = self._get_market_profile()
        ref = reference_dt_utc or datetime.now(UTC)
        ref = ref.replace(tzinfo=UTC) if ref.tzinfo is None else ref.astimezone(UTC)
        ex_tz = profile.zoneinfo()
        ex_date = ref.astimezone(ex_tz).date()
        local_close_dt = datetime.combine(
            ex_date, time(profile.close_hour, profile.close_minute), tzinfo=ex_tz
        )
        return local_close_dt.astimezone(ZoneInfo("Asia/Shanghai")).timetz().replace(tzinfo=None)

    def evaluate_sync_window(
        self,
        current_dt_utc: datetime | None = None,
        *,
        market: Market | None = None,
        symbol: str | None = None,
    ) -> tuple[bool, str]:
        """
        Evaluate whether current moment is eligible for post-close daily ingestion.
        Uses exchange IANA timezone (`ZoneInfo`), half-day early-close rules, and
        market-specific trading calendars (B02/ACQ-08).
        """
        now_utc = current_dt_utc or datetime.now(UTC)
        now_utc = now_utc.replace(tzinfo=UTC) if now_utc.tzinfo is None else now_utc.astimezone(UTC)

        eff_market = market or self.market
        if eff_market == Market.INDEX and symbol:
            eff_market = TradingCalendar.infer_market_for_index(symbol)
        profile = self._get_market_profile(eff_market)
        ex_tz = profile.zoneinfo()
        now_exchange = now_utc.astimezone(ex_tz)
        today_date = now_exchange.date()

        if not TradingCalendar.is_coverage_known(today_date, eff_market):
            return (
                False,
                f"Calendar coverage unknown for {eff_market.value} on {today_date}; "
                "update holiday overrides before scheduling.",
            )

        is_trading = TradingCalendar.is_trading_day(today_date, eff_market, symbol=symbol)
        if not is_trading:
            return False, f"Date {today_date} is not a trading day for {eff_market.value}."

        close_h, close_m = profile.close_hour, profile.close_minute
        if TradingCalendar.is_half_day(today_date, eff_market, symbol=symbol):
            # Standard early close: US 13:00 ET, HK 12:00 HKT.
            if eff_market == Market.US:
                close_h, close_m = 13, 0
            elif eff_market == Market.CN_HK:
                close_h, close_m = 12, 0

        market_close_dt = datetime.combine(
            today_date,
            time(close_h, close_m),
            tzinfo=ex_tz,
        )
        earliest_trigger_dt = market_close_dt + timedelta(minutes=self.buffer_minutes)

        if now_exchange < earliest_trigger_dt:
            threshold_str = (
                earliest_trigger_dt.strftime("%H:%M")
                if earliest_trigger_dt.date() == today_date
                else earliest_trigger_dt.strftime("%Y-%m-%d %H:%M")
            )
            return (
                False,
                f"Market publication buffer active: current {profile.timezone} time "
                f"{now_exchange.strftime('%H:%M')} is earlier than settlement threshold "
                f"{threshold_str} (buffer={self.buffer_minutes}m).",
            )

        return True, "Eligible for daily settlement sync."

    async def trigger_daily_update(
        self,
        symbols: list[str],
        force_ignore_calendar: bool = False,
    ) -> str | None:
        """Trigger scheduled daily bar sync for the given universe."""
        if not force_ignore_calendar:
            eligible, reason = self.evaluate_sync_window()
            if not eligible:
                logger.info("Daily sync skipped: %s", reason)
                return None

        tm = await self._resolve_task_manager()
        if tm is None:
            return None

        now_utc = datetime.now(UTC)
        start_date = now_utc - timedelta(days=30)

        task_id = await tm.create_task(
            symbols=symbols,
            timeframe=Timeframe.D1,
            start_date=start_date,
            end_date=now_utc,
            params={
                "trigger": "scheduled_daily_sync",
                "buffer_minutes": self.buffer_minutes,
            },
        )

        tm.start_background_task(task_id)
        logger.info("Scheduled daily sync task %s initiated for %d symbols", task_id, len(symbols))
        return str(task_id)

    async def startup_catchup(self, *, skip_interrupted_recovery: bool = False) -> dict[str, Any]:
        """Run startup catch-up: disk reconciliation, interrupted-task mark, next_run init."""
        storage = await self._resolve_storage()
        reconcile = await storage.sqlite.reconcile_with_disk(storage.parquet)
        interrupted: dict[str, int] = (
            {} if skip_interrupted_recovery else await storage.sqlite.mark_interrupted_tasks()
        )
        schedules = await storage.sqlite.list_maintenance_schedules()
        now_utc = datetime.now(UTC)
        for job in schedules:
            if job.get("enabled") and not job.get("next_run_at"):
                nxt = self._compute_next_run_iso(job, now_utc)
                await storage.sqlite.update_maintenance_schedule(
                    str(job["job_id"]), next_run_at=nxt
                )
        summary = {
            "reconciled": reconcile,
            "interrupted": interrupted,
            "schedules": len(schedules),
        }
        logger.info("Scheduler startup catch-up completed: %s", summary)
        return summary

    @staticmethod
    def _safe_unlink_within(path_str: str, allowed_root: Path) -> bool:
        try:
            root_res = allowed_root.resolve()
            cand = Path(path_str).resolve()
            if not cand.is_relative_to(root_res) or not cand.is_file():
                return False
            cand.unlink(missing_ok=True)
            return True
        except Exception:
            return False

    async def _execute_job_impl(self, job_id: str, *, manual: bool = False) -> dict[str, Any]:
        storage = await self._resolve_storage()
        settings = get_settings()

        if job_id == "auto_compaction":
            needs = manual or await storage._run_io(storage.parquet.should_auto_compact)
            if not needs:
                return {"status": "SKIPPED", "reason": "hot_tier_below_threshold"}
            rep = await storage.compact_storage(force=manual)
            return {
                "status": "CANCELLED" if rep.cancelled else "SUCCESS",
                "compacted_hot_files": rep.compacted_hot_files,
                "migrated_legacy_files": rep.migrated_legacy_files,
                "cold_buckets_written": rep.cold_buckets_written,
                "rows_compacted": rep.rows_compacted,
                "duration_ms": rep.duration_ms,
            }

        if job_id == "intraday_prune":
            prune_rep = await storage.prune_expired_intraday(dry_run=False)
            return {
                "status": "SUCCESS",
                "deleted_files": prune_rep["deleted_files"],
                "trimmed_files": prune_rep["trimmed_files"],
                "reclaimed_bytes": prune_rep["reclaimed_bytes"],
                "remaining_files": prune_rep["remaining_files"],
            }

        if job_id == "retention_gc":
            gc_res = await storage.sqlite.purge_expired_retention(
                raw_retention_days=settings.storage_hot_retention_days,
                news_retention_days=settings.news_retention_days,
                briefs_retention_days=60,
                models_retention_days=30,
            )
            raw_files_removed = 0
            for rp in gc_res.get("raw_payload_paths", []):
                if self._safe_unlink_within(str(rp), storage.raw_dir):
                    raw_files_removed += 1
            model_files_removed = 0
            for mp in gc_res.get("obsolete_model_paths", []):
                if self._safe_unlink_within(str(mp), settings.models_dir):
                    model_files_removed += 1
            await storage.sqlite.run_incremental_vacuum(0)
            storage.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
            storage.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
            return {
                "status": "SUCCESS",
                "raw_audit_deleted": gc_res["raw_audit_deleted"],
                "raw_files_removed": raw_files_removed,
                "news_deleted": gc_res["news_deleted"],
                "briefs_deleted": gc_res["briefs_deleted"],
                "obsolete_models_deleted": gc_res["obsolete_models_deleted"],
                "model_files_removed": model_files_removed,
            }

        if job_id == "daily_market_sync":
            wl_items = await storage.sqlite.list_watchlist()
            wl_symbols = [str(it["symbol"]).strip().upper() for it in wl_items if it.get("symbol")]
            if not wl_symbols:
                return {"status": "SKIPPED", "reason": "watchlist_empty"}

            now_utc = datetime.now(UTC)
            sched_rec = await storage.sqlite.get_maintenance_schedule(job_id) or {}
            prev_summary = sched_rec.get("last_summary") or {}
            market_last_success: dict[str, str] = dict(
                prev_summary.get("market_last_success") or {}
            )

            # Group watchlist symbols by actual exchange market calendar (B02/DQ-01).
            by_market: dict[Market, list[str]] = {}
            for sym in wl_symbols:
                mkt = infer_market_from_symbol(sym)
                if mkt == Market.INDEX:
                    mkt = TradingCalendar.infer_market_for_index(sym)
                by_market.setdefault(mkt, []).append(sym)

            dispatched_symbols: list[str] = []
            skipped_markets: dict[str, str] = {}
            coverage_warnings: list[str] = []
            next_market_success = dict(market_last_success)

            for mkt, m_syms in sorted(by_market.items(), key=lambda kv: kv[0].value):
                prof = self._get_market_profile(mkt)
                ex_today = now_utc.astimezone(prof.zoneinfo()).date()
                if not TradingCalendar.is_coverage_known(ex_today, mkt):
                    coverage_warnings.append(f"{mkt.value}:{ex_today}")
                if not manual:
                    eligible, reason = self.evaluate_sync_window(now_utc, market=mkt)
                    if not eligible:
                        skipped_markets[mkt.value] = reason
                        continue
                    # Dedup against already-dispatched trading day for this market.
                    today_str = ex_today.isoformat()
                    if market_last_success.get(mkt.value) == today_str:
                        skipped_markets[mkt.value] = f"already_synced_{today_str}"
                        continue
                dispatched_symbols.extend(m_syms)
                next_market_success[mkt.value] = ex_today.isoformat()

            if not dispatched_symbols:
                return {
                    "status": "SKIPPED",
                    "reason": "no_market_eligible",
                    "skipped_markets": skipped_markets,
                    "market_last_success": next_market_success,
                    "coverage_warnings": coverage_warnings,
                }

            task_id = await self.trigger_daily_update(
                dispatched_symbols, force_ignore_calendar=True
            )
            if not task_id:
                return {
                    "status": "SKIPPED",
                    "reason": "no_task_launched",
                    "skipped_markets": skipped_markets,
                    "market_last_success": market_last_success,
                    "coverage_warnings": coverage_warnings,
                }
            return {
                "status": "DISPATCHED",
                "dispatch_status": "DISPATCHED",
                "task_id": task_id,
                "symbols": len(dispatched_symbols),
                "skipped_markets": skipped_markets,
                "market_last_success": next_market_success,
                "coverage_warnings": coverage_warnings,
            }

        if job_id == "news_semantic_index_sync":
            from news.semantic_search import get_news_semantic_index_manager  # noqa: PLC0415

            mgr = get_news_semantic_index_manager(storage.sqlite.db_path)
            snap = await mgr.ensure_index(storage.sqlite, force=manual)
            return {
                "status": "SUCCESS",
                "backend": snap.backend_name,
                "indexed_count": len(snap.docs),
                "dimensions": snap.dimensions,
                "vocab_size": snap.vocab_size,
            }

        if job_id == "alert_rule_evaluator":
            from alerts.engine import get_alert_engine  # noqa: PLC0415

            emitted = await get_alert_engine(storage).evaluate_for_symbols(None)
            return {
                "status": "SUCCESS",
                "triggered_count": len(emitted),
            }

        if job_id == "fundamentals_sync":
            from acquisition.fundamentals import refresh_symbol_fundamentals  # noqa: PLC0415

            wl_items = await storage.sqlite.list_watchlist()
            symbols = [str(it["symbol"]) for it in wl_items if it.get("symbol")][:30]
            sem = asyncio.Semaphore(4)

            async def _refresh_one(sym: str) -> bool:
                async with sem:
                    try:
                        await refresh_symbol_fundamentals(storage, sym)
                        return True
                    except Exception as exc:
                        logger.warning(
                            "Fundamentals sync failed for %s: %s", sym, exc, exc_info=True
                        )
                        return False

            results = await asyncio.gather(*(_refresh_one(s) for s in symbols))
            refreshed = sum(1 for ok in results if ok)
            return {
                "status": "SUCCESS",
                "symbols_checked": refreshed,
            }

        if job_id == "macro_calendar_sync":
            from news.macro_calendar import refresh_macro_calendar  # noqa: PLC0415

            res = await refresh_macro_calendar(storage.sqlite)
            return {
                "status": "SUCCESS",
                "upserted_count": int(res.get("upserted_count", 0)),
            }

        raise KeyError(f"Unknown maintenance job '{job_id}'")

    async def run_job_now(self, job_id: str, *, manual: bool = True) -> dict[str, Any]:
        """Run a scheduled job immediately and persist status/summary into SQLite."""
        async with self._get_job_lock(job_id):
            storage = await self._resolve_storage()
            existing = await storage.sqlite.get_maintenance_schedule(job_id)
            if existing is None:
                raise KeyError(f"Maintenance job '{job_id}' not found.")

            now_utc = datetime.now(UTC)
            now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            nxt_iso = self._compute_next_run_iso(existing, now_utc)

            await storage.sqlite.update_maintenance_schedule(
                job_id, last_status="RUNNING"
            )
            try:
                result = await self._execute_job_impl(job_id, manual=manual)
                final_status = str(result.get("status", "SUCCESS")).upper()
                updated = await storage.sqlite.update_maintenance_schedule(
                    job_id,
                    last_run_at=now_iso,
                    next_run_at=nxt_iso,
                    last_status=final_status,
                    last_summary=result,
                )
                return {"schedule": updated, "result": result}
            except Exception as exc:
                err_summary = {"status": "FAILED", "error": str(exc)[:300]}
                updated = await storage.sqlite.update_maintenance_schedule(
                    job_id,
                    last_run_at=now_iso,
                    next_run_at=nxt_iso,
                    last_status="FAILED",
                    last_summary=err_summary,
                )
                return {"schedule": updated, "result": err_summary}

    async def run_due_jobs(self) -> list[str]:
        """Execute any enabled maintenance jobs whose `next_run_at` has elapsed."""
        storage = await self._resolve_storage()
        now_utc = datetime.now(UTC)
        schedules = await storage.sqlite.list_maintenance_schedules()
        due_ids: list[str] = []
        for job in schedules:
            if self._stop_event.is_set():
                break
            if not job.get("enabled"):
                continue
            nxt_raw = job.get("next_run_at")
            if nxt_raw:
                try:
                    nxt_dt = datetime.fromisoformat(str(nxt_raw).replace("Z", "+00:00"))
                    if nxt_dt.tzinfo is None:
                        nxt_dt = nxt_dt.replace(tzinfo=UTC)
                    if nxt_dt > now_utc:
                        continue
                except ValueError:
                    pass
            due_ids.append(str(job["job_id"]))
        if not due_ids:
            return []
        # Run non-storage jobs concurrently while storage maintenance jobs share one lock.
        await asyncio.gather(*(self.run_job_now(jid, manual=False) for jid in due_ids))
        return due_ids

    async def _scheduler_loop(self) -> None:
        logger.info(
            "Background maintenance scheduler loop started (poll=%.1fs)",
            self._poll_interval,
        )
        try:
            while not self._stop_event.is_set():
                try:
                    await self.run_due_jobs()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Scheduler loop tick failed cleanly: %s", exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval)
                except TimeoutError:
                    continue
        except asyncio.CancelledError:
            pass
        finally:
            self._running = False
            logger.info("Background maintenance scheduler loop stopped.")

    def start(self) -> None:
        """Start the background maintenance scheduler loop idempotently."""
        if self._running and self._loop_task is not None and not self._loop_task.done():
            return
        self._stop_event.clear()
        self._running = True
        self._loop_task = asyncio.create_task(self._scheduler_loop())

    async def stop(self, *, timeout_seconds: float = 5.0) -> None:
        """Request stop and gracefully drain any in-flight maintenance loop."""
        self._stop_event.set()
        self._running = False
        if self._loop_task is not None and not self._loop_task.done():
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(self._loop_task, timeout=max(0.2, timeout_seconds))
        self._loop_task = None


_scheduler_singleton: AcquisitionScheduler | None = None


def get_scheduler(
    *,
    storage_provider: Callable[[], Awaitable[CompositeStorageEngine]] | None = None,
    task_manager_provider: Callable[[], Awaitable[AcquisitionTaskManager]] | None = None,
) -> AcquisitionScheduler:
    """Return process-wide singleton AcquisitionScheduler instance."""
    global _scheduler_singleton
    if _scheduler_singleton is None:
        _scheduler_singleton = AcquisitionScheduler(
            storage_provider=storage_provider,
            task_manager_provider=task_manager_provider,
        )
    else:
        if storage_provider is not None and _scheduler_singleton._storage_provider is None:
            _scheduler_singleton._storage_provider = storage_provider
        if (
            task_manager_provider is not None
            and _scheduler_singleton._task_manager_provider is None
        ):
            _scheduler_singleton._task_manager_provider = task_manager_provider
    return _scheduler_singleton


async def stop_scheduler() -> None:
    """Stop and clear the process-wide AcquisitionScheduler singleton on shutdown."""
    global _scheduler_singleton
    if _scheduler_singleton is not None:
        await _scheduler_singleton.stop()
        _scheduler_singleton = None

"""
storage/composite_engine.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
Concrete implementation of BaseStorageEngine & MarketDatasetReader unifying
Hot/Cold tiered Parquet, DuckDB, sequential write-queue batching, and
HDD-tuned SQLite WAL metadata with atomic commits and crash recovery.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

import polars as pl

from analysis.adjustment import compute_adjusted_bars
from config import detect_storage_io_profile, get_settings
from core.entities import (
    AdjustmentEvent,
    AdjustType,
    DataOrigin,
    MarketBar,
    Security,
    Timeframe,
)
from core.exceptions import StorageError
from core.executors import resolve_io_worker_count
from core.interfaces.storage import BaseStorageEngine, MarketDatasetReader
from core.security import validate_symbol
from storage.composite_maintenance import CompositeMaintenanceMixin
from storage.duckdb_engine import DuckDBEngine
from storage.intraday_store import IntradayHotStore
from storage.parquet_manager import BAR_SCHEMA, ParquetStorageManager
from storage.read_cache import (
    CACHE_PREFIX_OVERVIEW,
    CACHE_PREFIX_STORAGE,
    EpochMaterializedCache,
    ShortTTLCache,
)
from storage.sqlite_meta import SQLiteMetadataManager
from storage.write_queue import SequentialWriteQueue

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


def _coerce_bound_datetime(value: date | datetime | str | None, *, is_end: bool) -> datetime | None:
    """Parse date / datetime / ISO string into a UTC-aware boundary datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, date):
        if is_end:
            return datetime(value.year, value.month, value.day, 23, 59, 59, 999999, tzinfo=UTC)
        return datetime(value.year, value.month, value.day, 0, 0, 0, tzinfo=UTC)
    raw = str(value).strip()
    if not raw:
        return None
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        parsed_date = date.fromisoformat(raw)
        return _coerce_bound_datetime(parsed_date, is_end=is_end)
    parsed_dt = datetime.fromisoformat(raw)
    return parsed_dt.replace(tzinfo=UTC) if parsed_dt.tzinfo is None else parsed_dt.astimezone(UTC)


class CompositeStorageEngine(CompositeMaintenanceMixin, BaseStorageEngine, MarketDatasetReader):
    """
    Local storage engine orchestrator combining:
    - ParquetStorageManager: Hot/Cold tiered Parquet + legacy compatibility.
    - SequentialWriteQueue: Bounded single-consumer sequential writer for HDD I/O.
    - DuckDBEngine: Sandboxed analytical OLAP SQL queries.
    - SQLiteMetadataManager: WAL-tuned ACID metadata, batch commits, and crash recovery.
    """

    def __init__(
        self,
        data_root: Path | None = None,
        meta_db_path: Path | None = None,
        *,
        io_profile: Literal["hdd", "ssd", "auto"] | None = None,
        io_executor: ThreadPoolExecutor | None = None,
    ) -> None:
        settings = get_settings()
        self.data_root = data_root or settings.data_root
        self.parquet_dir = self.data_root / "parquet"
        self.production_dir = self.data_root / "production"
        self.staging_dir = self.data_root / "staging"
        self.quarantine_dir = self.data_root / "quarantine"
        self.raw_dir = self.data_root / "raw"
        self.meta_db_path = meta_db_path or (self.data_root / "meta.db")

        self.configured_io_profile: Literal["hdd", "ssd", "auto"] = (
            io_profile if io_profile is not None else settings.storage_io_profile
        )
        self.effective_io_profile: Literal["hdd", "ssd"] = (
            detect_storage_io_profile(self.data_root)
            if self.configured_io_profile == "auto"
            else self.configured_io_profile
        )
        self.disk_quota_gb = settings.storage_disk_quota_gb
        self._owns_io_executor: bool = io_executor is None
        self._io_executor_workers: int = resolve_io_worker_count(
            settings, effective_io_profile=self.effective_io_profile
        )
        self._io_executor: ThreadPoolExecutor | None = io_executor
        self._write_epoch: int = 0
        self._epoch_lock = threading.Lock()
        self.epoch_cache = EpochMaterializedCache(
            maxsize=settings.cache_max_size,
            ttl_seconds=settings.cache_ttl_seconds,
        )
        self._quota_writes_since_check: int = 0
        self._quota_bytes_delta: int = 0
        self._quota_cached_bytes: int | None = None
        self._quota_last_check_mono: float = 0.0
        self._quota_refresh_running: bool = False

        self.parquet = ParquetStorageManager(
            production_dir=self.production_dir,
            staging_dir=self.staging_dir,
            quarantine_dir=self.quarantine_dir,
            parquet_dir=self.parquet_dir,
            hot_retention_days=settings.storage_hot_retention_days,
            intraday_retention_days=settings.storage_intraday_retention_days,
            intraday_on_demand_only=settings.storage_intraday_on_demand_only,
            cold_bucket_count=settings.storage_cold_bucket_count,
            compression=settings.storage_compaction_compression,
        )
        self.sqlite = SQLiteMetadataManager(
            db_path=self.meta_db_path,
            cache_mb=settings.storage_sqlite_cache_mb,
        )
        self.duckdb = DuckDBEngine(production_dir=self.production_dir)
        self.intraday_store = IntradayHotStore(
            intraday_dir=self.parquet.intraday_dir,
            retention_days=settings.storage_intraday_retention_days,
            retention_1m_days=settings.storage_intraday_1m_retention_days,
            max_symbols=settings.storage_intraday_max_symbols,
            max_total_mb=settings.storage_intraday_max_total_mb,
            on_demand_only=settings.storage_intraday_on_demand_only,
            compression=settings.storage_compaction_compression,
        )
        self._post_write_callbacks: list[Callable[[str, Timeframe], None]] = []
        self.write_queue = SequentialWriteQueue(
            parquet=self.parquet,
            sqlite=self.sqlite,
            intraday=self.intraday_store,
            max_size=settings.storage_write_queue_max_size,
            batch_commit_size=settings.storage_batch_commit_size,
            batch_flush_seconds=settings.storage_batch_flush_seconds,
            post_write_callback=self._notify_post_write,
        )
        self._initialised = False
        self._last_compacted_at: str | None = None
        self._compact_lock = asyncio.Lock()

    @property
    def read_cache(self) -> ShortTTLCache:
        """Return shared thread-safe short-TTL metadata read cache."""
        return self.sqlite.read_cache

    @property
    def write_epoch(self) -> int:
        """Monotonic counter incremented on every effective storage mutation."""
        return self._write_epoch

    def bump_write_epoch(self) -> int:
        with self._epoch_lock:
            self._write_epoch += 1
            return self._write_epoch

    def _ensure_io_executor(self) -> ThreadPoolExecutor:
        if self._io_executor is None:
            self._io_executor = ThreadPoolExecutor(
                max_workers=self._io_executor_workers,
                thread_name_prefix="mie-storage-io",
            )
            self._owns_io_executor = True
        return self._io_executor

    async def _run_io(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        loop = asyncio.get_running_loop()
        pool = self._ensure_io_executor()
        call = functools.partial(fn, *args, **kwargs) if (args or kwargs) else fn
        return await loop.run_in_executor(pool, call)

    def _notify_post_write(self, symbol: str, timeframe: Timeframe) -> None:
        self.bump_write_epoch()
        self.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        for cb in self._post_write_callbacks:
            try:
                cb(symbol, timeframe)
            except Exception as cb_err:
                logger.warning("Post-write callback error for %s: %s", symbol, cb_err)

    def register_post_write_callback(self, callback: Callable[[str, Timeframe], None]) -> None:
        """Register a callback to be notified when market bars are committed to storage."""
        self._post_write_callbacks.append(callback)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def initialise(self) -> None:
        """Create directory structure, initialize storage handles, and start write queue."""
        for d in [
            self.data_root,
            self.parquet_dir,
            self.parquet.hot_dir,
            self.parquet.cold_dir,
            self.production_dir,
            self.staging_dir,
            self.quarantine_dir,
            self.raw_dir,
        ]:
            d.mkdir(parents=True, exist_ok=True)

        await self.sqlite.connect()
        await self.sqlite.sync_securities_from_coverage()
        await self._run_io(self.duckdb.connect)
        await self._run_io(self.parquet.cleanup_temp_files)
        if self.effective_io_profile == "hdd":
            self.write_queue.start()
        self._initialised = True

    async def flush_writes(self) -> None:
        """Drain all queued sequential disk writes to Parquet and SQLite."""
        await self.write_queue.flush_async()

    async def close(self) -> None:
        """Drain write queue, cleanup staging temps, checkpoint WAL, and close handles."""
        try:
            await self.write_queue.shutdown_async()
        except Exception as exc:
            logger.warning("Write queue shutdown error during close: %s", exc)
        try:
            self.parquet.cleanup_temp_files()
        except Exception as exc:
            logger.warning("Cleanup of staging temp files during close failed: %s", exc)
        try:
            self.duckdb.close()
        finally:
            try:
                await self.sqlite.close()
            finally:
                if self._owns_io_executor and self._io_executor is not None:
                    self._io_executor.shutdown(wait=True, cancel_futures=False)
                    self._io_executor = None
                self.epoch_cache.clear()
                self._initialised = False

    # ------------------------------------------------------------------ #
    # Security metadata
    # ------------------------------------------------------------------ #

    async def upsert_securities(self, securities: list[Security]) -> int:
        return await self.sqlite.upsert_securities(securities)

    async def get_security(self, symbol: str) -> Security | None:
        return await self.sqlite.get_security(symbol)

    # ------------------------------------------------------------------ #
    # Market bar data (OHLCV)
    # ------------------------------------------------------------------ #

    async def write_bars(
        self,
        bars: list[MarketBar],
        *,
        overwrite_existing: bool = False,
        deferred: bool = False,
    ) -> int:
        """
        Atomically persist bars to Hot Tier Parquet and update SQLite coverage metadata.

        In `hdd` mode, routes all writes through the single sequential writer queue
        (immediate coalesce unless `deferred=True`, which buffers up to `batch_commit_size`).
        """
        if not bars:
            return 0

        symbol = validate_symbol(bars[0].symbol)
        timeframe = bars[0].timeframe

        for b in bars:
            if validate_symbol(b.symbol) != symbol or b.timeframe != timeframe:
                raise StorageError(
                    f"write_bars requires all bars in batch to share symbol and timeframe, "
                    f"got {b.symbol} vs {symbol} and {b.timeframe} vs {timeframe}"
                )

        if timeframe.is_intraday():
            written = await self.write_queue.enqueue_async(
                bars,
                overwrite_existing=overwrite_existing,
                immediate=True,
            )
            self._warn_if_quota_exceeded(approx_rows=written)
            return written

        if self.effective_io_profile == "hdd":
            written = await self.write_queue.enqueue_async(
                bars,
                overwrite_existing=overwrite_existing,
                immediate=not deferred,
            )
            self._warn_if_quota_exceeded(approx_rows=written)
            return written

        # Direct SSD path offloaded cleanly off event loop without post-write full rescan
        write_res = await self._run_io(
            self.parquet.write_bars_atomic_with_revision,
            bars=bars,
            timeframe=timeframe,
            overwrite_existing=overwrite_existing,
        )
        new_rows_count = write_res.new_rows_count
        file_hash = write_res.sha256_hash
        file_path = write_res.final_path

        existing_start, existing_end = await self.sqlite.get_coverage(symbol, timeframe)
        batch_start = min(b.ts for b in bars)
        batch_end = max(b.ts for b in bars)
        merged_start = (
            min(existing_start, batch_start) if existing_start is not None else batch_start
        )
        merged_end = max(existing_end, batch_end) if existing_end is not None else batch_end

        if overwrite_existing:
            total_rows = int(getattr(write_res, "total_rows", 0) or new_rows_count)
            if total_rows <= 0:
                prior = await self.sqlite.get_coverage_row_count(symbol, timeframe)
                total_rows = prior if prior > 0 else new_rows_count
        else:
            prior = await self.sqlite.get_coverage_row_count(symbol, timeframe)
            total_rows = prior + new_rows_count if prior > 0 else new_rows_count

        async with self.sqlite.batch_transaction():
            if not getattr(write_res, "no_op", False) and file_hash:
                await self.sqlite.update_coverage(
                    symbol=symbol,
                    timeframe=timeframe,
                    start_date=merged_start,
                    end_date=merged_end,
                    row_count=total_rows,
                    file_path=file_path,
                    file_hash=file_hash,
                    quality_status="PASS",
                )
            if write_res.revision is not None:
                await self.sqlite.insert_data_revision_record(write_res.revision)

        self._notify_post_write(symbol, timeframe)
        self._warn_if_quota_exceeded(approx_rows=new_rows_count)
        return int(new_rows_count)

    async def write_bars_batch(
        self,
        batches: list[list[MarketBar]],
        *,
        overwrite_existing: bool = False,
        deferred: bool = False,
    ) -> list[int | Exception]:
        """Persist multiple single-symbol bar batches with per-batch receipts (B01)."""
        if not batches:
            return []
        non_empty_indices: list[int] = []
        valid_batches: list[list[MarketBar]] = []
        results: list[int | Exception] = [0] * len(batches)
        for idx, bars in enumerate(batches):
            if not bars:
                continue
            try:
                symbol = validate_symbol(bars[0].symbol)
                timeframe = bars[0].timeframe
                for b in bars:
                    if validate_symbol(b.symbol) != symbol or b.timeframe != timeframe:
                        raise StorageError(
                            f"write_bars_batch requires uniform symbol/timeframe per item, "
                            f"got {b.symbol} vs {symbol} and {b.timeframe} vs {timeframe}"
                        )
                non_empty_indices.append(idx)
                valid_batches.append(bars)
            except Exception as exc:
                results[idx] = exc

        if not valid_batches:
            return results

        use_queue = self.effective_io_profile == "hdd" or any(
            b[0].timeframe.is_intraday() for b in valid_batches
        )
        if use_queue:
            outcomes = await self.write_queue.enqueue_batch_async(
                valid_batches,
                overwrite_existing=overwrite_existing,
                immediate=not deferred,
            )
            total_written = 0
            for idx, outcome in zip(non_empty_indices, outcomes, strict=True):
                results[idx] = outcome
                if isinstance(outcome, int):
                    total_written += outcome
            if total_written > 0:
                self._warn_if_quota_exceeded(approx_rows=total_written)
            return results

        for idx, bars in zip(non_empty_indices, valid_batches, strict=True):
            try:
                results[idx] = await self.write_bars(
                    bars,
                    overwrite_existing=overwrite_existing,
                    deferred=deferred,
                )
            except Exception as exc:
                results[idx] = exc
        return results

    def _warn_if_quota_exceeded(self, *, approx_rows: int = 0) -> None:
        """
        Check soft disk quota using incremental in-memory counters and throttled
        background stats reconciliation (zero synchronous per-write `rglob` walks).
        """
        try:
            self._quota_writes_since_check += 1
            self._quota_bytes_delta += max(0, int(approx_rows)) * 96
            quota_bytes = self.disk_quota_gb * (1024.0**3)
            if (
                self._quota_cached_bytes is not None
                and (self._quota_cached_bytes + self._quota_bytes_delta) > quota_bytes
            ):
                used_gb = (self._quota_cached_bytes + self._quota_bytes_delta) / (1024.0**3)
                logger.warning(
                    "Storage soft quota exceeded: %.3f GB used vs %.2f GB limit. "
                    "Consider running compaction or expanding MIE_STORAGE_DISK_QUOTA_GB.",
                    used_gb,
                    self.disk_quota_gb,
                )

            now_mono = time.monotonic()
            should_reconcile = (
                self._quota_cached_bytes is None and self._quota_writes_since_check >= 64
            ) or (
                self._quota_writes_since_check >= 256
                or self._quota_bytes_delta >= 64 * 1024 * 1024
                or (
                    (now_mono - self._quota_last_check_mono) >= 120.0
                    and self._quota_writes_since_check >= 16
                )
            )
            if not should_reconcile or self._quota_refresh_running:
                return

            self._quota_refresh_running = True
            self._quota_last_check_mono = now_mono
            self._quota_writes_since_check = 0
            self._quota_bytes_delta = 0

            async def _bg_reconcile() -> None:
                try:
                    stats = await self._run_io(
                        self.parquet.get_storage_stats, meta_db_path=self.meta_db_path
                    )
                    used_gb = float(stats["total_size_gb"])
                    self._quota_cached_bytes = int(used_gb * (1024.0**3))
                    if used_gb > self.disk_quota_gb:
                        logger.warning(
                            "Storage soft quota exceeded: %.3f GB used vs %.2f GB limit. "
                            "Consider running compaction or expanding MIE_STORAGE_DISK_QUOTA_GB.",
                            used_gb,
                            self.disk_quota_gb,
                        )
                except Exception as exc:
                    logger.warning("Background storage quota reconcile failed: %s", exc)
                finally:
                    self._quota_refresh_running = False

            try:
                loop = asyncio.get_running_loop()
                loop.create_task(_bg_reconcile())
            except RuntimeError:
                self._quota_refresh_running = False
        except Exception as exc:
            logger.debug("Quota reconcile scheduling skipped: %s", exc)

    async def read_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> pl.DataFrame:
        """Read raw bars off event loop merged across Cold + Hot + Legacy tiers."""
        clean_symbol = validate_symbol(symbol)
        if timeframe.is_intraday():
            return await self._run_io(
                self.intraday_store.read_bars,
                clean_symbol,
                timeframe,
                start,
                end,
            )
        return await self._run_io(
            self.parquet.read_bars,
            symbol=clean_symbol,
            timeframe=timeframe,
            start=start,
            end=end,
        )

    async def aread_tail(
        self,
        symbol: str,
        timeframe: Timeframe,
        n: int,
        *,
        columns: Sequence[str] | None = None,
        end: datetime | None = None,
    ) -> pl.DataFrame:
        """Async projected tail reader offloaded to bounded `io_executor`."""
        clean_symbol = validate_symbol(symbol)
        if timeframe.is_intraday():
            from datetime import timedelta

            start_dt = (end or datetime.now(UTC)) - timedelta(days=90)
            df = await self._run_io(
                self.intraday_store.read_bars,
                clean_symbol,
                timeframe,
                start_dt,
                end or datetime.now(UTC),
            )
            if columns and not df.is_empty():
                keep = [c for c in ("symbol", "ts", *columns) if c in df.columns]
                if keep:
                    df = df.select(list(dict.fromkeys(keep)))
            return df.tail(max(1, int(n)))
        return await self._run_io(
            self.parquet.read_tail,
            clean_symbol,
            timeframe,
            n,
            columns=columns,
            end=end,
        )

    async def aread_tail_batch(
        self,
        symbols: Sequence[str],
        timeframe: Timeframe,
        n: int,
        *,
        columns: Sequence[str] | None = None,
        end: datetime | None = None,
    ) -> dict[str, pl.DataFrame]:
        """Async batch projected tail reader offloaded to bounded `io_executor`."""
        return await self._run_io(
            self.parquet.read_tail_batch,
            symbols,
            timeframe,
            n,
            columns=columns,
            end=end,
        )

    async def aread_panel(
        self,
        symbols: Sequence[str],
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        fields: Sequence[str] | None = None,
        timeframe: str = "1d",
        adj_type: str = "none",
    ) -> pl.DataFrame:
        """Async non-blocking wrapper around `read_panel` via bounded `io_executor`."""
        return await self._run_io(
            self.read_panel,
            symbols,
            start_date=start_date,
            end_date=end_date,
            fields=fields,
            timeframe=timeframe,
            adj_type=adj_type,
        )

    # ------------------------------------------------------------------ #
    # 0.5.x Read-Only Panel Contract (MarketDatasetReader)
    # ------------------------------------------------------------------ #

    def read_panel(
        self,
        symbols: Sequence[str],
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        fields: Sequence[str] | None = None,
        timeframe: str = "1d",
        adj_type: str = "none",
    ) -> pl.DataFrame:
        """
        Read a multi-symbol panel sorted strictly by `(symbol, ts)` using Polars
        lazy scanning with bucket pruning and predicate pushdown.

        Guarantees zero future-data leakage: no bar or adjustment event after `end_date`
        is included.
        """
        clean_symbols = [validate_symbol(s) for s in symbols if str(s).strip()]
        if not clean_symbols:
            empty_df = pl.DataFrame(schema=BAR_SCHEMA)
            if fields:
                cols = [c for c in fields if c in empty_df.columns]
                return empty_df.select(cols) if cols else empty_df
            return empty_df

        tf = Timeframe(timeframe)
        adj = AdjustType(adj_type)
        start_dt = _coerce_bound_datetime(start_date, is_end=False)
        end_dt = _coerce_bound_datetime(end_date, is_end=True)

        # When raw bars requested, push field projection straight through Polars
        raw_fields = None if adj != AdjustType.NONE else fields
        df = self.parquet.read_panel_sync(
            symbols=clean_symbols,
            start_date=start_dt,
            end_date=end_dt,
            fields=raw_fields,
            timeframe=tf.value,
        )
        if df.is_empty() or adj == AdjustType.NONE:
            return df

        # Dynamic QFQ/HFQ adjustment strictly bounded by [start_dt, end_dt] (no future events)
        event_start = start_dt or datetime(1990, 1, 1, tzinfo=UTC)
        event_end = end_dt or datetime.now(UTC)
        adjusted_frames: list[pl.DataFrame] = []
        for sym in sorted(set(df["symbol"].to_list())):
            sym_df = df.filter(pl.col("symbol") == sym).sort("ts")
            events = self.sqlite.sync_get_adjustment_events(sym, event_start, event_end)
            if not events:
                adjusted_frames.append(sym_df.with_columns(pl.lit(adj.value).alias("adj_type")))
                continue
            def _parse_origin(raw_val: Any) -> DataOrigin:
                txt = str(raw_val or "unknown").strip()
                if txt.startswith("DataOrigin."):
                    txt = txt.split(".", 1)[1].lower()
                try:
                    return DataOrigin(txt)
                except ValueError:
                    return DataOrigin.UNKNOWN

            bars_list = [
                MarketBar(
                    symbol=r["symbol"],
                    timeframe=tf,
                    adj_type=AdjustType.NONE,
                    ts=r["ts"],
                    open=float(r["open"]),
                    high=float(r["high"]),
                    low=float(r["low"]),
                    close=float(r["close"]),
                    volume=float(r["volume"]),
                    amount=float(r["amount"]),
                    source_id=str(r.get("source_id") or "local"),
                    data_origin=_parse_origin(r.get("data_origin")),
                    source_interface=str(r.get("source_interface") or ""),
                    checksum=str(r.get("checksum") or ""),
                    fetched_at=r["fetched_at"],
                )
                for r in sym_df.to_dicts()
            ]
            adj_bars = compute_adjusted_bars(bars_list, events, adj)
            adj_rows = [
                {
                    "symbol": b.symbol,
                    "timeframe": b.timeframe.value,
                    "adj_type": b.adj_type.value,
                    "ts": b.ts,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                    "amount": b.amount,
                    "source_id": b.source_id,
                    "data_origin": str(b.data_origin.value),
                    "source_interface": b.source_interface,
                    "checksum": b.checksum,
                    "fetched_at": b.fetched_at,
                }
                for b in adj_bars
            ]
            adjusted_frames.append(pl.DataFrame(adj_rows, schema=BAR_SCHEMA))

        panel = pl.concat(adjusted_frames).sort(["symbol", "ts"])
        if fields:
            keep = [c for c in fields if c in panel.columns]
            if keep:
                panel = panel.select(keep)
        return panel

    # ------------------------------------------------------------------ #
    # Adjustment Events
    # ------------------------------------------------------------------ #

    async def write_adjustment_events(self, events: list[AdjustmentEvent]) -> int:
        count = await self.sqlite.upsert_adjustment_events(events)
        if count > 0:
            affected = {
                str(ev.symbol).upper().strip()
                for ev in events
                if getattr(ev, "symbol", None)
            }
            if affected:
                for sym in affected:
                    self._notify_post_write(sym, Timeframe.D1)
            else:
                self.bump_write_epoch()
        return count

    async def read_adjustment_events(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[AdjustmentEvent]:
        clean_symbol = validate_symbol(symbol)
        return await self.sqlite.get_adjustment_events(
            symbol=clean_symbol,
            start=start,
            end=end,
        )

    # ------------------------------------------------------------------ #
    # Analytical SQL Queries
    # ------------------------------------------------------------------ #

    async def query(self, sql: str, params: dict[str, Any] | None = None) -> pl.DataFrame:
        return await self.duckdb.query(sql, params)

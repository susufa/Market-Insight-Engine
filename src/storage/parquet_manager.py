"""
storage/parquet_manager.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Core HDD-friendly Hot/Cold tiered Parquet storage manager (`v0.10.2`):
- Split cleanly across `parquet_readers.py`, `parquet_compaction.py`,
  `parquet_integrity.py`, and `parquet_intraday.py`
- 256-slot fixed striped `_symbol_locks` (eliminates unbounded lock-dict growth, `P2-1`)
- `write_bars_hot_batch` coordinated under `_compaction_lock`
- `_scan_merged_bars_unlocked` uses `_collect_lazy_frames_chunked`
- Vectorized revision detection (`detect_revision_vectorized`)
- Full backward-compatible re-exports of all public symbols
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq

from config import get_settings
from core.entities import DataRevisionRecord, Market, MarketBar, Timeframe
from core.exceptions import AtomicWriteError, StorageCorruptionError
from core.market_profile import infer_listing_region, is_index_symbol
from core.security import resolve_safe_path, validate_symbol
from storage.parquet_compaction import CompactionReport, ParquetCompactionMixin, _hot_file_sort_key
from storage.parquet_integrity import (
    DiskQuotaExceededError,
    ParquetIntegrityMixin,
    calculate_file_checksums,
    detect_revision_vectorized,
)
from storage.parquet_intraday import ParquetIntradayMixin
from storage.parquet_readers import (
    ParquetReadersMixin,
    _collect_lazy_frames_chunked,
    _LegacyProductionAdapter,
)

logger = logging.getLogger(__name__)

_YEAR_DIR_RE = re.compile(r"^year=(\d{4})$")
_SYMBOL_LOCK_STRIPES = 256

BAR_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "timeframe": pl.String,
    "adj_type": pl.String,
    "ts": pl.Datetime(time_unit="us", time_zone="UTC"),
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "source_id": pl.String,
    "data_origin": pl.String,
    "source_interface": pl.String,
    "checksum": pl.String,
    "fetched_at": pl.Datetime(time_unit="us", time_zone="UTC"),
}

_REGION_TO_MARKET: dict[str, Market] = {
    "CN": Market.CN_A,
    "HK": Market.CN_HK,
    "US": Market.US,
    "TW": Market.TW,
    "JP": Market.JP,
    "KR": Market.KR,
}


def infer_market_from_symbol(symbol: str) -> Market:
    """Infer market enum from canonical symbol suffix & index registry."""
    if is_index_symbol(symbol):
        return Market.INDEX
    region = infer_listing_region(symbol)
    return _REGION_TO_MARKET.get(region, Market.CN_A)


def _bars_to_dataframe(bars: Sequence[MarketBar]) -> pl.DataFrame:
    """Convert canonical MarketBar entities into a Polars DataFrame matching BAR_SCHEMA."""
    incoming_dicts = []
    for b in bars:
        raw_origin = getattr(b, "data_origin", "unknown")
        origin_str = raw_origin.value if hasattr(raw_origin, "value") else str(raw_origin)
        incoming_dicts.append(
            {
                "symbol": validate_symbol(b.symbol),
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
                "data_origin": origin_str,
                "source_interface": str(getattr(b, "source_interface", "")),
                "checksum": str(getattr(b, "checksum", "")),
                "fetched_at": b.fetched_at,
            }
        )
    return pl.DataFrame(incoming_dicts, schema=BAR_SCHEMA)


@dataclass(frozen=True)
class WriteBarsResult:
    """Immutable result of an atomic Parquet bar write, including revision metadata."""

    new_rows_count: int
    sha256_hash: str
    final_path: Path
    revision: DataRevisionRecord | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    total_rows: int = 0
    no_op: bool = False


class ParquetStorageManager(
    ParquetReadersMixin,
    ParquetCompactionMixin,
    ParquetIntegrityMixin,
    ParquetIntradayMixin,
):
    """Manages Hot/Cold tiered Parquet storage with deterministic hash bucketing."""

    def __init__(
        self,
        production_dir: Path,
        staging_dir: Path,
        quarantine_dir: Path,
        *,
        parquet_dir: Path | None = None,
        hot_retention_days: int | None = None,
        intraday_retention_days: int | None = None,
        intraday_on_demand_only: bool | None = None,
        cold_bucket_count: int | None = None,
        compression: str | None = None,
        tiered_enabled: bool = True,
    ) -> None:
        settings = get_settings()
        self.production_dir = production_dir
        self.staging_dir = staging_dir
        self.quarantine_dir = quarantine_dir
        self.parquet_dir = parquet_dir or (self.production_dir.parent / "parquet")
        self.hot_dir = self.parquet_dir / "hot"
        self.cold_dir = self.parquet_dir / "cold"
        self.intraday_dir = self.parquet_dir / "intraday"
        self.hot_retention_days = max(
            1,
            int(
                hot_retention_days
                if hot_retention_days is not None
                else settings.storage_hot_retention_days
            ),
        )
        self.intraday_retention_days = max(
            1,
            int(
                intraday_retention_days
                if intraday_retention_days is not None
                else settings.storage_intraday_retention_days
            ),
        )
        self.intraday_on_demand_only = bool(
            intraday_on_demand_only
            if intraday_on_demand_only is not None
            else settings.storage_intraday_on_demand_only
        )
        raw_buckets = int(
            cold_bucket_count
            if cold_bucket_count is not None
            else settings.storage_cold_bucket_count
        )
        self.cold_bucket_count = max(16, min(128, raw_buckets))
        self.compression = str(
            compression if compression is not None else settings.storage_compaction_compression
        )
        self.tiered_enabled = tiered_enabled
        if not tiered_enabled:
            raise ValueError(
                "Legacy non-tiered Parquet write mode (tiered_enabled=False) has been removed. "
                "Use default tiered Hot/Cold storage; legacy files remain readable and migratable."
            )

        self._locks_guard = threading.Lock()
        # 256 fixed striped locks prevent unbounded memory growth (`P2-1`).
        self._symbol_lock_stripes: tuple[threading.Lock, ...] = tuple(
            threading.Lock() for _ in range(_SYMBOL_LOCK_STRIPES)
        )
        self._compaction_lock = threading.RLock()
        self._seq_counter = itertools.count(1)
        self._file_ts_bounds: dict[Path, tuple[datetime, datetime]] = {}
        self._file_symbols: dict[Path, frozenset[str]] = {}
        self._legacy_adapter = _LegacyProductionAdapter(self.production_dir)

    def _record_file_index(self, path: Path, df: pl.DataFrame) -> None:
        if df.is_empty():
            return
        min_ts = df["ts"].min()
        max_ts = df["ts"].max()
        syms = frozenset(str(s) for s in df["symbol"].unique().to_list())
        with self._locks_guard:
            if isinstance(min_ts, datetime) and isinstance(max_ts, datetime):
                self._file_ts_bounds[path] = (min_ts, max_ts)
            self._file_symbols[path] = syms

    def _drop_file_index(self, path: Path) -> None:
        with self._locks_guard:
            self._file_ts_bounds.pop(path, None)
            self._file_symbols.pop(path, None)

    def _file_may_match(
        self,
        path: Path,
        symbols: set[str] | frozenset[str],
        start: datetime | None,
        end: datetime | None,
    ) -> bool:
        with self._locks_guard:
            bounds = self._file_ts_bounds.get(path)
            indexed_syms = self._file_symbols.get(path)
        if indexed_syms is not None and indexed_syms.isdisjoint(symbols):
            return False
        if bounds is not None:
            f_min, f_max = bounds
            if start is not None and f_max < start:
                return False
            if end is not None and f_min > end:
                return False
        return True

    def _next_hot_filename(self, bar_day: str, suffix: str = "") -> str:
        ts_ms = int(time.time() * 1000)
        seq = next(self._seq_counter)
        clean_suffix = f"_{suffix}" if suffix else ""
        return f"daily_delta_{bar_day}_w{ts_ms:013d}_{seq:06d}{clean_suffix}.parquet"

    def _get_symbol_lock(self, symbol: str, timeframe: Timeframe) -> threading.Lock:
        """Return a fixed striped mutex for `(symbol, timeframe)` (bounded 256 slots)."""
        key = (symbol, timeframe.value)
        return self._symbol_lock_stripes[hash(key) & (_SYMBOL_LOCK_STRIPES - 1)]

    def bucket_for_symbol(self, symbol: str) -> int:
        """Compute deterministic Blake2b hash bucket index in [0, cold_bucket_count)."""
        clean_symbol = validate_symbol(symbol)
        digest = hashlib.blake2b(clean_symbol.encode("utf-8"), digest_size=4).digest()
        return int.from_bytes(digest, "big") % self.cold_bucket_count

    def get_production_path(self, symbol: str, timeframe: Timeframe) -> Path:
        """Resolve legacy single-symbol path: production/{market}/{timeframe}/{symbol}.parquet"""
        clean_symbol = validate_symbol(symbol)
        market = infer_market_from_symbol(clean_symbol)
        return self._legacy_adapter.path_for(clean_symbol, market, timeframe)

    def get_cold_bucket_path(
        self,
        market: Market,
        timeframe: Timeframe,
        year: int,
        bucket_id: int,
    ) -> Path:
        """Resolve cold bucket: parquet/cold/{market}/{timeframe}/year=YYYY/bucket=XX.parquet."""
        return resolve_safe_path(
            self.cold_dir,
            market.value,
            timeframe.value,
            f"year={year:04d}",
            f"bucket={bucket_id:02d}.parquet",
        )

    def _atomic_write_df(
        self,
        df: pl.DataFrame,
        target_path: Path,
        *,
        compression: str | None = None,
    ) -> str:
        """Write a Polars DataFrame atomically with fsync + metadata verification + os.replace."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        codec: Any = compression or self.compression or "zstd"
        total_rows = len(df)
        fd, raw_tmp = tempfile.mkstemp(
            prefix=f".{target_path.stem}_",
            suffix=".tmp",
            dir=str(target_path.parent),
        )
        os.close(fd)
        temp_file = resolve_safe_path(target_path.parent, Path(raw_tmp).name)
        try:
            df.write_parquet(temp_file, compression=codec)
            with open(temp_file, "r+b") as fh:
                fh.flush()
                os.fsync(fh.fileno())

            meta = pq.read_metadata(temp_file)
            if meta.num_rows != total_rows:
                raise AtomicWriteError(
                    str(temp_file),
                    f"Row count mismatch: expected {total_rows}, got {meta.num_rows}",
                )

            _crc32_hex, sha256_hex = calculate_file_checksums(temp_file)
            max_replace_retries = 5
            for attempt in range(max_replace_retries):
                try:
                    os.replace(temp_file, target_path)
                    break
                except OSError as os_err:
                    if attempt == max_replace_retries - 1:
                        raise AtomicWriteError(
                            str(target_path), f"os.replace failed after retries: {os_err}"
                        ) from os_err
                    time.sleep(0.05 * (attempt + 1))

            self._record_file_index(target_path, df)
            return sha256_hex
        finally:
            if temp_file.exists():
                with contextlib.suppress(Exception):
                    temp_file.unlink()

    def _collect_symbol_tier_files(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[tuple[int, Path]]:
        """Collect readable tier files for `symbol` ordered oldest-to-newest priority."""
        clean_symbol = validate_symbol(symbol)
        market = infer_market_from_symbol(clean_symbol)
        files: list[tuple[int, Path]] = []

        legacy_path = self._legacy_adapter.path_for(clean_symbol, market, timeframe)
        if legacy_path.is_file():
            files.append((0, legacy_path))

        bucket_id = self.bucket_for_symbol(clean_symbol)
        cold_tf_dir = self.cold_dir / market.value / timeframe.value
        if cold_tf_dir.is_dir():
            start_year = start.year if start is not None else None
            end_year = end.year if end is not None else None
            for year_dir in sorted(cold_tf_dir.iterdir()):
                if not year_dir.is_dir():
                    continue
                ym = _YEAR_DIR_RE.match(year_dir.name)
                if ym:
                    yr = int(ym.group(1))
                    if start_year is not None and yr < start_year:
                        continue
                    if end_year is not None and yr > end_year:
                        continue
                bucket_file = year_dir / f"bucket={bucket_id:02d}.parquet"
                if bucket_file.is_file():
                    files.append((1, bucket_file))

        hot_tf_dir = self.hot_dir / market.value / timeframe.value
        if hot_tf_dir.is_dir():
            sym_set = {clean_symbol}
            hot_files = sorted(
                (p for p in hot_tf_dir.glob("daily_delta_*.parquet") if p.is_file()),
                key=_hot_file_sort_key,
            )
            for idx, hp in enumerate(hot_files):
                if self._file_may_match(hp, sym_set, start, end):
                    files.append((2 + idx, hp))

        return files

    def count_hot_parquet_files(self) -> int:
        """Count active Hot-tier parquet files for lightweight telemetry."""
        if not self.hot_dir.is_dir():
            return 0
        try:
            return sum(1 for p in self.hot_dir.rglob("*.parquet") if p.is_file())
        except OSError:
            return 0

    def _scan_merged_bars_unlocked(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pl.DataFrame:
        """Lazy-scan legacy + cold + hot files in bounded chunks with deduplication."""
        from core.metrics import get_metrics_registry  # noqa: PLC0415

        t_scan = time.perf_counter()
        clean_symbol = validate_symbol(symbol)
        try:
            for attempt in range(2):
                tier_files = self._collect_symbol_tier_files(
                    clean_symbol, timeframe, start=start, end=end
                )
                if not tier_files:
                    return pl.DataFrame(schema=BAR_SCHEMA)

                lazy_frames: list[pl.LazyFrame] = []
                try:
                    for order, path in tier_files:
                        lf = pl.scan_parquet(path).filter(pl.col("symbol") == clean_symbol)
                        if start is not None:
                            lf = lf.filter(pl.col("ts") >= start)
                        if end is not None:
                            lf = lf.filter(pl.col("ts") <= end)
                        lf = lf.with_columns(pl.lit(order, dtype=pl.Int64).alias("__tier_order"))
                        lazy_frames.append(lf)

                    collected = _collect_lazy_frames_chunked(lazy_frames)
                    if collected.is_empty():
                        return pl.DataFrame(schema=BAR_SCHEMA)
                    merged = (
                        collected.sort(["ts", "__tier_order"])
                        .unique(subset=["ts"], keep="last")
                        .drop("__tier_order")
                        .sort("ts")
                    )
                    return merged if not merged.is_empty() else pl.DataFrame(schema=BAR_SCHEMA)
                except FileNotFoundError:
                    if attempt == 0:
                        continue
                    raise
                except Exception as exc:
                    logger.error("Failed to scan parquet files for %s: %s", clean_symbol, exc)
                    raise StorageCorruptionError(str(tier_files[-1][1])) from exc
            return pl.DataFrame(schema=BAR_SCHEMA)
        finally:
            get_metrics_registry().observe_latency(
                "storage.parquet_scan_ms", (time.perf_counter() - t_scan) * 1000.0
            )

    @staticmethod
    def _detect_revision(
        symbol: str,
        timeframe: Timeframe,
        existing_df: pl.DataFrame,
        incoming_df: pl.DataFrame,
    ) -> DataRevisionRecord | None:
        return detect_revision_vectorized(symbol, timeframe, existing_df, incoming_df)

    def write_bars_atomic_with_revision(
        self,
        bars: list[MarketBar],
        timeframe: Timeframe,
        *,
        overwrite_existing: bool = False,
    ) -> WriteBarsResult:
        """Atomically persist bars into the Hot Tier delta store (or legacy single file)."""
        if not bars:
            return WriteBarsResult(
                new_rows_count=0,
                sha256_hash="",
                final_path=Path(),
                revision=None,
                no_op=True,
            )

        symbol = validate_symbol(bars[0].symbol)
        incoming_df = _bars_to_dataframe(bars).unique(subset=["ts"], keep="last").sort("ts")

        market = infer_market_from_symbol(symbol)
        hot_dir = resolve_safe_path(self.hot_dir, market.value, timeframe.value)
        symbol_lock = self._get_symbol_lock(symbol, timeframe)

        with self._compaction_lock, symbol_lock:
            min_ts = incoming_df["ts"].min()
            max_ts = incoming_df["ts"].max()
            start_bound = min_ts if isinstance(min_ts, datetime) else None
            end_bound = max_ts if isinstance(max_ts, datetime) else None

            existing_overlap = self._scan_merged_bars_unlocked(
                symbol, timeframe, start=start_bound, end=end_bound
            )
            detected_revision = self._detect_revision(
                symbol, timeframe, existing_overlap, incoming_df
            )

            if overwrite_existing or existing_overlap.is_empty():
                rows_to_write = incoming_df
            else:
                existing_ts = set(existing_overlap["ts"].to_list())
                rows_to_write = incoming_df.filter(~pl.col("ts").is_in(list(existing_ts)))

            if rows_to_write.is_empty():
                files = self._collect_symbol_tier_files(symbol, timeframe)
                fallback_path = (
                    files[-1][1] if files else self.get_production_path(symbol, timeframe)
                )
                return WriteBarsResult(
                    new_rows_count=0,
                    sha256_hash="",
                    final_path=fallback_path,
                    revision=detected_revision,
                    start_date=start_bound,
                    end_date=end_bound,
                    total_rows=len(existing_overlap),
                    no_op=True,
                )

            bar_day = (
                end_bound.strftime("%Y%m%d")
                if isinstance(end_bound, datetime)
                else datetime.now(UTC).strftime("%Y%m%d")
            )
            safe_sym_tag = re.sub(r"[^A-Za-z0-9_.-]", "_", symbol)
            hot_path = resolve_safe_path(
                hot_dir, self._next_hot_filename(bar_day, suffix=safe_sym_tag)
            )
            sha256_hex = self._atomic_write_df(
                rows_to_write, hot_path, compression=self.compression
            )

            return WriteBarsResult(
                new_rows_count=len(rows_to_write),
                sha256_hash=sha256_hex,
                final_path=hot_path,
                revision=detected_revision,
                start_date=start_bound,
                end_date=end_bound,
                total_rows=len(rows_to_write),
            )

    def write_bars_hot_batch(
        self,
        symbol_batches: Sequence[list[MarketBar]],
        *,
        overwrite_existing: bool = False,
    ) -> dict[tuple[str, Timeframe], WriteBarsResult]:
        """Flush multiple symbols into consolidated Hot Tier files under `_compaction_lock`."""
        grouped_bars: dict[tuple[Market, Timeframe], list[MarketBar]] = {}
        for bars in symbol_batches:
            if not bars:
                continue
            sym = validate_symbol(bars[0].symbol)
            tf = bars[0].timeframe
            market = infer_market_from_symbol(sym)
            grouped_bars.setdefault((market, tf), []).extend(bars)

        results: dict[tuple[str, Timeframe], WriteBarsResult] = {}
        with self._compaction_lock:
            for (market, tf), group_bars in grouped_bars.items():
                full_df = _bars_to_dataframe(group_bars).unique(
                    subset=["symbol", "ts"], keep="last"
                )
                if full_df.is_empty():
                    continue

                symbols_in_group = sorted(set(full_df["symbol"].to_list()))
                revisions_by_sym: dict[str, DataRevisionRecord | None] = {}

                existing_files_present = (
                    (self.hot_dir / market.value / tf.value).is_dir()
                    or (self.cold_dir / market.value / tf.value).is_dir()
                    or (self.production_dir / market.value / tf.value).is_dir()
                )
                if existing_files_present:
                    min_ts = full_df["ts"].min()
                    max_ts = full_df["ts"].max()
                    existing_panel = self.read_panel_sync(
                        symbols=symbols_in_group,
                        start_date=min_ts if isinstance(min_ts, datetime) else None,
                        end_date=max_ts if isinstance(max_ts, datetime) else None,
                        timeframe=tf.value,
                    )
                else:
                    existing_panel = pl.DataFrame(schema=BAR_SCHEMA)

                filtered_parts: list[pl.DataFrame] = []
                per_sym_stats: dict[str, tuple[datetime | None, datetime | None, int]] = {}

                in_parts = {
                    str(k[0] if isinstance(k, tuple) else k): part.sort("ts")
                    for k, part in full_df.partition_by("symbol", as_dict=True).items()
                }
                ex_parts = (
                    {
                        str(k[0] if isinstance(k, tuple) else k): part
                        for k, part in existing_panel.partition_by("symbol", as_dict=True).items()
                    }
                    if not existing_panel.is_empty()
                    else {}
                )

                for sym in symbols_in_group:
                    sym_in = in_parts.get(sym)
                    if sym_in is None or sym_in.is_empty():
                        continue
                    sym_ex = ex_parts.get(sym)
                    if sym_ex is not None and not sym_ex.is_empty():
                        rev = self._detect_revision(sym, tf, sym_ex, sym_in)
                        revisions_by_sym[sym] = rev
                        if overwrite_existing:
                            to_write = sym_in
                        else:
                            ex_ts = set(sym_ex["ts"].to_list())
                            to_write = sym_in.filter(~pl.col("ts").is_in(list(ex_ts)))
                    else:
                        revisions_by_sym[sym] = None
                        to_write = sym_in

                    if not to_write.is_empty():
                        filtered_parts.append(to_write)
                    s_min = sym_in["ts"].min()
                    s_max = sym_in["ts"].max()
                    per_sym_stats[sym] = (
                        s_min if isinstance(s_min, datetime) else None,
                        s_max if isinstance(s_max, datetime) else None,
                        len(to_write),
                    )

                if not filtered_parts:
                    for sym in symbols_in_group:
                        s_min, s_max, _ = per_sym_stats[sym]
                        sym_files = self._collect_symbol_tier_files(sym, tf)
                        sym_fallback = (
                            sym_files[-1][1] if sym_files else self.get_production_path(sym, tf)
                        )
                        results[(sym, tf)] = WriteBarsResult(
                            new_rows_count=0,
                            sha256_hash="",
                            final_path=sym_fallback,
                            revision=revisions_by_sym.get(sym),
                            start_date=s_min,
                            end_date=s_max,
                            total_rows=0,
                            no_op=True,
                        )
                    continue

                write_df = pl.concat(filtered_parts).sort(["symbol", "ts"])
                max_day = write_df["ts"].max()
                bar_day = (
                    max_day.strftime("%Y%m%d")
                    if isinstance(max_day, datetime)
                    else datetime.now(UTC).strftime("%Y%m%d")
                )
                hot_dir = resolve_safe_path(self.hot_dir, market.value, tf.value)
                hot_path = resolve_safe_path(hot_dir, self._next_hot_filename(bar_day))
                sha256_hex = self._atomic_write_df(
                    write_df, hot_path, compression=self.compression
                )

                for sym in symbols_in_group:
                    s_min, s_max, written_cnt = per_sym_stats[sym]
                    results[(sym, tf)] = WriteBarsResult(
                        new_rows_count=written_cnt,
                        sha256_hash=sha256_hex,
                        final_path=hot_path,
                        revision=revisions_by_sym.get(sym),
                        start_date=s_min,
                        end_date=s_max,
                        total_rows=written_cnt,
                    )

        return results

    def write_bars_atomic(
        self,
        bars: list[MarketBar],
        timeframe: Timeframe,
        *,
        overwrite_existing: bool = False,
    ) -> tuple[int, str, Path]:
        """Atomically write or upsert bars into Parquet store."""
        result = self.write_bars_atomic_with_revision(
            bars=bars,
            timeframe=timeframe,
            overwrite_existing=overwrite_existing,
        )
        return result.new_rows_count, result.sha256_hash, result.final_path

    def read_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> pl.DataFrame:
        """Transparently merge Cold + Hot + Legacy Parquet rows in [start, end]."""
        clean_symbol = validate_symbol(symbol)
        with self._get_symbol_lock(clean_symbol, timeframe):
            return self._scan_merged_bars_unlocked(
                clean_symbol, timeframe, start=start, end=end
            )


__all__ = [
    "BAR_SCHEMA",
    "CompactionReport",
    "DiskQuotaExceededError",
    "ParquetStorageManager",
    "WriteBarsResult",
    "_bars_to_dataframe",
    "_collect_lazy_frames_chunked",
    "calculate_file_checksums",
    "detect_revision_vectorized",
    "infer_market_from_symbol",
]

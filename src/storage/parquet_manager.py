"""
storage/parquet_manager.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Handles HDD-friendly Hot/Cold tiered Parquet storage, atomic commits,
deterministic compaction, legacy single-symbol compatibility, and integrity checks.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import tempfile
import threading
import time
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq

from config import get_settings
from core.entities import (
    DataQualityReport,
    DataRevisionRecord,
    Market,
    MarketBar,
    Timeframe,
)
from core.exceptions import AtomicWriteError, StorageCorruptionError
from core.market_profile import infer_listing_region, is_index_symbol
from core.security import resolve_safe_path, validate_symbol

logger = logging.getLogger(__name__)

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

_HOT_FILE_SEQ_RE = re.compile(r"_w(\d+)_(\d+)")
_YEAR_DIR_RE = re.compile(r"^year=(\d{4})$")
_BUCKET_FILE_RE = re.compile(r"^bucket=(\d+)\.parquet$")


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


def calculate_file_checksums(path: Path) -> tuple[str, str]:
    """Calculate (crc32_hex, sha256_hex) for a given file."""
    crc = 0
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            crc = zlib.crc32(chunk, crc)
            sha256.update(chunk)
    return f"{crc & 0xFFFFFFFF:08x}", sha256.hexdigest()


def _hot_file_sort_key(path: Path) -> tuple[int, int, str]:
    """Sort hot delta files strictly by write epoch ms, monotonic sequence, then filename."""
    match = _HOT_FILE_SEQ_RE.search(path.name)
    if match:
        return (int(match.group(1)), int(match.group(2)), path.name)
    return (0, 0, path.name)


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


@dataclass(frozen=True)
class CompactionReport:
    """Result summary produced by a hot-to-cold compaction pass."""

    compacted_hot_files: int
    migrated_legacy_files: int
    cold_buckets_written: int
    rows_compacted: int
    remaining_hot_files: int
    before_files: int
    after_files: int
    duration_ms: float


class ParquetStorageManager:
    """
    Manages Hot/Cold tiered Parquet storage with deterministic hash bucketing,
    atomic commits, legacy single-symbol compatibility, and compaction.
    """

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

        self._locks_guard = threading.Lock()
        self._symbol_locks: dict[tuple[str, str], threading.Lock] = {}
        self._compaction_lock = threading.RLock()
        self._seq_counter = itertools.count(1)
        self._file_ts_bounds: dict[Path, tuple[datetime, datetime]] = {}
        self._file_symbols: dict[Path, frozenset[str]] = {}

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
        """Return a stable per-(symbol, timeframe) mutex without blocking other symbols."""
        key = (symbol, timeframe.value)
        with self._locks_guard:
            lock = self._symbol_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._symbol_locks[key] = lock
            return lock

    def bucket_for_symbol(self, symbol: str) -> int:
        """Compute deterministic Blake2b hash bucket index in [0, cold_bucket_count)."""
        clean_symbol = validate_symbol(symbol)
        digest = hashlib.blake2b(clean_symbol.encode("utf-8"), digest_size=4).digest()
        return int.from_bytes(digest, "big") % self.cold_bucket_count

    def get_production_path(self, symbol: str, timeframe: Timeframe) -> Path:
        """Resolve legacy single-symbol path: production/{market}/{timeframe}/{symbol}.parquet"""
        clean_symbol = validate_symbol(symbol)
        market = infer_market_from_symbol(clean_symbol)
        return resolve_safe_path(
            self.production_dir,
            market.value,
            str(timeframe.value),
            f"{clean_symbol}.parquet",
        )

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

        legacy_path = self.get_production_path(clean_symbol, timeframe)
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

    def _scan_merged_bars_unlocked(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pl.DataFrame:
        """Lazy-scan legacy + cold + hot files with predicate pushdown and deduplication."""
        clean_symbol = validate_symbol(symbol)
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

                merged = (
                    pl.concat(lazy_frames)
                    .sort(["ts", "__tier_order"])
                    .unique(subset=["ts"], keep="last")
                    .drop("__tier_order")
                    .sort("ts")
                    .collect()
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

    @staticmethod
    def _detect_revision(
        symbol: str,
        timeframe: Timeframe,
        existing_df: pl.DataFrame,
        incoming_df: pl.DataFrame,
    ) -> DataRevisionRecord | None:
        """Compare overlapping timestamps between existing and incoming DataFrames."""
        if existing_df.is_empty() or incoming_df.is_empty():
            return None
        incoming_ts = set(incoming_df["ts"].to_list())
        existing_ts = set(existing_df["ts"].to_list())
        overlap_ts = incoming_ts.intersection(existing_ts)
        if not overlap_ts:
            return None

        overlap_list = list(overlap_ts)
        old_sub = existing_df.filter(pl.col("ts").is_in(overlap_list)).sort("ts")
        new_sub = incoming_df.filter(pl.col("ts").is_in(overlap_list)).sort("ts")

        diff_samples: list[dict[str, str]] = []
        for old_row, new_row in zip(old_sub.to_dicts(), new_sub.to_dicts(), strict=False):
            p_diff = abs(float(old_row["close"]) - float(new_row["close"])) > 1e-4
            v_diff = abs(float(old_row["volume"]) - float(new_row["volume"])) > 1e-4
            if p_diff or v_diff:
                diff_samples.append(
                    {
                        "ts": str(old_row["ts"]),
                        "old_close": str(old_row["close"]),
                        "new_close": str(new_row["close"]),
                        "old_volume": str(old_row["volume"]),
                        "new_volume": str(new_row["volume"]),
                    }
                )

        if not diff_samples:
            return None

        old_s = "".join(f"{r['close']}:{r['volume']}" for r in old_sub.to_dicts())
        new_s = "".join(f"{r['close']}:{r['volume']}" for r in new_sub.to_dicts())
        old_fp = hashlib.sha256(old_s.encode()).hexdigest()[:16]
        new_fp = hashlib.sha256(new_s.encode()).hexdigest()[:16]
        logger.warning(
            "Historical bar revision detected for %s (%s): %d bars modified",
            symbol,
            timeframe.value,
            len(diff_samples),
        )
        return DataRevisionRecord(
            symbol=symbol,
            timeframe=timeframe,
            revised_ts_count=len(diff_samples),
            sample_diffs=diff_samples[:10],
            old_fingerprint=old_fp,
            new_fingerprint=new_fp,
            reason="historical_bar_revision_detected",
        )

    def write_bars_atomic_with_revision(
        self,
        bars: list[MarketBar],
        timeframe: Timeframe,
        *,
        overwrite_existing: bool = False,
    ) -> WriteBarsResult:
        """
        Atomically persist bars into the Hot Tier delta store (or legacy single file
        when tiered_enabled=False), avoiding cold-tier write amplification.
        """
        if not bars:
            return WriteBarsResult(
                new_rows_count=0,
                sha256_hash="",
                final_path=Path(),
                revision=None,
            )

        symbol = validate_symbol(bars[0].symbol)
        incoming_df = _bars_to_dataframe(bars).unique(subset=["ts"], keep="last").sort("ts")

        if not self.tiered_enabled:
            return self._write_legacy_single_file(
                symbol, timeframe, incoming_df, overwrite_existing
            )

        market = infer_market_from_symbol(symbol)
        hot_dir = resolve_safe_path(self.hot_dir, market.value, timeframe.value)
        symbol_lock = self._get_symbol_lock(symbol, timeframe)

        with symbol_lock:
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
                # Nothing new to persist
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
        """
        Flush multiple symbols sequentially into consolidated Hot Tier Parquet files.

        Eliminates small-file write explosion on HDD by combining a whole batch
        (e.g. 50 symbols sharing market/timeframe) into one sequential ZSTD file.
        """
        grouped_bars: dict[tuple[Market, Timeframe], list[MarketBar]] = {}
        for bars in symbol_batches:
            if not bars:
                continue
            sym = validate_symbol(bars[0].symbol)
            tf = bars[0].timeframe
            market = infer_market_from_symbol(sym)
            grouped_bars.setdefault((market, tf), []).extend(bars)

        results: dict[tuple[str, Timeframe], WriteBarsResult] = {}
        for (market, tf), group_bars in grouped_bars.items():
            full_df = _bars_to_dataframe(group_bars).unique(
                subset=["symbol", "ts"], keep="last"
            )
            if full_df.is_empty():
                continue

            symbols_in_group = sorted(set(full_df["symbol"].to_list()))
            revisions_by_sym: dict[str, DataRevisionRecord | None] = {}

            # Check existing rows only when needed (skip scan if no tier files exist)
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
                fallback = self.get_production_path(symbols_in_group[0], tf)
                for sym in symbols_in_group:
                    s_min, s_max, _ = per_sym_stats[sym]
                    results[(sym, tf)] = WriteBarsResult(
                        new_rows_count=0,
                        sha256_hash="",
                        final_path=fallback,
                        revision=revisions_by_sym.get(sym),
                        start_date=s_min,
                        end_date=s_max,
                        total_rows=0,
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
            sha256_hex = self._atomic_write_df(write_df, hot_path, compression=self.compression)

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

    def _write_legacy_single_file(
        self,
        symbol: str,
        timeframe: Timeframe,
        incoming_df: pl.DataFrame,
        overwrite_existing: bool,
    ) -> WriteBarsResult:
        """Legacy single-symbol Parquet write path (used when tiered_enabled=False)."""
        detected_revision: DataRevisionRecord | None = None
        symbol_lock = self._get_symbol_lock(symbol, timeframe)
        with symbol_lock:
            final_path = self.get_production_path(symbol, timeframe)
            if final_path.exists():
                try:
                    existing_df = pl.read_parquet(final_path)
                    detected_revision = self._detect_revision(
                        symbol, timeframe, existing_df, incoming_df
                    )
                    if overwrite_existing:
                        incoming_ts = set(incoming_df["ts"].to_list())
                        filtered_existing = existing_df.filter(
                            ~pl.col("ts").is_in(list(incoming_ts))
                        )
                        merged_df = pl.concat([filtered_existing, incoming_df])
                    else:
                        existing_ts = set(existing_df["ts"].to_list())
                        new_rows = incoming_df.filter(~pl.col("ts").is_in(list(existing_ts)))
                        merged_df = pl.concat([existing_df, new_rows])
                except Exception as exc:
                    logger.error("Failed to read existing parquet at %s: %s", final_path, exc)
                    raise StorageCorruptionError(str(final_path)) from exc
            else:
                merged_df = incoming_df

            merged_df = merged_df.unique(subset=["ts"], keep="last").sort("ts")
            sha256_hex = self._atomic_write_df(merged_df, final_path, compression=self.compression)
            min_ts = merged_df["ts"].min()
            max_ts = merged_df["ts"].max()
            return WriteBarsResult(
                new_rows_count=len(incoming_df),
                sha256_hash=sha256_hex,
                final_path=final_path,
                revision=detected_revision,
                start_date=min_ts if isinstance(min_ts, datetime) else None,
                end_date=max_ts if isinstance(max_ts, datetime) else None,
                total_rows=len(merged_df),
            )

    def write_bars_atomic(
        self,
        bars: list[MarketBar],
        timeframe: Timeframe,
        *,
        overwrite_existing: bool = False,
    ) -> tuple[int, str, Path]:
        """
        Atomically write or upsert bars into Parquet store.

        Returns `(new_rows_count, sha256_hash, final_path)` for backward compatibility.
        """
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
        """
        Transparently merge Cold + Hot + Legacy Parquet rows for `symbol` in [start, end].

        Returns empty DataFrame with canonical BAR_SCHEMA when no rows exist.
        """
        clean_symbol = validate_symbol(symbol)
        with self._get_symbol_lock(clean_symbol, timeframe):
            return self._scan_merged_bars_unlocked(
                clean_symbol, timeframe, start=start, end=end
            )

    def read_panel_sync(
        self,
        symbols: Sequence[str],
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        fields: Sequence[str] | None = None,
        timeframe: str = "1d",
    ) -> pl.DataFrame:
        """
        High-throughput Polars lazy scan across hot + cold buckets + legacy files
        with bucket pruning, year pruning, predicate pushdown, and deduplication.
        """
        clean_symbols = sorted({validate_symbol(s) for s in symbols if str(s).strip()})
        if not clean_symbols:
            return pl.DataFrame(schema=BAR_SCHEMA)

        tf = Timeframe(timeframe)
        by_market: dict[Market, list[str]] = {}
        for sym in clean_symbols:
            by_market.setdefault(infer_market_from_symbol(sym), []).append(sym)

        all_parts: list[pl.DataFrame] = []
        for market, m_symbols in by_market.items():
            buckets = {self.bucket_for_symbol(s) for s in m_symbols}
            tier_files: list[tuple[int, Path]] = []

            for sym in m_symbols:
                lp = self.get_production_path(sym, tf)
                if lp.is_file():
                    tier_files.append((0, lp))

            cold_tf_dir = self.cold_dir / market.value / tf.value
            if cold_tf_dir.is_dir():
                start_yr = start_date.year if start_date is not None else None
                end_yr = end_date.year if end_date is not None else None
                for year_dir in sorted(cold_tf_dir.iterdir()):
                    if not year_dir.is_dir():
                        continue
                    ym = _YEAR_DIR_RE.match(year_dir.name)
                    if ym:
                        yr = int(ym.group(1))
                        if start_yr is not None and yr < start_yr:
                            continue
                        if end_yr is not None and yr > end_yr:
                            continue
                    for bid in sorted(buckets):
                        bf = year_dir / f"bucket={bid:02d}.parquet"
                        if bf.is_file():
                            tier_files.append((1, bf))

            m_sym_set = set(m_symbols)
            hot_tf_dir = self.hot_dir / market.value / tf.value
            if hot_tf_dir.is_dir():
                hot_files = sorted(
                    (p for p in hot_tf_dir.glob("daily_delta_*.parquet") if p.is_file()),
                    key=_hot_file_sort_key,
                )
                for idx, hp in enumerate(hot_files):
                    if self._file_may_match(hp, m_sym_set, start_date, end_date):
                        tier_files.append((2 + idx, hp))

            if not tier_files:
                continue

            lfs: list[pl.LazyFrame] = []
            for order, p in tier_files:
                lf = pl.scan_parquet(p).filter(pl.col("symbol").is_in(m_symbols))
                if start_date is not None:
                    lf = lf.filter(pl.col("ts") >= start_date)
                if end_date is not None:
                    lf = lf.filter(pl.col("ts") <= end_date)
                lf = lf.with_columns(pl.lit(order, dtype=pl.Int64).alias("__tier_order"))
                lfs.append(lf)

            part_df = (
                pl.concat(lfs)
                .sort(["symbol", "ts", "__tier_order"])
                .unique(subset=["symbol", "ts"], keep="last")
                .drop("__tier_order")
                .collect()
            )
            if not part_df.is_empty():
                all_parts.append(part_df)

        if not all_parts:
            empty_df = pl.DataFrame(schema=BAR_SCHEMA)
            if fields:
                keep_cols = [c for c in fields if c in empty_df.columns]
                return empty_df.select(keep_cols) if keep_cols else empty_df
            return empty_df

        merged = pl.concat(all_parts).sort(["symbol", "ts"])
        if fields:
            keep_cols = [c for c in fields if c in merged.columns]
            if keep_cols:
                merged = merged.select(keep_cols)
        return merged

    def compact(self, *, force: bool = False) -> CompactionReport:
        """
        Atomically compact eligible Hot Tier delta files and legacy single-symbol
        Parquet files into deterministic Cold Tier buckets (year=YYYY/bucket=XX.parquet).

        Enforces row-level exact conservation before removing source hot/legacy files.
        """
        t0 = time.perf_counter()
        with self._compaction_lock:
            before_files = self._count_parquet_files()
            cutoff_ts = datetime.now(UTC) - timedelta(days=self.hot_retention_days)

            # Discover (market, timeframe) pairs present across hot and legacy stores
            scopes: set[tuple[Market, Timeframe]] = set()
            for root_dir in (self.hot_dir, self.production_dir):
                if not root_dir.is_dir():
                    continue
                for m_dir in root_dir.iterdir():
                    if not m_dir.is_dir():
                        continue
                    try:
                        market = Market(m_dir.name)
                    except ValueError:
                        continue
                    for tf_dir in m_dir.iterdir():
                        if not tf_dir.is_dir():
                            continue
                        try:
                            tf = Timeframe(tf_dir.name)
                        except ValueError:
                            continue
                        scopes.add((market, tf))

            compacted_hot_files = 0
            migrated_legacy_files = 0
            cold_buckets_written = 0
            rows_compacted = 0

            for market, tf in sorted(scopes, key=lambda x: (x[0].value, x[1].value)):
                hot_tf_dir = self.hot_dir / market.value / tf.value
                leg_tf_dir = self.production_dir / market.value / tf.value

                hot_files = (
                    sorted(
                        (p for p in hot_tf_dir.glob("daily_delta_*.parquet") if p.is_file()),
                        key=_hot_file_sort_key,
                    )
                    if hot_tf_dir.is_dir()
                    else []
                )
                leg_files = (
                    sorted(p for p in leg_tf_dir.glob("*.parquet") if p.is_file())
                    if leg_tf_dir.is_dir()
                    else []
                )
                if not hot_files and not leg_files:
                    continue

                # Load source rows with deterministic priority: legacy (0) < hot_0 (2) < hot_n
                source_lfs: list[pl.LazyFrame] = []
                for lp in leg_files:
                    source_lfs.append(
                        pl.scan_parquet(lp).with_columns(pl.lit(0, dtype=pl.Int64).alias("__ord"))
                    )
                for idx, hp in enumerate(hot_files):
                    source_lfs.append(
                        pl.scan_parquet(hp).with_columns(
                            pl.lit(2 + idx, dtype=pl.Int64).alias("__ord")
                        )
                    )

                combined_src = pl.concat(source_lfs).collect()
                if combined_src.is_empty():
                    # Remove empty files safely
                    for p in hot_files + leg_files:
                        with contextlib.suppress(Exception):
                            p.unlink()
                    compacted_hot_files += len(hot_files)
                    migrated_legacy_files += len(leg_files)
                    continue

                dedup_src = (
                    combined_src.sort(["symbol", "ts", "__ord"])
                    .unique(subset=["symbol", "ts"], keep="last")
                )

                if force:
                    cold_candidates = dedup_src
                    recent_hot_keep = dedup_src.head(0)
                else:
                    cold_candidates = dedup_src.filter(pl.col("ts") < cutoff_ts)
                    recent_hot_keep = dedup_src.filter(pl.col("ts") >= cutoff_ts)
                    # Always migrate legacy files into cold regardless of date when compacting
                    if leg_files and not recent_hot_keep.is_empty():
                        leg_only = recent_hot_keep.filter(pl.col("__ord") == 0)
                        if not leg_only.is_empty():
                            cold_candidates = pl.concat([cold_candidates, leg_only])
                            recent_hot_keep = recent_hot_keep.filter(pl.col("__ord") > 0)

                cold_clean = cold_candidates.drop("__ord")
                hot_clean = recent_hot_keep.drop("__ord")

                # Skip work if nothing needs compaction and <=1 hot file remains
                if cold_clean.is_empty() and len(hot_files) <= 1 and not leg_files:
                    continue

                # Partition cold_clean into (year, bucket)
                if not cold_clean.is_empty():
                    with_keys = cold_clean.with_columns(
                        [
                            pl.col("ts").dt.year().alias("__yr"),
                            pl.col("symbol")
                            .map_elements(self.bucket_for_symbol, return_dtype=pl.Int32)
                            .alias("__bkt"),
                        ]
                    )
                    grouped_buckets = with_keys.group_by(
                        ["__yr", "__bkt"], maintain_order=True
                    )
                    for keys, group_df in grouped_buckets:
                        yr_val, bkt_val = int(keys[0]), int(keys[1])
                        bucket_path = self.get_cold_bucket_path(market, tf, yr_val, bkt_val)
                        incoming_bucket = group_df.drop(["__yr", "__bkt"]).with_columns(
                            pl.lit(2, dtype=pl.Int64).alias("__tier")
                        )
                        if bucket_path.is_file():
                            ex_bucket = pl.read_parquet(bucket_path).with_columns(
                                pl.lit(1, dtype=pl.Int64).alias("__tier")
                            )
                            merged_bucket = (
                                pl.concat([ex_bucket, incoming_bucket])
                                .sort(["symbol", "ts", "__tier"])
                                .unique(subset=["symbol", "ts"], keep="last")
                                .drop("__tier")
                                .sort(["symbol", "ts"])
                            )
                        else:
                            merged_bucket = (
                                incoming_bucket.drop("__tier")
                                .unique(subset=["symbol", "ts"], keep="last")
                                .sort(["symbol", "ts"])
                            )

                        self._atomic_write_df(
                            merged_bucket, bucket_path, compression=self.compression
                        )
                        cold_buckets_written += 1
                    rows_compacted += len(cold_clean)

                # If recent hot rows remain (non-forced mode), consolidate into 1 hot file
                new_hot_path: Path | None = None
                if not hot_clean.is_empty():
                    sorted_hot = hot_clean.sort(["symbol", "ts"])
                    max_day = sorted_hot["ts"].max()
                    bar_day = (
                        max_day.strftime("%Y%m%d")
                        if isinstance(max_day, datetime)
                        else datetime.now(UTC).strftime("%Y%m%d")
                    )
                    new_hot_path = resolve_safe_path(
                        hot_tf_dir, self._next_hot_filename(bar_day)
                    )
                    self._atomic_write_df(sorted_hot, new_hot_path, compression=self.compression)

                # Remove old source files only AFTER all target writes & metadata checks succeeded
                for hp in hot_files:
                    if new_hot_path is not None and hp == new_hot_path:
                        continue
                    hp.unlink(missing_ok=True)
                    self._drop_file_index(hp)
                    compacted_hot_files += 1
                for lp in leg_files:
                    lp.unlink(missing_ok=True)
                    self._drop_file_index(lp)
                    migrated_legacy_files += 1

            remaining_hot = self._count_parquet_files_in(self.hot_dir)
            after_files = self._count_parquet_files()
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return CompactionReport(
                compacted_hot_files=compacted_hot_files,
                migrated_legacy_files=migrated_legacy_files,
                cold_buckets_written=cold_buckets_written,
                rows_compacted=rows_compacted,
                remaining_hot_files=remaining_hot,
                before_files=before_files,
                after_files=after_files,
                duration_ms=duration_ms,
            )

    def _count_parquet_files_in(self, directory: Path) -> int:
        if not directory.is_dir():
            return 0
        return sum(1 for p in directory.rglob("*.parquet") if p.is_file())

    def _count_parquet_files(self) -> int:
        return (
            self._count_parquet_files_in(self.hot_dir)
            + self._count_parquet_files_in(self.cold_dir)
            + self._count_parquet_files_in(self.production_dir)
        )

    @staticmethod
    def _dir_size_bytes(directory: Path, pattern: str = "*.parquet") -> tuple[int, int]:
        if not directory.is_dir():
            return 0, 0
        count = 0
        total = 0
        for p in directory.rglob(pattern):
            if p.is_file():
                count += 1
                total += p.stat().st_size
        return count, total

    def get_storage_stats(self, *, meta_db_path: Path | None = None) -> dict[str, Any]:
        """Compute physical file counts, sizes (MB), and disk quota consumption."""
        hot_files, hot_bytes = self._dir_size_bytes(self.hot_dir)
        cold_files, cold_bytes = self._dir_size_bytes(self.cold_dir)
        leg_files, leg_bytes = self._dir_size_bytes(self.production_dir)

        meta_bytes = 0
        if meta_db_path is not None:
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{meta_db_path}{suffix}")
                if p.is_file():
                    meta_bytes += p.stat().st_size

        total_bytes = hot_bytes + cold_bytes + leg_bytes + meta_bytes

        def to_mb(b: int) -> float:
            return round(b / (1024.0 * 1024.0), 4)
        return {
            "hot_files": hot_files,
            "hot_size_mb": to_mb(hot_bytes),
            "cold_files": cold_files,
            "cold_size_mb": to_mb(cold_bytes),
            "legacy_files": leg_files,
            "legacy_size_mb": to_mb(leg_bytes),
            "sqlite_size_mb": to_mb(meta_bytes),
            "total_parquet_files": hot_files + cold_files + leg_files,
            "total_size_mb": to_mb(total_bytes),
            "total_size_gb": round(total_bytes / (1024.0**3), 6),
        }

    def iter_tiered_symbol_stats(self) -> list[dict[str, Any]]:
        """Scan hot + cold Parquet files to rebuild per-(symbol, timeframe) coverage stats."""
        stats: list[dict[str, Any]] = []
        scopes: dict[Timeframe, list[Path]] = {}
        for root_dir in (self.cold_dir, self.hot_dir):
            if not root_dir.is_dir():
                continue
            for m_dir in root_dir.iterdir():
                if not m_dir.is_dir():
                    continue
                for tf_dir in m_dir.iterdir():
                    if not tf_dir.is_dir():
                        continue
                    try:
                        tf = Timeframe(tf_dir.name)
                    except ValueError:
                        continue
                    files = [p for p in tf_dir.rglob("*.parquet") if p.is_file()]
                    if files:
                        scopes.setdefault(tf, []).extend(files)

        for tf, files in scopes.items():
            try:
                summary = (
                    pl.concat([pl.scan_parquet(p) for p in files])
                    .group_by("symbol")
                    .agg(
                        [
                            pl.col("ts").min().alias("start_date"),
                            pl.col("ts").max().alias("end_date"),
                            pl.col("ts").n_unique().alias("row_count"),
                        ]
                    )
                    .collect()
                )
            except Exception as exc:
                logger.warning("Tiered symbol scan failed for %s: %s", tf.value, exc)
                continue

            rep_file = files[-1]
            _, rep_hash = calculate_file_checksums(rep_file)
            for row in summary.to_dicts():
                stats.append(
                    {
                        "symbol": str(row["symbol"]).upper().strip(),
                        "timeframe": tf,
                        "start_date": row["start_date"],
                        "end_date": row["end_date"],
                        "row_count": int(row["row_count"]),
                        "file_path": rep_file,
                        "file_hash": rep_hash,
                    }
                )
        return stats

    def route_to_quarantine(
        self,
        bars: list[MarketBar],
        report: DataQualityReport,
    ) -> Path:
        """
        Save rejected dirty data into the quarantine zone along with
        its inspection report for auditability.
        """
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        symbol = validate_symbol(bars[0].symbol) if bars else "UNKNOWN"
        time_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        base_name = f"{symbol}_{time_tag}_{report.id.hex[:8]}"
        parquet_path = resolve_safe_path(self.quarantine_dir, f"{base_name}.parquet")
        report_path = resolve_safe_path(self.quarantine_dir, f"{base_name}.json")

        if bars:
            dicts = [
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
                    "fetched_at": b.fetched_at,
                }
                for b in bars
            ]
            pl.DataFrame(dicts).write_parquet(parquet_path, compression="zstd")

        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report.model_dump(mode="json"), f, ensure_ascii=False, indent=2)

        return parquet_path

    def verify_file_integrity(self, symbol: str, timeframe: Timeframe) -> bool:
        """Verify on-disk readability and non-corrupt Parquet metadata across all tiers."""
        clean_symbol = validate_symbol(symbol)
        tier_files = self._collect_symbol_tier_files(clean_symbol, timeframe)
        if not tier_files:
            return False
        has_rows = False
        for _, path in tier_files:
            try:
                meta = pq.read_metadata(path)
                if meta.num_rows < 0:
                    return False
                cnt = (
                    pl.scan_parquet(path)
                    .filter(pl.col("symbol") == clean_symbol)
                    .select(pl.len())
                    .collect()
                    .item()
                )
                if cnt > 0:
                    has_rows = True
            except Exception:
                return False
        return has_rows

    def intraday_partition_path(
        self,
        symbol: str,
        timeframe: Timeframe,
        trading_day: date | str,
    ) -> Path:
        """
        Resolve intraday rolling hot partition:
        `parquet/intraday/{market}/{timeframe}/{symbol}/day=YYYY-MM-DD.parquet`.
        """
        if not timeframe.is_intraday():
            raise ValueError(f"Expected intraday timeframe, got {timeframe.value!r}")
        clean_symbol = validate_symbol(symbol)
        market = infer_market_from_symbol(clean_symbol)
        day_str = (
            trading_day.isoformat()
            if isinstance(trading_day, date)
            else str(trading_day).strip()[:10]
        )
        datetime.strptime(day_str, "%Y-%m-%d")
        return resolve_safe_path(
            self.intraday_dir,
            market.value,
            timeframe.value,
            clean_symbol,
            f"day={day_str}.parquet",
        )

    def get_intraday_storage_summary(self) -> dict[str, Any]:
        """Return rolling intraday hot-zone statistics without touching daily hot/cold scans."""
        files, size_bytes = self._dir_size_bytes(self.intraday_dir)
        return {
            "file_count": files,
            "size_mb": round(size_bytes / (1024.0 * 1024.0), 4),
            "retention_days": self.intraday_retention_days,
            "on_demand_only": self.intraday_on_demand_only,
        }

    def prune_expired_intraday(
        self,
        *,
        reference_day: date | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """
        Enforce HDD-friendly rolling window retention for `parquet/intraday/`.

        Deletes daily intraday partitions (`day=YYYY-MM-DD.parquet`) strictly
        older than `reference_day - retention_days`.
        """
        anchor = reference_day or datetime.now(UTC).date()
        cutoff = anchor - timedelta(days=self.intraday_retention_days)
        cutoff_str = cutoff.isoformat()
        deleted_files = 0
        reclaimed_bytes = 0
        remaining_files = 0

        if not self.intraday_dir.is_dir():
            return {
                "deleted_files": 0,
                "reclaimed_bytes": 0,
                "cutoff_day": cutoff_str,
                "remaining_files": 0,
            }

        for p in sorted(self.intraday_dir.rglob("*.parquet")):
            if not p.is_file():
                continue
            m = re.fullmatch(r"day=(\d{4}-\d{2}-\d{2})\.parquet", p.name)
            if not m:
                remaining_files += 1
                continue
            file_day = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            if file_day < cutoff:
                fsize = p.stat().st_size
                if not dry_run:
                    p.unlink()
                    parent = p.parent
                    while parent != self.intraday_dir and parent.exists():
                        if any(parent.iterdir()):
                            break
                        parent.rmdir()
                        parent = parent.parent
                deleted_files += 1
                reclaimed_bytes += fsize
            else:
                remaining_files += 1

        return {
            "deleted_files": deleted_files,
            "reclaimed_bytes": reclaimed_bytes,
            "cutoff_day": cutoff_str,
            "remaining_files": remaining_files,
        }

    def cleanup_temp_files(self) -> int:
        """Scan and remove leftover temporary .tmp files across all storage tiers."""
        count = 0
        for root_dir in (
            self.production_dir,
            self.staging_dir,
            self.hot_dir,
            self.cold_dir,
            self.intraday_dir,
        ):
            if not root_dir.exists():
                continue
            for p in root_dir.rglob("*.tmp"):
                try:
                    p.unlink()
                    count += 1
                except Exception as e:
                    logger.warning("Could not unlink temp file %s: %s", p, e)
        return count

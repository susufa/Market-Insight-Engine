"""
storage/parquet_compaction.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic Hot -> Cold tiered Parquet compaction mixin (`v0.10.2`).
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from core.entities import Market, Timeframe
from core.security import resolve_safe_path
from storage._parquet_typing import ParquetMixinBase


def _collect_lazy_frames_chunked(
    lfs: list[pl.LazyFrame],
    chunk_size: int = 32,
) -> pl.DataFrame:
    """Collect a large LazyFrame list in bounded chunks to prevent Polars thread exhaustion."""
    if not lfs:
        return pl.DataFrame()
    if len(lfs) <= chunk_size:
        return pl.concat(lfs, how="diagonal_relaxed").collect()
    batches: list[pl.DataFrame] = []
    for idx in range(0, len(lfs), chunk_size):
        chunk_df = pl.concat(lfs[idx : idx + chunk_size], how="diagonal_relaxed").collect()
        if not chunk_df.is_empty():
            batches.append(chunk_df)
    return pl.concat(batches, how="diagonal_relaxed") if batches else pl.DataFrame()

logger = logging.getLogger(__name__)

_HOT_FILE_SEQ_RE = re.compile(r"_w(\d+)_(\d+)")
_YEAR_DIR_RE = re.compile(r"^year=(\d{4})$")


def _hot_file_sort_key(path: Path) -> tuple[int, int, str]:
    m = _HOT_FILE_SEQ_RE.search(path.name)
    if m:
        return (int(m.group(1)), int(m.group(2)), path.name)
    return (0, 0, path.name)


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
    cancelled: bool = False


class ParquetCompactionMixin(ParquetMixinBase):
    """Hot-to-cold compaction operations mixed into `ParquetStorageManager`."""

    def should_auto_compact(
        self,
        *,
        max_hot_files: int = 8,
        max_hot_bytes: int = 64 * 1024 * 1024,
    ) -> bool:
        """Return True when Hot/Legacy partitions exceed configured compaction thresholds."""
        hot_count, hot_bytes = self._dir_size_bytes(self.hot_dir)
        if hot_count >= max(1, int(max_hot_files)) or hot_bytes >= max(1, int(max_hot_bytes)):
            return True
        leg_count, _ = self._dir_size_bytes(self.production_dir)
        return leg_count > 0

    def compact(
        self,
        *,
        force: bool = False,
        cancel_event: threading.Event | None = None,
        throttle_seconds: float | None = None,
    ) -> CompactionReport:
        """
        Atomically compact eligible Hot Tier delta files and legacy single-symbol
        Parquet files into deterministic Cold Tier buckets (year=YYYY/bucket=XX.parquet).

        Streams bucket-by-bucket across the 64 cold buckets with Polars predicate pushdown
        so peak RSS never loads the entire market dataset simultaneously, supports mid-pass
        cancellation without data loss, and enforces exact row-level conservation before
        removing compacted source files.
        """
        t0 = time.perf_counter()
        if throttle_seconds is None:
            effective_throttle = 0.005 if self._is_hdd_profile() else 0.0
        else:
            effective_throttle = max(0.0, float(throttle_seconds))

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
            cancelled = False

            for market, tf in sorted(scopes, key=lambda x: (x[0].value, x[1].value)):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break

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

                # Step 1: Lightweight metadata scan on only (symbol, ts) to index active
                # (year, bucket) pairs and detect empty source files without loading OHLCV rows.
                non_empty_hot: list[tuple[int, Path]] = []
                non_empty_leg: list[Path] = []
                empty_files: list[Path] = []
                bucket_symbols: dict[int, set[str]] = {}
                bucket_years: dict[int, set[int]] = {}
                has_cold_rows = False
                has_hot_keep = False

                for lp in leg_files:
                    meta_df = (
                        pl.scan_parquet(lp)
                        .select(
                            [
                                pl.col("symbol"),
                                pl.col("ts").dt.year().alias("__yr"),
                            ]
                        )
                        .unique()
                        .collect()
                    )
                    if meta_df.is_empty():
                        empty_files.append(lp)
                        continue
                    non_empty_leg.append(lp)
                    has_cold_rows = True
                    for row_sym, row_yr in meta_df.iter_rows():
                        sym_s = str(row_sym)
                        yr_i = int(row_yr)
                        bkt_i = self.bucket_for_symbol(sym_s)
                        bucket_symbols.setdefault(bkt_i, set()).add(sym_s)
                        bucket_years.setdefault(bkt_i, set()).add(yr_i)

                for idx, hp in enumerate(hot_files):
                    ord_idx = 2 + idx
                    hp_lf = pl.scan_parquet(hp)
                    ts_dtype = hp_lf.collect_schema().get("ts")
                    eff_cutoff = (
                        cutoff_ts.astimezone(UTC).replace(tzinfo=None)
                        if getattr(ts_dtype, "time_zone", None) is None
                        else cutoff_ts
                    )
                    meta_df = (
                        hp_lf.select(
                            [
                                pl.col("symbol"),
                                pl.col("ts").dt.year().alias("__yr"),
                                (pl.col("ts") < eff_cutoff).alias("__is_cold"),
                            ]
                        )
                        .unique()
                        .collect()
                    )
                    if meta_df.is_empty():
                        empty_files.append(hp)
                        continue
                    non_empty_hot.append((ord_idx, hp))
                    for row_sym, row_yr, row_is_cold in meta_df.iter_rows():
                        sym_s = str(row_sym)
                        yr_i = int(row_yr)
                        bkt_i = self.bucket_for_symbol(sym_s)
                        if force or bool(row_is_cold):
                            has_cold_rows = True
                            bucket_symbols.setdefault(bkt_i, set()).add(sym_s)
                            bucket_years.setdefault(bkt_i, set()).add(yr_i)
                        else:
                            has_hot_keep = True

                if not non_empty_hot and not non_empty_leg:
                    for p in empty_files:
                        with contextlib.suppress(Exception):
                            p.unlink()
                    compacted_hot_files += sum(1 for p in empty_files if p in hot_files)
                    migrated_legacy_files += sum(1 for p in empty_files if p in leg_files)
                    continue

                if not has_cold_rows and len(hot_files) <= 1 and not leg_files:
                    continue

                # Step 2: Stream bucket-by-bucket (0 .. cold_bucket_count - 1) so only ONE
                # bucket's rows are ever materialized simultaneously.
                for bkt_val in sorted(bucket_symbols):
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    syms_list = sorted(bucket_symbols[bkt_val])
                    sym_expr = pl.col("symbol").is_in(syms_list)
                    for yr_val in sorted(bucket_years[bkt_val]):
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        bkt_lfs: list[pl.LazyFrame] = []
                        yr_expr = pl.col("ts").dt.year() == yr_val
                        for lp in non_empty_leg:
                            bkt_lfs.append(
                                pl.scan_parquet(lp)
                                .filter(sym_expr & yr_expr)
                                .with_columns(pl.lit(0, dtype=pl.Int64).alias("__ord"))
                            )
                        for ord_idx, hp in non_empty_hot:
                            lf = pl.scan_parquet(hp).filter(sym_expr & yr_expr)
                            if not force:
                                ts_dtype = lf.collect_schema().get("ts")
                                eff_cutoff = (
                                    cutoff_ts.astimezone(UTC).replace(tzinfo=None)
                                    if getattr(ts_dtype, "time_zone", None) is None
                                    else cutoff_ts
                                )
                                lf = lf.filter(pl.col("ts") < eff_cutoff)
                            bkt_lfs.append(
                                lf.with_columns(pl.lit(ord_idx, dtype=pl.Int64).alias("__ord"))
                            )
                        if not bkt_lfs:
                            continue
                        bkt_raw = _collect_lazy_frames_chunked(bkt_lfs)
                        if bkt_raw.is_empty():
                            continue
                        cold_clean = (
                            bkt_raw.sort(["symbol", "ts", "__ord"])
                            .unique(subset=["symbol", "ts"], keep="last")
                            .drop("__ord")
                        )
                        if cold_clean.is_empty():
                            continue

                        bucket_path = self.get_cold_bucket_path(market, tf, yr_val, bkt_val)
                        incoming_bucket = cold_clean.with_columns(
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
                        del bkt_raw, cold_clean, incoming_bucket, merged_bucket

                    if cancelled:
                        break
                    if effective_throttle > 0.0:
                        time.sleep(effective_throttle)

                if cancelled:
                    # Keep uncompacted source files intact for full row conservation
                    break

                # Step 3: Consolidate remaining recent hot rows (non-forced mode) if present
                new_hot_path: Path | None = None
                if not force and has_hot_keep and non_empty_hot:
                    hot_keep_lfs: list[pl.LazyFrame] = []
                    for ord_idx, hp in non_empty_hot:
                        hp_lf = pl.scan_parquet(hp)
                        ts_dtype = hp_lf.collect_schema().get("ts")
                        eff_cutoff = (
                            cutoff_ts.astimezone(UTC).replace(tzinfo=None)
                            if getattr(ts_dtype, "time_zone", None) is None
                            else cutoff_ts
                        )
                        hot_keep_lfs.append(
                            hp_lf.filter(pl.col("ts") >= eff_cutoff).with_columns(
                                pl.lit(ord_idx, dtype=pl.Int64).alias("__ord")
                            )
                        )
                    hot_raw = _collect_lazy_frames_chunked(hot_keep_lfs)
                    if not hot_raw.is_empty():
                        sorted_hot = (
                            hot_raw.sort(["symbol", "ts", "__ord"])
                            .unique(subset=["symbol", "ts"], keep="last")
                            .drop("__ord")
                            .sort(["symbol", "ts"])
                        )
                        max_day = sorted_hot["ts"].max()
                        bar_day = (
                            max_day.strftime("%Y%m%d")
                            if isinstance(max_day, datetime)
                            else datetime.now(UTC).strftime("%Y%m%d")
                        )
                        new_hot_path = resolve_safe_path(
                            hot_tf_dir, self._next_hot_filename(bar_day)
                        )
                        self._atomic_write_df(
                            sorted_hot, new_hot_path, compression=self.compression
                        )
                        del hot_raw, sorted_hot

                # Remove old source files only AFTER all bucket & hot writes succeeded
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
                cancelled=cancelled,
            )

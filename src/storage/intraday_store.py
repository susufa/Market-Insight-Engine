"""
src/storage/intraday_store.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
HDD-friendly rolling intraday hot-zone store (`data/parquet/intraday/{timeframe}/{symbol}.parquet`).

Design guarantees:
- Strict physical isolation from the 64-bucket daily `cold/` and daily `hot/` tiers.
- Per-(timeframe, symbol) single ZSTD-compressed Parquet files sorted ascending by `ts`.
- Exchange-local trading-day sliding window trim (`30` trading days for 5m/15m/30m/60m,
  `5` trading days for `1m`), plus automatic LRU symbol eviction (`max_symbols`) and
  soft disk cap (`max_total_mb`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq

from config import get_settings
from core.entities import MarketBar, Timeframe
from core.market_profile import infer_listing_region, to_exchange_trade_date
from core.security import resolve_safe_path, sanitize_path_component, validate_symbol
from storage.parquet_manager import BAR_SCHEMA, _bars_to_dataframe

logger = logging.getLogger("IntradayHotStore")


class IntradayHotStore:
    """Dedicated rolling hot-zone Parquet store for sub-daily (`1m/5m/15m/30m/60m/1h`) bars."""

    def __init__(
        self,
        intraday_dir: Path | None = None,
        *,
        retention_days: int | None = None,
        retention_1m_days: int | None = None,
        max_symbols: int | None = None,
        max_total_mb: int | None = None,
        on_demand_only: bool | None = None,
        compression: str = "zstd",
    ) -> None:
        settings = get_settings()
        self.intraday_dir = (intraday_dir or settings.parquet_intraday_dir).resolve()
        self.retention_days = max(
            1,
            int(
                retention_days
                if retention_days is not None
                else settings.storage_intraday_retention_days
            ),
        )
        self.retention_1m_days = max(
            1,
            int(
                retention_1m_days
                if retention_1m_days is not None
                else settings.storage_intraday_1m_retention_days
            ),
        )
        self.max_symbols = max(
            1,
            int(max_symbols if max_symbols is not None else settings.storage_intraday_max_symbols),
        )
        self.max_total_mb = max(
            1,
            int(
                max_total_mb
                if max_total_mb is not None
                else settings.storage_intraday_max_total_mb
            ),
        )
        self.on_demand_only = bool(
            on_demand_only
            if on_demand_only is not None
            else settings.storage_intraday_on_demand_only
        )
        self.compression = compression
        self._lock = threading.RLock()

    def _window_days_for(self, timeframe: Timeframe) -> int:
        return self.retention_1m_days if timeframe == Timeframe.M1 else self.retention_days

    def get_symbol_path(self, symbol: str, timeframe: Timeframe) -> Path:
        """Resolve canonical intraday path: `intraday/{timeframe}/{symbol}.parquet`."""
        if not timeframe.is_intraday():
            raise ValueError(f"Expected intraday timeframe, got {timeframe.value!r}")
        clean_sym = validate_symbol(symbol)
        safe_sym = sanitize_path_component(clean_sym, field_name="symbol")
        safe_tf = sanitize_path_component(timeframe.value, field_name="timeframe")
        return resolve_safe_path(self.intraday_dir, safe_tf, f"{safe_sym}.parquet")

    @staticmethod
    def _coerce_schema(df: pl.DataFrame) -> pl.DataFrame:
        if df.is_empty():
            return pl.DataFrame(schema=BAR_SCHEMA)
        exprs = [pl.col(col).cast(dtype) for col, dtype in BAR_SCHEMA.items() if col in df.columns]
        return df.with_columns(exprs)

    @staticmethod
    def _bars_to_df(bars: Sequence[MarketBar]) -> pl.DataFrame:
        if not bars:
            return pl.DataFrame(schema=BAR_SCHEMA)
        df = IntradayHotStore._coerce_schema(_bars_to_dataframe(bars))
        return df.sort("ts").unique(subset=["ts"], keep="last").sort("ts")

    def _trim_sliding_window(
        self,
        df: pl.DataFrame,
        *,
        symbol: str,
        timeframe: Timeframe,
    ) -> pl.DataFrame:
        if df.is_empty():
            return df
        max_days = self._window_days_for(timeframe)
        region = infer_listing_region(symbol)
        ts_list = df["ts"].to_list()
        local_days = [to_exchange_trade_date(t, region) for t in ts_list]
        unique_days = sorted(set(local_days))
        if len(unique_days) <= max_days:
            return df.sort("ts")
        allowed = set(unique_days[-max_days:])
        mask = [d in allowed for d in local_days]
        return df.filter(pl.Series(mask)).sort("ts")

    def _atomic_write_df(self, target_path: Path, df: pl.DataFrame) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_tmp = tempfile.mkstemp(
            prefix=f".{target_path.stem}_",
            suffix=".tmp",
            dir=str(target_path.parent),
        )
        os.close(fd)
        tmp_path = Path(raw_tmp)
        try:
            df.write_parquet(tmp_path, compression=self.compression)  # type: ignore[arg-type]
            with open(tmp_path, "r+b") as fh:
                fh.flush()
                os.fsync(fh.fileno())
            meta = pq.read_metadata(tmp_path)
            if meta.num_rows != len(df):
                raise OSError(f"Parquet verification row mismatch: {meta.num_rows} != {len(df)}")
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target_path)
                    break
                except OSError:
                    if attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if tmp_path.exists():
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    def write_bars(
        self,
        bars: Sequence[MarketBar],
        *,
        overwrite_existing: bool = False,
        enforce_lru: bool = True,
    ) -> int:
        """Persist single-symbol intraday bars into rolling ZSTD Parquet hot storage."""
        if not bars:
            return 0
        sym = validate_symbol(bars[0].symbol)
        tf = bars[0].timeframe
        if not tf.is_intraday():
            raise ValueError(f"IntradayHotStore requires intraday timeframe, got {tf.value!r}")
        for b in bars:
            if validate_symbol(b.symbol) != sym or b.timeframe != tf:
                raise ValueError("All bars in batch must share canonical symbol and timeframe.")

        incoming_df = self._bars_to_df(bars)
        target_path = self.get_symbol_path(sym, tf)

        with self._lock:
            if target_path.is_file():
                existing_df = self._coerce_schema(pl.read_parquet(target_path))
                if overwrite_existing:
                    merged = (
                        pl.concat([existing_df, incoming_df])
                        .unique(subset=["ts"], keep="last")
                        .sort("ts")
                    )
                else:
                    merged = (
                        pl.concat([existing_df, incoming_df])
                        .unique(subset=["ts"], keep="first")
                        .sort("ts")
                    )
            else:
                merged = incoming_df

            trimmed = self._trim_sliding_window(merged, symbol=sym, timeframe=tf)
            self._atomic_write_df(target_path, trimmed)
            with contextlib.suppress(OSError):
                os.utime(target_path, None)

            if enforce_lru:
                self._enforce_quotas_unlocked(protected_paths={target_path.resolve()})

            return len(incoming_df)

    def read_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pl.DataFrame:
        """Read sorted intraday bars from hot store and touch mtime for LRU."""
        target_path = self.get_symbol_path(symbol, timeframe)
        with self._lock:
            if not target_path.is_file():
                return pl.DataFrame(schema=BAR_SCHEMA)
            with contextlib.suppress(OSError):
                os.utime(target_path, None)
            lf = pl.scan_parquet(target_path)
            if start is not None:
                start_utc = (
                    start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
                )
                lf = lf.filter(pl.col("ts") >= start_utc)
            if end is not None:
                end_utc = end.replace(tzinfo=UTC) if end.tzinfo is None else end.astimezone(UTC)
                lf = lf.filter(pl.col("ts") <= end_utc)
            df = lf.sort("ts").collect()
            return self._coerce_schema(df) if not df.is_empty() else pl.DataFrame(schema=BAR_SCHEMA)

    def _collect_hot_files_unlocked(self) -> list[tuple[Path, str, str, float, int]]:
        """Return `(path, tf_value, symbol, mtime, size_bytes)` for all intraday files."""
        if not self.intraday_dir.is_dir():
            return []
        entries: list[tuple[Path, str, str, float, int]] = []
        for p in sorted(self.intraday_dir.rglob("*.parquet")):
            if not p.is_file():
                continue
            try:
                rel = p.relative_to(self.intraday_dir)
                st = p.stat()
            except Exception:
                continue
            tf_val = rel.parts[0] if len(rel.parts) >= 2 else ""
            sym_name = p.stem
            entries.append((p.resolve(), tf_val, sym_name, float(st.st_mtime), int(st.st_size)))
        return entries

    @staticmethod
    def _cleanup_empty_dirs(start_dir: Path, root_dir: Path) -> None:
        cur = start_dir
        while cur != root_dir and cur.exists():
            try:
                if any(cur.iterdir()):
                    break
                cur.rmdir()
                cur = cur.parent
            except OSError:
                break

    def _enforce_quotas_unlocked(
        self,
        *,
        protected_paths: set[Path] | None = None,
        dry_run: bool = False,
        entries: list[tuple[Path, str, str, float, int]] | None = None,
    ) -> tuple[int, int]:
        """Evict least-recently-used intraday files beyond `max_symbols` or `max_total_mb`."""
        protected = protected_paths or set()
        if entries is None:
            entries = self._collect_hot_files_unlocked()
        if not entries:
            return 0, 0

        # Group by symbol for symbol-quota check & sort oldest mtime first for LRU
        entries_by_lru = sorted(entries, key=lambda item: item[3])
        distinct_syms: dict[str, float] = {}
        total_bytes = 0
        for _path, _tf, sym, mtime, fsize in entries:
            total_bytes += fsize
            distinct_syms[sym] = max(distinct_syms.get(sym, 0.0), mtime)

        max_bytes = self.max_total_mb * 1024 * 1024
        deleted = 0
        reclaimed = 0
        removed_paths: set[Path] = set()

        # Pass 1: Evict whole symbols exceeding max_symbols (LRU by symbol latest mtime)
        if len(distinct_syms) > self.max_symbols:
            excess_sym_count = len(distinct_syms) - self.max_symbols
            lru_syms = [
                sym for sym, _mt in sorted(distinct_syms.items(), key=lambda kv: kv[1])
            ]
            for victim_sym in lru_syms:
                if excess_sym_count <= 0:
                    break
                sym_files = [e for e in entries if e[2] == victim_sym and e[0] not in removed_paths]
                if any(e[0] in protected for e in sym_files):
                    continue
                for fpath, _tf, _s, _mt, fsize in sym_files:
                    if not dry_run:
                        with contextlib.suppress(OSError):
                            fpath.unlink()
                            self._cleanup_empty_dirs(fpath.parent, self.intraday_dir)
                    removed_paths.add(fpath)
                    deleted += 1
                    reclaimed += fsize
                    total_bytes -= fsize
                excess_sym_count -= 1

        # Pass 2: Enforce soft disk cap max_total_mb by LRU file mtime
        if total_bytes > max_bytes:
            for fpath, _tf, _s, _mt, fsize in entries_by_lru:
                if total_bytes <= max_bytes:
                    break
                if fpath in removed_paths or fpath in protected:
                    continue
                if not dry_run:
                    with contextlib.suppress(OSError):
                        fpath.unlink()
                        self._cleanup_empty_dirs(fpath.parent, self.intraday_dir)
                removed_paths.add(fpath)
                deleted += 1
                reclaimed += fsize
                total_bytes -= fsize

        return deleted, reclaimed

    def prune_expired(
        self,
        *,
        reference_day: date | None = None,
        enforce_lru: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Prune expired intraday rows/files outside sliding window & enforce LRU quotas."""
        anchor = reference_day or datetime.now(UTC).date()
        cutoff_default = anchor - timedelta(days=self.retention_days)
        deleted_files = 0
        trimmed_files = 0
        reclaimed_bytes = 0

        with self._lock:
            scanned_entries = self._collect_hot_files_unlocked()
            surviving_entries: list[tuple[Path, str, str, float, int]] = []
            for entry in scanned_entries:
                fpath, tf_val, sym_name, mt, fsize = entry
                # Support legacy `day=YYYY-MM-DD.parquet` partitions too
                legacy_m = re.fullmatch(r"day=(\d{4}-\d{2}-\d{2})\.parquet", fpath.name)
                if legacy_m:
                    fday = datetime.strptime(legacy_m.group(1), "%Y-%m-%d").date()
                    if fday < cutoff_default:
                        if not dry_run:
                            with contextlib.suppress(OSError):
                                fpath.unlink()
                                self._cleanup_empty_dirs(fpath.parent, self.intraday_dir)
                        deleted_files += 1
                        reclaimed_bytes += fsize
                    else:
                        surviving_entries.append(entry)
                    continue

                try:
                    tf = Timeframe(tf_val)
                    clean_sym = validate_symbol(sym_name)
                except Exception:
                    surviving_entries.append(entry)
                    continue

                win_days = self._window_days_for(tf)
                cal_cutoff = anchor - timedelta(days=max(win_days * 2 + 10, win_days + 7))
                cal_cutoff_dt = datetime.combine(cal_cutoff, datetime.min.time(), tzinfo=UTC)
                try:
                    # Fast metadata/bound check avoids rewriting partitions already within window
                    bounds = (
                        pl.scan_parquet(fpath)
                        .select(
                            [
                                pl.col("ts").min().alias("min_ts"),
                                pl.col("ts").max().alias("max_ts"),
                                pl.len().alias("n"),
                            ]
                        )
                        .collect()
                    )
                    n_rows = int(bounds["n"][0]) if not bounds.is_empty() else 0
                    min_ts_val = bounds["min_ts"][0] if n_rows > 0 else None
                    max_ts_val = bounds["max_ts"][0] if n_rows > 0 else None
                except Exception:
                    surviving_entries.append(entry)
                    continue

                if n_rows == 0:
                    if not dry_run:
                        with contextlib.suppress(OSError):
                            fpath.unlink()
                            self._cleanup_empty_dirs(fpath.parent, self.intraday_dir)
                    deleted_files += 1
                    reclaimed_bytes += fsize
                    continue

                if isinstance(min_ts_val, datetime) and isinstance(max_ts_val, datetime):
                    min_utc = (
                        min_ts_val.replace(tzinfo=UTC)
                        if min_ts_val.tzinfo is None
                        else min_ts_val.astimezone(UTC)
                    )
                    max_utc = (
                        max_ts_val.replace(tzinfo=UTC)
                        if max_ts_val.tzinfo is None
                        else max_ts_val.astimezone(UTC)
                    )
                    if (
                        min_utc >= cal_cutoff_dt
                        and (max_utc.date() - min_utc.date()).days < win_days
                    ):
                        surviving_entries.append(entry)
                        continue

                try:
                    df = self._coerce_schema(pl.read_parquet(fpath))
                except Exception:
                    surviving_entries.append(entry)
                    continue
                if df.is_empty():
                    if not dry_run:
                        with contextlib.suppress(OSError):
                            fpath.unlink()
                            self._cleanup_empty_dirs(fpath.parent, self.intraday_dir)
                    deleted_files += 1
                    reclaimed_bytes += fsize
                    continue

                kept = df.filter(pl.col("ts") >= cal_cutoff_dt)
                kept = self._trim_sliding_window(kept, symbol=clean_sym, timeframe=tf)
                if kept.is_empty():
                    if not dry_run:
                        with contextlib.suppress(OSError):
                            fpath.unlink()
                            self._cleanup_empty_dirs(fpath.parent, self.intraday_dir)
                    deleted_files += 1
                    reclaimed_bytes += fsize
                elif len(kept) < len(df):
                    trimmed_files += 1
                    if not dry_run:
                        self._atomic_write_df(fpath, kept)
                        new_size = fpath.stat().st_size if fpath.is_file() else 0
                        reclaimed_bytes += max(0, fsize - new_size)
                        surviving_entries.append((fpath, tf_val, sym_name, mt, new_size))
                    else:
                        surviving_entries.append(entry)
                else:
                    surviving_entries.append(entry)

            if enforce_lru:
                lru_del, lru_bytes = self._enforce_quotas_unlocked(
                    dry_run=dry_run,
                    entries=surviving_entries,
                )
                deleted_files += lru_del
                reclaimed_bytes += lru_bytes

            stats = self.get_stats()

        return {
            "deleted_files": deleted_files,
            "trimmed_files": trimmed_files,
            "reclaimed_bytes": reclaimed_bytes,
            "cutoff_day": cutoff_default.isoformat(),
            "remaining_files": int(stats["file_count"]),
            "symbol_count": int(stats["symbol_count"]),
            "size_mb": float(stats["size_mb"]),
        }

    def get_stats(self) -> dict[str, Any]:
        """Return rolling intraday hot-zone storage metrics."""
        with self._lock:
            entries = self._collect_hot_files_unlocked()
            total_bytes = sum(e[4] for e in entries)
            syms = sorted({e[2] for e in entries})
            return {
                "file_count": len(entries),
                "symbol_count": len(syms),
                "symbols": syms,
                "size_mb": round(total_bytes / (1024.0 * 1024.0), 4),
                "retention_days": self.retention_days,
                "retention_1m_days": self.retention_1m_days,
                "max_symbols": self.max_symbols,
                "max_total_mb": self.max_total_mb,
                "on_demand_only": self.on_demand_only,
            }

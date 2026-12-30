"""
storage/parquet_intraday.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
Rolling intraday hot-zone partition helpers & session coalescing batch buffer (`v0.10.2`).
"""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl

from core.entities import MarketBar, Timeframe
from core.security import resolve_safe_path, validate_symbol
from storage._parquet_typing import ParquetMixinBase


class ParquetIntradayMixin(ParquetMixinBase):
    """Rolling intraday hot-zone helpers mixed into `ParquetStorageManager`."""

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
        from storage.parquet_manager import infer_market_from_symbol  # noqa: PLC0415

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

    def enqueue_intraday_batch(
        self,
        symbol: str,
        timeframe: Timeframe,
        trading_day: date | str,
        bars: list[MarketBar],
        *,
        auto_flush_rows: int = 200,
    ) -> int:
        """
        Buffer intraday bars per `(symbol, timeframe, trading_day)` session so
        rapid incremental ticks coalesce into fewer atomic Parquet partition writes.
        """
        if not bars:
            return 0
        day_str = (
            trading_day.isoformat()
            if isinstance(trading_day, date)
            else str(trading_day).strip()[:10]
        )
        key = (validate_symbol(symbol), timeframe, day_str)
        with self._locks_guard:
            buf: dict[tuple[str, Timeframe, str], list[MarketBar]] = getattr(
                self, "_intraday_batch_buf", {}
            )
            if not hasattr(self, "_intraday_batch_buf"):
                self._intraday_batch_buf = buf
            existing = buf.setdefault(key, [])
            existing.extend(bars)
            buffered_len = len(existing)
        if buffered_len >= max(1, int(auto_flush_rows)):
            self.flush_intraday_batches(target_key=key)
            return 0
        return buffered_len

    def flush_intraday_batches(
        self,
        *,
        target_key: tuple[str, Timeframe, str] | None = None,
    ) -> int:
        """Atomically flush buffered intraday session batches to `day=YYYY-MM-DD.parquet`."""
        from storage.parquet_manager import _bars_to_dataframe  # noqa: PLC0415

        with self._locks_guard:
            buf: dict[tuple[str, Timeframe, str], list[MarketBar]] | None = getattr(
                self, "_intraday_batch_buf", None
            )
            if not buf:
                return 0
            if target_key is not None:
                batch_items = {target_key: buf.pop(target_key)} if target_key in buf else {}
            else:
                batch_items = dict(buf)
                buf.clear()

        writes = 0
        for (sym, tf, day_str), bars in batch_items.items():
            if not bars:
                continue
            part_path = self.intraday_partition_path(sym, tf, day_str)
            new_df = _bars_to_dataframe(bars)
            with self._compaction_lock:
                if part_path.is_file():
                    prev_df = pl.read_parquet(part_path)
                    merged = (
                        pl.concat([prev_df, new_df], how="diagonal_relaxed")
                        .unique(subset=["ts"], keep="last")
                        .sort("ts")
                    )
                else:
                    merged = new_df.unique(subset=["ts"], keep="last").sort("ts")
                part_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = part_path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
                codec: Any = self.compression
                merged.write_parquet(tmp_path, compression=codec)
                os.replace(tmp_path, part_path)
                writes += 1
        return writes

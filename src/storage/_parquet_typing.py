"""Typing-only host base for Parquet storage mixins (`mypy --strict`, zero runtime cost)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import threading
    from datetime import datetime
    from pathlib import Path

    import polars as pl

    from core.entities import Market, Timeframe
    from storage.parquet_readers import _LegacyProductionAdapter

    class ParquetMixinBase:
        """Static contract provided by `ParquetStorageManager` and sibling mixins."""

        production_dir: Path
        staging_dir: Path
        quarantine_dir: Path
        parquet_dir: Path
        hot_dir: Path
        cold_dir: Path
        intraday_dir: Path
        hot_retention_days: int
        intraday_retention_days: int
        intraday_on_demand_only: bool
        cold_bucket_count: int
        compression: str
        _locks_guard: threading.Lock
        _compaction_lock: threading.RLock
        _file_ts_bounds: dict[Path, tuple[datetime, datetime]]
        _file_symbols: dict[Path, frozenset[str]]
        _legacy_adapter: _LegacyProductionAdapter

        def _dir_size_bytes(
            self, directory: Path, pattern: str = "*.parquet"
        ) -> tuple[int, int]: ...

        def _count_parquet_files_in(self, directory: Path) -> int: ...

        def _count_parquet_files(self) -> int: ...

        def _is_hdd_profile(self) -> bool: ...

        def bucket_for_symbol(self, symbol: str) -> int: ...

        def get_cold_bucket_path(
            self, market: Market, timeframe: Timeframe, year: int, bucket_id: int
        ) -> Path: ...

        def _atomic_write_df(
            self,
            df: pl.DataFrame,
            target_path: Path,
            *,
            compression: str | None = None,
        ) -> str: ...

        def _next_hot_filename(self, bar_day: str, suffix: str = "") -> str: ...

        def _drop_file_index(self, path: Path) -> None: ...

        def _collect_symbol_tier_files(
            self,
            symbol: str,
            timeframe: Timeframe,
            *,
            start: datetime | None = None,
            end: datetime | None = None,
        ) -> list[tuple[int, Path]]: ...

        def _file_may_match(
            self,
            path: Path,
            symbols: set[str] | frozenset[str],
            start: datetime | None,
            end: datetime | None,
        ) -> bool: ...

        def _get_symbol_lock(self, symbol: str, timeframe: Timeframe) -> threading.Lock: ...
else:
    class ParquetMixinBase:
        """Empty runtime base so MRO and initialization stay untouched."""


__all__ = ["ParquetMixinBase"]

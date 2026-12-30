"""
src/storage/composite_maintenance.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Compaction, intraday pruning, storage telemetry, and integrity/provenance mixin
extracted from `storage.composite_engine`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from core.entities import DataRevisionRecord, RawResponseArchive, Timeframe
from core.security import validate_symbol
from storage.parquet_manager import CompactionReport
from storage.read_cache import CACHE_PREFIX_OVERVIEW, CACHE_PREFIX_STORAGE

if TYPE_CHECKING:
    import asyncio
    from pathlib import Path

    from storage.intraday_store import IntradayHotStore
    from storage.parquet_manager import ParquetStorageManager
    from storage.sqlite_meta import SQLiteMetadataManager
    from storage.write_queue import SequentialWriteQueue

    class _CompositeMaintBase:
        _compact_lock: asyncio.Lock
        _last_compacted_at: str | None
        _quota_cached_bytes: int | None
        configured_io_profile: str
        effective_io_profile: str
        disk_quota_gb: float
        meta_db_path: Path
        raw_dir: Path
        data_root: Path
        parquet: ParquetStorageManager
        sqlite: SQLiteMetadataManager
        intraday_store: IntradayHotStore
        write_queue: SequentialWriteQueue

        async def _run_io(self, fn: Any, *args: Any, **kwargs: Any) -> Any: ...
        async def flush_writes(self) -> None: ...
        def bump_write_epoch(self) -> int: ...
else:
    class _CompositeMaintBase:
        pass


class CompositeMaintenanceMixin(_CompositeMaintBase):
    """Maintenance, stats, integrity, and provenance operations on `CompositeStorageEngine`."""

    async def compact_storage(self, *, force: bool = False) -> CompactionReport:
        """Drain queued writes and compact aged Hot Tier + Legacy Parquet files into Cold Tier."""
        async with self._compact_lock:
            await self.flush_writes()
            report: CompactionReport = await self._run_io(self.parquet.compact, force=force)
            if report.migrated_legacy_files > 0 or report.compacted_hot_files > 0:
                await self.sqlite.reconcile_with_disk(self.parquet)
            await self.sqlite.checkpoint_wal("PASSIVE")
            self._last_compacted_at = datetime.now(UTC).isoformat()
            self.bump_write_epoch()
            self._quota_cached_bytes = None
            self.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
            self.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
            return report

    def get_intraday_storage_summary(self) -> dict[str, Any]:
        """Return rolling intraday hot-zone storage metrics."""
        res: dict[str, Any] = self.intraday_store.get_stats()
        return res

    async def prune_expired_intraday(
        self,
        *,
        reference_day: date | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Prune expired intraday Parquet partitions outside retention/LRU quotas."""
        report: dict[str, Any] = await self._run_io(
            self.intraday_store.prune_expired,
            reference_day=reference_day,
            dry_run=dry_run,
        )
        if (report["deleted_files"] > 0 or report["trimmed_files"] > 0) and not dry_run:
            self.bump_write_epoch()
            self.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        return report

    async def get_storage_stats(self) -> dict[str, Any]:
        """Return tiered storage file counts, disk usage (MB), quota metrics, and queue state."""
        stats: dict[str, Any] = await self._run_io(
            self.parquet.get_storage_stats,
            meta_db_path=self.meta_db_path,
            raw_dir=self.raw_dir,
            models_dir=self.data_root / "models",
            intraday_dir=self.intraday_store.intraday_dir,
        )
        used_gb = float(stats["total_size_gb"])
        self._quota_cached_bytes = int(used_gb * (1024.0**3))
        quota_gb = float(self.disk_quota_gb)
        quota_pct = round((used_gb / quota_gb) * 100.0, 2) if quota_gb > 0 else 0.0
        intraday_stats = await self._run_io(self.intraday_store.get_stats)
        stats.update(
            {
                "io_profile": self.configured_io_profile,
                "effective_io_profile": self.effective_io_profile,
                "disk_quota_gb": quota_gb,
                "quota_usage_pct": quota_pct,
                "quota_exceeded": used_gb > quota_gb,
                "hot_retention_days": self.parquet.hot_retention_days,
                "cold_bucket_count": self.parquet.cold_bucket_count,
                "compression": self.parquet.compression,
                "queue_depth": self.write_queue.pending_count,
                "write_queue_running": self.write_queue.is_running,
                "last_compacted_at": self._last_compacted_at,
                "intraday": intraday_stats,
            }
        )
        return stats

    async def get_coverage(
        self,
        symbol: str,
        timeframe: Timeframe,
    ) -> tuple[datetime | None, datetime | None]:
        return await self.sqlite.get_coverage(validate_symbol(symbol), timeframe)

    async def verify_integrity(self, symbol: str, timeframe: Timeframe) -> bool:
        """Verify Parquet integrity off the event loop (STG-08)."""
        ok: bool = await self._run_io(
            self.parquet.verify_file_integrity, validate_symbol(symbol), timeframe
        )
        return ok

    async def reconcile_recovery(self) -> dict[str, int]:
        """Trigger automated reconciliation between SQLite metadata and physical Parquet files."""
        return await self.sqlite.reconcile_with_disk(self.parquet)

    async def record_raw_archive(self, archive: RawResponseArchive) -> None:
        """Persist a raw response provenance archive in SQLite."""
        await self.sqlite.insert_raw_response_archive(archive)

    async def get_raw_archives(self, symbol: str, limit: int = 50) -> list[RawResponseArchive]:
        """Retrieve raw response provenance records for a symbol."""
        return await self.sqlite.get_raw_response_archives(validate_symbol(symbol), limit)

    async def record_data_revision(self, record: DataRevisionRecord) -> None:
        """Persist a data revision record in SQLite."""
        await self.sqlite.insert_data_revision_record(record)

    async def get_data_revisions(self, symbol: str, limit: int = 50) -> list[DataRevisionRecord]:
        """Retrieve historical data revision records for a symbol."""
        return await self.sqlite.get_data_revision_records(validate_symbol(symbol), limit)


__all__ = ["CompositeMaintenanceMixin"]

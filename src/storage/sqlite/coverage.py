"""Domain repository mixin `SQLiteCoverageMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.entities import (
    AdjustmentEvent,
    AssetType,
    DataRevisionRecord,
    ListingStatus,
    Market,
    RawResponseArchive,
    Timeframe,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)
from core.market_profile import get_market_profile, infer_exchange_code, infer_listing_region
from core.security import validate_symbol
from storage.parquet_manager import (
    ParquetStorageManager,
    calculate_file_checksums,
    infer_market_from_symbol,
)
from storage.read_cache import (
    CACHE_PREFIX_OVERVIEW,
    CACHE_PREFIX_STORAGE,
)
from storage.sqlite._mixin_typing import SQLiteMixinBase
from storage.sqlite.connection import (
    BAR_COVERAGE_UPSERT_SQL,
)

logger = logging.getLogger(__name__)


class SQLiteCoverageMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def upsert_adjustment_events(self, events: list[AdjustmentEvent]) -> int:
        """Insert adjustment events ignoring existing duplicates."""
        if not events:
            return 0
        now_str = datetime.now(UTC).isoformat()
        records = [
            (
                ev.symbol,
                ev.ex_date.isoformat(),
                ev.cash_dividend,
                ev.bonus_ratio,
                ev.rights_ratio,
                ev.rights_price,
                ev.source_id,
                now_str,
            )
            for ev in events
        ]
        sql = """
            INSERT OR IGNORE INTO adjustment_events (
                symbol, ex_date, cash_dividend, bonus_ratio,
                rights_ratio, rights_price, source_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        async with self._write_section(), self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        return len(records)

    async def get_adjustment_events(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[AdjustmentEvent]:
        """Fetch adjustment events for `symbol` within [start, end]."""
        sql = """
            SELECT symbol, ex_date, cash_dividend, bonus_ratio,
                   rights_ratio, rights_price, source_id
            FROM adjustment_events
            WHERE symbol = ? AND ex_date >= ? AND ex_date <= ?
            ORDER BY ex_date ASC
        """
        rows = await self._fetch_all(
            sql, (symbol.upper().strip(), start.isoformat(), end.isoformat())
        )
        return [
            AdjustmentEvent(
                symbol=r[0],
                ex_date=datetime.fromisoformat(r[1]),
                cash_dividend=r[2],
                bonus_ratio=r[3],
                rights_ratio=r[4],
                rights_price=r[5],
                source_id=r[6],
            )
            for r in rows
        ]

    async def get_coverage_row_count(self, symbol: str, timeframe: Timeframe) -> int:
        """Return persisted `row_count` from `bar_coverage` for `(symbol, timeframe)` or 0."""
        sql = """
            SELECT row_count
            FROM bar_coverage
            WHERE symbol = ? AND timeframe = ?
            LIMIT 1;
        """
        row = await self._fetch_one(sql, (symbol.upper().strip(), timeframe.value))
        return int(row[0]) if row and row[0] is not None else 0

    async def update_coverage(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_date: datetime | None,
        end_date: datetime | None,
        row_count: int,
        file_path: Path,
        file_hash: str,
        quality_status: str = "PASS",
    ) -> None:
        """Update or insert bar coverage entry."""
        market = infer_market_from_symbol(symbol)
        now_str = datetime.now(UTC).isoformat()
        sql = """
            INSERT INTO bar_coverage (
                symbol, timeframe, market, start_date, end_date,
                row_count, file_path, file_hash, quality_status, last_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, timeframe) DO UPDATE SET
                start_date = excluded.start_date,
                end_date = excluded.end_date,
                row_count = excluded.row_count,
                file_path = CASE
                    WHEN excluded.file_hash = '' OR excluded.file_path = ''
                    THEN bar_coverage.file_path
                    ELSE excluded.file_path
                END,
                file_hash = CASE
                    WHEN excluded.file_hash = '' THEN bar_coverage.file_hash
                    ELSE excluded.file_hash
                END,
                quality_status = excluded.quality_status,
                last_updated_at = excluded.last_updated_at;
        """
        params = (
            symbol.upper().strip(),
            timeframe.value,
            market.value,
            start_date.isoformat() if start_date else None,
            end_date.isoformat() if end_date else None,
            row_count,
            str(file_path),
            file_hash,
            quality_status,
            now_str,
        )
        async with self._write_section(), self.conn.cursor() as cur:
            await cur.execute(sql, params)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)

    async def batch_upsert_coverage(self, entries: list[dict[str, Any]]) -> int:
        """Upsert multiple bar_coverage records inside a single SQLite batch transaction."""
        if not entries:
            return 0
        now_str = datetime.now(UTC).isoformat()
        rows: list[tuple[Any, ...]] = []
        for entry in entries:
            sym = str(entry["symbol"]).upper().strip()
            tf = entry["timeframe"]
            tf_str = tf.value if isinstance(tf, Timeframe) else str(tf)
            market = infer_market_from_symbol(sym)
            start_dt = entry.get("start_date")
            end_dt = entry.get("end_date")
            rows.append(
                (
                    sym,
                    tf_str,
                    market.value,
                    start_dt.isoformat() if isinstance(start_dt, datetime) else start_dt,
                    end_dt.isoformat() if isinstance(end_dt, datetime) else end_dt,
                    int(entry.get("row_count", 0)),
                    str(entry["file_path"]),
                    str(entry.get("file_hash", "")),
                    str(entry.get("quality_status", "PASS")),
                    now_str,
                )
            )
        async with self.batch_transaction(), self.conn.cursor() as cur:
            await cur.executemany(BAR_COVERAGE_UPSERT_SQL, rows)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        return len(rows)

    def sync_batch_commit_writes(
        self,
        coverage_entries: list[dict[str, Any]],
        revisions: list[DataRevisionRecord] | None = None,
        ensure_placeholders: bool = True,
    ) -> int:
        """
        Persist batched coverage, optional security placeholders, and data revisions
        in ONE synchronous SQLite transaction on the thread-local persistent connection.
        """
        if not coverage_entries and not revisions:
            return 0
        s_conn = self.get_sync_connection()
        now_str = datetime.now(UTC).isoformat()

        cov_sql = """
            INSERT INTO bar_coverage (
                symbol, timeframe, market, start_date, end_date,
                row_count, file_path, file_hash, quality_status, last_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, timeframe) DO UPDATE SET
                start_date = CASE
                    WHEN bar_coverage.start_date IS NULL THEN excluded.start_date
                    WHEN excluded.start_date IS NULL THEN bar_coverage.start_date
                    WHEN excluded.start_date < bar_coverage.start_date THEN excluded.start_date
                    ELSE bar_coverage.start_date
                END,
                end_date = CASE
                    WHEN bar_coverage.end_date IS NULL THEN excluded.end_date
                    WHEN excluded.end_date IS NULL THEN bar_coverage.end_date
                    WHEN excluded.end_date > bar_coverage.end_date THEN excluded.end_date
                    ELSE bar_coverage.end_date
                END,
                row_count = CASE
                    WHEN excluded.row_count > bar_coverage.row_count THEN excluded.row_count
                    ELSE bar_coverage.row_count
                END,
                file_path = CASE
                    WHEN excluded.file_hash = '' OR excluded.file_path = ''
                    THEN bar_coverage.file_path
                    ELSE excluded.file_path
                END,
                file_hash = CASE
                    WHEN excluded.file_hash = '' THEN bar_coverage.file_hash
                    ELSE excluded.file_hash
                END,
                quality_status = excluded.quality_status,
                last_updated_at = excluded.last_updated_at;
        """
        cov_sql_delta = """
            INSERT INTO bar_coverage (
                symbol, timeframe, market, start_date, end_date,
                row_count, file_path, file_hash, quality_status, last_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, timeframe) DO UPDATE SET
                start_date = CASE
                    WHEN bar_coverage.start_date IS NULL THEN excluded.start_date
                    WHEN excluded.start_date IS NULL THEN bar_coverage.start_date
                    WHEN excluded.start_date < bar_coverage.start_date THEN excluded.start_date
                    ELSE bar_coverage.start_date
                END,
                end_date = CASE
                    WHEN bar_coverage.end_date IS NULL THEN excluded.end_date
                    WHEN excluded.end_date IS NULL THEN bar_coverage.end_date
                    WHEN excluded.end_date > bar_coverage.end_date THEN excluded.end_date
                    ELSE bar_coverage.end_date
                END,
                row_count = bar_coverage.row_count + excluded.row_count,
                file_path = CASE
                    WHEN excluded.file_hash = '' OR excluded.file_path = ''
                    THEN bar_coverage.file_path
                    ELSE excluded.file_path
                END,
                file_hash = CASE
                    WHEN excluded.file_hash = '' THEN bar_coverage.file_hash
                    ELSE excluded.file_hash
                END,
                quality_status = excluded.quality_status,
                last_updated_at = excluded.last_updated_at;
        """
        sec_sql = """
            INSERT OR IGNORE INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status,
                listed_date, delisted_date, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?);
        """
        rev_sql = """
            INSERT INTO data_revision_audit (
                id, symbol, timeframe, revised_ts_count, sample_diffs,
                old_fingerprint, new_fingerprint, revised_at, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
        """

        cov_rows: list[tuple[Any, ...]] = []
        cov_delta_rows: list[tuple[Any, ...]] = []
        sec_rows: list[tuple[Any, ...]] = []
        seen_syms: set[str] = set()
        for entry in coverage_entries:
            sym = validate_symbol(str(entry["symbol"]))
            tf = entry["timeframe"]
            tf_str = tf.value if isinstance(tf, Timeframe) else str(tf)
            market = infer_market_from_symbol(sym)
            start_dt = entry.get("start_date")
            end_dt = entry.get("end_date")
            row_tuple = (
                sym,
                tf_str,
                market.value,
                start_dt.isoformat() if isinstance(start_dt, datetime) else start_dt,
                end_dt.isoformat() if isinstance(end_dt, datetime) else end_dt,
                int(entry.get("row_count", 0)),
                str(entry["file_path"]),
                str(entry.get("file_hash", "")),
                str(entry.get("quality_status", "PASS")),
                now_str,
            )
            if entry.get("row_count_is_delta"):
                cov_delta_rows.append(row_tuple)
            else:
                cov_rows.append(row_tuple)
            if ensure_placeholders and sym not in seen_syms:
                seen_syms.add(sym)
                resolved_region = infer_listing_region(sym, market.value)
                resolved_exchange = infer_exchange_code(sym)
                asset_type = (
                    AssetType.INDEX.value if market == Market.INDEX else AssetType.STOCK.value
                )
                currency = (
                    "HKD"
                    if market == Market.CN_HK
                    else (
                        get_market_profile(resolved_region).currency
                        if resolved_region != "CN"
                        else "CNY"
                    )
                )
                sec_rows.append(
                    (
                        sym,
                        sym,
                        infer_security_en_name(sym, sym),
                        compute_pinyin_initials(sym, sym),
                        infer_security_industry(sym),
                        market.value,
                        resolved_region,
                        resolved_exchange,
                        asset_type,
                        ListingStatus.LISTED.value,
                        currency,
                        now_str,
                    )
                )

        rev_rows: list[tuple[Any, ...]] = []
        for rec in revisions or ():
            rev_rows.append(
                (
                    rec.id,
                    rec.symbol,
                    rec.timeframe.value,
                    rec.revised_ts_count,
                    json.dumps(rec.sample_diffs),
                    rec.old_fingerprint,
                    rec.new_fingerprint,
                    rec.revised_at.isoformat(),
                    rec.reason,
                )
            )

        max_attempts = 5
        base_delay = 0.05
        for attempt in range(1, max_attempts + 1):
            try:
                if not s_conn.in_transaction:
                    s_conn.execute("BEGIN IMMEDIATE;")
                try:
                    if cov_rows:
                        s_conn.executemany(cov_sql, cov_rows)
                    if cov_delta_rows:
                        s_conn.executemany(cov_sql_delta, cov_delta_rows)
                    if sec_rows:
                        s_conn.executemany(sec_sql, sec_rows)
                    if rev_rows:
                        s_conn.executemany(rev_sql, rev_rows)
                    s_conn.commit()
                except Exception:
                    if s_conn.in_transaction:
                        with contextlib.suppress(Exception):
                            s_conn.rollback()
                    raise
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                is_lock_err = "locked" in msg or "busy" in msg
                if not is_lock_err or attempt >= max_attempts:
                    raise
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    "SQLite busy/locked in sync_batch_commit_writes (attempt %d/%d); "
                    "retrying in %.2fs: %s",
                    attempt,
                    max_attempts,
                    delay,
                    exc,
                )
                time.sleep(delay)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        return len(cov_rows) + len(cov_delta_rows)

    def sync_get_adjustment_events(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[AdjustmentEvent]:
        """Thread-safe synchronous adjustment lookup using the persistent thread-local pool."""
        s_conn = self.get_sync_connection()
        sql = """
            SELECT symbol, ex_date, cash_dividend, bonus_ratio,
                   rights_ratio, rights_price, source_id
            FROM adjustment_events
            WHERE symbol = ? AND ex_date >= ? AND ex_date <= ?
            ORDER BY ex_date ASC
        """
        rows = s_conn.execute(
            sql, (symbol.upper().strip(), start.isoformat(), end.isoformat())
        ).fetchall()
        return [
            AdjustmentEvent(
                symbol=r[0],
                ex_date=datetime.fromisoformat(r[1]),
                cash_dividend=r[2],
                bonus_ratio=r[3],
                rights_ratio=r[4],
                rights_price=r[5],
                source_id=r[6],
            )
            for r in rows
        ]

    async def get_coverage(
        self,
        symbol: str,
        timeframe: Timeframe,
    ) -> tuple[datetime | None, datetime | None]:
        """Return (earliest, latest) timestamp recorded in SQLite."""
        import time  # noqa: PLC0415

        from core.metrics import get_metrics_registry  # noqa: PLC0415

        t0 = time.perf_counter()
        try:
            sql = "SELECT start_date, end_date FROM bar_coverage WHERE symbol = ? AND timeframe = ?"
            row = await self._fetch_one(sql, (symbol.upper().strip(), timeframe.value))
            if not row or not row[0] or not row[1]:
                return None, None
            return datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1])
        finally:
            get_metrics_registry().observe_latency(
                "storage.sqlite_query_ms", (time.perf_counter() - t0) * 1000.0
            )

    async def get_coverage_map(self, timeframe: str = "1d") -> dict[str, dict[str, Any]]:
        """Fetch latest coverage windows keyed by symbol for fast incremental preflight."""
        sql = """
        SELECT symbol, timeframe, market, start_date, end_date,
               row_count, file_path, quality_status, last_updated_at
        FROM bar_coverage
        WHERE timeframe = ?;
        """
        coverage: dict[str, dict[str, Any]] = {}
        rows = await self._fetch_all(sql, (timeframe,))
        for r in rows:
            coverage[str(r[0])] = {
                "symbol": r[0],
                "timeframe": r[1],
                "market": r[2],
                "start_date": r[3],
                "end_date": r[4],
                "row_count": int(r[5] or 0),
                "file_path": r[6],
                "quality_status": r[7],
                "last_updated_at": r[8],
            }
        return coverage

    async def get_storage_overview(self) -> dict[str, Any]:
        """Return lightweight local database counts & coverage horizon without scanning Parquet."""
        sec_row = await self._fetch_one("SELECT COUNT(*) FROM securities;")
        cov_row = await self._fetch_one(
            "SELECT COUNT(DISTINCT symbol), MAX(end_date) FROM bar_coverage;"
        )
        wl_row = await self._fetch_one("SELECT COUNT(*) FROM watchlist;")

        return {
            "cached_securities_count": int(sec_row[0]) if sec_row else 0,
            "covered_symbols_count": int(cov_row[0]) if cov_row and cov_row[0] else 0,
            "latest_bar_date": str(cov_row[1]) if cov_row and cov_row[1] else None,
            "watchlist_count": int(wl_row[0]) if wl_row else 0,
        }

    async def reconcile_with_disk(self, parquet_manager: ParquetStorageManager) -> dict[str, int]:
        """
        Two-phase disk reconciliation (`v0.10.2`):
        1. Off-loop lock-free scan of legacy `production_dir/*.parquet` + tiered files
           and checksum computation via `asyncio.to_thread`.
        2. Short atomic `batch_transaction()` calling `batch_upsert_coverage` and
           pruning orphaned `bar_coverage` rows.
        """
        def _scan_disk_phase() -> tuple[int, list[dict[str, Any]]]:
            import polars as pl

            cleaned = parquet_manager.cleanup_temp_files()
            entries: list[dict[str, Any]] = []
            for p in parquet_manager.production_dir.rglob("*.parquet"):
                symbol = p.stem.upper().strip()
                tf_str = p.parent.name
                try:
                    timeframe = Timeframe(tf_str)
                except ValueError:
                    timeframe = Timeframe.D1
                try:
                    df = pl.read_parquet(p)
                    row_count = len(df)
                    start_date: datetime | None = None
                    end_date: datetime | None = None
                    if row_count > 0:
                        min_val = df["ts"].min()
                        max_val = df["ts"].max()
                        if isinstance(min_val, datetime):
                            start_date = min_val
                        if isinstance(max_val, datetime):
                            end_date = max_val
                    _, file_hash = calculate_file_checksums(p)
                    entries.append(
                        {
                            "symbol": symbol,
                            "timeframe": timeframe,
                            "start_date": start_date,
                            "end_date": end_date,
                            "row_count": row_count,
                            "file_path": p,
                            "file_hash": file_hash,
                            "quality_status": "PASS",
                        }
                    )
                except Exception as e:
                    logger.warning("Error reading parquet file %s during reconciliation: %s", p, e)

            tier_scanner = getattr(parquet_manager, "iter_tiered_symbol_stats", None)
            if callable(tier_scanner):
                for stat in tier_scanner():
                    entries.append(
                        {
                            "symbol": stat["symbol"],
                            "timeframe": stat["timeframe"],
                            "start_date": stat["start_date"],
                            "end_date": stat["end_date"],
                            "row_count": stat["row_count"],
                            "file_path": stat["file_path"],
                            "file_hash": stat["file_hash"],
                            "quality_status": "PASS",
                        }
                    )
            return cleaned, entries

        cleaned_tmp, scanned_entries = await asyncio.to_thread(_scan_disk_phase)
        deleted_orphans_count = 0

        async with self.batch_transaction():
            if scanned_entries:
                await self.batch_upsert_coverage(scanned_entries)

            async with self.conn.execute(
                "SELECT symbol, timeframe, file_path FROM bar_coverage"
            ) as cur:
                records = await cur.fetchall()

        missing_keys: list[tuple[str, str, str]] = []
        for sym, tf, fpath in records:
            if not await asyncio.to_thread(Path(fpath).exists):
                missing_keys.append((sym, tf, str(fpath)))

        if missing_keys:
            async with self.batch_transaction():
                await self.conn.executemany(
                    "DELETE FROM bar_coverage WHERE symbol = ? AND timeframe = ? AND file_path = ?",
                    missing_keys,
                )
            deleted_orphans_count = len(missing_keys)

        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        return {
            "reconciled_files": len(scanned_entries),
            "deleted_orphans": deleted_orphans_count,
            "cleaned_temp_files": cleaned_tmp,
        }

    async def insert_raw_response_archive(self, archive: RawResponseArchive) -> None:
        """Persist a raw external response provenance archive record."""
        sql = """
        INSERT INTO raw_response_audit (
            id, provider_name, source_interface, request_ts, request_params,
            response_status, response_ts, raw_response_hash, normalized_data_hash,
            symbol, market, row_count, raw_payload_path, transformation_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        params = (
            archive.id,
            archive.provider_name,
            archive.source_interface,
            archive.request_ts.isoformat(),
            json.dumps(archive.request_params),
            archive.response_status,
            archive.response_ts.isoformat(),
            archive.raw_response_hash,
            archive.normalized_data_hash,
            archive.symbol,
            archive.market.value,
            archive.row_count,
            archive.raw_payload_path,
            archive.transformation_version,
        )
        async with self._write_section():
            await self.conn.execute(sql, params)

    async def get_raw_response_archives(
        self, symbol: str, limit: int = 50
    ) -> list[RawResponseArchive]:
        """Query raw response archive records for a symbol."""
        sql = """
        SELECT id, provider_name, source_interface, request_ts, request_params,
               response_status, response_ts, raw_response_hash, normalized_data_hash,
               symbol, market, row_count, raw_payload_path, transformation_version
        FROM raw_response_audit
        WHERE symbol = ?
        ORDER BY response_ts DESC
        LIMIT ?;
        """
        archives: list[RawResponseArchive] = []
        rows = await self._fetch_all(sql, (symbol, limit))
        for r in rows:
            archives.append(
                RawResponseArchive(
                    id=r[0],
                    provider_name=r[1],
                    source_interface=r[2],
                    request_ts=datetime.fromisoformat(r[3]),
                    request_params=json.loads(r[4]) if r[4] else {},
                    response_status=r[5],
                    response_ts=datetime.fromisoformat(r[6]),
                    raw_response_hash=r[7],
                    normalized_data_hash=r[8],
                    symbol=r[9],
                    market=Market(r[10]),
                    row_count=r[11],
                    raw_payload_path=r[12] or "",
                    transformation_version=r[13],
                )
            )
        return archives

    async def insert_data_revision_record(self, record: DataRevisionRecord) -> None:
        """Persist a historical data revision / retrospective update record."""
        sql = """
        INSERT INTO data_revision_audit (
            id, symbol, timeframe, revised_ts_count, sample_diffs,
            old_fingerprint, new_fingerprint, revised_at, reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        params = (
            record.id,
            record.symbol,
            record.timeframe.value,
            record.revised_ts_count,
            json.dumps(record.sample_diffs),
            record.old_fingerprint,
            record.new_fingerprint,
            record.revised_at.isoformat(),
            record.reason,
        )
        async with self._write_section():
            await self.conn.execute(sql, params)

    async def get_data_revision_records(
        self, symbol: str, limit: int = 50
    ) -> list[DataRevisionRecord]:
        """Query historical data revision audit records for a symbol."""
        sql = """
        SELECT id, symbol, timeframe, revised_ts_count, sample_diffs,
               old_fingerprint, new_fingerprint, revised_at, reason
        FROM data_revision_audit
        WHERE symbol = ?
        ORDER BY revised_at DESC
        LIMIT ?;
        """
        records: list[DataRevisionRecord] = []
        rows = await self._fetch_all(sql, (symbol, limit))
        for r in rows:
            records.append(
                DataRevisionRecord(
                    id=r[0],
                    symbol=r[1],
                    timeframe=Timeframe(r[2]),
                    revised_ts_count=r[3],
                    sample_diffs=json.loads(r[4]) if r[4] else [],
                    old_fingerprint=r[5],
                    new_fingerprint=r[6],
                    revised_at=datetime.fromisoformat(r[7]),
                    reason=r[8],
                )
            )
        return records

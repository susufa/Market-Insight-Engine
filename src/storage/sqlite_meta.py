"""
storage/sqlite_meta.py
~~~~~~~~~~~~~~~~~~~~~~
Asynchronous SQLite metadata and state management with WAL mode and
automated on-disk reconciliation recovery.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import aiosqlite

from acquisition.catalog_seed import (
    clean_security_display_name,
    get_builtin_seed_map,
    is_placeholder_security_name,
    load_builtin_catalog_seed,
    load_global_catalog_seed,
)
from config import get_settings
from core.entities import (
    AdjustmentEvent,
    AssetType,
    DataRevisionRecord,
    ListingStatus,
    Market,
    RawResponseArchive,
    Security,
    Timeframe,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)
from core.exceptions import StorageError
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
    CACHE_PREFIX_TASKS,
    ShortTTLCache,
)

logger = logging.getLogger(__name__)

LATEST_SCHEMA_VERSION: int = 7


async def _migrate_v1(conn: aiosqlite.Connection) -> None:
    """Version 1 baseline: create the 7 core market, audit, and acquisition tables."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS securities (
                symbol TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                market TEXT NOT NULL,
                asset_type TEXT NOT NULL,
                listing_status TEXT NOT NULL,
                listed_date TEXT,
                delisted_date TEXT,
                currency TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS adjustment_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ex_date TEXT NOT NULL,
                cash_dividend REAL NOT NULL,
                bonus_ratio REAL NOT NULL,
                rights_ratio REAL NOT NULL,
                rights_price REAL NOT NULL,
                source_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(symbol, ex_date, cash_dividend, bonus_ratio)
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS bar_coverage (
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                market TEXT NOT NULL,
                start_date TEXT,
                end_date TEXT,
                row_count INTEGER NOT NULL DEFAULT 0,
                file_path TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                quality_status TEXT NOT NULL,
                last_updated_at TEXT NOT NULL,
                PRIMARY KEY (symbol, timeframe)
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS raw_response_audit (
                id TEXT PRIMARY KEY,
                provider_name TEXT NOT NULL,
                source_interface TEXT NOT NULL,
                request_ts TEXT NOT NULL,
                request_params TEXT NOT NULL,
                response_status TEXT NOT NULL,
                response_ts TEXT NOT NULL,
                raw_response_hash TEXT NOT NULL,
                normalized_data_hash TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                raw_payload_path TEXT,
                transformation_version TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS data_revision_audit (
                id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                revised_ts_count INTEGER NOT NULL,
                sample_diffs TEXT NOT NULL,
                old_fingerprint TEXT NOT NULL,
                new_fingerprint TEXT NOT NULL,
                revised_at TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acquisition_tasks (
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                symbols_json TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                total_symbols INTEGER NOT NULL,
                completed_symbols INTEGER NOT NULL DEFAULT 0,
                failed_symbols INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                last_heartbeat_at TEXT,
                error_message TEXT,
                params_json TEXT
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acquisition_task_items (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                status TEXT NOT NULL,
                row_count INTEGER DEFAULT 0,
                provider_used TEXT,
                source_interface TEXT,
                execution_latency_ms REAL,
                error_message TEXT,
                started_at TEXT,
                finished_at TEXT,
                FOREIGN KEY(task_id) REFERENCES acquisition_tasks(task_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_adj_symbol ON adjustment_events(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_audit_symbol ON raw_response_audit(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_audit_hash "
            "ON raw_response_audit(raw_response_hash);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_rev_audit_symbol ON data_revision_audit(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_task_status ON acquisition_tasks(status);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_task_heartbeat "
            "ON acquisition_tasks(last_heartbeat_at);"
        )
        await cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_acq_item_task_symbol "
            "ON acquisition_task_items(task_id, symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_item_status ON acquisition_task_items(status);"
        )


async def _migrate_v2(conn: aiosqlite.Connection) -> None:
    """Version 2 extension: watchlist, prediction_tasks, sector_constituents, trading_calendar."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS watchlist (
                symbol TEXT PRIMARY KEY,
                note TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_watchlist_sort ON watchlist(sort_order, created_at);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS prediction_tasks (
                task_id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                symbol TEXT NOT NULL,
                model_name TEXT NOT NULL,
                horizon INTEGER NOT NULL,
                status TEXT NOT NULL,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                worker_active INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                error TEXT,
                result_json TEXT
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_tasks_status ON prediction_tasks(status);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_tasks_symbol ON prediction_tasks(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_tasks_created ON prediction_tasks(created_at);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sector_constituents (
                sector_name TEXT NOT NULL,
                symbol TEXT NOT NULL,
                security_name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (sector_name, symbol)
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_sector_const_symbol ON sector_constituents(symbol);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS trading_calendar (
                market TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                is_open INTEGER NOT NULL,
                holiday_name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (market, trade_date)
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_trading_cal_market_open "
            "ON trading_calendar(market, is_open);"
        )


async def _ensure_column(
    conn: aiosqlite.Connection,
    table_name: str,
    col_name: str,
    col_def: str,
) -> None:
    """Safely add a column to an existing SQLite table if not already present."""
    async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
        rows = await cur.fetchall()
    existing = {str(r[1]) for r in rows}
    if col_name not in existing:
        await conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def};")


async def _migrate_v3(conn: aiosqlite.Connection) -> None:
    """Version 3 extension: checkpoints, enriched securities, and task device fields."""
    await _ensure_column(conn, "securities", "en_name", "TEXT NOT NULL DEFAULT ''")
    await _ensure_column(conn, "securities", "pinyin_initials", "TEXT NOT NULL DEFAULT ''")
    await _ensure_column(conn, "securities", "industry", "TEXT NOT NULL DEFAULT ''")

    await _ensure_column(
        conn, "acquisition_tasks", "task_type", "TEXT NOT NULL DEFAULT 'acquisition'"
    )
    await _ensure_column(
        conn, "acquisition_tasks", "compute_device", "TEXT NOT NULL DEFAULT 'auto'"
    )
    await _ensure_column(
        conn, "prediction_tasks", "task_type", "TEXT NOT NULL DEFAULT 'prediction'"
    )
    await _ensure_column(
        conn, "prediction_tasks", "compute_device", "TEXT NOT NULL DEFAULT 'auto'"
    )

    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acquisition_checkpoints (
                task_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                fetched_rows INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (task_id, symbol),
                FOREIGN KEY(task_id) REFERENCES acquisition_tasks(task_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_chk_task_status "
            "ON acquisition_checkpoints(task_id, status);"
        )


async def _migrate_v4(conn: aiosqlite.Connection) -> None:
    """Version 4 extension: reserve `model_registry` metadata table for 0.5.x ML lifecycle."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS model_registry (
                model_id TEXT PRIMARY KEY,
                symbol TEXT,
                model_name TEXT NOT NULL,
                model_version TEXT NOT NULL,
                horizon INTEGER NOT NULL,
                timeframe TEXT DEFAULT '1d',
                artifact_path TEXT NOT NULL,
                metrics_json TEXT,
                status TEXT DEFAULT 'ready',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_model_registry_lookup "
            "ON model_registry(symbol, model_name, horizon);"
        )


async def _migrate_v5(conn: aiosqlite.Connection) -> None:
    """Version 5 extension: add `region`, `exchange`, composite index & currency backfill."""
    async with conn.execute("PRAGMA table_info(securities);") as cur:
        cols_info = await cur.fetchall()
    existing_cols = {str(r[1]) for r in cols_info}

    async with conn.cursor() as cur:
        if "region" not in existing_cols:
            await cur.execute(
                "ALTER TABLE securities ADD COLUMN region TEXT NOT NULL DEFAULT 'CN';"
            )
        if "exchange" not in existing_cols:
            await cur.execute(
                "ALTER TABLE securities ADD COLUMN exchange TEXT NOT NULL DEFAULT '';"
            )

        async with conn.execute("SELECT symbol, market, currency FROM securities;") as read_cur:
            existing_rows = await read_cur.fetchall()

        updates: list[tuple[str, str, str, str]] = []
        for sym_raw, market_raw, currency_raw in existing_rows:
            sym = str(sym_raw or "").upper().strip()
            mkt = str(market_raw or "").strip()
            region = infer_listing_region(sym, mkt)
            exchange = infer_exchange_code(sym)
            cur_ccy = str(currency_raw or "").strip().upper()
            resolved_ccy = cur_ccy
            if not resolved_ccy:
                resolved_ccy = get_market_profile(region).currency
            elif region == "CN" and mkt == "CN_HK":
                resolved_ccy = "HKD"
            elif region != "CN" and resolved_ccy == "CNY":
                resolved_ccy = get_market_profile(region).currency
            updates.append((region, exchange, resolved_ccy, sym))

        if updates:
            await cur.executemany(
                "UPDATE securities SET region = ?, exchange = ?, currency = ? WHERE symbol = ?;",
                updates,
            )

        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_securities_region_symbol "
            "ON securities(region, symbol);"
        )


async def _migrate_v6(conn: aiosqlite.Connection) -> None:
    """Version 6 extension: expand `model_registry` and add `ml_training_tasks`."""
    async with conn.execute("PRAGMA table_info(model_registry);") as cur:
        cols_info = await cur.fetchall()
    existing_cols = {str(r[1]) for r in cols_info}

    async with conn.cursor() as cur:
        if "model_family" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN model_family TEXT DEFAULT 'ridge';"
            )
        if "feature_schema_version" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry "
                "ADD COLUMN feature_schema_version TEXT DEFAULT '0.6.5.v1';"
            )
        if "sha256" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN sha256 TEXT DEFAULT '';"
            )
        if "file_size_bytes" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN file_size_bytes INTEGER DEFAULT 0;"
            )
        if "is_default" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0;"
            )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_model_registry_default "
            "ON model_registry(symbol, horizon, is_default);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ml_training_tasks (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL DEFAULT 'training',
                symbol TEXT NOT NULL,
                horizons_json TEXT NOT NULL,
                model_family TEXT NOT NULL DEFAULT 'lgbm',
                status TEXT NOT NULL DEFAULT 'queued',
                stage TEXT NOT NULL DEFAULT 'queued',
                progress_pct INTEGER NOT NULL DEFAULT 0,
                stage_timings_json TEXT,
                set_as_default INTEGER NOT NULL DEFAULT 1,
                results_json TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ml_training_tasks_created "
            "ON ml_training_tasks(created_at DESC);"
        )


async def _migrate_v7(conn: aiosqlite.Connection) -> None:
    """Version 7 extension: add `ml_arena_runs` leaderboard & fairness snapshot table."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ml_arena_runs (
                arena_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                horizon INTEGER NOT NULL,
                window_start TEXT NOT NULL,
                window_end TEXT NOT NULL,
                oos_sample_count INTEGER NOT NULL,
                fold_count INTEGER NOT NULL,
                oos_dates_hash TEXT NOT NULL,
                champion_model_id TEXT,
                champion_family TEXT,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ml_arena_runs_lookup "
            "ON ml_arena_runs(symbol, horizon, created_at DESC);"
        )


MIGRATIONS: tuple[tuple[int, Callable[[aiosqlite.Connection], Awaitable[None]]], ...] = (
    (1, _migrate_v1),
    (2, _migrate_v2),
    (3, _migrate_v3),
    (4, _migrate_v4),
    (5, _migrate_v5),
    (6, _migrate_v6),
    (7, _migrate_v7),
)


class SQLiteMetadataManager:
    """Manages securities, adjustment events, and coverage metadata in SQLite."""

    def __init__(
        self,
        db_path: Path,
        *,
        cache_mb: int | None = None,
        busy_timeout_ms: int = 10000,
        wal_autocheckpoint: int = 1000,
    ) -> None:
        settings = get_settings()
        self.db_path = db_path
        raw_cache_mb = cache_mb if cache_mb is not None else settings.storage_sqlite_cache_mb
        self.cache_mb = max(4, int(raw_cache_mb))
        self.busy_timeout_ms = max(1000, int(busy_timeout_ms))
        self.wal_autocheckpoint = max(100, int(wal_autocheckpoint))
        self._conn: aiosqlite.Connection | None = None
        self._in_batch: int = 0
        self._lock_guard = threading.Lock()
        self._async_write_locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Lock
        ] = weakref.WeakKeyDictionary()
        self._sync_local = threading.local()
        self._sync_conns_lock = threading.Lock()
        self._sync_conns: dict[int, sqlite3.Connection] = {}
        self.read_cache = ShortTTLCache(default_ttl=30.0)
        self._catalog_bootstrapped: bool = False

    def _get_write_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._lock_guard:
            lock = self._async_write_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._async_write_locks[loop] = lock
            return lock

    def _pragma_statements(self) -> tuple[str, ...]:
        cache_kb = self.cache_mb * 1024
        return (
            "PRAGMA journal_mode = WAL;",
            "PRAGMA synchronous = NORMAL;",
            "PRAGMA temp_store = MEMORY;",
            f"PRAGMA cache_size = -{cache_kb};",
            f"PRAGMA busy_timeout = {self.busy_timeout_ms};",
            f"PRAGMA wal_autocheckpoint = {self.wal_autocheckpoint};",
            "PRAGMA foreign_keys = ON;",
        )

    def get_sync_connection(self) -> sqlite3.Connection:
        """Return a thread-local persistent SQLite connection with HDD/WAL PRAGMAs."""
        tid = threading.get_ident()
        conn: sqlite3.Connection | None = getattr(self._sync_local, "conn", None)
        db_key: Path | None = getattr(self._sync_local, "db_path", None)
        if conn is not None and db_key == self.db_path:
            return conn
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        new_conn = sqlite3.connect(
            self.db_path,
            timeout=self.busy_timeout_ms / 1000.0,
            check_same_thread=False,
        )
        for stmt in self._pragma_statements():
            new_conn.execute(stmt)
        self._sync_local.conn = new_conn
        self._sync_local.db_path = self.db_path
        with self._sync_conns_lock:
            self._sync_conns[tid] = new_conn
        return new_conn

    async def connect(self) -> None:
        """Establish persistent async connection, apply HDD/WAL PRAGMAs, and migrate schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(
            self.db_path,
            timeout=self.busy_timeout_ms / 1000.0,
        )
        for stmt in self._pragma_statements():
            await self._conn.execute(stmt)
        await self._init_schema()

    async def checkpoint_wal(self, mode: Literal["PASSIVE", "TRUNCATE"] = "PASSIVE") -> None:
        """Checkpoint SQLite WAL frames cleanly without blocking readers."""
        if self._conn is None:
            return
        safe_mode = "TRUNCATE" if mode == "TRUNCATE" else "PASSIVE"
        with contextlib.suppress(Exception):
            await self._conn.execute(f"PRAGMA wal_checkpoint({safe_mode});")

    async def close(self) -> None:
        """Run safe WAL checkpoint and close async + thread-local sync connections."""
        with self._sync_conns_lock:
            conns = list(self._sync_conns.values())
            self._sync_conns.clear()
        for s_conn in conns:
            with contextlib.suppress(Exception):
                s_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            with contextlib.suppress(Exception):
                s_conn.close()
        self._sync_local = threading.local()

        if self._conn is not None:
            await self.checkpoint_wal("PASSIVE")
            await self._conn.close()
            self._conn = None
        self.read_cache.clear()

    async def _maybe_commit(self) -> None:
        """Commit immediately unless inside a batched transaction context."""
        if self._in_batch == 0:
            await self.conn.commit()

    @contextlib.asynccontextmanager
    async def batch_transaction(self) -> AsyncIterator[None]:
        """Group multiple metadata writes into a single ACID SQLite transaction."""
        async with self._get_write_lock():
            outermost = self._in_batch == 0
            if outermost and not self.conn.in_transaction:
                await self.conn.execute("BEGIN;")
            self._in_batch += 1
            try:
                yield
            except Exception:
                self._in_batch -= 1
                if outermost:
                    with contextlib.suppress(Exception):
                        await self.conn.rollback()
                raise
            else:
                self._in_batch -= 1
                if outermost:
                    await self.conn.commit()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database connection is not open. Call connect() first.")
        return self._conn

    async def get_schema_version(self) -> int:
        """Return the current SQLite PRAGMA user_version integer."""
        async with self.conn.execute("PRAGMA user_version;") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0

    async def _init_schema(self) -> None:
        """Run forward PRAGMA user_version migrations atomically with downgrade protection."""
        current_version = await self.get_schema_version()
        if current_version > LATEST_SCHEMA_VERSION:
            raise StorageError(
                f"Local SQLite schema version ({current_version}) is newer than supported "
                f"version ({LATEST_SCHEMA_VERSION}). Refusing to downgrade."
            )
        if current_version == LATEST_SCHEMA_VERSION:
            return

        for target_version, migration_fn in MIGRATIONS:
            if target_version <= current_version:
                continue
            try:
                if not self.conn.in_transaction:
                    await self.conn.execute("BEGIN;")
                await migration_fn(self.conn)
                await self.conn.execute(f"PRAGMA user_version = {int(target_version)};")
                await self.conn.commit()
                current_version = target_version
                logger.info("Applied SQLite schema migration to v%d", target_version)
            except Exception as exc:
                with contextlib.suppress(Exception):
                    await self.conn.rollback()
                raise StorageError(
                    f"SQLite schema migration to v{target_version} failed: {exc}"
                ) from exc

    # ------------------------------------------------------------------ #
    # Securities
    # ------------------------------------------------------------------ #

    async def upsert_securities(self, securities: list[Security]) -> int:
        """Insert or update securities while protecting real names from placeholders."""
        if not securities:
            return 0
        now_str = datetime.now(UTC).isoformat()
        seed_map = get_builtin_seed_map()
        records = []
        for s in securities:
            clean_sym = s.symbol.upper().strip()
            seed_entry = seed_map.get(clean_sym)
            resolved_name = clean_security_display_name(s.name, clean_sym)
            if is_placeholder_security_name(clean_sym, resolved_name) and seed_entry is not None:
                resolved_name = seed_entry.name
            if not resolved_name:
                resolved_name = clean_sym

            resolved_en = (
                s.en_name
                or (seed_entry.en_name if seed_entry else "")
                or infer_security_en_name(resolved_name, clean_sym)
            )
            resolved_py = (
                s.pinyin_initials
                or (seed_entry.pinyin_initials if seed_entry else "")
                or compute_pinyin_initials(resolved_name, clean_sym)
            )
            resolved_ind = (
                s.industry
                or (seed_entry.industry if seed_entry else "")
                or infer_security_industry(clean_sym)
            )
            resolved_region = (
                getattr(s, "region", "") or infer_listing_region(clean_sym, s.market.value)
            ).upper()
            resolved_exchange = (
                getattr(s, "exchange", "") or infer_exchange_code(clean_sym)
            ).upper()
            records.append(
                (
                    clean_sym,
                    resolved_name,
                    resolved_en,
                    resolved_py,
                    resolved_ind,
                    s.market.value,
                    resolved_region,
                    resolved_exchange,
                    s.asset_type.value,
                    s.listing_status.value,
                    s.listed_date.isoformat() if s.listed_date else None,
                    s.delisted_date.isoformat() if s.delisted_date else None,
                    s.currency,
                    now_str,
                )
            )

        sql = """
            INSERT INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status,
                listed_date, delisted_date, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                name = CASE
                    WHEN TRIM(excluded.name) = ''
                      OR UPPER(TRIM(excluded.name)) = UPPER(securities.symbol)
                      OR UPPER(TRIM(excluded.name)) = UPPER(
                            SUBSTR(securities.symbol, 1, INSTR(securities.symbol || '.', '.') - 1)
                         )
                    THEN CASE
                        WHEN TRIM(securities.name) != '' THEN securities.name
                        ELSE excluded.name
                    END
                    ELSE excluded.name
                END,
                en_name = CASE
                    WHEN excluded.en_name != '' THEN excluded.en_name
                    ELSE securities.en_name
                END,
                pinyin_initials = CASE
                    WHEN excluded.pinyin_initials != '' THEN excluded.pinyin_initials
                    ELSE securities.pinyin_initials
                END,
                industry = CASE
                    WHEN excluded.industry != '' THEN excluded.industry
                    ELSE securities.industry
                END,
                market = excluded.market,
                region = excluded.region,
                exchange = excluded.exchange,
                asset_type = excluded.asset_type,
                listing_status = excluded.listing_status,
                listed_date = COALESCE(excluded.listed_date, securities.listed_date),
                delisted_date = COALESCE(excluded.delisted_date, securities.delisted_date),
                currency = excluded.currency,
                updated_at = excluded.updated_at;
        """
        async with self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        await self._maybe_commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self._catalog_bootstrapped = False
        return len(records)

    async def repair_placeholder_securities(self) -> int:
        """Scan existing `securities` rows and backfill real Chinese names for placeholder rows."""
        seed_map = get_builtin_seed_map()
        if not seed_map:
            return 0
        async with self.conn.execute(
            "SELECT symbol, name, en_name, pinyin_initials, industry FROM securities;"
        ) as cur:
            rows = await cur.fetchall()

        now_str = datetime.now(UTC).isoformat()
        updates: list[tuple[str, str, str, str, str, str]] = []
        for sym_raw, name_raw, en_raw, py_raw, ind_raw in rows:
            sym = str(sym_raw).upper().strip()
            seed = seed_map.get(sym)
            cur_name = str(name_raw or "").strip()
            needs_name = is_placeholder_security_name(sym, cur_name)
            cleaned_cur = clean_security_display_name(cur_name, sym)
            name_has_dirty_ws = bool(cleaned_cur and cleaned_cur != cur_name)

            new_name = cur_name
            if needs_name and seed is not None:
                new_name = seed.name
            elif name_has_dirty_ws:
                new_name = cleaned_cur

            new_en = str(en_raw or "").strip() or (seed.en_name if seed else "")
            new_py = str(py_raw or "").strip() or (
                seed.pinyin_initials if seed else compute_pinyin_initials(new_name or sym, sym)
            )
            new_ind = str(ind_raw or "").strip() or (seed.industry if seed else "")

            if (
                new_name != cur_name
                or new_en != str(en_raw or "")
                or new_py != str(py_raw or "")
                or new_ind != str(ind_raw or "")
            ):
                updates.append((new_name or sym, new_en, new_py, new_ind, now_str, sym))

        if not updates:
            return 0

        async with self.conn.cursor() as cur:
            await cur.executemany(
                """
                UPDATE securities
                SET name = ?, en_name = ?, pinyin_initials = ?, industry = ?, updated_at = ?
                WHERE symbol = ?;
                """,
                updates,
            )
        await self._maybe_commit()
        if updates:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return len(updates)

    async def seed_builtin_catalog_if_sparse(self, *, min_threshold: int = 50) -> int:
        """Seed full-market CN + global HK/US catalog on cold start or upgrade."""
        async with self.conn.execute("SELECT COUNT(*) FROM securities;") as cur:
            row = await cur.fetchone()
        count = int(row[0]) if row else 0
        if count < min_threshold:
            seed_items = list(load_builtin_catalog_seed())
            if not seed_items:
                return 0
            written = await self.upsert_securities(seed_items)
            await self.repair_placeholder_securities()
            return written

        global_items = load_global_catalog_seed()
        if not global_items:
            return 0
        sql_existing = (
            "SELECT symbol FROM securities "
            "WHERE region IN ('HK', 'US', 'TW', 'JP', 'KR') OR market = 'INDEX';"
        )
        async with self.conn.execute(sql_existing) as cur:
            existing_rows = await cur.fetchall()
        existing_syms = {str(r[0]).upper().strip() for r in existing_rows}
        missing = [s for s in global_items if s.symbol not in existing_syms]
        if not missing:
            return 0
        return await self.upsert_securities(missing)

    async def get_security(self, symbol: str) -> Security | None:
        """Fetch Security record by canonical symbol."""
        sql = """
            SELECT symbol, name, en_name, pinyin_initials, industry,
                   market, region, exchange, asset_type, listing_status,
                   listed_date, delisted_date, currency
            FROM securities WHERE symbol = ?
        """
        async with self.conn.execute(sql, (symbol.upper().strip(),)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            return Security(
                symbol=row[0],
                name=row[1],
                en_name=row[2] or "",
                pinyin_initials=row[3] or "",
                industry=row[4] or "",
                market=Market(row[5]),
                region=row[6] or infer_listing_region(row[0], row[5]),
                exchange=row[7] or infer_exchange_code(row[0]),
                asset_type=AssetType(row[8]),
                listing_status=ListingStatus(row[9]),
                listed_date=datetime.fromisoformat(row[10]) if row[10] else None,
                delisted_date=datetime.fromisoformat(row[11]) if row[11] else None,
                currency=row[12],
            )

    async def ensure_security_placeholder(
        self, symbol: str, market: Market | None = None
    ) -> bool:
        """
        Insert a minimal security row for `symbol` if missing from `securities`.

        Uses INSERT OR IGNORE so existing enriched names (e.g. from AKShare master list)
        are never overwritten when bars are written later.
        """
        clean_symbol = validate_symbol(symbol)
        resolved_market = market or infer_market_from_symbol(clean_symbol)
        resolved_region = infer_listing_region(clean_symbol, resolved_market.value)
        resolved_exchange = infer_exchange_code(clean_symbol)
        asset_type = (
            AssetType.INDEX.value if resolved_market == Market.INDEX else AssetType.STOCK.value
        )
        currency = (
            "HKD"
            if resolved_market == Market.CN_HK
            else (
                get_market_profile(resolved_region).currency
                if resolved_region != "CN"
                else "CNY"
            )
        )
        now_str = datetime.now(UTC).isoformat()
        en_name = infer_security_en_name(clean_symbol, clean_symbol)
        pinyin = compute_pinyin_initials(clean_symbol, clean_symbol)
        industry = infer_security_industry(clean_symbol)

        sql = """
            INSERT OR IGNORE INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status,
                listed_date, delisted_date, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?);
        """
        async with self.conn.cursor() as cur:
            await cur.execute(
                sql,
                (
                    clean_symbol,
                    clean_symbol,
                    en_name,
                    pinyin,
                    industry,
                    resolved_market.value,
                    resolved_region,
                    resolved_exchange,
                    asset_type,
                    ListingStatus.LISTED.value,
                    currency,
                    now_str,
                ),
            )
            inserted = bool(cur.rowcount and cur.rowcount > 0)
        if inserted:
            await self._maybe_commit()
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return inserted

    async def sync_securities_from_coverage(self) -> int:
        """Backfill missing `securities` placeholder rows from existing `bar_coverage` data."""
        sql_missing = """
            SELECT DISTINCT bc.symbol, bc.market
            FROM bar_coverage AS bc
            LEFT JOIN securities AS s ON s.symbol = bc.symbol
            WHERE s.symbol IS NULL;
        """
        async with self.conn.execute(sql_missing) as cur:
            missing_rows = await cur.fetchall()

        if not missing_rows:
            return 0

        now_str = datetime.now(UTC).isoformat()
        records: list[tuple[str, str, str, str, str, str, str, str, str, str, str, str]] = []
        seen: set[str] = set()
        for raw_symbol, raw_market in missing_rows:
            try:
                clean_symbol = validate_symbol(str(raw_symbol))
            except Exception:
                continue
            if clean_symbol in seen:
                continue
            seen.add(clean_symbol)
            try:
                resolved_market = Market(str(raw_market))
            except Exception:
                resolved_market = infer_market_from_symbol(clean_symbol)
            resolved_region = infer_listing_region(clean_symbol, resolved_market.value)
            resolved_exchange = infer_exchange_code(clean_symbol)
            asset_type = (
                AssetType.INDEX.value if resolved_market == Market.INDEX else AssetType.STOCK.value
            )
            currency = (
                "HKD"
                if resolved_market == Market.CN_HK
                else (
                    get_market_profile(resolved_region).currency
                    if resolved_region != "CN"
                    else "CNY"
                )
            )
            records.append(
                (
                    clean_symbol,
                    clean_symbol,
                    infer_security_en_name(clean_symbol, clean_symbol),
                    compute_pinyin_initials(clean_symbol, clean_symbol),
                    infer_security_industry(clean_symbol),
                    resolved_market.value,
                    resolved_region,
                    resolved_exchange,
                    asset_type,
                    ListingStatus.LISTED.value,
                    currency,
                    now_str,
                )
            )

        if not records:
            return 0

        sql_insert = """
            INSERT OR IGNORE INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status,
                listed_date, delisted_date, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?);
        """
        async with self.conn.cursor() as cur:
            await cur.executemany(sql_insert, records)
            inserted_count = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        await self.conn.commit()
        if inserted_count > 0:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return inserted_count

    # ------------------------------------------------------------------ #
    # Adjustment Events
    # ------------------------------------------------------------------ #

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
        async with self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        await self._maybe_commit()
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
        async with self.conn.execute(
            sql, (symbol.upper().strip(), start.isoformat(), end.isoformat())
        ) as cur:
            rows = await cur.fetchall()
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

    # ------------------------------------------------------------------ #
    # Coverage & State
    # ------------------------------------------------------------------ #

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
                file_path = excluded.file_path,
                file_hash = excluded.file_hash,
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
        async with self.conn.cursor() as cur:
            await cur.execute(sql, params)
        await self._maybe_commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)

    async def batch_upsert_coverage(self, entries: list[dict[str, Any]]) -> int:
        """Upsert multiple bar_coverage records inside a single SQLite batch transaction."""
        if not entries:
            return 0
        now_str = datetime.now(UTC).isoformat()
        sql = """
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
                row_count = MAX(bar_coverage.row_count, excluded.row_count),
                file_path = excluded.file_path,
                file_hash = excluded.file_hash,
                quality_status = excluded.quality_status,
                last_updated_at = excluded.last_updated_at;
        """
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
            await cur.executemany(sql, rows)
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
                file_path = excluded.file_path,
                file_hash = excluded.file_hash,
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
        sec_rows: list[tuple[Any, ...]] = []
        seen_syms: set[str] = set()
        for entry in coverage_entries:
            sym = validate_symbol(str(entry["symbol"]))
            tf = entry["timeframe"]
            tf_str = tf.value if isinstance(tf, Timeframe) else str(tf)
            market = infer_market_from_symbol(sym)
            start_dt = entry.get("start_date")
            end_dt = entry.get("end_date")
            cov_rows.append(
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

        with s_conn:
            if cov_rows:
                s_conn.executemany(cov_sql, cov_rows)
            if sec_rows:
                s_conn.executemany(sec_sql, sec_rows)
            if rev_rows:
                s_conn.executemany(rev_sql, rev_rows)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        return len(cov_rows)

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
        sql = "SELECT start_date, end_date FROM bar_coverage WHERE symbol = ? AND timeframe = ?"
        async with self.conn.execute(sql, (symbol.upper().strip(), timeframe.value)) as cur:
            row = await cur.fetchone()
            if not row or not row[0] or not row[1]:
                return None, None
            return datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1])

    # ------------------------------------------------------------------ #
    # Crash Recovery & Reconciliation
    # ------------------------------------------------------------------ #

    async def reconcile_with_disk(self, parquet_manager: ParquetStorageManager) -> dict[str, int]:
        """
        Reconcile SQLite metadata with physical on-disk Parquet files.
        Recovers from unexpected process crashes between Parquet write
        and SQLite commit.
        """
        import polars as pl

        reconciled_count = 0
        deleted_orphans_count = 0

        # 1. Clean up dangling .tmp files
        cleaned_tmp = parquet_manager.cleanup_temp_files()

        # 2. Scan physical production files (legacy) & tiered hot/cold files
        async with self.batch_transaction():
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
                    await self.update_coverage(
                        symbol=symbol,
                        timeframe=timeframe,
                        start_date=start_date,
                        end_date=end_date,
                        row_count=row_count,
                        file_path=p,
                        file_hash=file_hash,
                        quality_status="PASS",
                    )
                    reconciled_count += 1
                except Exception as e:
                    logger.warning("Error reading parquet file %s during reconciliation: %s", p, e)

            tier_scanner = getattr(parquet_manager, "iter_tiered_symbol_stats", None)
            if callable(tier_scanner):
                for stat in tier_scanner():
                    await self.update_coverage(
                        symbol=stat["symbol"],
                        timeframe=stat["timeframe"],
                        start_date=stat["start_date"],
                        end_date=stat["end_date"],
                        row_count=stat["row_count"],
                        file_path=stat["file_path"],
                        file_hash=stat["file_hash"],
                        quality_status="PASS",
                    )
                    reconciled_count += 1

            # 3. Check for orphaned records in SQLite pointing to non-existent files
            async with self.conn.execute(
                "SELECT symbol, timeframe, file_path FROM bar_coverage"
            ) as cur:
                records = await cur.fetchall()

            for sym, tf, fpath in records:
                if not Path(fpath).exists():
                    await self.conn.execute(
                        "DELETE FROM bar_coverage WHERE symbol = ? AND timeframe = ?", (sym, tf)
                    )
                    deleted_orphans_count += 1
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
        return {
            "reconciled_files": reconciled_count,
            "deleted_orphans": deleted_orphans_count,
            "cleaned_temp_files": cleaned_tmp,
        }

    # ------------------------------------------------------------------ #
    # Raw Response Provenance & Data Revision Audit (Step6)
    # ------------------------------------------------------------------ #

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
        await self.conn.execute(sql, params)
        await self._maybe_commit()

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
        async with self.conn.execute(sql, (symbol, limit)) as cur:
            rows = await cur.fetchall()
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
        await self.conn.execute(sql, params)
        await self._maybe_commit()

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
        async with self.conn.execute(sql, (symbol, limit)) as cur:
            rows = await cur.fetchall()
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

    # ------------------------------------------------------------------ #
    # Acquisition Task Persistence & Zombie Detection (Directive 1 & 5)
    # ------------------------------------------------------------------ #

    async def create_acquisition_task(
        self,
        task_id: str,
        symbols: list[str],
        timeframe: str,
        start_date: str,
        end_date: str,
        params: dict[str, Any] | None = None,
        task_type: str = "acquisition",
        compute_device: str = "auto",
    ) -> None:
        """Create a new acquisition master task, symbol items, and checkpoints."""
        now_str = datetime.now(UTC).isoformat()
        clean_symbols = [sym.upper().strip() for sym in symbols if sym.strip()]
        sql_task = """
        INSERT INTO acquisition_tasks (
            task_id, status, symbols_json, timeframe, start_date, end_date,
            total_symbols, completed_symbols, failed_symbols, created_at,
            last_heartbeat_at, params_json, task_type, compute_device
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?);
        """
        params_json = json.dumps(params or {})
        await self.conn.execute(
            sql_task,
            (
                task_id,
                "PENDING",
                json.dumps(clean_symbols),
                timeframe,
                start_date,
                end_date,
                len(clean_symbols),
                now_str,
                now_str,
                params_json,
                task_type,
                compute_device,
            ),
        )

        if clean_symbols:
            sql_item = """
            INSERT INTO acquisition_task_items (
                task_id, symbol, status
            ) VALUES (?, ?, 'PENDING');
            """
            await self.conn.executemany(
                sql_item,
                [(task_id, sym) for sym in clean_symbols],
            )
            sql_chk = """
            INSERT OR REPLACE INTO acquisition_checkpoints (
                task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
            ) VALUES (?, ?, 'pending', 0, NULL, 0, ?);
            """
            await self.conn.executemany(
                sql_chk,
                [(task_id, sym, now_str) for sym in clean_symbols],
            )

        await self.conn.commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)

    def _row_to_task_dict(self, row: tuple[Any, ...]) -> dict[str, Any]:
        """Convert an acquisition_tasks SELECT row to an API/domain dictionary."""
        return {
            "task_id": row[0],
            "status": row[1],
            "symbols": json.loads(row[2]),
            "timeframe": row[3],
            "start_date": row[4],
            "end_date": row[5],
            "total_symbols": row[6],
            "completed_symbols": row[7],
            "failed_symbols": row[8],
            "created_at": row[9],
            "started_at": row[10],
            "finished_at": row[11],
            "last_heartbeat_at": row[12],
            "error_message": row[13],
            "params": json.loads(row[14]) if row[14] else {},
            "task_type": row[15] or "acquisition",
            "compute_device": row[16] or "auto",
            "skipped_symbols": int(row[17] or 0) if len(row) > 17 else 0,
        }

    async def get_acquisition_task(self, task_id: str) -> dict[str, Any] | None:
        """Query acquisition master task details including checkpoint skip counts."""
        sql = """
        SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
               t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
               t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
               t.task_type, t.compute_device,
               (SELECT COUNT(*) FROM acquisition_checkpoints c
                WHERE c.task_id = t.task_id AND c.status = 'skipped') AS skipped_symbols
        FROM acquisition_tasks t
        WHERE t.task_id = ?;
        """
        async with self.conn.execute(sql, (task_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            return self._row_to_task_dict(tuple(row))

    async def list_acquisition_tasks(
        self,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List acquisition master tasks with optional status filter."""
        args: tuple[Any, ...]
        if status:
            sql = """
            SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
                   t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
                   t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
                   t.task_type, t.compute_device,
                   (SELECT COUNT(*) FROM acquisition_checkpoints c
                    WHERE c.task_id = t.task_id AND c.status = 'skipped') AS skipped_symbols
            FROM acquisition_tasks t
            WHERE t.status = ?
            ORDER BY t.created_at DESC
            LIMIT ? OFFSET ?;
            """
            args = (status.upper(), limit, offset)
        else:
            sql = """
            SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
                   t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
                   t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
                   t.task_type, t.compute_device,
                   (SELECT COUNT(*) FROM acquisition_checkpoints c
                    WHERE c.task_id = t.task_id AND c.status = 'skipped') AS skipped_symbols
            FROM acquisition_tasks t
            ORDER BY t.created_at DESC
            LIMIT ? OFFSET ?;
            """
            args = (limit, offset)

        tasks: list[dict[str, Any]] = []
        async with self.conn.execute(sql, args) as cur:
            rows = await cur.fetchall()
            for row in rows:
                tasks.append(self._row_to_task_dict(tuple(row)))
        return tasks

    async def update_acquisition_task_heartbeat(self, task_id: str) -> None:
        """Update last_heartbeat_at for a running task."""
        now_str = datetime.now(UTC).isoformat()
        sql = """
        UPDATE acquisition_tasks
        SET last_heartbeat_at = ?
        WHERE task_id = ?;
        """
        await self.conn.execute(sql, (now_str, task_id))
        await self.conn.commit()

    async def update_acquisition_task_status(
        self,
        task_id: str,
        status: str,
        error_message: str | None = None,
    ) -> None:
        """Update master task status and lifecycle timestamps."""
        now_str = datetime.now(UTC).isoformat()
        upper_status = status.upper()
        if upper_status == "RUNNING":
            sql = """
            UPDATE acquisition_tasks
            SET status = ?, started_at = COALESCE(started_at, ?),
                finished_at = NULL, error_message = NULL, last_heartbeat_at = ?
            WHERE task_id = ?;
            """
            await self.conn.execute(sql, (upper_status, now_str, now_str, task_id))
        elif upper_status == "PAUSED":
            sql = """
            UPDATE acquisition_tasks
            SET status = ?, error_message = COALESCE(?, error_message),
                last_heartbeat_at = ?
            WHERE task_id = ?;
            """
            await self.conn.execute(sql, (upper_status, error_message, now_str, task_id))
        elif upper_status in ("SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED", "INTERRUPTED"):
            sql = """
            UPDATE acquisition_tasks
            SET status = ?, finished_at = ?, error_message = COALESCE(?, error_message),
                last_heartbeat_at = ?
            WHERE task_id = ?;
            """
            await self.conn.execute(sql, (upper_status, now_str, error_message, now_str, task_id))
        else:
            sql = "UPDATE acquisition_tasks SET status = ? WHERE task_id = ?;"
            await self.conn.execute(sql, (upper_status, task_id))
        await self.conn.commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)

    async def update_acquisition_task_item(
        self,
        task_id: str,
        symbol: str,
        status: str,
        row_count: int = 0,
        provider_used: str | None = None,
        source_interface: str | None = None,
        latency_ms: float | None = None,
        error_message: str | None = None,
        *,
        increment_attempts: bool = True,
    ) -> None:
        """Update individual symbol item status, checkpoint state, and parent counts."""
        now_str = datetime.now(UTC).isoformat()
        clean_sym = symbol.upper().strip()
        upper_status = status.upper()
        sql_item = """
        UPDATE acquisition_task_items
        SET status = ?,
            row_count = ?,
            provider_used = ?,
            source_interface = ?,
            execution_latency_ms = ?,
            error_message = ?,
            finished_at = ?
        WHERE task_id = ? AND symbol = ?;
        """
        await self.conn.execute(
            sql_item,
            (
                upper_status,
                row_count,
                provider_used,
                source_interface,
                latency_ms,
                error_message,
                now_str,
                task_id,
                clean_sym,
            ),
        )

        chk_map = {
            "SUCCESS": "done",
            "SKIPPED": "skipped",
            "FAILED": "failed",
            "PENDING": "pending",
            "RUNNING": "running",
            "PAUSED": "pending",
            "INTERRUPTED": "failed",
            "CANCELLED": "failed",
        }
        chk_status = chk_map.get(upper_status, upper_status.lower())
        attempt_delta = 1 if (increment_attempts and chk_status in ("done", "failed")) else 0
        sql_chk = """
        INSERT INTO acquisition_checkpoints (
            task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id, symbol) DO UPDATE SET
            status = excluded.status,
            attempts = acquisition_checkpoints.attempts + ?,
            last_error = excluded.last_error,
            fetched_rows = excluded.fetched_rows,
            updated_at = excluded.updated_at;
        """
        await self.conn.execute(
            sql_chk,
            (
                task_id,
                clean_sym,
                chk_status,
                attempt_delta,
                error_message,
                int(row_count),
                now_str,
                attempt_delta,
            ),
        )

        # Refresh parent task counts (SKIPPED counts as completed work alongside SUCCESS)
        sql_count = """
        UPDATE acquisition_tasks
        SET completed_symbols = (
                SELECT COUNT(*) FROM acquisition_task_items
                WHERE task_id = ? AND status IN ('SUCCESS', 'SKIPPED')
            ),
            failed_symbols = (
                SELECT COUNT(*) FROM acquisition_task_items
                WHERE task_id = ? AND status = 'FAILED'
            ),
            last_heartbeat_at = ?
        WHERE task_id = ?;
        """
        await self.conn.execute(sql_count, (task_id, task_id, now_str, task_id))
        await self.conn.commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)

    async def upsert_acquisition_checkpoint(
        self,
        task_id: str,
        symbol: str,
        status: str,
        *,
        last_error: str | None = None,
        fetched_rows: int = 0,
        attempts_increment: int = 0,
    ) -> None:
        """Insert or update a per-symbol checkpoint record."""
        now_str = datetime.now(UTC).isoformat()
        clean_sym = symbol.upper().strip()
        sql = """
        INSERT INTO acquisition_checkpoints (
            task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id, symbol) DO UPDATE SET
            status = excluded.status,
            attempts = acquisition_checkpoints.attempts + ?,
            last_error = excluded.last_error,
            fetched_rows = excluded.fetched_rows,
            updated_at = excluded.updated_at;
        """
        await self.conn.execute(
            sql,
            (
                task_id,
                clean_sym,
                status.lower(),
                attempts_increment,
                last_error,
                int(fetched_rows),
                now_str,
                attempts_increment,
            ),
        )
        await self.conn.commit()

    async def get_acquisition_checkpoints(
        self,
        task_id: str,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List checkpoint records for a task, optionally filtered by status."""
        if status:
            sql = """
            SELECT task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
            FROM acquisition_checkpoints
            WHERE task_id = ? AND status = ?
            ORDER BY symbol ASC;
            """
            args: tuple[Any, ...] = (task_id, status.lower())
        else:
            sql = """
            SELECT task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
            FROM acquisition_checkpoints
            WHERE task_id = ?
            ORDER BY symbol ASC;
            """
            args = (task_id,)

        out: list[dict[str, Any]] = []
        async with self.conn.execute(sql, args) as cur:
            rows = await cur.fetchall()
            for r in rows:
                out.append(
                    {
                        "task_id": r[0],
                        "symbol": r[1],
                        "status": r[2],
                        "attempts": int(r[3] or 0),
                        "last_error": r[4],
                        "fetched_rows": int(r[5] or 0),
                        "updated_at": r[6],
                    }
                )
        return out

    async def reset_failed_checkpoints(
        self,
        task_id: str,
        *,
        include_pending: bool = True,
    ) -> list[str]:
        """Reset failed (and optionally pending/running) items & checkpoints back to pending."""
        now_str = datetime.now(UTC).isoformat()
        statuses = ("failed", "running", "pending") if include_pending else ("failed",)
        placeholders = ",".join("?" for _ in statuses)
        sql_select = f"""
        SELECT symbol FROM acquisition_checkpoints
        WHERE task_id = ? AND status IN ({placeholders})
        ORDER BY symbol ASC;
        """
        async with self.conn.execute(sql_select, (task_id, *statuses)) as cur:
            rows = await cur.fetchall()
            symbols = [str(r[0]) for r in rows]

        if not symbols:
            # Fallback to acquisition_task_items for legacy pre-checkpoint tasks
            item_statuses = (
                ("FAILED", "RUNNING", "PENDING", "PAUSED", "INTERRUPTED")
                if include_pending
                else ("FAILED",)
            )
            item_placeholders = ",".join("?" for _ in item_statuses)
            sql_items = f"""
            SELECT symbol FROM acquisition_task_items
            WHERE task_id = ? AND status IN ({item_placeholders})
            ORDER BY item_id ASC;
            """
            async with self.conn.execute(sql_items, (task_id, *item_statuses)) as cur:
                rows = await cur.fetchall()
                symbols = [str(r[0]) for r in rows]

        if not symbols:
            return []

        sym_placeholders = ",".join("?" for _ in symbols)
        await self.conn.execute(
            f"""
            UPDATE acquisition_checkpoints
            SET status = 'pending', last_error = NULL, updated_at = ?
            WHERE task_id = ? AND symbol IN ({sym_placeholders});
            """,
            (now_str, task_id, *symbols),
        )
        await self.conn.execute(
            f"""
            UPDATE acquisition_task_items
            SET status = 'PENDING', error_message = NULL
            WHERE task_id = ? AND symbol IN ({sym_placeholders});
            """,
            (task_id, *symbols),
        )
        await self.conn.execute(
            """
            UPDATE acquisition_tasks
            SET failed_symbols = 0,
                finished_at = NULL,
                error_message = NULL,
                last_heartbeat_at = ?
            WHERE task_id = ?;
            """,
            (now_str, task_id),
        )
        await self.conn.commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)
        return symbols

    async def get_coverage_map(self, timeframe: str = "1d") -> dict[str, dict[str, Any]]:
        """Fetch latest coverage windows keyed by symbol for fast incremental preflight."""
        sql = """
        SELECT symbol, timeframe, market, start_date, end_date,
               row_count, file_path, quality_status, last_updated_at
        FROM bar_coverage
        WHERE timeframe = ?;
        """
        coverage: dict[str, dict[str, Any]] = {}
        async with self.conn.execute(sql, (timeframe,)) as cur:
            rows = await cur.fetchall()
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

    async def get_region_counts(self) -> dict[str, int]:
        """Return exact security counts grouped by listing region (`CN/HK/TW/JP/KR/US`)."""
        counts: dict[str, int] = {"CN": 0, "HK": 0, "TW": 0, "JP": 0, "KR": 0, "US": 0}
        sql = (
            "SELECT COALESCE(NULLIF(UPPER(TRIM(region)), ''), 'CN') AS reg, COUNT(*) "
            "FROM securities GROUP BY reg;"
        )
        async with self.conn.execute(sql) as cur:
            rows = await cur.fetchall()
        for reg_raw, cnt in rows:
            reg = str(reg_raw or "CN").strip().upper()
            counts[reg] = counts.get(reg, 0) + int(cnt)
        return counts

    async def list_all_securities(
        self,
        *,
        market: str | None = None,
        regions: list[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """List securities with enriched metadata for acquisition pools and preflight."""
        sql = """
        SELECT symbol, name, en_name, pinyin_initials, industry,
               market, region, exchange, asset_type, listing_status,
               listed_date, delisted_date, currency
        FROM securities
        WHERE 1=1
        """
        params: list[Any] = []
        if market:
            sql += " AND market = ?"
            params.append(market.upper())
        if regions:
            clean_regions = [r.strip().upper() for r in regions if r.strip()]
            if clean_regions:
                placeholders = ", ".join("?" for _ in clean_regions)
                sql += f" AND region IN ({placeholders})"
                params.extend(clean_regions)
        sql += " ORDER BY symbol ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        sql += ";"
        out: list[dict[str, Any]] = []
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
            for r in rows:
                out.append(
                    {
                        "symbol": r[0],
                        "name": r[1],
                        "en_name": r[2] or infer_security_en_name(r[0], r[1]),
                        "pinyin_initials": r[3] or compute_pinyin_initials(r[0], r[1]),
                        "industry": r[4] or infer_security_industry(r[0]),
                        "market": r[5],
                        "region": r[6] or infer_listing_region(r[0], r[5]),
                        "exchange": r[7] or infer_exchange_code(r[0]),
                        "asset_type": r[8],
                        "listing_status": r[9],
                        "listed_date": r[10],
                        "delisted_date": r[11],
                        "currency": r[12],
                    }
                )
        return out

    async def get_acquisition_task_items(self, task_id: str) -> list[dict[str, Any]]:
        """Get all symbol items for an acquisition task."""
        sql = """
        SELECT item_id, symbol, status, row_count, provider_used,
               source_interface, execution_latency_ms, error_message,
               started_at, finished_at
        FROM acquisition_task_items
        WHERE task_id = ?
        ORDER BY item_id ASC;
        """
        items: list[dict[str, Any]] = []
        async with self.conn.execute(sql, (task_id,)) as cur:
            rows = await cur.fetchall()
            for r in rows:
                items.append(
                    {
                        "item_id": r[0],
                        "symbol": r[1],
                        "status": r[2],
                        "row_count": r[3],
                        "provider_used": r[4],
                        "source_interface": r[5],
                        "execution_latency_ms": r[6],
                        "error_message": r[7],
                        "started_at": r[8],
                        "finished_at": r[9],
                    }
                )
        return items

    async def cleanup_zombie_tasks(self, timeout_seconds: float = 120.0) -> int:
        """
        Directive 1: Detect and mark zombie tasks that have been in RUNNING state
        without a heartbeat for more than timeout_seconds.
        """
        now = datetime.now(UTC)
        threshold_dt = now - timedelta(seconds=timeout_seconds)
        threshold_iso = threshold_dt.isoformat()

        # Find running tasks with stale heartbeat
        sql_find = """
        SELECT task_id FROM acquisition_tasks
        WHERE status = 'RUNNING' AND last_heartbeat_at < ?;
        """
        zombies: list[str] = []
        async with self.conn.execute(sql_find, (threshold_iso,)) as cur:
            rows = await cur.fetchall()
            zombies = [r[0] for r in rows]

        if not zombies:
            return 0

        now_str = now.isoformat()
        err = (
            f"Marked as INTERRUPTED: Heartbeat stale for > {timeout_seconds}s "
            "(process failure or zombie)"
        )
        for tid in zombies:
            await self.conn.execute(
                """
                UPDATE acquisition_tasks
                SET status = 'INTERRUPTED', error_message = ?, finished_at = ?
                WHERE task_id = ?;
                """,
                (err, now_str, tid),
            )
            await self.conn.execute(
                """
                UPDATE acquisition_task_items
                SET status = 'INTERRUPTED', error_message = ?
                WHERE task_id = ? AND status = 'RUNNING';
                """,
                (err, tid),
            )

        await self.conn.commit()
        if zombies:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)
        return len(zombies)

    # ------------------------------------------------------------------ #
    # Watchlist & Storage Overview (Step 5)
    # ------------------------------------------------------------------ #

    async def list_watchlist(self) -> list[dict[str, Any]]:
        """List saved watchlist items sorted by sort_order ASC, created_at ASC."""
        sql = """
        SELECT w.symbol,
               COALESCE(s.name, '') AS name,
               COALESCE(s.market, '') AS market,
               w.note,
               w.sort_order,
               w.created_at,
               w.updated_at
        FROM watchlist w
        LEFT JOIN securities s ON w.symbol = s.symbol
        ORDER BY w.sort_order ASC, w.created_at ASC;
        """
        items: list[dict[str, Any]] = []
        async with self.conn.execute(sql) as cur:
            rows = await cur.fetchall()
            for r in rows:
                items.append(
                    {
                        "symbol": r[0],
                        "name": r[1],
                        "market": r[2],
                        "note": r[3],
                        "sort_order": int(r[4]),
                        "created_at": r[5],
                        "updated_at": r[6],
                    }
                )
        return items

    async def count_watchlist(self) -> int:
        """Return total count of persisted watchlist entries."""
        async with self.conn.execute("SELECT COUNT(*) FROM watchlist;") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def get_watchlist_item(self, symbol: str) -> dict[str, Any] | None:
        """Fetch a single watchlist entry with optional security metadata."""
        clean_symbol = symbol.upper().strip()
        sql = """
        SELECT w.symbol,
               COALESCE(s.name, '') AS name,
               COALESCE(s.market, '') AS market,
               w.note,
               w.sort_order,
               w.created_at,
               w.updated_at
        FROM watchlist w
        LEFT JOIN securities s ON w.symbol = s.symbol
        WHERE w.symbol = ?;
        """
        async with self.conn.execute(sql, (clean_symbol,)) as cur:
            r = await cur.fetchone()
        if not r:
            return None
        return {
            "symbol": r[0],
            "name": r[1],
            "market": r[2],
            "note": r[3],
            "sort_order": int(r[4]),
            "created_at": r[5],
            "updated_at": r[6],
        }

    async def upsert_watchlist_item(
        self,
        symbol: str,
        note: str = "",
        sort_order: int = 0,
    ) -> dict[str, Any]:
        """Idempotently insert or update a watchlist symbol entry."""
        clean_symbol = symbol.upper().strip()
        now_str = datetime.now(UTC).isoformat()
        sql = """
        INSERT INTO watchlist (symbol, note, sort_order, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(symbol) DO UPDATE SET
            note = excluded.note,
            sort_order = excluded.sort_order,
            updated_at = excluded.updated_at;
        """
        await self.conn.execute(sql, (clean_symbol, note, int(sort_order), now_str, now_str))
        await self.conn.commit()
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        item = await self.get_watchlist_item(clean_symbol)
        assert item is not None
        return item

    async def delete_watchlist_item(self, symbol: str) -> bool:
        """Delete a watchlist symbol entry; return True if a row was removed."""
        clean_symbol = symbol.upper().strip()
        async with self.conn.execute(
            "DELETE FROM watchlist WHERE symbol = ?;", (clean_symbol,)
        ) as cur:
            removed = (cur.rowcount or 0) > 0
        await self.conn.commit()
        if removed:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return removed

    async def get_storage_overview(self) -> dict[str, Any]:
        """Return lightweight local database counts & coverage horizon without scanning Parquet."""
        async with self.conn.execute("SELECT COUNT(*) FROM securities;") as cur:
            sec_row = await cur.fetchone()
        async with self.conn.execute(
            "SELECT COUNT(DISTINCT symbol), MAX(end_date) FROM bar_coverage;"
        ) as cur:
            cov_row = await cur.fetchone()
        async with self.conn.execute("SELECT COUNT(*) FROM watchlist;") as cur:
            wl_row = await cur.fetchone()

        return {
            "cached_securities_count": int(sec_row[0]) if sec_row else 0,
            "covered_symbols_count": int(cov_row[0]) if cov_row and cov_row[0] else 0,
            "latest_bar_date": str(cov_row[1]) if cov_row and cov_row[1] else None,
            "watchlist_count": int(wl_row[0]) if wl_row else 0,
        }

    # ------------------------------------------------------------------ #
    # Prediction / Training Task Persistence (V2 Schema)
    # ------------------------------------------------------------------ #

    async def upsert_prediction_task(self, task: dict[str, Any]) -> None:
        """Persist or update a prediction/training task record in `prediction_tasks`."""
        result_raw = task.get("result")
        if result_raw is not None:
            result_json: str | None = json.dumps(result_raw, ensure_ascii=False)
        else:
            raw_json = task.get("result_json")
            result_json = str(raw_json) if raw_json is not None else None

        sql = """
        INSERT INTO prediction_tasks (
            task_id, operation, symbol, model_name, horizon, status,
            cancel_requested, worker_active, created_at, started_at,
            finished_at, error, result_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
            status = excluded.status,
            cancel_requested = excluded.cancel_requested,
            worker_active = excluded.worker_active,
            started_at = COALESCE(excluded.started_at, prediction_tasks.started_at),
            finished_at = excluded.finished_at,
            error = excluded.error,
            result_json = COALESCE(excluded.result_json, prediction_tasks.result_json);
        """
        params = (
            str(task["task_id"]),
            str(task.get("operation", "prediction_run")),
            str(task["symbol"]),
            str(task["model_name"]),
            int(task["horizon"]),
            str(task["status"]),
            1 if task.get("cancel_requested") else 0,
            1 if task.get("worker_active") else 0,
            str(task.get("created_at") or datetime.now(UTC).isoformat()),
            str(task["started_at"]) if task.get("started_at") else None,
            str(task["finished_at"]) if task.get("finished_at") else None,
            str(task["error"]) if task.get("error") is not None else None,
            result_json,
        )
        await self.conn.execute(sql, params)
        await self._maybe_commit()

    @staticmethod
    def _row_to_prediction_task(row: tuple[Any, ...]) -> dict[str, Any]:
        result_data: dict[str, Any] | None = None
        if row[12]:
            with contextlib.suppress(Exception):
                parsed = json.loads(str(row[12]))
                if isinstance(parsed, dict):
                    result_data = parsed
        return {
            "task_id": str(row[0]),
            "operation": str(row[1]),
            "symbol": str(row[2]),
            "model_name": str(row[3]),
            "horizon": int(row[4]),
            "status": str(row[5]),
            "cancel_requested": bool(row[6]),
            "worker_active": bool(row[7]),
            "created_at": str(row[8]),
            "started_at": str(row[9]) if row[9] else None,
            "finished_at": str(row[10]) if row[10] else None,
            "error": str(row[11]) if row[11] is not None else None,
            "result": result_data,
        }

    async def get_prediction_task(self, task_id: str) -> dict[str, Any] | None:
        """Fetch a persisted prediction task by `task_id`."""
        sql = """
        SELECT task_id, operation, symbol, model_name, horizon, status,
               cancel_requested, worker_active, created_at, started_at,
               finished_at, error, result_json
        FROM prediction_tasks
        WHERE task_id = ?;
        """
        async with self.conn.execute(sql, (task_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return self._row_to_prediction_task(tuple(row))

    async def list_prediction_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        """List persisted prediction tasks ordered newest first."""
        safe_limit = max(1, min(100, int(limit)))
        sql = """
        SELECT task_id, operation, symbol, model_name, horizon, status,
               cancel_requested, worker_active, created_at, started_at,
               finished_at, error, result_json
        FROM prediction_tasks
        ORDER BY created_at DESC
        LIMIT ?;
        """
        async with self.conn.execute(sql, (safe_limit,)) as cur:
            rows = await cur.fetchall()
        return [self._row_to_prediction_task(tuple(r)) for r in rows]

    async def mark_interrupted_prediction_tasks(self) -> int:
        """Mark stale active tasks from prior server runs as failed on startup."""
        now_str = datetime.now(UTC).isoformat()
        sql = """
        UPDATE prediction_tasks
        SET status = 'failed',
            worker_active = 0,
            finished_at = ?,
            error = 'Interrupted by server restart'
        WHERE status IN ('pending', 'running', 'cancel_requested');
        """
        async with self.conn.execute(sql, (now_str,)) as cur:
            changed = int(cur.rowcount or 0)
        await self.conn.commit()
        return changed

    # ------------------------------------------------------------------ #
    # Trading Calendar & Sector Constituents (V2 Schema)
    # ------------------------------------------------------------------ #

    async def upsert_trading_calendar_entries(self, entries: list[dict[str, Any]]) -> int:
        """Idempotently upsert dynamic trading calendar overrides into `trading_calendar`."""
        if not entries:
            return 0
        now_str = datetime.now(UTC).isoformat()
        records: list[tuple[str, str, int, str, str, str]] = []
        for entry in entries:
            raw_market = entry.get("market", Market.CN_A)
            market_val = (
                raw_market.value
                if isinstance(raw_market, Market)
                else Market(str(raw_market)).value
            )
            raw_date = entry.get("trade_date")
            if isinstance(raw_date, datetime):
                date_str = raw_date.date().isoformat()
            elif isinstance(raw_date, date):
                date_str = raw_date.isoformat()
            elif isinstance(raw_date, str):
                date_str = date.fromisoformat(raw_date.strip()[:10]).isoformat()
            else:
                raise ValueError("trading_calendar entry requires a valid 'trade_date'.")

            is_open_int = 1 if bool(entry.get("is_open", True)) else 0
            holiday_name = str(entry.get("holiday_name", "") or "")
            source = str(entry.get("source", "") or "")
            records.append(
                (market_val, date_str, is_open_int, holiday_name, source, now_str)
            )

        sql = """
        INSERT INTO trading_calendar (
            market, trade_date, is_open, holiday_name, source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(market, trade_date) DO UPDATE SET
            is_open = excluded.is_open,
            holiday_name = excluded.holiday_name,
            source = excluded.source,
            updated_at = excluded.updated_at;
        """
        async with self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        await self._maybe_commit()
        return len(records)

    async def get_trading_calendar_overrides(self, market: Market) -> dict[date, bool]:
        """Fetch persisted dynamic open/closed overrides for `market`."""
        sql = "SELECT trade_date, is_open FROM trading_calendar WHERE market = ?;"
        async with self.conn.execute(sql, (market.value,)) as cur:
            rows = await cur.fetchall()
        overrides: dict[date, bool] = {}
        for row in rows:
            with contextlib.suppress(ValueError):
                overrides[date.fromisoformat(str(row[0])[:10])] = bool(row[1])
        return overrides

    async def upsert_sector_constituents(self, rows: list[dict[str, Any]]) -> int:
        """Idempotently upsert sector constituent mappings into `sector_constituents`."""
        if not rows:
            return 0
        now_str = datetime.now(UTC).isoformat()
        records: list[tuple[str, str, str, str, str]] = []
        for row in rows:
            sector_name = str(row.get("sector_name", "") or "").strip()
            if not sector_name:
                raise ValueError("sector_constituents row requires non-empty 'sector_name'.")
            clean_symbol = validate_symbol(str(row.get("symbol", "")))
            sec_name = str(row.get("security_name") or row.get("name") or clean_symbol).strip()
            source = str(row.get("source", "") or "")
            records.append((sector_name, clean_symbol, sec_name, source, now_str))

        sql = """
        INSERT INTO sector_constituents (
            sector_name, symbol, security_name, source, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(sector_name, symbol) DO UPDATE SET
            security_name = excluded.security_name,
            source = excluded.source,
            updated_at = excluded.updated_at;
        """
        async with self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        await self._maybe_commit()
        return len(records)

    async def list_sector_constituents(self) -> dict[str, list[tuple[str, str]]]:
        """Return sector-grouped constituent `(symbol, security_name)` lists."""
        sql = """
        SELECT sector_name, symbol, security_name
        FROM sector_constituents
        ORDER BY sector_name ASC, symbol ASC;
        """
        grouped: dict[str, list[tuple[str, str]]] = {}
        async with self.conn.execute(sql) as cur:
            rows = await cur.fetchall()
        for row in rows:
            sec_name = str(row[0])
            sym = str(row[1])
            sec_title = str(row[2]) or sym
            grouped.setdefault(sec_name, []).append((sym, sec_title))
        return grouped

    async def clear_sector_constituents(self, source: str | None = None) -> int:
        """Clear persisted sector constituents (all or matching `source`)."""
        if source is not None:
            sql = "DELETE FROM sector_constituents WHERE source = ?;"
            params: tuple[Any, ...] = (source,)
        else:
            sql = "DELETE FROM sector_constituents;"
            params = ()
        async with self.conn.execute(sql, params) as cur:
            removed = int(cur.rowcount or 0)
        await self.conn.commit()
        return removed

    # ------------------------------------------------------------------ #
    # 0.6.5 Model Registry & ML Training Task Persistence (Schema V6)
    # ------------------------------------------------------------------ #

    async def upsert_model_registry(
        self,
        *,
        model_id: str,
        model_name: str,
        model_version: str,
        horizon: int,
        artifact_path: str,
        symbol: str | None = None,
        timeframe: str = "1d",
        model_family: str = "ridge",
        feature_schema_version: str = "0.6.5.v1",
        sha256: str = "",
        file_size_bytes: int = 0,
        is_default: bool = False,
        metrics_json: dict[str, Any] | str | None = None,
        status: str = "ready",
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Insert or update a `model_registry` entry safely."""
        clean_id = str(model_id).strip()
        clean_name = str(model_name).strip()
        clean_ver = str(model_version).strip()
        clean_path = str(artifact_path).strip()
        if not clean_id or not clean_name or not clean_ver or not clean_path:
            raise ValueError(
                "model_registry requires model_id, model_name, model_version, and artifact_path."
            )
        clean_symbol = validate_symbol(symbol) if symbol else None
        clean_family = str(model_family or "ridge").strip().lower()
        clean_schema_ver = str(feature_schema_version or "0.6.5.v1").strip()
        clean_sha = str(sha256 or "").strip().lower()
        clean_size = max(0, int(file_size_bytes or 0))
        default_flag = 1 if is_default else 0
        now_str = datetime.now(UTC).isoformat()
        created = created_at or now_str
        updated = updated_at or now_str
        if isinstance(metrics_json, dict):
            metrics_str: str | None = json.dumps(metrics_json, ensure_ascii=False)
        else:
            metrics_str = metrics_json

        sql = """
        INSERT INTO model_registry (
            model_id, symbol, model_name, model_version, horizon,
            timeframe, artifact_path, model_family, feature_schema_version,
            sha256, file_size_bytes, is_default, metrics_json, status,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(model_id) DO UPDATE SET
            symbol = excluded.symbol,
            model_name = excluded.model_name,
            model_version = excluded.model_version,
            horizon = excluded.horizon,
            timeframe = excluded.timeframe,
            artifact_path = excluded.artifact_path,
            model_family = excluded.model_family,
            feature_schema_version = excluded.feature_schema_version,
            sha256 = excluded.sha256,
            file_size_bytes = excluded.file_size_bytes,
            is_default = excluded.is_default,
            metrics_json = excluded.metrics_json,
            status = excluded.status,
            updated_at = excluded.updated_at;
        """
        async with self._get_write_lock():
            if default_flag == 1:
                await self.conn.execute(
                    """
                    UPDATE model_registry
                    SET is_default = 0
                    WHERE COALESCE(symbol, '') = COALESCE(?, '')
                      AND horizon = ?
                      AND model_id != ?;
                    """,
                    (clean_symbol, int(horizon), clean_id),
                )
            await self.conn.execute(
                sql,
                (
                    clean_id,
                    clean_symbol,
                    clean_name,
                    clean_ver,
                    int(horizon),
                    str(timeframe or "1d"),
                    clean_path,
                    clean_family,
                    clean_schema_ver,
                    clean_sha,
                    clean_size,
                    default_flag,
                    metrics_str,
                    str(status or "ready"),
                    created,
                    updated,
                ),
            )
            await self._maybe_commit()

        parsed_out: Any = metrics_str
        if isinstance(metrics_str, str):
            with contextlib.suppress(Exception):
                parsed_out = json.loads(metrics_str)
        return {
            "model_id": clean_id,
            "symbol": clean_symbol,
            "model_name": clean_name,
            "model_version": clean_ver,
            "horizon": int(horizon),
            "timeframe": str(timeframe or "1d"),
            "artifact_path": clean_path,
            "model_family": clean_family,
            "feature_schema_version": clean_schema_ver,
            "sha256": clean_sha,
            "file_size_bytes": clean_size,
            "is_default": bool(default_flag),
            "metrics_json": parsed_out,
            "status": str(status or "ready"),
            "created_at": created,
            "updated_at": updated,
        }

    def _row_to_model_registry_dict(self, row: Any) -> dict[str, Any]:
        raw_metrics = row[12]
        parsed_metrics: Any = raw_metrics
        if isinstance(raw_metrics, str):
            with contextlib.suppress(Exception):
                parsed_metrics = json.loads(raw_metrics)
        return {
            "model_id": str(row[0]),
            "symbol": str(row[1]) if row[1] is not None else None,
            "model_name": str(row[2]),
            "model_version": str(row[3]),
            "horizon": int(row[4]),
            "timeframe": str(row[5] or "1d"),
            "artifact_path": str(row[6]),
            "model_family": str(row[7] or "ridge"),
            "feature_schema_version": str(row[8] or "0.6.5.v1"),
            "sha256": str(row[9] or ""),
            "file_size_bytes": int(row[10] or 0),
            "is_default": bool(int(row[11] or 0)),
            "metrics_json": parsed_metrics,
            "status": str(row[13] or "ready"),
            "created_at": str(row[14]),
            "updated_at": str(row[15]),
        }

    async def list_model_registry(
        self,
        *,
        symbol: str | None = None,
        model_name: str | None = None,
        model_family: str | None = None,
        horizon: int | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List registered models from `model_registry` filtered optionally."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(validate_symbol(symbol))
        if model_name is not None:
            clauses.append("model_name = ?")
            params.append(model_name.strip())
        if model_family is not None:
            clauses.append("model_family = ?")
            params.append(model_family.strip().lower())
        if horizon is not None:
            clauses.append("horizon = ?")
            params.append(int(horizon))
        if status is not None:
            clauses.append("status = ?")
            params.append(status.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(1000, int(limit)))
        params.append(safe_limit)
        sql = f"""
        SELECT model_id, symbol, model_name, model_version, horizon,
               timeframe, artifact_path, model_family, feature_schema_version,
               sha256, file_size_bytes, is_default, metrics_json, status,
               created_at, updated_at
        FROM model_registry
        {where_sql}
        ORDER BY is_default DESC, updated_at DESC, model_id ASC
        LIMIT ?;
        """
        async with self.conn.execute(sql, tuple(params)) as cur:
            rows = await cur.fetchall()
        return [self._row_to_model_registry_dict(row) for row in rows]

    async def get_model_registry_entry(self, model_id: str) -> dict[str, Any] | None:
        """Fetch a single `model_registry` row by `model_id`."""
        clean_id = str(model_id or "").strip()
        if not clean_id:
            return None
        sql = """
        SELECT model_id, symbol, model_name, model_version, horizon,
               timeframe, artifact_path, model_family, feature_schema_version,
               sha256, file_size_bytes, is_default, metrics_json, status,
               created_at, updated_at
        FROM model_registry
        WHERE model_id = ?
        LIMIT 1;
        """
        async with self.conn.execute(sql, (clean_id,)) as cur:
            row = await cur.fetchone()
        return self._row_to_model_registry_dict(row) if row else None

    async def get_default_model_registry(
        self,
        *,
        symbol: str,
        horizon: int,
        model_family: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the active default registered model for `(symbol, horizon)`."""
        clean_sym = validate_symbol(symbol)
        clauses = ["symbol = ?", "horizon = ?", "status = 'ready'", "is_default = 1"]
        params: list[Any] = [clean_sym, int(horizon)]
        if model_family is not None:
            clauses.append("model_family = ?")
            params.append(model_family.strip().lower())
        sql = f"""
        SELECT model_id, symbol, model_name, model_version, horizon,
               timeframe, artifact_path, model_family, feature_schema_version,
               sha256, file_size_bytes, is_default, metrics_json, status,
               created_at, updated_at
        FROM model_registry
        WHERE {' AND '.join(clauses)}
        ORDER BY updated_at DESC
        LIMIT 1;
        """
        async with self.conn.execute(sql, tuple(params)) as cur:
            row = await cur.fetchone()
        return self._row_to_model_registry_dict(row) if row else None

    async def set_default_model_registry(self, model_id: str) -> dict[str, Any] | None:
        """Promote `model_id` as default for its `(symbol, horizon)` scope."""
        entry = await self.get_model_registry_entry(model_id)
        if entry is None:
            return None
        now_str = datetime.now(UTC).isoformat()
        async with self._get_write_lock():
            await self.conn.execute(
                """
                UPDATE model_registry
                SET is_default = 0
                WHERE COALESCE(symbol, '') = COALESCE(?, '')
                  AND horizon = ?;
                """,
                (entry["symbol"], int(entry["horizon"])),
            )
            await self.conn.execute(
                """
                UPDATE model_registry
                SET is_default = 1, updated_at = ?
                WHERE model_id = ?;
                """,
                (now_str, entry["model_id"]),
            )
            await self._maybe_commit()
        return await self.get_model_registry_entry(entry["model_id"])

    async def delete_model_registry(self, model_id: str) -> bool:
        """Delete a model row from `model_registry` and return whether a row was removed."""
        clean_id = str(model_id or "").strip()
        if not clean_id:
            return False
        async with self._get_write_lock():
            async with self.conn.execute(
                "DELETE FROM model_registry WHERE model_id = ?;", (clean_id,)
            ) as cur:
                removed = int(cur.rowcount or 0) > 0
            await self._maybe_commit()
        return removed

    async def count_model_registry(self) -> int:
        """Return total count of rows in `model_registry`."""
        async with self.conn.execute("SELECT COUNT(*) FROM model_registry;") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def upsert_ml_training_task(
        self,
        *,
        task_id: str,
        symbol: str,
        horizons: list[int],
        model_family: str,
        status: str,
        stage: str,
        progress_pct: int,
        stage_timings: dict[str, float] | None = None,
        set_as_default: bool = True,
        results: dict[str, Any] | list[Any] | None = None,
        error: str | None = None,
        created_at: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> dict[str, Any]:
        """Persist or update durable ML training task status in SQLite."""
        clean_id = str(task_id).strip()
        clean_sym = validate_symbol(symbol)
        now_str = datetime.now(UTC).isoformat()
        created = created_at or now_str
        sql = """
        INSERT INTO ml_training_tasks (
            task_id, task_type, symbol, horizons_json, model_family,
            status, stage, progress_pct, stage_timings_json,
            set_as_default, results_json, error,
            created_at, started_at, finished_at, updated_at
        ) VALUES (?, 'training', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
            status = excluded.status,
            stage = excluded.stage,
            progress_pct = excluded.progress_pct,
            stage_timings_json = excluded.stage_timings_json,
            results_json = excluded.results_json,
            error = excluded.error,
            started_at = COALESCE(excluded.started_at, ml_training_tasks.started_at),
            finished_at = excluded.finished_at,
            updated_at = excluded.updated_at;
        """
        async with self._get_write_lock():
            await self.conn.execute(
                sql,
                (
                    clean_id,
                    clean_sym,
                    json.dumps([int(h) for h in horizons]),
                    str(model_family or "lgbm").strip().lower(),
                    str(status),
                    str(stage),
                    max(0, min(100, int(progress_pct))),
                    json.dumps(stage_timings or {}),
                    1 if set_as_default else 0,
                    json.dumps(results, ensure_ascii=False) if results is not None else None,
                    error,
                    created,
                    started_at,
                    finished_at,
                    now_str,
                ),
            )
            await self._maybe_commit()
        return (await self.get_ml_training_task(clean_id)) or {"task_id": clean_id}

    def _row_to_ml_task_dict(self, row: Any) -> dict[str, Any]:
        horizons: list[int] = []
        with contextlib.suppress(Exception):
            horizons = [int(h) for h in json.loads(str(row[3] or "[]"))]
        timings: dict[str, float] = {}
        with contextlib.suppress(Exception):
            timings = {str(k): float(v) for k, v in json.loads(str(row[8] or "{}")).items()}
        results: Any = None
        if row[10] is not None:
            with contextlib.suppress(Exception):
                results = json.loads(str(row[10]))
        return {
            "task_id": str(row[0]),
            "task_type": str(row[1] or "training"),
            "symbol": str(row[2]),
            "horizons": horizons,
            "model_family": str(row[4] or "lgbm"),
            "status": str(row[5]),
            "stage": str(row[6]),
            "progress_pct": int(row[7] or 0),
            "stage_timings": timings,
            "set_as_default": bool(int(row[9] or 0)),
            "results": results,
            "error": str(row[11]) if row[11] is not None else None,
            "created_at": str(row[12]),
            "started_at": str(row[13]) if row[13] is not None else None,
            "finished_at": str(row[14]) if row[14] is not None else None,
            "updated_at": str(row[15]),
        }

    async def get_ml_training_task(self, task_id: str) -> dict[str, Any] | None:
        clean_id = str(task_id or "").strip()
        if not clean_id:
            return None
        sql = """
        SELECT task_id, task_type, symbol, horizons_json, model_family,
               status, stage, progress_pct, stage_timings_json,
               set_as_default, results_json, error,
               created_at, started_at, finished_at, updated_at
        FROM ml_training_tasks
        WHERE task_id = ?
        LIMIT 1;
        """
        async with self.conn.execute(sql, (clean_id,)) as cur:
            row = await cur.fetchone()
        return self._row_to_ml_task_dict(row) if row else None

    async def list_ml_training_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit)))
        sql = """
        SELECT task_id, task_type, symbol, horizons_json, model_family,
               status, stage, progress_pct, stage_timings_json,
               set_as_default, results_json, error,
               created_at, started_at, finished_at, updated_at
        FROM ml_training_tasks
        ORDER BY created_at DESC, task_id DESC
        LIMIT ?;
        """
        async with self.conn.execute(sql, (safe_limit,)) as cur:
            rows = await cur.fetchall()
        return [self._row_to_ml_task_dict(row) for row in rows]

    # ------------------------------------------------------------------ #
    # 0.6.6 Walk-Forward Arena Runs Persistence (Schema V7)
    # ------------------------------------------------------------------ #

    async def upsert_ml_arena_run(self, arena_run: dict[str, Any]) -> dict[str, Any]:
        """Persist a completed Walk-Forward Arena leaderboard run into `ml_arena_runs`."""
        arena_id = str(arena_run["arena_id"]).strip()
        clean_sym = validate_symbol(str(arena_run["symbol"]))
        horizon = int(arena_run["horizon"])
        created = str(arena_run.get("created_at") or datetime.now(UTC).isoformat())
        payload_str = json.dumps(arena_run, ensure_ascii=False)
        sql = """
        INSERT INTO ml_arena_runs (
            arena_id, symbol, horizon, window_start, window_end,
            oos_sample_count, fold_count, oos_dates_hash,
            champion_model_id, champion_family, payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(arena_id) DO UPDATE SET
            champion_model_id = excluded.champion_model_id,
            champion_family = excluded.champion_family,
            payload_json = excluded.payload_json;
        """
        async with self._get_write_lock():
            await self.conn.execute(
                sql,
                (
                    arena_id,
                    clean_sym,
                    horizon,
                    str(arena_run["window_start"]),
                    str(arena_run["window_end"]),
                    int(arena_run["oos_sample_count"]),
                    int(arena_run["fold_count"]),
                    str(arena_run["oos_dates_hash"]),
                    arena_run.get("champion_model_id"),
                    arena_run.get("champion_family"),
                    payload_str,
                    created,
                ),
            )
            await self._maybe_commit()
        return arena_run

    async def get_latest_ml_arena_run(
        self,
        *,
        symbol: str,
        horizon: int | None = None,
    ) -> dict[str, Any] | None:
        """Fetch latest Walk-Forward Arena run for `(symbol, horizon?)`."""
        clean_sym = validate_symbol(symbol)
        clauses = ["symbol = ?"]
        params: list[Any] = [clean_sym]
        if horizon is not None:
            clauses.append("horizon = ?")
            params.append(int(horizon))
        sql = f"""
        SELECT payload_json
        FROM ml_arena_runs
        WHERE {' AND '.join(clauses)}
        ORDER BY created_at DESC, arena_id DESC
        LIMIT 1;
        """
        async with self.conn.execute(sql, tuple(params)) as cur:
            row = await cur.fetchone()
        if not row or not row[0]:
            return None
        parsed: dict[str, Any] = json.loads(str(row[0]))
        return parsed

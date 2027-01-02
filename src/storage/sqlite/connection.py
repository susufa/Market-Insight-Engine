"""
storage/sqlite/connection.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
SQLite WAL connection manager with:
- Single async writer connection + per-loop dataclass write state (`P2-4`)
- Reentrant `_acquire_write_lock()` and `_write_section()` contexts
- Lightweight `mode=ro` (`PRAGMA query_only = ON`) read-only connection pool
  (automatically bypassed to the write connection inside active `batch_transaction()`
  so read-your-own-writes inside transactions stays ACID-consistent)
- Shared query helpers (`_fetch_one`, `_fetch_all`, `_execute_write`),
  `BAR_COVERAGE_UPSERT_SQL`, and `build_placeholder_tuple()`
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import sys
import threading
import weakref
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import aiosqlite

from config import get_settings
from core.entities import (
    AssetType,
    ListingStatus,
    Market,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)
from core.exceptions import StorageError
from core.market_profile import get_market_profile, infer_exchange_code, infer_listing_region
from storage.read_cache import ShortTTLCache
from storage.sqlite.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS

logger = logging.getLogger(__name__)

# Shared SQL for bar_coverage UPSERT preserving widest date bounds and non-empty file_hash.
BAR_COVERAGE_UPSERT_SQL = """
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

# Shared SQL for bar_coverage delta UPSERT (adds row_count instead of taking MAX).
BAR_COVERAGE_DELTA_UPSERT_SQL = BAR_COVERAGE_UPSERT_SQL.replace(
    """        row_count = CASE
            WHEN excluded.row_count > bar_coverage.row_count THEN excluded.row_count
            ELSE bar_coverage.row_count
        END,""",
    "        row_count = bar_coverage.row_count + excluded.row_count,",
)

SECURITY_PLACEHOLDER_INSERT_SQL = """
    INSERT OR IGNORE INTO securities (
        symbol, name, en_name, pinyin_initials, industry,
        market, region, exchange, asset_type, listing_status,
        listed_date, delisted_date, currency, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?);
"""


def build_placeholder_tuple(
    symbol: str,
    market: Market,
    now_str: str | None = None,
) -> tuple[str, str, str, str, str, str, str, str, str, str, str, str]:
    """Build a canonical `INSERT OR IGNORE INTO securities` placeholder tuple."""
    ts_str = now_str or datetime.now(UTC).isoformat()
    resolved_region = infer_listing_region(symbol, market.value)
    resolved_exchange = infer_exchange_code(symbol)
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
    return (
        symbol,
        symbol,
        infer_security_en_name(symbol, symbol),
        compute_pinyin_initials(symbol, symbol),
        infer_security_industry(symbol),
        market.value,
        resolved_region,
        resolved_exchange,
        asset_type,
        ListingStatus.LISTED.value,
        currency,
        ts_str,
    )


@dataclass
class _LoopWriteState:
    """Per-event-loop SQLite transaction and reentrant write-lock state (`P2-4`)."""

    write_lock: asyncio.Lock
    owner: asyncio.Task[Any] | None = None
    depth: int = 0
    in_batch: int = 0
    queue_depth: int = 0
    bootstrap_lock: asyncio.Lock | None = None


class SQLiteConnectionMixin:
    """Core async writer + `mode=ro` reader pool + per-loop locking & query helpers."""

    def __init__(
        self,
        db_path: Path,
        *,
        cache_mb: int | None = None,
        busy_timeout_ms: int = 10000,
        wal_autocheckpoint: int = 1000,
        read_pool_size: int = 3,
    ) -> None:
        settings = get_settings()
        self.db_path = db_path
        raw_cache_mb = cache_mb if cache_mb is not None else settings.storage_sqlite_cache_mb
        self.cache_mb = max(4, int(raw_cache_mb))
        self.busy_timeout_ms = max(1000, int(busy_timeout_ms))
        self.wal_autocheckpoint = max(100, int(wal_autocheckpoint))
        self._read_pool_size = max(0, min(8, int(read_pool_size)))
        self._conn: aiosqlite.Connection | None = None
        self._writer_loop: asyncio.AbstractEventLoop | None = None
        self._ro_pool: list[aiosqlite.Connection] = []
        self._ro_idx: int = 0
        self._lock_guard = threading.Lock()
        self._loop_states: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, _LoopWriteState
        ] = weakref.WeakKeyDictionary()
        self._sync_local = threading.local()
        self._sync_conns_lock = threading.Lock()
        self._sync_conns: dict[int, sqlite3.Connection] = {}
        self.read_cache = ShortTTLCache(default_ttl=30.0)
        self._catalog_bootstrapped: bool = False
        self._fts_tokenizer: Literal["trigram", "unicode61", "none"] = "none"

    def _get_loop_state(self) -> _LoopWriteState:
        loop = asyncio.get_running_loop()
        with self._lock_guard:
            st = self._loop_states.get(loop)
            if st is None:
                st = _LoopWriteState(write_lock=asyncio.Lock())
                self._loop_states[loop] = st
            return st

    @property
    def _in_batch(self) -> int:
        try:
            return self._get_loop_state().in_batch
        except RuntimeError:
            return 0

    @_in_batch.setter
    def _in_batch(self, value: int) -> None:
        self._get_loop_state().in_batch = int(value)

    def _get_write_lock(self) -> asyncio.Lock:
        return self._get_loop_state().write_lock

    @contextlib.asynccontextmanager
    async def _acquire_write_lock(self) -> AsyncIterator[None]:
        """Acquire the per-loop SQLite write lock reentrantly for the same asyncio task."""
        from core.metrics import get_metrics_registry  # noqa: PLC0415

        state = self._get_loop_state()
        current = asyncio.current_task()
        if state.owner is not None and state.owner is current:
            state.depth += 1
            try:
                yield
            finally:
                state.depth -= 1
            return

        with self._lock_guard:
            state.queue_depth += 1
            q_depth = state.queue_depth
        get_metrics_registry().set_gauge("storage.sqlite_write_queue_depth", float(q_depth))
        try:
            async with state.write_lock:
                state.owner = current
                state.depth = 1
                try:
                    yield
                finally:
                    state.depth = 0
                    state.owner = None
        finally:
            with self._lock_guard:
                state.queue_depth = max(0, state.queue_depth - 1)
                q_depth = state.queue_depth
            get_metrics_registry().set_gauge("storage.sqlite_write_queue_depth", float(q_depth))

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

    def _ro_pragma_statements(self) -> tuple[str, ...]:
        cache_kb = max(2048, (self.cache_mb // 2) * 1024)
        return (
            "PRAGMA query_only = ON;",
            "PRAGMA temp_store = MEMORY;",
            f"PRAGMA cache_size = -{cache_kb};",
            f"PRAGMA busy_timeout = {self.busy_timeout_ms};",
        )

    def _read_only_uri(self) -> str:
        abs_posix = self.db_path.resolve().as_posix()
        return f"file:{quote(abs_posix, safe='/:')}?mode=ro"

    def _is_batch_owner(self) -> bool:
        try:
            state = self._get_loop_state()
            current = asyncio.current_task()
            return state.in_batch > 0 and state.owner is not None and state.owner is current
        except RuntimeError:
            return False

    def get_read_conn(self) -> aiosqlite.Connection:
        """
        Return a connection suitable for read-only SELECTs:
        - Only the task that owns the active `batch_transaction()` reads from the
          writer connection (read-your-own-writes).
        - All other tasks rotate across the `mode=ro` read-only pool so uncommitted
          writes from another task are strictly isolated.
        """
        if self._conn is None:
            raise RuntimeError("Database connection is not open. Call connect() first.")
        if self._is_batch_owner() or not self._ro_pool:
            return self._conn
        conn = self._ro_pool[self._ro_idx % len(self._ro_pool)]
        self._ro_idx = (self._ro_idx + 1) % len(self._ro_pool)
        return conn

    async def _resolve_read_conn(self) -> aiosqlite.Connection:
        """Async read connection selector that waits if no RO pool exists during a foreign batch."""
        if self._conn is None:
            raise RuntimeError("Database connection is not open. Call connect() first.")
        if self._is_batch_owner():
            return self._conn
        if self._ro_pool:
            conn = self._ro_pool[self._ro_idx % len(self._ro_pool)]
            self._ro_idx = (self._ro_idx + 1) % len(self._ro_pool)
            return conn
        state = self._get_loop_state()
        if state.in_batch > 0 and state.owner is not asyncio.current_task():
            async with state.write_lock:
                return self._conn
        return self._conn

    async def _fetch_one(
        self, sql: str, params: Sequence[Any] = ()
    ) -> aiosqlite.Row | tuple[Any, ...] | None:
        conn = await self._resolve_read_conn()
        async with conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def _fetch_all(
        self, sql: str, params: Sequence[Any] = ()
    ) -> list[aiosqlite.Row | tuple[Any, ...]]:
        conn = await self._resolve_read_conn()
        async with conn.execute(sql, params) as cur:
            return list(await cur.fetchall())

    async def _execute_write(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self._write_section(), self.conn.execute(sql, params) as cur:
            return int(cur.rowcount or 0)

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

    async def _init_ro_pool(self) -> None:
        await self._close_ro_pool()
        if self._read_pool_size <= 0 or not self.db_path.is_file():
            return
        uri = self._read_only_uri()
        for _ in range(self._read_pool_size):
            try:
                ro_conn = await aiosqlite.connect(
                    uri,
                    uri=True,
                    timeout=self.busy_timeout_ms / 1000.0,
                )
                for stmt in self._ro_pragma_statements():
                    await ro_conn.execute(stmt)
                self._ro_pool.append(ro_conn)
            except Exception as exc:
                logger.warning(
                    "Could not open SQLite mode=ro pool connection for %s: %s",
                    self.db_path,
                    exc,
                    exc_info=True,
                )
                break

    @staticmethod
    def _close_aiosqlite_cross_loop(conn: aiosqlite.Connection) -> None:
        """Close an aiosqlite connection owned by a different/closed event loop cleanly."""
        try:
            from aiosqlite.core import _STOP_RUNNING_SENTINEL  # noqa: PLC0415

            conn._running = False

            def _stop_raw() -> Any:
                raw = getattr(conn, "_connection", None)
                if raw is not None:
                    with contextlib.suppress(Exception):
                        raw.close()
                    conn._connection = None
                return _STOP_RUNNING_SENTINEL

            tx = getattr(conn, "_tx", None)
            if tx is not None:
                tx.put_nowait((None, _stop_raw))
            if isinstance(conn, threading.Thread) and conn.is_alive():
                conn.join(timeout=2.0)
        except Exception as exc:
            logger.debug("Ignoring cross-loop aiosqlite close error: %s", exc)

    async def _close_ro_pool(self) -> None:
        pool = list(self._ro_pool)
        self._ro_pool.clear()
        self._ro_idx = 0
        curr_loop: asyncio.AbstractEventLoop | None = None
        with contextlib.suppress(RuntimeError):
            curr_loop = asyncio.get_running_loop()
        same_loop = (
            self._writer_loop is None
            or curr_loop is None
            or self._writer_loop is curr_loop
        )
        for ro_conn in pool:
            if same_loop:
                with contextlib.suppress(Exception):
                    await ro_conn.close()
            else:
                self._close_aiosqlite_cross_loop(ro_conn)

    async def connect(self) -> None:
        """Establish persistent async write conn + `mode=ro` read pool & migrate schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(
            self.db_path,
            timeout=self.busy_timeout_ms / 1000.0,
        )
        try:
            self._writer_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._writer_loop = None
        try:
            initial_ver = await self.get_schema_version()
            if initial_ver == 0:
                with contextlib.suppress(Exception):
                    await self._conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            for stmt in self._pragma_statements():
                await self._conn.execute(stmt)
            await self._init_schema()
            await self._refresh_fts_capability()
            await self._init_ro_pool()
        except Exception:
            if self._conn is not None:
                with contextlib.suppress(Exception):
                    await self._conn.close()
                self._conn = None
                self._writer_loop = None
            raise

    async def _refresh_fts_capability(self) -> None:
        """Detect which FTS5 tokenizer (`trigram`, `unicode61`, or `none`) is active."""
        try:
            async with self.conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='securities_fts';"
            ) as cur:
                row = await cur.fetchone()
            ddl = str(row[0] or "").lower() if row else ""
            if "trigram" in ddl:
                self._fts_tokenizer = "trigram"
            elif "fts5" in ddl:
                self._fts_tokenizer = "unicode61"
            else:
                self._fts_tokenizer = "none"
        except Exception:
            self._fts_tokenizer = "none"

    @property
    def fts_tokenizer(self) -> Literal["trigram", "unicode61", "none"]:
        """Return active FTS5 tokenizer (`trigram`, `unicode61`, or `none`)."""
        return self._fts_tokenizer

    def build_fts5_match_expr(self, raw_query: str) -> str | None:
        """Convert user search text into a safe FTS5 `MATCH` expression or None."""
        tok = self._fts_tokenizer
        if tok == "none":
            return None
        tokens = [part.strip() for part in str(raw_query or "").split() if part.strip()]
        if not tokens:
            return None
        if tok == "trigram":
            if any(len(part) < 3 for part in tokens):
                return None
            return " ".join('"' + part.replace('"', '""') + '"' for part in tokens)
        if tok == "unicode61":
            if all(part.isascii() and part.isalnum() and len(part) >= 2 for part in tokens):
                return " ".join(f'"{part}"*' for part in tokens)
            return None
        return None

    async def checkpoint_wal(self, mode: Literal["PASSIVE", "TRUNCATE"] = "PASSIVE") -> None:
        """Checkpoint SQLite WAL frames cleanly without blocking readers."""
        if self._conn is None:
            return
        safe_mode = "TRUNCATE" if mode == "TRUNCATE" else "PASSIVE"
        with contextlib.suppress(Exception):
            await self._conn.execute(f"PRAGMA wal_checkpoint({safe_mode});")

    async def close(self) -> None:
        """Close read-only pool, thread-local sync conns, and writer connection cleanly."""
        await self._close_ro_pool()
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
            curr_loop: asyncio.AbstractEventLoop | None = None
            with contextlib.suppress(RuntimeError):
                curr_loop = asyncio.get_running_loop()
            same_loop = (
                self._writer_loop is None
                or curr_loop is None
                or self._writer_loop is curr_loop
            )
            if same_loop:
                with contextlib.suppress(Exception):
                    await self._conn.execute("PRAGMA optimize;")
                await self.checkpoint_wal("PASSIVE")
                with contextlib.suppress(Exception):
                    await self._conn.close()
            else:
                self._close_aiosqlite_cross_loop(self._conn)
            self._conn = None
            self._writer_loop = None
        self.read_cache.clear()

    async def _maybe_commit(self) -> None:
        """Commit immediately unless inside a batched transaction context."""
        if self._in_batch == 0:
            await self.conn.commit()

    @contextlib.asynccontextmanager
    async def _write_section(self) -> AsyncIterator[None]:
        """Acquire reentrant write lock and commit/rollback cleanly even on cancellation."""
        async with self._acquire_write_lock():
            state = self._get_loop_state()
            committed = False
            try:
                yield
                if state.in_batch == 0:
                    await self.conn.commit()
                committed = True
            finally:
                if not committed and state.in_batch == 0 and self._conn is not None:
                    with contextlib.suppress(Exception):
                        if self._conn.in_transaction:
                            await asyncio.shield(self._conn.rollback())

    @contextlib.asynccontextmanager
    async def batch_transaction(self, *, immediate: bool = False) -> AsyncIterator[None]:
        """Group multiple metadata writes into a single ACID SQLite transaction."""
        state = self._get_loop_state()
        async with self._acquire_write_lock():
            outermost = state.in_batch == 0
            began = False
            if outermost and not self.conn.in_transaction:
                await self.conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
                began = True
            state.in_batch += 1
            committed = False
            try:
                yield
                if outermost:
                    await self.conn.commit()
                committed = True
            finally:
                state.in_batch = max(0, state.in_batch - 1)
                if outermost and not committed and (
                    began or (self._conn is not None and self._conn.in_transaction)
                ):
                    with contextlib.suppress(Exception):
                        if self._conn is not None and self._conn.in_transaction:
                            await asyncio.shield(self._conn.rollback())

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database connection is not open. Call connect() first.")
        return self._conn

    @property
    def read_pool_size(self) -> int:
        """Return count of active `mode=ro` read pool connections."""
        return len(self._ro_pool)

    async def get_schema_version(self) -> int:
        """Return the current SQLite PRAGMA user_version integer."""
        async with self.conn.execute("PRAGMA user_version;") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0

    def _resolve_active_migrations(self) -> tuple[tuple[int, Any], ...]:
        facade = sys.modules.get("storage.sqlite_meta")
        if facade is not None and hasattr(facade, "MIGRATIONS"):
            return tuple(facade.MIGRATIONS)
        return MIGRATIONS

    async def _init_schema(self) -> None:
        """
        Apply schema initialization:
        - `user_version == 0`: build complete latest Baseline Schema in one atomic transaction
        - `1 <= user_version < LATEST_SCHEMA_VERSION`: run forward migrations step-by-step
        - `user_version > LATEST_SCHEMA_VERSION`: refuse downgrade with StorageError
        """
        current_version = await self.get_schema_version()
        if current_version > LATEST_SCHEMA_VERSION:
            with contextlib.suppress(Exception):
                if self._conn is not None:
                    await self._conn.close()
            self._conn = None
            self._writer_loop = None
            raise StorageError(
                f"Local SQLite schema version ({current_version}) is newer than supported "
                f"version ({LATEST_SCHEMA_VERSION}). Refusing to downgrade."
            )
        if current_version == LATEST_SCHEMA_VERSION:
            return

        if current_version == 0:
            async with self.conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ) as cur:
                existing_tables = {str(r[0]) for r in await cur.fetchall()}
            if existing_tables and "securities" not in existing_tables:
                with contextlib.suppress(Exception):
                    if self._conn is not None:
                        await self._conn.close()
                self._conn = None
                self._writer_loop = None
                raise StorageError(
                    "Unrecognized non-empty SQLite database with user_version=0; "
                    "refusing automatic schema initialization."
                )

        migrations = self._resolve_active_migrations()
        # Fast path for fresh databases when using the unpatched built-in chain:
        # build the complete latest baseline atomically in a single transaction.
        if current_version == 0 and migrations == MIGRATIONS:
            try:
                if not self.conn.in_transaction:
                    await self.conn.execute("BEGIN IMMEDIATE;")
                for _target_version, migration_fn in migrations:
                    await migration_fn(self.conn)
                await self.conn.execute(f"PRAGMA user_version = {int(LATEST_SCHEMA_VERSION)};")
                await self.conn.commit()
                logger.info(
                    "Initialized fresh SQLite database directly at baseline v%d",
                    LATEST_SCHEMA_VERSION,
                )
                return
            except Exception as exc:
                with contextlib.suppress(Exception):
                    if self._conn is not None and self._conn.in_transaction:
                        await self._conn.rollback()
                with contextlib.suppress(Exception):
                    if self._conn is not None:
                        await self._conn.close()
                self._conn = None
                self._writer_loop = None
                raise StorageError(
                    f"SQLite baseline schema v{LATEST_SCHEMA_VERSION} initialization failed: {exc}"
                ) from exc

        self._create_pre_migration_backup(current_version)
        for target_version, migration_fn in migrations:
            if target_version <= current_version:
                continue
            try:
                if not self.conn.in_transaction:
                    await self.conn.execute("BEGIN IMMEDIATE;")
                await migration_fn(self.conn)
                await self.conn.execute(f"PRAGMA user_version = {int(target_version)};")
                await self.conn.commit()
                current_version = target_version
                logger.info("Applied SQLite schema migration to v%d", target_version)
            except Exception as exc:
                with contextlib.suppress(Exception):
                    if self._conn is not None and self._conn.in_transaction:
                        await self._conn.rollback()
                with contextlib.suppress(Exception):
                    if self._conn is not None:
                        await self._conn.close()
                self._conn = None
                self._writer_loop = None
                raise StorageError(
                    f"SQLite schema migration to v{target_version} failed: {exc}"
                ) from exc

    def _create_pre_migration_backup(self, current_version: int) -> Path | None:
        """Create a consistent SQLite backup before running incremental migrations."""
        if current_version <= 0 or not self.db_path.is_file():
            return None
        backup_path = self.db_path.with_name(f"{self.db_path.name}.bak.v{int(current_version)}")
        if backup_path.exists():
            return backup_path
        src_conn: sqlite3.Connection | None = None
        dst_conn: sqlite3.Connection | None = None
        try:
            src_conn = sqlite3.connect(
                f"file:{quote(self.db_path.resolve().as_posix(), safe='/:')}?mode=ro",
                uri=True,
                timeout=self.busy_timeout_ms / 1000.0,
            )
            dst_conn = sqlite3.connect(backup_path, timeout=self.busy_timeout_ms / 1000.0)
            src_conn.backup(dst_conn)
            logger.info("Created pre-migration SQLite backup: %s", backup_path)
            return backup_path
        except Exception as exc:
            logger.warning("Pre-migration SQLite backup failed for %s: %s", self.db_path, exc)
            with contextlib.suppress(Exception):
                backup_path.unlink(missing_ok=True)
            return None
        finally:
            if dst_conn is not None:
                with contextlib.suppress(Exception):
                    dst_conn.close()
            if src_conn is not None:
                with contextlib.suppress(Exception):
                    src_conn.close()

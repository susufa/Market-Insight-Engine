"""
tests/unit/test_sqlite_migrations.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for PRAGMA user_version SQLite schema migration framework (Step 4).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import aiosqlite
import pytest

import storage.sqlite_meta as sqlite_meta_module
from core.exceptions import StorageError
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, SQLiteMetadataManager

CORE_TABLES = {
    "securities",
    "adjustment_events",
    "bar_coverage",
    "raw_response_audit",
    "data_revision_audit",
    "acquisition_tasks",
    "acquisition_task_items",
}

V2_TABLES = {
    "watchlist",
    "prediction_tasks",
    "sector_constituents",
    "trading_calendar",
}

V2_INDEXES = {
    "idx_watchlist_sort",
    "idx_pred_tasks_status",
    "idx_pred_tasks_symbol",
    "idx_pred_tasks_created",
    "idx_sector_const_symbol",
    "idx_trading_cal_market_open",
}

V3_TABLES = {
    "acquisition_checkpoints",
}

V3_INDEXES = {
    "idx_acq_chk_task_status",
}

V4_TABLES = {
    "model_registry",
}

V4_INDEXES = {
    "idx_model_registry_lookup",
}

V6_TABLES = {
    "ml_training_tasks",
}

V6_INDEXES = {
    "idx_model_registry_default",
    "idx_ml_training_tasks_created",
}

V7_TABLES = {
    "ml_arena_runs",
}

V7_INDEXES = {
    "idx_ml_arena_runs_lookup",
}

V8_TABLES = {
    "news_items",
    "news_analyses",
}

V8_INDEXES = {
    "idx_news_items_published",
    "idx_news_items_category_published",
    "idx_news_items_provider_published",
    "idx_news_analyses_news_id",
}


async def _fetch_sqlite_objects(conn: aiosqlite.Connection, obj_type: str) -> set[str]:
    async with conn.execute(
        "SELECT name FROM sqlite_master WHERE type = ?;", (obj_type,)
    ) as cur:
        rows = await cur.fetchall()
    return {str(r[0]) for r in rows}


@pytest.mark.asyncio
async def test_cold_start_initializes_latest_schema_and_all_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "cold_start.db"
    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION
        assert LATEST_SCHEMA_VERSION == 10

        tables = await _fetch_sqlite_objects(mgr.conn, "table")
        indexes = await _fetch_sqlite_objects(mgr.conn, "index")

        assert CORE_TABLES.issubset(tables)
        assert V2_TABLES.issubset(tables)
        assert V2_INDEXES.issubset(indexes)
        assert V3_TABLES.issubset(tables)
        assert V3_INDEXES.issubset(indexes)
        assert V4_TABLES.issubset(tables)
        assert V4_INDEXES.issubset(indexes)
        assert V6_TABLES.issubset(tables)
        assert V6_INDEXES.issubset(indexes)
        assert V7_TABLES.issubset(tables)
        assert V7_INDEXES.issubset(indexes)
        assert V8_TABLES.issubset(tables)
        assert V8_INDEXES.issubset(indexes)
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_upgrade_from_v0_legacy_preserves_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v0.db"
    with sqlite3.connect(db_path) as raw:
        raw.execute(
            """
            CREATE TABLE securities (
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
        raw.execute(
            """
            INSERT INTO securities
            (symbol, name, market, asset_type, listing_status, listed_date,
             delisted_date, currency, updated_at)
            VALUES ('600519.SH', '贵州茅台', 'CN_A', 'stock', 'listed',
                    NULL, NULL, 'CNY', '2026-01-01T00:00:00+00:00');
            """
        )
        raw.execute("PRAGMA user_version = 0;")
        raw.commit()

    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION
        sec = await mgr.get_security("600519.SH")
        assert sec is not None
        assert sec.name == "贵州茅台"

        tables = await _fetch_sqlite_objects(mgr.conn, "table")
        assert V2_TABLES.issubset(tables)
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_upgrade_from_v1_and_idempotent_reinit(tmp_path: Path) -> None:
    db_path = tmp_path / "upgrade_v1.db"
    async with aiosqlite.connect(db_path) as conn:
        await sqlite_meta_module._migrate_v1(conn)
        await conn.execute("PRAGMA user_version = 1;")
        await conn.commit()

    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION
        tables = await _fetch_sqlite_objects(mgr.conn, "table")
        assert V2_TABLES.issubset(tables)
        assert V3_TABLES.issubset(tables)
        assert V4_TABLES.issubset(tables)
        assert V6_TABLES.issubset(tables)
        assert V7_TABLES.issubset(tables)
        assert V8_TABLES.issubset(tables)

        # Idempotent repeated calls must not fail or alter version
        await mgr._init_schema()
        await mgr._init_schema()
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_failed_migration_rolls_back_and_preserves_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "rollback.db"
    async with aiosqlite.connect(db_path) as conn:
        await sqlite_meta_module._migrate_v1(conn)
        await conn.execute("PRAGMA user_version = 1;")
        await conn.commit()

    async def _broken_v2(conn: aiosqlite.Connection) -> None:
        await conn.execute(
            "CREATE TABLE watchlist (symbol TEXT PRIMARY KEY, updated_at TEXT NOT NULL);"
        )
        raise RuntimeError("Simulated mid-migration failure")

    monkeypatch.setattr(
        sqlite_meta_module,
        "MIGRATIONS",
        ((1, sqlite_meta_module._migrate_v1), (2, _broken_v2)),
    )

    mgr = SQLiteMetadataManager(db_path=db_path)
    with pytest.raises(StorageError, match="v2 failed"):
        await mgr.connect()
    await mgr.close()

    with sqlite3.connect(db_path) as check:
        ver = check.execute("PRAGMA user_version;").fetchone()[0]
        assert ver == 1
        tables = {
            row[0]
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        assert "watchlist" not in tables


@pytest.mark.asyncio
async def test_future_schema_version_refuses_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "future_v999.db"
    with sqlite3.connect(db_path) as raw:
        raw.execute("PRAGMA user_version = 999;")
        raw.commit()

    mgr = SQLiteMetadataManager(db_path=db_path)
    try:
        with pytest.raises(StorageError, match="newer than supported"):
            await mgr.connect()
    finally:
        await mgr.close()

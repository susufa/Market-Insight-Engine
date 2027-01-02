"""
tests/unit/test_storage_sqlite_and_dq.py
Consolidated domain test suite merged from:
  - test_sqlite_migrations.py
  - test_sqlite_v11_fts5_and_news_422_092.py
  - test_dq_center_and_quarantine_093.py
  - test_scheduler_and_streaming_compaction_093.py
  - test_analytics_cache_091.py
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.market as market_module
import storage.sqlite_meta as sqlite_meta_module
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.registry import ProviderRegistry
from acquisition.scheduler import AcquisitionScheduler
from acquisition.service import AcquisitionService
from analysis.cache import AnalyticsCacheManager
from api.app import create_app
from config.settings import get_settings
from core.entities import (
    AdjustType,
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
    parse_data_origin,
)
from core.exceptions import DataQualityError, StorageError
from news.entities import NewsArticle
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, MIGRATIONS, SQLiteMetadataManager

# ==========================================================================
# Merged from test_sqlite_migrations.py
# ==========================================================================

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
        assert LATEST_SCHEMA_VERSION == 19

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


# ==========================================================================
# Merged from test_sqlite_v11_fts5_and_news_422_092.py
# ==========================================================================

@pytest.mark.asyncio
async def test_v10_to_v11_migration_backfill_and_fresh_auto_vacuum(tmp_path: Path) -> None:
    # 1. Fresh DB sets PRAGMA auto_vacuum = INCREMENTAL (2)
    fresh_db = tmp_path / "fresh_v11.db"
    fresh_mgr = SQLiteMetadataManager(db_path=fresh_db)
    await fresh_mgr.connect()
    try:
        assert await fresh_mgr.get_schema_version() == 19 == LATEST_SCHEMA_VERSION
        async with fresh_mgr.conn.execute("PRAGMA auto_vacuum;") as cur:
            av_row = await cur.fetchone()
        assert av_row is not None and int(av_row[0]) == 2
    finally:
        await fresh_mgr.close()

    # 2. Construct legacy V10 DB cleanly and migrate forward to V11
    v10_db = tmp_path / "legacy_v10.db"
    async with aiosqlite.connect(v10_db) as conn:
        await conn.execute("BEGIN;")
        for ver, mig_fn in MIGRATIONS:
            if ver <= 10:
                await mig_fn(conn)
        await conn.execute("PRAGMA user_version = 10;")
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        await conn.execute(
            """
            INSERT INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status, currency, updated_at
            ) VALUES (
                '600519.SH', '贵州茅台', 'Kweichow Moutai', 'GZMT', 'Food',
                'CN_A', 'CN', 'SSE', 'stock', 'listed', 'CNY', ?
            );
            """,
            (now,),
        )
        await conn.execute(
            """
            INSERT INTO news_items (
                news_id, url_hash, title, summary, source_name, source_tier,
                category, published_at, related_symbols_json, raw_url,
                provider_id, language, created_at
            ) VALUES (
                'n_v10_1', 'h_v10_1', '贵州茅台发布年报公告', '营收稳健增长超出市场预期',
                'SSE', 'official', 'finance', ?, '["600519.SH", "000858.SZ"]',
                'https://example.com/news/1', 'test_prov', 'zh', ?
            );
            """,
            (now, now),
        )
        await conn.execute(
            """
            INSERT INTO news_analyses (
                analysis_id, news_id, model_provider, model_name,
                authenticity_score, importance_level, sentiment_polarity, created_at
            ) VALUES (
                'ana_old', 'n_v10_1', 'openai', 'gpt-4o',
                0.85, 'medium', 'positive', '2025-01-01T00:00:00Z'
            ), (
                'ana_new', 'n_v10_1', 'openai', 'gpt-4o',
                0.95, 'high', 'positive', '2025-01-02T00:00:00Z'
            );
            """
        )
        await conn.execute(
            """
            INSERT INTO acquisition_tasks (
                task_id, status, symbols_json, timeframe, start_date, end_date,
                total_symbols, completed_symbols, failed_symbols, created_at
            ) VALUES (
                'task_v10', 'SUCCESS', '["600519.SH"]', '1d',
                '2025-01-01', '2025-01-10', 2, 2, 0, ?
            );
            """,
            (now,),
        )
        await conn.execute(
            """
            INSERT INTO acquisition_checkpoints (
                task_id, symbol, status, attempts, fetched_rows, updated_at
            ) VALUES ('task_v10', '600519.SH', 'skipped', 0, 0, ?);
            """,
            (now,),
        )
        await conn.commit()

    migrated = SQLiteMetadataManager(db_path=v10_db)
    await migrated.connect()
    try:
        assert await migrated.get_schema_version() == LATEST_SCHEMA_VERSION
        async with migrated.conn.execute(
            "SELECT symbol FROM news_item_symbols WHERE news_id = 'n_v10_1' ORDER BY symbol;"
        ) as cur:
            sym_rows = [str(r[0]) for r in await cur.fetchall()]
        assert sym_rows == ["000858.SZ", "600519.SH"]

        async with migrated.conn.execute(
            "SELECT latest_analysis_id FROM news_items WHERE news_id = 'n_v10_1';"
        ) as cur:
            ana_row = await cur.fetchone()
        assert ana_row is not None and ana_row[0] == "ana_new"

        task_dict = await migrated.get_acquisition_task("task_v10")
        assert task_dict is not None and task_dict["skipped_symbols"] == 1

        # Verify FTS5 queries & short-token LIKE fallback cleanly
        items_by_sym, total_sym = await migrated.query_news_items(symbol="600519.SH")
        assert total_sym == 1 and items_by_sym[0]["importance_level"] == "high"

        items_short_q, total_short = await migrated.query_news_items(q="茅台")
        assert total_short == 1 and items_short_q[0]["news_id"] == "n_v10_1"

        items_long_q, total_long = await migrated.query_news_items(q="贵州茅台")
        assert total_long == 1 and items_long_q[0]["news_id"] == "n_v10_1"
    finally:
        await migrated.close()


@pytest.mark.asyncio
async def test_batch_acquisition_item_flush_and_fts5_triggers(tmp_path: Path) -> None:
    mgr = SQLiteMetadataManager(db_path=tmp_path / "batch_v11.db")
    await mgr.connect()
    try:
        syms = [f"60{i:04d}.SH" for i in range(25)]
        await mgr.create_acquisition_task(
            task_id="task_batch_25",
            symbols=syms,
            timeframe="1d",
            start_date="2025-01-01",
            end_date="2025-02-01",
        )
        updates = []
        for idx, s in enumerate(syms):
            st = "SKIPPED" if idx < 3 else ("FAILED" if idx == 3 else "SUCCESS")
            updates.append(
                {
                    "symbol": s,
                    "status": st,
                    "prev_status": "PENDING",
                    "row_count": 10 if st == "SUCCESS" else 0,
                    "increment_attempts": st != "SKIPPED",
                }
            )
        flushed = await mgr.flush_acquisition_item_updates("task_batch_25", updates)
        assert flushed == 25

        task = await mgr.get_acquisition_task("task_batch_25")
        assert task is not None
        assert task["completed_symbols"] == 24
        assert task["failed_symbols"] == 1
        assert task["skipped_symbols"] == 3

        # Trigger check: insert & query security via FTS5 (`>=3` chars and `<3` chars)
        await mgr.upsert_securities(
            [
                Security(
                    symbol="NVDA.US",
                    name="NVIDIA Corp",
                    en_name="NVIDIA Corporation",
                    pinyin_initials="NVDA",
                    industry="Semiconductors",
                    market=Market.US,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="USD",
                )
            ]
        )
        expr_long = mgr.build_fts5_match_expr("NVDA")
        if mgr.fts_tokenizer != "none":
            assert expr_long is not None
            async with mgr.conn.execute(
                "SELECT COUNT(*) FROM securities_fts WHERE securities_fts MATCH ?;",
                (expr_long,),
            ) as cur:
                row = await cur.fetchone()
            assert row is not None and int(row[0]) == 1

        # Verify news upsert populates junction table & FTS5
        art = NewsArticle(
            news_id="n_trigger_1",
            url_hash="0" * 64,
            title="Semiconductor demand surges globally",
            summary="AI accelerators drive revenue",
            source_name="PRNewswire",
            source_tier="tier1_official",
            category="ai",
            published_at=datetime.now(UTC),
            related_symbols=["NVDA.US"],
            raw_url="https://example.com/nvda",
            provider_id="sec_edgar",
            language="en",
        )
        ins, _dup = await mgr.upsert_news_items([art])
        assert ins == 1
        res_items, res_total = await mgr.query_news_items(symbol="NVDA.US", q="Semiconductor")
        assert res_total == 1 and res_items[0]["news_id"] == "n_trigger_1"
    finally:
        await mgr.close()


def test_news_items_rejects_malformed_since_until_with_422(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "false")
    get_settings.cache_clear()

    orig_engine = market_api._storage_engine
    market_api._storage_engine = None
    app = create_app()
    try:
        with TestClient(app) as client:
            r_bad_since = client.get("/api/v1/news/items?since=not-a-date")
            assert r_bad_since.status_code == 422

            r_bad_until = client.get("/api/v1/news/items?until=2026-13-45")
            assert r_bad_until.status_code == 422

            r_ok = client.get("/api/v1/news/items?since=2025-01-01&until=2026-12-31T23:59:59Z")
            assert r_ok.status_code == 200
    finally:
        market_api._storage_engine = orig_engine
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_dq_center_and_quarantine_093.py
# ==========================================================================

class _ScriptedRawProvider(BaseProvider):
    def __init__(self, df_factory: Any, pid: str = "mock") -> None:
        self._df_factory = df_factory
        self._pid = pid

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A, Market.US, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    async def check_health(self) -> bool:
        return True

    async def fetch_security_list(self, market: Market) -> list[Security]:
        return []

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        _ = (start, end)
        df = self._df_factory()
        return RawProviderResponse(
            symbol=symbol,
            timeframe=timeframe,
            raw_df=df,
            raw_payload_text=df.to_json(orient="records"),
            source_id=self._pid,
            source_interface="unit:scripted",
            volume_unit=VolumeUnit.SHARE,
            request_ts=datetime.now(UTC),
            response_ts=datetime.now(UTC),
            latency_ms=4.0,
            success=not df.empty,
        )


@pytest.mark.asyncio
async def test_acquire_bars_quarantines_dirty_data_and_records_dq_reports(
    tmp_path: Path,
) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        # 1. Clean data -> PASS report + bars written
        clean_df = pd.DataFrame(
            [
                {
                    "date": "2026-03-02",
                    "open": 10.0,
                    "high": 10.5,
                    "low": 9.8,
                    "close": 10.2,
                    "volume": 10000.0,
                    "amount": 102000.0,
                },
                {
                    "date": "2026-03-03",
                    "open": 10.2,
                    "high": 10.6,
                    "low": 10.0,
                    "close": 10.4,
                    "volume": 12000.0,
                    "amount": 124800.0,
                },
            ]
        )
        reg_ok = ProviderRegistry(environment="test", allow_mock=True)
        reg_ok.register(_ScriptedRawProvider(lambda: clean_df))
        svc_ok = AcquisitionService(registry=reg_ok, storage=engine)
        bars, _, _ = await svc_ok.acquire_bars(
            "600519.SH",
            Timeframe.D1,
            datetime(2026, 3, 1, tzinfo=UTC),
            datetime(2026, 3, 10, tzinfo=UTC),
        )
        assert len(bars) == 2

        # 2. Duplicate timestamp dirty batch -> REJECT + quarantine
        dup_df = pd.DataFrame(
            [
                {
                    "date": "2026-03-05",
                    "open": 20.0,
                    "high": 20.5,
                    "low": 19.5,
                    "close": 20.2,
                    "volume": 5000.0,
                    "amount": 101000.0,
                },
                {
                    "date": "2026-03-05",
                    "open": 20.1,
                    "high": 20.8,
                    "low": 19.9,
                    "close": 20.4,
                    "volume": 6000.0,
                    "amount": 122400.0,
                },
            ]
        )
        reg_dup = ProviderRegistry(environment="test", allow_mock=True)
        reg_dup.register(_ScriptedRawProvider(lambda: dup_df))
        svc_dup = AcquisitionService(registry=reg_dup, storage=engine)
        with pytest.raises(DataQualityError):
            await svc_dup.acquire_bars(
                "000001.SZ",
                Timeframe.D1,
                datetime(2026, 3, 1, tzinfo=UTC),
                datetime(2026, 3, 10, tzinfo=UTC),
            )

        # 3. Negative price dirty batch (caught before MarketBar build) -> raw quarantine
        neg_df = pd.DataFrame(
            [
                {
                    "date": "2026-03-06",
                    "open": -5.0,
                    "high": 10.0,
                    "low": -5.0,
                    "close": 9.0,
                    "volume": 1000.0,
                    "amount": 9000.0,
                }
            ]
        )
        reg_neg = ProviderRegistry(environment="test", allow_mock=True)
        reg_neg.register(_ScriptedRawProvider(lambda: neg_df))
        svc_neg = AcquisitionService(registry=reg_neg, storage=engine)
        with pytest.raises(DataQualityError):
            await svc_neg.acquire_bars(
                "300750.SZ",
                Timeframe.D1,
                datetime(2026, 3, 1, tzinfo=UTC),
                datetime(2026, 3, 10, tzinfo=UTC),
            )

        summary = await engine.sqlite.get_quality_summary()
        assert summary["pass_count"] == 1
        assert summary["reject_count"] == 2
        assert summary["active_quarantine_count"] == 2

        q_items, q_total = await engine.sqlite.list_quarantine_records(status="QUARANTINED")
        assert q_total == 2
        assert {it["symbol"] for it in q_items} == {"000001.SZ", "300750.SZ"}
        for rec in q_items:
            assert rec["parquet_path"] and Path(rec["parquet_path"]).is_file()
            assert rec["report_path"] and Path(rec["report_path"]).is_file()
    finally:
        await engine.close()


def test_dq_and_quarantine_api_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_ALLOW_MOCK_DATA", "true")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "data" / "meta.db"))
    get_settings.cache_clear()
    market_module._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        # Seed quality reports + quarantine records via SQLite directly through health init
        res_sum0 = client.get("/api/v1/system/quality/summary")
        assert res_sum0.status_code == 200
        assert res_sum0.json()["total_reports"] == 0

        # Insert 2 quarantine records + 1 quarantine parquet for release test
        import asyncio

        from core.entities import DataQualityReport, DataQualityStatus, MarketBar, QualityViolation

        async def _seed_quar() -> tuple[str, str]:
            st = await market_module.get_storage()
            bar = MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                ts=datetime(2026, 3, 4, tzinfo=UTC),
                open=1500.0,
                high=1510.0,
                low=1495.0,
                close=1505.0,
                volume=1000.0,
                amount=1505000.0,
                source_id="mock",
            )
            rep = DataQualityReport(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                source_id="mock",
                total_rows=1,
                status=DataQualityStatus.REJECT,
                violations=[
                    QualityViolation(
                        rule="RULE_FUTURE_DATE",
                        severity=DataQualityStatus.REJECT,
                        description="Test future bar",
                        affected_rows=1,
                    )
                ],
            )
            pq_p = st.parquet.route_to_quarantine([bar], rep)
            await st.sqlite.insert_quality_report(
                report_id=rep.id.hex,
                symbol="600519.SH",
                timeframe="1d",
                status="REJECT",
                total_bars_checked=1,
                violations=[v.model_dump(mode="json") for v in rep.violations],
                quarantine_id="quar_release_1",
            )
            await st.sqlite.insert_quarantine_record(
                quarantine_id="quar_release_1",
                report_id=rep.id.hex,
                symbol="600519.SH",
                market="cn_a",
                timeframe="1d",
                provider_id="mock",
                row_count=1,
                reason_summary="Future date violation",
                parquet_path=str(pq_p),
                report_path=str(pq_p.with_suffix(".json")),
            )
            await st.sqlite.insert_quarantine_record(
                quarantine_id="quar_dismiss_1",
                report_id=None,
                symbol="000001.SZ",
                market="cn_a",
                timeframe="1d",
                provider_id="mock",
                row_count=2,
                reason_summary="Dismissable test batch",
                parquet_path=str(pq_p),
                report_path=None,
            )
            return "quar_release_1", "quar_dismiss_1"

        q_rel, q_dis = asyncio.run(_seed_quar())

        r_sum = client.get("/api/v1/system/quality/summary")
        assert r_sum.status_code == 200
        assert r_sum.json()["active_quarantine_count"] == 2

        r_rep = client.get("/api/v1/system/quality/reports?status=REJECT")
        assert r_rep.status_code == 200
        assert r_rep.json()["total"] == 1

        # Release one
        rel_resp = client.post(
            f"/api/v1/system/quarantine/{q_rel}/release", json={"note": "Verified"}
        )
        assert rel_resp.status_code == 200
        assert rel_resp.json()["record"]["status"] == "RELEASED"
        assert rel_resp.json()["released_rows"] == 1

        # Dismiss the second
        dis_resp = client.post(
            f"/api/v1/system/quarantine/{q_dis}/dismiss", json={"note": "Ignore"}
        )
        assert dis_resp.status_code == 200
        assert dis_resp.json()["record"]["status"] == "DISMISSED"

        r_sum_end = client.get("/api/v1/system/quality/summary")
        assert r_sum_end.json()["active_quarantine_count"] == 0


# ==========================================================================
# Merged from test_scheduler_and_streaming_compaction_093.py
# ==========================================================================

def _make_bar(symbol: str, day: datetime, close: float) -> MarketBar:
    return MarketBar(
        symbol=symbol,
        timeframe=Timeframe.D1,
        adj_type=AdjustType.NONE,
        ts=day,
        open=close * 0.99,
        high=close * 1.02,
        low=close * 0.98,
        close=close,
        volume=10000.0,
        amount=close * 10000.0,
        source_id="test_src",
        data_origin=DataOrigin.SYNTHETIC_TEST,
    )


@pytest.mark.asyncio
async def test_sqlite_v12_schedules_and_startup_catchup(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        assert await engine.sqlite.get_schema_version() == LATEST_SCHEMA_VERSION == 19
        schedules = await engine.sqlite.list_maintenance_schedules()
        job_ids = {s["job_id"] for s in schedules}
        assert {"auto_compaction", "intraday_prune", "retention_gc", "daily_market_sync"}.issubset(
            job_ids
        )

        # Create in-flight acquisition task left RUNNING across unclean shutdown
        await engine.sqlite.create_acquisition_task(
            task_id="acq_stale_001",
            symbols=["600519.SH"],
            timeframe="1d",
            start_date="2026-01-01",
            end_date="2026-01-10",
            params={},
        )
        await engine.sqlite.update_acquisition_task_status("acq_stale_001", "RUNNING")

        sched = AcquisitionScheduler(storage=engine)
        catchup = await sched.startup_catchup()
        assert catchup["interrupted"]["acquisition_tasks"] == 1

        rec = await engine.sqlite.get_acquisition_task("acq_stale_001")
        assert rec is not None and rec["status"] == "INTERRUPTED"
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_streaming_compaction_cancel_and_row_conservation(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        symbols = ["600519.SH", "000001.SZ", "300750.SZ", "601318.SH"]
        old_base = datetime.now(UTC) - timedelta(days=90)
        for idx, sym in enumerate(symbols):
            bars = [
                _make_bar(sym, old_base - timedelta(days=d), 100.0 + idx + d * 0.5)
                for d in range(5)
            ]
            await engine.write_bars(bars, deferred=False)

        # Mid-pass cancel before cleaning source hot files preserves all data safely
        cancel_ev = threading.Event()
        cancel_ev.set()
        cancelled_rep = engine.parquet.compact(force=True, cancel_event=cancel_ev)
        assert cancelled_rep.cancelled is True

        for sym in symbols:
            df_after_cancel = await engine.read_bars(
                sym, Timeframe.D1, old_base - timedelta(days=10), datetime.now(UTC)
            )
            assert len(df_after_cancel) == 5

        # Full pass without cancellation moves everything into cold buckets with zero loss
        ok_rep = engine.parquet.compact(force=True, throttle_seconds=0.0)
        assert ok_rep.cancelled is False
        assert ok_rep.cold_buckets_written >= 1
        assert ok_rep.rows_compacted == 20
        assert ok_rep.remaining_hot_files == 0

        for sym in symbols:
            df_final = await engine.read_bars(
                sym, Timeframe.D1, old_base - timedelta(days=10), datetime.now(UTC)
            )
            assert len(df_final) == 5
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_full_storage_stats_and_retention_gc(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    engine = CompositeStorageEngine(
        data_root=data_root,
        meta_db_path=data_root / "meta.db",
    )
    await engine.initialise()
    try:
        # Seed raw archive file + obsolete model file on disk so storage quota counts everything
        raw_file = data_root / "raw" / "akshare" / "20250101" / "sample.json.gz"
        raw_file.parent.mkdir(parents=True, exist_ok=True)
        raw_file.write_bytes(b"R" * 4096)

        model_file = data_root / "models" / "old_obsolete_model.pkl"
        model_file.parent.mkdir(parents=True, exist_ok=True)
        model_file.write_bytes(b"M" * 8192)

        stats = await engine.get_storage_stats()
        assert stats["raw_files"] == 1
        assert stats["raw_size_mb"] > 0
        assert stats["models_files"] == 1
        assert stats["models_size_mb"] > 0
        assert stats["total_size_mb"] >= stats["raw_size_mb"] + stats["models_size_mb"]

        # Seed old raw_response_audit pointing to raw_file and verify retention_gc cleans it
        old_ts = (datetime.now(UTC) - timedelta(days=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with engine.sqlite.batch_transaction():
            await engine.sqlite.conn.execute(
                """
                INSERT INTO raw_response_audit (
                    id, provider_name, source_interface, request_ts, request_params,
                    response_status, response_ts, raw_response_hash, normalized_data_hash,
                    symbol, market, row_count, raw_payload_path, transformation_version
                ) VALUES (
                    ?, 'akshare', 'test', ?, '{}', 'OK', ?, 'h1', 'h2',
                    '600519.SH', 'cn_a', 5, ?, 'v2'
                );
                """,
                ("audit_old_1", old_ts, old_ts, str(raw_file)),
            )

        sched = AcquisitionScheduler(storage=engine)
        out = await sched.run_job_now("retention_gc")
        assert out["schedule"]["last_status"] == "SUCCESS"
        assert out["result"]["raw_audit_deleted"] == 1
        assert out["result"]["raw_files_removed"] == 1
        assert not raw_file.exists()
    finally:
        await engine.close()


def test_schedules_api_endpoints_and_token_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "data" / "meta.db"))
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true")
    monkeypatch.setenv("MIE_API_TOKEN", "sched-secret-token-093")
    get_settings.cache_clear()
    market_module._storage_engine = None

    app = create_app()
    headers = {"Authorization": "Bearer sched-secret-token-093"}
    with TestClient(app) as client:
        assert client.get("/api/v1/system/schedules").status_code == 401
        resp = client.get("/api/v1/system/schedules", headers=headers)
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) >= 4

        upd = client.put(
            "/api/v1/system/schedules/intraday_prune",
            json={"enabled": False, "interval_seconds": 7200},
            headers=headers,
        )
        assert upd.status_code == 200
        assert upd.json()["enabled"] is False
        assert upd.json()["interval_seconds"] == 7200

        run_resp = client.post(
            "/api/v1/system/schedules/intraday_prune/run",
            headers=headers,
        )
        assert run_resp.status_code == 200
        assert run_resp.json()["schedule"]["last_status"] == "SUCCESS"


# ==========================================================================
# Merged from test_analytics_cache_091.py
# ==========================================================================

def _bars(count: int) -> list[MarketBar]:
    base = datetime(2025, 1, 2, tzinfo=UTC)
    items: list[MarketBar] = []
    for i in range(count):
        px = 100.0 + i * 0.5
        items.append(
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.QFQ,
                ts=base + timedelta(days=i),
                open=px,
                high=px + 1.0,
                low=px - 1.0,
                close=px,
                volume=100_000.0 + i,
                amount=px * 100_000.0,
                source_id="test",
            )
        )
    return items


def test_cross_limit_queries_never_duplicate_or_corrupt_tail() -> None:
    mgr = AnalyticsCacheManager()
    full_bars = _bars(120)
    tail_50 = full_bars[-50:]
    tail_100 = full_bars[-100:]

    df_50, hit1 = mgr.get_or_compute(
        "600519.SH", Timeframe.D1, AdjustType.QFQ, tail_50, exchange_tz="Asia/Shanghai"
    )
    assert hit1 is False
    assert df_50.height == 50

    # Prior bug: len(100) > len(50) sliced bars[50:] and returned stale/corrupted concat
    df_100, hit2 = mgr.get_or_compute(
        "600519.SH", Timeframe.D1, AdjustType.QFQ, tail_100, exchange_tz="Asia/Shanghai"
    )
    assert hit2 is False
    assert df_100.height == 100
    assert df_100["ts"].n_unique() == 100
    assert df_100["ts"][0] == tail_100[0].ts
    assert df_100["ts"][-1] == tail_100[-1].ts

    # Repeating exact limit=100 query hits cache cleanly
    df_100_cached, hit3 = mgr.get_or_compute(
        "600519.SH", Timeframe.D1, AdjustType.QFQ, tail_100, exchange_tz="Asia/Shanghai"
    )
    assert hit3 is True
    assert df_100_cached.height == 100

    # Changing kwargs (exchange_tz) generates a distinct key without false hit
    _, hit4 = mgr.get_or_compute(
        "600519.SH", Timeframe.D1, AdjustType.QFQ, tail_100, exchange_tz="America/New_York"
    )
    assert hit4 is False


def test_c04_parse_data_origin_and_data_view_defaults() -> None:
    import polars as pl

    from core.data_view import _df_to_bars

    cases: list[tuple[object, DataOrigin]] = [
        (None, DataOrigin.UNKNOWN),
        ("", DataOrigin.UNKNOWN),
        ("   ", DataOrigin.UNKNOWN),
        ("DataOrigin.REAL_PROVIDER", DataOrigin.REAL_PROVIDER),
        ("DataOrigin.SYNTHETIC_TEST", DataOrigin.SYNTHETIC_TEST),
        ("DataOrigin.MANUAL_IMPORT", DataOrigin.MANUAL_IMPORT),
        ("DataOrigin.UNKNOWN", DataOrigin.UNKNOWN),
        ("DataOrigin.BOGUS", DataOrigin.UNKNOWN),
        ("real_provider", DataOrigin.REAL_PROVIDER),
        (" real_provider ", DataOrigin.REAL_PROVIDER),
        ("REAL_PROVIDER", DataOrigin.UNKNOWN),
        ("manual_import", DataOrigin.MANUAL_IMPORT),
        ("synthetic_test", DataOrigin.SYNTHETIC_TEST),
        ("unknown", DataOrigin.UNKNOWN),
        ("bogus", DataOrigin.UNKNOWN),
        (123, DataOrigin.UNKNOWN),
        (DataOrigin.REAL_PROVIDER, DataOrigin.REAL_PROVIDER),
    ]
    for raw, expected in cases:
        assert parse_data_origin(raw) is expected, f"raw={raw!r}"

    df = pl.DataFrame(
        [
            {
                "ts": datetime(2026, 1, 2, tzinfo=UTC),
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "volume": 100.0,
                "data_origin": "DataOrigin.REAL_PROVIDER",
            }
        ]
    )
    bars = _df_to_bars(df, symbol="600519.SH", timeframe=Timeframe.D1, adj_type=AdjustType.QFQ)
    assert len(bars) == 1
    assert bars[0].amount == 0.0
    assert bars[0].source_id == "local_store"
    assert bars[0].source_interface == "local_store"
    assert bars[0].data_origin is DataOrigin.REAL_PROVIDER
    assert bars[0].timeframe is Timeframe.D1
    assert bars[0].adj_type is AdjustType.QFQ
    assert bars[0].fetched_at.tzinfo is not None


@pytest.mark.asyncio
async def test_c04_cache_warmup_strict_origin_and_fields() -> None:
    import polars as pl

    from analysis.cache import warmup_storage_and_watchlist_caches

    class _FakeSqlite:
        async def get_storage_overview(self) -> dict[str, Any]:
            return {"cached_securities_count": 1, "latest_bar_date": "2026-01-02"}

        async def list_watchlist(self) -> list[dict[str, Any]]:
            return [{"symbol": "600519.SH"}]

    class _FakeStorage:
        def __init__(self, frame: pl.DataFrame) -> None:
            self.sqlite = _FakeSqlite()
            self._frame = frame

        def read_panel(self, *_args: Any, **_kwargs: Any) -> pl.DataFrame:
            return self._frame

    ok_df = pl.DataFrame(
        [
            {
                "symbol": "600519.SH",
                "ts": datetime(2026, 1, 2, tzinfo=UTC),
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.5,
                "volume": 100.0,
                "amount": 1050.0,
                "data_origin": "DataOrigin.REAL_PROVIDER",
                "fetched_at": datetime(2026, 1, 2, tzinfo=UTC),
            }
        ]
    )
    res_ok = await warmup_storage_and_watchlist_caches(_FakeStorage(ok_df))
    assert res_ok == {"securities": 1, "warmed_symbols": 1}

    # Missing required strict field `amount` or `fetched_at` must not silently default
    missing_amt_df = ok_df.drop("amount")
    res_bad = await warmup_storage_and_watchlist_caches(_FakeStorage(missing_amt_df))
    assert res_bad == {"securities": 1, "warmed_symbols": 0}


@pytest.mark.asyncio
async def test_c05_coverage_upsert_normal_vs_delta_and_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / "c05_cov.db"
    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        mgr.sync_batch_commit_writes(
            [
                {
                    "symbol": "600519.SH",
                    "timeframe": "1d",
                    "start_date": "2026-01-02T00:00:00+00:00",
                    "end_date": "2026-01-04T00:00:00+00:00",
                    "row_count": 10,
                    "file_path": "/old/600519.parquet",
                    "file_hash": "hash_old",
                    "quality_status": "PASS",
                },
                {
                    "symbol": "000001.SZ",
                    "timeframe": "1d",
                    "start_date": "2026-01-02T00:00:00+00:00",
                    "end_date": "2026-01-04T00:00:00+00:00",
                    "row_count": 10,
                    "file_path": "/old/000001.parquet",
                    "file_hash": "hash_old_2",
                    "quality_status": "PASS",
                },
            ]
        )
        # Mixed batch: normal keeps max(10, 3)=10 & old path/hash; delta adds 10+3=13
        mgr.sync_batch_commit_writes(
            [
                {
                    "symbol": "600519.SH",
                    "timeframe": "1d",
                    "start_date": None,
                    "end_date": "2026-01-05T00:00:00+00:00",
                    "row_count": 3,
                    "file_path": "",
                    "file_hash": "",
                    "quality_status": "WARN",
                },
                {
                    "symbol": "000001.SZ",
                    "timeframe": "1d",
                    "start_date": "2026-01-01T00:00:00+00:00",
                    "end_date": None,
                    "row_count": 3,
                    "file_path": "/new/000001.parquet",
                    "file_hash": "hash_new_2",
                    "quality_status": "PASS",
                    "row_count_is_delta": True,
                },
            ]
        )
        # Inject failure on 2nd write via trigger and verify atomic rollback across reconnect
        s_conn = mgr.get_sync_connection()
        s_conn.execute(
            """
            CREATE TRIGGER abort_c05_second
            BEFORE UPDATE ON bar_coverage
            WHEN NEW.symbol = '000001.SZ' AND NEW.row_count = 999
            BEGIN
                SELECT RAISE(ABORT, 'injected_cov_failure');
            END;
            """
        )
        s_conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected_cov_failure"):
            mgr.sync_batch_commit_writes(
                [
                    {
                        "symbol": "600519.SH",
                        "timeframe": "1d",
                        "start_date": "2025-12-01T00:00:00+00:00",
                        "end_date": "2026-01-10T00:00:00+00:00",
                        "row_count": 500,
                        "file_path": "/bad/600519.parquet",
                        "file_hash": "hash_bad",
                    },
                    {
                        "symbol": "000001.SZ",
                        "timeframe": "1d",
                        "start_date": "2026-01-01T00:00:00+00:00",
                        "end_date": "2026-01-10T00:00:00+00:00",
                        "row_count": 999,
                        "file_path": "/bad/000001.parquet",
                        "file_hash": "hash_bad_2",
                    },
                ]
            )
    finally:
        await mgr.close()

    reopened = SQLiteMetadataManager(db_path=db_path)
    await reopened.connect()
    try:
        rows = await reopened._fetch_all(
            "SELECT symbol, start_date, end_date, row_count, file_path, file_hash, quality_status "
            "FROM bar_coverage ORDER BY symbol ASC;"
        )
        by_sym = {str(r[0]): tuple(r[1:]) for r in rows}
        assert by_sym["600519.SH"] == (
            "2026-01-02T00:00:00+00:00",
            "2026-01-05T00:00:00+00:00",
            10,
            "/old/600519.parquet",
            "hash_old",
            "WARN",
        )
        assert by_sym["000001.SZ"] == (
            "2026-01-01T00:00:00+00:00",
            "2026-01-04T00:00:00+00:00",
            13,
            "/new/000001.parquet",
            "hash_new_2",
            "PASS",
        )
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_c06_task_item_and_checkpoint_parity_and_rollback(tmp_path: Path) -> None:
    db_path = tmp_path / "c06_tasks.db"
    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        for tid in ("t_single", "t_batch"):
            await mgr.create_acquisition_task(
                tid, ["600519.SH"], "1d", "2026-01-01", "2026-01-10"
            )
        assert await mgr.flush_acquisition_item_updates("t_batch", []) == 0

        steps = [
            ("PAUSED", "PENDING", 0, "paused_once"),
            ("FAILED", "PAUSED", 2, "err1"),
            ("INTERRUPTED", "FAILED", 2, "boom"),
        ]
        for st, prev, rows, err in steps:
            await mgr.update_acquisition_task_item(
                "t_single", "600519.SH", st, row_count=rows, error_message=err
            )
            await mgr.flush_acquisition_item_updates(
                "t_batch",
                [
                    {
                        "symbol": "600519.SH",
                        "status": st,
                        "prev_status": prev,
                        "row_count": rows,
                        "error_message": err,
                    }
                ],
            )
        chk_s = (await mgr.get_acquisition_checkpoints("t_single"))[0]
        chk_b = (await mgr.get_acquisition_checkpoints("t_batch"))[0]
        assert (chk_s["status"], chk_s["attempts"], chk_s["last_error"], chk_s["fetched_rows"]) == (
            "failed", 2, "boom", 2
        )
        assert (chk_b["status"], chk_b["attempts"], chk_b["last_error"], chk_b["fetched_rows"]) == (
            "failed", 2, "boom", 2
        )

        # Inject failure on 2nd checkpoint row in multi-symbol batch -> atomic rollback
        await mgr.create_acquisition_task(
            "t_rb", ["600519.SH", "000001.SZ"], "1d", "2026-01-01", "2026-01-10"
        )
        await mgr.conn.execute(
            """
            CREATE TRIGGER abort_c06_second
            BEFORE UPDATE ON acquisition_checkpoints
            WHEN NEW.task_id = 't_rb' AND NEW.symbol = '000001.SZ'
            BEGIN
                SELECT RAISE(ABORT, 'injected_chk_failure');
            END;
            """
        )
        await mgr.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected_chk_failure"):
            await mgr.flush_acquisition_item_updates(
                "t_rb",
                [
                    {
                        "symbol": "600519.SH",
                        "status": "SUCCESS",
                        "prev_status": "PENDING",
                        "row_count": 5,
                    },
                    {
                        "symbol": "000001.SZ",
                        "status": "FAILED",
                        "prev_status": "PENDING",
                        "row_count": 0,
                    },
                ],
            )
    finally:
        await mgr.close()

    reopened = SQLiteMetadataManager(db_path=db_path)
    await reopened.connect()
    try:
        items = await reopened.get_acquisition_task_items("t_rb")
        assert [(it["symbol"], it["status"], it["row_count"]) for it in items] == [
            ("600519.SH", "PENDING", 0),
            ("000001.SZ", "PENDING", 0),
        ]
        chks = await reopened.get_acquisition_checkpoints("t_rb")
        assert [(c["symbol"], c["status"], c["attempts"]) for c in chks] == [
            ("000001.SZ", "pending", 0),
            ("600519.SH", "pending", 0),
        ]
        task_rb = await reopened.get_acquisition_task("t_rb")
        assert task_rb is not None
        assert (
            task_rb["completed_symbols"],
            task_rb["failed_symbols"],
            task_rb["skipped_symbols"],
        ) == (0, 0, 0)
    finally:
        await reopened.close()

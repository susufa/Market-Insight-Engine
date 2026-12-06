"""
tests/unit/test_market_profile_061.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit & API tests for Market Insight Engine 0.6.1 Global MarketProfile foundation,
SQLite V4 -> V5 lossless migration, DST exchange-local trade dates, and /api/v1/market/* metadata.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
import storage.sqlite_meta as sqlite_meta_module
from api.app import app
from core.entities import (
    AssetType,
    DataOrigin,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.market_profile import (
    MARKET_PROFILES,
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    list_market_profiles,
    normalize_symbol,
    to_exchange_trade_date,
)
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, SQLiteMetadataManager


def test_global_market_profiles_completeness_and_immutability() -> None:
    profiles = list_market_profiles()
    assert [p.region for p in profiles] == ["CN", "HK", "TW", "JP", "KR", "US"]
    assert len(MARKET_PROFILES) == 6

    cn = get_market_profile("cn")
    assert cn.timezone == "Asia/Shanghai"
    assert cn.currency == "CNY"
    assert cn.currency_symbol == "¥"
    assert cn.default_color_scheme == "CN"
    assert cn.exchanges == ("SSE", "SZSE", "BSE")
    assert cn.live_supported is True

    for region in ("CN", "HK", "TW", "JP", "KR", "US"):
        prof = get_market_profile(region)
        assert prof.live_supported is True
    for region in ("TW", "JP", "KR"):
        prof = get_market_profile(region)
        assert prof.currency in {"TWD", "JPY", "KRW"}

    with pytest.raises(FrozenInstanceError):
        cn.currency = "USD"  # type: ignore[misc]


def test_strict_listing_region_classification_and_normalize_symbol() -> None:
    # US-listed Chinese ADRs strictly classify as US
    assert infer_listing_region("BABA.US", "CN_A") == "US"
    assert infer_listing_region("PDD.US", "CN_HK") == "US"
    assert infer_exchange_code("BABA.US") == "US"
    assert infer_exchange_code("600519.SH") == "SSE"
    assert infer_exchange_code("000001.SH") == "SSE"
    assert infer_exchange_code("00700.HK") == "HKEX"

    assert normalize_symbol("00700.hk") == "00700.HK"
    assert normalize_symbol("000001", default_region="CN") == "000001.SZ"
    assert normalize_symbol("sh000001") == "000001.SH"
    assert normalize_symbol("AAPL", default_region="US") == "AAPL.US"


def test_exchange_local_trade_date_with_us_dst() -> None:
    # 2026-07-15 04:30 UTC: EDT (UTC-4) -> 00:30 local on 2026-07-15
    summer_utc = datetime(2026, 7, 15, 4, 30, tzinfo=UTC)
    assert to_exchange_trade_date(summer_utc, "US") == "2026-07-15"

    # 2026-01-15 04:30 UTC: EST (UTC-5) -> 23:30 local on 2026-01-14
    winter_utc = datetime(2026, 1, 15, 4, 30, tzinfo=UTC)
    assert to_exchange_trade_date(winter_utc, "US") == "2026-01-14"

    # Asia/Shanghai (UTC+8): 2026-01-14 17:00 UTC -> 01:00 on 2026-01-15
    cn_utc = datetime(2026, 1, 14, 17, 0, tzinfo=UTC)
    assert to_exchange_trade_date(cn_utc, "CN") == "2026-01-15"


@pytest.mark.asyncio
async def test_sqlite_v4_to_v5_lossless_migration_and_backfill(tmp_path: Path) -> None:
    db_path = tmp_path / "v4_legacy.db"
    async with aiosqlite.connect(db_path) as conn:
        for ver in range(1, 5):
            fn = dict(sqlite_meta_module.MIGRATIONS)[ver]
            await fn(conn)
        await conn.execute(
            """
            INSERT INTO securities
            (symbol, name, en_name, pinyin_initials, industry, market, asset_type,
             listing_status, listed_date, delisted_date, currency, updated_at)
            VALUES
            ('600519.SH', '贵州茅台', 'Kweichow Moutai', 'gzmt', '白酒', 'CN_A', 'stock',
             'listed', NULL, NULL, 'CNY', '2026-01-01T00:00:00+00:00'),
            ('BABA.US', '阿里巴巴', 'Alibaba', 'albb', '互联网', 'US', 'stock',
             'listed', NULL, NULL, 'CNY', '2026-01-01T00:00:00+00:00'),
            ('00700.HK', '腾讯控股', 'Tencent', 'txkg', '互联网', 'CN_HK', 'stock',
             'listed', NULL, NULL, 'HKD', '2026-01-01T00:00:00+00:00'),
            ('000001.SH', '上证指数', 'SSE Composite', 'szzs', '指数', 'INDEX', 'index',
             'listed', NULL, NULL, 'CNY', '2026-01-01T00:00:00+00:00');
            """
        )
        await conn.execute("PRAGMA user_version = 4;")
        await conn.commit()

    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        assert LATEST_SCHEMA_VERSION >= 5
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION

        with sqlite3.connect(db_path) as check:
            cols = {r[1] for r in check.execute("PRAGMA table_info(securities);").fetchall()}
            assert {"region", "exchange"}.issubset(cols)
            idx = {
                r[0]
                for r in check.execute(
                    "SELECT name FROM sqlite_master WHERE type='index';"
                ).fetchall()
            }
            assert "idx_securities_region_symbol" in idx

        baba = await mgr.get_security("BABA.US")
        assert baba is not None
        assert baba.region == "US"
        assert baba.exchange == "US"
        assert baba.currency == "USD"

        sse = await mgr.get_security("000001.SH")
        assert sse is not None
        assert sse.region == "CN"
        assert sse.exchange == "SSE"
        assert sse.currency == "CNY"

        hk_rows = await mgr.list_all_securities(regions=["HK", "US"])
        assert [r["symbol"] for r in hk_rows] == ["00700.HK", "BABA.US"]
    finally:
        await mgr.close()


def test_market_api_profiles_region_filter_and_quote_metadata(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
    )
    asyncio.run(engine.initialise())
    orig_engine = market_module._storage_engine
    market_module._storage_engine = engine
    market_module._bars_cache.clear()

    try:
        secs = [
            Security(
                symbol="600519.SH",
                name="贵州茅台",
                market=Market.CN_A,
                asset_type=AssetType.STOCK,
                currency="CNY",
            ),
            Security(
                symbol="00700.HK",
                name="腾讯控股",
                market=Market.CN_HK,
                asset_type=AssetType.STOCK,
                currency="HKD",
            ),
            Security(
                symbol="AAPL.US",
                name="Apple",
                market=Market.US,
                asset_type=AssetType.STOCK,
                currency="USD",
            ),
        ]
        asyncio.run(engine.sqlite.upsert_securities(secs))

        aapl_bar = MarketBar(
            symbol="AAPL.US",
            timeframe=Timeframe.D1,
            ts=datetime(2026, 7, 15, 4, 30, tzinfo=UTC),
            open=210.0,
            high=215.0,
            low=209.0,
            close=214.5,
            volume=1_000_000.0,
            amount=214_500_000.0,
            source_id="test_seed",
            data_origin=DataOrigin.REAL_PROVIDER,
        )
        asyncio.run(engine.write_bars([aapl_bar]))

        client = TestClient(app)

        prof_resp = client.get("/api/v1/market/profiles")
        assert prof_resp.status_code == 200
        prof_data = prof_resp.json()
        assert prof_data["total"] == 6
        assert {p["region"] for p in prof_data["profiles"]} == {"CN", "HK", "US", "TW", "JP", "KR"}

        reg_resp = client.get("/api/v1/market/securities?region=HK,US")
        assert reg_resp.status_code == 200
        items = reg_resp.json()["items"]
        assert [i["symbol"] for i in items] == ["00700.HK", "AAPL.US"]
        assert items[1]["region"] == "US"
        assert items[1]["exchange"] == "US"

        quote_resp = client.get("/api/v1/market/quote?symbol=AAPL.US")
        assert quote_resp.status_code == 200
        q_json = quote_resp.json()
        assert q_json["region"] == "US"
        assert q_json["exchange"] == "US"
        assert q_json["currency"] == "USD"
        assert q_json["exchange_tz"] == "America/New_York"
        assert q_json["last_trade_date"] == "2026-07-15"

        bars_resp = client.get("/api/v1/market/bars?symbol=AAPL.US&timeframe=1d")
        assert bars_resp.status_code == 200
        b_json = bars_resp.json()
        assert b_json["region"] == "US"
        assert b_json["currency"] == "USD"
        assert b_json["exchange_tz"] == "America/New_York"
        assert b_json["last_trade_date"] == "2026-07-15"
    finally:
        asyncio.run(engine.close())
        market_module._storage_engine = orig_engine
        market_module._bars_cache.clear()

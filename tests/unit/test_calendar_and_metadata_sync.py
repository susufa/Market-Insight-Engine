"""
tests/unit/test_calendar_and_metadata_sync.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Step 10 verification suite covering:
1. Multi-year trading calendar (2025-2027 CN_A & HKEX), market-isolated annual holidays
   (CN_HK opens on non-weekend Oct 2 / Oct 3 while CN_A is closed), and SQLite overrides.
2. Dynamic sectors endpoint (/api/v1/analysis/sectors):
   - empty sector_constituents + empty watchlist -> 0 sectors + helpful hint
   - empty sector_constituents + non-empty watchlist -> watchlist fallback group
   - synced sector_constituents -> dynamic sector rankings
3. Metadata synchronization service & API (POST /api/v1/acquisition/metadata/sync):
   - auth 401 enforcement & invalid symbol 422 rejection
   - targets: securities, trading_calendar, sectors, adjustments
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_api
import api.v1.analysis as analysis_api
import api.v1.market as market_api
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import (
    AdjustType,
    AssetType,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from quality.calendar import TradingCalendar
from storage.composite_engine import CompositeStorageEngine

_TEST_TOKEN = "step10_metadata_sync_bearer_token_1234567890"


@pytest.fixture()
def isolated_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("MIE_AUTH_ENABLED", "true")
    monkeypatch.setenv("MIE_API_TOKEN", _TEST_TOKEN)
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    TradingCalendar.clear_dynamic_overrides()

    market_api._storage_engine = None
    acq_api._task_manager = None
    analysis_api._analytics_cache.invalidate_all()

    app = create_app()
    with TestClient(app) as client:
        yield client

    if acq_api._task_manager is not None:
        asyncio.run(acq_api.shutdown_task_manager())
    if market_api._storage_engine is not None:
        asyncio.run(market_api._storage_engine.close())
        market_api._storage_engine = None
    TradingCalendar.clear_dynamic_overrides()
    analysis_api._analytics_cache.invalidate_all()
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()


def _seed_stock_bars(symbol: str, start_price: float = 100.0, step: float = 1.5) -> None:
    async def _write() -> None:
        engine = await market_api.get_storage()
        assert isinstance(engine, CompositeStorageEngine)
        sec = Security(
            symbol=symbol,
            name=f"证券_{symbol}",
            market=Market.CN_A,
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="CNY",
        )
        await engine.sqlite.upsert_securities([sec])
        bars: list[MarketBar] = []
        base_dt = datetime(2025, 1, 2, tzinfo=UTC)
        for i in range(10):
            dt = base_dt + timedelta(days=i)
            p = start_price + i * step
            bars.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=dt,
                    open=round(p - 0.5, 2),
                    high=round(p + 1.0, 2),
                    low=round(p - 1.0, 2),
                    close=round(p, 2),
                    volume=1_000_000.0 + i * 50_000.0,
                    amount=(1_000_000.0 + i * 50_000.0) * p,
                    source_id="unit_test",
                )
            )
        await engine.write_bars(bars)

    asyncio.run(_write())


# --------------------------------------------------------------------------- #
# 1. Trading Calendar Cross-Year & Market Isolation Tests
# --------------------------------------------------------------------------- #


def test_calendar_2025_to_2027_and_hk_october_divergence() -> None:
    TradingCalendar.clear_dynamic_overrides()

    # 2027 CN_A statutory holidays vs normal workdays
    assert TradingCalendar.is_trading_day(date(2027, 2, 8), Market.CN_A) is False  # Spring Festival
    assert TradingCalendar.is_trading_day(date(2027, 2, 15), Market.CN_A) is True
    assert TradingCalendar.is_trading_day(date(2027, 10, 1), Market.CN_A) is False

    # Critical National Day divergence: CN_HK opens on non-weekend Oct 2 / Oct 4
    assert TradingCalendar.is_trading_day(date(2026, 10, 2), Market.CN_A) is False
    assert TradingCalendar.is_trading_day(date(2026, 10, 2), Market.CN_HK) is True

    assert TradingCalendar.is_trading_day(date(2027, 10, 4), Market.CN_A) is False
    assert TradingCalendar.is_trading_day(date(2027, 10, 4), Market.CN_HK) is True

    # 2025-2027 HKEX-specific holidays (Good Friday / Easter / Buddha's Birthday / Christmas)
    assert TradingCalendar.is_trading_day(date(2025, 4, 18), Market.CN_HK) is False
    assert TradingCalendar.is_trading_day(date(2026, 4, 3), Market.CN_HK) is False
    assert TradingCalendar.is_trading_day(date(2026, 5, 25), Market.CN_HK) is False
    assert TradingCalendar.is_trading_day(date(2027, 3, 26), Market.CN_HK) is False
    assert TradingCalendar.is_trading_day(date(2027, 12, 27), Market.CN_HK) is False
    assert TradingCalendar.is_trading_day(date(2027, 12, 27), Market.CN_A) is True


def test_sqlite_dynamic_trading_calendar_overrides_static(isolated_client: TestClient) -> None:
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}
    target_workday = date(2026, 11, 4)  # Normally open Wednesday
    assert TradingCalendar.is_trading_day(target_workday, Market.CN_A) is True

    sync_resp = isolated_client.post(
        "/api/v1/acquisition/metadata/sync",
        json={
            "target": "trading_calendar",
            "market": "CN_A",
            "records": [
                {
                    "trade_date": "2026-11-04",
                    "is_open": False,
                    "holiday_name": "Temporary Exchange Maintenance Closure",
                    "source": "exchange_notice",
                }
            ],
        },
        headers=headers,
    )
    assert sync_resp.status_code == 200
    body = sync_resp.json()
    assert body["target"] == "trading_calendar"
    assert body["synced_count"] == 1
    assert TradingCalendar.is_trading_day(target_workday, Market.CN_A) is False


# --------------------------------------------------------------------------- #
# 2. Dynamic Sectors Endpoint & Graceful Watchlist Fallback
# --------------------------------------------------------------------------- #


def test_dynamic_sectors_empty_watchlist_fallback_and_synced_sectors(
    isolated_client: TestClient,
) -> None:
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}

    # 1. Both sector_constituents and watchlist empty -> 0 sectors + helpful hint
    empty_resp = isolated_client.get("/api/v1/analysis/sectors", headers=headers)
    assert empty_resp.status_code == 200
    empty_data = empty_resp.json()
    assert empty_data["total_sectors"] == 0
    assert empty_data["sectors"] == []
    assert empty_data["hint"] is not None

    # Seed market bars for two custom test symbols (NOT in old hardcoded 6-sector map)
    _seed_stock_bars("600009.SH", start_price=40.0, step=1.2)
    _seed_stock_bars("000333.SZ", start_price=60.0, step=2.0)

    # 2. Add one stock to watchlist while sector_constituents still empty -> "自选股分组"
    async def _add_watchlist() -> None:
        engine = await market_api.get_storage()
        await engine.sqlite.upsert_watchlist_item("600009.SH", note="机场测试", sort_order=0)

    asyncio.run(_add_watchlist())
    wl_resp = isolated_client.get("/api/v1/analysis/sectors", headers=headers)
    assert wl_resp.status_code == 200
    wl_data = wl_resp.json()
    assert wl_data["total_sectors"] == 1
    assert wl_data["sectors"][0]["sector_name"] == "自选股分组"
    assert "本地自选股分组" in wl_data["sectors"][0]["constituents_source"]

    # 3. Sync dynamic sectors -> replaces fallback with synced industry groupings
    sync_resp = isolated_client.post(
        "/api/v1/acquisition/metadata/sync",
        json={
            "target": "sectors",
            "records": [
                {
                    "sector_name": "航空枢纽",
                    "symbol": "600009.SH",
                    "security_name": "上海机场",
                    "source": "sw_dynamic",
                },
                {
                    "sector_name": "白电龙头",
                    "symbol": "000333.SZ",
                    "security_name": "美的集团",
                    "source": "sw_dynamic",
                },
            ],
        },
        headers=headers,
    )
    assert sync_resp.status_code == 200
    assert sync_resp.json()["synced_count"] == 2

    dyn_resp = isolated_client.get("/api/v1/analysis/sectors", headers=headers)
    assert dyn_resp.status_code == 200
    dyn_data = dyn_resp.json()
    assert dyn_data["total_sectors"] == 2
    sector_names = {s["sector_name"] for s in dyn_data["sectors"]}
    assert sector_names == {"航空枢纽", "白电龙头"}


# --------------------------------------------------------------------------- #
# 3. Metadata Sync API Security, Adjustments & Securities Coverage
# --------------------------------------------------------------------------- #


def test_metadata_sync_auth_validation_securities_and_adjustments(
    isolated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}

    # Unauthenticated -> 401
    unauth = isolated_client.post(
        "/api/v1/acquisition/metadata/sync",
        json={"target": "sectors", "records": []},
    )
    assert unauth.status_code == 401

    # Invalid symbol in sectors -> 422
    bad_sym = isolated_client.post(
        "/api/v1/acquisition/metadata/sync",
        json={
            "target": "sectors",
            "records": [{"sector_name": "测试板块", "symbol": "../../BAD"}],
        },
        headers=headers,
    )
    assert bad_sym.status_code == 422

    # Sync adjustment events -> persisted to SQLite adjustment_events
    adj_resp = isolated_client.post(
        "/api/v1/acquisition/metadata/sync",
        json={
            "target": "adjustments",
            "symbol": "600519.SH",
            "records": [
                {
                    "ex_date": "2026-06-20",
                    "cash_dividend": 2.58,
                    "bonus_ratio": 0.0,
                    "rights_ratio": 0.0,
                    "rights_price": 0.0,
                    "source_id": "unit_test_corp",
                }
            ],
        },
        headers=headers,
    )
    assert adj_resp.status_code == 200
    assert adj_resp.json()["target"] == "adjustments"
    assert adj_resp.json()["synced_count"] == 1

    async def _check_adj() -> int:
        engine = await market_api.get_storage()
        events = await engine.sqlite.get_adjustment_events(
            "600519.SH",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 12, 31, tzinfo=UTC),
        )
        return len(events)

    assert asyncio.run(_check_adj()) == 1

    # Sync securities with mocked provider fetch_security_list
    async def _fake_fetch_securities(self: object, market: Market) -> list[Security]:
        return [
            Security(
                symbol="600519.SH",
                name="贵州茅台",
                market=market,
                asset_type=AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                currency="CNY",
            )
        ]

    monkeypatch.setattr(
        "acquisition.providers.akshare_provider.AKShareProvider.fetch_security_list",
        _fake_fetch_securities,
    )
    sec_resp = isolated_client.post(
        "/api/v1/acquisition/metadata/sync",
        json={"target": "securities", "market": "CN_A"},
        headers=headers,
    )
    assert sec_resp.status_code == 200
    assert sec_resp.json()["target"] == "securities"
    assert sec_resp.json()["synced_count"] == 1

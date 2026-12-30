"""
tests/unit/test_market_catalog.py
Consolidated domain test suite merged from:
  - test_api_market.py
  - test_api_watchlist.py
  - test_api_provider_config.py
  - test_catalog_and_polish_047.py
  - test_catalog_region_counts_064.py
  - test_catalog_sync_and_resolve_063.py
  - test_global_catalog_and_indices_062.py
  - test_index_stock_routing_fix_061.py
  - test_market_profile_061.py
  - test_tw_jp_kr_markets_063.py
  - test_fx_service_063.py
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import socket
import sqlite3
import ssl
import subprocess
import sys
import types
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
import storage.sqlite_meta as sqlite_meta_module
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.catalog_seed import (
    clean_security_display_name,
    get_builtin_seed_map,
    is_placeholder_security_name,
    load_builtin_catalog_seed,
    load_global_catalog_seed,
)
from acquisition.global_catalog import (
    extract_jpx_xlsx_url,
    parse_hk_sina_records,
    parse_hkex_xlsx_bytes,
    parse_jpx_excel_bytes,
    parse_krx_kind_html,
    parse_nasdaq_trader_listed,
    parse_sec_edgar_tickers,
    parse_twse_tpex_daily_etfs,
    parse_twse_tpex_stocks,
    sync_region_exchange_catalog,
)
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.baostock_provider import BaoStockProvider, to_baostock_code
from acquisition.providers.yahoo_provider import (
    YahooFinanceProvider,
    from_yahoo_ticker,
    to_yahoo_ticker,
)
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService, infer_market_from_symbol
from acquisition.service import infer_market_from_symbol as service_infer_market
from acquisition.task_manager import AcquisitionTaskManager
from api.app import app, create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import (
    AdjustmentEvent,
    AdjustType,
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.exceptions import DataQualityError, DataSourceRateLimitError, DataSourceUnavailableError
from core.fx_service import (
    STATIC_FALLBACK_RATES_PER_USD,
    SUPPORTED_FX_CURRENCIES,
    FxRateService,
    FxRatesSnapshot,
    compute_rates_to_cny,
    convert_currency,
)
from core.market_profile import (
    MARKET_PROFILES,
    check_index_price_plausibility,
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    is_index_symbol,
    list_market_profiles,
    normalize_symbol,
    to_exchange_trade_date,
)
from core.provider_config import get_provider_secrets_path
from desktop.display import (
    APP_USER_MODEL_ID,
    apply_window_icon,
    resolve_desktop_icon_path,
    set_process_app_user_model_id,
)
from desktop.launcher import install_no_console_subprocess_patch
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import infer_market_from_symbol as parquet_infer_market
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, SQLiteMetadataManager

# ==========================================================================
# Merged from test_api_market.py
# ==========================================================================

client = TestClient(app)


@pytest.fixture
def mock_storage(tmp_path: Path) -> Generator[CompositeStorageEngine, None, None]:
    """Provide an isolated, seeded CompositeStorageEngine for API testing."""
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
    )
    import asyncio

    asyncio.run(engine.initialise())

    # Set as the active engine for the router
    orig_engine = market_module._storage_engine
    market_module._storage_engine = engine
    market_module._bars_cache.clear()

    yield engine

    asyncio.run(engine.close())
    market_module._storage_engine = orig_engine
    market_module._bars_cache.clear()


def test_list_securities(mock_storage: CompositeStorageEngine) -> None:
    # 1. Register test securities
    sec1 = Security(
        symbol="600519.SH",
        name="贵州茅台",
        market=Market.CN_A,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        listed_date=datetime(2001, 8, 27, tzinfo=UTC),
        currency="CNY",
    )
    sec2 = Security(
        symbol="00700.HK",
        name="腾讯控股",
        market=Market.CN_HK,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        currency="HKD",
    )
    sec3 = Security(
        symbol="000001.SH",
        name="上证指数",
        market=Market.INDEX,
        asset_type=AssetType.INDEX,
        listing_status=ListingStatus.LISTED,
        currency="CNY",
    )
    import asyncio

    asyncio.run(mock_storage.sqlite.upsert_securities([sec1, sec2, sec3]))

    # Test all
    resp = client.get("/api/v1/market/securities")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert len(data["items"]) == 3

    # Test filter by market
    resp_hk = client.get("/api/v1/market/securities?market=CN_HK")
    assert resp_hk.status_code == 200
    data_hk = resp_hk.json()
    assert data_hk["total"] == 1
    assert data_hk["items"][0]["symbol"] == "00700.HK"

    # Test search by keyword
    resp_search = client.get("/api/v1/market/securities?search=茅台")
    assert resp_search.status_code == 200
    data_search = resp_search.json()
    assert data_search["total"] == 1
    assert data_search["items"][0]["symbol"] == "600519.SH"


def test_bars_and_caching(mock_storage: CompositeStorageEngine) -> None:
    # Seed bars for 600519.SH
    bars = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=datetime(2024, 1, 2 + i, tzinfo=UTC),
            open=100.0 + i,
            high=105.0 + i,
            low=95.0 + i,
            close=102.0 + i,
            volume=1000.0,
            amount=102000.0,
            source_id="test_src",
        )
        for i in range(5)
    ]
    import asyncio

    asyncio.run(mock_storage.write_bars(bars))

    # First query - miss
    resp = client.get("/api/v1/market/bars?symbol=600519.SH&timeframe=1d&adj_type=none")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "600519.SH"
    assert data["count"] == 5
    assert data["is_cached"] is False
    assert len(data["bars"]) == 5
    assert data["bars"][0]["close"] == 102.0

    # Second query - hit
    resp2 = client.get("/api/v1/market/bars?symbol=600519.SH&timeframe=1d&adj_type=none")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["is_cached"] is True
    assert data2["count"] == 5


def test_bars_resampling_and_adjustment(mock_storage: CompositeStorageEngine) -> None:
    # Seed 10 consecutive trading days
    bars = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=datetime(2024, 1, 8 + i, tzinfo=UTC),
            open=100.0,
            high=110.0,
            low=90.0,
            close=105.0,
            volume=1000.0,
            amount=105000.0,
            source_id="test_src",
        )
        for i in range(10)
    ]
    import asyncio

    asyncio.run(mock_storage.write_bars(bars))

    # Query weekly
    resp_w = client.get("/api/v1/market/bars?symbol=600519.SH&timeframe=1w&adj_type=none")
    assert resp_w.status_code == 200
    data_w = resp_w.json()
    assert data_w["timeframe"] == "1w"
    assert data_w["count"] == 2  # 10 days span across 2 calendar weeks

    # Add corporate action: cash dividend 10 CNY per share on Jan 12
    ev = AdjustmentEvent(
        symbol="600519.SH",
        ex_date=datetime(2024, 1, 12, tzinfo=UTC),
        record_date=datetime(2024, 1, 11, tzinfo=UTC),
        cash_dividend=10.0,
        source_id="test_corp",
    )
    asyncio.run(mock_storage.write_adjustment_events([ev]))

    # Query forward adjusted (qfq)
    resp_qfq = client.get("/api/v1/market/bars?symbol=600519.SH&timeframe=1d&adj_type=qfq")
    assert resp_qfq.status_code == 200
    data_qfq = resp_qfq.json()
    assert data_qfq["adj_type"] == "qfq"
    # Pre-dividend price (day 0: close=105.0) should be adjusted downward: 105 - 10 = 95.0
    assert round(data_qfq["bars"][0]["close"], 2) == 95.0


def test_bars_empty_symbol(mock_storage: CompositeStorageEngine) -> None:
    resp = client.get("/api/v1/market/bars?symbol=NON_EXISTENT.SH")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 0
    assert data["bars"] == []
    assert data["data_quality_status"] == "NOT_FOUND"


def test_quote_endpoint(mock_storage: CompositeStorageEngine) -> None:
    bars = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=datetime(2024, 1, 2, tzinfo=UTC),
            open=100.0,
            high=105.0,
            low=98.0,
            close=100.0,
            volume=1000.0,
            amount=100000.0,
            source_id="test_src",
        ),
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=datetime(2024, 1, 3, tzinfo=UTC),
            open=101.0,
            high=108.0,
            low=99.0,
            close=105.0,
            volume=1500.0,
            amount=157500.0,
            source_id="test_src",
        ),
    ]
    import asyncio

    asyncio.run(mock_storage.write_bars(bars))

    resp = client.get("/api/v1/market/quote?symbol=600519.SH")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "600519.SH"
    assert data["last_price"] == 105.0
    assert data["prev_close"] == 100.0
    assert data["change"] == 5.0
    assert data["pct_change"] == 5.0
    assert data["volume"] == 1500.0
    assert data["amount"] == 157500.0

    # 404 for unknown symbol
    resp_404 = client.get("/api/v1/market/quote?symbol=UNKNOWN.SH")
    assert resp_404.status_code == 404


# ==========================================================================
# Merged from test_api_watchlist.py
# ==========================================================================

_api_watchlist__TEST_TOKEN = "step5_watchlist_bearer_token_1234567890"


@pytest.fixture
def isolated_market(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, dict[str, str], CompositeStorageEngine], None, None]:
    """Provide isolated TestClient & initialized CompositeStorageEngine with seeded metadata."""
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _api_watchlist__TEST_TOKEN)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    engine = CompositeStorageEngine(
        data_root=data_root,
        meta_db_path=data_root / "metadata" / "mie_meta.db",
    )

    async def _seed() -> None:
        await engine.initialise()
        try:
            await engine.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        listed_date=datetime(2001, 8, 27, tzinfo=UTC),
                        currency="CNY",
                    )
                ]
            )
            await engine.sqlite.update_coverage(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                start_date=datetime(2024, 1, 1, tzinfo=UTC),
                end_date=datetime(2024, 12, 31, tzinfo=UTC),
                row_count=242,
                file_path=data_root / "parquet" / "600519.SH.parquet",
                file_hash="seedhash123",
            )
        except Exception:
            await engine.close()
            raise

    asyncio.run(_seed())

    orig_engine = market_module._storage_engine
    market_module._storage_engine = engine
    market_module._bars_cache.clear()

    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {_api_watchlist__TEST_TOKEN}"}

    try:
        yield client, headers, engine
    finally:
        asyncio.run(engine.close())
        market_module._storage_engine = orig_engine
        market_module._bars_cache.clear()
        get_settings.cache_clear()
        reset_ephemeral_tokens_cache()


def test_watchlist_crud_and_idempotency(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
) -> None:
    client, headers, _engine = isolated_market

    # 1. Empty initially
    r_list0 = client.get("/api/v1/market/watchlist", headers=headers)
    assert r_list0.status_code == 200
    body0 = r_list0.json()
    assert body0["total"] == 0
    assert body0["items"] == []
    assert "groups" in body0

    # 2. Open local mutation without Bearer token succeeds (returns domain status, not 401)
    r_no_auth = client.post("/api/v1/market/watchlist", json={"symbol": "600519.SH"})
    assert r_no_auth.status_code == 200

    # 3. Insert symbol (normalized uppercase) with security metadata join
    r_add = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.sh", "note": "Core holding", "sort_order": 5},
    )
    assert r_add.status_code == 200
    item = r_add.json()
    assert item["symbol"] == "600519.SH"
    assert item["name"] == "贵州茅台"
    assert item["market"] == "CN_A"
    assert item["note"] == "Core holding"
    assert item["sort_order"] == 5

    # 4. Idempotent upsert updates note & sort_order without duplicating rows
    r_upd = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.SH", "note": "Updated thesis", "sort_order": 1},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["note"] == "Updated thesis"
    assert r_upd.json()["sort_order"] == 1

    r_list1 = client.get("/api/v1/market/watchlist", headers=headers)
    assert r_list1.status_code == 200
    assert r_list1.json()["total"] == 1
    assert len(r_list1.json()["items"]) == 1

    # 5. Delete succeeds, repeat delete returns 404 NOT_FOUND
    r_del = client.delete("/api/v1/market/watchlist/600519.SH", headers=headers)
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "symbol": "600519.SH"}

    r_del_again = client.delete("/api/v1/market/watchlist/600519.SH", headers=headers)
    assert r_del_again.status_code == 404
    assert r_del_again.json()["code"] == "NOT_FOUND"


@pytest.mark.parametrize(
    "bad_symbol",
    [
        "../etc/passwd",
        "600519%2eSH",
        "600519;DROP",
        "C:\\Windows\\System32",
        "CON",
    ],
)
def test_watchlist_rejects_traversal_and_invalid_symbols(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
    bad_symbol: str,
) -> None:
    client, headers, _engine = isolated_market

    r_post = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": bad_symbol, "note": "bad"},
    )
    assert r_post.status_code == 422
    assert r_post.json()["code"] == "INVALID_REQUEST"


def test_watchlist_delete_invalid_symbol_and_note_length_and_capacity(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, engine = isolated_market

    # Delete invalid symbol in path -> 422
    r_bad_del = client.delete("/api/v1/market/watchlist/600519;DROP", headers=headers)
    assert r_bad_del.status_code == 422
    assert r_bad_del.json()["code"] == "INVALID_REQUEST"

    # Note > 200 chars -> 422 validation error
    r_long_note = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.SH", "note": "x" * 201},
    )
    assert r_long_note.status_code == 422

    # Capacity limit (500) enforcement on new inserts
    async def _full_count(*_args: Any, **_kwargs: Any) -> int:
        return 500

    monkeypatch.setattr(engine.sqlite, "count_watchlist", _full_count)
    r_cap = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "000001.SZ", "note": "Over cap"},
    )
    assert r_cap.status_code == 422
    assert r_cap.json()["code"] == "INVALID_REQUEST"


def test_system_overview_and_openapi_routes(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
) -> None:
    client, headers, _engine = isolated_market

    client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.SH", "note": "Tracked"},
    )

    r_ov = client.get("/api/v1/system/overview", headers=headers)
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["cached_securities_count"] == 1
    assert ov["covered_symbols_count"] == 1
    assert str(ov["latest_bar_date"]).startswith("2024-12-31")
    assert ov["watchlist_count"] == 1
    assert set(ov["providers"].keys()) == {"akshare", "baostock", "yahoo", "tushare", "custom"}
    assert "token" not in r_ov.text

    r_spec = client.get("/openapi.json")
    assert r_spec.status_code == 200
    paths = set(r_spec.json()["paths"].keys())
    expected_paths = {
        "/api/v1/system/provider-config",
        "/api/v1/system/overview",
        "/api/v1/acquisition/providers/test",
        "/api/v1/acquisition/tasks/{task_id}/events",
        "/api/v1/market/watchlist",
        "/api/v1/market/watchlist/{symbol}",
    }
    assert expected_paths.issubset(paths)


def test_watchlist_include_quotes_snapshots_and_boundaries(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
) -> None:
    """Verify include_quotes=false vs include_quotes=true across stocks, indices & boundaries."""
    client, headers, engine = isolated_market

    async def _seed_extra() -> None:
        await engine.sqlite.upsert_securities(
            [
                Security(
                    symbol="SPX.US",
                    name="标普500",
                    market=Market.US,
                    asset_type=AssetType.INDEX,
                    listing_status=ListingStatus.LISTED,
                    currency="USD",
                ),
                Security(
                    symbol="AAPL.US",
                    name="Apple Inc.",
                    market=Market.US,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="USD",
                ),
                Security(
                    symbol="00700.HK",
                    name="腾讯控股",
                    market=Market.CN_HK,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="HKD",
                ),
            ]
        )
        bars_600519 = [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 7, 14, 7, 0, tzinfo=UTC),
                open=1490.0,
                high=1510.0,
                low=1485.0,
                close=1500.0,
                volume=1000.0,
                amount=1500000.0,
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 7, 15, 7, 0, tzinfo=UTC),
                open=1505.0,
                high=1540.0,
                low=1500.0,
                close=1530.0,
                volume=1200.0,
                amount=1836000.0,
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
        ]
        bars_spx = [
            MarketBar(
                symbol="SPX.US",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 7, 14, 20, 0, tzinfo=UTC),
                open=5980.0,
                high=6010.0,
                low=5970.0,
                close=6000.0,
                volume=2000.0,
                amount=12000000.0,
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
            MarketBar(
                symbol="SPX.US",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 7, 15, 20, 0, tzinfo=UTC),
                open=5990.0,
                high=6000.0,
                low=5930.0,
                close=5940.0,
                volume=2100.0,
                amount=12474000.0,
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
        ]
        bars_aapl_single = [
            MarketBar(
                symbol="AAPL.US",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 7, 15, 20, 0, tzinfo=UTC),
                open=218.0,
                high=222.0,
                low=217.0,
                close=220.5,
                volume=5000.0,
                amount=1102500.0,
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
        ]
        await engine.write_bars(bars_600519, deferred=False)
        await engine.write_bars(bars_spx, deferred=False)
        await engine.write_bars(bars_aapl_single, deferred=False)

    asyncio.run(_seed_extra())

    for order, sym in enumerate(["600519.SH", "SPX.US", "AAPL.US", "00700.HK"]):
        r = client.post(
            "/api/v1/market/watchlist",
            headers=headers,
            json={"symbol": sym, "sort_order": order},
        )
        assert r.status_code == 200

    # Default include_quotes=false keeps snapshot fields empty
    r_plain = client.get("/api/v1/market/watchlist", headers=headers)
    assert r_plain.status_code == 200
    assert r_plain.json()["total"] == 4
    for item in r_plain.json()["items"]:
        assert item["last_price"] is None
        assert item["pct_change"] is None
        assert item["has_data"] is False

    # include_quotes=true computes accurate snapshots & handles 1-bar / 0-bar boundaries
    r_quotes = client.get("/api/v1/market/watchlist?include_quotes=true", headers=headers)
    assert r_quotes.status_code == 200
    by_sym = {it["symbol"]: it for it in r_quotes.json()["items"]}

    cn_item = by_sym["600519.SH"]
    assert cn_item["region"] == "CN"
    assert cn_item["currency"] == "CNY"
    assert cn_item["has_data"] is True
    assert cn_item["last_price"] == pytest.approx(1530.0)
    assert cn_item["pct_change"] == pytest.approx(2.0)
    assert cn_item["last_trade_date"] == "2026-07-15"

    idx_item = by_sym["SPX.US"]
    assert idx_item["region"] == "US"
    assert idx_item["currency"] == "USD"
    assert idx_item["has_data"] is True
    assert idx_item["last_price"] == pytest.approx(5940.0)
    assert idx_item["pct_change"] == pytest.approx(-1.0)
    assert idx_item["last_trade_date"] == "2026-07-15"

    single_bar_item = by_sym["AAPL.US"]
    assert single_bar_item["region"] == "US"
    assert single_bar_item["currency"] == "USD"
    assert single_bar_item["has_data"] is True
    assert single_bar_item["last_price"] == pytest.approx(220.5)
    assert single_bar_item["pct_change"] is None
    assert single_bar_item["last_trade_date"] == "2026-07-15"

    empty_bar_item = by_sym["00700.HK"]
    assert empty_bar_item["region"] == "HK"
    assert empty_bar_item["currency"] == "HKD"
    assert empty_bar_item["has_data"] is False
    assert empty_bar_item["last_price"] is None
    assert empty_bar_item["pct_change"] is None
    assert empty_bar_item["last_trade_date"] is None


# ==========================================================================
# Merged from test_api_provider_config.py
# ==========================================================================

_api_provider_config__TEST_TOKEN = "step5_test_bearer_token_abcdef_1234567890"


@pytest.fixture
def isolated_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, dict[str, str], Path], None, None]:
    """Provide an isolated FastAPI TestClient with temp data/cache roots and auth token."""
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _api_provider_config__TEST_TOKEN)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    orig_engine = market_module._storage_engine
    orig_mgr = acq_module._task_manager
    market_module._storage_engine = None
    acq_module._task_manager = None

    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {_api_provider_config__TEST_TOKEN}"}

    try:
        yield client, headers, cache_root
    finally:
        if acq_module._task_manager is not None:
            asyncio.run(acq_module._task_manager.shutdown())
        acq_module._task_manager = orig_mgr
        if (
            market_module._storage_engine is not None
            and market_module._storage_engine is not orig_engine
        ):
            asyncio.run(market_module._storage_engine.close())
        market_module._storage_engine = orig_engine
        get_settings.cache_clear()
        reset_ephemeral_tokens_cache()


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch, ip: str = "93.184.216.34") -> None:
    def _fake_getaddrinfo(
        host: str, port: Any, *args: Any, **kwargs: Any
    ) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443)))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def test_provider_config_allows_open_local_access(
    isolated_api: tuple[TestClient, dict[str, str], Path],
) -> None:
    client, _headers, _cache = isolated_api

    r_get = client.get("/api/v1/system/provider-config")
    assert r_get.status_code == 200

    r_put = client.put("/api/v1/system/provider-config", json={"akshare": {"enabled": True}})
    assert r_put.status_code == 200


def test_cors_preflight_allows_put(
    isolated_api: tuple[TestClient, dict[str, str], Path],
) -> None:
    client, _headers, _cache = isolated_api
    resp = client.options(
        "/api/v1/system/provider-config",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "PUT",
        },
    )
    assert resp.status_code == 200
    allow_methods = resp.headers.get("access-control-allow-methods", "")
    assert "PUT" in [m.strip().upper() for m in allow_methods.split(",")]


def test_provider_config_put_get_masking_keep_and_clear(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, cache_root = isolated_api
    _mock_public_dns(monkeypatch)

    # 1. Save secret tokens & public HTTPS endpoint
    tushare_secret = "ts_super_secret_token_9876"
    custom_secret = "cu_secret_key_4321"
    r_put = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={
            "akshare": {"enabled": True},
            "tushare": {"enabled": True, "token": tushare_secret},
            "custom": {
                "enabled": True,
                "base_url": "https://api.example.com/v1",
                "token": custom_secret,
            },
        },
    )
    assert r_put.status_code == 200
    body = r_put.json()
    assert tushare_secret not in r_put.text
    assert custom_secret not in r_put.text
    assert body["tushare"] == {
        "enabled": True,
        "token_configured": True,
        "token_masked": "****9876",
    }
    assert body["custom"] == {
        "enabled": True,
        "base_url": "https://api.example.com/v1",
        "token_configured": True,
        "token_masked": "****4321",
        "url_template": None,
        "response_format": "json",
        "data_path": "",
        "field_map": {},
        "custom_header_keys": [],
        "custom_headers_masked": {},
    }

    # Secrets file resides strictly under isolated cache/runtime/
    secrets_path = get_provider_secrets_path(get_settings())
    assert secrets_path == (cache_root / "runtime" / "provider_secrets.json").resolve()
    assert secrets_path.exists()

    # 2. GET returns the same masked view
    r_get = client.get("/api/v1/system/provider-config", headers=headers)
    assert r_get.status_code == 200
    assert tushare_secret not in r_get.text
    assert r_get.json()["tushare"]["token_masked"] == "****9876"

    # 3. Omitting token (None) preserves the stored token
    r_keep = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"tushare": {"enabled": False}},
    )
    assert r_keep.status_code == 200
    assert r_keep.json()["tushare"] == {
        "enabled": False,
        "token_configured": True,
        "token_masked": "****9876",
    }

    # 4. Empty string explicitly clears stored token
    r_clear = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"tushare": {"token": ""}},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["tushare"] == {
        "enabled": False,
        "token_configured": False,
        "token_masked": None,
    }


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://api.example.com/v1",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.12/internal",
        "https://user:pass@api.example.com/v1",
    ],
)
def test_provider_config_ssrf_literal_and_scheme_blocked(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    bad_url: str,
) -> None:
    client, headers, _cache = isolated_api
    resp = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"custom": {"enabled": True, "base_url": bad_url}},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_REQUEST"


def test_provider_config_ssrf_dns_private_ip_blocked(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, _cache = isolated_api
    _mock_public_dns(monkeypatch, ip="192.168.1.50")

    resp = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"custom": {"enabled": True, "base_url": "https://rebind.example.com/v1"}},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_REQUEST"


def test_provider_connectivity_probe_auth_success_and_error_mapping(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, _cache = isolated_api

    # 1. Open local call without Bearer header works
    monkeypatch.setattr(AKShareProvider, "check_health", AsyncMock(return_value=True))
    r_open = client.post("/api/v1/acquisition/providers/test", json={"provider_id": "akshare"})
    assert r_open.status_code == 200

    # 2. AKShare probe success with headers
    monkeypatch.setattr(AKShareProvider, "check_health", AsyncMock(return_value=True))
    r_ok = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "akshare"},
    )
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["ok"] is True
    assert d_ok["error_code"] is None
    assert d_ok["latency_ms"] >= 0.0

    # 3. SSL error mapping
    monkeypatch.setattr(
        AKShareProvider,
        "check_health",
        AsyncMock(side_effect=ssl.SSLError("CERTIFICATE_VERIFY_FAILED")),
    )
    r_ssl = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "akshare"},
    )
    assert r_ssl.status_code == 200
    assert r_ssl.json()["ok"] is False
    assert r_ssl.json()["error_code"] == "DATA_SOURCE_SSL_ERROR"

    # 4. Rate-limit error mapping
    monkeypatch.setattr(
        AKShareProvider,
        "check_health",
        AsyncMock(side_effect=DataSourceRateLimitError("akshare", retry_after=15.0)),
    )
    r_rl = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "akshare"},
    )
    assert r_rl.status_code == 200
    assert r_rl.json()["ok"] is False
    assert r_rl.json()["error_code"] == "DATA_SOURCE_RATE_LIMITED"

    # 5. SSRF URL rejected on direct test endpoint
    r_ssrf = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "custom", "base_url": "http://127.0.0.1:9000/hook"},
    )
    assert r_ssrf.status_code == 422
    assert r_ssrf.json()["code"] == "INVALID_REQUEST"

    # 6. Custom HTTPS endpoint probe with public DNS & mocked httpx.AsyncClient
    _mock_public_dns(monkeypatch, ip="93.184.216.34")
    captured_kwargs: dict[str, Any] = {}

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        def build_request(
            self,
            method: str,
            url: str,
            headers: dict[str, str] | None = None,
            **kwargs: Any,
        ) -> httpx.Request:
            return httpx.Request(method, url, headers=headers)

        async def send(
            self, request: httpx.Request, *, follow_redirects: bool = False
        ) -> httpx.Response:
            captured_kwargs["follow_redirects"] = follow_redirects
            return httpx.Response(status_code=200, request=request)

        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            return httpx.Response(status_code=200, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(
        "core.network_proxy.socket.getaddrinfo",
        lambda *_args, **_kw: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    r_custom = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "custom", "base_url": "https://api.example.com/ping"},
    )
    assert r_custom.status_code == 200
    assert r_custom.json()["ok"] is True
    assert captured_kwargs.get("follow_redirects") is False


def test_task_progress_metrics_and_sse_stream_termination(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    tmp_path: Path,
) -> None:
    client, headers, _cache = isolated_api

    async def _seed_and_check() -> str:
        engine = CompositeStorageEngine(
            data_root=tmp_path / "data",
            meta_db_path=tmp_path / "data" / "metadata" / "mie_meta.db",
        )
        await engine.initialise()
        market_module._storage_engine = engine
        registry = ProviderRegistry(environment="development", allow_mock=True)
        service = AcquisitionService(registry=registry, storage=engine)
        manager = AcquisitionTaskManager(service=service, storage=engine)
        acq_module._task_manager = manager

        task_id = await manager.create_task(
            symbols=["600519.SH", "000001.SZ"],
            timeframe=Timeframe.D1,
            start_date=datetime(2024, 1, 1, tzinfo=UTC),
            end_date=datetime(2024, 12, 31, tzinfo=UTC),
        )
        # Simulate task started 10s ago with 1/2 items done
        started_at = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_tasks
            SET status = 'RUNNING', started_at = ?, completed_symbols = 1, failed_symbols = 0
            WHERE task_id = ?;
            """,
            (started_at, task_id),
        )
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_task_items
            SET status = 'SUCCESS'
            WHERE task_id = ? AND symbol = '600519.SH';
            """,
            (task_id,),
        )
        await engine.sqlite.conn.commit()

        in_prog = await manager.get_task_status(task_id)
        assert in_prog is not None
        assert in_prog["progress_percent"] == pytest.approx(50.0)
        assert in_prog["elapsed_seconds"] is not None
        assert in_prog["elapsed_seconds"] >= 9.0
        assert in_prog["eta_seconds"] is not None
        assert in_prog["eta_seconds"] > 0.0
        assert in_prog["current_symbol"] == "000001.SZ"

        # Transition task to terminal SUCCESS state so SSE terminates immediately
        finished_at = datetime.now(UTC).isoformat()
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_tasks
            SET status = 'SUCCESS', finished_at = ?, completed_symbols = 2
            WHERE task_id = ?;
            """,
            (finished_at, task_id),
        )
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_task_items
            SET status = 'SUCCESS'
            WHERE task_id = ?;
            """,
            (task_id,),
        )
        await engine.sqlite.conn.commit()

        done_rec = await manager.get_task_status(task_id)
        assert done_rec is not None
        assert done_rec["eta_seconds"] == 0.0
        assert done_rec["current_symbol"] is None
        return task_id

    task_id = asyncio.run(_seed_and_check())

    # Stream SSE events for terminal task -> emits snapshot and closes cleanly
    with client.stream(
        "GET",
        f"/api/v1/acquisition/tasks/{task_id}/events",
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        lines = [line for line in resp.iter_lines() if line.startswith("data: ")]

    assert len(lines) == 1
    payload = json.loads(lines[0].removeprefix("data: "))
    assert payload["task_id"] == task_id
    assert payload["status"] == "SUCCESS"
    assert payload["progress_percent"] == 100.0
    assert payload["eta_seconds"] == 0.0
    assert payload["current_symbol"] is None

    # Nonexistent task -> 404 NOT_FOUND
    r_missing = client.get(
        "/api/v1/acquisition/tasks/task_missing_999/events",
        headers=headers,
    )
    assert r_missing.status_code == 404
    assert r_missing.json()["code"] == "NOT_FOUND"


# ==========================================================================
# Merged from test_catalog_and_polish_047.py
# ==========================================================================

@pytest.fixture()
def isolated_047_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Path, None, None]:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_AUTO_SEED_CATALOG", raising=False)

    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    market_module._storage_engine = None
    acq_module._task_manager = None

    yield tmp_path

    if market_module._storage_engine is not None:
        asyncio.run(market_module._storage_engine.close())
    market_module._storage_engine = None
    acq_module._task_manager = None
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def test_builtin_offline_catalog_seed_completeness_and_clean_names() -> None:
    items = load_builtin_catalog_seed()
    cn_a_items = [sec for sec in items if sec.market == Market.CN_A]
    assert len(cn_a_items) >= 5500

    seed_map = get_builtin_seed_map()
    assert seed_map["600519.SH"].name == "贵州茅台"
    assert seed_map["000001.SZ"].name == "平安银行"
    assert seed_map["600519.SH"].pinyin_initials
    assert seed_map["600519.SH"].industry

    for sec in items:
        assert not is_placeholder_security_name(sec.symbol, sec.name)

    assert clean_security_display_name("600519.SH  贵州茅台", "600519.SH") == "贵州茅台"
    assert clean_security_display_name("600519 贵州茅台", "600519.SH") == "贵州茅台"
    assert clean_security_display_name("000001.SZ 平安　银行", "000001.SZ") == "平安银行"
    assert is_placeholder_security_name("600519.SH", "600519.SH") is True
    assert is_placeholder_security_name("600519.SH", "600519") is True
    assert is_placeholder_security_name("600519.SH", "贵州茅台") is False


@pytest.mark.asyncio
async def test_catalog_sync_failover_and_placeholder_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "catalog.db",
    )
    await engine.initialise()
    sqlite_mgr = engine.sqlite

    try:
        # 1. Seed a real name, then attempt placeholder overwrite -> must keep real Chinese name
        await sqlite_mgr.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="贵州茅台",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="000001.SZ",
                    name="000001.SZ",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
            ]
        )
        # Verify SQL ON CONFLICT guard refuses overwriting real name with placeholder
        await sqlite_mgr.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="600519.SH",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                )
            ]
        )
        sec_moutai = await sqlite_mgr.get_security("600519.SH")
        assert sec_moutai is not None
        assert sec_moutai.name == "贵州茅台"

        # 000001.SZ placeholder is enriched to 平安银行 automatically from offline seed
        sec_pingan = await sqlite_mgr.get_security("000001.SZ")
        assert sec_pingan is not None
        assert sec_pingan.name == "平安银行"

        # Force damaged placeholder in SQLite and verify repair_placeholder_securities() fixes it
        assert sqlite_mgr._conn is not None
        await sqlite_mgr._conn.execute(
            "UPDATE securities SET name = '600519.SH' WHERE symbol = '600519.SH'"
        )
        await sqlite_mgr._conn.commit()
        repaired = await sqlite_mgr.repair_placeholder_securities()
        assert repaired >= 1
        repaired_row = await sqlite_mgr.get_security("600519.SH")
        assert repaired_row is not None
        assert repaired_row.name == "贵州茅台"

        # 2. Failover: AKShare info fails -> no spot_em call -> BaoStock wins
        spot_em_invoked = False

        def _fail_info_code_name() -> pd.DataFrame:
            raise RuntimeError("em timeout")

        def _heavy_spot_em() -> pd.DataFrame:
            nonlocal spot_em_invoked
            spot_em_invoked = True
            return pd.DataFrame({"代码": ["600036"], "名称": ["招商银行"]})

        monkeypatch.setitem(
            sys.modules,
            "akshare",
            types.SimpleNamespace(
                stock_info_a_code_name=_fail_info_code_name,
                stock_zh_a_spot_em=_heavy_spot_em,
            ),
        )

        registry = ProviderRegistry()
        ak = AKShareProvider()
        bs = BaoStockProvider()
        monkeypatch.setattr(
            bs,
            "fetch_security_list",
            lambda _m: asyncio.sleep(
                0,
                result=[
                    Security(
                        symbol="601318.SH",
                        name="601318.SH  中国平安",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        currency="CNY",
                    )
                ],
            ),
        )
        registry.register(ak, priority=1)
        registry.register(bs, priority=2)

        with pytest.raises(DataSourceUnavailableError):
            await ak.fetch_security_list(Market.CN_A)
        assert spot_em_invoked is False

        svc = AcquisitionService(storage=engine, registry=registry)
        sync_res = await svc.sync_securities(Market.CN_A)
        assert sync_res["source"] == bs.provider_id
        assert sync_res["synced_count"] == 1
        pingan_ins = await sqlite_mgr.get_security("601318.SH")
        assert pingan_ins is not None
        assert pingan_ins.name == "中国平安"
    finally:
        await engine.close()


def test_auto_seed_catalog_and_open_local_api_endpoints(
    isolated_047_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_AUTO_SEED_CATALOG", "1")
    app = create_app()
    with TestClient(app) as client:
        # 1. Warmup seeded all 5,500+ CN_A stocks into sparse cold-start DB
        r_sec = client.get("/api/v1/market/securities", params={"limit": 10000})
        assert r_sec.status_code == 200
        body = r_sec.json()
        assert body["total"] >= 5500
        assert len(body["items"]) >= 5500
        names = {item["symbol"]: item["name"] for item in body["items"]}
        assert names["600519.SH"] == "贵州茅台"
        assert names["000001.SZ"] == "平安银行"

        # 2. Zero-token open local API checks across previously gated endpoints
        r_auth = client.get("/api/v1/system/auth-status")
        assert r_auth.status_code == 200
        assert r_auth.json() == {
            "auth_required": False,
            "read_auth_required": False,
            "authenticated": True,
        }

        r_preflight = client.post(
            "/api/v1/acquisition/preflight", json={"symbols": ["600519.SH"]}
        )
        assert r_preflight.status_code == 200
        assert client.get("/api/v1/system/logs").status_code == 200
        assert client.post("/api/v1/system/storage/compact").status_code == 200
        assert client.get("/api/v1/system/provider-config").status_code == 200
        assert (
            client.put("/api/v1/system/provider-config", json={"akshare": {"enabled": True}})
            .status_code
            == 200
        )
        r_wl_add = client.post("/api/v1/market/watchlist", json={"symbol": "600519.SH"})
        assert r_wl_add.status_code == 200
        r_wl = client.get("/api/v1/market/watchlist")
        assert r_wl.status_code == 200
        assert r_wl.json()["items"][0]["name"] == "贵州茅台"

        # 3. Dynamic desktop ephemeral-port same-origin mutations must pass CSRF Origin check,
        # while cross-site / untrusted external origins remain blocked with 403.
        r_dyn_ok = client.post(
            "/api/v1/prediction/run",
            json={"symbol": "600519.SH", "horizon": 20},
            headers={
                "Host": "127.0.0.1:54321",
                "Origin": "http://127.0.0.1:54321",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert r_dyn_ok.status_code != 403

        r_evil = client.post(
            "/api/v1/prediction/run",
            json={"symbol": "600519.SH", "horizon": 20},
            headers={
                "Host": "127.0.0.1:54321",
                "Origin": "https://attacker.example",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        assert r_evil.status_code == 403


def test_desktop_taskbar_icon_and_no_console_subprocess_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ico_path = resolve_desktop_icon_path(repo_root)
    assert ico_path is not None
    assert ico_path.name == "mie_icon.ico"
    assert ico_path.is_file()

    # Verify Win32 AppUserModelID + WM_SETICON invocation via mocked windll on any OS
    fake_shell32 = MagicMock()
    fake_shell32.SetCurrentProcessExplicitAppUserModelID.return_value = 0
    fake_user32 = MagicMock()
    fake_user32.GetSystemMetrics.side_effect = [16, 16, 32, 32]
    fake_user32.LoadImageW.side_effect = [101, 202]
    fake_windll = types.SimpleNamespace(shell32=fake_shell32, user32=fake_user32)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    assert set_process_app_user_model_id(APP_USER_MODEL_ID) is True
    fake_shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with(APP_USER_MODEL_ID)

    fake_handle = types.SimpleNamespace(ToInt64=lambda: 998877)
    fake_window = types.SimpleNamespace(native=types.SimpleNamespace(Handle=fake_handle))
    assert apply_window_icon(fake_window, ico_path) is True
    assert fake_user32.LoadImageW.call_count == 2
    assert fake_user32.SendMessageW.call_count == 2

    # Verify subprocess CREATE_NO_WINDOW patch logic
    captured_flags: list[int] = []
    orig_init = subprocess.Popen.__init__

    def _stub_orig_init(self: Any, *args: Any, **kwargs: Any) -> None:
        captured_flags.append(int(kwargs.get("creationflags", 0) or 0))

    monkeypatch.setattr("desktop.launcher._SUBPROCESS_PATCH_INSTALLED", False)
    monkeypatch.setattr(subprocess.Popen, "__init__", _stub_orig_init)
    try:
        assert install_no_console_subprocess_patch() is True
        dummy: Any = object.__new__(subprocess.Popen)
        subprocess.Popen.__init__(dummy, ["python", "--version"])
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        assert captured_flags[-1] & create_no_window

        create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        subprocess.Popen.__init__(dummy, ["cmd"], creationflags=create_new_console)
        assert (captured_flags[-1] & create_no_window) == 0
    finally:
        subprocess.Popen.__init__ = orig_init  # type: ignore[method-assign]


# ==========================================================================
# Merged from test_catalog_region_counts_064.py
# ==========================================================================

def _make_sec(
    symbol: str,
    name: str,
    market: Market,
    region: str,
    exchange: str,
    currency: str,
    asset_type: AssetType = AssetType.STOCK,
) -> Security:
    return Security(
        symbol=symbol,
        name=name,
        en_name=name,
        market=market,
        region=region,
        exchange=exchange,
        asset_type=asset_type,
        listing_status=ListingStatus.LISTED,
        currency=currency,
    )


def test_region_counts_and_high_limit_prevent_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    get_settings.cache_clear()
    market_module._storage_engine = None
    market_module.invalidate_bars_cache()

    async def _seed() -> None:
        eng = CompositeStorageEngine(data_root=tmp_path / "data")
        await eng.initialise()
        batch: list[Security] = []
        # 5,450 CN stocks + 36 HK equities/indices (HSI.HK/HSTECH.HK) + 12,950 US equities A-Z
        for i in range(5450):
            code = f"60{i:04d}" if i < 2700 else f"00{i:04d}"
            ex = "SSE" if i < 2700 else "SZSE"
            suf = "SH" if i < 2700 else "SZ"
            batch.append(_make_sec(f"{code}.{suf}", f"A股{i}", Market.CN_A, "CN", ex, "CNY"))
        for i in range(34):
            batch.append(
                _make_sec(f"{100 + i:05d}.HK", f"港股{i}", Market.CN_HK, "HK", "HKEX", "HKD")
            )
        batch.append(
            _make_sec("HSI.HK", "恒生指数", Market.INDEX, "HK", "HKEX", "HKD", AssetType.INDEX)
        )
        batch.append(
            _make_sec(
                "HSTECH.HK", "恒生科技", Market.INDEX, "HK", "HKEX", "HKD", AssetType.INDEX
            )
        )
        for i in range(12950):
            letter = chr(ord("A") + (i // 500) % 26)
            sym = f"{letter}{i:04d}.US"
            batch.append(_make_sec(sym, f"US Co {sym}", Market.US, "US", "NASDAQ", "USD"))
        batch.append(_make_sec("ZBRA.US", "Zebra Tech", Market.US, "US", "NASDAQ", "USD"))
        batch.append(
            _make_sec("TWII.TW", "加权指数", Market.INDEX, "TW", "TWSE", "TWD", AssetType.INDEX)
        )
        batch.append(
            _make_sec("N225.JP", "Nikkei 225", Market.INDEX, "JP", "TSE", "JPY", AssetType.INDEX)
        )
        batch.append(
            _make_sec("KS11.KR", "KOSPI", Market.INDEX, "KR", "KRX", "KRW", AssetType.INDEX)
        )
        await eng.sqlite.upsert_securities(batch)
        counts = await eng.sqlite.get_region_counts()
        assert counts["CN"] == 5450
        assert counts["HK"] == 36
        assert counts["US"] == 12951
        assert counts["TW"] == 1
        assert counts["JP"] == 1
        assert counts["KR"] == 1
        await eng.close()

    asyncio.run(_seed())

    app = create_app()
    try:
        with TestClient(app) as client:
            cnt_resp = client.get("/api/v1/market/securities/counts")
            assert cnt_resp.status_code == 200
            cnt_data = cnt_resp.json()
            assert cnt_data["total"] == 18440
            assert cnt_data["region_counts"]["US"] == 12951
            assert cnt_data["region_counts"]["HK"] == 36
            assert cnt_data["region_counts"]["CN"] == 5450

            # Request full US region catalog (>12,900 rows) with limit=25000
            us_resp = client.get("/api/v1/market/securities?region=US&limit=25000")
            assert us_resp.status_code == 200
            us_data = us_resp.json()
            assert us_data["total"] == 12951
            assert len(us_data["items"]) == 12951
            assert us_data["region_counts"]["HK"] == 36
            us_syms = {row["symbol"] for row in us_data["items"]}
            assert "ZBRA.US" in us_syms

            # Request HK region & confirm lettered HK indices are intact
            hk_resp = client.get("/api/v1/market/securities?region=HK&limit=25000")
            assert hk_resp.status_code == 200
            hk_syms = {row["symbol"] for row in hk_resp.json()["items"]}
            assert "HSI.HK" in hk_syms
            assert "HSTECH.HK" in hk_syms
            assert len(hk_syms) == 36

            # Verify `?q=` search alias works identically to `?search=`
            q_resp = client.get("/api/v1/market/securities?region=US&q=ZBRA&limit=50")
            assert q_resp.status_code == 200
            assert q_resp.json()["items"][0]["symbol"] == "ZBRA.US"
    finally:
        market_module._storage_engine = None
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_catalog_sync_and_resolve_063.py
# ==========================================================================

def test_expanded_global_catalog_seed_includes_ant_tw_jp_kr() -> None:
    seed = load_global_catalog_seed()
    by_sym = {s.symbol: s for s in seed}
    assert len(seed) >= 160

    required = [
        "ANT.US",
        "SPY.US",
        "QQQ.US",
        "PLTR.US",
        "2330.TW",
        "6488.TWO",
        "TWII.TW",
        "7203.T",
        "N225.JP",
        "TOPX.JP",
        "005930.KS",
        "247540.KQ",
        "KS11.KR",
        "KQ11.KR",
    ]
    for sym in required:
        assert sym in by_sym, f"Missing seed entry {sym}"

    assert by_sym["ANT.US"].region == "US"
    assert by_sym["ANT.US"].currency == "USD"
    assert by_sym["2330.TW"].region == "TW"
    assert by_sym["2330.TW"].currency == "TWD"
    assert by_sym["6488.TWO"].exchange == "TPEX"
    assert by_sym["7203.T"].region == "JP"
    assert by_sym["7203.T"].currency == "JPY"
    assert by_sym["005930.KS"].region == "KR"
    assert by_sym["005930.KS"].currency == "KRW"


def test_nasdaq_sec_and_twse_parsers() -> None:
    nasdaq_hdr = (
        "Symbol|Security Name|Market Category|Test Issue|"
        "Financial Status|Round Lot Size|ETF|NextShares"
    )
    nasdaq_txt = "\n".join(
        [
            nasdaq_hdr,
            "ANT|Anthropic PBC - Common Stock|Q|N|N|100|N|N",
            "QQQ|Invesco QQQ Trust|Q|N|N|100|Y|N",
            "ZWZZT|NASDAQ Test Issue|Q|Y|N|100|N|N",
            "File Creation Time: 1204202618:00|||||||",
        ]
    )
    other_hdr = (
        "ACT Symbol|Security Name|Exchange|CQS Symbol|"
        "ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
    )
    other_txt = "\n".join(
        [
            other_hdr,
            "SPY|SPDR S&P 500 ETF Trust|P|SPY|Y|100|N|SPY",
            "BAC$A|Bank of America Pref|N|BACpA|N|100|N|BAC$A",
        ]
    )
    parsed_us = parse_nasdaq_trader_listed(nasdaq_txt, other_txt)
    us_map = {s.symbol: s for s in parsed_us}
    assert "ANT.US" in us_map
    assert "QQQ.US" in us_map
    assert "SPY.US" in us_map
    assert us_map["QQQ.US"].asset_type.value == "etf"
    assert "ZWZZT.US" not in us_map
    assert "BAC$A.US" not in us_map

    sec_payload = {
        "0": {"cik_str": 1067983, "ticker": "BRK-B", "title": "BERKSHIRE HATHAWAY INC"},
        "1": {"cik_str": 1999999, "ticker": "ANT", "title": "Anthropic PBC"},
    }
    parsed_sec = parse_sec_edgar_tickers(sec_payload)
    assert {s.symbol for s in parsed_sec} == {"BRK.B.US", "ANT.US"}

    parsed_tw = parse_twse_tpex_stocks(
        twse_rows=[{"公司代號": "2330", "公司名稱": "台灣積體電路製造", "產業別": "半導體業"}],
        tpex_rows=[{"公司代號": "6488", "公司名稱": "環球晶圓", "產業別": "半導體業"}],
    )
    tw_map = {s.symbol: s for s in parsed_tw}
    assert tw_map["2330.TW"].market == Market.TW
    assert tw_map["2330.TW"].exchange == "TWSE"
    assert tw_map["6488.TWO"].exchange == "TPEX"
    assert tw_map["6488.TWO"].currency == "TWD"


def test_sync_catalog_resolve_and_register_api_flow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from config.settings import get_settings

    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", "")
    get_settings.cache_clear()

    import acquisition.global_catalog as global_catalog
    import acquisition.providers.yahoo_provider as yp

    async def _fake_sync(
        region: str, storage: Any, *, proxy_url: str | None = None, timeout_seconds: float = 20.0
    ) -> dict[str, Any]:
        _ = (proxy_url, timeout_seconds)
        secs = parse_sec_edgar_tickers(
            {"0": {"cik_str": 1, "ticker": "SYNCTEST", "title": "Sync Test Inc"}}
        )
        written = await storage.sqlite.upsert_securities(secs)
        return {
            "region": region,
            "synced_count": written,
            "total_in_region": written,
            "source": "mock_nasdaq",
            "synced_at": "2026-12-04T10:00:00+00:00",
        }

    async def _fake_yahoo_search(self, query: str, max_results: int = 12) -> list[dict[str, Any]]:
        _ = (self, query, max_results)
        return [
            {
                "symbol": "RKLB.US",
                "name": "Rocket Lab USA",
                "en_name": "Rocket Lab USA Inc.",
                "region": "US",
                "exchange": "NASDAQ",
                "currency": "USD",
                "market": "US",
                "asset_type": "stock",
                "quote_type": "EQUITY",
            }
        ]

    monkeypatch.setattr(global_catalog, "sync_region_exchange_catalog", _fake_sync)
    monkeypatch.setattr(yp.YahooFinanceProvider, "search_securities", _fake_yahoo_search)

    app = create_app()
    with TestClient(app) as client:
        # 1. Sync full US catalog
        sync_resp = client.post("/api/v1/market/securities/sync-catalog", json={"region": "US"})
        assert sync_resp.status_code == 200
        assert sync_resp.json()["source"] == "mock_nasdaq"
        assert sync_resp.json()["synced_count"] == 1

        # 2. Online resolve finds SYNCTEST (in_local_catalog=True) and RKLB (in_local_catalog=False)
        res_resp = client.get("/api/v1/market/securities/resolve?q=SYNCTEST")
        assert res_resp.status_code == 200
        items = {it["symbol"]: it for it in res_resp.json()["items"]}
        assert items["RKLB.US"]["in_local_catalog"] is False
        assert items["SYNCTEST.US"]["in_local_catalog"] is True

        # 3. Register RKLB.US cleanly and confirm idempotency on second POST
        reg1 = client.post(
            "/api/v1/market/securities/register",
            json={"symbol": "RKLB.US", "name": "Rocket Lab USA", "currency": "USD"},
        )
        assert reg1.status_code == 200
        assert reg1.json()["created"] is True
        assert reg1.json()["already_existed"] is False
        assert reg1.json()["security"]["region"] == "US"

        reg2 = client.post(
            "/api/v1/market/securities/register",
            json={"symbol": "RKLB.US", "name": "Rocket Lab USA"},
        )
        assert reg2.status_code == 200
        assert reg2.json()["created"] is False
        assert reg2.json()["already_existed"] is True
    get_settings.cache_clear()


def test_global_catalog_parsers_hk_jp_kr_and_tw_daily() -> None:
    """Verify offline parsers for HK Sina/HKEX, JPX XLSX, KRX KIND, and TW daily feeds."""
    import io

    import openpyxl

    hk_sina = parse_hk_sina_records(
        [
            {"代码": "700", "中文名称": "腾讯控股", "英文名称": "TENCENT", "交易类型": "EQTY"},
            {
                "代码": "2800",
                "中文名称": "盈富基金",
                "英文名称": "TRACKER FUND ETF",
                "交易类型": "ETF",
            },
            {"代码": "INVALID", "中文名称": "Ignore"},
        ]
    )
    hk_map = {s.symbol: s for s in hk_sina}
    assert hk_map["00700.HK"].asset_type.value == "stock"
    assert hk_map["02800.HK"].asset_type.value == "etf"
    assert len(hk_map) == 2

    wb_hk = openpyxl.Workbook()
    ws_hk = wb_hk.active
    assert ws_hk is not None
    ws_hk.append(["Stock Code", "Name of Securities", "Category"])
    ws_hk.append(["700", "TENCENT", "Equity"])
    ws_hk.append(["2800", "TRACKER FUND", "Exchange Traded Products"])
    ws_hk.append(["10001", "WARRANT DEMO", "Derivative Warrants"])
    buf_hk = io.BytesIO()
    wb_hk.save(buf_hk)
    parsed_hkex = {s.symbol: s for s in parse_hkex_xlsx_bytes(buf_hk.getvalue())}
    assert "00700.HK" in parsed_hkex
    assert parsed_hkex["02800.HK"].asset_type.value == "etf"
    assert "10001.HK" not in parsed_hkex

    jpx_anchor = (
        '<a href="/english/markets/statistics-equities/misc/'
        'tvdivq0000001vg2-att/data_e.xlsx">dl</a>'
    )
    assert extract_jpx_xlsx_url(jpx_anchor).endswith("/data_e.xlsx")
    wb_jp = openpyxl.Workbook()
    ws_jp = wb_jp.active
    assert ws_jp is not None
    ws_jp.append(
        [
            "Date",
            "Local Code",
            "Name (English)",
            "Section/Products",
            "33 Sector(Code)",
            "33 Sector(name)",
        ]
    )
    ws_jp.append(
        [
            "20261201",
            "7203",
            "TOYOTA MOTOR",
            "Prime (Domestic Stock)",
            "3650",
            "Transportation Equipment",
        ]
    )
    ws_jp.append(["20261201", "1306", "TOPIX ETF", "ETFs/ ETNs", "-", "-"])
    ws_jp.append(["20261201", "BADCODE", "Skip Me", "Other", "-", "-"])
    buf_jp = io.BytesIO()
    wb_jp.save(buf_jp)
    parsed_jp = {s.symbol: s for s in parse_jpx_excel_bytes(buf_jp.getvalue())}
    assert parsed_jp["7203.T"].region == "JP"
    assert parsed_jp["1306.T"].asset_type.value == "etf"
    assert len(parsed_jp) == 2

    kr_html = """
    <table>
      <tr><th>회사명</th><th>시장구분</th><th>종목코드</th><th>업종</th></tr>
      <tr><td>삼성전자</td><td>유가</td><td>5930</td><td>반도체</td></tr>
      <tr><td>에코프로비엠</td><td>코스닥</td><td>247540</td><td>전자부품</td></tr>
    </table>
    """
    parsed_kr = {s.symbol: s for s in parse_krx_kind_html(kr_html)}
    assert parsed_kr["005930.KS"].exchange == "KRX"
    assert parsed_kr["247540.KQ"].region == "KR"

    parsed_tw_daily = {
        s.symbol: s
        for s in parse_twse_tpex_daily_etfs(
            [
                {"Code": "2330", "Name": "台積電"},
                {"Code": "0050", "Name": "元大台灣50"},
                {"Code": "031234", "Name": "權證"},
            ],
            [{"SecuritiesCompanyCode": "00679B", "CompanyName": "元大美債20年"}],
        )
    }
    assert parsed_tw_daily["2330.TW"].asset_type.value == "stock"
    assert parsed_tw_daily["0050.TW"].asset_type.value == "etf"
    assert parsed_tw_daily["00679B.TWO"].asset_type.value == "etf"
    assert "031234.TW" not in parsed_tw_daily


def test_sync_region_exchange_catalog_hk_jp_kr_tw_and_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify regional catalog sync returns source & note across HK/JP/KR/TW."""
    import asyncio
    import io

    import httpx
    import openpyxl

    import acquisition.global_catalog as gc_mod
    from core.entities import AssetType, ListingStatus, Market, Security

    class _StubSqlite:
        def __init__(self) -> None:
            self.rows: dict[str, Security] = {}

        async def upsert_securities(self, items: list[Security]) -> int:
            for item in items:
                self.rows[item.symbol] = item
            return len(items)

        async def list_all_securities(self, *, regions: list[str] | None = None) -> list[Security]:
            if not regions:
                return list(self.rows.values())
            return [s for s in self.rows.values() if s.region in regions]

    class _StubStorage:
        def __init__(self) -> None:
            self.sqlite = _StubSqlite()

    storage = _StubStorage()

    # 1) HK primary Sina path
    monkeypatch.setattr(
        gc_mod,
        "_fetch_hk_sina_sync",
        lambda: [
            Security(
                symbol="00700.HK",
                name="腾讯控股",
                en_name="TENCENT",
                market=Market.CN_HK,
                region="HK",
                exchange="HKEX",
                asset_type=AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                currency="HKD",
            )
        ],
    )
    res_hk = asyncio.run(sync_region_exchange_catalog("HK", storage))
    assert res_hk["source"] == "akshare_sina_hk"
    assert res_hk["note"]

    # 2) Mocked HTTP paths for JP / KR / TW fallback
    wb_jp = openpyxl.Workbook()
    ws_jp = wb_jp.active
    assert ws_jp is not None
    ws_jp.append(
        [
            "Date",
            "Local Code",
            "Name (English)",
            "Section/Products",
            "33 Sector(Code)",
            "33 Sector(name)",
        ]
    )
    ws_jp.append(["20261201", "7203", "TOYOTA MOTOR", "Prime", "-", "-"])
    buf_jp = io.BytesIO()
    wb_jp.save(buf_jp)

    class _Resp:
        def __init__(
            self,
            status_code: int,
            *,
            text: str = "",
            content: bytes = b"",
            json_data: Any = None,
        ) -> None:
            self.status_code = status_code
            self.text = text
            self.content = content
            self._json = json_data

        def json(self) -> Any:
            return self._json

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str) -> _Resp:
            if "jpx.co.jp" in url and url.endswith(".xlsx"):
                return _Resp(200, content=buf_jp.getvalue())
            if "jpx.co.jp" in url:
                return _Resp(200, text='<a href="/misc/data_e.xlsx">x</a>')
            if "krx.co.kr" in url:
                html = (
                    "<table><tr><th>회사명</th><th>시장구분</th><th>종목코드</th>"
                    "<th>업종</th></tr><tr><td>삼성전자</td><td>유가</td>"
                    "<td>5930</td><td>IT</td></tr></table>"
                )
                return _Resp(200, content=html.encode("euc-kr"))
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(gc_mod, "_fetch_hk_sina_sync", lambda: [])
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    res_jp = asyncio.run(sync_region_exchange_catalog("JP", storage))
    assert res_jp["source"] == "jpx_official"
    assert "data_e.xlsx" in res_jp["note"]

    res_kr = asyncio.run(sync_region_exchange_catalog("KR", storage))
    assert res_kr["source"] == "krx_kind"
    assert res_kr["note"]

    res_tw = asyncio.run(sync_region_exchange_catalog("TW", storage))
    assert res_tw["source"] == "builtin_seed_fallback"
    assert "seed" in res_tw["note"].lower()


# ==========================================================================
# Merged from test_global_catalog_and_indices_062.py
# ==========================================================================

def test_global_catalog_seed_and_strict_adr_region() -> None:
    global_items = load_global_catalog_seed()
    merged = load_builtin_catalog_seed()

    assert len(global_items) >= 90
    assert len(merged) >= 5650

    by_sym = {s.symbol: s for s in global_items}
    assert by_sym["00700.HK"].region == "HK" and by_sym["00700.HK"].currency == "HKD"
    assert by_sym["09988.HK"].region == "HK" and by_sym["09988.HK"].currency == "HKD"
    assert by_sym["HSI.HK"].asset_type == AssetType.INDEX
    assert by_sym["AAPL.US"].region == "US" and by_sym["AAPL.US"].currency == "USD"
    # US-listed Chinese ADRs strictly belong to US / USD
    assert by_sym["BABA.US"].region == "US" and by_sym["BABA.US"].currency == "USD"
    assert by_sym["PDD.US"].region == "US" and by_sym["PDD.US"].currency == "USD"
    assert by_sym["SPX.US"].asset_type == AssetType.INDEX and by_sym["SPX.US"].region == "US"


@pytest.mark.asyncio
async def test_upgrade_cn_db_backfills_global_seed_without_duplicates(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(data_root=tmp_path / "data", meta_db_path=tmp_path / "meta.db")
    await engine.initialise()
    try:
        # Simulate pre-existing 0.6.1 DB containing 60 A-share stocks (> threshold=50)
        cn_dummy = [
            Security(
                symbol=f"600{i:03d}.SH",
                name=f"沪股{i}",
                market=Market.CN_A,
                asset_type=AssetType.STOCK,
                currency="CNY",
            )
            for i in range(60)
        ]
        await engine.sqlite.upsert_securities(cn_dummy)
        inserted = await engine.sqlite.seed_builtin_catalog_if_sparse(min_threshold=50)
        assert inserted >= 90
        baba = await engine.sqlite.get_security("BABA.US")
        tencent = await engine.sqlite.get_security("00700.HK")
        assert baba is not None and baba.region == "US" and baba.currency == "USD"
        assert tencent is not None and tencent.region == "HK" and tencent.currency == "HKD"
    finally:
        await engine.close()


def test_global_search_pools_and_topbar_indices_summary_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    get_settings.cache_clear()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=tmp_path / "meta.db")
    asyncio.run(engine.initialise())
    orig_engine = market_module._storage_engine
    market_module._storage_engine = engine
    market_module._bars_cache.clear()

    try:
        # Seed global catalog and bars for 000001.SH, HSI.HK, SPX.US
        asyncio.run(engine.sqlite.seed_builtin_catalog_if_sparse(min_threshold=50))
        spx_bars = [
            MarketBar(
                symbol="SPX.US",
                timeframe=Timeframe.D1,
                ts=datetime(2026, 7, 14, 4, 0, tzinfo=UTC),
                open=5500.0,
                high=5520.0,
                low=5490.0,
                close=5500.0,
                volume=1000.0,
                amount=5500000.0,
                source_id="yahoo",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
            MarketBar(
                symbol="SPX.US",
                timeframe=Timeframe.D1,
                ts=datetime(2026, 7, 15, 4, 0, tzinfo=UTC),
                open=5510.0,
                high=5560.0,
                low=5505.0,
                close=5555.0,
                volume=1100.0,
                amount=6110500.0,
                source_id="yahoo",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
        ]
        hsi_bars = [
            MarketBar(
                symbol="HSI.HK",
                timeframe=Timeframe.D1,
                ts=datetime(2026, 7, 15, 0, 0, tzinfo=UTC),
                open=20000.0,
                high=20250.0,
                low=19900.0,
                close=20200.0,
                volume=2000.0,
                amount=40400000.0,
                source_id="yahoo",
                data_origin=DataOrigin.REAL_PROVIDER,
            ),
        ]
        asyncio.run(engine.write_bars(spx_bars, deferred=False))
        asyncio.run(engine.write_bars(hsi_bars, deferred=False))

        client = TestClient(create_app())

        # Multi-dimensional search (Chinese name & pinyin initials)
        res_cn_name = client.get("/api/v1/market/securities?region=US&search=英伟达")
        assert res_cn_name.status_code == 200
        assert [i["symbol"] for i in res_cn_name.json()["items"]] == ["NVDA.US"]

        res_py = client.get("/api/v1/market/securities?region=US&search=ywd")
        assert res_py.status_code == 200
        assert any(i["symbol"] == "NVDA.US" for i in res_py.json()["items"])

        # Expanded preset pools
        pools_res = client.get("/api/v1/acquisition/pools")
        assert pools_res.status_code == 200
        pools = pools_res.json()["pools"]
        assert {"hk_core", "us_tech", "global_indices"}.issubset(pools.keys())
        assert "00700.HK" in pools["hk_core"]
        assert "AAPL.US" in pools["us_tech"]
        assert pools["global_indices"] == [
            "000001.SH",
            "399001.SZ",
            "HSI.HK",
            "SPX.US",
            "NDX.US",
            "DJI.US",
        ]

        # Cold start defaults to 2 TopBar indices (000001.SH + SPX.US)
        cfg_res = client.get("/api/v1/market/indices/config")
        assert cfg_res.status_code == 200
        assert cfg_res.json()["symbols"] == ["000001.SH", "SPX.US"]
        assert cfg_res.json()["default_symbols"] == ["000001.SH", "SPX.US"]

        # Batch global indices summary (strict 2-close pct_change & DST exchange_tz)
        sum_res = client.get("/api/v1/market/indices/summary")
        assert sum_res.status_code == 200
        by_idx = {it["symbol"]: it for it in sum_res.json()["items"]}
        assert list(by_idx.keys()) == ["000001.SH", "SPX.US"]
        spx = by_idx["SPX.US"]
        assert spx["has_data"] is True
        assert spx["last_price"] == pytest.approx(5555.0)
        assert spx["prev_close"] == pytest.approx(5500.0)
        assert spx["pct_change"] == pytest.approx(1.0)
        assert spx["currency"] == "USD"
        assert spx["exchange_tz"] == "America/New_York"
        assert spx["last_trade_date"] == "2026-07-15"
        assert by_idx["000001.SH"]["has_data"] is False

        # Explicit symbols query supports >6 indices cleanly
        multi_sum = client.get(
            "/api/v1/market/indices/summary?symbols=000001.SH,HSI.HK,SPX.US,NDX.US,DJI.US,N225.JP,KS11.KR"
        )
        assert multi_sum.status_code == 200
        assert multi_sum.json()["total"] == 7
        assert [it["symbol"] for it in multi_sum.json()["items"]][1] == "HSI.HK"

        # Variable-length persistence (1, 3, 13, 0 items) + schema_version=2 check
        cfg_file = cache_root / "runtime" / "topbar_indices.json"
        for subset in (
            ["000001.SH"],
            ["000001.SH", "HSI.HK", "SPX.US"],
            [
                "000001.SH", "399001.SZ", "000300.SH", "399006.SZ", "HSI.HK", "HSTECH.HK",
                "SPX.US", "NDX.US", "DJI.US", "IXIC.US", "TWII.TW", "N225.JP", "KS11.KR",
            ],
        ):
            put_res = client.put("/api/v1/market/indices/config", json={"symbols": subset})
            assert put_res.status_code == 200
            assert put_res.json()["symbols"] == subset
            persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
            assert persisted["schema_version"] == 2
            assert persisted["symbols"] == subset

        # Empty list [] is allowed & /indices/summary returns total=0, items=[]
        empty_put = client.put("/api/v1/market/indices/config", json={"symbols": []})
        assert empty_put.status_code == 200
        assert empty_put.json()["symbols"] == []
        empty_sum = client.get("/api/v1/market/indices/summary")
        assert empty_sum.status_code == 200
        assert empty_sum.json() == {"total": 0, "items": []}

        # Duplicate symbols rejected (422)
        bad_dup = client.put(
            "/api/v1/market/indices/config",
            json={"symbols": ["000001.SH", "000001.SH"]},
        )
        assert bad_dup.status_code == 422

        # Exceeding MAX_TOPBAR_INDICES (20) rejected (422)
        too_many = [f"600{i:03d}.SH" for i in range(21)]
        bad_max = client.put("/api/v1/market/indices/config", json={"symbols": too_many})
        assert bad_max.status_code == 422

        # Corrupted topbar_indices.json falls back cleanly to default 2 items
        cfg_file.write_text("{corrupt-json", encoding="utf-8")
        corrupt_cfg = client.get("/api/v1/market/indices/config")
        assert corrupt_cfg.status_code == 200
        assert corrupt_cfg.json()["symbols"] == ["000001.SH", "SPX.US"]

        # reset_default=true restores default 2 items
        reset_res = client.put("/api/v1/market/indices/config", json={"reset_default": True})
        assert reset_res.status_code == 200
        assert reset_res.json()["symbols"] == ["000001.SH", "SPX.US"]
    finally:
        asyncio.run(engine.close())
        market_module._storage_engine = orig_engine
        market_module._bars_cache.clear()
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_index_stock_routing_fix_061.py
# ==========================================================================

def test_index_detection_and_market_routing() -> None:
    assert is_index_symbol("000001.SH") is True
    assert is_index_symbol("000300.SH") is True
    assert is_index_symbol("399001.SZ") is True
    assert is_index_symbol("399006.SZ") is True
    assert is_index_symbol("HSI.HK") is True
    assert is_index_symbol("SPX.US") is True

    # Ping An Bank must remain equity, never classified as index
    assert is_index_symbol("000001.SZ") is False
    assert is_index_symbol("600519.SH") is False

    assert service_infer_market("000001.SH") == Market.INDEX
    assert parquet_infer_market("000001.SH") == Market.INDEX
    assert service_infer_market("000001.SZ") == Market.CN_A
    assert parquet_infer_market("000001.SZ") == Market.CN_A


def test_baostock_explicit_exchange_precedence() -> None:
    assert to_baostock_code("000001.SH") == "sh.000001"
    assert to_baostock_code("000001.SZ") == "sz.000001"
    assert to_baostock_code("399001.SZ") == "sz.399001"
    assert to_baostock_code("600519.SH") == "sh.600519"


@pytest.mark.asyncio
async def test_akshare_routes_000001_sh_to_index_and_000001_sz_to_equity() -> None:
    provider = AKShareProvider()
    start = datetime(2026, 3, 1, tzinfo=UTC)
    end = datetime(2026, 3, 10, tzinfo=UTC)

    index_df = pd.DataFrame(
        {
            "日期": ["2026-03-03", "2026-03-04"],
            "开盘": [3310.0, 3325.0],
            "最高": [3340.0, 3360.0],
            "最低": [3300.0, 3315.0],
            "收盘": [3330.5, 3352.2],
            "成交量": [1000000.0, 1100000.0],
            "成交额": [5000000000.0, 5200000000.0],
        }
    )
    stock_df = pd.DataFrame(
        {
            "日期": ["2026-03-03", "2026-03-04"],
            "开盘": [11.95, 12.00],
            "最高": [12.10, 12.15],
            "最低": [11.90, 11.95],
            "收盘": [12.02, 12.08],
            "成交量": [500000.0, 520000.0],
            "成交额": [600000000.0, 620000000.0],
        }
    )

    calls: list[str] = []

    class FakeAk:
        def index_zh_a_hist(self, **kwargs: object) -> pd.DataFrame:
            calls.append(f"index_zh_a_hist:{kwargs.get('symbol')}")
            return index_df

        def stock_zh_a_hist(self, **kwargs: object) -> pd.DataFrame:
            calls.append(f"stock_zh_a_hist:{kwargs.get('symbol')}")
            return stock_df

    with patch.dict("sys.modules", {"akshare": FakeAk()}):
        idx_resp = await provider.fetch_raw_bars("000001.SH", Timeframe.D1, start, end)
        stk_resp = await provider.fetch_raw_bars("000001.SZ", Timeframe.D1, start, end)

    assert idx_resp.success is True
    assert float(idx_resp.raw_df["收盘"].iloc[-1]) == pytest.approx(3352.2)
    assert stk_resp.success is True
    assert float(stk_resp.raw_df["收盘"].iloc[-1]) == pytest.approx(12.08)
    assert calls == ["index_zh_a_hist:000001", "stock_zh_a_hist:000001"]


@pytest.mark.asyncio
async def test_akshare_snapshot_preserves_000001_sh_and_000001_sz_separation() -> None:
    provider = AKShareProvider()

    class FakeAk:
        def stock_zh_index_spot_em(self, symbol: str = "") -> pd.DataFrame:
            return pd.DataFrame(
                {
                    "代码": ["000001", "399001"],
                    "名称": ["上证指数", "深证成指"],
                    "今开": [3320.0, 10600.0],
                    "最高": [3350.0, 10700.0],
                    "最低": [3310.0, 10550.0],
                    "最新价": [3342.8, 10680.5],
                    "成交量": [1000000.0, 2000000.0],
                    "成交额": [5000000000.0, 6000000000.0],
                }
            )

        def stock_zh_a_spot_em(self) -> pd.DataFrame:
            return pd.DataFrame(
                {
                    "代码": ["000001", "600519"],
                    "名称": ["平安银行", "贵州茅台"],
                    "今开": [11.98, 1520.0],
                    "最高": [12.10, 1535.0],
                    "最低": [11.92, 1515.0],
                    "最新价": [12.02, 1530.0],
                    "成交量": [400000.0, 20000.0],
                    "成交额": [480000000.0, 3000000000.0],
                }
            )

    with patch.dict("sys.modules", {"akshare": FakeAk()}):
        idx_resps = await provider.fetch_market_daily_snapshot(
            Market.INDEX, datetime(2026, 3, 4, tzinfo=UTC)
        )
        cn_resps = await provider.fetch_market_daily_snapshot(
            Market.CN_A, datetime(2026, 3, 4, tzinfo=UTC)
        )

    assert {r.symbol for r in idx_resps} == {"000001.SH", "399001.SZ"}
    assert {r.symbol for r in cn_resps} == {"000001.SZ", "600519.SH"}


@pytest.mark.asyncio
async def test_service_plausibility_guard_rejects_poisoned_index_bars(tmp_path: Path) -> None:
    assert check_index_price_plausibility("000001.SH", [12.02]) is False
    assert check_index_price_plausibility("000001.SH", [3340.5]) is True
    assert check_index_price_plausibility("000001.SZ", [12.02]) is True

    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
    )
    await engine.initialise()
    try:
        now = datetime.now(UTC)
        raw_df = pd.DataFrame(
            {
                "date": ["2026-03-04"],
                "open": [12.0],
                "high": [12.1],
                "low": [11.95],
                "close": [12.02],
                "volume": [500000.0],
                "amount": [600000000.0],
            }
        )
        poisoned = RawProviderResponse(
            symbol="000001.SH",
            timeframe=Timeframe.D1,
            raw_df=raw_df,
            raw_payload_text="date,close\n2026-03-04,12.02",
            source_id="fake_provider",
            source_interface="fake:index",
            volume_unit=VolumeUnit.SHARE,
            request_ts=now,
            response_ts=now,
            latency_ms=1.0,
            success=True,
        )

        class PoisonProvider:
            provider_id = "fake_provider"
            supported_markets = [Market.INDEX]

            async def fetch_raw_bars(self, **kwargs: object) -> RawProviderResponse:
                return poisoned

        registry = ProviderRegistry()
        registry._providers["fake_provider"] = PoisonProvider()  # type: ignore[assignment]
        service = AcquisitionService(registry=registry, storage=engine)

        with pytest.raises(DataQualityError, match="implausible"):
            await service.acquire_bars(
                symbol="000001.SH",
                timeframe=Timeframe.D1,
                start=datetime(2026, 3, 1, tzinfo=UTC),
                end=datetime(2026, 3, 10, tzinfo=UTC),
                save_to_storage=True,
                provider_preference="fake_provider",
            )

        stored = await engine.read_bars(
            symbol="000001.SH",
            timeframe=Timeframe.D1,
            start=datetime(2026, 1, 1, tzinfo=UTC),
            end=datetime(2026, 12, 31, tzinfo=UTC),
        )
        assert stored.is_empty()
    finally:
        await engine.close()


# ==========================================================================
# Merged from test_market_profile_061.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_tw_jp_kr_markets_063.py
# ==========================================================================

def test_tw_jp_kr_profiles_and_index_classification() -> None:
    for region, cur, tz in (
        ("TW", "TWD", "Asia/Taipei"),
        ("JP", "JPY", "Asia/Tokyo"),
        ("KR", "KRW", "Asia/Seoul"),
    ):
        prof = get_market_profile(region)
        assert prof.live_supported is True
        assert prof.currency == cur
        assert prof.timezone == tz

    assert infer_listing_region("2330.TW") == "TW"
    assert infer_listing_region("6488.TWO") == "TW"
    assert infer_exchange_code("2330.TW") == "TWSE"
    assert infer_exchange_code("6488.TWO") == "TPEX"
    assert infer_market_from_symbol("2330.TW") == Market.TW

    assert infer_listing_region("7203.T") == "JP"
    assert infer_listing_region("N225.JP") == "JP"
    assert infer_exchange_code("7203.T") == "TSE"
    assert infer_market_from_symbol("7203.T") == Market.JP

    assert infer_listing_region("005930.KS") == "KR"
    assert infer_listing_region("247540.KQ") == "KR"
    assert infer_listing_region("KS11.KR") == "KR"
    assert infer_exchange_code("005930.KS") == "KRX"
    assert infer_market_from_symbol("247540.KQ") == Market.KR

    for idx_sym in ("TWII.TW", "N225.JP", "TOPX.JP", "KS11.KR", "KQ11.KR"):
        assert is_index_symbol(idx_sym) is True
        assert infer_market_from_symbol(idx_sym) == Market.INDEX

    assert check_index_price_plausibility("TWII.TW", [22500.0]) is True
    assert check_index_price_plausibility("TWII.TW", [15.0]) is False
    assert check_index_price_plausibility("N225.JP", [38900.0]) is True
    assert check_index_price_plausibility("N225.JP", [120.0]) is False
    assert check_index_price_plausibility("KS11.KR", [2450.0]) is True
    assert check_index_price_plausibility("KS11.KR", [12.0]) is False


def test_yahoo_lossless_mapping_for_tw_jp_kr_equities_and_indices() -> None:
    pairs = [
        ("2330.TW", "2330.TW"),
        ("6488.TWO", "6488.TWO"),
        ("TWII.TW", "^TWII"),
        ("7203.T", "7203.T"),
        ("N225.JP", "^N225"),
        ("TOPX.JP", "^TOPX"),
        ("005930.KS", "005930.KS"),
        ("247540.KQ", "247540.KQ"),
        ("KS11.KR", "^KS11"),
        ("KQ11.KR", "^KQ11"),
    ]
    for canonical, yahoo_code in pairs:
        assert to_yahoo_ticker(canonical) == yahoo_code
        assert from_yahoo_ticker(yahoo_code) == canonical

    prov = YahooFinanceProvider()
    for mkt in (Market.TW, Market.JP, Market.KR, Market.INDEX):
        assert mkt in prov.supported_markets


@pytest.mark.asyncio
async def test_tw_jp_kr_routing_strictly_excludes_baostock_and_akshare(
    tmp_path,
) -> None:
    engine = CompositeStorageEngine(data_root=tmp_path / "data", meta_db_path=tmp_path / "meta.db")
    await engine.initialise()
    try:
        calls: list[str] = []

        class _StubProvider(BaseProvider):
            def __init__(self, pid: str, mkts: list[Market]) -> None:
                self._pid = pid
                self._mkts = mkts

            @property
            def provider_id(self) -> str:
                return self._pid

            @property
            def supported_markets(self) -> list[Market]:
                return self._mkts

            @property
            def supported_timeframes(self) -> list[Timeframe]:
                return [Timeframe.D1]

            async def check_health(self) -> bool:
                return True

            async def fetch_security_list(self, market: Market) -> list:
                _ = market
                return []

            async def fetch_raw_bars(
                self,
                symbol: str,
                timeframe: Timeframe,
                start: datetime,
                end: datetime,
            ) -> RawProviderResponse:
                _ = (start, end)
                calls.append(f"{self._pid}:{symbol}")
                df = pd.DataFrame(
                    [
                        {
                            "date": "2026-12-03",
                            "open": 1000.0,
                            "high": 1020.0,
                            "low": 995.0,
                            "close": 1015.0,
                            "volume": 100000.0,
                            "amount": 101500000.0,
                        }
                    ]
                )
                return RawProviderResponse(
                    symbol=symbol,
                    timeframe=timeframe,
                    raw_df=df,
                    raw_payload_text="[]",
                    source_id=self._pid,
                    source_interface=f"{self._pid}_test",
                    volume_unit=VolumeUnit.SHARE,
                    request_ts=datetime.now(UTC),
                    response_ts=datetime.now(UTC),
                    latency_ms=5.0,
                    success=self._pid == "yahoo",
                    error_message="" if self._pid == "yahoo" else "should not run",
                )

        reg = ProviderRegistry(environment="test", allow_mock=False)
        reg.register(_StubProvider("baostock", [Market.CN_A, Market.TW, Market.JP, Market.KR]))
        reg.register(_StubProvider("akshare", [Market.CN_A, Market.TW, Market.JP, Market.KR]))
        reg.register(_StubProvider("yahoo", [Market.TW, Market.JP, Market.KR, Market.INDEX]))

        svc = AcquisitionService(registry=reg, storage=engine, raw_storage_dir=tmp_path / "raw")
        for sym in ("2330.TW", "7203.T", "005930.KS"):
            bars, _spec, archive = await svc.acquire_bars(
                sym,
                Timeframe.D1,
                datetime(2026, 12, 1, tzinfo=UTC),
                datetime(2026, 12, 4, tzinfo=UTC),
            )
            assert len(bars) == 1
            assert archive.provider_name == "yahoo"

        assert calls == ["yahoo:2330.TW", "yahoo:7203.T", "yahoo:005930.KS"]
    finally:
        await engine.close()


# ==========================================================================
# Merged from test_fx_service_063.py
# ==========================================================================

def test_fx_bidirectional_conversion_and_cny_ratios() -> None:
    rates = {
        "USD": 1.0,
        "CNY": 7.20,
        "HKD": 7.80,
        "TWD": 32.0,
        "JPY": 150.0,
        "KRW": 1440.0,
    }
    assert convert_currency(100.0, "USD", "CNY", rates) == pytest.approx(720.0)
    assert convert_currency(3200.0, "TWD", "CNY", rates) == pytest.approx(720.0)
    assert convert_currency(15000.0, "JPY", "USD", rates) == pytest.approx(100.0)
    assert convert_currency(144000.0, "KRW", "CNY", rates) == pytest.approx(720.0)
    assert convert_currency(100.0, "HKD", "HKD", rates) == 100.0

    to_cny = compute_rates_to_cny(rates)
    assert set(to_cny.keys()) == set(SUPPORTED_FX_CURRENCIES)
    assert to_cny["CNY"] == 1.0
    assert to_cny["USD"] == pytest.approx(7.20)
    assert to_cny["TWD"] == pytest.approx(7.20 / 32.0)

    with pytest.raises(ValueError):
        convert_currency(10.0, "EUR", "CNY", rates)


@pytest.mark.asyncio
async def test_fx_four_tier_failover_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file = tmp_path / "fx_cache.json"
    svc = FxRateService(cache_path=cache_file, ttl_seconds=3600.0)

    # 1. Yahoo primary succeeds -> persists to disk
    async def _yahoo_ok(_proxy: str | None) -> dict[str, float]:
        return {
            "USD": 1.0,
            "CNY": 7.24,
            "HKD": 7.79,
            "TWD": 32.4,
            "JPY": 151.2,
            "KRW": 1398.0,
        }

    monkeypatch.setattr(svc, "_fetch_from_yahoo", _yahoo_ok)
    snap1 = await svc.get_rates(force_refresh=True)
    assert snap1.source == "yahoo"
    assert snap1.is_fallback is False
    assert snap1.rates_per_usd["TWD"] == pytest.approx(32.4)
    assert cache_file.is_file()

    # Subsequent non-refresh call uses in-memory cache (no upstream call)
    async def _fail_live(_proxy: str | None) -> None:
        return None

    monkeypatch.setattr(svc, "_fetch_from_yahoo", _fail_live)
    monkeypatch.setattr(svc, "_fetch_from_open_er_api", _fail_live)
    snap_mem = await svc.get_rates(force_refresh=False)
    assert snap_mem.rates_per_usd["CNY"] == pytest.approx(7.24)

    # 2. Force refresh when Yahoo fails -> open_er_api secondary succeeds
    async def _er_ok(_proxy: str | None) -> dict[str, float]:
        return {
            "USD": 1.0,
            "CNY": 7.28,
            "HKD": 7.77,
            "TWD": 32.6,
            "JPY": 149.5,
            "KRW": 1405.0,
        }

    monkeypatch.setattr(svc, "_fetch_from_open_er_api", _er_ok)
    snap2 = await svc.get_rates(force_refresh=True)
    assert snap2.source == "open_er_api"
    assert snap2.is_fallback is False
    assert snap2.rates_per_usd["JPY"] == pytest.approx(149.5)

    # 3. Both upstream sources fail + expired disk cache -> uses stale local_cache
    old_payload = json.loads(cache_file.read_text(encoding="utf-8"))
    old_payload["as_of"] = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    cache_file.write_text(json.dumps(old_payload), encoding="utf-8")

    monkeypatch.setattr(svc, "_fetch_from_open_er_api", _fail_live)
    snap3 = await svc.get_rates(force_refresh=True)
    assert snap3.source == "local_cache"
    assert snap3.is_fallback is True
    assert snap3.rates_per_usd["KRW"] == pytest.approx(1405.0)

    # 4. No disk cache + all network offline -> static_fallback
    cache_file.unlink()
    svc2 = FxRateService(cache_path=cache_file, ttl_seconds=3600.0)
    monkeypatch.setattr(svc2, "_fetch_from_yahoo", _fail_live)
    monkeypatch.setattr(svc2, "_fetch_from_open_er_api", _fail_live)
    snap4 = await svc2.get_rates(force_refresh=True)
    assert snap4.source == "static_fallback"
    assert snap4.is_fallback is True
    assert snap4.rates_per_usd["CNY"] == STATIC_FALLBACK_RATES_PER_USD["CNY"]


def test_fx_rates_api_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))

    stub_snap = FxRatesSnapshot(
        base="USD",
        rates_per_usd=dict(STATIC_FALLBACK_RATES_PER_USD),
        rates_to_cny=compute_rates_to_cny(STATIC_FALLBACK_RATES_PER_USD),
        as_of="2026-12-04T10:00:00+00:00",
        source="open_er_api",
        is_fallback=False,
    )

    class _StubSvc:
        async def get_rates(
            self, *, force_refresh: bool = False, proxy_url: str | None = None
        ) -> FxRatesSnapshot:
            _ = (force_refresh, proxy_url)
            return stub_snap

    import api.v1.market as market_api

    monkeypatch.setattr(market_api, "get_fx_service", lambda: _StubSvc())
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/market/fx/rates?refresh=true")
    assert resp.status_code == 200
    body = resp.json()
    assert body["base"] == "USD"
    assert body["source"] == "open_er_api"
    assert body["is_fallback"] is False
    for cur in SUPPORTED_FX_CURRENCIES:
        assert cur in body["rates_per_usd"]
        assert cur in body["rates_to_cny"]

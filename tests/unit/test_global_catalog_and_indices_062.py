"""
tests/unit/test_global_catalog_and_indices_062.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Tests for 0.6.2 global offline catalog seed (HK/US + ADRs), multi-dimensional search,
expanded preset pools, TopBar 6-index cross-timezone return calculation & custom persistence.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from acquisition.catalog_seed import load_builtin_catalog_seed, load_global_catalog_seed
from api.app import create_app
from config.settings import get_settings
from core.entities import AssetType, DataOrigin, Market, MarketBar, Security, Timeframe
from storage.composite_engine import CompositeStorageEngine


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

        # Batch global indices summary (strict 2-close pct_change & DST exchange_tz)
        sum_res = client.get("/api/v1/market/indices/summary")
        assert sum_res.status_code == 200
        by_idx = {it["symbol"]: it for it in sum_res.json()["items"]}
        assert list(by_idx.keys()) == [
            "000001.SH",
            "399001.SZ",
            "HSI.HK",
            "SPX.US",
            "NDX.US",
            "DJI.US",
        ]
        spx = by_idx["SPX.US"]
        assert spx["has_data"] is True
        assert spx["last_price"] == pytest.approx(5555.0)
        assert spx["prev_close"] == pytest.approx(5500.0)
        assert spx["pct_change"] == pytest.approx(1.0)
        assert spx["currency"] == "USD"
        assert spx["exchange_tz"] == "America/New_York"
        assert spx["last_trade_date"] == "2026-07-15"
        assert by_idx["NDX.US"]["has_data"] is False

        # Custom 6-slot persistence & reset
        put_res = client.put(
            "/api/v1/market/indices/config",
            json={
                "symbols": [
                    "000001.SH",
                    "399001.SZ",
                    "HSI.HK",
                    "HSTECH.HK",
                    "SPX.US",
                    "NDX.US",
                ]
            },
        )
        assert put_res.status_code == 200
        assert put_res.json()["symbols"][3] == "HSTECH.HK"

        bad_res = client.put(
            "/api/v1/market/indices/config",
            json={"symbols": ["000001.SH", "000001.SH", "HSI.HK", "SPX.US", "NDX.US", "DJI.US"]},
        )
        assert bad_res.status_code == 422

        reset_res = client.put("/api/v1/market/indices/config", json={"reset_default": True})
        assert reset_res.status_code == 200
        assert reset_res.json()["symbols"] == [
            "000001.SH",
            "399001.SZ",
            "HSI.HK",
            "SPX.US",
            "NDX.US",
            "DJI.US",
        ]
    finally:
        asyncio.run(engine.close())
        market_module._storage_engine = orig_engine
        market_module._bars_cache.clear()
        get_settings.cache_clear()

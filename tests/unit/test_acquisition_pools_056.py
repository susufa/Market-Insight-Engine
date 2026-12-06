"""
tests/unit/test_acquisition_pools_056.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit & API tests for Market Insight Engine 0.5.6 deliverables:
- 6-region listing exchange classifier (`CN`, `HK`, `TW`, `JP`, `KR`, `US`)
  with strict exchange-suffix precedence (US-listed Chinese ADRs -> `US`)
- `GET /api/v1/acquisition/pools` constituent resolution
- `POST /api/v1/acquisition/preflight` `resolved_symbols` single-source-of-truth
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import (
    AssetType,
    ListingStatus,
    Market,
    Security,
    classify_listing_region,
)
from storage.composite_engine import CompositeStorageEngine


def test_classify_listing_region_by_exchange() -> None:
    assert classify_listing_region("600519.SH") == "CN"
    assert classify_listing_region("000002.SZ") == "CN"
    assert classify_listing_region("430047.BJ") == "CN"
    assert classify_listing_region("00700.HK") == "HK"
    assert classify_listing_region("HSI.HK", Market.INDEX) == "HK"
    assert classify_listing_region("2330.TW") == "TW"
    assert classify_listing_region("7203.T") == "JP"
    assert classify_listing_region("005930.KS") == "KR"
    assert classify_listing_region("247540.KQ") == "KR"
    # US-listed Chinese ADRs must map strictly to US even if market tag was mislabeled
    assert classify_listing_region("BABA.US", Market.CN_A) == "US"
    assert classify_listing_region("PDD.US") == "US"
    assert classify_listing_region("AAPL.NASDAQ") == "US"
    assert classify_listing_region("TSM.NYSE") == "US"


def test_acquisition_pools_and_preflight_resolved_symbols(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data_056"
    cache_root = tmp_path / "cache_056"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    market_module._storage_engine = None
    acq_module._task_manager = None

    async def _seed() -> None:
        settings = get_settings()
        engine = CompositeStorageEngine(
            data_root=settings.data_root,
            meta_db_path=settings.meta_db_path,
        )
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
                        currency="CNY",
                    ),
                    Security(
                        symbol="000006.SZ",
                        name="深振业A",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        currency="CNY",
                    ),
                ]
            )
            await engine.sqlite.upsert_watchlist_item(
                symbol="000006.SZ", note="watch", sort_order=0
            )
        finally:
            await engine.close()

    asyncio.run(_seed())

    app = create_app()
    with TestClient(app) as client:
        pools_resp = client.get("/api/v1/acquisition/pools")
        assert pools_resp.status_code == 200
        body = pools_resp.json()
        assert body["pools"]["hs300"] == acq_module._DEFAULT_POOL_MEMBERS["hs300"]
        assert body["counts"]["hs300"] == len(acq_module._DEFAULT_POOL_MEMBERS["hs300"])
        assert body["pools"]["zz500"] == acq_module._DEFAULT_POOL_MEMBERS["zz500"]
        assert body["pools"]["cyb50"] == acq_module._DEFAULT_POOL_MEMBERS["cyb50"]
        assert body["pools"]["watchlist"] == ["000006.SZ"]
        assert "000006.SZ" not in body["pools"]["hs300"]

        pre_resp = client.post(
            "/api/v1/acquisition/preflight",
            json={"scope": "pool", "pool_name": "hs300", "date_mode": "smart_incremental"},
        )
        assert pre_resp.status_code == 200
        pre_json = pre_resp.json()
        assert pre_json["resolved_symbols"] == body["pools"]["hs300"]
        assert pre_json["resolved_symbol_count"] == len(body["pools"]["hs300"])

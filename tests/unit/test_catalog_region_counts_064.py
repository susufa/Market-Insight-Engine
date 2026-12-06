"""
tests/unit/test_catalog_region_counts_064.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression tests verifying the 0.6.4 fix for the 8,000-row catalog truncation bug:
- `SQLiteMetaManager.get_region_counts()` returns exact counts grouped by region.
- `GET /api/v1/market/securities/counts` returns non-truncated per-region counts.
- `GET /api/v1/market/securities` accepts `limit` up to 50,000 and `?q=` alias,
  includes `region_counts`, and returns full >8,000 US A-Z & HK entries without cutoff.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from api.app import create_app
from config.settings import get_settings
from core.entities import AssetType, ListingStatus, Market, Security
from storage.composite_engine import CompositeStorageEngine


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

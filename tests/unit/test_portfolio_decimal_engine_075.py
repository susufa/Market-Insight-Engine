"""
tests/unit/test_portfolio_decimal_engine_075.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic unit & integration tests for Market Insight Engine `0.7.5`:
1. Lossless SQLite V8 -> V9 migration preserving legacy tables and adding
   `portfolio_accounts`, `portfolio_trades`, and `portfolio_positions`.
2. Full `decimal.Decimal` double-entry lifecycle (`CASH_IN`, `BUY`, averaging,
   partial `SELL`, `DIVIDEND`, full zero-residue clearout, edit/delete recompute,
   and oversell HTTP 422 guard).
3. Cross-currency (`CNY` / `HKD` / `USD`) consolidated valuation, market-data +
   `cost_fallback` pricing, allocations (`market` / `currency` / `sector`), CSV/JSON
   ledger export, and zero leakage into `/api/v1/system/logs*`.
"""

from __future__ import annotations

import asyncio
import io
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import aiosqlite
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Security, Timeframe
from core.fx_service import FxRateService, FxRatesSnapshot
from core.log_stream import clear_registered_secrets
from storage.sqlite_meta import (
    LATEST_SCHEMA_VERSION,
    SQLiteMetadataManager,
    _migrate_v1,
    _migrate_v2,
    _migrate_v3,
    _migrate_v4,
    _migrate_v5,
    _migrate_v6,
    _migrate_v7,
    _migrate_v8,
)


def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


def test_sqlite_v8_to_v9_lossless_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "v8_to_v9.db"

    async def _run() -> None:
        # Simulate a full V8 database with rows in securities & news_items
        async with aiosqlite.connect(db_path) as conn:
            for mig in (
                _migrate_v1,
                _migrate_v2,
                _migrate_v3,
                _migrate_v4,
                _migrate_v5,
                _migrate_v6,
                _migrate_v7,
                _migrate_v8,
            ):
                await mig(conn)
            await conn.execute(
                """
                INSERT INTO securities
                (symbol, name, market, asset_type, listing_status, currency,
                 region, exchange, en_name, updated_at)
                VALUES ('600519.SH', '贵州茅台', 'CN_A', 'stock', 'listed', 'CNY',
                        'CN', 'SSE', 'Kweichow Moutai', '2026-12-01T00:00:00Z');
                """
            )
            await conn.execute("PRAGMA user_version = 8;")
            await conn.commit()

        mgr = SQLiteMetadataManager(db_path=db_path)
        await mgr.connect()
        try:
            assert LATEST_SCHEMA_VERSION == 10
            assert await mgr.get_schema_version() == 10
            sec = await mgr.get_security("600519.SH")
            assert sec is not None and sec.name == "贵州茅台"

            async with mgr.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ) as cur:
                tables = {str(r[0]) for r in await cur.fetchall()}
            expected_v9 = {"portfolio_accounts", "portfolio_trades", "portfolio_positions"}
            assert expected_v9.issubset(tables)
        finally:
            await mgr.close()

    asyncio.run(_run())


def test_decimal_double_entry_lifecycle_and_oversell_guard(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    app = create_app()
    with TestClient(app) as client:
        # 1. Create CNY account with 100,000.00 initial cash
        acc_resp = client.post(
            "/api/v1/portfolio/accounts",
            json={
                "name": "PrivLedgerCN",
                "base_currency": "CNY",
                "initial_cash": "100000.00",
                "notes": "ConfidentialVault075",
            },
        )
        assert acc_resp.status_code == 200
        acc_id = acc_resp.json()["account_id"]

        # 2. CASH_IN 50,000.00 (fee 10.00 -> net +49,990.00 -> 149,990.00)
        r_in = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "CASH_IN",
                "price": "50000.00",
                "quantity": "1",
                "fee": "10.00",
                "trade_date": "2026-03-01",
            },
        )
        assert r_in.status_code == 200

        # 3. First BUY 100 x 600519.SH @ 100.00 + fee 15.00 -> gross 10,015.00 -> avg 100.15
        r_buy1 = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "currency": "CNY",
                "price": "100.00",
                "quantity": "100",
                "fee": "15.00",
                "trade_date": "2026-03-02",
            },
        )
        assert r_buy1.status_code == 200

        # 4. Second BUY 100 x 600519.SH @ 120.00 + fee 15.00 -> gross 12,015.00
        # Total cost = 22,030.00 across 200 shares -> weighted avg_cost = 110.15
        # Cash = 149,990.00 - 10,015.00 - 12,015.00 = 127,960.00
        r_buy2 = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "currency": "CNY",
                "price": "120.00",
                "quantity": "100",
                "fee": "15.00",
                "trade_date": "2026-03-03",
            },
        )
        assert r_buy2.status_code == 200

        # 5. Oversell attempt (SELL 250 > 200 held) -> strict HTTP 422 without dirty persistence
        r_over = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "SELL",
                "symbol": "600519.SH",
                "price": "130.00",
                "quantity": "250",
                "fee": "0",
                "trade_date": "2026-03-04",
            },
        )
        assert r_over.status_code == 422

        # 6. Partial SELL 50 @ 130.00 (fee 10.00) -> proceeds +6,490.00
        # Realized delta = (130.00 - 110.15) * 50 - 10.00 = 992.50 - 10.00 = 982.50
        # Cash = 127,960.00 + 6,490.00 = 134,450.00, remaining qty = 150
        r_sell = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "SELL",
                "symbol": "600519.SH",
                "price": "130.00",
                "quantity": "50",
                "fee": "10.00",
                "trade_date": "2026-03-05",
            },
        )
        assert r_sell.status_code == 200

        # 7. DIVIDEND: 2.50/share * 150 - fee 5.00 = +370.00 -> Cash = 134,820.00
        r_div = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "DIVIDEND",
                "symbol": "600519.SH",
                "price": "2.50",
                "quantity": "150",
                "fee": "5.00",
                "trade_date": "2026-03-06",
            },
        )
        assert r_div.status_code == 200

        sum_mid = client.get("/api/v1/portfolio/summary", params={"account_id": acc_id}).json()
        assert sum_mid["available_cash"] == "134820.00"
        assert sum_mid["total_realized_pnl"] == "982.50"
        assert sum_mid["total_dividend_income"] == "370.00"
        assert sum_mid["positions"][0]["quantity"] == "150"
        assert sum_mid["positions"][0]["avg_cost"] == "110.15"
        assert sum_mid["positions"][0]["price_source"] == "cost_fallback"

        # 8. Edit buy2 price from 120.00 -> 140.00 -> recomputes avg_cost to 120.15, realized 482.50
        buy2_id = r_buy2.json()["trade_id"]
        r_edit = client.put(
            f"/api/v1/portfolio/trades/{buy2_id}",
            json={"price": "140.00"},
        )
        assert r_edit.status_code == 200
        sum_edited = client.get("/api/v1/portfolio/summary", params={"account_id": acc_id}).json()
        assert sum_edited["available_cash"] == "132820.00"
        assert sum_edited["positions"][0]["avg_cost"] == "120.15"
        assert sum_edited["total_realized_pnl"] == "482.50"

        # 9. Full clearout SELL remaining 150 @ 120.15 (fee 0) -> clean 0 position (no dust)
        r_clear = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": acc_id,
                "trade_type": "SELL",
                "symbol": "600519.SH",
                "price": "120.15",
                "quantity": "150",
                "fee": "0",
                "trade_date": "2026-03-07",
            },
        )
        assert r_clear.status_code == 200
        sum_end = client.get("/api/v1/portfolio/summary", params={"account_id": acc_id}).json()
        assert sum_end["positions_count"] == 0
        assert sum_end["positions"] == []
        assert sum_end["position_ratio_pct"] == "0.00"

        # 10. System diagnostics export must NEVER contain private account names or notes
        diag_resp = client.post("/api/v1/system/logs/export", json={"format": "zip"})
        assert diag_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(diag_resp.content)) as zf:
            for name in zf.namelist():
                txt = zf.read(name).decode("utf-8", errors="ignore")
                assert "PrivLedgerCN" not in txt
                assert "ConfidentialVault075" not in txt


def test_cross_currency_valuation_allocations_and_exports(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    async def _seed_bars() -> None:
        engine = await market_api.get_storage()
        try:
            await engine.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        region="CN",
                        exchange="SSE",
                        currency="CNY",
                        industry="白酒饮料",
                        asset_type="stock",
                    ),
                    Security(
                        symbol="00700.HK",
                        name="腾讯控股",
                        market="CN_HK",
                        region="HK",
                        exchange="HKEX",
                        currency="HKD",
                        industry="互联网",
                        asset_type="stock",
                    ),
                    Security(
                        symbol="AAPL.US",
                        name="Apple Inc",
                        market="US",
                        region="US",
                        exchange="NASDAQ",
                        currency="USD",
                        industry="消费电子",
                        asset_type="stock",
                    ),
                ]
            )
            now = datetime.now(UTC)
            for sym, c_prev, c_last in (("600519.SH", 100.0, 110.0), ("00700.HK", 390.0, 400.0)):
                sym_bars: list[MarketBar] = []
                for delta_days, cl in ((2, c_prev), (1, c_last)):
                    dt = now - timedelta(days=delta_days)
                    sym_bars.append(
                        MarketBar(
                            symbol=sym,
                            timeframe=Timeframe.D1,
                            adj_type=AdjustType.NONE,
                            ts=dt,
                            open=cl,
                            high=cl * 1.01,
                            low=cl * 0.99,
                            close=cl,
                            volume=10000.0,
                            amount=cl * 10000.0,
                            source_id="test_portfolio",
                            data_origin=DataOrigin.REAL_PROVIDER,
                            source_interface="unit_test",
                            checksum="",
                            fetched_at=now,
                        )
                    )
                await engine.write_bars(sym_bars, overwrite_existing=True)
        finally:
            await engine.close()
            market_api._storage_engine = None

    asyncio.run(_seed_bars())

    fixed_snap = FxRatesSnapshot(
        base="USD",
        rates_per_usd={
            "USD": 1.0,
            "CNY": 7.20,
            "HKD": 7.80,
            "TWD": 32.0,
            "JPY": 150.0,
            "KRW": 1400.0,
        },
        rates_to_cny={
            "CNY": 1.0,
            "USD": 7.20,
            "HKD": round(7.20 / 7.80, 6),
            "TWD": 0.225,
            "JPY": 0.048,
            "KRW": round(7.20 / 1400.0, 6),
        },
        as_of="2026-12-06T08:00:00Z",
        source="unit_mock",
        is_fallback=False,
    )

    async def _mock_rates(self: FxRateService, **kwargs: object) -> FxRatesSnapshot:
        del kwargs
        return fixed_snap

    monkeypatch.setattr(FxRateService, "get_rates", _mock_rates)

    app = create_app()
    with TestClient(app) as client:
        # CN Account + Global USD Account
        a_cn = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "A股主仓", "base_currency": "CNY", "initial_cash": "50000.00"},
        ).json()["account_id"]
        a_us = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "海外账户", "base_currency": "USD", "initial_cash": "10000.00"},
        ).json()["account_id"]

        # Buy 100 x 600519.SH @ 100 CNY (cost = 10,000 CNY -> mv = 11,000 CNY, cash left 40,000 CNY)
        client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": a_cn,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "currency": "CNY",
                "price": "100.00",
                "quantity": "100",
                "fee": "0",
                "trade_date": "2026-12-04",
            },
        )
        # Buy 78 x 00700.HK @ 380 HKD (29,640 HKD = 3,800 USD -> mv 31,200 HKD = 28,800 CNY)
        client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": a_us,
                "trade_type": "BUY",
                "symbol": "00700.HK",
                "currency": "HKD",
                "price": "380.00",
                "quantity": "78",
                "fee": "0",
                "trade_date": "2026-12-04",
            },
        )
        # Buy 10 x AAPL.US @ 200 USD (cost = 2,000 USD -> mv_base = 14,400 CNY, cost_fallback!)
        # Remaining USD cash = 10,000 - 3,800 - 2,000 = 4,200 USD = 30,240 CNY
        client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": a_us,
                "trade_type": "BUY",
                "symbol": "AAPL.US",
                "currency": "USD",
                "price": "200.00",
                "quantity": "10",
                "fee": "0",
                "trade_date": "2026-12-04",
            },
        )

        # Verify consolidated CNY valuation
        # MV = 11,000 (CN) + 28,800 (HK) + 14,400 (US) = 54,200.00 CNY
        # Cash = 40,000 (CNY) + 30,240 (USD->CNY) = 70,240.00 CNY
        # Total Assets = 124,440.00 CNY
        # Consolidated totals: MV 54,200 + Cash 70,240 = Assets 124,440; PnL 1,720 CNY
        summary = client.get("/api/v1/portfolio/summary", params={"base_currency": "CNY"}).json()
        assert summary["scope"] == "consolidated"
        assert summary["base_currency"] == "CNY"
        assert Decimal(summary["total_market_value"]) == Decimal("54200.00")
        assert Decimal(summary["available_cash"]) == Decimal("70240.00")
        assert Decimal(summary["total_assets"]) == Decimal("124440.00")
        assert Decimal(summary["today_estimated_pnl"]) == Decimal("1720.00")
        assert summary["max_single_position"]["symbol"] == "00700.HK"

        by_sym = {p["symbol"]: p for p in summary["positions"]}
        assert by_sym["AAPL.US"]["price_source"] == "cost_fallback"
        assert by_sym["600519.SH"]["price_source"] == "market"

        regions = {s["key"] for s in summary["market_allocation"]}
        assert regions == {"CN", "HK", "US"}
        currencies = {s["key"] for s in summary["currency_allocation"]}
        assert {"CNY", "HKD", "USD"}.issubset(currencies)
        sectors = {s["key"] for s in summary["sector_allocation"]}
        assert {"白酒饮料", "互联网", "消费电子"}.issubset(sectors)

        # Verify CSV (with UTF-8 BOM) & JSON backup exports
        csv_resp = client.get("/api/v1/portfolio/export", params={"format": "csv"})
        assert csv_resp.status_code == 200
        assert csv_resp.text.startswith("\ufeff")
        assert "00700.HK" in csv_resp.text
        assert "AAPL.US" in csv_resp.text

        json_resp = client.get("/api/v1/portfolio/export", params={"format": "json"})
        assert json_resp.status_code == 200
        assert json_resp.json()["summary"]["total_assets"] == "124440.00"

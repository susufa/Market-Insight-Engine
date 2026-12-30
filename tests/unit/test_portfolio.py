"""
tests/unit/test_portfolio.py
Consolidated domain test suite merged from:
  - test_portfolio_concurrency_091.py
  - test_portfolio_decimal_engine_075.py
  - test_portfolio_nav_fifo_and_rebalance_097.py
  - test_portfolio_risk_and_health_brief_076.py
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.entities import AdjustType, DataOrigin, Market, MarketBar, Security, Timeframe
from core.exceptions import InvalidRequestError
from core.fx_service import FxRateService, FxRatesSnapshot
from core.log_stream import clear_registered_secrets
from portfolio.engine import PortfolioLedgerEngine
from portfolio.entities import PortfolioAccountCreateRequest, PortfolioTradeCreateRequest
from portfolio.nav import compute_xirr
from storage.composite_engine import CompositeStorageEngine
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
    _migrate_v9,
    _migrate_v10,
    _migrate_v11,
    _migrate_v12,
)

# ==========================================================================
# Merged from test_portfolio_concurrency_091.py
# ==========================================================================

def test_concurrent_sell_cannot_oversell_account_position(tmp_path: Path) -> None:
    async def _run() -> None:
        storage = CompositeStorageEngine(tmp_path / "data")
        await storage.initialise()
        try:
            engine_a = PortfolioLedgerEngine(storage)
            engine_b = PortfolioLedgerEngine(storage)

            acc = await engine_a.create_account(
                PortfolioAccountCreateRequest(
                    name="Concurrency Test",
                    base_currency="CNY",
                    initial_cash="100000.00",
                )
            )
            await engine_a.create_trade(
                PortfolioTradeCreateRequest(
                    account_id=acc.account_id,
                    trade_type="BUY",
                    symbol="600519.SH",
                    currency="CNY",
                    price="100.00",
                    quantity="100",
                    fee="0",
                    trade_date="2025-10-01",
                )
            )

            sell_req = PortfolioTradeCreateRequest(
                account_id=acc.account_id,
                trade_type="SELL",
                symbol="600519.SH",
                currency="CNY",
                price="110.00",
                quantity="60",
                fee="0",
                trade_date="2025-10-02",
            )
            # Launch via two distinct engine instances concurrently (mirrors FastAPI per-request DI)
            results = await asyncio.gather(
                engine_a.create_trade(sell_req),
                engine_b.create_trade(sell_req),
                return_exceptions=True,
            )

            successes = [r for r in results if not isinstance(r, BaseException)]
            failures = [r for r in results if isinstance(r, InvalidRequestError)]
            assert len(successes) == 1
            assert len(failures) == 1

            summary = await engine_a.get_summary(account_id=acc.account_id)
            assert len(summary.positions) == 1
            assert float(summary.positions[0].quantity) == 40.0
            # 100,000 - 10,000 (BUY 100@100) + 6,600 (SELL 60@110) = 96,600.00
            assert summary.available_cash == "96600.00"
        finally:
            await storage.close()

    asyncio.run(_run())


# ==========================================================================
# Merged from test_portfolio_decimal_engine_075.py
# ==========================================================================

def _portfolio_decimal_engine_075__isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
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
            assert LATEST_SCHEMA_VERSION == 19
            assert await mgr.get_schema_version() == 19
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
    _portfolio_decimal_engine_075__isolate_env(monkeypatch, tmp_path)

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
    _portfolio_decimal_engine_075__isolate_env(monkeypatch, tmp_path)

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


# ==========================================================================
# Merged from test_portfolio_nav_fifo_and_rebalance_097.py
# ==========================================================================

def _portfolio_nav_fifo_and_rebalance_097__isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


def _make_daily_bars(
    symbol: str, prices: list[tuple[str, float]], *, adj_type: AdjustType = AdjustType.QFQ
) -> list[MarketBar]:
    out: list[MarketBar] = []
    for ds, px in prices:
        dt = datetime.fromisoformat(f"{ds}T15:00:00+00:00")
        out.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=adj_type,
                ts=dt,
                open=px,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=100_000.0,
                amount=100_000.0 * px,
                source_id="test_097",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return out


@pytest.mark.asyncio
async def test_sqlite_v12_to_v13_migration_preserves_accounts(tmp_path: Path) -> None:
    db_path = tmp_path / "v12_upgrade.db"
    async with aiosqlite.connect(db_path) as conn:
        for fn in (
            _migrate_v1,
            _migrate_v2,
            _migrate_v3,
            _migrate_v4,
            _migrate_v5,
            _migrate_v6,
            _migrate_v7,
            _migrate_v8,
            _migrate_v9,
            _migrate_v10,
            _migrate_v11,
            _migrate_v12,
        ):
            await fn(conn)
        await conn.execute(
            """
            INSERT INTO portfolio_accounts (
                account_id, name, base_currency, initial_cash, available_cash,
                notes, created_at, updated_at
            ) VALUES (
                'acc_legacy', 'Legacy', 'CNY', '10000.00', '10000.00', '',
                '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            );
            """
        )
        await conn.execute("PRAGMA user_version = 12;")
        await conn.commit()

    meta = SQLiteMetadataManager(db_path)
    await meta.connect()
    try:
        version = await meta.get_schema_version()
        assert version == LATEST_SCHEMA_VERSION
        assert version == 19
        acc = await meta.get_portfolio_account("acc_legacy")
        assert acc is not None
        assert acc["cost_method"] == "weighted_avg"

        await meta.upsert_portfolio_nav_cache(
            cache_key="acc_legacy|fifo|NONE||",
            account_id="acc_legacy",
            cost_method="fifo",
            benchmark="NONE",
            write_epoch=7,
            payload={"twr_total_return_pct": 12.34},
        )
        hit = await meta.get_portfolio_nav_cache(
            cache_key="acc_legacy|fifo|NONE||",
            write_epoch=7,
        )
        assert hit is not None
        assert hit["twr_total_return_pct"] == 12.34
        miss = await meta.get_portfolio_nav_cache(
            cache_key="acc_legacy|fifo|NONE||",
            write_epoch=8,
        )
        assert miss is None
    finally:
        await meta.close()


def test_xirr_known_analytical_cases() -> None:
    # -1000 on 2025-01-01, +1100 on 2026-01-01 (365 days) => exactly +10.00%
    r = compute_xirr([(date(2025, 1, 1), -1000.0), (date(2026, 1, 1), 1100.0)])
    assert r is not None
    assert math.isclose(r, 10.0, rel_tol=1e-3)

    # Multi-deposit stream: same sign only -> None
    assert compute_xirr([(date(2025, 1, 1), -1000.0), (date(2025, 6, 1), -500.0)]) is None


@pytest.mark.asyncio
async def test_fifo_vs_weighted_avg_nav_cache_and_rebalance_api(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _portfolio_nav_fifo_and_rebalance_097__isolate_env(monkeypatch, tmp_path)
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
        as_of="2026-12-17T00:00:00Z",
        source="unit_mock",
        is_fallback=False,
    )

    async def _mock_rates(self: FxRateService, **kwargs: object) -> FxRatesSnapshot:
        del self, kwargs
        return fixed_snap

    monkeypatch.setattr(FxRateService, "get_rates", _mock_rates)

    storage = await market_api.get_storage()
    try:
        await storage.sqlite.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    market=Market.CN_A,
                    region="CN",
                    exchange="SSE",
                    asset_type="stock",
                    name="Kweichow Moutai",
                    industry="Consumer",
                    currency="CNY",
                ),
                Security(
                    symbol="000300.SH",
                    market=Market.CN_A,
                    region="CN",
                    exchange="SSE",
                    asset_type="index",
                    name="CSI 300",
                    industry="Index",
                    currency="CNY",
                ),
            ]
        )
        today = datetime.now(UTC).date()
        d1 = (today - timedelta(days=6)).isoformat()
        d2 = (today - timedelta(days=4)).isoformat()
        d3 = (today - timedelta(days=2)).isoformat()
        d4 = (today - timedelta(days=1)).isoformat()

        bars_600519_qfq = _make_daily_bars(
            "600519.SH",
            [(d1, 10.0), (d2, 20.0), (d3, 25.0), (d4, 30.0)],
            adj_type=AdjustType.QFQ,
        )
        bars_600519_raw = _make_daily_bars(
            "600519.SH",
            [(d1, 10.0), (d2, 20.0), (d3, 25.0), (d4, 30.0)],
            adj_type=AdjustType.NONE,
        )
        bars_bench = _make_daily_bars(
            "000300.SH",
            [(d1, 3000.0), (d2, 3060.0), (d3, 3090.0), (d4, 3150.0)],
            adj_type=AdjustType.NONE,
        )
        await storage.write_bars(bars_600519_qfq, overwrite_existing=True)
        await storage.write_bars(bars_600519_raw, overwrite_existing=True)
        await storage.write_bars(bars_bench, overwrite_existing=True)
    finally:
        await storage.close()
        market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        acc_resp = client.post(
            "/api/v1/portfolio/accounts",
            json={
                "name": "Alpha Test",
                "base_currency": "CNY",
                "initial_cash": "5000",
                "cost_method": "weighted_avg",
            },
        )
        assert acc_resp.status_code == 200
        account_id = acc_resp.json()["account_id"]

        # Buy 100 @ 10 (d1), Buy 100 @ 20 (d2), Sell 100 @ 25 (d3)
        for payload in (
            {
                "account_id": account_id,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "currency": "CNY",
                "price": "10",
                "quantity": "100",
                "fee": "0",
                "trade_date": d1,
            },
            {
                "account_id": account_id,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "currency": "CNY",
                "price": "20",
                "quantity": "100",
                "fee": "0",
                "trade_date": d2,
            },
            {
                "account_id": account_id,
                "trade_type": "SELL",
                "symbol": "600519.SH",
                "currency": "CNY",
                "price": "25",
                "quantity": "100",
                "fee": "0",
                "trade_date": d3,
            },
        ):
            r = client.post("/api/v1/portfolio/trades", json=payload)
            assert r.status_code == 200

        # Weighted Avg summary: avg_cost = 15, realized = (25 - 15) * 100 = 1000
        sum_w = client.get("/api/v1/portfolio/summary", params={"account_id": account_id})
        assert sum_w.status_code == 200
        assert sum_w.json()["accounts"][0]["cost_method"] == "weighted_avg"
        assert sum_w.json()["total_realized_pnl"] == "1000.00"
        assert Decimal(sum_w.json()["positions"][0]["avg_cost"]) == Decimal("15")

        # Switch cost method -> FIFO: realized = (25 - 10) * 100 = 1500, remaining avg_cost = 20
        patch_r = client.patch(
            f"/api/v1/portfolio/accounts/{account_id}/cost-method",
            json={"cost_method": "fifo"},
        )
        assert patch_r.status_code == 200
        assert patch_r.json()["cost_method"] == "fifo"

        sum_f = client.get("/api/v1/portfolio/summary", params={"account_id": account_id})
        assert sum_f.status_code == 200
        assert sum_f.json()["accounts"][0]["cost_method"] == "fifo"
        assert sum_f.json()["total_realized_pnl"] == "1500.00"
        assert Decimal(sum_f.json()["positions"][0]["avg_cost"]) == Decimal("20")

        # NAV endpoint: first call miss, second call hit
        nav1 = client.get(
            f"/api/v1/portfolio/accounts/{account_id}/nav",
            params={"benchmark": "000300.SH"},
        )
        assert nav1.status_code == 200
        d1 = nav1.json()
        assert d1["cost_method"] == "fifo"
        assert d1["cache_hit"] is False
        assert len(d1["series"]) == 4
        # Initial equity = 5000, final = 4500 cash + 100*30 = 7500 => +50%
        assert d1["current_equity_base"] == "7500.00"
        assert math.isclose(d1["twr_total_return_pct"], 50.0, abs_tol=0.1)
        assert d1["benchmark_total_return_pct"] is not None
        assert len(d1["sector_exposure"]) >= 1

        nav2 = client.get(
            f"/api/v1/portfolio/accounts/{account_id}/nav",
            params={"benchmark": "000300.SH"},
        )
        assert nav2.status_code == 200
        assert nav2.json()["cache_hit"] is True

        # Adding a CASH_IN invalidates cache AND leaves TWR invariant
        cash_in_r = client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": account_id,
                "trade_type": "CASH_IN",
                "currency": "CNY",
                "price": "2500",
                "quantity": "1",
                "fee": "0",
                "trade_date": d4,
            },
        )
        assert cash_in_r.status_code == 200
        nav3 = client.get(
            f"/api/v1/portfolio/accounts/{account_id}/nav",
            params={"benchmark": "000300.SH"},
        )
        assert nav3.status_code == 200
        assert nav3.json()["cache_hit"] is False
        # TWR should still be +50% even after +2500 cash deposit on Jan 7
        assert math.isclose(nav3.json()["twr_total_return_pct"], 50.0, abs_tol=0.1)

        # Rebalance preview with lot rounding (100 shares for .SH) + 2-period DCA split
        reb_r = client.post(
            f"/api/v1/portfolio/accounts/{account_id}/rebalance",
            json={
                "targets": [{"symbol": "600519.SH", "target_weight_pct": 60.0}],
                "cash_delta": "0",
                "fee_rate_bps": 3.0,
                "min_fee": 5.0,
                "enforce_lot_size": True,
                "dca_periods": 2,
            },
        )
        assert reb_r.status_code == 200
        reb = reb_r.json()
        assert reb["dca_periods"] == 2
        assert len(reb["orders"]) == 1
        order = reb["orders"][0]
        assert order["lot_size"] == 100
        # Equity 10000, 60% target = 6000 @ 30 => target 200 sh, currently 100 => BUY +100
        assert order["action"] == "BUY"
        assert float(order["suggested_qty"]) == 100.0
        assert float(order["dca_qty_per_period"]) == 50.0


# ==========================================================================
# Merged from test_portfolio_risk_and_health_brief_076.py
# ==========================================================================

def _portfolio_risk_and_health_brief_076__isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


def _seed_bars(
    symbol: str, *, close_start: float = 1400.0, close_step: float = 2.0, count: int = 120
) -> list[MarketBar]:
    now = datetime.now(UTC)
    bars: list[MarketBar] = []
    for i in range(count):
        ts = now - timedelta(days=count - i)
        px = round(close_start + i * close_step, 4)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=ts,
                open=px * 0.995,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=1_200_000.0 + i * 1000.0,
                amount=(1_200_000.0 + i * 1000.0) * px,
                source_id="akshare",
                data_origin=DataOrigin.REAL_PROVIDER,
                checksum=f"chk-{symbol}-{i}",
            )
        )
    return bars


def test_sqlite_v9_to_v10_lossless_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "v9_to_v10.db"

    async def _run() -> None:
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
                _migrate_v9,
            ):
                await mig(conn)
            await conn.execute(
                """
                INSERT INTO portfolio_accounts (
                    account_id, name, base_currency, initial_cash,
                    available_cash, notes, created_at, updated_at
                ) VALUES (
                    'acc_legacy', 'Legacy CNY', 'CNY', '50000.00',
                    '50000.00', '', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z'
                );
                """
            )
            await conn.execute("PRAGMA user_version = 9;")
            await conn.commit()

        mgr = SQLiteMetadataManager(db_path=db_path)
        await mgr.connect()
        try:
            assert LATEST_SCHEMA_VERSION == 19
            assert await mgr.get_schema_version() == 19
            acc = await mgr.get_portfolio_account("acc_legacy")
            assert acc is not None and acc["name"] == "Legacy CNY"

            async with mgr.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ) as cur:
                tables = {str(r[0]) for r in await cur.fetchall()}
            assert {"portfolio_risk_settings", "portfolio_price_alerts"}.issubset(tables)
        finally:
            await mgr.close()

    asyncio.run(_run())


def test_concentration_and_price_alert_soft_warnings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _portfolio_risk_and_health_brief_076__isolate_env(monkeypatch, tmp_path)

    async def _seed_market() -> None:
        storage = await market_api.get_storage()
        assert isinstance(storage, CompositeStorageEngine)
        try:
            await storage.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SSE",
                        industry="Food & Beverage",
                    ),
                    Security(
                        symbol="000858.SZ",
                        name="五粮液",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SZSE",
                        industry="Food & Beverage",
                    ),
                ]
            )
            await storage.write_bars(
                _seed_bars("600519.SH", close_start=1500.0, close_step=0.0),
                overwrite_existing=True,
            )
            await storage.write_bars(
                _seed_bars("000858.SZ", close_start=150.0, close_step=0.0),
                overwrite_existing=True,
            )
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed_market())

    app = create_app()
    with TestClient(app) as client:

        acc = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Main", "base_currency": "CNY", "initial_cash": "100000"},
        ).json()
        aid = acc["account_id"]

        # Buy 600519.SH = 36,000 (36% > 30%) + 000858.SZ = 22,500 -> Sector = 58.5% > 50%
        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "600519.SH",
                    "price": "1500",
                    "quantity": "24",
                    "fee": "0",
                    "trade_date": "2026-12-01",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "000858.SZ",
                    "price": "150",
                    "quantity": "150",
                    "fee": "0",
                    "trade_date": "2026-12-01",
                },
            ).status_code
            == 200
        )

        # Set TP on 600519.SH at 1450 (latest 1500 >= 1450 -> take_profit_reached)
        # Set SL on 000858.SZ at 160 (latest 150 <= 160 -> stop_loss_reached)
        tp_res = client.put(
            "/api/v1/portfolio/alerts/600519.SH",
            json={"account_id": aid, "take_profit_price": "1450", "stop_loss_price": "1200"},
        )
        assert tp_res.status_code == 200
        sl_res = client.put(
            "/api/v1/portfolio/alerts/000858.SZ",
            json={"account_id": aid, "stop_loss_price": "160"},
        )
        assert sl_res.status_code == 200

        summary = client.get(f"/api/v1/portfolio/summary?account_id={aid}").json()
        alert_types = {a["alert_type"] for a in summary["risk_alerts"]}
        assert "single_stock_concentration" in alert_types
        assert "sector_concentration" in alert_types
        assert "take_profit_reached" in alert_types
        assert "stop_loss_reached" in alert_types

        # Tighten/loosen risk thresholds via PUT /risk-config and confirm alerts clear
        upd = client.put(
            "/api/v1/portfolio/risk-config",
            json={"max_single_weight_pct": "60", "max_sector_weight_pct": "80"},
        )
        assert upd.status_code == 200
        assert upd.json()["max_single_weight_pct"] == "60.00"
        client.delete(f"/api/v1/portfolio/alerts/600519.SH?account_id={aid}")
        client.delete(f"/api/v1/portfolio/alerts/000858.SZ?account_id={aid}")

        summary_clean = client.get(f"/api/v1/portfolio/summary?account_id={aid}").json()
        assert summary_clean["risk_alerts"] == []


def test_portfolio_health_brief_aggregation_cache_triage_and_failover(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _portfolio_risk_and_health_brief_076__isolate_env(monkeypatch, tmp_path)

    async def _seed_3d_pillars() -> None:
        storage = await market_api.get_storage()
        try:
            await storage.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SSE",
                        industry="Food & Beverage",
                    )
                ]
            )
            await storage.write_bars(
                _seed_bars("600519.SH", close_start=1400.0, close_step=2.5),
                overwrite_existing=True,
            )
            raw_u = "https://www.cls.cn/detail/0761"
            await storage.sqlite.upsert_news_items(
                [
                    {
                        "news_id": "nw_076_moutai",
                        "url_hash": hashlib.sha256(raw_u.encode("utf-8")).hexdigest(),
                        "title": "贵州茅台发布年度分红预案与稳健经营公告",
                        "summary": "现金流充沛，分红比例稳中有升。",
                        "source_name": "财联社",
                        "source_tier": "tier1_wire",
                        "category": "finance",
                        "published_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "related_symbols": ["600519.SH"],
                        "raw_url": raw_u,
                        "provider_id": "cn_finance_wire",
                        "language": "zh-CN",
                    }
                ]
            )
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed_3d_pillars())

    app = create_app()
    with TestClient(app) as client:

        acc = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Alpha", "base_currency": "CNY", "initial_cash": "100000"},
        ).json()
        aid = acc["account_id"]
        client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": aid,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "price": "1560",
                "quantity": "30",
                "fee": "0",
                "trade_date": "2026-12-01",
            },
        )

        # 1. No LLM configured -> 422 llm_invalid_api
        unconf = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "language": "zh-CN"},
        )
        assert unconf.status_code == 422
        assert unconf.json().get("error_code") == "llm_invalid_api"

        # 2. Configure primary (OpenAI mock URL) + fallback (DeepSeek mock URL)
        put_cfg = client.put(
            "/api/v1/llm/config",
            json={
                "provider_preset": "openai",
                "base_url": "https://primary.mock.local/v1",
                "model_name": "gpt-primary",
                "api_key": "sk-primary-secret-076-test",
                "enabled": True,
                "fallback_enabled": True,
                "fallback_provider_preset": "deepseek",
                "fallback_base_url": "https://api.deepseek.com/v1",
                "fallback_model_name": "deepseek-chat",
                "fallback_api_key": "sk-fallback-secret-076-test",
                "primary_failover_timeout_seconds": 0.25,
            },
        )
        assert put_cfg.status_code == 200

        call_log: list[str] = []
        mode = {"hang_primary": False}

        async def _fake_post(
            self_client: httpx.AsyncClient, url: str, **kwargs: Any
        ) -> httpx.Response:
            del self_client
            body = json.loads(str(kwargs.get("content") or "{}"))
            model = str(body.get("model") or "")
            call_log.append(f"{url}|{model}")
            if "primary.mock.local" in url and mode["hang_primary"]:
                await asyncio.sleep(2.5)
            payload = {
                "headline": "当前 600519.SH 单股占比超过 30%，建议适度控制单标的集中度。",
                "health_level": "caution",
                "position_diagnosis": "整体半仓偏下，现金储备充足但单一标的比重偏高。",
                "holding_cards": [
                    {
                        "symbol": "600519.SH",
                        "takeaway": "量价预测温和偏多，结合分红公告可逢高跟踪止盈线。",
                        "risk_flags": ["concentration_watch"],
                    }
                ],
                "risk_highlights": ["单股 600519.SH 占比超 30%"],
            }
            return httpx.Response(
                status_code=200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
                    "usage": {"total_tokens": 321},
                },
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)
        monkeypatch.setattr(
            "core.provider_config.socket.getaddrinfo",
            lambda *_args, **_kw: [(2, 1, 6, "", ("93.184.216.34", 443))],
        )

        # First call invokes primary LLM
        res1 = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "language": "zh-CN"},
        )
        assert res1.status_code == 200
        d1 = res1.json()
        assert d1["cached"] is False
        assert d1["used_fallback"] is False
        assert d1["tokens_used"] == 321
        assert d1["health_level"] == "caution"
        assert "不构成任何证券买卖建议" in d1["compliance_disclaimer"]
        assert len(d1["holding_cards"]) == 1
        card = d1["holding_cards"][0]
        assert card["symbol"] == "600519.SH"
        assert card["forecast_direction"] in ("bullish", "neutral", "bearish")
        assert card["news_count_24h"] >= 1
        assert "贵州茅台" in str(card["top_news_title"])
        assert len(call_log) == 1

        # Second call hits local atomic cache cleanly (zero LLM invocation)
        res2 = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "language": "zh-CN"},
        )
        assert res2.status_code == 200
        d2 = res2.json()
        assert d2["cached"] is True
        assert d2["tokens_used"] == 0
        assert len(call_log) == 1

        # Third call with force=True & stalled primary -> hard cancel switches to fallback!
        mode["hang_primary"] = True
        res3 = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "force": True, "language": "zh-CN"},
        )
        assert res3.status_code == 200
        d3 = res3.json()
        assert d3["cached"] is False
        assert d3["used_fallback"] is True
        assert d3["model_provider"] == "deepseek"
        assert d3["model_name"] == "deepseek-chat"
        assert "sk-primary-secret" not in str(d3)
        assert "sk-fallback-secret" not in str(d3)

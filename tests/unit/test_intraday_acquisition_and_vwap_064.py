"""
tests/unit/test_intraday_acquisition_and_vwap_064.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Tests for 0.6.4 intraday adapters, normalization, session-reset VWAP, and API routes:
- `BarNormalizer` retains UTC `HH:MM:SS` timestamps on intraday bars.
- `YahooFinanceProvider`, `BaoStockProvider`, `AKShareProvider` intraday payloads & cooldowns.
- Polars vectorized `compute_session_vwap` resets strictly at each exchange-local trading day.
- `GET /api/v1/market/bars?timeframe=5m`, `GET /api/v1/analysis/indicators?timeframe=5m`,
  `POST /api/v1/market/intraday/fetch`, and HTTP 422 on bulk intraday acquisition.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import polars as pl
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from acquisition.base import RawProviderResponse, VolumeUnit
from acquisition.normalizer import BarNormalizer
from acquisition.providers.akshare_provider import (
    AKShareProvider,
    reset_eastmoney_cooldown,
    trigger_eastmoney_cooldown,
)
from acquisition.providers.baostock_provider import BaoStockProvider
from acquisition.providers.yahoo_provider import YahooFinanceProvider
from analysis.indicators.engine import IndicatorEngine, compute_session_vwap
from api.app import create_app
from config.settings import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine


def test_bar_normalizer_preserves_intraday_utc_minutes() -> None:
    df = pd.DataFrame(
        [
            {
                "ts": "2026-04-14 01:35:00+00:00",
                "open": 100.0,
                "high": 101.0,
                "low": 99.5,
                "close": 100.5,
                "volume": 2000.0,
                "amount": 201000.0,
            },
            {
                "ts": "2026-04-14 01:40:00+00:00",
                "open": 100.5,
                "high": 102.0,
                "low": 100.0,
                "close": 101.5,
                "volume": 3000.0,
                "amount": 304500.0,
            },
        ]
    )
    raw = RawProviderResponse(
        symbol="600519.SH",
        timeframe=Timeframe.M5,
        raw_df=df,
        raw_payload_text="",
        source_id="test_provider",
        source_interface="unit",
        volume_unit=VolumeUnit.SHARE,
        request_ts=datetime(2026, 4, 14, 0, 0, tzinfo=UTC),
        response_ts=datetime(2026, 4, 14, 0, 1, tzinfo=UTC),
        latency_ms=10.0,
        success=True,
    )
    bars, _ = BarNormalizer.normalize_and_validate(
        raw_response=raw,
        expected_symbol="600519.SH",
        start=datetime(2026, 4, 14, 0, 0, tzinfo=UTC),
        end=datetime(2026, 4, 14, 23, 59, tzinfo=UTC),
    )
    assert len(bars) == 2
    assert bars[0].ts == datetime(2026, 4, 14, 1, 35, 0, tzinfo=UTC)
    assert bars[1].ts == datetime(2026, 4, 14, 1, 40, 0, tzinfo=UTC)
    assert bars[0].timeframe is Timeframe.M5


def test_compute_session_vwap_resets_per_exchange_day() -> None:
    # Two Asia/Shanghai sessions: 01:30 UTC (09:30 CST) & next day 01:30 UTC (09:30 CST)
    bars = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.M5,
            adj_type=AdjustType.NONE,
            ts=datetime(2026, 4, 14, 1, 30, tzinfo=UTC),
            open=10.0,
            high=10.0,
            low=10.0,
            close=10.0,  # TP = 10
            volume=100.0,
            amount=1000.0,
            source_id="t",
        ),
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.M5,
            adj_type=AdjustType.NONE,
            ts=datetime(2026, 4, 14, 1, 35, tzinfo=UTC),
            open=20.0,
            high=20.0,
            low=20.0,
            close=20.0,  # TP = 20
            volume=300.0,
            amount=6000.0,
            source_id="t",
        ),
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.M5,
            adj_type=AdjustType.NONE,
            ts=datetime(2026, 4, 15, 1, 30, tzinfo=UTC),
            open=30.0,
            high=30.0,
            low=30.0,
            close=30.0,  # Next trading day -> VWAP must reset to 30.0
            volume=50.0,
            amount=1500.0,
            source_id="t",
        ),
    ]
    df = IndicatorEngine.bars_to_dataframe(bars)
    vwap = compute_session_vwap(df, exchange_tz="Asia/Shanghai").to_list()
    assert pytest.approx(vwap[0], rel=1e-6) == 10.0
    assert pytest.approx(vwap[1], rel=1e-6) == 17.5  # (10*100 + 20*300)/400
    assert pytest.approx(vwap[2], rel=1e-6) == 30.0  # Session reset!

    # Zero-volume bar falls back safely to Typical Price without ZeroDivision / NaN
    zero_vol_df = df.with_columns(pl.lit(0.0).alias("volume"))
    zero_vwap = compute_session_vwap(zero_vol_df, exchange_tz="Asia/Shanghai").to_list()
    assert len(zero_vwap) == 3
    assert all(isinstance(v, float) and v == v for v in zero_vwap)
    assert pytest.approx(zero_vwap, rel=1e-6) == [10.0, 20.0, 30.0]


def test_yahoo_baostock_and_akshare_intraday_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Yahoo intraday mock (UTC timestamp conversion & interval support)
    idx = pd.date_range("2026-04-14 09:30:00", periods=3, freq="5min", tz="America/New_York")
    yf_df = pd.DataFrame(
        {
            "Open": [200.0, 201.0, 202.0],
            "High": [201.0, 202.0, 203.0],
            "Low": [199.0, 200.0, 201.0],
            "Close": [200.5, 201.5, 202.5],
            "Volume": [1000, 1200, 1400],
        },
        index=idx,
    )
    yf_df.index.name = "Datetime"
    fake_ticker = MagicMock()
    fake_ticker.history.return_value = yf_df
    import yfinance as yf

    monkeypatch.setattr(yf, "Ticker", lambda *a, **kw: fake_ticker)
    yp = YahooFinanceProvider(max_retries=1)
    assert Timeframe.M5 in yp.supported_timeframes
    y_resp = asyncio.run(
        yp.fetch_raw_bars(
            "AAPL.US",
            Timeframe.M5,
            datetime(2026, 4, 14, 0, 0, tzinfo=UTC),
            datetime(2026, 4, 15, 0, 0, tzinfo=UTC),
        )
    )
    assert y_resp.success
    assert len(y_resp.raw_df) == 3
    assert y_resp.raw_df["date"].iloc[0] == "2026-04-14 13:30:00+00:00"

    # 2. AKShare intraday: Sina priority & EastMoney cooldown bypass verification
    reset_eastmoney_cooldown()
    trigger_eastmoney_cooldown(seconds=300.0, reason="simulated push2 block")
    sina_df = pd.DataFrame(
        [
            {
                "day": "2026-04-14 09:35:00",
                "open": "1500.0",
                "high": "1505.0",
                "low": "1498.0",
                "close": "1502.0",
                "volume": "2000",
            }
        ]
    )
    import akshare as ak

    def _fake_sina_min(**_kw: object) -> pd.DataFrame:
        return sina_df

    monkeypatch.setattr(ak, "stock_zh_a_hist_min_sina", _fake_sina_min)
    akp = AKShareProvider(max_retries=1)
    assert Timeframe.M1 in akp.supported_timeframes
    ak_resp = asyncio.run(
        akp.fetch_raw_bars(
            "600519.SH",
            Timeframe.M5,
            datetime(2026, 4, 14, 0, 0, tzinfo=UTC),
            datetime(2026, 4, 14, 23, 59, tzinfo=UTC),
        )
    )
    assert ak_resp.success
    assert ak_resp.source_interface == "ak._fake_sina_min"
    assert ak_resp.raw_df["ts"].iloc[0] == "2026-04-14 01:35:00+00:00"
    reset_eastmoney_cooldown()

    # 3. BaoStock intraday timeframe map
    bp = BaoStockProvider()
    assert Timeframe.M5 in bp.supported_timeframes
    assert Timeframe.M60 in bp.supported_timeframes


def test_intraday_api_bars_indicators_fetch_and_bulk_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    monkeypatch.setenv("MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY", "true")
    get_settings.cache_clear()
    market_module._storage_engine = None
    market_module.invalidate_bars_cache()

    async def _seed_intraday() -> None:
        eng = CompositeStorageEngine(data_root=tmp_path / "data")
        await eng.initialise()
        base_ts = (datetime.now(UTC) - timedelta(days=2)).replace(
            hour=13, minute=30, second=0, microsecond=0
        )
        bars = [
            MarketBar(
                symbol="AAPL.US",
                timeframe=Timeframe.M5,
                adj_type=AdjustType.NONE,
                ts=base_ts + timedelta(minutes=5 * i),
                open=200.0 + i,
                high=201.0 + i,
                low=199.5 + i,
                close=200.5 + i,
                volume=1000.0 * (i + 1),
                amount=(200.5 + i) * 1000.0 * (i + 1),
                source_id="yahoo",
                data_origin=DataOrigin.REAL_PROVIDER,
                source_interface="yf.history:5m",
            )
            for i in range(12)
        ]
        await eng.write_bars(bars)
        await eng.close()

    asyncio.run(_seed_intraday())

    app = create_app()
    try:
        with TestClient(app) as client:
            # 1. GET /bars?timeframe=5m reads IntradayHotStore & returns VWAP + exchange_tz
            bars_resp = client.get("/api/v1/market/bars?symbol=AAPL.US&timeframe=5m")
            assert bars_resp.status_code == 200
            bdata = bars_resp.json()
            assert bdata["count"] == 12
            assert bdata["has_intraday_data"] is True
            assert bdata["exchange_tz"] == "America/New_York"
            assert bdata["bars"][0]["vwap"] is not None

            # 2. GET /analysis/indicators?timeframe=5m includes `vwap`
            ind_resp = client.get(
                "/api/v1/analysis/indicators?symbol=AAPL.US&timeframe=5m&limit=50"
            )
            assert ind_resp.status_code == 200
            idata = ind_resp.json()
            assert idata["count"] == 12
            assert idata["rows"][-1]["vwap"] is not None

            # 3. Bulk acquisition for 5m MUST still fail with HTTP 422
            bulk_resp = client.post(
                "/api/v1/acquisition/preflight",
                json={"scope": "all", "timeframe": "5m", "date_mode": "smart_incremental"},
            )
            assert bulk_resp.status_code == 422

            # 4. On-demand POST /market/intraday/fetch works end-to-end with mocked Yahoo
            idx = pd.date_range(
                (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%d 09:30:00"),
                periods=4,
                freq="5min",
                tz="America/New_York",
            )
            mock_yf_df = pd.DataFrame(
                {
                    "Open": [210.0, 211.0, 212.0, 213.0],
                    "High": [211.0, 212.0, 213.0, 214.0],
                    "Low": [209.0, 210.0, 211.0, 212.0],
                    "Close": [210.5, 211.5, 212.5, 213.5],
                    "Volume": [500, 600, 700, 800],
                },
                index=idx,
            )
            mock_yf_df.index.name = "Datetime"
            fake_t = MagicMock()
            fake_t.history.return_value = mock_yf_df
            import yfinance as yf

            monkeypatch.setattr(yf, "Ticker", lambda *a, **kw: fake_t)
            fetch_resp = client.post(
                "/api/v1/market/intraday/fetch",
                json={"symbol": "MSFT.US", "timeframe": "5m", "days": 5, "force_refresh": True},
            )
            assert fetch_resp.status_code == 200
            fdata = fetch_resp.json()
            assert fdata["symbol"] == "MSFT.US"
            assert fdata["count"] == 4
            assert fdata["has_intraday_data"] is True
            assert fdata["bars"][0]["vwap"] is not None
    finally:
        market_module._storage_engine = None
        get_settings.cache_clear()

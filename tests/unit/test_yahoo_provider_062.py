"""
tests/unit/test_yahoo_provider_062.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for YahooFinanceProvider:
- Bidirectional lossless canonical <-> Yahoo ticker mapping (HK zero padding, BRK.B, indices)
- Split-adjusted QFQ (`auto_adjust=True`), DST exchange-local trade_date, proxy pass-through
- Exponential backoff retry behavior on transient / 429 rate-limit errors
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime
from unittest.mock import patch

import pandas as pd
import pytest

from acquisition.base import VolumeUnit
from acquisition.providers.yahoo_provider import (
    YahooFinanceProvider,
    from_yahoo_ticker,
    to_yahoo_ticker,
)
from core.entities import Market, Timeframe
from core.exceptions import DataSourceRateLimitError, DataSourceUnavailableError


def test_yahoo_bidirectional_symbol_mapping() -> None:
    # Hong Kong equities & indices
    assert to_yahoo_ticker("00700.HK") == "0700.HK"
    assert to_yahoo_ticker("09988.HK") == "9988.HK"
    assert to_yahoo_ticker("03690.HK") == "3690.HK"
    assert to_yahoo_ticker("01810.HK") == "1810.HK"
    assert to_yahoo_ticker("00005.HK") == "0005.HK"
    assert to_yahoo_ticker("12345.HK") == "12345.HK"
    assert to_yahoo_ticker("HSI.HK") == "^HSI"
    assert to_yahoo_ticker("HSTECH.HK") == "^HSTECH"

    assert from_yahoo_ticker("0700.HK") == "00700.HK"
    assert from_yahoo_ticker("9988.HK") == "09988.HK"
    assert from_yahoo_ticker("12345.HK") == "12345.HK"
    assert from_yahoo_ticker("^HSI") == "HSI.HK"
    assert from_yahoo_ticker("^HSTECH") == "HSTECH.HK"

    # US equities, ADRs, class shares & indices
    assert to_yahoo_ticker("AAPL.US") == "AAPL"
    assert to_yahoo_ticker("BABA.US") == "BABA"
    assert to_yahoo_ticker("BRK.B.US") == "BRK-B"
    assert to_yahoo_ticker("SPX.US") == "^GSPC"
    assert to_yahoo_ticker("NDX.US") == "^NDX"
    assert to_yahoo_ticker("DJI.US") == "^DJI"
    assert to_yahoo_ticker("N225.JP") == "^N225"

    assert from_yahoo_ticker("AAPL") == "AAPL.US"
    assert from_yahoo_ticker("BRK-B") == "BRK.B.US"
    assert from_yahoo_ticker("^GSPC") == "SPX.US"
    assert from_yahoo_ticker("^NDX") == "NDX.US"
    assert from_yahoo_ticker("^DJI") == "DJI.US"
    assert from_yahoo_ticker("^N225") == "N225.JP"

    # Mainland CN equities/indices
    assert to_yahoo_ticker("000001.SH") == "000001.SS"
    assert to_yahoo_ticker("399001.SZ") == "399001.SZ"
    assert from_yahoo_ticker("000001.SS") == "000001.SH"


@pytest.mark.asyncio
async def test_yahoo_fetch_raw_bars_qfq_proxy_and_dst_trade_date() -> None:
    provider = YahooFinanceProvider(
        requests_per_second=50.0,
        min_request_interval_seconds=0.0,
        max_retries=2,
        proxy_url="http://127.0.0.1:7890",
    )
    assert Market.US in provider.supported_markets
    assert Market.CN_HK in provider.supported_markets
    assert provider.resolve_proxy_url() == "http://127.0.0.1:7890"

    recorded: dict[str, object] = {}

    class FakeTicker:
        def __init__(self, ticker: str) -> None:
            recorded["ticker"] = ticker

        def history(self, **kwargs: object) -> pd.DataFrame:
            recorded["history_kwargs"] = kwargs
            # US EDT midnight/evening timestamps verify America/New_York trade_date accuracy
            idx = pd.to_datetime(["2026-07-14T04:00:00Z", "2026-07-15T04:00:00Z"])
            return pd.DataFrame(
                {
                    "Open": [210.0, 214.0],
                    "High": [215.0, 218.0],
                    "Low": [209.0, 213.0],
                    "Close": [214.5, 217.2],
                    "Volume": [1_500_000.0, 1_800_000.0],
                },
                index=idx,
            )

    def _set_config(**kwargs: object) -> None:
        recorded["set_config"] = kwargs

    fake_yf = types.SimpleNamespace(Ticker=FakeTicker, set_config=_set_config)

    with patch.dict(sys.modules, {"yfinance": fake_yf}):
        resp = await provider.fetch_raw_bars(
            "AAPL.US",
            Timeframe.D1,
            datetime(2026, 7, 1, tzinfo=UTC),
            datetime(2026, 7, 20, tzinfo=UTC),
            auto_adjust=True,
        )

    assert resp.success is True
    assert resp.volume_unit == VolumeUnit.SHARE
    assert recorded["ticker"] == "AAPL"
    assert recorded["set_config"] == {"proxy": "http://127.0.0.1:7890"}
    assert recorded["history_kwargs"]["auto_adjust"] is True  # type: ignore[index]
    assert list(resp.raw_df["date"]) == ["2026-07-14", "2026-07-15"]
    assert float(resp.raw_df["close"].iloc[-1]) == pytest.approx(217.2)
    assert resp.metadata["currency"] == "USD"
    assert resp.metadata["exchange_tz"] == "America/New_York"
    assert resp.metadata["last_trade_date"] == "2026-07-15"


@pytest.mark.asyncio
async def test_yahoo_rate_limit_retries_and_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep_calls: list[float] = []

    async def _fake_sleep(secs: float) -> None:
        sleep_calls.append(secs)

    monkeypatch.setattr("acquisition.providers.yahoo_provider.asyncio.sleep", _fake_sleep)

    provider = YahooFinanceProvider(
        requests_per_second=100.0,
        min_request_interval_seconds=0.0,
        max_retries=3,
    )
    attempts = {"n": 0}

    class RateLimitedTicker:
        def __init__(self, ticker: str) -> None:
            _ = ticker

        def history(self, **kwargs: object) -> pd.DataFrame:
            attempts["n"] += 1
            raise RuntimeError("HTTP 429 Too Many Requests from upstream")

    fake_yf = types.SimpleNamespace(Ticker=RateLimitedTicker)
    with patch.dict(sys.modules, {"yfinance": fake_yf}), pytest.raises(DataSourceRateLimitError):
        await provider.fetch_raw_bars(
            "00700.HK",
            Timeframe.D1,
            datetime(2026, 7, 1, tzinfo=UTC),
            datetime(2026, 7, 10, tzinfo=UTC),
        )
    assert attempts["n"] == 3
    backoff_sleeps = [s for s in sleep_calls if s > 0.1]
    assert len(backoff_sleeps) == 2
    assert backoff_sleeps[1] > backoff_sleeps[0]

    # Empty response provides actionable non-empty error_message
    class EmptyTicker:
        def __init__(self, ticker: str) -> None:
            _ = ticker

        def history(self, **kwargs: object) -> pd.DataFrame:
            return pd.DataFrame()

    empty_yf = types.SimpleNamespace(Ticker=EmptyTicker)
    with patch.dict(sys.modules, {"yfinance": empty_yf}):
        empty_resp = await provider.fetch_raw_bars(
            "00700.HK",
            Timeframe.D1,
            datetime(2026, 7, 1, tzinfo=UTC),
            datetime(2026, 7, 10, tzinfo=UTC),
        )
    assert empty_resp.success is False
    assert "0700.HK" in empty_resp.error_message
    assert isinstance(DataSourceUnavailableError("yahoo", empty_resp.error_message), Exception)

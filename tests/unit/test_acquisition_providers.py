"""
tests/unit/test_acquisition_providers.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for AKShareProvider and MockProvider contracts and behavior.
"""

import sys
from datetime import UTC, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from acquisition.base import VolumeUnit
from acquisition.providers.akshare_provider import AKShareProvider, normalize_symbol_parts
from acquisition.providers.mock_provider import MockProvider
from core.entities import Timeframe


def test_normalize_symbol_parts():
    """Verify code and exchange extraction across symbols."""
    assert normalize_symbol_parts("600519.SH") == ("600519", "SH")
    assert normalize_symbol_parts("000001.SZ") == ("000001", "SZ")
    assert normalize_symbol_parts("000001.sz") == ("000001", "SZ")
    assert normalize_symbol_parts("00700.HK") == ("00700", "HK")
    # Inferred
    assert normalize_symbol_parts("600519") == ("600519", "SH")
    assert normalize_symbol_parts("600000") == ("600000", "SH")
    assert normalize_symbol_parts("000858") == ("000858", "SZ")
    assert normalize_symbol_parts("000002") == ("000002", "SZ")
    assert normalize_symbol_parts("300750") == ("300750", "SZ")
    assert normalize_symbol_parts("832000") == ("832000", "BJ")
    assert normalize_symbol_parts("00700") == ("00700", "HK")


@pytest.mark.asyncio
async def test_mock_provider_fetch_raw_bars():
    """Verify MockProvider generates synthetic raw responses without normalizing volume."""
    provider = MockProvider(volume_unit=VolumeUnit.SHARE)
    start = datetime(2023, 1, 1, tzinfo=UTC)
    end = datetime(2023, 1, 15, tzinfo=UTC)

    raw_resp = await provider.fetch_raw_bars("600519.SH", Timeframe.D1, start, end)

    assert raw_resp.success is True
    assert raw_resp.volume_unit == VolumeUnit.SHARE
    assert not raw_resp.raw_df.empty
    assert "volume" in raw_resp.raw_df.columns
    assert raw_resp.source_id == "mock"


@pytest.mark.asyncio
async def test_akshare_provider_raw_fetch_sina_declaration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify AKShareProvider sets volume_unit=VolumeUnit.SHARE when querying Sina."""
    provider = AKShareProvider()
    mock_df = pd.DataFrame(
        [
            {
                "date": "2023-01-03",
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "volume": 2500000.0,
                "amount": 252500000.0,
            }
        ]
    )

    def _fail_em(**_kwargs: object) -> pd.DataFrame:
        raise Exception("EM connection timeout")

    fake_ak = SimpleNamespace(
        stock_zh_a_hist_em=_fail_em,
        stock_zh_a_hist_sina=lambda **_kwargs: mock_df,
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)

    raw_resp = await provider.fetch_raw_bars(
        "600519.SH",
        Timeframe.D1,
        datetime(2023, 1, 1, tzinfo=UTC),
        datetime(2023, 1, 10, tzinfo=UTC),
    )

    assert raw_resp.success is True
    assert raw_resp.volume_unit == VolumeUnit.SHARE
    assert raw_resp.source_interface == "akshare:stock_zh_a_daily"
    assert len(raw_resp.raw_df) == 1
    # Provider does NOT normalize volume
    assert raw_resp.raw_df.iloc[0]["volume"] == 2500000.0


@pytest.mark.asyncio
async def test_akshare_provider_raw_fetch_eastmoney_declaration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify AKShareProvider sets volume_unit=VolumeUnit.LOT when querying EastMoney."""
    provider = AKShareProvider()
    mock_df = pd.DataFrame(
        [
            {
                "日期": "2023-01-03",
                "开盘": 100.0,
                "最高": 102.0,
                "最低": 99.0,
                "收盘": 101.0,
                "成交量": 25000.0,  # 25,000 hands
                "成交额": 252500000.0,
            }
        ]
    )

    fake_ak = SimpleNamespace(stock_zh_a_hist_em=lambda **_kwargs: mock_df)
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)

    raw_resp = await provider.fetch_raw_bars(
        "600519.SH",
        Timeframe.D1,
        datetime(2023, 1, 1, tzinfo=UTC),
        datetime(2023, 1, 10, tzinfo=UTC),
    )

    assert raw_resp.success is True
    assert raw_resp.volume_unit == VolumeUnit.LOT
    assert raw_resp.source_interface == "akshare:stock_zh_a_hist"
    assert len(raw_resp.raw_df) == 1
    # Provider does NOT normalize volume
    assert raw_resp.raw_df.iloc[0]["成交量"] == 25000.0

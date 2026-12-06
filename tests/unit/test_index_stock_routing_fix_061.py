"""
tests/unit/test_index_stock_routing_fix_061.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression tests for the 000001.SH (SSE Composite Index) vs 000001.SZ (Ping An Bank)
symbol collision fix across AKShareProvider, BaoStockProvider, ParquetStorageManager,
and AcquisitionService plausibility guardrails.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from acquisition.base import RawProviderResponse, VolumeUnit
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.baostock_provider import to_baostock_code
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.service import infer_market_from_symbol as service_infer_market
from core.entities import Market, Timeframe
from core.exceptions import DataQualityError
from core.market_profile import check_index_price_plausibility, is_index_symbol
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import infer_market_from_symbol as parquet_infer_market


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

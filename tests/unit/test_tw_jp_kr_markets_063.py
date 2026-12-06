from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.providers.yahoo_provider import (
    YahooFinanceProvider,
    from_yahoo_ticker,
    to_yahoo_ticker,
)
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService, infer_market_from_symbol
from core.entities import Market, Timeframe
from core.market_profile import (
    check_index_price_plausibility,
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    is_index_symbol,
)
from storage.composite_engine import CompositeStorageEngine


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

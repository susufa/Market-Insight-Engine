"""
tests/unit/test_antispof_and_task_status_062.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression tests for 0.6.2 Bugfix 1 & Bugfix 2:
- EastMoney push2 disconnect trips process-wide cooldown & fails over to Sina `stock_zh_index_daily`
- HK equities prefer Sina `stock_hk_daily`; ADRs/US/HK never route to BaoStock
- Dirty stored index bars (000001.SH = 12.02) override incremental skip and overwrite clean
- Task status completed==0 & failed>0 (even with skipped>0) MUST resolve to `FAILED` (not PARTIAL)
- Task-level `error_message` aggregates real failure reasons without falling back to empty/Unknown
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.providers.akshare_provider import (
    AKShareProvider,
    is_eastmoney_in_cooldown,
    reset_eastmoney_cooldown,
)
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from core.entities import DataOrigin, Market, MarketBar, Timeframe
from core.exceptions import DataSourceUnavailableError
from storage.composite_engine import CompositeStorageEngine


@pytest.mark.asyncio
async def test_eastmoney_push2_cooldown_trips_and_routes_to_sina_heterogeneous() -> None:
    reset_eastmoney_cooldown()
    provider = AKShareProvider(requests_per_second=100.0, min_request_interval_seconds=0.0)
    calls: list[str] = []

    sina_sh_df = pd.DataFrame(
        {
            "date": ["2026-03-03", "2026-03-04"],
            "open": [3310.0, 3325.0],
            "high": [3340.0, 3360.0],
            "low": [3300.0, 3315.0],
            "close": [3330.5, 3352.2],
            "volume": [1000000.0, 1100000.0],
            "amount": [5000000000.0, 5200000000.0],
        }
    )
    sina_sz_df = pd.DataFrame(
        {
            "date": ["2026-03-03", "2026-03-04"],
            "open": [10550.0, 10600.0],
            "high": [10650.0, 10720.0],
            "low": [10500.0, 10580.0],
            "close": [10610.0, 10680.5],
            "volume": [1500000.0, 1600000.0],
            "amount": [6000000000.0, 6200000000.0],
        }
    )

    def _broken_index_zh_a_hist(**kwargs: object) -> pd.DataFrame:
        calls.append(f"em_idx:{kwargs.get('symbol')}")
        raise ConnectionError("('Connection aborted.', RemoteDisconnected('Remote end closed'))")

    def _forbidden_em_fallback(**kwargs: object) -> pd.DataFrame:
        raise AssertionError("Must NOT fail over to same-origin stock_zh_index_daily_em!")

    def _sina_idx_daily(**kwargs: object) -> pd.DataFrame:
        sym = str(kwargs.get("symbol"))
        calls.append(f"sina_idx:{sym}")
        return sina_sh_df if sym.startswith("sh") else sina_sz_df

    fake_ak = types.SimpleNamespace(
        index_zh_a_hist=_broken_index_zh_a_hist,
        stock_zh_index_daily_em=_forbidden_em_fallback,
        stock_zh_index_daily=_sina_idx_daily,
    )

    try:
        with patch.dict(sys.modules, {"akshare": fake_ak}):
            resp1 = await provider.fetch_raw_bars(
                "000001.SH",
                Timeframe.D1,
                datetime(2026, 3, 1, tzinfo=UTC),
                datetime(2026, 3, 10, tzinfo=UTC),
            )
            active, rem, reason = is_eastmoney_in_cooldown()
            assert active is True and rem > 0 and "RemoteDisconnected" in reason
            assert resp1.success is True
            assert resp1.source_interface == "akshare:stock_zh_index_daily"

            # Next EastMoney index call MUST skip index_zh_a_hist immediately while in cooldown
            resp2 = await provider.fetch_raw_bars(
                "399001.SZ",
                Timeframe.D1,
                datetime(2026, 3, 1, tzinfo=UTC),
                datetime(2026, 3, 10, tzinfo=UTC),
            )
            assert resp2.success is True
            assert float(resp2.raw_df["close"].iloc[-1]) == pytest.approx(10680.5)
            assert calls == ["em_idx:000001", "sina_idx:sh000001", "sina_idx:sz399001"]
    finally:
        reset_eastmoney_cooldown()


@pytest.mark.asyncio
async def test_akshare_hk_prefers_sina_and_never_drops_error_chain(tmp_path: Path) -> None:
    reset_eastmoney_cooldown()
    provider = AKShareProvider(requests_per_second=100.0, min_request_interval_seconds=0.0)
    calls: list[str] = []

    sina_hk_df = pd.DataFrame(
        {
            "date": ["2026-03-04"],
            "open": [485.0],
            "high": [495.0],
            "low": [480.0],
            "close": [492.4],
            "volume": [1000000.0],
            "amount": [492400000.0],
        }
    )

    def _sina_hk_daily(**kwargs: object) -> pd.DataFrame:
        calls.append(f"sina_hk:{kwargs.get('symbol')}")
        return sina_hk_df

    def _em_hk_hist(**kwargs: object) -> pd.DataFrame:
        calls.append(f"em_hk:{kwargs.get('symbol')}")
        return pd.DataFrame()

    fake_ak = types.SimpleNamespace(stock_hk_daily=_sina_hk_daily, stock_hk_hist=_em_hk_hist)
    with patch.dict(sys.modules, {"akshare": fake_ak}):
        resp = await provider.fetch_raw_bars(
            "00700.HK",
            Timeframe.D1,
            datetime(2026, 3, 1, tzinfo=UTC),
            datetime(2026, 3, 10, tzinfo=UTC),
        )
    assert resp.success is True
    assert resp.source_interface == "akshare:stock_hk_daily"
    assert calls == ["sina_hk:00700"]

    # Service error aggregation preserves every provider error cleanly
    engine = CompositeStorageEngine(data_root=tmp_path / "d", meta_db_path=tmp_path / "m.db")
    await engine.initialise()
    try:
        class _FailProvider(BaseProvider):
            def __init__(self, pid: str, msg: str, markets: list[Market]) -> None:
                self._pid = pid
                self._msg = msg
                self._mkts = markets

            @property
            def provider_id(self) -> str:
                return self._pid

            @property
            def supported_markets(self) -> list[Market]:
                return self._mkts

            @property
            def supported_timeframes(self) -> list[Timeframe]:
                return [Timeframe.D1]

            async def fetch_security_list(self, market: Market) -> list:
                return []

            async def fetch_raw_bars(
                self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
            ) -> RawProviderResponse:
                raise DataSourceUnavailableError(self._pid, self._msg)

            async def check_health(self) -> bool:
                return False

        reg = ProviderRegistry(environment="development", allow_mock=True)
        # Ensure BaoStock is NOT called for US ADR (`BABA.US`)
        reg.register(
            _FailProvider("baostock", "never called for US", [Market.CN_A, Market.US])
        )
        reg.register(_FailProvider("yahoo", "Yahoo 429 rate limited", [Market.US]))
        reg.register(_FailProvider("akshare", "Sina stock_us_daily TLS reset", [Market.US]))

        svc = AcquisitionService(registry=reg, storage=engine)
        with pytest.raises(DataSourceUnavailableError) as exc_info:
            await svc.acquire_bars(
                "BABA.US",
                Timeframe.D1,
                datetime(2026, 3, 1, tzinfo=UTC),
                datetime(2026, 3, 10, tzinfo=UTC),
            )
        detail = str(exc_info.value)
        assert "Yahoo 429 rate limited" in detail
        assert "Sina stock_us_daily TLS reset" in detail
        assert "never called for US" not in detail
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_dirty_index_overrides_skip_and_zero_completed_with_skip_is_failed(
    tmp_path: Path,
) -> None:
    engine = CompositeStorageEngine(data_root=tmp_path / "data", meta_db_path=tmp_path / "meta.db")
    await engine.initialise()
    try:
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        # Seed poisoned 000001.SH (<500) + valid 399001.SZ covered up to today
        poisoned_bar = MarketBar(
            symbol="000001.SH",
            timeframe=Timeframe.D1,
            ts=today,
            open=11.95,
            high=12.10,
            low=11.90,
            close=12.02,
            volume=500000.0,
            amount=600000000.0,
            source_id="stale_bug",
            data_origin=DataOrigin.REAL_PROVIDER,
        )
        valid_sz_bar = MarketBar(
            symbol="399001.SZ",
            timeframe=Timeframe.D1,
            ts=today,
            open=10600.0,
            high=10700.0,
            low=10550.0,
            close=10680.5,
            volume=1000000.0,
            amount=5000000000.0,
            source_id="seed_ok",
            data_origin=DataOrigin.REAL_PROVIDER,
        )
        await engine.write_bars([poisoned_bar], deferred=False)
        await engine.write_bars([valid_sz_bar], deferred=False)

        mode = {"fail_sh": True}
        seen_fetches: list[str] = []

        class _SwitchableProvider(BaseProvider):
            @property
            def provider_id(self) -> str:
                return "akshare"

            @property
            def supported_markets(self) -> list[Market]:
                return [Market.INDEX]

            @property
            def supported_timeframes(self) -> list[Timeframe]:
                return [Timeframe.D1]

            async def fetch_security_list(self, market: Market) -> list:
                return []

            async def check_health(self) -> bool:
                return True

            async def fetch_raw_bars(
                self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
            ) -> RawProviderResponse:
                seen_fetches.append(symbol)
                if mode["fail_sh"] and symbol == "000001.SH":
                    raise DataSourceUnavailableError("akshare", "Sina TLS handshake timeout")
                now = datetime.now(UTC)
                df = pd.DataFrame(
                    [
                        {
                            "date": today.strftime("%Y-%m-%d"),
                            "open": 3320.0,
                            "high": 3360.0,
                            "low": 3310.0,
                            "close": 3352.2,
                            "volume": 1200000.0,
                            "amount": 4022640000.0,
                        }
                    ]
                )
                return RawProviderResponse(
                    symbol=symbol,
                    timeframe=timeframe,
                    raw_df=df,
                    raw_payload_text="",
                    source_id="akshare",
                    source_interface="akshare:stock_zh_index_daily",
                    volume_unit=VolumeUnit.SHARE,
                    request_ts=now,
                    response_ts=now,
                    latency_ms=10.0,
                    success=True,
                )

        reg = ProviderRegistry(environment="development", allow_mock=True)
        reg.register(_SwitchableProvider())
        svc = AcquisitionService(registry=reg, storage=engine)
        mgr = AcquisitionTaskManager(service=svc, storage=engine, concurrency=1)

        # Case 1: 000001.SH MUST NOT skip despite coverage up to today;
        # completed=0, failed=1, skipped=1 -> MUST be FAILED (NOT PARTIAL_SUCCESS).
        task1 = await mgr.create_task(
            symbols=["000001.SH", "399001.SZ"],
            timeframe=Timeframe.D1,
            start_date=today - timedelta(days=30),
            end_date=today,
            params={"date_mode": "smart_incremental", "scope": "symbols"},
        )
        res1 = await mgr.execute_task_synchronous(task1)
        assert "000001.SH" in seen_fetches
        assert "399001.SZ" not in seen_fetches
        assert res1["skipped_count"] == 1
        assert res1["completed_count"] == 0
        assert res1["failed_count"] == 1
        assert res1["status"] == "FAILED"
        assert "Sina TLS handshake timeout" in str(res1["error_message"])
        assert "Unknown error" not in str(res1["error_message"])

        # Case 2: Retry succeeds -> overwrites poisoned 12.02 with clean 3352.2
        mode["fail_sh"] = False
        retried = await mgr.retry_failed_task(task1, background=False)
        assert retried == ["000001.SH"]
        final_status = await mgr.get_task_status(task1)
        assert final_status is not None and final_status["status"] == "SUCCESS"

        fixed_df = await engine.read_bars(
            "000001.SH",
            Timeframe.D1,
            today - timedelta(days=5),
            today + timedelta(days=1),
        )
        assert float(fixed_df.tail(1)["close"][0]) == pytest.approx(3352.2)
    finally:
        await engine.close()

"""
tests/unit/test_acquisition.py
Consolidated domain test suite merged from:
  - test_acquisition_042.py
  - test_acquisition_pools_056.py
  - test_antispof_and_task_status_062.py
  - test_intraday_acquisition_and_vwap_064.py
  - test_intraday_contract_057.py
  - test_yahoo_provider_062.py
  - test_task_state_machine_and_vectorized_normalizer_093.py
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import time
import types
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import polars as pl
import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
import api.v1.system as system_module
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.normalizer import BarNormalizer
from acquisition.providers.akshare_provider import (
    AKShareProvider,
    is_eastmoney_in_cooldown,
    reset_eastmoney_cooldown,
    trigger_eastmoney_cooldown,
)
from acquisition.providers.baostock_provider import BaoStockProvider, to_baostock_code
from acquisition.providers.yahoo_provider import (
    YahooFinanceProvider,
    from_yahoo_ticker,
    to_yahoo_ticker,
)
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from analysis.indicators.engine import IndicatorEngine, compute_session_vwap
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import (
    INTRADAY_TIMEFRAMES,
    AdjustType,
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
    classify_listing_region,
)
from core.exceptions import DataQualityError, DataSourceRateLimitError, DataSourceUnavailableError
from storage.composite_engine import CompositeStorageEngine

# ==========================================================================
# Merged from test_acquisition_042.py
# ==========================================================================

_TOKEN_042 = "test_token_042_acquisition_governance_123456"


class _FakeSnapshotAndFailoverProvider(BaseProvider):
    """Test double supporting fast-lane snapshots and controlled per-symbol failures."""

    def __init__(
        self,
        pid: str = "akshare",
        *,
        snapshot_symbols: set[str] | None = None,
        fail_symbols: set[str] | None = None,
        supports_snapshot: bool = False,
    ) -> None:
        self._pid = pid
        self._snapshot_symbols = snapshot_symbols or set()
        self._fail_symbols = fail_symbols or set()
        self._supports_snapshot = supports_snapshot
        self.calls: list[tuple[str, str, str]] = []

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A, Market.CN_HK, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    @property
    def supports_market_snapshot(self) -> bool:
        return self._supports_snapshot

    async def check_health(self) -> bool:
        return True

    async def fetch_security_list(self, market: Market) -> list[Security]:
        return []

    async def fetch_market_daily_snapshot(
        self, market: Market, trade_date: datetime
    ) -> list[RawProviderResponse]:
        if not self._supports_snapshot or market != Market.CN_A:
            return []
        d_str = trade_date.strftime("%Y-%m-%d")
        now = datetime.now(UTC)
        out: list[RawProviderResponse] = []
        for sym in sorted(self._snapshot_symbols):
            df = pd.DataFrame(
                [
                    {
                        "date": d_str,
                        "open": 100.0,
                        "high": 102.0,
                        "low": 99.0,
                        "close": 101.0,
                        "volume": 1000.0,
                        "amount": 10100000.0,
                    }
                ]
            )
            out.append(
                RawProviderResponse(
                    symbol=sym,
                    timeframe=Timeframe.D1,
                    raw_df=df,
                    raw_payload_text="",
                    source_id=self._pid,
                    source_interface=f"{self._pid}:snapshot",
                    volume_unit=VolumeUnit.LOT,
                    request_ts=now,
                    response_ts=now,
                    latency_ms=5.0,
                    success=True,
                )
            )
        return out

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        clean = symbol.upper().strip()
        self.calls.append((clean, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")))
        if clean in self._fail_symbols:
            raise DataSourceUnavailableError(self._pid, f"Simulated failure for {clean}")
        d_str = end.strftime("%Y-%m-%d")
        df = pd.DataFrame(
            [
                {
                    "date": d_str,
                    "open": 50.0,
                    "high": 52.0,
                    "low": 49.0,
                    "close": 51.0,
                    "volume": 20000.0,
                    "amount": 1020000.0,
                }
            ]
        )
        now = datetime.now(UTC)
        return RawProviderResponse(
            symbol=clean,
            timeframe=timeframe,
            raw_df=df,
            raw_payload_text=df.to_json(orient="split"),
            source_id=self._pid,
            source_interface=f"{self._pid}:hist",
            volume_unit=VolumeUnit.SHARE,
            request_ts=now,
            response_ts=now,
            latency_ms=8.0,
            success=True,
        )


def test_security_entity_auto_enriches_pinyin_english_industry() -> None:
    sec = Security(
        symbol="600519.SH",
        name="贵州茅台",
        market=Market.CN_A,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        currency="CNY",
    )
    assert sec.en_name == "Kweichow Moutai"
    assert sec.pinyin_initials == "gzmt"
    assert sec.industry == "白酒"

    custom = Security(
        symbol="600900.SH",
        name="长江电力",
        market=Market.CN_A,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        currency="CNY",
    )
    assert custom.pinyin_initials == "cjdl"


def test_baostock_code_conversion_and_registry_priority() -> None:
    assert to_baostock_code("600519.SH") == "sh.600519"
    assert to_baostock_code("000858.SZ") == "sz.000858"
    assert to_baostock_code("430047.BJ") == "bj.430047"

    registry = ProviderRegistry(environment="development", allow_mock=True)
    p_ak = _FakeSnapshotAndFailoverProvider("akshare")
    p_bs = _FakeSnapshotAndFailoverProvider("baostock")
    registry.register(p_ak)
    registry.register(p_bs)

    fast = registry.order_providers_for_market(Market.CN_A, ["akshare", "baostock"])
    slow = registry.order_providers_for_market(Market.CN_A, ["baostock", "akshare"])
    assert [p.provider_id for p in fast] == ["akshare", "baostock"]
    assert [p.provider_id for p in slow] == ["baostock", "akshare"]

    bs = BaoStockProvider()
    assert bs.provider_id == "baostock"
    assert Market.CN_A in bs.supported_markets


@pytest.mark.asyncio
async def test_checkpoint_skip_resume_and_retry_failed_workflow(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        today = datetime.now(UTC).date()
        # Seed existing coverage for 600519.SH up to today so smart_incremental skips it
        bar = MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            ts=datetime.combine(today, datetime.min.time(), tzinfo=UTC),
            open=1500.0,
            high=1510.0,
            low=1490.0,
            close=1505.0,
            volume=100000.0,
            amount=150500000.0,
            source_id="test_seed",
            data_origin=DataOrigin.SYNTHETIC_TEST,
        )
        await engine.write_bars([bar], deferred=False)

        registry = ProviderRegistry(environment="development", allow_mock=True)
        # First run: 000858.SZ fails, 300750.SZ succeeds via snapshot fast lane when scope='all',
        # or via normal pull when symbols=['600519.SH', '000858.SZ', '300750.SZ'].
        provider = _FakeSnapshotAndFailoverProvider(
            "akshare", fail_symbols={"000858.SZ"}, supports_snapshot=False
        )
        registry.register(provider)
        service = AcquisitionService(registry=registry, storage=engine)
        manager = AcquisitionTaskManager(service=service, storage=engine, concurrency=2)

        start_win = datetime.combine(today - timedelta(days=30), datetime.min.time(), tzinfo=UTC)
        end_win = datetime.combine(today, datetime.min.time(), tzinfo=UTC)
        task_id = await manager.create_task(
            symbols=["600519.SH", "000858.SZ", "300750.SZ"],
            timeframe=Timeframe.D1,
            start_date=start_win,
            end_date=end_win,
            params={"date_mode": "smart_incremental", "scope": "symbols"},
            task_type="acquisition",
            compute_device="cpu",
        )
        status = await manager.execute_task_synchronous(task_id)
        assert status["status"] == "PARTIAL_SUCCESS"
        assert status["skipped_count"] == 1
        assert status["completed_count"] == 1
        assert status["failed_count"] == 1
        assert status["failed_items"][0]["symbol"] == "000858.SZ"

        # Verify 600519.SH was skipped cleanly without hitting provider
        fetched_syms = {c[0] for c in provider.calls}
        assert "600519.SH" not in fetched_syms
        assert "300750.SZ" in fetched_syms

        # Clear failure and retry ONLY failed items
        provider._fail_symbols.clear()
        provider.calls.clear()
        retried = await manager.retry_failed_task(task_id, background=False)
        assert retried == ["000858.SZ"]

        final_status = await manager.get_task_status(task_id)
        assert final_status is not None
        assert final_status["status"] == "SUCCESS"
        assert final_status["skipped_count"] == 1
        assert final_status["completed_count"] == 2
        assert final_status["failed_count"] == 0
        # Ensure only 000858.SZ ran during retry-failed
        assert [c[0] for c in provider.calls] == ["000858.SZ"]
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_all_dual_track_fast_lane_snapshot_and_slow_history(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        today = datetime.now(UTC).date()
        secs = [
            Security(
                symbol="600519.SH",
                name="贵州茅台",
                market=Market.CN_A,
                asset_type=AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                listed_date=datetime(2001, 8, 27, tzinfo=UTC),
                currency="CNY",
            ),
            Security(
                symbol="000858.SZ",
                name="五粮液",
                market=Market.CN_A,
                asset_type=AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                listed_date=datetime(1998, 4, 27, tzinfo=UTC),
                currency="CNY",
            ),
        ]
        await engine.sqlite.upsert_securities(secs)

        registry = ProviderRegistry(environment="development", allow_mock=True)
        ak_fast = _FakeSnapshotAndFailoverProvider(
            "akshare",
            snapshot_symbols={"600519.SH", "000858.SZ"},
            supports_snapshot=True,
        )
        bs_hist = _FakeSnapshotAndFailoverProvider("baostock", supports_snapshot=False)
        registry.register(ak_fast)
        registry.register(bs_hist)

        service = AcquisitionService(registry=registry, storage=engine)
        manager = AcquisitionTaskManager(service=service, storage=engine, concurrency=2)

        # Fast-lane: scope=all + 2-day window triggers whole-market snapshot
        fast_tid = await manager.create_task(
            symbols=["600519.SH", "000858.SZ"],
            timeframe=Timeframe.D1,
            start_date=datetime.combine(today - timedelta(days=2), datetime.min.time(), tzinfo=UTC),
            end_date=datetime.combine(today, datetime.min.time(), tzinfo=UTC),
            params={"scope": "all", "date_mode": "smart_incremental"},
        )
        fast_res = await manager.execute_task_synchronous(fast_tid)
        assert fast_res["status"] == "SUCCESS"
        assert fast_res["completed_count"] == 2
        assert ak_fast.calls == []

        # Slow-lane: all_history prefers baostock via MIE_ACQ_HISTORY_PROVIDER_PRIORITY
        slow_tid = await manager.create_task(
            symbols=["600519.SH"],
            timeframe=Timeframe.D1,
            start_date=datetime(1990, 12, 19, tzinfo=UTC),
            end_date=datetime.combine(today, datetime.min.time(), tzinfo=UTC),
            params={"scope": "all", "date_mode": "all_history"},
        )
        slow_res = await manager.execute_task_synchronous(slow_tid)
        assert slow_res["status"] == "SUCCESS"
        assert len(bs_hist.calls) == 1
        assert bs_hist.calls[0][0] == "600519.SH"
        # Listed date 2001-08-27 is honored (or clamped by max_backfill_years=20)
        assert bs_hist.calls[0][1] >= "2001-08-27"
    finally:
        await engine.close()


def test_api_securities_fuzzy_search_preflight_pause_resume_and_provider_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data_api"
    cache_root = tmp_path / "cache_api"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_ALLOW_MOCK_DATA", "true")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _TOKEN_042)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    market_module._storage_engine = None
    acq_module._task_manager = None

    async def _seed_catalog() -> None:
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
                        symbol="300750.SZ",
                        name="宁德时代",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        currency="CNY",
                    ),
                ]
            )
        finally:
            await engine.close()

    asyncio.run(_seed_catalog())

    app = create_app()
    headers = {"Authorization": f"Bearer {_TOKEN_042}"}
    with TestClient(app) as client:
        # Fuzzy search by Pinyin initials, English name, and Industry
        for query, expected_sym in [
            ("gzmt", "600519.SH"),
            ("Moutai", "600519.SH"),
            ("新能源", "300750.SZ"),
        ]:
            r = client.get("/api/v1/market/securities", params={"search": query}, headers=headers)
            assert r.status_code == 200
            items = r.json()["items"]
            assert any(it["symbol"] == expected_sym for it in items)

        # Preflight estimation for HS300 pool
        pre = client.post(
            "/api/v1/acquisition/preflight",
            json={"scope": "pool", "pool_name": "hs300", "date_mode": "smart_incremental"},
            headers=headers,
        )
        assert pre.status_code == 200
        pre_data = pre.json()
        assert pre_data["resolved_symbol_count"] >= 5
        assert pre_data["recommended_lane"] in {
            "fast_snapshot",
            "slow_history_lane",
            "standard",
        }

        # Provider config update for baostock + governance
        put_cfg = client.put(
            "/api/v1/system/provider-config",
            json={
                "baostock": {"enabled": True},
                "governance": {"provider_qps": 1.5, "fetch_concurrency": 3},
            },
            headers=headers,
        )
        assert put_cfg.status_code == 200
        cfg_body = put_cfg.json()
        assert cfg_body["baostock"]["enabled"] is True
        assert cfg_body["governance"]["provider_qps"] == pytest.approx(1.5)
        assert cfg_body["governance"]["fetch_concurrency"] == 3

        # Create task with mock provider + pause + retry-failed API routes
        create_resp = client.post(
            "/api/v1/acquisition/tasks",
            json={
                "scope": "symbols",
                "symbols": ["600519.SH", "300750.SZ"],
                "date_mode": "preset",
                "preset_range": "3m",
                "provider_preference": "mock",
                "task_type": "acquisition",
                "compute_device": "cpu",
            },
            headers=headers,
        )
        assert create_resp.status_code == 202
        tid = create_resp.json()["task_id"]

        pause_resp = client.post(f"/api/v1/acquisition/tasks/{tid}/pause", headers=headers)
        assert pause_resp.status_code == 200
        assert pause_resp.json()["status"] == "PAUSED"

        retry_resp = client.post(
            f"/api/v1/acquisition/tasks/{tid}/retry-failed", headers=headers
        )
        assert retry_resp.status_code == 200

        # Verify SSE frame structure carries enriched fields
        with client.stream(
            "GET", f"/api/v1/acquisition/tasks/{tid}/events", headers=headers
        ) as sse:
            assert sse.status_code == 200
            first_data: dict[str, Any] | None = None
            for line in sse.iter_lines():
                if line.startswith("data: "):
                    first_data = json.loads(line[6:])
                    break
            assert first_data is not None
            assert "skipped_count" in first_data
            assert "failed_items" in first_data
            assert first_data["task_type"] == "acquisition"
            assert first_data["compute_device"] == "cpu"

    market_module._storage_engine = None
    acq_module._task_manager = None
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()


# ==========================================================================
# Merged from test_acquisition_pools_056.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_antispof_and_task_status_062.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_intraday_acquisition_and_vwap_064.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_intraday_contract_057.py
# ==========================================================================

def test_timeframe_intraday_helpers_and_marketbar_timestamps() -> None:
    assert Timeframe.D1.is_intraday() is False
    assert Timeframe.W1.is_intraday() is False
    assert Timeframe.MN1.is_intraday() is False
    assert Timeframe.Q1.is_intraday() is False
    assert Timeframe.Y1.is_intraday() is False

    for tf_val in ("5m", "15m", "30m", "60m", "1m", "1h"):
        tf = Timeframe(tf_val)
        assert tf.is_intraday() is True
        assert tf in INTRADAY_TIMEFRAMES

    # Confirm intraday YYYY-MM-DD HH:MM:SS string parses cleanly into UTC MarketBar
    bar = MarketBar(
        symbol="600519.SH",
        timeframe=Timeframe.M5,
        adj_type=AdjustType.NONE,
        ts="2026-04-10 10:30:00",  # type: ignore[arg-type]
        open=1500.0,
        high=1505.0,
        low=1498.0,
        close=1503.0,
        volume=1200.0,
        amount=1803600.0,
        source_id="contract_test",
    )
    assert bar.ts == datetime(2026, 4, 10, 10, 30, 0, tzinfo=UTC)
    assert bar.timeframe is Timeframe.M5


def test_intraday_settings_partition_prune_and_stats_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data_057"
    cache_root = tmp_path / "cache_057"
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_STORAGE_INTRADAY_RETENTION_DAYS", "30")
    monkeypatch.setenv("MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY", "true")

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    market_module._storage_engine = None
    acq_module._task_manager = None
    system_module._storage_engine = None

    settings = get_settings()
    settings.ensure_data_dirs()
    assert settings.parquet_intraday_dir == data_root / "parquet" / "intraday"
    assert settings.parquet_intraday_dir.is_dir()
    assert settings.storage.intraday_retention_days == 30
    assert settings.storage.intraday_on_demand_only is True

    async def _exercise_storage() -> dict[str, object]:
        engine = CompositeStorageEngine(
            data_root=settings.data_root,
            meta_db_path=settings.meta_db_path,
        )
        await engine.initialise()
        try:
            anchor = date(2026, 5, 1)
            expired_day = anchor - timedelta(days=45)
            fresh_day = anchor - timedelta(days=5)

            p_old = engine.parquet.intraday_partition_path("600519.SH", Timeframe.M5, expired_day)
            p_new = engine.parquet.intraday_partition_path("600519.SH", Timeframe.M5, fresh_day)
            p_old.parent.mkdir(parents=True, exist_ok=True)
            p_old.write_bytes(b"old-intraday")
            p_new.write_bytes(b"new-intraday")

            pre_summary = engine.get_intraday_storage_summary()
            assert pre_summary["file_count"] == 2
            assert pre_summary["retention_days"] == 30
            assert pre_summary["on_demand_only"] is True

            prune_report = await engine.prune_expired_intraday(reference_day=anchor)
            assert prune_report["deleted_files"] == 1
            assert prune_report["remaining_files"] == 1
            assert not p_old.exists()
            assert p_new.exists()

            return await engine.get_storage_stats()
        finally:
            await engine.close()

    stats = asyncio.run(_exercise_storage())
    assert stats["intraday"]["file_count"] == 1  # type: ignore[index]

    app = create_app()
    with TestClient(app) as client:
        r_stats = client.get("/api/v1/system/storage/stats")
        assert r_stats.status_code == 200
        payload = r_stats.json()
        assert payload["intraday"]["file_count"] == 1
        assert payload["intraday"]["retention_days"] == 30
        assert payload["intraday"]["on_demand_only"] is True

        # Bulk ALL/pool intraday preflight must be blocked when on_demand_only=True
        r_bulk = client.post(
            "/api/v1/acquisition/preflight",
            json={"scope": "pool", "pool_name": "hs300", "timeframe": "5m", "date_mode": "preset"},
        )
        assert r_bulk.status_code == 422

        # Single-symbol on-demand intraday preflight is allowed by contract
        r_single = client.post(
            "/api/v1/acquisition/preflight",
            json={
                "scope": "symbols",
                "symbols": ["600519.SH"],
                "timeframe": "5m",
                "date_mode": "preset",
            },
        )
        assert r_single.status_code == 200


# ==========================================================================
# Merged from test_yahoo_provider_062.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_task_state_machine_and_vectorized_normalizer_093.py
# ==========================================================================

class _SlowDelayProvider(BaseProvider):
    def __init__(self, delay_s: float = 0.25) -> None:
        self._delay_s = delay_s
        self.calls: int = 0

    @property
    def provider_id(self) -> str:
        return "mock"

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A, Market.US, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    async def check_health(self) -> bool:
        return True

    async def fetch_security_list(self, market: Market) -> list[Security]:
        return []

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        _ = (start, end)
        self.calls += 1
        await asyncio.sleep(self._delay_s)
        df = pd.DataFrame(
            [
                {
                    "date": "2026-03-02",
                    "open": 10.0,
                    "high": 10.2,
                    "low": 9.9,
                    "close": 10.1,
                    "volume": 5000.0,
                    "amount": 50500.0,
                }
            ]
        )
        return RawProviderResponse(
            symbol=symbol,
            timeframe=timeframe,
            raw_df=df,
            raw_payload_text="[]",
            source_id="mock",
            source_interface="unit:slow",
            volume_unit=VolumeUnit.SHARE,
            request_ts=datetime.now(UTC),
            response_ts=datetime.now(UTC),
            latency_ms=self._delay_s * 1000.0,
            success=True,
        )


@pytest.mark.asyncio
async def test_task_manager_generation_fence_and_cancel_isolation(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        reg = ProviderRegistry(environment="test", allow_mock=True)
        prov = _SlowDelayProvider(delay_s=0.15)
        reg.register(prov)
        svc = AcquisitionService(registry=reg, storage=engine)
        tm = AcquisitionTaskManager(service=svc, storage=engine, concurrency=1)

        task_id = await tm.create_task(
            symbols=["600519.SH", "000001.SZ", "300750.SZ"],
            timeframe=Timeframe.D1,
            start_date=datetime(2026, 3, 1, tzinfo=UTC),
            end_date=datetime(2026, 3, 10, tzinfo=UTC),
        )
        tm.start_background_task(task_id)
        # Duplicate start should be ignored cleanly without spawning a 2nd worker
        first_worker = tm._running_tasks.get(task_id)
        tm.start_background_task(task_id)
        assert tm._running_tasks.get(task_id) is first_worker

        await asyncio.sleep(0.05)
        await tm.cancel_task(task_id)
        # Wait long enough for any slow in-flight coroutine to exit
        if first_worker is not None:
            await asyncio.gather(first_worker, return_exceptions=True)

        status = await tm.get_task_status(task_id)
        assert status is not None
        assert status["status"] == "CANCELLED"
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_task_manager_hard_timeout_fails_pending_items(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        reg = ProviderRegistry(environment="test", allow_mock=True)
        reg.register(_SlowDelayProvider(delay_s=2.0))
        svc = AcquisitionService(registry=reg, storage=engine)
        tm = AcquisitionTaskManager(service=svc, storage=engine, concurrency=1)
        tm.TASK_HARD_TIMEOUT_SECONDS = 0.08  # Fast deterministic hard timeout

        task_id = await tm.create_task(
            symbols=["600519.SH", "000001.SZ"],
            timeframe=Timeframe.D1,
            start_date=datetime(2026, 3, 1, tzinfo=UTC),
            end_date=datetime(2026, 3, 10, tzinfo=UTC),
        )
        status = await tm.execute_task_synchronous(task_id)
        assert status["status"] == "FAILED"
        assert status["failed_count"] == 2
    finally:
        await engine.close()


def test_vectorized_bar_normalizer_equivalence_and_10k_speed() -> None:
    n_rows = 10_000
    base_dt = datetime(2000, 1, 1, tzinfo=UTC)
    dates = [(base_dt + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n_rows)]
    closes = np.linspace(10.0, 120.0, n_rows)
    df = pd.DataFrame(
        {
            "日期": dates,
            "开盘": closes * 0.995,
            "最高": closes * 1.01,
            "最低": closes * 0.99,
            "收盘": closes,
            "成交量": np.full(n_rows, 100.0),  # LOT -> *100
            "成交额": closes * 10_000.0,
        }
    )
    # Force one zero-volume halt bar to assert OHLC flattening + 0 amount
    df.loc[5, "成交量"] = 0.0
    df.loc[5, "成交额"] = 999.0

    raw = RawProviderResponse(
        symbol="600519.SH",
        timeframe=Timeframe.D1,
        raw_df=df,
        raw_payload_text="",
        source_id="akshare",
        source_interface="unit:10k",
        volume_unit=VolumeUnit.LOT,
        request_ts=datetime.now(UTC),
        response_ts=datetime.now(UTC),
        latency_ms=1.0,
        success=True,
    )

    t0 = time.perf_counter()
    bars, spec = BarNormalizer.normalize_and_validate(
        raw_response=raw,
        expected_symbol="600519.SH",
        start=base_dt,
        end=base_dt + timedelta(days=n_rows + 5),
    )
    elapsed = time.perf_counter() - t0

    assert len(bars) == n_rows
    assert spec.unit_conversion_factor == 100.0
    assert bars[0].volume == 10_000.0
    assert bars[5].volume == 0.0
    assert bars[5].amount == 0.0
    assert bars[5].open == bars[5].high == bars[5].low == bars[5].close
    assert len({b.checksum for b in bars[:50]}) == 50
    assert elapsed < 2.0

    # Negative price rejection parity
    bad_df = df.head(2).copy()
    bad_df.loc[1, "收盘"] = -1.0
    bad_raw = dataclasses.replace(raw, raw_df=bad_df)
    with pytest.raises(DataQualityError):
        BarNormalizer.normalize_and_validate(
            raw_response=bad_raw,
            expected_symbol="600519.SH",
            start=base_dt,
            end=base_dt + timedelta(days=10),
        )


@pytest.mark.asyncio
async def test_c07_provider_response_builder_parity_and_invariants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C07: Verify shared RawResponseBuilder preserves identity, timings, units, and redaction."""
    import json

    import httpx

    from acquisition import base as acq_base
    from acquisition.providers.custom_http_provider import CustomHttpProvider
    from acquisition.providers.stooq_provider import StooqProvider
    from acquisition.providers.tushare_provider import TushareProvider

    ticks = [0]

    class _FakeDt(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            ticks[0] += 1
            return datetime(2026, 12, 16, 10, 0, ticks[0], tzinfo=tz or UTC)

    perf = [100.0]

    def _perf() -> float:
        perf[0] += 0.025
        return perf[0]

    monkeypatch.setattr(acq_base, "datetime", _FakeDt)
    monkeypatch.setattr(acq_base.time, "perf_counter", _perf)
    monkeypatch.setattr(
        "core.network_proxy.resolve_and_validate_pinned_ips",
        lambda url: (url, 443, ["93.184.216.34"], "example.com"),
    )

    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = datetime(2026, 12, 17, tzinfo=UTC)

    # Stooq: success, empty, unsupported timeframe, HTTP 500, unsupported suffix.
    stooq_csv = (
        "Date,Open,High,Low,Close,Volume\n"
        "2026-12-16,23000,23150,22900,23100,123456\n"
    )
    stooq_cases = [
        ("TWII.TW", Timeframe.D1, httpx.Response(200, text=stooq_csv), True, "", 50.0),
        (
            "TWII.TW",
            Timeframe.D1,
            httpx.Response(200, text="No data"),
            False,
            "Stooq returned empty data for TWII.TW (^twii).",
            50.0,
        ),
        (
            "TWII.TW",
            Timeframe.M5,
            httpx.Response(200, text=""),
            False,
            "StooqProvider supports 1d timeframe only.",
            25.0,
        ),
        (
            "TWII.TW",
            Timeframe.D1,
            httpx.Response(500, text="boom"),
            False,
            "Stooq HTTP 500",
            50.0,
        ),
        (
            "00700.HK",
            Timeframe.D1,
            httpx.Response(200, text=""),
            False,
            "Unsupported Stooq symbol suffix for '00700.HK'.",
            25.0,
        ),
    ]
    for sym, tf, mock_resp, ok, err, expected_ms in stooq_cases:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r, mr=mock_resp: mr)
        ) as client:
            r = await StooqProvider(client=client).fetch_raw_bars(sym, tf, start, end)
        assert r.source_id == "stooq"
        assert r.source_interface == "stooq.csv"
        assert r.volume_unit == VolumeUnit.SHARE
        assert r.success is ok
        assert r.error_message == err
        assert r.request_ts < r.response_ts
        assert r.latency_ms == pytest.approx(expected_ms)
        assert r.metadata == {}

    # Custom HTTP: preserves custom.http on unsupported tf vs custom.{json|csv} otherwise.
    def _custom_handler(req: httpx.Request) -> httpx.Response:
        if "fmt=csv" in str(req.url):
            return httpx.Response(200, text="t,o,h,l,c,v\n2026-12-16,10,12,9,11,500\n")
        if "empty=1" in str(req.url):
            return httpx.Response(200, json={"data": {"rows": []}})
        if "badcol=1" in str(req.url):
            return httpx.Response(200, json={"data": {"rows": [{"x": 1}]}})
        row = {"t": "2026-12-16", "o": 1, "h": 2, "l": 1, "c": 2, "v": 10}
        return httpx.Response(200, json={"data": {"rows": [row]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_custom_handler)) as client:
        fmap = {"date": "t", "open": "o", "high": "h", "low": "l", "close": "c", "volume": "v"}
        cu_tf = await CustomHttpProvider(
            url_template="https://example.com/b?s={symbol}",
            response_format="json",
            data_path="data.rows",
            field_map=fmap,
            client=client,
        ).fetch_raw_bars("AAPL.US", Timeframe.M15, start, end)
        assert cu_tf.source_interface == "custom.http"
        assert not cu_tf.success

        cu_ok = await CustomHttpProvider(
            url_template="https://example.com/b?s={symbol}",
            response_format="json",
            data_path="data.rows",
            field_map=fmap,
            client=client,
        ).fetch_raw_bars("AAPL.US", Timeframe.D1, start, end)
        assert cu_ok.source_interface == "custom.json"
        assert cu_ok.success and len(cu_ok.raw_df) == 1

        cu_csv = await CustomHttpProvider(
            url_template="https://example.com/b?fmt=csv&s={symbol}",
            response_format="csv",
            field_map=fmap,
            client=client,
        ).fetch_raw_bars("AAPL.US", Timeframe.D1, start, end)
        assert cu_csv.source_interface == "custom.csv"
        assert cu_csv.success and len(cu_csv.raw_df) == 1

        cu_empty = await CustomHttpProvider(
            url_template="https://example.com/b?empty=1&s={symbol}",
            response_format="json",
            data_path="data.rows",
            field_map=fmap,
            client=client,
        ).fetch_raw_bars("AAPL.US", Timeframe.D1, start, end)
        assert cu_empty.source_interface == "custom.json"
        assert not cu_empty.success
        assert cu_empty.raw_payload_text == '{"data":{"rows":[]}}'

        cu_bad = await CustomHttpProvider(
            url_template="https://example.com/b?badcol=1&s={symbol}",
            response_format="json",
            data_path="data.rows",
            field_map=fmap,
            client=client,
        ).fetch_raw_bars("AAPL.US", Timeframe.D1, start, end)
        assert "Mapped date column 't' missing" in cu_bad.error_message

    # Tushare: equity daily + adj_factor meta, index empty, missing token, redacted API error.
    def _ts_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if body["params"].get("ts_code") == "000300.SH":
            empty_data: dict[str, Any] = {"fields": [], "items": []}
            return httpx.Response(200, json={"code": 0, "msg": "", "data": empty_data})
        if body["params"].get("ts_code") == "600000.SH":
            return httpx.Response(200, json={"code": -2001, "msg": "bad token=synth_ts_tok"})
        if body["api_name"] == "adj_factor":
            adj_data = {
                "fields": ["ts_code", "trade_date", "adj_factor"],
                "items": [["600519.SH", "20261216", 1.23]],
            }
            return httpx.Response(200, json={"code": 0, "msg": "", "data": adj_data})
        bar_data = {
            "fields": ["trade_date", "open", "high", "low", "close", "vol", "amount"],
            "items": [["20261216", 1500, 1520, 1490, 1510, 12000, 18000]],
        }
        return httpx.Response(200, json={"code": 0, "msg": "", "data": bar_data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ts_handler)) as client:
        ts = TushareProvider(token="synth_ts_tok", client=client)
        r_ok = await ts.fetch_raw_bars("600519.SH", Timeframe.D1, start, end)
        assert r_ok.success and r_ok.volume_unit == VolumeUnit.LOT
        assert r_ok.source_interface == "tushare.daily"
        assert r_ok.metadata == {"adj_factor_rows": 1}

        r_idx = await ts.fetch_raw_bars("000300.SH", Timeframe.D1, start, end)
        assert not r_idx.success and r_idx.source_interface == "tushare.index_daily"
        assert r_idx.raw_payload_text == "[]"

        r_err = await ts.fetch_raw_bars("600000.SH", Timeframe.D1, start, end)
        assert not r_err.success and r_err.source_interface == "tushare.daily"
        assert "synth_ts_tok" not in r_err.error_message
        assert "***REDACTED***" in r_err.error_message

        r_notok = await TushareProvider(token="", client=client).fetch_raw_bars(
            "600519.SH", Timeframe.D1, start, end
        )
        assert not r_notok.success and r_notok.error_message == "Tushare token not configured."

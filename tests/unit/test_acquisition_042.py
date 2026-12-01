"""
tests/unit/test_acquisition_042.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and API tests for Market Insight Engine 0.4.2 & 0.4.3 backend deliverables:
- Enriched Security search metadata (`en_name`, `pinyin_initials`, `industry`, `listed_date`)
- Multi-source governance priority ordering & BaoStock adapter / AKShare snapshot lane
- SQLite v3 checkpoints, pause/resume/retry-failed, smart incremental skipping & ALL dual-track
- Preflight estimation, pool/all task creation, and SSE metrics enrichment
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.providers.baostock_provider import BaoStockProvider, to_baostock_code
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import (
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.exceptions import DataSourceUnavailableError
from storage.composite_engine import CompositeStorageEngine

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

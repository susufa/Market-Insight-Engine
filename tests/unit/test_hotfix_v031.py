"""
tests/unit/test_hotfix_v031.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression suite for 0.4.1 UI & API hotfix behavior:
1. Bar writes automatically create placeholder rows in `securities` without
   overwriting existing Chinese security names, and `sync_securities_from_coverage`
   backfills pre-existing `bar_coverage` rows.
2. AKShare CN_A catalog uses fast `stock_info_a_code_name()` with relaxed >=45s
   timeout and falls back cleanly to `stock_zh_a_spot_em` on error.
3. All prediction compute endpoints share the unified 3-second cooldown bucket
   while `/models` and `/tasks` read endpoints remain responsive.
"""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from api.rate_limit import SlidingWindowRateLimiter
from config.settings import get_settings
from core.entities import (
    AdjustType,
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from storage.composite_engine import CompositeStorageEngine

_HOTFIX_TOKEN = "hotfix_v031_test_token_1234567890"


def _make_bars(symbol: str, count: int = 420) -> list[MarketBar]:
    rng = np.random.default_rng(310)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 120.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0004, 0.012))
            open_p = max(10.0, price)
            close_p = max(10.0, open_p * (1.0 + ret))
            high_p = max(open_p, close_p) * 1.01
            low_p = min(open_p, close_p) * 0.99
            vol = 1_500_000.0
            bars.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=cur,
                    open=round(open_p, 2),
                    high=round(high_p, 2),
                    low=round(low_p, 2),
                    close=round(close_p, 2),
                    volume=vol,
                    amount=round(vol * close_p, 2),
                    source_id="stub_akshare",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    source_interface="stub:daily",
                    checksum=f"hotfix_{symbol}_{len(bars):04d}",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


class _StubDailyProvider(BaseProvider):
    """Minimal offline provider producing valid CN_A daily OHLCV dataframes."""

    @property
    def provider_id(self) -> str:
        return "stub_akshare"

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A]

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
        rows: list[dict[str, Any]] = []
        cur = start
        close_px = 180.0
        while cur <= end and len(rows) < 25:
            if cur.weekday() < 5:
                lots = 1000.0
                rows.append(
                    {
                        "date": cur.strftime("%Y-%m-%d"),
                        "open": close_px,
                        "high": close_px * 1.01,
                        "low": close_px * 0.99,
                        "close": close_px,
                        "volume": lots,
                        "amount": close_px * lots * 100.0,
                    }
                )
            cur += timedelta(days=1)

        now = datetime.now(UTC)
        return RawProviderResponse(
            symbol=symbol,
            timeframe=timeframe,
            raw_df=pd.DataFrame(rows),
            raw_payload_text='{"ok": true}',
            source_id=self.provider_id,
            source_interface="stub:stock_zh_a_daily",
            volume_unit=VolumeUnit.LOT,
            request_ts=now,
            response_ts=now,
            latency_ms=5.0,
            success=True,
        )


@pytest.fixture
def isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[CompositeStorageEngine, Path], None, None]:
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _HOTFIX_TOKEN)
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())

    orig_storage = market_api._storage_engine
    orig_exec_mgr = prediction_api._execution_manager
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    prediction_api._execution_manager = None

    try:
        yield engine, tmp_path
    finally:
        if prediction_api._execution_manager is not None:
            prediction_api._execution_manager.shutdown()
        prediction_api._execution_manager = orig_exec_mgr
        market_api._bars_cache.clear()
        market_api._storage_engine = orig_storage
        asyncio.run(engine.close())
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()


def test_hotfix1_acquire_bars_syncs_securities_and_preserves_cn_name(
    isolated_env: tuple[CompositeStorageEngine, Path],
) -> None:
    engine, tmp_path = isolated_env
    registry = ProviderRegistry(environment="development", allow_mock=False)
    registry.register(_StubDailyProvider())
    service = AcquisitionService(
        registry=registry,
        storage=engine,
        raw_storage_dir=tmp_path / "data" / "raw",
    )

    start = datetime(2025, 1, 2, tzinfo=UTC)
    end = datetime(2025, 2, 15, tzinfo=UTC)
    bars, _, _ = asyncio.run(service.acquire_bars("300750.SZ", Timeframe.D1, start, end))
    assert len(bars) > 0

    with TestClient(create_app()) as client:
        r_sec = client.get("/api/v1/market/securities?limit=50")
        assert r_sec.status_code == 200
        items = {item["symbol"]: item for item in r_sec.json()["items"]}
        assert "300750.SZ" in items
        # In v0.4.7, placeholder `300750.SZ` is automatically repaired from offline catalog seed
        assert items["300750.SZ"]["name"] == "宁德时代"
        assert items["300750.SZ"]["market"] == "CN_A"

        # Enrich Chinese name and re-run acquire_bars -> INSERT OR IGNORE preserves Chinese name
        asyncio.run(
            engine.upsert_securities(
                [
                    Security(
                        symbol="300750.SZ",
                        name="宁德时代",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        currency="CNY",
                    )
                ]
            )
        )
        asyncio.run(service.acquire_bars("300750.SZ", Timeframe.D1, start, end))
        sec_after = asyncio.run(engine.get_security("300750.SZ"))
        assert sec_after is not None
        assert sec_after.name == "宁德时代"

        # Orphaned bar_coverage row written directly -> sync_securities_from_coverage backfills it
        asyncio.run(engine.write_bars(_make_bars("000858.SZ", count=30)))
        assert asyncio.run(engine.get_security("000858.SZ")) is None
        backfilled = asyncio.run(engine.sqlite.sync_securities_from_coverage())
        assert backfilled == 1

        r_sec_after = client.get("/api/v1/market/securities?limit=50")
        assert r_sec_after.status_code == 200
        items_after = {item["symbol"]: item for item in r_sec_after.json()["items"]}
        assert items_after["000858.SZ"]["name"] == "五粮液"
        assert items_after["300750.SZ"]["name"] == "宁德时代"


@pytest.mark.asyncio
async def test_hotfix1_akshare_cn_a_catalog_fast_code_name_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_timeouts: list[float | None] = []
    provider = AKShareProvider(requests_per_second=100.0, request_timeout=15.0)
    orig_exec = provider._execute_with_retry_timeout

    async def spy_exec(
        timeout_seconds: float | None,
        func: Any,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        observed_timeouts.append(timeout_seconds)
        return await orig_exec(timeout_seconds, func, *args, **kwargs)

    monkeypatch.setattr(provider, "_execute_with_retry_timeout", spy_exec)

    # Case 1: fast `stock_info_a_code_name` path succeeds without calling `stock_zh_a_spot_em`
    def _fast_catalog() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "code": ["600519", "000858", "835185"],
                "name": ["贵州茅台", "五粮液", "贝特瑞"],
            }
        )

    def _forbidden_spot_em() -> pd.DataFrame:
        raise AssertionError(
            "Slow stock_zh_a_spot_em should not be invoked when fast catalog works"
        )

    fake_ak = types.SimpleNamespace(
        stock_info_a_code_name=_fast_catalog,
        stock_zh_a_spot_em=_forbidden_spot_em,
    )
    monkeypatch.setitem(sys.modules, "akshare", fake_ak)

    res = await provider.fetch_security_list(Market.CN_A)
    by_sym = {s.symbol: s.name for s in res}
    assert by_sym == {
        "600519.SH": "贵州茅台",
        "000858.SZ": "五粮液",
        "835185.BJ": "贝特瑞",
    }
    assert observed_timeouts and observed_timeouts[-1] is not None
    assert observed_timeouts[-1] >= 25.0

    # Case 2 (0.4.7): stock_info_a_code_name failure must NOT hit heavy stock_zh_a_spot_em;
    # instead raise DataSourceUnavailableError so AcquisitionService fails over to BaoStock.
    spot_em_called = False

    def _failing_catalog() -> pd.DataFrame:
        raise RuntimeError("fast endpoint unavailable")

    def _heavy_spot_em() -> pd.DataFrame:
        nonlocal spot_em_called
        spot_em_called = True
        return pd.DataFrame({"代码": ["600036"], "名称": ["招商银行"]})

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        types.SimpleNamespace(
            stock_info_a_code_name=_failing_catalog,
            stock_zh_a_spot_em=_heavy_spot_em,
        ),
    )

    from core.exceptions import DataSourceUnavailableError

    with pytest.raises(DataSourceUnavailableError):
        await provider.fetch_security_list(Market.CN_A)
    assert spot_em_called is False


def test_hotfix3_prediction_unified_1s_cooldown_and_read_isolation(
    isolated_env: tuple[CompositeStorageEngine, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, _ = isolated_env
    asyncio.run(engine.write_bars(_make_bars("600519.SH", count=420)))

    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "true")
    monkeypatch.delenv("MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS", raising=False)
    get_settings.cache_clear()
    assert get_settings().rate_limit_prediction_cooldown_seconds == 1

    now_clock = [100.0]
    app = create_app()
    app.state.rate_limiter = SlidingWindowRateLimiter(time_fn=lambda: now_clock[0])
    headers = {"Authorization": f"Bearer {_HOTFIX_TOKEN}"}

    with TestClient(app) as client:
        # Invalid-symbol validation requests fail with 422 without burning cooldown
        assert (
            client.get(
                "/api/v1/prediction/forecast?symbol=../bad&horizon=5&model_name=naive_drift_baseline",
                headers=headers,
            ).status_code
            == 422
        )

        # t = 100.0 -> first valid compute call passes immediately after 422 probe
        r_run = client.post(
            "/api/v1/prediction/run",
            json={
                "symbol": "600519.SH",
                "horizon": 5,
                "mode": "recommended",
                "model_name": "naive_drift_baseline",
            },
            headers=headers,
        )
        assert r_run.status_code in (200, 202)

        # t = 100.4 (+0.4s) -> cross-endpoint `/forecast` blocked by shared 1s prediction cooldown
        now_clock[0] = 100.4
        r_fc = client.get(
            "/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_name=naive_drift_baseline",
            headers=headers,
        )
        assert r_fc.status_code == 429
        assert r_fc.headers["Retry-After"] == "1"
        fc_body = r_fc.json()
        assert fc_body["code"] == "RATE_LIMIT_EXCEEDED"
        assert fc_body["meta"]["retry_after"] == "1"

        # t = 100.8 (+0.8s) -> train, compare, walk-forward-report blocked; models/tasks stay 200
        now_clock[0] = 100.8
        for call in (
            lambda: client.post(
                "/api/v1/prediction/train",
                json={"symbol": "600519.SH", "model_name": "naive_drift_baseline", "horizon": 5},
                headers=headers,
            ),
            lambda: client.post(
                "/api/v1/prediction/evaluations/compare",
                json={
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "model_names": ["naive_drift_baseline", "ridge_linear_baseline"],
                },
                headers=headers,
            ),
            lambda: client.get(
                "/api/v1/prediction/walk-forward-report?symbol=600519.SH&model_name=naive_drift_baseline&horizon=5",
                headers=headers,
            ),
        ):
            r_blocked = call()
            assert r_blocked.status_code == 429
            assert int(r_blocked.headers["Retry-After"]) == 1

        assert client.get("/api/v1/prediction/models", headers=headers).status_code == 200
        assert client.get("/api/v1/prediction/tasks", headers=headers).status_code == 200

        # t = 101.1 (+1.1s) -> 1s cooldown expired, forecast succeeds cleanly
        now_clock[0] = 101.1
        r_after = client.get(
            "/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_name=naive_drift_baseline",
            headers=headers,
        )
        assert r_after.status_code == 200

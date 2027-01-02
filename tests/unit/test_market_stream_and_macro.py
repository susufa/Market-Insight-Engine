"""
tests/unit/test_market_stream_and_macro.py
Consolidated domain test suite merged from:
  - test_market_sse_stream_099.py
  - test_fundamentals_and_percentiles_0911.py
  - test_macro_calendar_0911.py
  - test_qfq_data_view_091.py
  - test_hotfix_v031.py
  - test_v0105_features.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import numpy as np
import pandas as pd
import polars as pl
import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

import api.v1.prediction as prediction_api
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.fundamentals import (
    build_fundamentals_payload,
    compute_constituent_changes,
    compute_valuation_percentiles,
)
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from alerts.engine import AlertEngine, get_alert_event_hub
from alerts.webhook import (
    get_public_webhook_config,
    load_webhook_config,
    save_webhook_config,
    send_webhook_message_sync,
)
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, reset_security_runtime_state
from api.rate_limit import SlidingWindowRateLimiter
from api.v1 import market as market_api
from api.v1.prediction import _fetch_bars_for_symbol
from config.settings import Settings, get_settings
from core.data_view import DataView, aload_data_view
from core.entities import (
    AdjustmentEvent,
    AdjustType,
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from models.arena import persist_quant_adapter_safely
from models.artifact_security import verify_manifest_and_files
from models.predictors.factory import create_quant_predictor
from models.training_task_manager import TrainingTaskManager
from news.macro_calendar import (
    localize_calendar_event,
    query_macro_calendar,
    refresh_macro_calendar,
)
from portfolio.engine import PortfolioLedgerEngine
from portfolio.entities import PortfolioAccountCreateRequest
from portfolio.importer import (
    detect_field_mapping,
    parse_tabular_content,
    preview_or_commit_trade_import,
)
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, MIGRATIONS, SQLiteMetadataManager

# ==========================================================================
# Merged from test_market_sse_stream_099.py
# ==========================================================================

def _market_sse_stream_099__make_bars(symbol: str, closes: list[float]) -> list[MarketBar]:
    base = datetime(2026, 12, 10, tzinfo=UTC)
    return [
        MarketBar(
            symbol=symbol,
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=base + timedelta(days=i),
            open=c * 0.99,
            high=c * 1.02,
            low=c * 0.98,
            close=c,
            volume=100000.0 + i * 1000.0,
            amount=c * 100000.0,
            source_id="test_seed",
            data_origin=DataOrigin.SYNTHETIC_TEST,
        )
        for i, c in enumerate(closes)
    ]


@pytest.mark.asyncio
async def test_market_sse_emits_quote_delta_and_alert_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        await storage.write_bars(_market_sse_stream_099__make_bars("600519.SH", [1500.0, 1545.0]))
        settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
        monkeypatch.setattr("api.v1.market.get_settings", lambda: settings)
        monkeypatch.setattr("api.auth.get_settings", lambda: settings)
        monkeypatch.setattr(market_api, "_storage_engine", storage)
        monkeypatch.setattr(market_api, "_active_market_sse_connections", 0)

        hub = get_alert_event_hub()
        before_subs = hub.subscriber_count
        hub_event = {
            "event_id": "alrt_test1",
            "symbol": "600519.SH",
            "rule_type": "price_breakout",
            "severity": "warning",
            "title": "600519.SH Price Breakout",
            "message": "close >= 1520.00",
            "is_read": False,
            "triggered_at": "2026-12-17T08:00:00Z",
            "payload": {},
        }

        async def _publish_soon() -> None:
            await asyncio.sleep(0.05)
            hub.publish(hub_event)

        app = create_app()
        with TestClient(app) as client, client.stream(
            "GET",
            "/api/v1/market/stream"
            "?symbols=600519.SH&include_indices=false&include_alerts=true"
            "&interval_ms=250&max_events=2",
        ) as resp:
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")
            assert resp.headers.get("cache-control") in ("no-cache", "no-store")
            assert resp.headers.get("x-accel-buffering") == "no"
            hub.publish(hub_event)
            lines = [ln for ln in resp.iter_lines() if ln]

        joined = "\n".join(lines)
        assert "event: alert_triggered" in joined
        assert "event: quote_delta" in joined
        data_lines = [ln[5:].strip() for ln in lines if ln.startswith("data:")]
        parsed = [json.loads(d) for d in data_lines]
        assert any(p.get("event", {}).get("event_id") == "alrt_test1" for p in parsed)
        assert any(
            it.get("symbol") == "600519.SH"
            for p in parsed
            for it in p.get("items", [])
        )
        assert hub.subscriber_count == before_subs
        assert market_api.get_active_market_sse_connections() == 0
    finally:
        await storage.close()


def test_market_sse_enforces_concurrent_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        market_api,
        "_active_market_sse_connections",
        market_api._MAX_MARKET_SSE_CONNECTIONS,
    )
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/market/stream?symbols=600519.SH")
        assert resp.status_code == 429
    monkeypatch.setattr(market_api, "_active_market_sse_connections", 0)


# ==========================================================================
# Merged from test_fundamentals_and_percentiles_0911.py
# ==========================================================================

def test_compute_valuation_percentiles_happy_path_and_degradation() -> None:
    closes = [100.0 + float(i) for i in range(60)]
    ok = compute_valuation_percentiles(
        closes,
        metric="pe_ttm",
        current_value=30.0,
        per_share_value=5.0,
        window_days=756,
    )
    assert ok["status_reason"] == "ok"
    assert ok["percentile"] is not None
    assert ok["band"] in ("undervalued", "fair", "elevated")
    assert ok["sample_count"] == 60

    neg_pe = compute_valuation_percentiles(
        closes,
        metric="pe_ttm",
        current_value=-12.5,
        per_share_value=-2.0,
        window_days=756,
    )
    assert neg_pe["status_reason"] == "negative_earnings"
    assert neg_pe["percentile"] is None

    neg_pb = compute_valuation_percentiles(
        closes,
        metric="pb",
        current_value=-1.2,
        per_share_value=-0.5,
        window_days=756,
    )
    assert neg_pb["status_reason"] == "negative_book_value"
    assert neg_pb["percentile"] is None

    missing = compute_valuation_percentiles(
        closes,
        metric="pe_ttm",
        current_value=None,
        per_share_value=None,
        window_days=756,
    )
    assert missing["status_reason"] == "missing_metric"
    assert missing["percentile"] is None

    short = compute_valuation_percentiles(
        [10.0] * 10,
        metric="pb",
        current_value=2.0,
        per_share_value=5.0,
        window_days=756,
    )
    assert short["status_reason"] == "insufficient_history"
    assert short["percentile"] is None


def test_compute_constituent_changes_added_removed_held() -> None:
    prev = [
        {"constituent_symbol": "600519.SH", "constituent_name": "Moutai", "weight_pct": 5.0},
        {"constituent_symbol": "000001.SZ", "constituent_name": "PAB", "weight_pct": 2.0},
    ]
    curr = [
        {"constituent_symbol": "600519.SH", "constituent_name": "Moutai", "weight_pct": 5.2},
        {"constituent_symbol": "300750.SZ", "constituent_name": "CATL", "weight_pct": 3.5},
    ]
    diff = compute_constituent_changes(prev, curr)
    by_sym = {it["constituent_symbol"]: it["change_type"] for it in diff}
    assert by_sym == {
        "600519.SH": "held",
        "300750.SZ": "added",
        "000001.SZ": "removed",
    }


@pytest.mark.asyncio
async def test_v17_fundamentals_crud_and_api_readonly_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        assert await storage.sqlite.get_schema_version() == LATEST_SCHEMA_VERSION == 19

        await storage.sqlite.upsert_fundamentals_snapshot(
            {
                "symbol": "600519.SH",
                "as_of_date": "2026-12-18",
                "pe_ttm": 22.5,
                "pb": 7.8,
                "eps_ttm": 66.0,
                "bvps": 190.0,
                "roe": 31.2,
                "currency": "CNY",
                "source": "offline_test",
            }
        )
        now = datetime.now(UTC)
        bars = [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.QFQ,
                ts=now - timedelta(days=60 - i),
                open=1300.0 + float(i * 4),
                high=1310.0 + float(i * 4),
                low=1290.0 + float(i * 4),
                close=1300.0 + float(i * 4),
                volume=1000.0,
                amount=(1300.0 + float(i * 4)) * 1000.0,
                source_id="test_seed",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
            for i in range(60)
        ]
        await storage.write_bars(bars)

        payload = await build_fundamentals_payload(storage, "600519.SH")
        assert payload["has_snapshot"] is True
        assert payload["percentiles"]["pe_3y"]["status_reason"] == "ok"
        assert payload["percentiles"]["pb_3y"]["status_reason"] == "ok"

        await storage.sqlite.replace_index_constituents(
            "000300.SH",
            "2026-12-01",
            [
                {
                    "constituent_symbol": "600519.SH",
                    "constituent_name": "Kweichow Moutai",
                    "weight_pct": 5.1,
                    "change_type": "held",
                }
            ],
        )
        await storage.sqlite.replace_index_constituents(
            "000300.SH",
            "2026-12-18",
            [
                {
                    "constituent_symbol": "600519.SH",
                    "constituent_name": "Kweichow Moutai",
                    "weight_pct": 5.3,
                    "change_type": "held",
                },
                {
                    "constituent_symbol": "300750.SZ",
                    "constituent_name": "CATL",
                    "weight_pct": 3.4,
                    "change_type": "added",
                },
            ],
        )
        eff_date, items = await storage.sqlite.list_index_constituents("000300.SH")
        assert eff_date == "2026-12-18"
        assert len(items) == 2

        monkeypatch.setattr(market_api, "_storage_engine", storage)

        async def _fake_get_storage() -> Any:
            return storage

        monkeypatch.setattr("api.v1.fundamentals.get_storage", _fake_get_storage)
        monkeypatch.setattr("api.v1.market.get_storage", _fake_get_storage)

        app_settings = Settings(
            env="test",
            data_root=tmp_path / "data",
            cache_root=tmp_path / "cache",
            read_only_mode=False,
        )
        reset_security_runtime_state()
        monkeypatch.setattr("api.app.get_settings", lambda: app_settings)
        monkeypatch.setattr("api.auth.get_settings", lambda: app_settings)
        app = create_app()
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client:
            r_get = await client.get("/api/v1/fundamentals/600519.SH")
            assert r_get.status_code == 200
            body = r_get.json()
            assert body["has_snapshot"] is True
            assert body["snapshot"]["pe_ttm"] == 22.5

            r_const = await client.get("/api/v1/fundamentals/000300.SH/constituents")
            assert r_const.status_code == 200
            assert r_const.json()["total"] == 2

            r_ref = await client.post("/api/v1/fundamentals/600519.SH/refresh")
            assert r_ref.status_code == 200

        ro_settings = Settings(
            env="test",
            data_root=tmp_path / "data",
            cache_root=tmp_path / "cache",
            read_only_mode=True,
        )
        reset_security_runtime_state()
        monkeypatch.setattr("api.app.get_settings", lambda: ro_settings)
        monkeypatch.setattr("api.auth.get_settings", lambda: ro_settings)
        ro_app = create_app()
        async with AsyncClient(
            transport=ASGITransport(app=ro_app), base_url="http://127.0.0.1:8000"
        ) as ro_client:
            r_blocked = await ro_client.post("/api/v1/fundamentals/600519.SH/refresh")
            assert r_blocked.status_code == 403
            assert r_blocked.json()["code"] == "READ_ONLY_MODE_ACTIVE"
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_v17_sqlite_manager_registers_schedules(tmp_path: Path) -> None:
    mgr = SQLiteMetadataManager(db_path=tmp_path / "sched.db")
    await mgr.connect()
    try:
        schedules = await mgr.list_maintenance_schedules()
        ids = {s["job_id"] for s in schedules}
        assert "fundamentals_sync" in ids
        assert "macro_calendar_sync" in ids
    finally:
        await mgr.close()


# ==========================================================================
# Merged from test_macro_calendar_0911.py
# ==========================================================================

def test_localize_calendar_event_midnight_boundary() -> None:
    # 2026-12-18 19:00 UTC == 2026-12-19 03:00 Asia/Shanghai == 2026-12-18 14:00 America/New_York
    ev = {
        "event_key": "fomc_test",
        "event_date": "2026-12-18",
        "event_time_utc": "2026-12-18T19:00:00Z",
    }
    cn = localize_calendar_event(ev, "Asia/Shanghai")
    assert cn["local_date"] == "2026-12-19"
    assert cn["local_time"] == "03:00"

    ny = localize_calendar_event(ev, "America/New_York")
    assert ny["local_date"] == "2026-12-18"
    assert ny["local_time"] == "14:00"


@pytest.mark.asyncio
async def test_macro_calendar_dedup_filters_and_watchlist_only(tmp_path: Path) -> None:
    mgr = SQLiteMetadataManager(db_path=tmp_path / "cal.db")
    await mgr.connect()
    try:
        res1 = await refresh_macro_calendar(mgr)
        res2 = await refresh_macro_calendar(mgr)
        assert res1["status"] == "completed"
        assert res2["upserted_count"] == res1["upserted_count"]

        all_cn = await query_macro_calendar(mgr, tz="Asia/Shanghai")
        assert len(all_cn) >= 6
        keys = [it["event_key"] for it in all_cn]
        assert len(keys) == len(set(keys))

        fomc_cn = [it for it in all_cn if it["event_key"] == "fomc_2026_12_18"]
        assert len(fomc_cn) == 1
        assert fomc_cn[0]["local_date"] == "2026-12-19"
        assert fomc_cn[0]["local_time"] == "03:00"

        fomc_ny = await query_macro_calendar(
            mgr,
            start_date="2026-12-18",
            end_date="2026-12-18",
            tz="America/New_York",
        )
        assert any(it["event_key"] == "fomc_2026_12_18" for it in fomc_ny)

        only_earnings = await query_macro_calendar(mgr, category="earnings")
        assert len(only_earnings) >= 1
        assert all(it["category"] == "earnings" for it in only_earnings)

        empty_wl = await query_macro_calendar(mgr, watchlist_only=True)
        assert empty_wl == []

        await mgr.upsert_watchlist_item("600519.SH")
        wl_events = await query_macro_calendar(mgr, watchlist_only=True)
        assert len(wl_events) >= 1
        assert all(it["symbol"] == "600519.SH" for it in wl_events)
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_news_calendar_rest_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        env="test",
        data_root=tmp_path / "data",
        cache_root=tmp_path / "cache",
    )
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        async def _fake_get_storage() -> Any:
            return storage

        monkeypatch.setattr("api.v1.news.get_storage", _fake_get_storage)
        monkeypatch.setattr("api.v1.market.get_storage", _fake_get_storage)
        monkeypatch.setattr("api.app.get_settings", lambda: settings)
        monkeypatch.setattr("api.auth.get_settings", lambda: settings)

        app = create_app()
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client:
            r_get = await client.get("/api/v1/news/calendar?tz=Asia/Shanghai")
            assert r_get.status_code == 200
            body = r_get.json()
            assert body["total"] >= 6
            assert body["timezone"] == "Asia/Shanghai"

            r_ref = await client.post("/api/v1/news/calendar/refresh")
            assert r_ref.status_code == 200
            assert r_ref.json()["status"] == "completed"
    finally:
        await storage.close()


# ==========================================================================
# Merged from test_qfq_data_view_091.py
# ==========================================================================

def _make_sample_bars(symbol: str, count: int = 80) -> list[MarketBar]:
    base_dt = datetime(2025, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    for i in range(count):
        dt = base_dt + timedelta(days=i)
        # Before day 40 raw close is ~200, post-split (day >= 40) raw close is ~100
        close_px = 200.0 + (i * 0.1) if i < 40 else 100.0 + ((i - 40) * 0.1)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=dt,
                open=close_px,
                high=close_px + 2.0,
                low=close_px - 2.0,
                close=close_px,
                volume=1_000_000.0,
                amount=close_px * 1_000_000.0,
                source_id="test_src",
                data_origin=DataOrigin.REAL_PROVIDER,
            )
        )
    return bars


def test_dataview_qfq_consistency_across_prediction_and_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()

    async def _run() -> None:
        eng = CompositeStorageEngine(root / "data")
        await eng.initialise()
        try:
            bars = _make_sample_bars("600519.SH", count=80)
            await eng.write_bars(bars)
            split_dt = bars[40].ts
            await eng.write_adjustment_events(
                [
                    AdjustmentEvent(
                        symbol="600519.SH",
                        ex_date=split_dt,
                        bonus_ratio=1.0,
                        source_id="test_corp",
                    )
                ]
            )

            view_qfq = await aload_data_view(
                eng, "600519.SH", timeframe=Timeframe.D1, adj_type=AdjustType.QFQ
            )
            assert isinstance(view_qfq, DataView)
            assert view_qfq.adj_type == AdjustType.QFQ
            assert len(view_qfq.bars) == 80
            # Pre-split day 0 close=200 should be adjusted down by 2x to ~100 under QFQ
            assert abs(view_qfq.bars[0].close - 100.0) < 0.05
            # Post-split day 40 stays ~100
            assert abs(view_qfq.bars[40].close - 100.0) < 0.05

            # Prediction endpoint helper MUST receive identical QFQ-adjusted prices
            pred_bars = await _fetch_bars_for_symbol(eng, "600519.SH")
            assert len(pred_bars) == 80
            assert abs(pred_bars[0].close - view_qfq.bars[0].close) < 1e-6
            assert pred_bars[0].adj_type == AdjustType.QFQ
        finally:
            await eng.close()

    try:
        asyncio.run(_run())

        # Verify manifest persists adj_type="qfq"
        models_root = root / "data" / "models"
        staging = models_root / ".staging"
        models_root.mkdir(parents=True, exist_ok=True)
        staging.mkdir(parents=True, exist_ok=True)
        adapter = create_quant_predictor("ridge", horizon=5, models_root=models_root)
        import numpy as np

        rng = np.random.default_rng(7)
        X = rng.normal(size=(60, 4))
        y = rng.normal(scale=0.01, size=60)
        adapter.fit_and_calibrate(
            X=X,
            y=y,
            feature_names=["f1", "f2", "f3", "f4"],
            train_end=datetime(2025, 4, 1, tzinfo=UTC),
            oos_y_true=y,
            oos_y_pred=np.zeros_like(y),
        )
        persisted = persist_quant_adapter_safely(
            adapter=adapter,
            symbol="600519.SH",
            region="CN_A",
            horizon=5,
            feat_names=["f1", "f2", "f3", "f4"],
            metrics={"ic": 0.1},
            train_start=datetime(2025, 1, 2, tzinfo=UTC),
            train_end=datetime(2025, 4, 1, tzinfo=UTC),
            staging_dir=staging,
            models_root=models_root,
            adj_type="qfq",
        )
        art_dir = Path(persisted["artifact_path"])
        manifest = verify_manifest_and_files(art_dir, allowed_root=models_root)
        assert manifest.adj_type == "qfq"
    finally:
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_hotfix_v031.py
# ==========================================================================

_HOTFIX_TOKEN = "hotfix_v031_test_token_1234567890"


def _hotfix_v031__make_bars(symbol: str, count: int = 420) -> list[MarketBar]:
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
    monkeypatch.setenv("MIE_STORAGE_IO_PROFILE", "ssd")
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
        asyncio.run(engine.write_bars(_hotfix_v031__make_bars("000858.SZ", count=30)))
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
    asyncio.run(engine.write_bars(_hotfix_v031__make_bars("600519.SH", count=420)))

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

        # t = 100.4 (+0.4s) -> read-only `/forecast` rapid horizon switching succeeds (200)
        # without being blocked by the 1s compute cooldown (v0.9.8.1 FIX-3)
        now_clock[0] = 100.4
        for hz in (1, 5, 10, 20):
            r_fc = client.get(
                f"/api/v1/prediction/forecast?symbol=600519.SH&horizon={hz}&model_name=naive_drift_baseline",
                headers=headers,
            )
            assert r_fc.status_code == 200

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


# ==========================================================================
# Merged from test_v0105_features.py
# ==========================================================================

@pytest.mark.asyncio
async def test_v17_to_v18_migration_preserves_watchlist_and_adds_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v17.db"
    async with aiosqlite.connect(db_path) as conn:
        for ver, mig in MIGRATIONS:
            if ver <= 17:
                await mig(conn)
        await conn.execute(
            "INSERT INTO watchlist (symbol, note, sort_order, created_at, updated_at) "
            "VALUES ('600519.SH', 'core thesis', 2, "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');"
        )
        await conn.execute("PRAGMA user_version = 17;")
        await conn.commit()

    mgr = SQLiteMetadataManager(db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION == 19
        wl = await mgr.list_watchlist()
        assert len(wl) == 1
        assert wl[0]["symbol"] == "600519.SH"
        assert wl[0]["group_name"] == "observation"
        assert wl[0]["note"] == "core thesis"

        # B-2: multi-group update + reorder
        updated = await mgr.update_watchlist_item_fields(
            "600519.SH", group_name="core", note="updated thesis", sort_order=0
        )
        assert updated is not None
        assert updated["group_name"] == "core"
        assert updated["note"] == "updated thesis"
        groups = await mgr.list_watchlist_groups()
        assert "core" in groups and "observation" in groups and "sector" in groups

        await mgr.upsert_watchlist_item("000001.SZ", note="bank", sort_order=1, group_name="sector")
        count = await mgr.reorder_watchlist_items([
            {"symbol": "000001.SZ", "sort_order": 0, "group_name": "core"},
            {"symbol": "600519.SH", "sort_order": 5},
        ])
        assert count == 2
        core_items = await mgr.list_watchlist(group_name="core")
        assert [it["symbol"] for it in core_items] == ["000001.SZ", "600519.SH"]

        # B-5: chart drawings CRUD
        d1 = await mgr.upsert_chart_drawing(
            symbol="600519.SH",
            timeframe="1d",
            drawing_type="hline",
            points=[{"ts": "2026-01-10", "price": 1500.0}],
            style={"color": "#ef4444"},
            note="resistance",
        )
        d2 = await mgr.upsert_chart_drawing(
            symbol="600519.SH",
            timeframe="1d",
            drawing_type="ruler",
            points=[
                {"ts": "2026-01-01", "price": 1400.0},
                {"ts": "2026-01-10", "price": 1540.0},
            ],
        )
        rows = await mgr.list_chart_drawings("600519.SH", "1d")
        assert len(rows) == 2
        assert {r["drawing_id"] for r in rows} == {d1["drawing_id"], d2["drawing_id"]}
        assert await mgr.delete_chart_drawing(d1["drawing_id"]) is True
        assert len(await mgr.list_chart_drawings("600519.SH", "1d")) == 1
        assert await mgr.clear_chart_drawings("600519.SH", "1d") == 1
        assert await mgr.list_chart_drawings("600519.SH", "1d") == []
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_b1_training_batch_queue_and_cancelling_state(tmp_path: Path) -> None:
    db_path = tmp_path / "b1.db"
    mgr_db = SQLiteMetadataManager(db_path)
    await mgr_db.connect()
    try:
        class _FakeStorage:
            sqlite = mgr_db
            write_epoch = 1

        settings = Settings(data_root=tmp_path / "data", cache_root=tmp_path / "cache")
        tm = TrainingTaskManager(settings=settings, max_queued_tasks=8)

        # Keep _run_task paused on an event so we can inspect queued + running + cancelling
        gate = asyncio.Event()

        async def _slow_fake_run(*, storage: Any, state: Any) -> None:
            async with tm._semaphore:
                if state.cancel_event.is_set():
                    state.status = "cancelled"
                    await tm._persist_state(storage, state)
                    return
                state.status = "running"
                await tm._persist_state(storage, state)
                await gate.wait()
                state.status = "cancelled" if state.cancel_event.is_set() else "completed"
                await tm._persist_state(storage, state)

        tm._run_task = _slow_fake_run  # type: ignore[method-assign]
        batch = await tm.submit_training_batch(
            storage=_FakeStorage(),  # type: ignore[arg-type]
            symbol="600519.SH",
            horizons=[5],
            model_families=["ridge", "lightgbm"],
        )
        assert len(batch) == 2
        assert batch[0]["batch_id"] == batch[1]["batch_id"]
        assert batch[0]["batch_index"] == 1 and batch[1]["batch_index"] == 2
        assert batch[0]["batch_total"] == 2

        await asyncio.sleep(0.05)
        running = await tm.get_task(_FakeStorage(), batch[0]["task_id"])  # type: ignore[arg-type]
        queued = await tm.get_task(_FakeStorage(), batch[1]["task_id"])  # type: ignore[arg-type]
        assert running is not None and running["status"] == "running"
        assert queued is not None and queued["status"] == "queued"

        # Cancel running task -> enters 'cancelling'; cancel queued -> enters 'cancelled'
        c_res = await tm.cancel_batch(_FakeStorage(), batch[0]["batch_id"])  # type: ignore[arg-type]
        status_map = {r["task_id"]: r["status"] for r in c_res}
        assert status_map[batch[0]["task_id"]] == "cancelling"
        assert status_map[batch[1]["task_id"]] == "cancelled"

        gate.set()
        await asyncio.sleep(0.05)
        final_0 = await tm.get_task(_FakeStorage(), batch[0]["task_id"])  # type: ignore[arg-type]
        assert final_0 is not None and final_0["status"] == "cancelled"
        tm.shutdown()
    finally:
        await mgr_db.close()


@pytest.mark.asyncio
async def test_b3_csv_import_dedup_oversell_and_atomic_commit(tmp_path: Path) -> None:
    db_path = tmp_path / "b3.db"
    sqlite = SQLiteMetadataManager(db_path)
    await sqlite.connect()
    try:
        await sqlite.upsert_securities([
            Security(
                symbol="600519.SH",
                name="贵州茅台",
                market=Market.CN_A,
                asset_type=AssetType.STOCK,
                currency="CNY",
            ),
        ])

        class _FakeStorage:
            def __init__(self, sq: SQLiteMetadataManager) -> None:
                self.sqlite = sq

            async def get_security(self, symbol: str) -> Security | None:
                return await self.sqlite.get_security(symbol)

            async def aread_tail_batch(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
                return {}

        engine = PortfolioLedgerEngine(_FakeStorage(sqlite))
        acct = await engine.create_account(
            PortfolioAccountCreateRequest(
                name="Import Test", base_currency="CNY", initial_cash="100000.00"
            )
        )

        csv_text = "\n".join([
            "成交日期,证券代码,买卖方向,成交均价,成交数量,手续费,成交编号",
            "2026-01-05,600519.SH,买入,100.00,100,5.00,ORD001",
            "2026-01-05,600519.SH,买入,100.00,100,5.00,ORD001",  # duplicate!
            "2026-01-06,600519.SH,卖出,110.00,50,5.00,ORD002",
        ])
        headers, rows = parse_tabular_content(filename="broker.csv", csv_text=csv_text)
        mapping = detect_field_mapping(headers)
        assert mapping["symbol"] == "证券代码"
        assert mapping["external_id"] == "成交编号"

        prev = await preview_or_commit_trade_import(
            engine, account_id=acct.account_id, rows=rows, mapping=mapping, commit=False
        )
        assert prev["valid_count"] == 2
        assert prev["duplicate_count"] == 1
        assert prev["replay_ok"] is True
        assert prev["committed"] is False
        assert len(await sqlite.list_portfolio_trades(account_id=acct.account_id)) == 0

        comm = await preview_or_commit_trade_import(
            engine, account_id=acct.account_id, rows=rows, mapping=mapping, commit=True
        )
        assert comm["committed"] is True
        assert comm["imported_count"] == 2
        assert len(await sqlite.list_portfolio_trades(account_id=acct.account_id)) == 2

        # Oversell dry-run replay must reject
        bad_csv = "\n".join([
            "date,symbol,type,price,qty,fee",
            "2026-01-07,600519.SH,SELL,120.00,500,5.00",
        ])
        b_headers, b_rows = parse_tabular_content(filename="bad.csv", csv_text=bad_csv)
        b_map = detect_field_mapping(b_headers)
        bad_prev = await preview_or_commit_trade_import(
            engine, account_id=acct.account_id, rows=b_rows, mapping=b_map, commit=False
        )
        assert bad_prev["replay_ok"] is False
        assert bad_prev["replay_error"] is not None
    finally:
        await sqlite.close()


@pytest.mark.asyncio
async def test_b4_webhook_default_off_vault_and_indicator_alerts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    real_getaddrinfo = socket.getaddrinfo

    def _fake_getaddrinfo(host: object, port: object, *args: object, **kwargs: object) -> object:
        if str(host) == "oapi.dingtalk.com":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))
            ]
        return real_getaddrinfo(host, port, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    settings = Settings(data_root=tmp_path / "data", cache_root=tmp_path / "cache")

    # Default strictly disabled (local-first privacy red line)
    default_cfg = load_webhook_config(settings)
    assert default_cfg["enabled"] is False
    res_wh = send_webhook_message_sync(title="t", message="m", settings=settings)
    assert res_wh["skipped"] == "disabled"

    # Saved URL/secret must be encrypted as $vault_ref on disk
    pub = save_webhook_config(
        {
            "enabled": False,
            "channel": "dingtalk",
            "url": "https://oapi.dingtalk.com/robot/send?access_token=SECRET1234567890",
            "secret": "SEC_SUPER_SECRET_KEY",
        },
        settings=settings,
    )
    assert pub["enabled"] is False
    assert pub["has_url"] is True and pub["has_secret"] is True
    assert "SECRET1234567890" not in pub["url_preview"]
    wh_file = settings.cache_root / "runtime" / "alert_webhook.json"
    raw_disk = json.loads(wh_file.read_text("utf-8"))
    assert "$vault_ref" in raw_disk["url"]
    assert "$vault_ref" in raw_disk["secret"]
    assert get_public_webhook_config(settings)["has_url"] is True

    # Indicator rule evaluation (RSI overbought on strong uptrend)
    db_path = tmp_path / "b4.db"
    sqlite = SQLiteMetadataManager(db_path)
    await sqlite.connect()
    try:
        start = datetime.now(UTC) - timedelta(days=60)
        dates = [start + timedelta(days=i) for i in range(40)]
        closes = [100.0 + i * 2.5 for i in range(40)]
        bars_df = pl.DataFrame({
            "ts": dates,
            "open": [c - 0.5 for c in closes],
            "high": [c + 1.0 for c in closes],
            "low": [c - 1.0 for c in closes],
            "close": closes,
            "volume": [100000.0] * 40,
        })

        class _FakeStorage:
            def __init__(self, sq: SQLiteMetadataManager) -> None:
                self.sqlite = sq

            async def read_bars(self, *args: Any, **kwargs: Any) -> pl.DataFrame:
                return bars_df

        await sqlite.create_alert_rule(
            rule_id="r_ind_1",
            symbol="600519.SH",
            rule_type="indicator_signal",
            params={"condition": "rsi_overbought", "threshold": 70.0},
            cooldown_minutes=0,
        )
        engine = AlertEngine(_FakeStorage(sqlite))
        events = await engine.evaluate_for_symbols(["600519.SH"])
        assert len(events) == 1
        assert events[0]["rule_type"] == "indicator_signal"
        assert "RSI14=" in str(events[0]["observed_value"])
    finally:
        await sqlite.close()

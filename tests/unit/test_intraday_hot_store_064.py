"""
tests/unit/test_intraday_hot_store_064.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit & API tests for 0.6.4 HDD-friendly `IntradayHotStore`:
- Dedicated `data/parquet/intraday/{timeframe}/{symbol}.parquet` ZSTD sorted by `ts`
- Complete physical isolation from daily `cold/` and daily `hot/`
- Trading-day sliding window trimming (5m: retention_days, 1m: retention_1m_days)
- LRU symbol quota & soft MB quota eviction (`read_bars` updates mtime)
- Serialization through `SequentialWriteQueue`
- `POST /api/v1/storage/intraday/prune` & `GET /api/v1/system/storage/stats`
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
import api.v1.system as system_module
from api.app import create_app
from config.settings import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine
from storage.intraday_store import IntradayHotStore


def _make_bars(
    symbol: str,
    timeframe: Timeframe,
    days_ago_list: list[int],
    bars_per_day: int = 4,
    anchor: datetime | None = None,
) -> list[MarketBar]:
    base_now = anchor or datetime(2026, 4, 15, 6, 0, tzinfo=UTC)
    out: list[MarketBar] = []
    for d_ago in days_ago_list:
        day_dt = base_now - timedelta(days=d_ago)
        for i in range(bars_per_day):
            ts = day_dt + timedelta(minutes=5 * i)
            price = 100.0 + d_ago + i * 0.2
            out.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=timeframe,
                    adj_type=AdjustType.NONE,
                    ts=ts,
                    open=price,
                    high=price + 0.5,
                    low=price - 0.3,
                    close=price + 0.1,
                    volume=1000.0 + i * 100,
                    amount=(price + 0.1) * (1000.0 + i * 100),
                    source_id="test_intraday",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    source_interface="unit_test",
                )
            )
    return out


def test_intraday_hot_store_sliding_window_and_lru_eviction(tmp_path: Path) -> None:
    store = IntradayHotStore(
        intraday_dir=tmp_path / "intraday",
        retention_days=3,
        retention_1m_days=2,
        max_symbols=2,
        max_total_mb=10,
    )

    # 1. Write 5m bars spanning 5 distinct trading days; sliding window keeps latest 3 trading days
    bars_5m = _make_bars("600519.SH", Timeframe.M5, [10, 6, 4, 2, 1], bars_per_day=3)
    written = store.write_bars(bars_5m)
    assert written == 15

    fpath = store.get_symbol_path("600519.SH", Timeframe.M5)
    assert fpath.is_file()
    df_5m = store.read_bars("600519.SH", Timeframe.M5)
    assert len(df_5m) == 9  # Latest 3 distinct days x 3 bars
    assert df_5m["ts"].is_sorted()

    # 2. Write 1m bars spanning 4 days; retention_1m_days=2 keeps only 2 trading days
    bars_1m = _make_bars("00700.HK", Timeframe.M1, [8, 5, 2, 1], bars_per_day=2)
    store.write_bars(bars_1m)
    df_1m = store.read_bars("00700.HK", Timeframe.M1)
    assert len(df_1m) == 4

    # 3. Touch 600519.SH via read_bars (newer than 00700.HK), then write 3rd symbol AAPL.US
    p_600 = store.get_symbol_path("600519.SH", Timeframe.M5)
    p_007 = store.get_symbol_path("00700.HK", Timeframe.M1)
    now_t = time.time()
    os.utime(p_007, (now_t - 200, now_t - 200))
    os.utime(p_600, (now_t - 50, now_t - 50))
    store.read_bars("600519.SH", Timeframe.M5)  # bumps 600519.SH mtime to now

    store.write_bars(_make_bars("AAPL.US", Timeframe.M15, [2, 1], bars_per_day=2))
    stats = store.get_stats()
    # max_symbols=2 -> oldest 00700.HK evicted, 600519.SH & AAPL.US retained
    assert stats["symbol_count"] == 2
    assert set(stats["symbols"]) == {"600519.SH", "AAPL.US"}
    assert not p_007.exists()


def test_intraday_prune_api_and_storage_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    monkeypatch.setenv("MIE_STORAGE_INTRADAY_RETENTION_DAYS", "3")
    get_settings.cache_clear()
    market_module._storage_engine = None
    system_module._storage_engine = None  # type: ignore[attr-defined]

    async def _populate() -> None:
        eng = CompositeStorageEngine(data_root=tmp_path / "data")
        await eng.initialise()
        # Daily bars go to daily hot/cold; intraday bars go strictly to data/parquet/intraday
        daily_bars = [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 4, 10, tzinfo=UTC),
                open=1500.0,
                high=1510.0,
                low=1490.0,
                close=1505.0,
                volume=10000.0,
                amount=15050000.0,
                source_id="test_daily",
                data_origin=DataOrigin.REAL_PROVIDER,
            )
        ]
        await eng.write_bars(daily_bars)

        old_anchor = datetime.now(UTC) - timedelta(days=90)
        old_intraday = _make_bars(
            "AAPL.US", Timeframe.M5, [1, 0], bars_per_day=2, anchor=old_anchor
        )
        await eng.write_bars(old_intraday)

        fresh_intraday = _make_bars(
            "00700.HK", Timeframe.M15, [1, 0], bars_per_day=2, anchor=datetime.now(UTC)
        )
        await eng.write_bars(fresh_intraday)
        await eng.close()

    asyncio.run(_populate())

    intraday_root = tmp_path / "data" / "parquet" / "intraday"
    assert (intraday_root / "5m" / "AAPL.US.parquet").is_file()
    assert (intraday_root / "15m" / "00700.HK.parquet").is_file()
    # Daily files must not enter intraday dir and vice versa
    assert not list((tmp_path / "data" / "parquet" / "cold").rglob("*5m*"))

    app = create_app()
    try:
        with TestClient(app) as client:
            stats_before = client.get("/api/v1/system/storage/stats").json()
            assert stats_before["intraday"]["file_count"] == 2
            assert stats_before["intraday"]["symbol_count"] == 2
            assert stats_before["intraday"]["retention_days"] == 3

            prune_res = client.post("/api/v1/storage/intraday/prune").json()
            assert prune_res["status"] == "completed"
            assert prune_res["deleted_files"] >= 1
            assert prune_res["remaining_files"] == 1

            stats_after = client.get("/api/v1/system/storage/stats").json()
            assert stats_after["intraday"]["file_count"] == 1
            assert stats_after["intraday"]["symbols"] == ["00700.HK"]
    finally:
        market_module._storage_engine = None
        get_settings.cache_clear()

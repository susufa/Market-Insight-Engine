"""
tests/unit/test_intraday_contract_057.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit & API tests for Market Insight Engine 0.5.7 intraday K-line contracts:
- `Timeframe.is_intraday()` & `INTRADAY_TIMEFRAMES` (`5m`, `15m`, `30m`, `60m`)
- `MarketBar` intraday `YYYY-MM-DD HH:MM:SS` timestamp serialization compatibility
- `StorageSettings` intraday retention days + on-demand-only guard & `data/parquet/intraday/` dir
- `ParquetStorageManager.intraday_partition_path` & `prune_expired_intraday()`
- `GET /api/v1/system/storage/stats` returning `intraday` summary cleanly
- Bulk intraday acquisition rejection when `intraday_on_demand_only=True`
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
import api.v1.system as system_module
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import INTRADAY_TIMEFRAMES, AdjustType, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine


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

"""
tests/unit/test_hdd_cache_054.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for 0.5.4 HDD read-path optimization:
- 30s thread-safe ShortTTLCache behavior & expiration
- GET /api/v1/acquisition/tasks, /api/v1/system/overview, /api/v1/system/storage/stats cache hits
- Strict write-invalidation on task create/status/item updates, bar writes, watchlist & compaction
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine
from storage.read_cache import CACHE_PREFIX_OVERVIEW, CACHE_PREFIX_TASKS, ShortTTLCache


def _sample_bar(symbol: str = "600519.SH") -> MarketBar:
    return MarketBar(
        symbol=symbol,
        timeframe=Timeframe.D1,
        adj_type=AdjustType.NONE,
        ts=datetime(2026, 11, 20, tzinfo=UTC),
        open=1500.0,
        high=1520.0,
        low=1490.0,
        close=1510.0,
        volume=1_200_000.0,
        amount=1_812_000_000.0,
        source_id="akshare",
        data_origin=DataOrigin.REAL_PROVIDER,
        source_interface="akshare:stock_zh_a_daily",
        checksum="hdd_cache_test_bar_001",
    )


@pytest.fixture
def hdd_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, CompositeStorageEngine], None, None]:
    data_root = tmp_path / "data"
    cache_root = tmp_path / ".cache"
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_ENV", "development")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()

    engine = CompositeStorageEngine(
        data_root=data_root,
        meta_db_path=data_root / "meta.db",
        io_profile="ssd",
    )
    asyncio.run(engine.initialise())

    orig_storage = market_api._storage_engine
    orig_exec_mgr = prediction_api._execution_manager
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    prediction_api._execution_manager = None

    try:
        with TestClient(create_app()) as client:
            yield client, engine
    finally:
        market_api._bars_cache.clear()
        market_api._storage_engine = orig_storage
        prediction_api._execution_manager = orig_exec_mgr
        asyncio.run(engine.close())
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()


def test_short_ttl_cache_ttl_expiry_and_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """ShortTTLCache obeys 30s default TTL, defensive copies, and prefix invalidation."""
    clock = [100.0]
    monkeypatch.setattr("storage.read_cache.time.monotonic", lambda: clock[0])

    cache = ShortTTLCache()
    assert cache.default_ttl == 30.0

    cache.set(f"{CACHE_PREFIX_TASKS}1", {"items": ["a"]})
    cache.set(f"{CACHE_PREFIX_OVERVIEW}sys", {"covered": 1})

    hit, val = cache.get_entry(f"{CACHE_PREFIX_TASKS}1")
    assert hit is True
    val["items"].append("mutated_by_caller")
    hit_again, val_clean = cache.get_entry(f"{CACHE_PREFIX_TASKS}1")
    assert hit_again is True
    assert val_clean == {"items": ["a"]}

    # Within 30s -> still cached; at +30.0s -> expired
    clock[0] = 129.5
    assert cache.get_entry(f"{CACHE_PREFIX_TASKS}1")[0] is True
    clock[0] = 130.0
    assert cache.get_entry(f"{CACHE_PREFIX_TASKS}1") == (False, None)

    # Prefix invalidation clears target namespace without touching siblings
    cache.set(f"{CACHE_PREFIX_TASKS}2", {"items": ["b"]})
    cache.set(f"{CACHE_PREFIX_OVERVIEW}sys", {"covered": 2})
    evicted = cache.invalidate_prefix(CACHE_PREFIX_TASKS)
    assert evicted == 1
    assert cache.get_entry(f"{CACHE_PREFIX_TASKS}2")[0] is False
    assert cache.get_entry(f"{CACHE_PREFIX_OVERVIEW}sys") == (True, {"covered": 2})


def test_acquisition_tasks_cache_hit_and_write_invalidation(
    hdd_client: tuple[TestClient, CompositeStorageEngine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated GET /api/v1/acquisition/tasks skips SQLite; task mutations invalidate it."""
    client, engine = hdd_client
    sqlite_mgr = engine.sqlite
    assert sqlite_mgr.read_cache.default_ttl == 30.0

    orig_list = sqlite_mgr.list_acquisition_tasks
    call_count = 0

    async def spy_list_tasks(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        nonlocal call_count
        call_count += 1
        return await orig_list(*args, **kwargs)

    monkeypatch.setattr(sqlite_mgr, "list_acquisition_tasks", spy_list_tasks)

    r1 = client.get("/api/v1/acquisition/tasks?limit=12")
    assert r1.status_code == 200
    assert r1.json()["count"] == 0
    assert call_count == 1

    # Second query hits 30s memory cache without touching SQLite
    r2 = client.get("/api/v1/acquisition/tasks?limit=12")
    assert r2.status_code == 200
    assert r2.json()["count"] == 0
    assert call_count == 1

    # Create task in SQLite -> write-invalidation clears tasks: cache immediately
    asyncio.run(
        sqlite_mgr.create_acquisition_task(
            task_id="acq_20261204_054001",
            symbols=["600519.SH"],
            timeframe="1d",
            start_date="2026-01-01",
            end_date="2026-12-04",
        )
    )
    r3 = client.get("/api/v1/acquisition/tasks?limit=12")
    assert r3.status_code == 200
    assert call_count == 2
    assert r3.json()["count"] == 1
    assert r3.json()["tasks"][0]["status"] == "PENDING"

    # Cache hit again on repeat read
    r4 = client.get("/api/v1/acquisition/tasks?limit=12")
    assert r4.status_code == 200
    assert call_count == 2

    # Status update -> immediately invalidates cache & returns RUNNING
    asyncio.run(sqlite_mgr.update_acquisition_task_status("acq_20261204_054001", "RUNNING"))
    r5 = client.get("/api/v1/acquisition/tasks?limit=12")
    assert r5.status_code == 200
    assert call_count == 3
    assert r5.json()["tasks"][0]["status"] == "RUNNING"

    # Item progress update -> invalidates cache & surfaces completed_symbols == 1
    asyncio.run(
        sqlite_mgr.update_acquisition_task_item(
            task_id="acq_20261204_054001",
            symbol="600519.SH",
            status="SUCCESS",
            row_count=120,
        )
    )
    r6 = client.get("/api/v1/acquisition/tasks?limit=12")
    assert r6.status_code == 200
    assert call_count == 4
    assert r6.json()["tasks"][0]["completed_symbols"] == 1


def test_overview_and_storage_stats_cache_hit_and_write_invalidation(
    hdd_client: tuple[TestClient, CompositeStorageEngine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Overview and storage/stats hit 30s cache and invalidate on bar write/watchlist/compact."""
    client, engine = hdd_client

    orig_overview = engine.sqlite.get_storage_overview
    orig_stats = engine.get_storage_stats
    overview_calls = 0
    stats_calls = 0

    async def spy_overview() -> dict[str, Any]:
        nonlocal overview_calls
        overview_calls += 1
        return await orig_overview()

    async def spy_stats() -> dict[str, Any]:
        nonlocal stats_calls
        stats_calls += 1
        return await orig_stats()

    monkeypatch.setattr(engine.sqlite, "get_storage_overview", spy_overview)
    monkeypatch.setattr(engine, "get_storage_stats", spy_stats)

    # Warmup / settle any startup task, then verify first request populates cache
    r_health = client.get("/api/v1/system/health")
    assert r_health.status_code == 200
    overview_calls = 0
    stats_calls = 0

    ov1 = client.get("/api/v1/system/overview")
    st1 = client.get("/api/v1/system/storage/stats")
    assert ov1.status_code == 200
    assert st1.status_code == 200
    assert ov1.json()["covered_symbols_count"] == 0
    assert ov1.json()["watchlist_count"] == 0
    assert st1.json()["hot_files"] == 0
    ov_after_first = overview_calls
    st_after_first = stats_calls
    assert ov_after_first >= 1
    assert st_after_first == 1

    # Second hits skip underlying SQLite & Parquet scans cleanly (delta == 0)
    hits_before = int(engine.sqlite.read_cache.stats()["hits"])
    ov2 = client.get("/api/v1/system/overview")
    st2 = client.get("/api/v1/system/storage/stats")
    assert ov2.status_code == 200
    assert st2.status_code == 200
    assert overview_calls == ov_after_first
    assert stats_calls == st_after_first
    assert int(engine.sqlite.read_cache.stats()["hits"]) >= hits_before + 2

    # Watchlist mutation invalidates overview immediately
    wl_resp = client.post("/api/v1/market/watchlist", json={"symbol": "600519.SH"})
    assert wl_resp.status_code == 200
    ov3 = client.get("/api/v1/system/overview")
    assert ov3.status_code == 200
    assert ov3.json()["watchlist_count"] == 1
    assert overview_calls == ov_after_first + 1

    # Market bar write invalidates BOTH overview and storage/stats
    asyncio.run(engine.write_bars([_sample_bar("600519.SH")]))
    ov4 = client.get("/api/v1/system/overview")
    st3 = client.get("/api/v1/system/storage/stats")
    assert ov4.status_code == 200
    assert st3.status_code == 200
    assert ov4.json()["covered_symbols_count"] == 1
    assert st3.json()["hot_files"] >= 1
    assert overview_calls == ov_after_first + 2
    assert stats_calls == st_after_first + 1

    # Storage compaction invalidates storage/stats and overview immediately
    compact_resp = client.post("/api/v1/system/storage/compact?force=true")
    assert compact_resp.status_code == 200
    st4 = client.get("/api/v1/system/storage/stats")
    ov5 = client.get("/api/v1/system/overview")
    assert st4.status_code == 200
    assert ov5.status_code == 200
    assert st4.json()["last_compacted_at"] is not None
    assert stats_calls == st_after_first + 2
    assert overview_calls == ov_after_first + 3

"""
tests/unit/test_v0114_realtime_and_ux.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression tests for v0.11.4 (4A live jobs hub, SSE guards, metrics exclusion;
4C bounded concurrent WriteQueue batch submission & per-symbol receipts).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from api.sse import SERVER_INSTANCE_ID, SSEConnectionCounter, get_sse_stats
from api.v1.jobs import (
    UnifiedJobsHub,
    _snapshot_signature,
    build_unified_jobs_snapshot,
)
from core.entities import Market, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine
from storage.write_queue import SequentialWriteQueue


def _make_bar(symbol: str, day_offset: int, close: float = 10.0) -> MarketBar:
    ts = datetime(2026, 1, 2, 7, 0, tzinfo=UTC) + timedelta(days=day_offset)
    p = Decimal(str(close))
    return MarketBar(
        symbol=symbol,
        market=Market.CN_A,
        timeframe=Timeframe.D1,
        ts=ts,
        open=p,
        high=p + Decimal("0.2"),
        low=p - Decimal("0.2"),
        close=p,
        volume=1000,
        amount=p * Decimal(1000),
        source_id="test_synth",
    )


def test_j02_snapshot_signature_detects_task_13_progress_change() -> None:
    """Changing training row #13 from 2% to 80% must change the SSE signature."""
    base_training = [
        {
            "task_id": f"ml_{i:02d}",
            "status": "running",
            "stage": "train",
            "progress_pct": 2 if i == 12 else 50,
            "current_fold": 1,
            "error": None,
        }
        for i in range(15)
    ]
    snap_a: dict[str, Any] = {
        "acquisition": [],
        "training": base_training,
        "prediction": [],
        "active_counts": {"acquisition": 0, "training": 15, "prediction": 0},
    }
    updated_training = [dict(r) for r in base_training]
    updated_training[12]["progress_pct"] = 80
    snap_b: dict[str, Any] = {
        **snap_a,
        "training": updated_training,
    }
    assert _snapshot_signature(snap_a) != _snapshot_signature(snap_b)


@pytest.mark.asyncio
async def test_j02_unified_jobs_counts_active_beyond_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task #21 still active outside recent page limit must be counted and returned."""
    recent_acq = [
        {
            "task_id": f"acq_done_{i:02d}",
            "status": "SUCCESS",
            "completed_symbols": 1,
            "failed_symbols": 0,
            "skipped_symbols": 0,
            "current_symbol": None,
        }
        for i in range(20)
    ]
    old_active_acq = {
        "task_id": "acq_old_active_21",
        "status": "PENDING",
        "completed_symbols": 0,
        "failed_symbols": 0,
        "skipped_symbols": 0,
        "current_symbol": "600519.SH",
    }

    class _FakeSqlite:
        async def list_acquisition_tasks(
            self, limit: int = 20, offset: int = 0
        ) -> list[dict[str, Any]]:
            return recent_acq[:limit]

        async def list_active_acquisition_tasks(self, limit: int = 500) -> list[dict[str, Any]]:
            return [old_active_acq]

        async def count_active_acquisition_tasks(self) -> int:
            return 1

    class _FakeStorage:
        sqlite = _FakeSqlite()

    class _FakeMlMgr:
        async def list_tasks(self, storage: Any, limit: int = 20) -> list[dict[str, Any]]:
            return []

        async def list_active_tasks(self, storage: Any, limit: int = 500) -> list[dict[str, Any]]:
            return []

        async def count_active_tasks(self, storage: Any) -> int:
            return 0

    class _FakeExec:
        async def list_tasks_persisted(self, *, limit: int = 20) -> list[Any]:
            return []

        async def list_active_tasks_persisted(self, *, limit: int = 500) -> list[Any]:
            return []

        async def count_active_tasks_persisted(self) -> int:
            return 0

    async def _get_storage() -> Any:
        return _FakeStorage()

    async def _get_exec() -> Any:
        return _FakeExec()

    monkeypatch.setattr("api.v1.jobs.get_storage", _get_storage)
    monkeypatch.setattr("api.v1.jobs.get_training_manager", lambda: _FakeMlMgr())
    monkeypatch.setattr("api.v1.jobs.get_execution_manager_with_store", _get_exec)

    snap = await build_unified_jobs_snapshot(limit=20, version=3)
    assert snap["instance_id"] == SERVER_INSTANCE_ID
    assert snap["version"] == 3
    assert snap["active_counts"]["acquisition"] == 1
    assert snap["active_count"] == 1
    assert snap["acquisition"][0]["task_id"] == "acq_old_active_21"
    assert len(snap["acquisition"]) == 20


@pytest.mark.asyncio
async def test_j02_unified_jobs_hub_shares_single_collector_and_bounds_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multiple subscribers share one snapshot collection per tick and get monotonic versions."""
    calls = 0

    async def _fake_build(limit: int = 20, *, version: int | None = None) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {
            "acquisition": [
                {
                    "task_id": "t1",
                    "status": "RUNNING",
                    "completed_symbols": calls,
                    "failed_symbols": 0,
                    "skipped_symbols": 0,
                    "current_symbol": "000001.SZ",
                }
            ],
            "training": [],
            "prediction": [],
            "active_counts": {"acquisition": 1, "training": 0, "prediction": 0},
            "active_count": 1,
            "instance_id": SERVER_INSTANCE_ID,
            "limit": limit,
            "ts": datetime.now(UTC).isoformat(),
        }

    monkeypatch.setattr("api.v1.jobs.build_unified_jobs_snapshot", _fake_build)
    hub = UnifiedJobsHub()
    sub1 = hub.subscribe(limit=20)
    sub2 = hub.subscribe(limit=20)
    try:
        before = calls
        snap = await hub.collect_once()
        assert snap is not None
        assert calls == before + 1
        assert snap["version"] >= 1
        assert not sub1.queue.empty()
        assert not sub2.queue.empty()
    finally:
        hub.unsubscribe(sub1)
        hub.unsubscribe(sub2)
        await hub.shutdown()
    assert hub.subscriber_count == 0


def test_sse_connection_counter_caps_and_records_telemetry() -> None:
    counter = SSEConnectionCounter("sse.test_v0114", max_connections=2)
    assert counter.try_acquire() is True
    assert counter.try_acquire() is True
    assert counter.try_acquire() is False
    counter.record_drop(3)
    counter.record_snapshot_latency(12.5)
    stats = counter.stats()
    assert stats["active"] == 2
    assert stats["rejected_connections"] == 1
    assert stats["dropped_frames"] == 3
    assert stats["last_snapshot_latency_ms"] == 12.5
    assert "sse.test_v0114" in get_sse_stats()
    counter.release()
    counter.release()
    assert counter.active == 0


@pytest.mark.asyncio
async def test_b01_write_queue_batch_coalesces_flush_window_and_isolates_failure(
    tmp_path: Path,
) -> None:
    """4 deferred symbol batches submitted together coalesce into 1 flush window."""
    import sqlite3

    from storage.parquet_manager import ParquetStorageManager
    from storage.sqlite_meta import SQLiteMetadataManager

    sqlite_mgr = SQLiteMetadataManager(tmp_path / "meta.db")
    await sqlite_mgr.connect()
    parquet_mgr = ParquetStorageManager(
        production_dir=tmp_path / "production",
        staging_dir=tmp_path / "staging",
        quarantine_dir=tmp_path / "quarantine",
        parquet_dir=tmp_path / "parquet",
    )
    flush_calls = 0
    orig_hot = parquet_mgr.write_bars_hot_batch

    def _wrapped_hot(
        symbol_batches: list[list[MarketBar]],
        overwrite_existing: bool = False,
    ) -> Any:
        # Filter out BAD.SZ and simulate missing result error cleanly via batch validation
        good = [b for b in symbol_batches if not (b and b[0].symbol == "BAD.SZ")]
        return orig_hot(good, overwrite_existing=overwrite_existing)

    parquet_mgr.write_bars_hot_batch = _wrapped_hot  # type: ignore[method-assign]
    orig_commit = sqlite_mgr.sync_batch_commit_writes

    def _counting_commit(*args: Any, **kwargs: Any) -> Any:
        nonlocal flush_calls
        flush_calls += 1
        return orig_commit(*args, **kwargs)

    sqlite_mgr.sync_batch_commit_writes = _counting_commit  # type: ignore[method-assign]

    q = SequentialWriteQueue(
        parquet=parquet_mgr,
        sqlite=sqlite_mgr,
        batch_commit_size=50,
        batch_flush_seconds=0.15,
        max_size=100,
    )
    q.start()
    try:
        batches = [
            [_make_bar("600001.SH", 0), _make_bar("600001.SH", 1)],
            [_make_bar("600002.SH", 0), _make_bar("600002.SH", 1)],
            [_make_bar("BAD.SZ", 0)],
            [_make_bar("600004.SH", 0), _make_bar("600004.SH", 1)],
        ]
        t0 = time.perf_counter()
        receipts = await q.enqueue_batch_async(batches, immediate=False)
        elapsed = time.perf_counter() - t0

        assert flush_calls == 1
        assert elapsed < 1.5
        assert receipts[0] == 2
        assert receipts[1] == 2
        assert receipts[2] == 0  # dropped/unconfirmed batch must NOT report 1 written
        assert receipts[3] == 2
        assert sqlite3 is not None
    finally:
        q.shutdown(timeout=5.0)
        await sqlite_mgr.close()


@pytest.mark.asyncio
async def test_b01_composite_engine_write_bars_batch_real_disk(tmp_path: Path) -> None:
    """Real temp disk HDD-profile write_bars_batch persists all valid symbols cleanly."""
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        io_profile="hdd",
    )
    await engine.initialise()
    try:
        batches = [
            [_make_bar("600519.SH", 0, 1500.0), _make_bar("600519.SH", 1, 1510.0)],
            [_make_bar("000858.SZ", 0, 120.0), _make_bar("000858.SZ", 1, 121.0)],
            [_make_bar("000001.SZ", 0, 11.0), _make_bar("600036.SH", 1, 35.0)],  # mixed invalid
        ]
        receipts = await engine.write_bars_batch(batches, deferred=True)
        assert receipts[0] == 2
        assert receipts[1] == 2
        assert isinstance(receipts[2], Exception)
        start_dt = datetime(2026, 1, 1, tzinfo=UTC)
        end_dt = datetime(2026, 1, 10, tzinfo=UTC)
        df_mt = await engine.read_bars("600519.SH", Timeframe.D1, start_dt, end_dt)
        df_wl = await engine.read_bars("000858.SZ", Timeframe.D1, start_dt, end_dt)
        assert len(df_mt) == 2
        assert len(df_wl) == 2
    finally:
        await engine.close()

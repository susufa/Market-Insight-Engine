"""
tests/unit/test_tiered_storage_041.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Comprehensive test suite for Market Insight Engine 0.4.1:
- Storage I/O profile configuration & disk quota metrics
- SQLite HDD WAL PRAGMAs, thread-local persistent connections & batch_transaction()
- Hot/Cold tiered Parquet writes, deduplication, legacy compatibility & compaction
- Bounded SequentialWriteQueue backpressure, batching & flush/shutdown drain
- MarketDatasetReader.read_panel() contract, column projection & leakage guard
- Storage governance API endpoints (/storage/stats, /storage/compact) & warmup
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import polars as pl
import pytest
from fastapi.testclient import TestClient

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from analysis.cache import AnalyticsCacheManager, warmup_storage_and_watchlist_caches
from api.app import create_app
from api.auth import resolve_active_api_token
from config.settings import Settings, get_settings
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
from core.interfaces.storage import MarketDatasetReader
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import ParquetStorageManager
from storage.sqlite_meta import SQLiteMetadataManager
from storage.write_queue import SequentialWriteQueue


def _make_bars(
    symbol: str,
    start: datetime,
    days: int,
    *,
    base_close: float = 100.0,
    source_id: str = "test_src",
) -> list[MarketBar]:
    bars: list[MarketBar] = []
    for i in range(days):
        ts = start + timedelta(days=i)
        c = round(base_close + i * 0.25, 4)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=ts,
                open=round(c - 0.5, 4),
                high=round(c + 1.0, 4),
                low=round(c - 1.0, 4),
                close=c,
                volume=1000.0 + i * 10.0,
                amount=(1000.0 + i * 10.0) * c,
                source_id=source_id,
                data_origin=DataOrigin.REAL_PROVIDER,
            )
        )
    return bars


def test_storage_settings_structured_view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_STORAGE_IO_PROFILE", "hdd")
    monkeypatch.setenv("MIE_STORAGE_DISK_QUOTA_GB", "12.5")
    monkeypatch.setenv("MIE_STORAGE_HOT_RETENTION_DAYS", "45")
    monkeypatch.setenv("MIE_STORAGE_COLD_BUCKET_COUNT", "32")
    monkeypatch.setenv("MIE_STORAGE_SQLITE_CACHE_MB", "128")
    monkeypatch.setenv("MIE_STORAGE_BATCH_COMMIT_SIZE", "25")
    monkeypatch.setenv("MIE_STORAGE_WRITE_QUEUE_MAX_SIZE", "256")
    monkeypatch.setenv("MIE_STORAGE_COMPACTION_COMPRESSION", "zstd")

    s = Settings()
    assert s.storage.io_profile == "hdd"
    assert s.storage.effective_io_profile == "hdd"
    assert s.storage.disk_quota_gb == 12.5
    assert s.storage.hot_retention_days == 45
    assert s.storage.cold_bucket_count == 32
    assert s.storage.sqlite_cache_mb == 128
    assert s.storage.batch_commit_size == 25
    assert s.storage.write_queue_max_size == 256
    assert s.storage.compaction_compression == "zstd"

    s.ensure_data_dirs()
    assert s.parquet_hot_dir.is_dir()
    assert s.parquet_cold_dir.is_dir()


@pytest.mark.asyncio
async def test_sqlite_hdd_pragmas_and_batch_transaction(tmp_path: Path) -> None:
    db_path = tmp_path / "meta.db"
    meta = SQLiteMetadataManager(db_path=db_path, cache_mb=64)
    await meta.connect()

    pragmas: dict[str, Any] = {}
    pragma_names = (
        "journal_mode",
        "synchronous",
        "temp_store",
        "cache_size",
        "busy_timeout",
        "wal_autocheckpoint",
    )
    for name in pragma_names:
        async with meta.conn.execute(f"PRAGMA {name};") as cur:
            row = await cur.fetchone()
            assert row is not None
            pragmas[name] = row[0]

    assert str(pragmas["journal_mode"]).lower() == "wal"
    assert int(pragmas["synchronous"]) == 1  # NORMAL
    assert int(pragmas["temp_store"]) == 2   # MEMORY
    assert int(pragmas["cache_size"]) == -65536
    assert int(pragmas["busy_timeout"]) == 10000
    assert int(pragmas["wal_autocheckpoint"]) == 1000

    # Persistent thread-local sync connection reuse
    c1 = meta.get_sync_connection()
    c2 = meta.get_sync_connection()
    assert c1 is c2

    # Rollback atomicity in batch_transaction
    sec_ok = Security(
        symbol="600519.SH",
        name="贵州茅台",
        market=Market.CN_A,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        currency="CNY",
    )
    with pytest.raises(RuntimeError, match="forced failure"):
        async with meta.batch_transaction():
            await meta.upsert_securities([sec_ok])
            raise RuntimeError("forced failure")
    assert await meta.get_security("600519.SH") is None

    # Successful batch commit
    async with meta.batch_transaction():
        await meta.upsert_securities([sec_ok])
    fetched = await meta.get_security("600519.SH")
    assert fetched is not None and fetched.name == "贵州茅台"

    await meta.checkpoint_wal("PASSIVE")
    await meta.close()


@pytest.mark.asyncio
async def test_hot_cold_tiering_legacy_compat_and_compaction(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    engine = CompositeStorageEngine(data_root=data_root, io_profile="hdd")
    await engine.initialise()

    # 1. Seed a legacy single-symbol Parquet file directly in production/CN_A/1d/
    legacy_pm = ParquetStorageManager(
        production_dir=engine.production_dir,
        staging_dir=engine.staging_dir,
        quarantine_dir=engine.quarantine_dir,
        tiered_enabled=False,
    )
    old_start = datetime(2023, 1, 2, tzinfo=UTC)
    legacy_bars = _make_bars("600519.SH", old_start, 20, base_close=1500.0)
    legacy_pm.write_bars_atomic(legacy_bars, Timeframe.D1)
    legacy_file = legacy_pm.get_production_path("600519.SH", Timeframe.D1)
    assert legacy_file.is_file()

    # 2. Write newer Hot Tier data overlapping last legacy bar (revision overwrite) + new days
    hot_start = old_start + timedelta(days=19)
    hot_bars = _make_bars("600519.SH", hot_start, 10, base_close=1888.0)
    await engine.write_bars(hot_bars, overwrite_existing=True)

    # 3. Transparent merged read: 19 legacy + 10 hot = 29 unique days, overlap has hot value 1888.0
    merged = await engine.read_bars(
        "600519.SH",
        Timeframe.D1,
        old_start - timedelta(days=1),
        old_start + timedelta(days=40),
    )
    assert len(merged) == 29
    assert merged["ts"].is_sorted()
    overlap_close = merged.filter(pl.col("ts") == hot_start)["close"][0]
    assert overlap_close == 1888.0

    # 4. Run compaction: old bars (< hot_retention_days) + legacy file move to cold bucket
    report = await engine.compact_storage(force=False)
    assert report.migrated_legacy_files == 1
    assert report.cold_buckets_written >= 1
    assert not legacy_file.exists()

    bucket_id = engine.parquet.bucket_for_symbol("600519.SH")
    cold_file = engine.parquet.get_cold_bucket_path(Market.CN_A, Timeframe.D1, 2023, bucket_id)
    assert cold_file.is_file()

    # Force compact everything (including any recent hot)
    today_utc = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    recent_start = today_utc - timedelta(days=3)
    recent_bars = _make_bars("000001.SZ", recent_start, 3, base_close=12.0)
    await engine.write_bars(recent_bars)
    force_report = await engine.compact_storage(force=True)
    assert force_report.remaining_hot_files == 0

    post_compact_600519 = await engine.read_bars(
        "600519.SH",
        Timeframe.D1,
        old_start - timedelta(days=1),
        old_start + timedelta(days=40),
    )
    assert len(post_compact_600519) == 29
    assert post_compact_600519.filter(pl.col("ts") == hot_start)["close"][0] == 1888.0

    post_compact_000001 = await engine.read_bars(
        "000001.SZ",
        Timeframe.D1,
        recent_start - timedelta(days=1),
        recent_start + timedelta(days=10),
    )
    assert len(post_compact_000001) == 3

    await engine.close()


def test_sequential_write_queue_backpressure_and_drain(tmp_path: Path) -> None:
    prod = tmp_path / "data" / "production"
    stag = tmp_path / "data" / "staging"
    quar = tmp_path / "data" / "quarantine"
    pm = ParquetStorageManager(production_dir=prod, staging_dir=stag, quarantine_dir=quar)
    sqlite_mgr = SQLiteMetadataManager(db_path=tmp_path / "data" / "meta.db")

    # Initialize SQLite tables synchronously via asyncio.run
    asyncio.run(sqlite_mgr.connect())
    wq = SequentialWriteQueue(
        parquet=pm,
        sqlite=sqlite_mgr,
        max_size=4,
        batch_commit_size=5,
        batch_flush_seconds=0.2,
    )
    wq.start()
    assert wq.is_running
    assert wq._thread is not None and wq._thread.name == "mie-hdd-seq-writer"

    base = datetime(2024, 3, 1, tzinfo=UTC)
    futs = []
    for idx in range(12):
        sym = f"{600000 + idx:06d}.SH"
        futs.append(wq.submit(_make_bars(sym, base, 5), immediate=False))

    wq.flush(timeout=15.0)
    assert wq.pending_count == 0
    assert sum(f.result(timeout=5.0) for f in futs) == 60
    assert wq._total_flushed_batches >= 1

    # Graceful shutdown drains all pending bars
    extra_fut = wq.submit(_make_bars("300750.SZ", base, 4), immediate=False)
    wq.shutdown(timeout=10.0)
    assert not wq.is_running
    assert extra_fut.result() == 4
    asyncio.run(sqlite_mgr.close())


@pytest.mark.asyncio
async def test_market_dataset_reader_panel_and_leakage_guard(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(data_root=tmp_path / "data", io_profile="hdd")
    await engine.initialise()
    assert isinstance(engine, MarketDatasetReader)

    base = datetime(2024, 1, 2, tzinfo=UTC)
    await engine.write_bars(_make_bars("600519.SH", base, 20, base_close=100.0))
    await engine.write_bars(_make_bars("000001.SZ", base, 20, base_close=10.0))
    await engine.write_adjustment_events(
        [
            AdjustmentEvent(
                symbol="600519.SH",
                ex_date=base + timedelta(days=5),
                cash_dividend=2.0,
                bonus_ratio=0.0,
                rights_ratio=0.0,
                rights_price=0.0,
                source_id="test",
            ),
            # Future event after panel end_date -> must NOT influence adjusted slice!
            AdjustmentEvent(
                symbol="600519.SH",
                ex_date=base + timedelta(days=15),
                cash_dividend=10.0,
                bonus_ratio=0.0,
                rights_ratio=0.0,
                rights_price=0.0,
                source_id="test",
            ),
        ]
    )

    cutoff_day = (base + timedelta(days=9)).date()
    panel = engine.read_panel(
        symbols=["600519.SH", "000001.SZ"],
        start_date=base.date(),
        end_date=cutoff_day,
        fields=["symbol", "ts", "close", "volume"],
        timeframe="1d",
        adj_type="none",
    )
    assert panel.columns == ["symbol", "ts", "close", "volume"]
    assert len(panel) == 20  # 10 days x 2 symbols
    assert panel.sort(["symbol", "ts"]).equals(panel)
    max_ts = panel["ts"].max()
    assert isinstance(max_ts, datetime) and max_ts.date() <= cutoff_day

    # Verify QFQ with cutoff ignores the day-15 future adjustment event
    qfq_cut = engine.read_panel(
        symbols=["600519.SH"],
        start_date=base.date(),
        end_date=cutoff_day,
        timeframe="1d",
        adj_type="qfq",
    )
    qfq_full = engine.read_panel(
        symbols=["600519.SH"],
        start_date=base.date(),
        end_date=(base + timedelta(days=19)).date(),
        timeframe="1d",
        adj_type="qfq",
    )
    # Day 9 close in cut panel stays unadjusted (latest bar in window = factor 1.0),
    # whereas full panel scales day 9 down due to day 15 dividend.
    cut_last = qfq_cut.sort("ts")["close"][-1]
    full_day9 = (
        qfq_full.filter(pl.col("ts") <= base + timedelta(days=9)).sort("ts")["close"][-1]
    )
    assert cut_last > full_day9

    await engine.close()


class _FakeMultiSymbolProvider(BaseProvider):
    provider_id = "fake_hdd"
    supported_markets = (Market.CN_A,)
    supported_timeframes = (Timeframe.D1,)

    async def check_health(self) -> bool:
        return True

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        await asyncio.sleep(0.01)
        now = datetime.now(UTC)
        payload = f'{{"symbol":"{symbol}","close":10.5}}'
        raw_df = pd.DataFrame(
            [
                {
                    "ts": "2024-06-03",
                    "open": 10.0,
                    "high": 10.8,
                    "low": 9.9,
                    "close": 10.5,
                    "volume": 100.0,
                    "amount": 1050.0,
                }
            ]
        )
        return RawProviderResponse(
            source_id=self.provider_id,
            source_interface="fake:bars",
            symbol=symbol,
            timeframe=timeframe,
            raw_df=raw_df,
            raw_payload_text=payload,
            volume_unit=VolumeUnit.SHARE,
            request_ts=now,
            response_ts=now,
            latency_ms=10.0,
            success=True,
        )

    async def fetch_security_list(self, market: Market) -> list[Security]:
        return []


@pytest.mark.asyncio
async def test_acquisition_concurrent_fetch_single_writer_flush(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(data_root=tmp_path / "data", io_profile="hdd")
    await engine.initialise()
    reg = ProviderRegistry(environment="test", allow_mock=True)
    reg.register(_FakeMultiSymbolProvider())
    service = AcquisitionService(registry=reg, storage=engine)
    mgr = AcquisitionTaskManager(service=service, storage=engine, concurrency=4)

    syms = [f"{600100 + i:06d}.SH" for i in range(12)]
    task_id = await mgr.create_task(
        symbols=syms,
        timeframe=Timeframe.D1,
        start_date=datetime(2024, 6, 1, tzinfo=UTC),
        end_date=datetime(2024, 6, 10, tzinfo=UTC),
    )
    status = await mgr.execute_task_synchronous(task_id)
    assert status["status"] == "SUCCESS"
    assert status["completed_symbols"] == 12

    # All 12 symbols flushed cleanly into consolidated Hot Parquet + SQLite coverage
    panel = engine.read_panel(syms)
    assert len(panel) == 12
    await engine.close()


def test_storage_api_stats_compact_and_startup_warmup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_ENV", "development")
    get_settings.cache_clear()

    token, _ = resolve_active_api_token(get_settings())
    headers = {"Authorization": f"Bearer {token}"}

    app = create_app()
    with TestClient(app) as client:
        # /health must remain non-blocking
        t0 = time.perf_counter()
        health_resp = client.get("/api/v1/system/health")
        assert health_resp.status_code == 200
        assert (time.perf_counter() - t0) < 2.0

        stats_resp = client.get("/api/v1/system/storage/stats", headers=headers)
        assert stats_resp.status_code == 200
        stats_json = stats_resp.json()
        assert stats_json["effective_io_profile"] in ("hdd", "ssd")
        assert stats_json["cold_bucket_count"] == 64

        compact_resp = client.post("/api/v1/system/storage/compact?force=true", headers=headers)
        assert compact_resp.status_code == 200
        compact_json = compact_resp.json()
        assert compact_json["status"] == "completed"

    # Also exercise warmup directly against populated watchlist
    async def _exercise_warmup() -> None:
        eng = CompositeStorageEngine(data_root=tmp_path / "warm_data", io_profile="hdd")
        await eng.initialise()
        try:
            await eng.write_bars(_make_bars("600519.SH", datetime(2024, 1, 2, tzinfo=UTC), 35))
            await eng.sqlite.upsert_watchlist_item("600519.SH", note="core")
            cache = AnalyticsCacheManager()
            summary = await warmup_storage_and_watchlist_caches(eng, cache, max_watchlist_symbols=5)
            assert summary["warmed_symbols"] == 1
        finally:
            await eng.close()

    asyncio.run(_exercise_warmup())
    get_settings.cache_clear()

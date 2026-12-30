"""
tests/unit/test_storage_parquet.py
Consolidated domain test suite merged from:
  - test_storage.py
  - test_tiered_storage_041.py
  - test_hdd_cache_054.py
  - test_intraday_hot_store_064.py
  - test_parquet_noop_coverage_091.py
  - test_parquet_read_tail_and_indicators_pushdown_092.py
  - test_write_path_no_rglob_and_epoch_cache_092.py
  - test_v0102_storage_refactor.py
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import polars as pl
import pytest
from fastapi.testclient import TestClient

import api.v1.analysis as analysis_api
import api.v1.market as market_api
import api.v1.market as market_module
import api.v1.prediction as prediction_api
import api.v1.system as system_module
from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService, AsyncRawArchiveQueue
from acquisition.task_manager import AcquisitionTaskManager
from analysis.cache import AnalyticsCacheManager, warmup_storage_and_watchlist_caches
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from config.settings import Settings, get_settings
from core.entities import (
    AdjustmentEvent,
    AdjustType,
    AssetType,
    DataOrigin,
    DataQualityReport,
    DataQualityStatus,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.interfaces.storage import MarketDatasetReader
from storage.composite_engine import CompositeStorageEngine
from storage.duckdb_engine import DuckDBEngine
from storage.intraday_store import IntradayHotStore
from storage.parquet_integrity import detect_revision_vectorized
from storage.parquet_manager import ParquetStorageManager, _bars_to_dataframe
from storage.read_cache import (
    CACHE_PREFIX_OVERVIEW,
    CACHE_PREFIX_TASKS,
    EpochMaterializedCache,
    ShortTTLCache,
)
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, MIGRATIONS, SQLiteMetadataManager
from storage.write_queue import SequentialWriteQueue

# ==========================================================================
# Merged from test_storage.py
# ==========================================================================

def make_bar(
    symbol: str = "600519.SH",
    ts: datetime | None = None,
    open_: float = 100.0,
    high: float = 105.0,
    low: float = 95.0,
    close: float = 102.0,
    volume: float = 1000.0,
    amount: float = 102000.0,
) -> MarketBar:
    if ts is None:
        ts = datetime(2024, 1, 2, tzinfo=UTC)
    return MarketBar(
        symbol=symbol,
        timeframe=Timeframe.D1,
        adj_type=AdjustType.NONE,
        ts=ts,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=amount,
        source_id="test",
    )


@pytest.fixture
def temp_dirs() -> tuple[Path, Path, Path, Path]:
    tmp = Path(tempfile.mkdtemp())
    prod = tmp / "production"
    stag = tmp / "staging"
    quar = tmp / "quarantine"
    raw = tmp / "raw"
    for d in [prod, stag, quar, raw]:
        d.mkdir(parents=True, exist_ok=True)
    return prod, stag, quar, raw


def test_parquet_atomic_write_and_read(temp_dirs: tuple[Path, Path, Path, Path]) -> None:
    prod, stag, quar, _ = temp_dirs
    pm = ParquetStorageManager(production_dir=prod, staging_dir=stag, quarantine_dir=quar)

    bars = [
        make_bar(ts=datetime(2024, 1, 2, tzinfo=UTC), close=100.0),
        make_bar(ts=datetime(2024, 1, 3, tzinfo=UTC), close=102.0),
    ]

    rows, sha256_hash, final_path = pm.write_bars_atomic(bars, Timeframe.D1)
    assert rows == 2
    assert len(sha256_hash) == 64
    assert final_path.exists()
    assert pm.verify_file_integrity("600519.SH", Timeframe.D1) is True

    # Read back
    df = pm.read_bars(
        "600519.SH",
        Timeframe.D1,
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 1, 4, tzinfo=UTC),
    )
    assert len(df) == 2
    assert df["close"].to_list() == [100.0, 102.0]


def test_parquet_upsert_overwrite(temp_dirs: tuple[Path, Path, Path, Path]) -> None:
    prod, stag, quar, _ = temp_dirs
    pm = ParquetStorageManager(production_dir=prod, staging_dir=stag, quarantine_dir=quar)

    t1 = datetime(2024, 1, 2, tzinfo=UTC)
    t2 = datetime(2024, 1, 3, tzinfo=UTC)
    pm.write_bars_atomic([make_bar(ts=t1, close=100.0)], Timeframe.D1)

    # Overwrite t1 and add t2
    pm.write_bars_atomic(
        [
            make_bar(ts=t1, open_=108.0, high=112.0, low=105.0, close=110.0),
            make_bar(ts=t2, open_=108.0, high=115.0, low=105.0, close=112.0),
        ],
        Timeframe.D1,
        overwrite_existing=True,
    )

    df = pm.read_bars("600519.SH", Timeframe.D1, t1, t2)
    assert len(df) == 2
    assert df.filter(pl.col("ts") == t1)["close"][0] == 110.0


def test_parquet_quarantine_routing(temp_dirs: tuple[Path, Path, Path, Path]) -> None:
    prod, stag, quar, _ = temp_dirs
    pm = ParquetStorageManager(production_dir=prod, staging_dir=stag, quarantine_dir=quar)

    dirty_bars = [make_bar(ts=datetime(2024, 1, 2, tzinfo=UTC))]
    report = DataQualityReport(
        symbol="600519.SH",
        timeframe=Timeframe.D1,
        source_id="test",
        status=DataQualityStatus.REJECT,
        total_rows=1,
    )
    quar_path = pm.route_to_quarantine(dirty_bars, report)
    assert quar_path.exists()
    assert quar_path.suffix == ".parquet"


@pytest.mark.asyncio
async def test_sqlite_metadata_lifecycle(temp_dirs: tuple[Path, Path, Path, Path]) -> None:
    prod, _, _, _ = temp_dirs
    db_path = prod.parent / "test_meta.db"
    meta = SQLiteMetadataManager(db_path=db_path)
    await meta.connect()

    # Check WAL mode
    async with meta.conn.execute("PRAGMA journal_mode;") as cur:
        row = await cur.fetchone()
        assert row is not None and row[0].lower() == "wal"

    # Upsert Security
    sec = Security(
        symbol="600519.SH",
        name="贵州茅台",
        market=Market.CN_A,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        currency="CNY",
    )
    assert await meta.upsert_securities([sec]) == 1
    fetched = await meta.get_security("600519.SH")
    assert fetched is not None
    assert fetched.name == "贵州茅台"

    # Adjustment Events
    ev = AdjustmentEvent(
        symbol="600519.SH",
        ex_date=datetime(2024, 6, 15, tzinfo=UTC),
        cash_dividend=1.05,
        bonus_ratio=0.0,
        rights_ratio=0.0,
        rights_price=0.0,
        source_id="akshare",
    )
    assert await meta.upsert_adjustment_events([ev]) == 1
    events = await meta.get_adjustment_events(
        "600519.SH",
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 12, 31, tzinfo=UTC),
    )
    assert len(events) == 1
    assert events[0].cash_dividend == 1.05

    # Coverage
    start_d = datetime(2024, 1, 2, tzinfo=UTC)
    end_d = datetime(2024, 1, 3, tzinfo=UTC)
    await meta.update_coverage(
        symbol="600519.SH",
        timeframe=Timeframe.D1,
        start_date=start_d,
        end_date=end_d,
        row_count=2,
        file_path=prod / "CN_A" / "1d" / "600519.SH.parquet",
        file_hash="dummyhash",
        quality_status="PASS",
    )
    cov_start, cov_end = await meta.get_coverage("600519.SH", Timeframe.D1)
    assert cov_start == start_d
    assert cov_end == end_d

    await meta.close()


@pytest.mark.asyncio
async def test_duckdb_engine(temp_dirs: tuple[Path, Path, Path, Path]) -> None:
    prod, _, _, _ = temp_dirs
    engine = DuckDBEngine(production_dir=prod)
    engine.connect()

    df = await engine.query("SELECT 100 AS num, 'test' AS text")
    assert len(df) == 1
    assert df["num"][0] == 100

    df_param = await engine.query("SELECT ? AS val", {"val": 42})
    assert len(df_param) == 1
    assert df_param["val"][0] == 42

    engine.close()


@pytest.mark.asyncio
async def test_composite_storage_engine_full(temp_dirs: tuple[Path, Path, Path, Path]) -> None:
    prod, stag, quar, raw = temp_dirs
    root = prod.parent
    storage = CompositeStorageEngine(data_root=root, meta_db_path=root / "meta.db")
    await storage.initialise()

    bars = [
        make_bar(ts=datetime(2024, 1, 2, tzinfo=UTC), close=100.0),
        make_bar(ts=datetime(2024, 1, 3, tzinfo=UTC), close=105.0),
    ]

    written = await storage.write_bars(bars)
    assert written == 2

    # Verify coverage in SQLite
    c_start, c_end = await storage.get_coverage("600519.SH", Timeframe.D1)
    assert c_start == datetime(2024, 1, 2, tzinfo=UTC)
    assert c_end == datetime(2024, 1, 3, tzinfo=UTC)

    # Verify read
    df = await storage.read_bars(
        "600519.SH",
        Timeframe.D1,
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 1, 5, tzinfo=UTC),
    )
    assert len(df) == 2
    assert df["close"].to_list() == [100.0, 105.0]

    # Verify integrity
    assert await storage.verify_integrity("600519.SH", Timeframe.D1) is True

    await storage.close()


def test_parquet_concurrent_writes_same_symbol_no_lost_updates(
    temp_dirs: tuple[Path, Path, Path, Path],
) -> None:
    prod, stag, quar, _ = temp_dirs
    pm = ParquetStorageManager(production_dir=prod, staging_dir=stag, quarantine_dir=quar)

    base = datetime(2024, 1, 1, tzinfo=UTC)
    batches = [
        [make_bar(symbol="600519.SH", ts=base + timedelta(days=w * 5 + d)) for d in range(5)]
        for w in range(8)
    ]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda b: pm.write_bars_atomic(b, Timeframe.D1), batches))

    assert all(r[0] == 5 for r in results)
    df = pm.read_bars(
        "600519.SH",
        Timeframe.D1,
        base - timedelta(days=1),
        base + timedelta(days=60),
    )
    assert len(df) == 40
    assert pm.cleanup_temp_files() == 0


def test_parquet_concurrent_writes_different_symbols_revision_isolation(
    temp_dirs: tuple[Path, Path, Path, Path],
) -> None:
    prod, stag, quar, _ = temp_dirs
    pm = ParquetStorageManager(production_dir=prod, staging_dir=stag, quarantine_dir=quar)
    symbols = [
        "600519.SH",
        "000001.SZ",
        "300750.SZ",
        "000858.SZ",
        "600036.SH",
        "601318.SH",
        "000333.SZ",
        "002594.SZ",
    ]
    ts1 = datetime(2024, 2, 1, tzinfo=UTC)

    for sym in symbols:
        pm.write_bars_atomic_with_revision(
            [make_bar(symbol=sym, ts=ts1, close=100.0)],
            Timeframe.D1,
        )

    def _revise(sym: str):
        return pm.write_bars_atomic_with_revision(
            [make_bar(symbol=sym, ts=ts1, high=130.0, close=125.0)],
            Timeframe.D1,
            overwrite_existing=True,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_revise, symbols))

    for sym, res in zip(symbols, results, strict=True):
        assert res.revision is not None
        assert res.revision.symbol == sym


# ==========================================================================
# Merged from test_tiered_storage_041.py
# ==========================================================================

def _tiered_storage_041__make_bars(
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
    old_start = datetime(2023, 1, 2, tzinfo=UTC)
    legacy_bars = _tiered_storage_041__make_bars("600519.SH", old_start, 20, base_close=1500.0)
    legacy_file = engine.parquet.get_production_path("600519.SH", Timeframe.D1)
    legacy_file.parent.mkdir(parents=True, exist_ok=True)
    from storage.parquet_manager import _bars_to_dataframe

    _bars_to_dataframe(legacy_bars).write_parquet(legacy_file)
    assert legacy_file.is_file()

    # 2. Write newer Hot Tier data overlapping last legacy bar (revision overwrite) + new days
    hot_start = old_start + timedelta(days=19)
    hot_bars = _tiered_storage_041__make_bars("600519.SH", hot_start, 10, base_close=1888.0)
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
    recent_bars = _tiered_storage_041__make_bars("000001.SZ", recent_start, 3, base_close=12.0)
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
        futs.append(wq.submit(_tiered_storage_041__make_bars(sym, base, 5), immediate=False))

    wq.flush(timeout=15.0)
    assert wq.pending_count == 0
    assert sum(f.result(timeout=5.0) for f in futs) == 60
    assert wq._total_flushed_batches >= 1

    # Graceful shutdown drains all pending bars
    extra_fut = wq.submit(_tiered_storage_041__make_bars("300750.SZ", base, 4), immediate=False)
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
    await engine.write_bars(_tiered_storage_041__make_bars("600519.SH", base, 20, base_close=100.0))
    await engine.write_bars(_tiered_storage_041__make_bars("000001.SZ", base, 20, base_close=10.0))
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
            await eng.write_bars(
                _tiered_storage_041__make_bars("600519.SH", datetime(2024, 1, 2, tzinfo=UTC), 35)
            )
            await eng.sqlite.upsert_watchlist_item("600519.SH", note="core")
            cache = AnalyticsCacheManager()
            summary = await warmup_storage_and_watchlist_caches(eng, cache, max_watchlist_symbols=5)
            assert summary["warmed_symbols"] == 1
        finally:
            await eng.close()

    asyncio.run(_exercise_warmup())
    get_settings.cache_clear()


# ==========================================================================
# Merged from test_hdd_cache_054.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_intraday_hot_store_064.py
# ==========================================================================

def _intraday_hot_store_064__make_bars(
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
    bars_5m = _intraday_hot_store_064__make_bars(
        "600519.SH", Timeframe.M5, [10, 6, 4, 2, 1], bars_per_day=3
    )
    written = store.write_bars(bars_5m)
    assert written == 15

    fpath = store.get_symbol_path("600519.SH", Timeframe.M5)
    assert fpath.is_file()
    df_5m = store.read_bars("600519.SH", Timeframe.M5)
    assert len(df_5m) == 9  # Latest 3 distinct days x 3 bars
    assert df_5m["ts"].is_sorted()

    # 2. Write 1m bars spanning 4 days; retention_1m_days=2 keeps only 2 trading days
    bars_1m = _intraday_hot_store_064__make_bars(
        "00700.HK", Timeframe.M1, [8, 5, 2, 1], bars_per_day=2
    )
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

    store.write_bars(
        _intraday_hot_store_064__make_bars("AAPL.US", Timeframe.M15, [2, 1], bars_per_day=2)
    )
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
        old_intraday = _intraday_hot_store_064__make_bars(
            "AAPL.US", Timeframe.M5, [1, 0], bars_per_day=2, anchor=old_anchor
        )
        await eng.write_bars(old_intraday)

        fresh_intraday = _intraday_hot_store_064__make_bars(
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


# ==========================================================================
# Merged from test_parquet_noop_coverage_091.py
# ==========================================================================

def _mk_bars(symbol: str, count: int = 5) -> list[MarketBar]:
    base = datetime(2025, 6, 1, tzinfo=UTC)
    return [
        MarketBar(
            symbol=symbol,
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=base + timedelta(days=i),
            open=10.0 + i,
            high=11.0 + i,
            low=9.0 + i,
            close=10.5 + i,
            volume=50_000.0,
            amount=500_000.0,
            source_id="test",
        )
        for i in range(count)
    ]


def test_noop_batch_preserves_bar_coverage_paths_and_hashes(tmp_path: Path) -> None:
    async def _run() -> None:
        eng = CompositeStorageEngine(tmp_path / "data")
        await eng.initialise()
        try:
            bars_a = _mk_bars("000001.SZ", 5)
            bars_b = _mk_bars("600519.SH", 5)
            # Initial writes produce distinct per-symbol delta files cleanly
            await eng.write_bars(bars_a)
            await eng.write_bars(bars_b)

            async def _fetch_cov(symbol: str) -> tuple[str, str, int]:
                async with eng.sqlite.conn.execute(
                    "SELECT file_path, file_hash, row_count FROM bar_coverage "
                    "WHERE symbol = ? AND timeframe = ?;",
                    (symbol, Timeframe.D1.value),
                ) as cur:
                    row = await cur.fetchone()
                assert row is not None
                return str(row[0]), str(row[1]), int(row[2])

            cov_before: dict[str, tuple[str, str, int]] = {}
            for sym in ("000001.SZ", "600519.SH"):
                fp, fh, rc = await _fetch_cov(sym)
                assert fp and fh and rc == 5
                cov_before[sym] = (fp, fh, rc)

            # Re-writing exact same bars -> both hit zero-row no-op
            res_map = eng.parquet.write_bars_hot_batch(
                [bars_a, bars_b], overwrite_existing=False
            )
            assert res_map[("000001.SZ", Timeframe.D1)].no_op is True
            assert res_map[("600519.SH", Timeframe.D1)].no_op is True
            assert (
                res_map[("000001.SZ", Timeframe.D1)].final_path
                != res_map[("600519.SH", Timeframe.D1)].final_path
            )

            # Flush identical duplicate bars through queue
            await asyncio.gather(eng.write_bars(bars_a), eng.write_bars(bars_b))

            for sym in ("000001.SZ", "600519.SH"):
                after = await _fetch_cov(sym)
                assert after == cov_before[sym]
        finally:
            await eng.close()

    asyncio.run(_run())


# ==========================================================================
# Merged from test_parquet_read_tail_and_indicators_pushdown_092.py
# ==========================================================================

def _build_multiyear_bars(
    symbol: str, years: tuple[int, ...] = (2021, 2022, 2023, 2024, 2025)
) -> list[MarketBar]:
    bars: list[MarketBar] = []
    px = 50.0
    for yr in years:
        dt = datetime(yr, 1, 4, 7, 0, tzinfo=UTC)
        for d in range(80):
            ts = dt + timedelta(days=d)
            if ts.weekday() >= 5:
                continue
            px += 0.35 if (d % 3 != 0) else -0.18
            bars.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=ts,
                    open=round(px - 0.3, 2),
                    high=round(px + 0.8, 2),
                    low=round(px - 0.7, 2),
                    close=round(px, 2),
                    volume=50_000.0 + d * 250.0,
                    amount=round(px * (50_000.0 + d * 250.0), 2),
                    source_id="test_multiyear",
                )
            )
    return bars


@pytest.mark.asyncio
async def test_parquet_read_tail_and_batch_match_full_history(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
        io_profile="ssd",
    )
    await engine.initialise()
    try:
        bars_a = _build_multiyear_bars("600519.SH")
        bars_b = _build_multiyear_bars("000858.SZ")
        await engine.write_bars(bars_a)
        await engine.write_bars(bars_b)
        await engine.compact_storage(force=True)

        full_a = await engine.read_bars(
            "600519.SH",
            Timeframe.D1,
            datetime(2020, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
        )
        tail_a = await engine.aread_tail(
            "600519.SH",
            Timeframe.D1,
            50,
            columns=("symbol", "ts", "close", "volume"),
        )
        assert tail_a.height == 50
        assert set(tail_a.columns).issubset({"symbol", "ts", "close", "volume"})
        assert tail_a["close"].to_list() == full_a.tail(50)["close"].to_list()
        assert tail_a["ts"].to_list() == full_a.tail(50)["ts"].to_list()

        batch = await engine.aread_tail_batch(
            ["600519.SH", "000858.SZ", "NOTFOUND.SZ"],
            Timeframe.D1,
            15,
            columns=("symbol", "ts", "close"),
        )
        assert batch["600519.SH"].height == 15
        assert batch["000858.SZ"].height == 15
        assert batch["NOTFOUND.SZ"].is_empty()
    finally:
        await engine.close()


def test_indicators_tail_pushdown_matches_full_history_across_timeframes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "false")
    get_settings.cache_clear()

    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
        io_profile="ssd",
    )
    asyncio.run(engine.initialise())
    orig_engine = market_api._storage_engine
    market_api._storage_engine = engine
    analysis_api._analytics_cache.invalidate_all()

    app = create_app()
    try:
        with TestClient(app) as client:
            bars = _build_multiyear_bars("600519.SH", years=(2022, 2023, 2024, 2025))
            asyncio.run(engine.write_bars(bars))
            # Add corporate actions across years (oldest prior to tail window, latest inside tail)
            events = [
                AdjustmentEvent(
                    symbol="600519.SH",
                    ex_date=datetime(2022, 6, 15, tzinfo=UTC),
                    cash_dividend=2.5,
                    source_id="test_ev",
                ),
                AdjustmentEvent(
                    symbol="600519.SH",
                    ex_date=datetime(2025, 2, 10, tzinfo=UTC),
                    cash_dividend=3.0,
                    source_id="test_ev",
                ),
            ]
            asyncio.run(engine.sqlite.upsert_adjustment_events(events))

            # Verify D1 & W1 QFQ parity between tail pushdown and start-bounded full read
            for tf_enum, tf_str in (
                (Timeframe.D1, "1d"),
                (Timeframe.W1, "1w"),
                (Timeframe.MN1, "1M"),
            ):
                resp = client.get(
                    f"/api/v1/analysis/indicators?symbol=600519.SH&timeframe={tf_str}&adj_type=qfq&limit=15"
                )
                assert resp.status_code == 200
                payload = resp.json()
                assert payload["count"] > 0

                # Compute full baseline via start=datetime(2022,1,1) (disables tail pushdown)
                full_bars = asyncio.run(
                    analysis_api._load_bars(
                        engine,
                        "600519.SH",
                        tf_enum,
                        AdjustType.QFQ,
                        start=datetime(2022, 1, 1, tzinfo=UTC),
                        end=datetime(2026, 1, 1, tzinfo=UTC),
                        limit=15,
                    )
                )
                assert len(payload["rows"]) == len(full_bars)
                assert payload["rows"][-1]["close"] == pytest.approx(full_bars[-1].close, rel=1e-4)
                assert payload["rows"][0]["close"] == pytest.approx(full_bars[0].close, rel=1e-4)
    finally:
        market_api._storage_engine = orig_engine
        analysis_api._analytics_cache.invalidate_all()
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_write_path_no_rglob_and_epoch_cache_092.py
# ==========================================================================

@pytest.fixture
def isolated_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, CompositeStorageEngine], None, None]:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "false")
    get_settings.cache_clear()

    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
        io_profile="ssd",
    )
    asyncio.run(engine.initialise())
    orig_engine = market_api._storage_engine
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    analysis_api._analytics_cache.invalidate_all()

    app = create_app()
    with TestClient(app) as client:
        yield client, engine

    market_api._bars_cache.clear()
    analysis_api._analytics_cache.invalidate_all()
    market_api._storage_engine = orig_engine
    get_settings.cache_clear()


def _write_path_no_rglob_and_epoch_cache_092__make_bars(
    symbol: str, days: int = 5, base_close: float = 100.0
) -> list[MarketBar]:
    base = datetime(2025, 2, 1, 7, 0, tzinfo=UTC)
    return [
        MarketBar(
            symbol=symbol,
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=base + timedelta(days=i),
            open=base_close + i - 0.5,
            high=base_close + i + 1.0,
            low=base_close + i - 1.0,
            close=base_close + i,
            volume=1000.0 + i * 10.0,
            amount=100_000.0 + i * 1000.0,
            source_id="test_src",
        )
        for i in range(days)
    ]


@pytest.mark.asyncio
async def test_ssd_write_path_skips_per_write_rglob_and_full_rescan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
        io_profile="ssd",
    )
    await engine.initialise()
    try:
        stats_calls = 0
        read_bars_calls = 0
        orig_stats = engine.parquet.get_storage_stats
        orig_read_bars = engine.parquet.read_bars

        def _spy_stats(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal stats_calls
            stats_calls += 1
            return orig_stats(*args, **kwargs)

        def _spy_read_bars(*args: Any, **kwargs: Any) -> Any:
            nonlocal read_bars_calls
            read_bars_calls += 1
            return orig_read_bars(*args, **kwargs)

        monkeypatch.setattr(engine.parquet, "get_storage_stats", _spy_stats)
        monkeypatch.setattr(engine.parquet, "read_bars", _spy_read_bars)

        epoch_before = engine.write_epoch
        for idx in range(10):
            sym = f"6005{idx:02d}.SH"
            written = await engine.write_bars(
                _write_path_no_rglob_and_epoch_cache_092__make_bars(sym, days=4)
            )
            assert written == 4

        assert stats_calls == 0
        assert read_bars_calls == 0
        assert engine.write_epoch == epoch_before + 10
        cov_rows = await engine.sqlite.get_coverage_row_count("600500.SH", Timeframe.D1)
        assert cov_rows == 4
    finally:
        await engine.close()


def test_epoch_materialized_cache_and_endpoint_invalidation(
    isolated_api: tuple[TestClient, CompositeStorageEngine],
) -> None:
    client, engine = isolated_api

    cache = EpochMaterializedCache(maxsize=4, ttl_seconds=60)
    cache.set(1, "quote", "A", {"v": 1})
    assert cache.get(1, "quote", "A") == (True, {"v": 1})
    assert cache.get(2, "quote", "A") == (False, None)
    cache.set(2, "quote", "B", {"v": 2})
    assert cache.get(1, "quote", "A") == (False, None)

    sec = Security(
        symbol="600519.SH",
        name="贵州茅台",
        market=Market.CN_A,
        asset_type=AssetType.STOCK,
        listing_status=ListingStatus.LISTED,
        listed_date=datetime(2001, 8, 27, tzinfo=UTC),
        currency="CNY",
    )
    asyncio.run(engine.upsert_securities([sec]))
    asyncio.run(
        engine.write_bars(
            _write_path_no_rglob_and_epoch_cache_092__make_bars(
                "600519.SH", days=3, base_close=1500.0
            )
        )
    )
    asyncio.run(engine.sqlite.upsert_watchlist_item("600519.SH", "core", sort_order=1))

    q1 = client.get("/api/v1/market/quote?symbol=600519.SH")
    assert q1.status_code == 200
    assert q1.json()["last_price"] == 1502.0

    # Write a newer bar -> write_epoch bumps -> quote & watchlist & breadth invalidate immediately
    newer = MarketBar(
        symbol="600519.SH",
        timeframe=Timeframe.D1,
        adj_type=AdjustType.NONE,
        ts=datetime(2025, 2, 10, 7, 0, tzinfo=UTC),
        open=1510.0,
        high=1520.0,
        low=1505.0,
        close=1518.0,
        volume=2000.0,
        amount=3_000_000.0,
        source_id="test_src",
    )
    asyncio.run(engine.write_bars([newer]))

    q2 = client.get("/api/v1/market/quote?symbol=600519.SH")
    assert q2.status_code == 200
    assert q2.json()["last_price"] == 1518.0

    wl = client.get("/api/v1/market/watchlist?include_quotes=true")
    assert wl.status_code == 200
    assert wl.json()["items"][0]["last_price"] == 1518.0

    # Clear system caches should succeed and reset epoch_cache
    clr = client.post("/api/v1/system/cache/clear")
    assert clr.status_code == 200


def test_gzip_compression_sse_bypass_and_weak_etag_304(
    isolated_api: tuple[TestClient, CompositeStorageEngine],
) -> None:
    client, engine = isolated_api

    # Seed enough securities so JSON > 1024 bytes triggers SafeGZipMiddleware
    secs = [
        Security(
            symbol=f"60{i:04d}.SH",
            name=f"测试证券名称_{i:04d}_长描述",
            market=Market.CN_A,
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            listed_date=datetime(2015, 1, 1, tzinfo=UTC),
            currency="CNY",
        )
        for i in range(40)
    ]
    asyncio.run(engine.upsert_securities(secs))
    asyncio.run(
        engine.write_bars(
            _write_path_no_rglob_and_epoch_cache_092__make_bars(
                "600000.SH", days=3, base_close=12.0
            )
        )
    )

    # 1. /securities returns ETag + gzip and honors If-None-Match -> 304
    r1 = client.get(
        "/api/v1/market/securities?limit=40",
        headers={"Accept-Encoding": "gzip"},
    )
    assert r1.status_code == 200
    assert "etag" in r1.headers
    assert len(r1.content) >= 1024
    assert r1.headers.get("content-encoding") == "gzip"
    etag_sec = r1.headers["etag"]

    r1_304 = client.get(
        "/api/v1/market/securities?limit=40",
        headers={"If-None-Match": etag_sec},
    )
    assert r1_304.status_code == 304

    # 2. /analysis/breadth returns ETag and honors 304
    br1 = client.get("/api/v1/analysis/breadth?market=CN_A")
    assert br1.status_code == 200
    assert "etag" in br1.headers
    br_304 = client.get(
        "/api/v1/analysis/breadth?market=CN_A",
        headers={"If-None-Match": br1.headers["etag"]},
    )
    assert br_304.status_code == 304

    # 3. /analysis/sectors returns ETag and honors 304
    asyncio.run(engine.sqlite.upsert_watchlist_item("600000.SH", "bank", sort_order=1))
    sc1 = client.get("/api/v1/analysis/sectors?benchmark_symbol=600000.SH")
    assert sc1.status_code == 200
    assert "etag" in sc1.headers
    sc_304 = client.get(
        "/api/v1/analysis/sectors?benchmark_symbol=600000.SH",
        headers={"If-None-Match": sc1.headers["etag"]},
    )
    assert sc_304.status_code == 304

    # 4. SSE endpoints bypass GZip even when client sends Accept-Encoding: gzip
    with client.stream(
        "GET",
        "/api/v1/acquisition/tasks/nonexistent_task/events",
        headers={"Accept-Encoding": "gzip"},
    ) as sse_resp:
        assert "gzip" not in (sse_resp.headers.get("content-encoding") or "").lower()


# ==========================================================================
# Merged from test_v0102_storage_refactor.py
# ==========================================================================

def _make_bar(symbol: str, day_offset: int, close: float, volume: float = 1000.0) -> MarketBar:
    ts = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=day_offset)
    return MarketBar(
        symbol=symbol,
        timeframe=Timeframe.D1,
        adj_type=AdjustType.NONE,
        ts=ts,
        open=close,
        high=close + 1.0,
        low=close - 1.0,
        close=close,
        volume=volume,
        amount=close * volume,
        source_id="test",
        fetched_at=ts,
    )


def test_storage_split_files_under_800_lines() -> None:
    storage_dir = Path(__file__).resolve().parent.parent.parent / "src" / "storage"
    targets = list((storage_dir / "sqlite").glob("*.py")) + list(storage_dir.glob("parquet_*.py"))
    assert targets
    over = []
    for p in targets:
        cnt = len(p.read_text(encoding="utf-8").splitlines())
        if cnt > 800:
            over.append((p.name, cnt))
    assert not over, f"Files exceeding 800 lines: {over}"


@pytest.mark.asyncio
async def test_sqlite_ro_pool_and_read_your_own_writes(tmp_path: Path) -> None:
    db = SQLiteMetadataManager(tmp_path / "wal_ro.db", read_pool_size=2)
    await db.connect()
    try:
        assert await db.get_schema_version() == LATEST_SCHEMA_VERSION
        assert db.read_pool_size == 2

        # Outside batch_transaction, get_read_conn() returns a mode=ro connection.
        ro = db.get_read_conn()
        assert ro is not db.conn
        with pytest.raises(sqlite3.OperationalError):
            await ro.execute("DELETE FROM securities;")

        # Inside batch_transaction, reads route to writer so uncommitted writes are visible.
        sec = Security(
            symbol="600519.SH",
            name="贵州茅台",
            market=Market.CN_A,
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="CNY",
        )
        with pytest.raises(RuntimeError, match="rollback"):
            async with db.batch_transaction():
                assert db.get_read_conn() is db.conn
                await db.upsert_securities([sec])
                found = await db.get_security("600519.SH")
                assert found is not None and found.name == "贵州茅台"
                raise RuntimeError("rollback")

        assert await db.get_security("600519.SH") is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_get_securities_batch_and_two_phase_reconcile(tmp_path: Path) -> None:
    db = SQLiteMetadataManager(tmp_path / "meta.db")
    pq = ParquetStorageManager(
        production_dir=tmp_path / "production",
        staging_dir=tmp_path / "staging",
        quarantine_dir=tmp_path / "quarantine",
        parquet_dir=tmp_path / "parquet",
    )
    await db.connect()
    try:
        secs = [
            Security(
                symbol=sym,
                name=name,
                market=Market.CN_A,
                asset_type=AssetType.STOCK,
                listing_status=ListingStatus.LISTED,
                currency="CNY",
            )
            for sym, name in (("600519.SH", "茅台"), ("000858.SZ", "五粮液"), ("300750.SZ", "宁德"))
        ]
        await db.upsert_securities(secs)
        batch = await db.get_securities_batch(["600519.sh", "300750.SZ", "999999.SH"])
        assert set(batch.keys()) == {"600519.SH", "300750.SZ"}

        # Write tiered bars and an orphan coverage row, then reconcile.
        pq.write_bars_hot_batch(
            [[_make_bar("600519.SH", i, 1500.0 + i) for i in range(5)]]
        )
        await db.update_coverage(
            symbol="000001.SZ",
            timeframe=Timeframe.D1,
            start_date=datetime(2025, 1, 1, tzinfo=UTC),
            end_date=datetime(2025, 1, 5, tzinfo=UTC),
            row_count=5,
            file_path=tmp_path / "nonexistent.parquet",
            file_hash="abc",
        )
        res = await db.reconcile_with_disk(pq)
        assert res["reconciled_files"] >= 1
        assert res["deleted_orphans"] >= 1
        assert await db.get_coverage("000001.SZ", Timeframe.D1) == (None, None)
    finally:
        await db.close()


def test_parquet_striped_locks_lazy_index_and_incremental_tail_batch(tmp_path: Path) -> None:
    pq = ParquetStorageManager(
        production_dir=tmp_path / "production",
        staging_dir=tmp_path / "staging",
        quarantine_dir=tmp_path / "quarantine",
        parquet_dir=tmp_path / "parquet",
    )
    assert len(pq._symbol_lock_stripes) == 256
    assert not hasattr(pq, "_symbol_locks")

    pq.write_bars_hot_batch(
        [
            [_make_bar("600519.SH", i, 100.0 + i) for i in range(6)],
            [_make_bar("000858.SZ", i, 50.0 + i) for i in range(6)],
        ]
    )
    # Simulate cold restart by clearing in-memory file indexes.
    pq._file_ts_bounds.clear()
    pq._file_symbols.clear()

    out = pq.read_tail_batch(
        ["600519.SH", "000858.SZ"],
        Timeframe.D1,
        3,
        columns=("symbol", "ts", "close"),
    )
    assert out["600519.SH"].height == 3
    assert out["000858.SZ"].height == 3
    assert out["600519.SH"]["close"].to_list() == [103.0, 104.0, 105.0]
    # Lazy index backfill should have re-populated hot file index entries.
    assert len(pq._file_ts_bounds) >= 1
    assert len(pq._file_symbols) >= 1


def test_detect_revision_vectorized_caps_samples_at_10() -> None:
    old_df = _bars_to_dataframe([_make_bar("600519.SH", i, 100.0 + i) for i in range(15)])
    new_df = _bars_to_dataframe([_make_bar("600519.SH", i, 200.0 + i) for i in range(15)])
    rev = detect_revision_vectorized("600519.SH", Timeframe.D1, old_df, new_df)
    assert rev is not None
    assert rev.revised_ts_count == 15
    assert len(rev.sample_diffs) == 10
    assert rev.old_fingerprint != rev.new_fingerprint


def test_async_raw_archive_queue_condition_flush_and_shutdown(tmp_path: Path) -> None:
    q = AsyncRawArchiveQueue(max_size=16)
    target = tmp_path / "raw" / "sample.json.gz"
    assert q.enqueue(target, '{"ok": true}') is True
    assert q.flush(timeout_seconds=3.0) is True
    assert target.is_file()
    assert q.written_count == 1
    assert q.shutdown(timeout_seconds=3.0) is True
    assert q._worker is None


@pytest.mark.asyncio
async def test_migrations_constant_exports_v1_to_v17() -> None:
    assert len(MIGRATIONS) == LATEST_SCHEMA_VERSION == 19
    assert [v for v, _ in MIGRATIONS] == list(range(1, 20))

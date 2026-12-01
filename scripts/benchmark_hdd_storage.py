"""
scripts/benchmark_hdd_storage.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Reproducible HDD I/O & small-file fragmentation benchmark comparing:
- Baseline (legacy per-symbol Parquet files + per-symbol individual SQLite commits)
- 0.4.1 (Hot/Cold 64-bucket ZSTD tiering + WAL batch commits + SequentialWriteQueue)

Runs both engines on the exact same physical volume under `.cache/` across:
- 500 synthetic symbols x 250 daily historical bars (125,000 bars)
- 30-day incremental appends across 500 symbols (29d catch-up + 1d single-day close sweep)
- Hot-to-Cold Compaction before/after file counts and disk footprint (MB)
- Random symbol switch read latency (P50 / P95 ms across 100 symbol reads)
- MarketDatasetReader.read_panel() 100-symbol batch slice throughput
- Exact row count & close/volume checksum verification (zero lost/corrupted rows)

Usage:
    .cache/.venv/Scripts/python.exe scripts/benchmark_hdd_storage.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import shutil
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Ensure canonical imports work when invoked directly from repo root or scripts/
_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
for p in (str(_SRC_DIR), str(_REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe  # noqa: E402
from storage.composite_engine import CompositeStorageEngine  # noqa: E402
from storage.parquet_manager import ParquetStorageManager  # noqa: E402
from storage.sqlite_meta import SQLiteMetadataManager  # noqa: E402


def _build_symbols(count: int) -> list[str]:
    return [f"{600000 + i:06d}.SH" for i in range(count)]


def _build_symbol_bars(
    symbol: str,
    start_dt: datetime,
    days: int,
    *,
    seed_offset: int,
) -> list[MarketBar]:
    bars: list[MarketBar] = []
    base = 10.0 + (seed_offset % 90)
    for d in range(days):
        ts = start_dt + timedelta(days=d)
        close_p = round(base + (d * 0.05) + ((seed_offset + d) % 7) * 0.01, 4)
        vol = float(10000 + ((seed_offset + d) % 500) * 10)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=ts,
                open=round(close_p - 0.1, 4),
                high=round(close_p + 0.2, 4),
                low=round(close_p - 0.2, 4),
                close=close_p,
                volume=vol,
                amount=round(close_p * vol, 4),
                source_id="benchmark",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * pct))))
    return round(ordered[idx], 3)


def _dir_metrics(root_dir: Path) -> tuple[int, float]:
    files = [p for p in root_dir.rglob("*") if p.is_file() and not p.name.endswith(".tmp")]
    total_bytes = sum(p.stat().st_size for p in files)
    return len(files), round(total_bytes / (1024.0 * 1024.0), 3)


async def _run_baseline(
    base_dir: Path,
    symbols: list[str],
    hist_bars: dict[str, list[MarketBar]],
    incr_29d_bars: dict[str, list[MarketBar]],
    latest_1d_bars: dict[str, list[MarketBar]],
    sample_symbols: list[str],
    read_start: datetime,
    read_end: datetime,
) -> dict[str, Any]:
    data_root = base_dir / "baseline"
    prod = data_root / "production"
    stag = data_root / "staging"
    quar = data_root / "quarantine"
    for d in (prod, stag, quar):
        d.mkdir(parents=True, exist_ok=True)

    pm = ParquetStorageManager(
        production_dir=prod,
        staging_dir=stag,
        quarantine_dir=quar,
        tiered_enabled=False,
    )
    meta = SQLiteMetadataManager(db_path=data_root / "meta.db", cache_mb=16)
    await meta.connect()

    # 1. Initial backfill (500 symbols x 250 bars, per-symbol file + individual SQLite commit)
    t0 = time.perf_counter()
    for sym in symbols:
        bars = hist_bars[sym]
        _, sha, fp = pm.write_bars_atomic(bars, Timeframe.D1)
        await meta.update_coverage(
            symbol=sym,
            timeframe=Timeframe.D1,
            start_date=bars[0].ts,
            end_date=bars[-1].ts,
            row_count=len(bars),
            file_path=fp,
            file_hash=sha,
        )
    initial_write_s = round(time.perf_counter() - t0, 3)

    # 2a. 29-day catch-up incremental append across 500 symbols (rewrites whole symbol files)
    t1 = time.perf_counter()
    for sym in symbols:
        bars = incr_29d_bars[sym]
        _, sha, fp = pm.write_bars_atomic(bars, Timeframe.D1)
        await meta.update_coverage(
            symbol=sym,
            timeframe=Timeframe.D1,
            start_date=hist_bars[sym][0].ts,
            end_date=bars[-1].ts,
            row_count=279,
            file_path=fp,
            file_hash=sha,
        )
    incr_29d_s = round(time.perf_counter() - t1, 3)

    # 2b. Single-day daily close sweep across 500 symbols
    t2 = time.perf_counter()
    for sym in symbols:
        bars = latest_1d_bars[sym]
        _, sha, fp = pm.write_bars_atomic(bars, Timeframe.D1)
        await meta.update_coverage(
            symbol=sym,
            timeframe=Timeframe.D1,
            start_date=hist_bars[sym][0].ts,
            end_date=bars[-1].ts,
            row_count=280,
            file_path=fp,
            file_hash=sha,
        )
    daily_1d_sweep_s = round(time.perf_counter() - t2, 3)

    files_cnt, size_mb = _dir_metrics(data_root)

    # 3. Random symbol reads (100 symbols)
    lat_ms: list[float] = []
    for sym in sample_symbols:
        rs = time.perf_counter()
        df = pm.read_bars(sym, Timeframe.D1, read_start, read_end)
        lat_ms.append((time.perf_counter() - rs) * 1000.0)
        assert len(df) == 280

    await meta.close()
    return {
        "initial_write_s": initial_write_s,
        "incremental_29d_write_s": incr_29d_s,
        "single_day_500_append_s": daily_1d_sweep_s,
        "total_write_s": round(initial_write_s + incr_29d_s + daily_1d_sweep_s, 3),
        "file_count": files_cnt,
        "disk_mb": size_mb,
        "read_p50_ms": round(statistics.median(lat_ms), 3),
        "read_p95_ms": _percentile(lat_ms, 0.95),
    }


async def _run_v041_tiered(
    base_dir: Path,
    symbols: list[str],
    hist_bars: dict[str, list[MarketBar]],
    incr_29d_bars: dict[str, list[MarketBar]],
    latest_1d_bars: dict[str, list[MarketBar]],
    sample_symbols: list[str],
    read_start: datetime,
    read_end: datetime,
) -> dict[str, Any]:
    data_root = base_dir / "v041_tiered"
    engine = CompositeStorageEngine(data_root=data_root, io_profile="hdd")
    await engine.initialise()

    # 1. Initial backfill (500 symbols x 250 bars via SequentialWriteQueue batching)
    t0 = time.perf_counter()
    for sym in symbols:
        engine.write_queue.submit(hist_bars[sym], immediate=False)
    await engine.flush_writes()
    initial_write_s = round(time.perf_counter() - t0, 3)

    # Age-out historical backfill into Cold Tier buckets before incremental appends
    await engine.compact_storage(force=False)

    # 2a. 29-day catch-up incremental append across 500 symbols -> consolidated Hot Parquet
    t1 = time.perf_counter()
    for sym in symbols:
        engine.write_queue.submit(incr_29d_bars[sym], immediate=False)
    await engine.flush_writes()
    incr_29d_s = round(time.perf_counter() - t1, 3)

    # 2b. Single-day daily close sweep across 500 symbols -> Hot Parquet only (0 cold rewrites)
    t2 = time.perf_counter()
    for sym in symbols:
        engine.write_queue.submit(latest_1d_bars[sym], immediate=False)
    await engine.flush_writes()
    daily_1d_sweep_s = round(time.perf_counter() - t2, 3)

    files_pre, size_pre_mb = _dir_metrics(data_root)

    # 3. Compaction -> consolidate all into 64 cold buckets + ZSTD + WAL checkpoint
    t3 = time.perf_counter()
    compact_report = await engine.compact_storage(force=True)
    compact_s = round(time.perf_counter() - t3, 3)

    files_post, size_post_mb = _dir_metrics(data_root)

    # 4. Random symbol reads (100 symbols post-compaction)
    lat_ms: list[float] = []
    for sym in sample_symbols:
        rs = time.perf_counter()
        df = await engine.read_bars(sym, Timeframe.D1, read_start, read_end)
        lat_ms.append((time.perf_counter() - rs) * 1000.0)
        assert len(df) == 280

    # 5. MarketDatasetReader.read_panel() 100-symbol batch read + row-level verification
    tp0 = time.perf_counter()
    panel_df = engine.read_panel(
        symbols=sample_symbols,
        start_date=read_start.date(),
        end_date=read_end.date(),
        timeframe="1d",
        adj_type="none",
    )
    panel_ms = round((time.perf_counter() - tp0) * 1000.0, 2)

    # Full 500-symbol checksum verification (row count + rounded close/volume sum)
    full_panel = engine.read_panel(symbols=symbols, timeframe="1d", adj_type="none")
    actual_rows = len(full_panel)
    actual_close_sum = round(float(full_panel["close"].sum()), 4)
    actual_vol_sum = round(float(full_panel["volume"].sum()), 4)

    await engine.close()
    return {
        "initial_write_s": initial_write_s,
        "incremental_29d_write_s": incr_29d_s,
        "single_day_500_append_s": daily_1d_sweep_s,
        "total_write_s": round(initial_write_s + incr_29d_s + daily_1d_sweep_s, 3),
        "compact_s": compact_s,
        "compacted_hot_files": compact_report.compacted_hot_files,
        "cold_buckets_written": compact_report.cold_buckets_written,
        "pre_compact_files": files_pre,
        "pre_compact_mb": size_pre_mb,
        "post_compact_files": files_post,
        "post_compact_mb": size_post_mb,
        "read_p50_ms": round(statistics.median(lat_ms), 3),
        "read_p95_ms": _percentile(lat_ms, 0.95),
        "panel_100_symbols_ms": panel_ms,
        "panel_100_rows": len(panel_df),
        "verified_total_rows": actual_rows,
        "verified_close_sum": actual_close_sum,
        "verified_volume_sum": actual_vol_sum,
    }


def main() -> None:
    symbol_count = 500
    hist_days = 250
    incr_days_count = 30

    symbols = _build_symbols(symbol_count)
    rng = random.Random(42)
    sample_symbols = rng.sample(symbols, 100)

    end_anchor = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    hist_start = end_anchor - timedelta(days=hist_days + incr_days_count)

    hist_bars: dict[str, list[MarketBar]] = {}
    incr_29d_bars: dict[str, list[MarketBar]] = {}
    latest_1d_bars: dict[str, list[MarketBar]] = {}
    expected_rows = 0
    expected_close_sum = 0.0
    expected_vol_sum = 0.0

    for idx, sym in enumerate(symbols):
        b_hist = _build_symbol_bars(sym, hist_start, hist_days, seed_offset=idx)
        b_29d = _build_symbol_bars(
            sym, hist_start + timedelta(days=hist_days), 29, seed_offset=idx + 1000
        )
        b_1d = _build_symbol_bars(
            sym, hist_start + timedelta(days=hist_days + 29), 1, seed_offset=idx + 2000
        )
        hist_bars[sym] = b_hist
        incr_29d_bars[sym] = b_29d
        latest_1d_bars[sym] = b_1d
        for grp in (b_hist, b_29d, b_1d):
            expected_rows += len(grp)
            expected_close_sum += sum(b.close for b in grp)
            expected_vol_sum += sum(b.volume for b in grp)

    expected_close_sum = round(expected_close_sum, 4)
    expected_vol_sum = round(expected_vol_sum, 4)
    read_start = hist_start - timedelta(days=1)
    read_end = end_anchor + timedelta(days=2)

    bench_dir = _REPO_ROOT / ".cache" / f"bench_tmp_{int(time.time())}"
    bench_dir.mkdir(parents=True, exist_ok=True)
    try:
        baseline = asyncio.run(
            _run_baseline(
                bench_dir,
                symbols,
                hist_bars,
                incr_29d_bars,
                latest_1d_bars,
                sample_symbols,
                read_start,
                read_end,
            )
        )
        v041 = asyncio.run(
            _run_v041_tiered(
                bench_dir,
                symbols,
                hist_bars,
                incr_29d_bars,
                latest_1d_bars,
                sample_symbols,
                read_start,
                read_end,
            )
        )
    finally:
        shutil.rmtree(bench_dir, ignore_errors=True)

    assert v041["verified_total_rows"] == expected_rows, (
        f"Row mismatch: {v041['verified_total_rows']} != {expected_rows}"
    )
    assert abs(v041["verified_close_sum"] - expected_close_sum) < 1e-2
    assert abs(v041["verified_volume_sum"] - expected_vol_sum) < 1e-2

    checksum_payload = f"{expected_rows}:{expected_close_sum:.4f}:{expected_vol_sum:.4f}"
    digest = hashlib.sha256(checksum_payload.encode("utf-8")).hexdigest()[:16]

    summary = {
        "scenario": {
            "disk_root": str(_REPO_ROOT.drive or _REPO_ROOT),
            "symbols": symbol_count,
            "initial_days_per_symbol": hist_days,
            "incremental_days": incr_days_count,
            "total_bars": expected_rows,
            "integrity_checksum_sha256_16": digest,
        },
        "baseline": baseline,
        "v041_tiered": v041,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

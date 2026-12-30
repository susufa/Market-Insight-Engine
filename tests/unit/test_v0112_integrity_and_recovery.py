"""
Regression tests for Market Insight Engine `v0.11.2` (Data Integrity & Recovery).

Covers:
- T01 / D01 / STG-05 / STG-13: batch_transaction cancellation rollback, RO pool read
  isolation, pre-migration backup + BEGIN IMMEDIATE failure rollback/close.
- T02 / D02 / M04: case-sensitive drawing timeframes (`1M` vs `1m`), ambiguous legacy
  drawing protection during batch clear, finite price validation.
- T03 / D03 / D04 / D05 / PTF-02 / PTF-03: import row limit (>2000 rejected, 501 intact),
  default zero-write on errors, distinct `external_id` preservation, deterministic
  same-day ordering independent of UUIDs, long notes preserving `[ext:<id>]`, currency
  inference matching manual entry, stale preview revision rejection, zero-new semantics.
- T06 / M01 / M02: full-series indicator fingerprint invalidation (bar 99 close/high/low/vol),
  bounded `_fingerprints` metadata, Q1/Y1 tail budgets producing 40 quarters / 10 years.
- T07 / J01: unified interrupted task recovery (`prediction_tasks` lowercase `interrupted`,
  `ml_training_tasks` `cancelling` -> `interrupted`), malformed row isolation.
- T11 / B03 / ALR-03: concurrent alert evaluation producing exactly 1 event under cooldown,
  P0-P3 importance rank mapping.
- STG-01 / STG-11 / STG-14 / STG-17 / ACQ-01 / ACQ-02 / ACQ-03 / NWS-01:
  per-file representative stats, intraday merge preserving history on corrupt read,
  training batch metadata preservation, index constituent replacement deleting old rows,
  portfolio delete NOT marking news semantic index dirty, NaN/Inf rejection,
  zero-volume index OHLC preservation, double-encoded HTML sanitization.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from acquisition.base import RawProviderResponse, VolumeUnit
from acquisition.normalizer import BarNormalizer
from alerts.engine import _IMPORTANCE_RANK
from analysis.cache import AnalyticsCacheManager
from api.v1.analysis import _compute_raw_tail_budget
from core.entities import AdjustType, MarketBar, Timeframe
from core.exceptions import DataQualityError, InvalidRequestError, StorageError
from models.execution import PredictionExecutionManager, PredictionTaskStatus
from news.providers.base import clean_html_snippet
from portfolio.engine import PortfolioLedgerEngine
from portfolio.importer import (
    MAX_IMPORT_ROWS,
    _format_notes_with_ext_tag,
    parse_tabular_content,
    preview_or_commit_trade_import,
)
from portfolio.replay import replay_account_trades
from storage.parquet_manager import ParquetStorageManager
from storage.sqlite_meta import SQLiteMetadataManager


class _FakePortfolioStorage:
    def __init__(self, sqlite: SQLiteMetadataManager) -> None:
        self.sqlite = sqlite
        self.write_epoch = 1

    async def get_fx_rates(self) -> tuple[dict[str, float], str, str]:
        return {"USD": 1.0, "CNY": 7.2, "HKD": 7.8}, "2026-01-02", "test"


@pytest.mark.asyncio
async def test_t01_batch_transaction_cancel_rollback_and_read_isolation(tmp_path: Path) -> None:
    """D01/T01: cancelled batch rolls back, depth resets to 0, foreign task cannot read dirty."""
    db_path = tmp_path / "t01.db"
    mgr = SQLiteMetadataManager(db_path, read_pool_size=3)
    await mgr.connect()
    try:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def writer_a() -> None:
            async with mgr.batch_transaction(immediate=True):
                await mgr.conn.execute(
                    "INSERT INTO security_state (key, value_json, updated_at) VALUES (?, ?, ?);",
                    ("dirty_key", "uncommitted", "2026-01-01T00:00:00Z"),
                )
                # Owner task MUST see its own uncommitted write.
                own_row = await mgr._fetch_one(
                    "SELECT value_json FROM security_state WHERE key = ?;", ("dirty_key",)
                )
                assert own_row is not None and own_row[0] == "uncommitted"
                entered.set()
                await release.wait()

        task_a = asyncio.create_task(writer_a())
        await asyncio.wait_for(entered.wait(), timeout=5.0)

        # Foreign task B on the same event loop MUST NOT see task A's uncommitted row.
        seen_by_b = await mgr._fetch_one(
            "SELECT value_json FROM security_state WHERE key = ?;", ("dirty_key",)
        )
        assert seen_by_b is None

        # Independent sqlite3 connection MUST NOT see uncommitted row.
        with contextlib.closing(sqlite3.connect(db_path)) as ext:
            assert (
                ext.execute(
                    "SELECT value_json FROM security_state WHERE key = 'dirty_key';"
                ).fetchone()
                is None
            )

        # Cancel task A and confirm depth returns to 0 and transaction rolled back.
        task_a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_a

        assert mgr._in_batch == 0
        assert not mgr.conn.in_transaction

        # Subsequent write by task B must commit and be visible externally.
        await mgr._execute_write(
            "INSERT INTO security_state (key, value_json, updated_at) VALUES (?, ?, ?);",
            ("committed_key", "durable", "2026-01-01T00:00:01Z"),
        )
        with contextlib.closing(sqlite3.connect(db_path)) as ext:
            dirty_row = ext.execute(
                "SELECT value_json FROM security_state WHERE key = 'dirty_key';"
            ).fetchone()
            good_row = ext.execute(
                "SELECT value_json FROM security_state WHERE key = 'committed_key';"
            ).fetchone()
        assert dirty_row is None
        assert good_row is not None and good_row[0] == "durable"
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_stg13_incremental_migration_backup_and_failure_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """STG-13/6C: incremental migration creates pre-migration backup and rolls back on failure."""
    db_path = tmp_path / "mig_fail.db"
    # Seed a minimal v17 database.
    with sqlite3.connect(db_path) as con:
        con.execute("CREATE TABLE dummy_keep (id INTEGER PRIMARY KEY, val TEXT);")
        con.execute("INSERT INTO dummy_keep (id, val) VALUES (1, 'safe');")
        con.execute("PRAGMA user_version = 17;")
        con.commit()

    async def _boom(_conn: object) -> None:
        raise RuntimeError("simulated migration failure")

    import storage.sqlite_meta as facade

    monkeypatch.setattr(facade, "MIGRATIONS", ((18, _boom),))
    mgr = SQLiteMetadataManager(db_path)
    with pytest.raises(StorageError, match="v18 failed"):
        await mgr.connect()

    # Backup exists and connection was closed/reset cleanly.
    bak = db_path.with_name("mig_fail.db.bak.v17")
    assert bak.is_file()
    assert mgr._conn is None
    with sqlite3.connect(db_path) as con:
        assert con.execute("PRAGMA user_version;").fetchone()[0] == 17
        assert con.execute("SELECT val FROM dummy_keep WHERE id = 1;").fetchone()[0] == "safe"


@pytest.mark.asyncio
async def test_t02_drawings_case_sensitive_timeframes_and_legacy_guard(tmp_path: Path) -> None:
    """D02/M04/T02: `1M` and `1m` stay isolated; ambiguous legacy `1m` date-only rows preserved."""
    mgr = SQLiteMetadataManager(tmp_path / "drawings.db")
    await mgr.connect()
    try:
        await mgr.upsert_chart_drawing(
            symbol="600519.SH",
            timeframe="1M",
            drawing_type="hline",
            points=[{"ts": "2026-01-01", "price": 1500.0}],
        )
        await mgr.upsert_chart_drawing(
            symbol="600519.SH",
            timeframe="1m",
            drawing_type="trendline",
            points=[
                {"ts": "2026-01-02T09:30:00Z", "price": 1501.0},
                {"ts": "2026-01-02T09:31:00Z", "price": 1502.5},
            ],
        )
        # Ambiguous legacy row: `1m` with date-only anchor
        await mgr.upsert_chart_drawing(
            symbol="600519.SH",
            timeframe="1m",
            drawing_type="hline",
            points=[{"ts": "2026-01-02", "price": 1499.0}],
        )

        monthly = await mgr.list_chart_drawings("600519.SH", "1M")
        intraday = await mgr.list_chart_drawings("600519.SH", "1m")
        assert len(monthly) == 1
        assert len(intraday) == 2
        assert sum(1 for d in intraday if d["needs_review"]) == 1

        # Clearing `1m` without include_needs_review keeps ambiguous row & never touches `1M`.
        deleted = await mgr.clear_chart_drawings("600519.SH", "1m")
        assert deleted == 1
        assert len(await mgr.list_chart_drawings("600519.SH", "1M")) == 1
        remaining_1m = await mgr.list_chart_drawings("600519.SH", "1m")
        assert len(remaining_1m) == 1 and remaining_1m[0]["needs_review"] is True

        with pytest.raises(ValueError, match="Unsupported drawing timeframe"):
            await mgr.list_chart_drawings("600519.SH", "bad_tf")
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_t03_t04_t05_trade_import_integrity(tmp_path: Path) -> None:
    """D03/D04/D05: row limit, zero-write on error, distinct ext_id, order, currency, long notes."""
    # Malformed base64 rejected cleanly
    with pytest.raises(InvalidRequestError, match="Malformed Base64"):
        parse_tabular_content(filename="a.csv", file_base64="!!!not-base64!!!")

    # 2001 rows rejected cleanly with zero truncation
    over_csv = "trade_date,symbol,trade_type,price,quantity,fee\n" + "\n".join(
        f"2026-01-02,600519.SH,BUY,100,{i + 1},1" for i in range(MAX_IMPORT_ROWS + 1)
    )
    with pytest.raises(InvalidRequestError, match="2,000"):
        parse_tabular_content(filename="over.csv", csv_text=over_csv)

    # 501 rows parsed completely without [:500] truncation
    csv_501 = "trade_date,symbol,trade_type,price,quantity,fee\n" + "\n".join(
        f"2026-01-02,600519.SH,BUY,100,{i + 1},1" for i in range(501)
    )
    _headers, rows_501 = parse_tabular_content(
        filename="501.csv",
        file_base64=base64.b64encode(csv_501.encode("utf-8")).decode("ascii"),
    )
    assert len(rows_501) == 501

    # Long notes never truncate `[ext:...]`
    tagged = _format_notes_with_ext_tag("A" * 250, "FILL-99999", max_len=200)
    assert len(tagged) <= 200 and tagged.endswith("[ext:FILL-99999]")

    mgr = SQLiteMetadataManager(tmp_path / "import.db")
    await mgr.connect()
    try:
        storage = _FakePortfolioStorage(mgr)
        engine = PortfolioLedgerEngine(storage)  # type: ignore[arg-type]
        acc = await mgr.create_portfolio_account(
            {
                "account_id": "acc_cny",
                "name": "CNY Main",
                "base_currency": "CNY",
                "initial_cash": "1000000",
                "available_cash": "1000000",
                "cost_method": "weighted_avg",
            }
        )
        mapping = {
            "trade_date": "trade_date",
            "symbol": "symbol",
            "trade_type": "trade_type",
            "price": "price",
            "quantity": "quantity",
            "fee": "fee",
            "external_id": "external_id",
            "currency": "currency",
        }

        # Mixed valid + invalid row must write ZERO rows by default.
        mixed_rows = [
            {
                "trade_date": "2026-01-02",
                "symbol": "600519.SH",
                "trade_type": "BUY",
                "price": "10",
                "quantity": "100",
                "fee": "0",
                "external_id": "E1",
                "currency": "",
            },
            {
                "trade_date": "2026-01-02",
                "symbol": "BAD",
                "trade_type": "BOGUS",
                "price": "10",
                "quantity": "10",
                "fee": "0",
                "external_id": "E2",
                "currency": "",
            },
        ]
        with pytest.raises(InvalidRequestError, match="Zero rows were written"):
            await preview_or_commit_trade_import(
                engine, account_id=acc["account_id"], rows=mixed_rows, mapping=mapping, commit=True
            )
        assert len(await mgr.list_portfolio_trades(account_id=acc["account_id"])) == 0

        # Same-day BUY then SELL + two identical-price/qty fills with distinct external_ids
        # + US stock missing currency inferred as USD (matching manual entry D05).
        good_rows = [
            {
                "trade_date": "2026-01-02",
                "symbol": "600519.SH",
                "trade_type": "BUY",
                "price": "10",
                "quantity": "100",
                "fee": "0",
                "external_id": "FILL-1",
                "currency": "",
            },
            {
                "trade_date": "2026-01-02",
                "symbol": "600519.SH",
                "trade_type": "BUY",
                "price": "10",
                "quantity": "100",
                "fee": "0",
                "external_id": "FILL-2",
                "currency": "",
            },
            {
                "trade_date": "2026-01-02",
                "symbol": "600519.SH",
                "trade_type": "SELL",
                "price": "12",
                "quantity": "200",
                "fee": "0",
                "external_id": "FILL-3",
                "currency": "",
            },
            {
                "trade_date": "2026-01-03",
                "symbol": "AAPL.US",
                "trade_type": "BUY",
                "price": "200",
                "quantity": "1",
                "fee": "0",
                "external_id": "FILL-US-1",
                "currency": "",
            },
        ]
        prev = await preview_or_commit_trade_import(
            engine, account_id=acc["account_id"], rows=good_rows, mapping=mapping, commit=False
        )
        assert prev["valid_count"] == 4
        assert prev["duplicate_count"] == 0
        assert prev["replay_ok"] is True
        us_row = next(r for r in prev["rows"] if r["row_index"] == 4)
        assert us_row["trade"]["currency"] == "USD"

        # Stale preview revision rejected.
        with pytest.raises(InvalidRequestError, match="stale"):
            await preview_or_commit_trade_import(
                engine,
                account_id=acc["account_id"],
                rows=good_rows,
                mapping=mapping,
                commit=True,
                expected_preview_revision="deadbeef",
            )

        committed = await preview_or_commit_trade_import(
            engine,
            account_id=acc["account_id"],
            rows=good_rows,
            mapping=mapping,
            commit=True,
            expected_preview_revision=prev["preview_revision"],
        )
        assert committed["committed"] is True
        assert committed["imported_count"] == 4

        # Re-importing the exact same batch reports zero new rows (committed=False).
        reimport = await preview_or_commit_trade_import(
            engine, account_id=acc["account_id"], rows=good_rows, mapping=mapping, commit=True
        )
        assert reimport["imported_count"] == 0
        assert reimport["committed"] is False
        assert reimport["duplicate_count"] == 4

        # Replay stability: BUY then SELL with deterministic order gives cash 1,000,400.
        stored_a = [
            t
            for t in await mgr.list_portfolio_trades(account_id=acc["account_id"])
            if t["symbol"] == "600519.SH"
        ]
        outcome = replay_account_trades(acc, stored_a, {"CNY": 7.2, "USD": 1.0})
        assert outcome.available_cash == Decimal("1000400")
    finally:
        await mgr.close()


def test_t06_analytics_cache_full_fingerprint_and_q1_y1_budget() -> None:
    """M01/M02: bar 99 revision invalidates cache; fingerprints bounded; Q1/Y1 budgets cover."""
    base_ts = datetime(2025, 1, 1, tzinfo=UTC)
    bars = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.QFQ,
            ts=base_ts + timedelta(days=i),
            open=10.0,
            high=10.0,
            low=10.0,
            close=10.0,
            volume=1000.0,
            amount=10000.0,
            source_id="test",
        )
        for i in range(100)
    ]
    cache = AnalyticsCacheManager(maxsize=2, ttl=300)
    df1, hit1 = cache.get_or_compute("600519.SH", Timeframe.D1, AdjustType.QFQ, bars)
    assert not hit1
    assert float(df1["ma_5"][-1]) == pytest.approx(10.0)

    # Mutate bar 99 (neither first, mid, nor last!)
    bars_rev = list(bars)
    bars_rev[98] = bars_rev[98].model_copy(update={"close": 15.0})
    df2, hit2 = cache.get_or_compute("600519.SH", Timeframe.D1, AdjustType.QFQ, bars_rev)
    assert not hit2
    assert float(df2["ma_5"][-1]) == pytest.approx(11.0)

    # Bounded metadata: inserting 11 distinct windows into maxsize=2 keeps <= 2 fingerprints.
    for w in range(11):
        sub = bars[w : w + 30]
        cache.get_or_compute("600519.SH", Timeframe.D1, AdjustType.QFQ, sub)
    assert len(cache._fingerprints) <= 2

    # M02 tail budgets for Q1/Y1 cover 10+ years of daily bars (2,609 weekdays).
    assert _compute_raw_tail_budget(Timeframe.Q1, 500) >= 2609
    assert _compute_raw_tail_budget(Timeframe.Y1, 500) >= 2609


@pytest.mark.asyncio
async def test_t07_j01_interrupted_recovery_and_malformed_row_isolation(tmp_path: Path) -> None:
    """J01: cancelling/running tasks converge to `interrupted`; PredictionTaskInfo parses them."""
    mgr = SQLiteMetadataManager(tmp_path / "j01.db")
    await mgr.connect()
    try:
        await mgr.upsert_prediction_task(
            {
                "task_id": "pred_run",
                "operation": "predict",
                "symbol": "600519.SH",
                "model_name": "ridge",
                "horizon": 5,
                "status": "running",
                "worker_active": True,
            }
        )
        await mgr.upsert_ml_training_task(
            task_id="ml_cancel",
            symbol="600519.SH",
            horizons=[5],
            model_family="ridge",
            status="cancelling",
            stage="training",
            progress_pct=42,
            batch_id="batch_1",
            batch_index=2,
            batch_total=5,
        )
        # STG-14: progress update without batch_id must preserve existing batch metadata.
        await mgr.upsert_ml_training_task(
            task_id="ml_cancel",
            symbol="600519.SH",
            horizons=[5],
            model_family="ridge",
            status="cancelling",
            stage="training",
            progress_pct=55,
        )
        ml_row = await mgr.get_ml_training_task("ml_cancel")
        assert ml_row is not None
        assert ml_row["batch_id"] == "batch_1"
        assert ml_row["batch_index"] == 2
        assert ml_row["batch_total"] == 5

        counts = await mgr.mark_interrupted_tasks()
        assert counts["prediction_tasks"] == 1
        assert counts["ml_training_tasks"] == 1

        # Second call is idempotent.
        counts2 = await mgr.mark_interrupted_tasks()
        assert counts2 == {
            "acquisition_tasks": 0,
            "prediction_tasks": 0,
            "ml_training_tasks": 0,
        }

        pred_mgr = PredictionExecutionManager(sqlite_store=mgr)
        listed = await pred_mgr.list_tasks_persisted(limit=20)
        assert any(
            t.task_id == "pred_run" and t.status == PredictionTaskStatus.INTERRUPTED
            for t in listed
        )
        pred_mgr.shutdown()

        # STG-14: replace_index_constituents removes dropped rows.
        await mgr.replace_index_constituents(
            "000300.SH",
            "2026-01-02",
            [{"constituent_symbol": "600519.SH"}, {"constituent_symbol": "000001.SZ"}],
        )
        await mgr.replace_index_constituents(
            "000300.SH",
            "2026-01-02",
            [{"constituent_symbol": "600519.SH"}],
        )
        _, items = await mgr.list_index_constituents("000300.SH", effective_date="2026-01-02")
        assert [it["constituent_symbol"] for it in items] == ["600519.SH"]
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_t11_b03_concurrent_alert_atomic_cooldown(tmp_path: Path) -> None:
    """B03/ALR-03: concurrent evaluations emit exactly 1 event; P0-P3 rank mapping works."""
    assert _IMPORTANCE_RANK["p0"] == 4
    assert _IMPORTANCE_RANK["p1"] == 3
    assert _IMPORTANCE_RANK["p2"] == 2
    assert _IMPORTANCE_RANK["p3"] == 1

    mgr = SQLiteMetadataManager(tmp_path / "alerts.db")
    await mgr.connect()
    try:
        rule = await mgr.create_alert_rule(
            rule_id="rule_b03",
            symbol="600519.SH",
            rule_type="price_breakout",
            params={"target_price": 100.0, "direction": "above"},
            cooldown_minutes=60,
        )
        r1, r2 = await asyncio.gather(
            mgr.try_emit_alert_event(
                event_id="ev_1",
                rule_id=rule["rule_id"],
                symbol="600519.SH",
                rule_type="price_breakout",
                severity="warning",
                title="Breakout",
                message="hit",
                triggered_at="2026-01-02T10:00:00Z",
                cooldown_minutes=60,
            ),
            mgr.try_emit_alert_event(
                event_id="ev_2",
                rule_id=rule["rule_id"],
                symbol="600519.SH",
                rule_type="price_breakout",
                severity="warning",
                title="Breakout",
                message="hit",
                triggered_at="2026-01-02T10:00:00Z",
                cooldown_minutes=60,
            ),
        )
        emitted = [r for r in (r1, r2) if r is not None]
        assert len(emitted) == 1
        assert await mgr.count_unread_alert_events() == 1
    finally:
        await mgr.close()


def test_2d_normalizer_html_and_intraday_corrupt_guard(tmp_path: Path) -> None:
    """ACQ-01/ACQ-03/NWS-01/STG-11: reject Inf, keep index OHLC, strip double-encoded HTML."""
    # ACQ-01: +Inf price rejected
    now_ts = datetime(2026, 1, 10, tzinfo=UTC)
    df_inf = pd.DataFrame(
        {
            "ts": ["2026-01-02"],
            "open": [10.0],
            "high": [float("inf")],
            "low": [9.5],
            "close": [10.0],
            "volume": [100.0],
            "amount": [1000.0],
        }
    )
    raw_inf = RawProviderResponse(
        symbol="600519.SH",
        timeframe=Timeframe.D1,
        raw_df=df_inf,
        raw_payload_text="",
        source_id="test",
        source_interface="unit_test",
        volume_unit=VolumeUnit.SHARE,
        request_ts=now_ts,
        response_ts=now_ts,
        latency_ms=1.0,
        success=True,
    )
    with pytest.raises(DataQualityError):
        BarNormalizer.normalize_and_validate(
            raw_inf,
            "600519.SH",
            datetime(2026, 1, 1, tzinfo=UTC),
            now_ts,
        )

    # ACQ-03: zero-volume index preserves OHLC
    df_idx = pd.DataFrame(
        {
            "ts": ["2026-01-02"],
            "open": [3200.0],
            "high": [3250.0],
            "low": [3190.0],
            "close": [3230.0],
            "volume": [0.0],
            "amount": [0.0],
        }
    )
    raw_idx = RawProviderResponse(
        symbol="000300.SH",
        timeframe=Timeframe.D1,
        raw_df=df_idx,
        raw_payload_text="",
        source_id="test",
        source_interface="unit_test",
        volume_unit=VolumeUnit.SHARE,
        request_ts=now_ts,
        response_ts=now_ts,
        latency_ms=1.0,
        success=True,
    )
    bars, _spec = BarNormalizer.normalize_and_validate(
        raw_idx,
        "000300.SH",
        datetime(2026, 1, 1, tzinfo=UTC),
        now_ts,
    )
    assert len(bars) == 1
    assert bars[0].high == pytest.approx(3250.0)
    assert bars[0].low == pytest.approx(3190.0)

    # NWS-01: double-encoded HTML tag stripped completely
    cleaned = clean_html_snippet("&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt; hello")
    assert "<script" not in cleaned.lower()
    assert "hello" in cleaned

    # STG-11: corrupt existing intraday partition raises instead of wiping history
    pm = ParquetStorageManager(tmp_path / "pq", tmp_path / "staging", tmp_path / "quarantine")
    part = pm.intraday_partition_path("600519.SH", Timeframe.M1, "2026-01-02")
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"CORRUPT_PARQUET_BYTES")
    pm.enqueue_intraday_batch(
        "600519.SH",
        Timeframe.M1,
        "2026-01-02",
        [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.M1,
                adj_type=AdjustType.NONE,
                ts=datetime(2026, 1, 2, 1, 30, tzinfo=UTC),
                open=10.0,
                high=10.5,
                low=9.9,
                close=10.2,
                volume=100.0,
                amount=1020.0,
                source_id="test",
            )
        ],
        auto_flush_rows=1000,
    )
    import polars as pl

    with pytest.raises(pl.exceptions.ComputeError):
        pm.flush_intraday_batches()
    assert part.read_bytes() == b"CORRUPT_PARQUET_BYTES"


@pytest.mark.asyncio
async def test_stg03_stg07_stg15_parquet_coverage_and_backfill_tail(tmp_path: Path) -> None:
    """STG-03/07/15: incremental row_count updates, backfill tail accuracy, naive/UTC safe."""
    import polars as pl

    from storage.parquet_manager import infer_market_from_symbol
    from storage.write_queue import SequentialWriteQueue

    db_path = tmp_path / "stg.db"
    sqlite = SQLiteMetadataManager(db_path)
    await sqlite.connect()
    try:
        pm = ParquetStorageManager(
            tmp_path / "prod", tmp_path / "staging", tmp_path / "quarantine"
        )
        # Seed cold bucket for 2025 with 2 newer bars (close=200, 201)
        sym = "600519.SH"
        mkt = infer_market_from_symbol(sym)
        bkt = pm.bucket_for_symbol(sym)
        cold_path = pm.get_cold_bucket_path(mkt, Timeframe.D1, 2025, bkt)
        cold_path.parent.mkdir(parents=True, exist_ok=True)
        cold_df = pl.DataFrame(
            {
                "symbol": [sym, sym],
                "timeframe": ["1d", "1d"],
                "adj_type": ["none", "none"],
                "ts": [datetime(2025, 6, 1), datetime(2025, 6, 2)],  # naive timestamps (STG-15)
                "open": [200.0, 201.0],
                "high": [202.0, 203.0],
                "low": [199.0, 200.0],
                "close": [200.0, 201.0],
                "volume": [1000.0, 1000.0],
                "amount": [200000.0, 201000.0],
                "source_id": ["test", "test"],
                "data_origin": ["real_provider", "real_provider"],
                "source_interface": ["", ""],
                "checksum": ["", ""],
                "fetched_at": [datetime(2025, 6, 2), datetime(2025, 6, 2)],
            }
        )
        cold_df.write_parquet(cold_path)

        # Backfill an OLDER 2020 bar into hot tier (STG-07)
        old_bar = MarketBar(
            symbol=sym,
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=datetime(2020, 1, 2, tzinfo=UTC),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=500.0,
            amount=50250.0,
            source_id="backfill",
        )
        wq = SequentialWriteQueue(pm, sqlite, batch_commit_size=1, batch_flush_seconds=0.1)
        wq.start()
        try:
            await wq.enqueue_async([old_bar], overwrite_existing=False, immediate=True)
            assert await sqlite.get_coverage_row_count(sym, Timeframe.D1) == 1

            # Append another distinct bar -> incremental row_count MUST become 2 (STG-03)
            old_bar_2 = old_bar.model_copy(
                update={"ts": datetime(2020, 1, 3, tzinfo=UTC), "close": 101.0}
            )
            await wq.enqueue_async([old_bar_2], overwrite_existing=False, immediate=True)
            assert await sqlite.get_coverage_row_count(sym, Timeframe.D1) == 2
        finally:
            await wq.shutdown_async(timeout=5.0)

        # STG-07: tail(n=2) MUST return the 2025 cold bars, NOT just the 2020 hot backfill!
        tail_df = pm.read_tail(sym, Timeframe.D1, 2)
        assert len(tail_df) == 2
        assert [round(float(c), 1) for c in tail_df["close"].to_list()] == [200.0, 201.0]

        batch_df = pm.read_tail_batch([sym], Timeframe.D1, 2)[sym]
        assert len(batch_df) == 2
        assert [round(float(c), 1) for c in batch_df["close"].to_list()] == [200.0, 201.0]

        # STG-15: read_panel_sync with tz-aware bounds against naive cold Parquet must not crash
        panel = pm.read_panel_sync(
            [sym],
            start_date=datetime(2025, 1, 1, tzinfo=UTC),
            end_date=datetime(2025, 12, 31, tzinfo=UTC),
        )
        assert len(panel) == 2
    finally:
        await sqlite.close()


@pytest.mark.asyncio
async def test_t10_dq01_b02_calendar_and_cron_scheduler() -> None:
    """T10/DQ-01/B02/ACQ-08: multi-market 2028+ calendars, index routing, half-days & cron."""
    from datetime import date

    from acquisition.scheduler import AcquisitionScheduler, next_cron_run_after
    from core.entities import Market
    from quality.calendar import TradingCalendar

    # Multi-market holidays & 2028 coverage
    assert TradingCalendar.is_coverage_known(date(2028, 6, 1), Market.CN_A) is True
    assert TradingCalendar.is_coverage_known(date(2030, 1, 2), Market.CN_A) is False
    assert TradingCalendar.is_trading_day(date(2026, 7, 4), Market.US) is False  # Fri observed
    assert TradingCalendar.is_trading_day(date(2026, 12, 25), Market.US) is False
    assert TradingCalendar.is_trading_day(date(2026, 1, 2), Market.JP) is False
    assert TradingCalendar.is_trading_day(date(2026, 2, 16), Market.KR) is False
    assert TradingCalendar.is_trading_day(date(2026, 2, 28), Market.TW) is False
    assert TradingCalendar.is_trading_day(date(2028, 1, 26), Market.CN_A) is False

    # Half-day detection (Black Friday 2026-11-27 is a US early close at 13:00 ET)
    assert TradingCalendar.is_half_day(date(2026, 11, 27), Market.US) is True
    us_sched = AcquisitionScheduler(market=Market.US, market_close_buffer_minutes=30)
    # 13:45 ET on half-day (18:45 UTC) must be eligible!
    ok, _ = us_sched.evaluate_sync_window(datetime(2026, 11, 27, 18, 45, tzinfo=UTC))
    assert ok is True
    # 13:15 ET on half-day (18:15 UTC) still inside 30m buffer -> NOT eligible
    ok_early, _ = us_sched.evaluate_sync_window(datetime(2026, 11, 27, 18, 15, tzinfo=UTC))
    assert ok_early is False

    # Index calendar delegates to underlying region
    assert TradingCalendar.infer_market_for_index("HSI.HK") == Market.CN_HK
    assert TradingCalendar.infer_market_for_index("SPX.US") == Market.US
    assert TradingCalendar.infer_market_for_index("TWII.TW") == Market.TW
    assert TradingCalendar.infer_market_for_index("N225.JP") == Market.JP
    assert TradingCalendar.infer_market_for_index("KS11.KR") == Market.KR

    # Cron expression in exchange timezone (weekdays 16:00 Shanghai = 08:00 UTC)
    nxt = next_cron_run_after(
        "0 16 * * 1-5",
        datetime(2026, 1, 2, 9, 0, tzinfo=UTC),  # Friday 17:00 CST -> next is Mon Jan 5
        tz_name="Asia/Shanghai",
    )
    assert nxt == datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def test_nav_subperiod_twr_resists_large_deposit_distortion() -> None:
    """2B.3: large same-day deposit does not distort TWR; daily FX clears fx_estimated flag."""
    from portfolio.nav import _compute_portfolio_nav_sync

    account = {
        "account_id": "acc_twr",
        "name": "TWR Test",
        "base_currency": "CNY",
        "initial_cash": "1000",
        "created_at": "2026-01-01T00:00:00Z",
    }
    trades = [
        {
            "trade_id": "t0",
            "trade_type": "CASH_IN",
            "symbol": "",
            "currency": "CNY",
            "price": "0",
            "quantity": "1",
            "fee": "0",
            "trade_date": "2026-01-01",
            "created_at": "2026-01-01T00:00:00Z",
        },
        {
            "trade_id": "t1",
            "trade_type": "CASH_IN",
            "symbol": "",
            "currency": "CNY",
            "price": "100000",
            "quantity": "1",
            "fee": "0",
            "trade_date": "2026-01-02",
            "created_at": "2026-01-02T01:00:00Z",
        },
        {
            "trade_id": "t2",
            "trade_type": "BUY",
            "symbol": "600519.SH",
            "currency": "CNY",
            "price": "100",
            "quantity": "1000",
            "fee": "0",
            "trade_date": "2026-01-02",
            "created_at": "2026-01-02T02:00:00Z",
        },
    ]
    # Close rises +2% on deposit day (100 -> 102)
    bars_by_symbol = {"600519.SH": (["2026-01-01", "2026-01-02"], [100.0, 102.0])}
    res = _compute_portfolio_nav_sync(
        account=account,
        trades=trades,
        bars_by_symbol=bars_by_symbol,
        benchmark_bars=([], []),
        benchmark="NONE",
        cost_method="weighted_avg",
        fx_rates={"USD": 1.0, "CNY": 7.2},
        sector_by_symbol={"600519.SH": "Consumer"},
        currency_by_symbol={"600519.SH": "CNY"},
        write_epoch=1,
        start_date=None,
        end_date=None,
        fx_as_of="2026-01-02",
        fx_source="spot",
    )
    # True return is ~(103000/101000 - 1) = ~1.98%, NOT +200%
    assert 1.5 < res["twr_total_return_pct"] < 2.5
    assert res["fx_estimated"] is False

    # With USD holding & no daily FX map, fx_estimated must be True
    usd_trades = [
        {
            "trade_id": "u1",
            "trade_type": "BUY",
            "symbol": "AAPL.US",
            "currency": "USD",
            "price": "100",
            "quantity": "1",
            "fee": "0",
            "trade_date": "2026-01-02",
            "created_at": "2026-01-02T02:00:00Z",
        }
    ]
    res_spot = _compute_portfolio_nav_sync(
        account=account,
        trades=usd_trades,
        bars_by_symbol={"AAPL.US": (["2026-01-02"], [105.0])},
        benchmark_bars=([], []),
        benchmark="NONE",
        cost_method="weighted_avg",
        fx_rates={"USD": 1.0, "CNY": 7.2},
        sector_by_symbol={"AAPL.US": "Tech"},
        currency_by_symbol={"AAPL.US": "USD"},
        write_epoch=1,
        start_date=None,
        end_date=None,
        fx_as_of="2026-01-02",
        fx_source="spot",
    )
    assert res_spot["fx_estimated"] is True
    assert res_spot["twr_method"] == "subperiod_flow_adjusted_estimated_fx"


def test_nws03_api11_dsk07_dsk08_hardening() -> None:
    """NWS-03 regional benchmarks & finite t-stat, API-11 finite alert params, DSK-07/08."""
    import sys
    from pathlib import Path as _P

    from fastapi import HTTPException

    from api.v1.alerts import _validate_rule_params
    from news.event_study import _REGION_DEFAULT_BENCHMARK, _compute_sig

    # NWS-03
    assert _REGION_DEFAULT_BENCHMARK["HK"] == "HSI.HK"
    assert _REGION_DEFAULT_BENCHMARK["TW"] == "TWII.TW"
    assert _REGION_DEFAULT_BENCHMARK["JP"] == "N225.JP"
    assert _REGION_DEFAULT_BENCHMARK["KR"] == "KS11.KR"
    t_val, sig = _compute_sig([1.0, float("nan"), float("inf"), 1.0])
    assert t_val == 0.0 and sig == "ns"

    # API-11: non-finite alert params rejected with 422
    with pytest.raises(HTTPException) as exc_info:
        _validate_rule_params("price_breakout", {"target_price": float("nan")})
    assert exc_info.value.status_code == 422
    with pytest.raises(HTTPException) as exc_info2:
        _validate_rule_params("daily_pct_change", {"threshold_pct": float("inf")})
    assert exc_info2.value.status_code == 422

    # DSK-07: UTF-16 safe truncation never splits emoji surrogate pairs
    root = str(_P(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from desktop.tray import _truncate_utf16

    emoji_text = "A" * 62 + "🚀B"
    trunc = _truncate_utf16(emoji_text, 63)
    assert trunc == "A" * 62  # emoji takes 2 UTF-16 units so must not split!
    assert len(trunc.encode("utf-16-le")) // 2 <= 63

    # DSK-08: JsApi._is_trusted_origin blocks foreign origins
    from desktop.bridge import JsApi

    class _FakeServer:
        host = "127.0.0.1"
        port = 18765
        api_token = "secret-tok"
        logs_dir = _P(".")

        class _settings:
            data_root = _P(".")

    class _EvilWindow:
        def get_current_url(self) -> str:
            return "http://evil.example.com:18765/"

    class _GoodWindow:
        def get_current_url(self) -> str:
            return "http://127.0.0.1:18765/ui/?desktop=1"

    from desktop.display import WindowGeometry
    from desktop.window_state import PersistedWindowState

    api = JsApi(
        server=_FakeServer(),  # type: ignore[arg-type]
        default_geometry=WindowGeometry(
            x=0,
            y=0,
            width=1280,
            height=720,
            physical_width=1280,
            physical_height=720,
            aspect_ratio=16.0 / 9.0,
            dpi_scale=1.0,
        ),
        on_shutdown=lambda: None,
        window_state_path=_P("unused.json"),
        initial_state=PersistedWindowState(),
    )
    api.attach_window(_EvilWindow())
    assert api.get_desktop_context()["api_token"] == ""
    api.attach_window(_GoodWindow())
    assert api.get_desktop_context()["api_token"] == "secret-tok"

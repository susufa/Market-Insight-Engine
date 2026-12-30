"""
tests/unit/test_v0113_research_and_reports.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Focused regression tests for v0.11.3 (`3A`-`3D`, `T08`-`T10`, `ML-05`-`08`, `ANL-01`-`05`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

from analysis.adjustment import compute_adjusted_bars
from analysis.backtest import (
    BacktestAllocationInput,
    BacktestRunRequest,
    _a_share_limit_ratio,
    _compute_signal_series,
    _rolling_std_vectorized,
    _rsi_vectorized,
    run_vectorized_backtest,
)
from analysis.indicators.momentum import compute_rsi
from analysis.indicators.volatility import compute_boll
from analysis.report_exporter import (
    ResearchReportExportRequest,
    export_research_report,
)
from api.app import create_app
from api.v1 import market as market_api
from config import get_settings
from core.entities import AdjustmentEvent, AdjustType, DataOrigin, MarketBar, Timeframe
from core.exceptions import InvalidRequestError
from core.security import clear_registered_secrets
from models.feature_pipeline import QuantFeaturePipeline
from models.metrics import MetricRegistry
from models.predictors.ensemble_predictor import EnsembleQuantPredictor
from models.predictors.factory import create_quant_predictor
from models.validation.fold_metrics import build_purged_splits
from news.event_study import _compute_event_study_sync, _infer_mcap_with_source
from portfolio.paper_journal import PaperTradingJournal, compute_strategy_version
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, SQLiteMetadataManager


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


def _make_bars(
    symbol: str,
    closes: list[float],
    *,
    opens: list[float] | None = None,
    volumes: list[float] | None = None,
    start: datetime = datetime(2025, 1, 2, 7, 0, tzinfo=UTC),
    adj_type: AdjustType = AdjustType.QFQ,
) -> list[MarketBar]:
    bars: list[MarketBar] = []
    for i, c in enumerate(closes):
        o = opens[i] if opens is not None else c
        v = volumes[i] if volumes is not None else 100_000.0
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=adj_type,
                ts=start + timedelta(days=i),
                open=o,
                high=max(o, c) * 1.01,
                low=min(o, c) * 0.99,
                close=c,
                volume=v,
                amount=c * v,
                source_id="test_v0113",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


# ── 3A · Timeline, target_mode, purging, ML-05/06, strict model matching ─── #


def test_3a_open_to_open_target_mode_and_future_invariance() -> None:
    closes = [10.0 + 0.1 * i + np.sin(i * 0.3) for i in range(110)]
    opens = [c * 0.995 for c in closes]
    bars = _make_bars("600519.SH", closes, opens=opens)

    with pytest.raises(ValueError, match="horizon=1"):
        QuantFeaturePipeline(horizon=5, target_mode="open_to_open")

    pipe = QuantFeaturePipeline(horizon=1, standardize=False, target_mode="open_to_open")
    X1, y1, d1, _ = pipe.extract_training_dataset(bars)
    assert len(d1) > 20
    assert len(pipe.last_label_end_dates) == len(d1)
    # First label end date must be strictly 2 bars ahead of feature date
    assert pipe.last_label_end_dates[0] > d1[0] + timedelta(days=1)

    # Perturbing tail future prices must not change earlier features or labels
    bars_perturbed = _make_bars(
        "600519.SH",
        closes[:-3] + [999.0, 1.0, 500.0],
        opens=opens[:-3] + [999.0, 1.0, 500.0],
    )
    pipe2 = QuantFeaturePipeline(horizon=1, standardize=False, target_mode="open_to_open")
    X2, y2, d2, _ = pipe2.extract_training_dataset(bars_perturbed)
    # Compare all rows whose label ends strictly before perturbation start (index 107)
    cutoff = bars[106].ts
    safe_idx = [i for i, ed in enumerate(pipe.last_label_end_dates) if ed <= cutoff]
    assert len(safe_idx) > 10
    np.testing.assert_allclose(X1[safe_idx], X2[safe_idx], atol=1e-12)
    np.testing.assert_allclose(y1[safe_idx], y2[safe_idx], atol=1e-12)

    # Strict label-end purging never shrinks gap
    splits = build_purged_splits(
        dates=d1,
        horizon=1,
        symbol="600519.SH",
        label_end_dates=pipe.last_label_end_dates,
    )
    for tr_idx, va_idx in splits:
        val_start = d1[va_idx[0]]
        assert all(pipe.last_label_end_dates[j] < val_start for j in tr_idx)


def test_3a_ml05_ml06_ensemble_small_oos_and_purge_guard() -> None:
    rng = np.random.default_rng(42)
    X_tiny = rng.normal(size=(22, 4))
    y_tiny = rng.normal(scale=0.01, size=22)
    ens = EnsembleQuantPredictor(horizon=10, candidate_families=("ridge",))
    with pytest.raises(ValueError, match="purge gap is never shrunk"):
        ens.fit_fold(X_tiny, y_tiny, feature_names=["f1", "f2", "f3", "f4"])

    # ML-05: < 5 OOS samples must NOT pass 1D oos_y_pred into predict_raw(X)
    ridge = create_quant_predictor("ridge", horizon=5, model_version="test", models_root=Path("."))
    ridge.fit_and_calibrate(
        X=rng.normal(size=(40, 4)),
        y=rng.normal(scale=0.01, size=40),
        feature_names=["f1", "f2", "f3", "f4"],
        train_end=datetime(2025, 3, 1, tzinfo=UTC),
    )
    ens5 = EnsembleQuantPredictor(horizon=5, candidate_families=("ridge",))
    ens5.bind_precomputed_members(
        feature_names=["f1", "f2", "f3", "f4"],
        train_end=datetime(2025, 3, 1, tzinfo=UTC),
        member_adapters={"ridge": ridge},
        weights_report={"weights": [{"model_family": "ridge", "weight": 1.0}]},
        y_all=rng.normal(scale=0.01, size=40),
        oos_y_true=np.array([0.01, -0.02, 0.005]),
        oos_y_pred=np.array([0.008, -0.01, 0.002]),
    )
    assert ens5.uncertainty_source == "fallback_small_sample"


@pytest.mark.asyncio
async def test_3a_t08_backtest_strict_model_matching_and_oos_cutoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    storage = await market_api.get_storage()
    try:
        bars = _make_bars("600519.SH", [10.0 + 0.1 * i for i in range(20)])
        await storage.write_bars(bars, overwrite_existing=True)

        # Fake catalog contains ONLY horizon=10 model, request asks horizon=5 + missing id
        async def _fake_catalog(**kwargs: Any) -> list[dict[str, Any]]:
            if kwargs.get("horizon") == 5:
                return []
            return [
                {
                    "model_id": "default-other",
                    "symbol": "600519.SH",
                    "horizon": 10,
                    "target_mode": "close_to_close",
                    "adj_type": "qfq",
                    "is_default": True,
                    "train_end": "2026-12-31",
                }
            ]

        import analysis.backtest as bt_mod

        monkeypatch.setattr(bt_mod, "build_unified_model_catalog", _fake_catalog)

        req = BacktestRunRequest(
            allocations=[BacktestAllocationInput(symbol="600519.SH", weight=1.0)],
            template="ai_signal",
            params={"horizon": 5, "model_id": "requested-missing", "buy_threshold_pct": 0.0},
            benchmark="NONE",
        )
        with pytest.raises(InvalidRequestError, match="unavailable or mismatched"):
            await run_vectorized_backtest(storage, req)

        # Now return matching horizon=5 model whose train_end is AFTER window end
        async def _future_catalog(**kwargs: Any) -> list[dict[str, Any]]:
            return [
                {
                    "model_id": "future-mdl",
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "target_mode": "close_to_close",
                    "adj_type": "qfq",
                    "is_default": True,
                    "train_end": "2026-12-31",
                }
            ]

        async def _fake_score(*args: Any, **kwargs: Any) -> tuple[dict[str, float], dict[str, Any]]:
            return {"2025-01-10": 0.02, "2025-01-11": 0.03}, {
                "benchmark_fallback": False,
                "breadth_fallback": True,
                "benchmark_coverage_ratio": 1.0,
            }

        monkeypatch.setattr(bt_mod, "build_unified_model_catalog", _future_catalog)
        monkeypatch.setattr(bt_mod, "run_in_compute_executor", _fake_score)

        req_future = BacktestRunRequest(
            allocations=[BacktestAllocationInput(symbol="600519.SH", weight=1.0)],
            template="ai_signal",
            params={"horizon": 5, "model_id": "future-mdl", "buy_threshold_pct": 0.0},
            benchmark="NONE",
            evaluation_mode="out_of_sample",
        )
        with pytest.raises(InvalidRequestError, match="No valid out-of-sample interval"):
            await run_vectorized_backtest(storage, req_future)
    finally:
        await storage.close()
        market_api._storage_engine = None


# ── 3B · Adjustment, indicators, Sortino, rules, mixed currency & scorecard ─ #


def test_3b_indicators_rules_scorecard_and_zero_threshold() -> None:
    closes = [10.0 + np.sin(i * 0.4) + 0.05 * i for i in range(40)]
    arr = np.array(closes, dtype=np.float64)
    s = pl.Series("close", closes)

    # Wilder RSI matches between indicator lib and backtest
    rsi_lib = compute_rsi(s, period=14).to_numpy()
    rsi_bt = _rsi_vectorized(arr, period=14)
    np.testing.assert_allclose(rsi_lib[14:], rsi_bt[14:], atol=1e-9)

    # BOLL std uses ddof=1 consistently
    upper, mid, lower = compute_boll(s, period=10, std_dev_multiplier=2.0)
    lib_std = ((upper - mid) / 2.0).to_numpy()
    bt_std = _rolling_std_vectorized(arr, 10)
    np.testing.assert_allclose(lib_std[9:], bt_std[9:], atol=1e-9)

    # Historical ChiNext & ST rules
    assert _a_share_limit_ratio("300750.SZ", trade_date="2020-08-21") == 0.10
    assert _a_share_limit_ratio("300750.SZ", trade_date="2020-08-24") == 0.20
    assert _a_share_limit_ratio("600000.SH", trade_date="2025-01-10", is_st=True) == 0.05

    # Zero threshold preserved strictly
    scores = np.array([0.001, -0.001, 0.0, 0.002])
    sig = _compute_signal_series(
        close=np.array([10.0, 10.1, 10.2, 10.3]),
        template="ai_signal",
        params={"buy_threshold_pct": 0.0, "sell_threshold_pct": 0.0},
        ai_scores=scores,
    )
    assert list(sig) == [1.0, 0.0, 1.0, 1.0]

    # Unified prediction scorecard
    card = MetricRegistry.compute_prediction_scorecard(
        np.array([0.02, -0.01, 0.0, 0.03, np.nan]),
        np.array([0.01, 0.01, 0.01, 0.0, 0.02]),
    )
    assert card.settled_count == 4
    assert card.unsettled_count == 1
    assert card.abstain_count == 1
    assert card.flat_actual_count == 1
    assert card.comparable_non_flat_count == 2
    assert card.directional_hit_rate == 0.5
    assert card.always_up_baseline_rate == 0.5


def test_3b_adjustment_same_day_sum_and_preserve_adj_type() -> None:
    bars = _make_bars("600519.SH", [100.0, 100.0, 100.0], adj_type=AdjustType.QFQ)
    # Empty events preserves original QFQ adj_type
    preserved = compute_adjusted_bars(bars, [], AdjustType.QFQ)
    assert all(b.adj_type == AdjustType.QFQ for b in preserved)

    # Pre-window event must be ignored; two same-day cash dividends sum to 10.0
    events = [
        AdjustmentEvent(
            symbol="600519.SH",
            ex_date=datetime(2024, 12, 1, tzinfo=UTC),
            cash_dividend=5.0,
        ),
        AdjustmentEvent(
            symbol="600519.SH",
            ex_date=datetime(2025, 1, 3, tzinfo=UTC),
            cash_dividend=4.0,
        ),
        AdjustmentEvent(
            symbol="600519.SH",
            ex_date=datetime(2025, 1, 3, tzinfo=UTC),
            cash_dividend=6.0,
        ),
    ]
    adj = compute_adjusted_bars(bars, events, AdjustType.HFQ)
    # P_cum=100, summed dividend=10 => P_ex=90 => factor = 100/90
    assert abs(adj[1].close - 100.0 * (100.0 / 90.0)) < 1e-2


@pytest.mark.asyncio
async def test_3b_mixed_currency_rejected_and_sortino_zero_downside(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    storage = await market_api.get_storage()
    try:
        await storage.write_bars(
            _make_bars("600519.SH", [10.0 + 0.2 * i for i in range(15)]),
            overwrite_existing=True,
        )
        await storage.write_bars(
            _make_bars("AAPL.US", [100.0 + i for i in range(15)]),
            overwrite_existing=True,
        )
        # Mixed currency rejected
        with pytest.raises(InvalidRequestError, match="Multi-currency"):
            await run_vectorized_backtest(
                storage,
                BacktestRunRequest(
                    allocations=[
                        BacktestAllocationInput(symbol="600519.SH", weight=0.5),
                        BacktestAllocationInput(symbol="AAPL.US", weight=0.5),
                    ],
                    benchmark="NONE",
                ),
            )
        # Monotonic rising series -> zero downside deviation -> sortino_computable=False
        res = await run_vectorized_backtest(
            storage,
            BacktestRunRequest(
                allocations=[BacktestAllocationInput(symbol="600519.SH", weight=1.0)],
                template="dual_ma",
                params={"fast_window": 2, "slow_window": 3},
                benchmark="NONE",
                commission_bps=0.0,
                stamp_duty_bps=0.0,
                slippage_bps=0.0,
            ),
        )
        assert res.metrics.sortino_computable is False
        assert res.metrics.sortino_ratio == 0.0
    finally:
        await storage.close()
        market_api._storage_engine = None


# ── 3C · Append-only paper trading journal & v18 -> v19 migration ────────── #


@pytest.mark.asyncio
async def test_3c_paper_journal_idempotency_freeze_recovery_and_v19_migration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)

    # First verify v18 -> v19 incremental migration
    db_path = tmp_path / "legacy_v18.db"
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute("PRAGMA user_version = 18;")
        await conn.commit()
    mgr = SQLiteMetadataManager(db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION == 19
    finally:
        await mgr.close()

    storage = await market_api.get_storage()
    try:
        journal = PaperTradingJournal(storage)
        sv1 = compute_strategy_version(strategy_name="ma", params={"fast": 5, "slow": 20})
        sv2 = compute_strategy_version(strategy_name="ma", params={"fast": 10, "slow": 30})
        assert sv1 != sv2

        sig1, created1 = await journal.record_signal(
            strategy_version=sv1,
            symbol="600519.SH",
            signal_date="2025-02-03",
            data_digest="abc123",
            target_weight=0.5,
            planned_entry_date="2025-02-04",
        )
        sig1_dup, created2 = await journal.record_signal(
            strategy_version=sv1,
            symbol="600519.SH",
            signal_date="2025-02-03",
            data_digest="DIFFERENT_SHOULD_NOT_OVERWRITE",
            target_weight=0.9,
        )
        assert created1 is True
        assert created2 is False
        assert sig1_dup["signal_id"] == sig1["signal_id"]
        assert sig1_dup["target_weight"] == 0.5

        fill1, f_created1 = await journal.record_fill(
            signal_id=sig1["signal_id"],
            idempotency_key="idem-fill-1",
            trade_date="2025-02-04",
            side="BUY",
            quantity=100.0,
            price=1500.0,
            fee=45.0,
        )
        fill1_dup, f_created2 = await journal.record_fill(
            signal_id=sig1["signal_id"],
            idempotency_key="idem-fill-1",
            trade_date="2025-02-04",
            side="BUY",
            quantity=100.0,
            price=1500.0,
        )
        assert f_created1 is True and f_created2 is False
        assert fill1_dup["fill_id"] == fill1["fill_id"]
        pos = await journal.replay_positions(sv1)
        assert pos["600519.SH"]["quantity"] == 100.0

        # Downtime recovery: expired unfilled signal marked MISSED
        sig_old, _ = await journal.record_signal(
            strategy_version=sv1,
            symbol="000001.SZ",
            signal_date="2025-02-05",
            data_digest="d1",
            target_weight=0.2,
            planned_entry_date="2025-02-06",
        )
        missed = await journal.mark_missed_signals(strategy_version=sv1, current_date="2025-02-10")
        assert sig_old["signal_id"] in missed

        # Middle-date price revision freezes new signals until audited unfreeze
        base_bars = [
            {
                "trade_date": "2025-02-01",
                "open": 10, "high": 10, "low": 10, "close": 10, "volume": 100,
            },
            {
                "trade_date": "2025-02-02",
                "open": 11, "high": 11, "low": 11, "close": 11, "volume": 100,
            },
            {
                "trade_date": "2025-02-03",
                "open": 12, "high": 12, "low": 12, "close": 12, "volume": 100,
            },
        ]
        st_ok = await journal.check_data_integrity_and_maybe_freeze(
            strategy_version=sv1, bars=base_bars
        )
        assert st_ok["frozen"] is False

        revised_bars = [
            base_bars[0],
            {
                "trade_date": "2025-02-02",
                "open": 11, "high": 11, "low": 11, "close": 9.5, "volume": 100,
            },
            base_bars[2],
        ]
        st_frozen = await journal.check_data_integrity_and_maybe_freeze(
            strategy_version=sv1, bars=revised_bars
        )
        assert st_frozen["frozen"] is True
        assert "2025-02-02" in st_frozen["freeze_reason"]

        with pytest.raises(InvalidRequestError, match="FROZEN"):
            await journal.record_signal(
                strategy_version=sv1,
                symbol="600519.SH",
                signal_date="2025-02-11",
                data_digest="x",
                target_weight=0.1,
            )

        st_unfrozen = await journal.unfreeze_strategy(
            strategy_version=sv1, reason="Reviewed restatement"
        )
        assert st_unfrozen["frozen"] is False
    finally:
        await storage.close()
        market_api._storage_engine = None


# ── 3D · Audit 8-day snapshot replay, report exporter & event study R05 ──── #


@pytest.mark.asyncio
async def test_3d_t09_eight_day_snapshot_hash_and_run_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    seq1 = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0]
    seq2 = [10.0, 11.0, 12.0, 13.0, 10.0, 10.0, 16.0, 17.0]

    storage = await market_api.get_storage()
    try:
        await storage.write_bars(_make_bars("600519.SH", seq1), overwrite_existing=True)
        r1 = await run_vectorized_backtest(
            storage,
            BacktestRunRequest(
                allocations=[BacktestAllocationInput(symbol="600519.SH", weight=1.0)],
                template="dual_ma",
                params={"fast_window": 2, "slow_window": 3},
                benchmark="NONE",
            ),
        )
        await storage.write_bars(_make_bars("600519.SH", seq2), overwrite_existing=True)
        r2 = await run_vectorized_backtest(
            storage,
            BacktestRunRequest(
                allocations=[BacktestAllocationInput(symbol="600519.SH", weight=1.0)],
                template="dual_ma",
                params={"fast_window": 2, "slow_window": 3},
                benchmark="NONE",
            ),
        )
        assert r1.data_snapshot_sha256 != r2.data_snapshot_sha256
        assert r1.run_id != r2.run_id
    finally:
        await storage.close()
        market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        fetch_r = client.get(f"/api/v1/analysis/backtest/runs/{r1.run_id}")
        assert fetch_r.status_code == 200
        assert fetch_r.json()["data_snapshot_sha256"] == r1.data_snapshot_sha256


def test_3d_t09_report_exporter_cjk_basket_101_trades_and_zero_nav() -> None:
    long_basket = [f"00000{i}.SH" for i in range(1, 10)]  # 9 symbols (>80 chars if joined)
    trades_101 = [
        {
            "trade_date": (datetime(2025, 1, 1) + timedelta(days=i)).strftime("%Y-%m-%d"),
            "symbol": "600519.SH",
            "side": "BUY" if i % 2 == 0 else "SELL",
            "quantity": 100,
            "price": 100.0 + i,
            "fee": 5.0,
            "status": "FILLED",
        }
        for i in range(101)
    ]
    req = ResearchReportExportRequest(
        report_type="backtest",
        format="markdown",
        title="组合回测验证报告",
        symbol="MULTI",
        basket=long_basket,
        run_id="run_test1234",
        metrics={f"kpi_{i}": f"{i}.0" for i in range(25)},
        series=[
            {"trade_date": "2025-01-01", "portfolio_nav": 1.0},
            {"trade_date": "2025-01-02", "portfolio_nav": 0.0},
        ],
        trades=trades_101,
    )
    md = export_research_report(req)
    md_text = md.content_bytes.decode("utf-8")
    assert "Latest 100 of 101" in md_text
    assert "2025-01-01" not in md_text.split("## Trade")[1]  # 1st excluded
    assert "2025-04-11" in md_text.split("## Trade")[1]      # 101st included
    assert "run_test1234" in md.filename

    html_res = export_research_report(req.model_copy(update={"format": "html"}))
    html_text = html_res.content_bytes.decode("utf-8")
    assert "Latest 100 of 101" in html_text
    assert "0.000" in html_text  # zero NAV preserved!

    pdf_res = export_research_report(req.model_copy(update={"format": "pdf"}))
    assert pdf_res.cjk_font_available is False
    assert "CJK font" in pdf_res.export_warning
    assert pdf_res.displayed_trades == 100
    assert pdf_res.total_trades == 101
    assert b"/Count 3" in pdf_res.content_bytes or b"/Count 4" in pdf_res.content_bytes


def test_3d_t10_event_study_symbol_first_missing_benchmark_and_dedup() -> None:
    bucket, source = _infer_mcap_with_source("601234.SH", "stock")
    assert bucket == "unknown" and source == "unknown"

    sym_bars = [
        {
            "trade_date": f"2025-01-0{d}",
            "open": 10.0,
            "high": 10.5,
            "low": 9.5,
            "close": 10.0 + d * 0.2,
            "volume": 1000.0,
        }
        for d in range(1, 10)
    ]
    ev = {
        "news_id": "n1",
        "title": "Test earnings beat",
        "published_at": "2025-01-02T03:00:00Z",
        "symbol": "601234.SH",
        "asset_type": "stock",
        "sentiment_polarity": "bullish",
    }
    res = _compute_event_study_sync(
        raw_events=[ev, dict(ev)],  # duplicate
        bars_by_symbol={"601234.SH": sym_bars},
        benchmark_bars_by_code={},  # benchmark MISSING
        benchmark_override=None,
        event_type_filter=None,
        matrix_mode="sector_mcap",
        matrix_window="t_plus_1",
    )
    assert res["summary"]["excluded_duplicate_count"] == 1
    assert res["summary"]["excluded_missing_benchmark_count"] == 1
    rec = res["valid_records"][0]
    assert rec["benchmark_status"] == "benchmark_missing"
    assert rec["mcap_bucket"] == "unknown"
    assert rec["raw_by_window"]["t_plus_1"] is not None
    assert rec["car_by_window"]["t_plus_1"] is None  # NOT silently raw return!

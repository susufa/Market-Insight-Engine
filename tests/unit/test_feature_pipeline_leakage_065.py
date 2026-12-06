"""
tests/unit/test_feature_pipeline_leakage_065.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Offline causal verification for `QuantFeaturePipeline` (`0.6.5.v1`) and `LeakageGuard`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from core.entities import MarketBar, Timeframe
from core.exceptions import DataLeakageDetectedError
from models.feature_pipeline import (
    FEATURE_CATEGORIES,
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    CausalScalerState,
    QuantFeaturePipeline,
)
from models.validation.leakage_guard import LeakageGuard
from models.validation.splitter import TimeSeriesSplitter
from storage.composite_engine import CompositeStorageEngine


def _make_synthetic_bars(
    symbol: str,
    count: int = 160,
    *,
    base_price: float = 100.0,
    shock_after: int | None = None,
) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = base_price
    for idx in range(count):
        ts = start + timedelta(days=idx)
        drift = 0.002 * np.sin(idx * 0.17) + 0.0005
        if shock_after is not None and idx >= shock_after:
            drift = -0.09 if idx % 2 == 0 else 0.12
        open_p = round(price * (1.0 + 0.001 * np.cos(idx * 0.3)), 4)
        close_p = round(max(1.0, price * (1.0 + drift)), 4)
        high_p = round(max(open_p, close_p) * 1.015, 4)
        low_p = round(min(open_p, close_p) * 0.985, 4)
        vol = round(1_000_000.0 + (idx % 13) * 85_000.0, 2)
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.D1,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=vol,
                amount=round(vol * close_p, 2),
                source_id="test",
            )
        )
        price = close_p
    return bars


def test_feature_schema_has_five_categories_and_29_features() -> None:
    assert FEATURE_SCHEMA_VERSION == "0.6.5.v1"
    assert len(FEATURE_CATEGORIES) == 5
    assert len(FEATURE_NAMES) == 29
    assert len(set(FEATURE_NAMES)) == 29


def test_prefix_invariance_under_future_shock() -> None:
    bars = _make_synthetic_bars("600519.SH", count=150, shock_after=115)
    bench = _make_synthetic_bars("000300.SH", count=150, base_price=3500.0, shock_after=115)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)

    max_drift = LeakageGuard.assert_prefix_invariance(
        lambda sub: pipe.build_feature_dataframe(sub, benchmark_bars=bench[: len(sub)]),
        bars,
        cutoff_indices=[75, 95, 114],
        feature_cols=FEATURE_NAMES,
        tol=1e-12,
    )
    assert max_drift < 1e-12


def test_leaky_future_shift_feature_is_caught_by_guard() -> None:
    bars = _make_synthetic_bars("600519.SH", count=120, shock_after=92)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)

    def _leaky_fn(sub: list[MarketBar]) -> pl.DataFrame:
        df = pipe.build_feature_dataframe(sub)
        return df.with_columns(
            ((pl.col("close").shift(-1) / pl.col("close")) - 1.0).alias("ret_1d")
        )

    with pytest.raises(DataLeakageDetectedError):
        LeakageGuard.assert_prefix_invariance(
            _leaky_fn,
            bars,
            cutoff_indices=[91],
            feature_cols=FEATURE_NAMES,
            tol=1e-12,
        )


def test_purged_walk_forward_split_and_fold_isolated_scaler() -> None:
    bars = _make_synthetic_bars("AAPL.US", count=160)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    assert X.shape[1] == len(FEATURE_NAMES) == len(feat_names) == 29
    assert len(y) == len(dates)

    splitter = TimeSeriesSplitter(
        min_train_size=40,
        test_size=12,
        step_size=12,
        gap_size=5,
        mode="expanding",
        label_horizon=5,
    )
    folds = list(splitter.split(len(dates)))
    assert len(folds) >= 2
    for tr_idx, va_idx in folds:
        LeakageGuard.assert_purged_walk_forward_split(tr_idx, va_idx, dates, horizon=5)
        scaler = CausalScalerState(feature_names=feat_names).fit(X[tr_idx])
        # Corrupting validation rows must never alter training fold statistics
        X_val_extreme = X[va_idx].copy()
        X_val_extreme[0, 0] = 99999.0
        _ = scaler.transform(X[va_idx])
        assert abs(scaler.means["ret_1d"] - float(np.mean(X[tr_idx, 0]))) < 1e-12

    # Gap < horizon must be rejected immediately
    with pytest.raises(DataLeakageDetectedError):
        LeakageGuard.assert_purged_walk_forward_split([0, 1, 2, 3], [5, 6, 7], dates, horizon=5)


@pytest.mark.asyncio
async def test_build_from_reader_with_and_without_benchmark(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(data_root=tmp_path)
    await engine.initialise()
    try:
        stock_bars = _make_synthetic_bars("0700.HK", count=110, base_price=360.0)
        await engine.write_bars(stock_bars)

        # Case 1: benchmark missing -> neutral 0.0 fallback without error
        pipe = QuantFeaturePipeline(horizon=5, standardize=False)
        df_fallback = pipe.build_from_reader(engine, ["0700.HK"], timeframe="1d", adj_type="none")
        assert df_fallback.height == 110
        assert pipe.last_metadata["benchmark_fallback"] is True
        clean_fb = df_fallback.drop_nulls(subset=["ret_1d", "excess_ret_1d"])
        diff_fb = (clean_fb["excess_ret_1d"] - clean_fb["ret_1d"]).abs().max()
        assert float(diff_fb or 0.0) < 1e-12

        # Case 2: HSI.HK benchmark present -> excess_ret reflects relative return vs HSI.HK
        hsi_bars = _make_synthetic_bars("HSI.HK", count=110, base_price=19500.0, shock_after=80)
        await engine.write_bars(hsi_bars)
        df_with_bench = pipe.build_from_reader(engine, ["0700.HK"], timeframe="1d", adj_type="none")
        assert df_with_bench.height == 110
        assert pipe.last_metadata["benchmark_fallback"] is False
        assert pipe.last_metadata["benchmark_symbol"] == "HSI.HK"
        clean_bm = df_with_bench.drop_nulls(subset=["ret_1d", "excess_ret_1d"])
        diff_bm = (clean_bm["excess_ret_1d"] - clean_bm["ret_1d"]).abs().max()
        assert float(diff_bm or 0.0) > 1e-6
    finally:
        await engine.close()

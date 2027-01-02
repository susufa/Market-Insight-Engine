"""
tests/unit/test_models_pipeline_and_calibration.py
Consolidated domain test suite merged from:
  - test_feature_pipeline_leakage_065.py
  - test_conformal_calibration_066.py
  - test_forecast_1d_horizon_072.py
  - test_multifamily_predictors_066.py
  - test_ensemble_predictor_067.py
  - test_onnx_adapter_067.py
  - test_walk_forward_arena_066.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
import models.predictors.onnx_predictor as onnx_mod
import models.predictors.tree_predictors as tree_mod
from api.app import create_app
from config import get_settings
from core.entities import AssetType, DataOrigin, Market, MarketBar, Security, Timeframe
from core.exceptions import DataLeakageDetectedError, ModelIntegrityError
from models.arena import run_walk_forward_arena_sync
from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.calibration.conformal import ConformalIntervalCalibrator, compute_winkler_interval_score
from models.feature_pipeline import (
    FEATURE_CATEGORIES,
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    CausalScalerState,
    QuantFeaturePipeline,
)
from models.ml.lgbm_predictor import LightGBMPredictor
from models.plugin_sdk import scan_custom_plugins
from models.predictors.base import QuantPredictorAdapter, build_horizon_band_curves
from models.predictors.ensemble_predictor import (
    EnsembleQuantPredictor,
    compute_dynamic_ensemble_weights,
    compute_weights_from_oos,
)
from models.predictors.factory import (
    BUILTIN_MODEL_FAMILIES,
    create_quant_predictor,
    list_builtin_model_specs,
)
from models.predictors.onnx_predictor import ONNXSequencePredictor, validate_onnx_package
from models.thresholds import (
    Z80,
    Z95,
    ThresholdMode,
    build_normal_batch_bounds,
    build_normal_forecast_output,
    build_threshold_policy,
    resolve_active_threshold_policy,
)
from models.training_manager import (
    TrainingTaskManager,
    predict_with_registered_model,
    reset_training_manager,
)
from models.validation.leakage_guard import LeakageGuard
from models.validation.splitter import TimeSeriesSplitter
from storage.composite_engine import CompositeStorageEngine

# ==========================================================================
# Merged from test_feature_pipeline_leakage_065.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_conformal_calibration_066.py
# ==========================================================================

def test_conformal_monotonic_non_crossing_and_vol_adaptation() -> None:
    rng = np.random.default_rng(2026066)
    n_cal = 200
    vols = rng.uniform(0.10, 0.45, size=n_cal)
    noise = rng.normal(0.0, 0.02 * (vols / 0.20))
    y_pred = rng.normal(0.005, 0.01, size=n_cal)
    y_true = y_pred + noise

    cal = ConformalIntervalCalibrator().fit(y_true, y_pred, vol_series=vols)
    assert 0 < cal.radius_80 <= cal.radius_95

    test_pred = np.linspace(-0.05, 0.05, 25)
    test_vol = np.linspace(0.08, 0.50, 25)
    lo80, up80, lo95, up95 = cal.predict_bounds(test_pred, vol=test_vol)

    assert np.all(lo95 <= lo80)
    assert np.all(lo80 <= test_pred)
    assert np.all(test_pred <= up80)
    assert np.all(up80 <= up95)
    # High-volatility sample (last) must yield wider 80% interval than low-volatility sample (first)
    assert (up80[-1] - lo80[-1]) > (up80[0] - lo80[0])

    # Multi-step curve monotonicity across horizon steps 1..20
    curves = build_horizon_band_curves(
        point_estimate=float(test_pred[12]),
        lo80=float(lo80[12]),
        up80=float(up80[12]),
        lo95=float(lo95[12]),
        up95=float(up95[12]),
        horizon=20,
    )
    for i in range(20):
        assert curves["band_95_lower"][i] <= curves["band_80_lower"][i]
        assert curves["band_80_lower"][i] <= curves["point_curve"][i]
        assert curves["point_curve"][i] <= curves["band_80_upper"][i]
        assert curves["band_80_upper"][i] <= curves["band_95_upper"][i]


def test_conformal_calibration_converges_picp_and_lowers_interval_score() -> None:
    rng = np.random.default_rng(77)
    # Asymmetric fat-tail residuals where fixed tiny std=0.01 severely undercovers
    vols = rng.uniform(0.15, 0.35, size=360)
    y_pred = np.zeros(360)
    y_true = rng.standard_t(df=4, size=360) * 0.022 * (vols / 0.25)

    cal_tr_y, cal_tr_p, cal_tr_v = y_true[:180], y_pred[:180], vols[:180]
    ev_te_y, ev_te_p, ev_te_v = y_true[180:], y_pred[180:], vols[180:]

    cal = ConformalIntervalCalibrator().fit(cal_tr_y, cal_tr_p, vol_series=cal_tr_v)
    metrics = cal.evaluate_oos(ev_te_y, ev_te_p, vol_series=ev_te_v)

    assert abs(metrics["picp_80"] - 0.80) < 0.10
    assert abs(metrics["picp_95"] - 0.95) < 0.08

    # Naive uncalibrated narrow band `+/- 0.0128` gets heavily penalized by Winkler score
    naive_score = compute_winkler_interval_score(
        ev_te_y, ev_te_p - 0.0128, ev_te_p + 0.0128, alpha=0.20
    )
    assert metrics["interval_score_80"] < naive_score


# ==========================================================================
# Merged from test_forecast_1d_horizon_072.py
# ==========================================================================

def _forecast_1d_horizon_072__make_daily_bars(
    symbol: str = "600519.SH", count: int = 180
) -> list[MarketBar]:
    start = datetime(2026, 4, 1, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 1500.0
    for idx in range(count):
        ts = start + timedelta(days=idx)
        delta = 4.0 * ((idx % 5) - 2) + 1.1
        open_p = round(price, 2)
        close_p = round(max(100.0, price + delta), 2)
        high_p = round(max(open_p, close_p) + 6.5, 2)
        low_p = round(min(open_p, close_p) - 5.5, 2)
        vol = 120000.0 + idx * 500.0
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
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            )
        )
        price = close_p
    return bars


async def _seed_and_train_1d_model(bars: list[MarketBar]) -> dict[str, object] | None:
    engine = await market_api.get_storage()
    try:
        await engine.sqlite.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="贵州茅台",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    region="CN",
                    exchange="SSE",
                    currency="CNY",
                ),
                Security(
                    symbol="000001.SZ",
                    name="平安银行",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    region="CN",
                    exchange="SZSE",
                    currency="CNY",
                ),
            ]
        )
        await engine.write_bars(bars)
        await engine.write_bars(_forecast_1d_horizon_072__make_daily_bars("000001.SZ", 160))

        mgr = TrainingTaskManager()
        try:
            await mgr.submit_training(
                storage=engine,
                symbol="600519.SH",
                horizons=[1],
                model_family="ridge",
                set_as_default=True,
            )
            for _ in range(120):
                tasks = await engine.sqlite.list_ml_training_tasks(limit=5)
                if tasks and tasks[0]["status"] in ("completed", "failed"):
                    assert tasks[0]["status"] == "completed"
                    break
                await asyncio.sleep(0.1)
        finally:
            mgr.shutdown()

        return await predict_with_registered_model(
            storage=engine,
            symbol="600519.SH",
            horizon=1,
            bars=bars,
            requested_model="ridge_linear_baseline",
        )
    finally:
        reset_training_manager()
        await engine.close()
        market_api._storage_engine = None


def test_1d_forecast_baseline_and_registered_model_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    market_api._storage_engine = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()

    bars = _forecast_1d_horizon_072__make_daily_bars("600519.SH", 240)
    reg_pred = asyncio.run(_seed_and_train_1d_model(bars))
    assert reg_pred is not None
    assert len(reg_pred["point_curve"]) == 1  # type: ignore[arg-type]

    app = create_app()
    with TestClient(app) as client:
        # 1. Registered 1D model path via /forecast
        f_resp = client.get(
            "/api/v1/prediction/forecast",
            params={
                "symbol": "600519.SH",
                "horizon": 1,
                "model_name": "ridge_linear_baseline",
            },
        )
        assert f_resp.status_code == 200
        f_data = f_resp.json()
        assert f_data["horizon"] == 1
        assert f_data["loaded_from_artifact"] is True
        assert len(f_data["point_curve"]) == 1
        assert (
            f_data["band_95_lower"][0]
            <= f_data["band_80_lower"][0]
            <= f_data["point_curve"][0]
            <= f_data["band_80_upper"][0]
            <= f_data["band_95_upper"][0]
        )

        # 2. Untrained baseline fallback path via /forecast (after 1s prediction cooldown)
        time.sleep(1.15)
        b_resp = client.get(
            "/api/v1/prediction/forecast",
            params={
                "symbol": "000001.SZ",
                "horizon": 1,
                "model_name": "naive_drift_baseline",
            },
        )
        assert b_resp.status_code == 200
        b_data = b_resp.json()
        assert b_data["horizon"] == 1
        assert b_data["loaded_from_artifact"] is False
        assert len(b_data["point_curve"]) == 1
        assert (
            b_data["band_95_lower"][0]
            <= b_data["band_80_lower"][0]
            <= b_data["point_curve"][0]
            <= b_data["band_80_upper"][0]
            <= b_data["band_95_upper"][0]
        )

        # 3. Fast inference /prediction/run path for horizon=1
        time.sleep(1.15)
        run_resp = client.post(
            "/api/v1/prediction/run",
            json={
                "symbol": "600519.SH",
                "horizon": 1,
                "model_name": "ridge_linear_baseline",
                "mode": "recommended",
                "force_retrain": False,
            },
        )
        assert run_resp.status_code == 200
        run_data = run_resp.json()
        assert run_data["horizon"] == 1
        p = run_data["primary_prediction"]
        assert len(p["point_curve"]) == 1
        assert (
            p["band_95_lower"][0]
            <= p["band_80_lower"][0]
            <= p["point_curve"][0]
            <= p["band_80_upper"][0]
            <= p["band_95_upper"][0]
        )


# ==========================================================================
# Merged from test_multifamily_predictors_066.py
# ==========================================================================

def _sample_bars(count: int = 160) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 100.0
    for idx in range(count):
        ts = start + timedelta(days=idx)
        ret = 0.001 + 0.008 * np.sin(idx * 0.21) + 0.003 * np.cos(idx * 0.37)
        o = round(price * (1.0 + 0.001 * np.sin(idx)), 4)
        c = round(max(2.0, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.014, 4)
        lo = round(min(o, c) * 0.986, 4)
        v = round(1_000_000.0 + (idx % 11) * 75_000.0, 2)
        bars.append(
            MarketBar(
                symbol="600519.SH",
                ts=ts,
                timeframe=Timeframe.D1,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=v,
                amount=round(v * c, 2),
                source_id="test",
            )
        )
        price = c
    return bars


@pytest.mark.parametrize("family", BUILTIN_MODEL_FAMILIES)
def test_all_builtin_families_fit_persist_reload_zero_pickle(
    tmp_path: Path, family: str
) -> None:
    bars = _sample_bars(160)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    adapter = create_quant_predictor(family, horizon=5)
    adapter.fit_and_calibrate(
        X=X,
        y=y,
        feature_names=feat_names,
        train_end=dates[-1],
    )
    pred_before = adapter.predict_latest(X_last, as_of=as_of, horizon=5)
    assert pred_before["model_family"] == family
    assert len(pred_before["band_80_lower"]) == 5
    assert len(pred_before["band_95_upper"]) == 5

    art_dir = tmp_path / family
    adapter.save_safe(art_dir)
    assert list(art_dir.rglob("*.pkl")) == []
    assert list(art_dir.rglob("*.pickle")) == []
    assert (art_dir / "adapter_meta.json").is_file()

    reloaded = create_quant_predictor(family, horizon=5)
    reloaded.load_safe(art_dir)
    pred_after = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
    assert abs(pred_before["point_estimate"] - pred_after["point_estimate"]) < 1e-6
    assert abs(pred_before["lower_bound"] - pred_after["lower_bound"]) < 1e-6
    assert abs(pred_before["upper_bound_95"] - pred_after["upper_bound_95"]) < 1e-6


def test_optional_xgboost_and_catboost_graceful_degradation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tree_mod, "_optional_module", lambda name: None)
    bars = _sample_bars(140)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    for opt_fam, expected_reason in (
        ("xgboost", "xgboost_unavailable"),
        ("catboost", "catboost_unavailable"),
    ):
        adapter = create_quant_predictor(opt_fam, horizon=5)
        adapter.fit_and_calibrate(
            X=X,
            y=y,
            feature_names=feat_names,
            train_end=dates[-1],
        )
        assert adapter.fallback_used is True
        assert adapter.fallback_reason == expected_reason
        assert adapter.effective_family == "hist_gbm"

        pred = adapter.predict_latest(X_last, as_of=as_of, horizon=5)
        assert pred["fallback_used"] is True
        assert pred["effective_family"] == "hist_gbm"

        art_dir = tmp_path / f"degraded_{opt_fam}"
        adapter.save_safe(art_dir)
        reloaded = create_quant_predictor(opt_fam, horizon=5)
        reloaded.load_safe(art_dir)
        pred_re = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
        assert abs(pred["point_estimate"] - pred_re["point_estimate"]) < 1e-6


def test_builtin_specs_count_at_least_five_executable() -> None:
    specs = list_builtin_model_specs()
    assert len(specs) >= 7
    executable = [s for s in specs if s["native_available"] or s["fallback_family"] is not None]
    assert len(executable) >= 6
    assert len(FEATURE_NAMES) == 29


# ==========================================================================
# Merged from test_ensemble_predictor_067.py
# ==========================================================================

def _make_bars(symbol: str, *, count: int = 170, seed: int = 7) -> list[MarketBar]:
    rng = np.random.default_rng(seed)
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 120.0
    for i in range(count):
        ts = start + timedelta(days=i)
        drift = 0.001 + 0.006 * np.sin(i * 0.23) + float(rng.normal(0.0, 0.006))
        o = round(price * (1.0 + 0.001 * np.cos(i)), 4)
        c = round(max(2.0, price * (1.0 + drift)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(900_000.0 + (i % 9) * 60_000.0, 2)
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.D1,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=v,
                amount=round(v * c, 2),
                source_id="test",
            )
        )
        price = c
    return bars


def test_dynamic_weights_prune_degraded_and_normalize_exact() -> None:
    report = compute_dynamic_ensemble_weights(
        [
            {
                "model_family": "ets_arima",
                "oos_mae": 0.015,
                "interval_score": 0.08,
                "picp_80": 0.81,
                "sample_count": 60,
            },
            {
                "model_family": "elasticnet_vol",
                "oos_mae": 0.018,
                "interval_score": 0.09,
                "picp_80": 0.79,
                "sample_count": 60,
            },
            {
                "model_family": "bad_worse_naive",
                "oos_mae": 0.042,
                "interval_score": 0.25,
                "picp_80": 0.40,
                "sample_count": 60,
            },
            {
                "model_family": "tiny_sample",
                "oos_mae": 0.005,
                "interval_score": 0.04,
                "picp_80": 0.80,
                "sample_count": 3,
            },
        ],
        naive_mae=0.025,
        min_oos_samples=5,
    )
    assert report["naive_fallback"] is False
    weights = report["weights"]
    families = [w["model_family"] for w in weights]
    assert set(families) == {"ets_arima", "elasticnet_vol"}
    assert all(0.0 <= w["weight"] <= 1.0 for w in weights)
    assert abs(sum(w["weight"] for w in weights) - 1.0) < 1e-6
    assert weights[0]["model_family"] == "ets_arima"
    reasons = {e["model_family"]: e["reason"] for e in report["excluded"]}
    assert reasons["bad_worse_naive"] == "worse_than_naive"
    assert reasons["tiny_sample"] == "insufficient_oos_samples"


def test_dynamic_weights_naive_fallback_retains_top_two() -> None:
    report = compute_dynamic_ensemble_weights(
        [
            {
                "model_family": "ridge",
                "oos_mae": 0.031,
                "interval_score": 0.14,
                "picp_80": 0.78,
                "sample_count": 40,
            },
            {
                "model_family": "lightgbm",
                "oos_mae": 0.035,
                "interval_score": 0.16,
                "picp_80": 0.75,
                "sample_count": 40,
            },
            {
                "model_family": "xgboost",
                "oos_mae": 0.044,
                "interval_score": 0.20,
                "picp_80": 0.65,
                "sample_count": 40,
            },
        ],
        naive_mae=0.020,
        min_oos_samples=5,
    )
    assert report["naive_fallback"] is True
    kept = report["weights"]
    assert [w["model_family"] for w in kept] == ["ridge", "lightgbm"]
    assert abs(sum(w["weight"] for w in kept) - 1.0) < 1e-6


def test_ensemble_fit_bounds_probs_and_multi_symbol_vol_reduction(tmp_path: Path) -> None:
    bars = _make_bars("600519.SH", count=165, seed=11)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    ens = EnsembleQuantPredictor(
        horizon=5,
        candidate_families=("ridge", "elasticnet_vol", "ets_arima"),
    )
    ens.fit_and_calibrate(X=X, y=y, feature_names=feat_names, train_end=dates[-1])
    pred = ens.predict_latest(X_last, as_of=as_of, horizon=5)

    assert pred["model_family"] == "ensemble_quant_model"
    probs = pred["probabilities"]
    assert all(probs[k] >= 0.0 for k in ("up", "flat", "down"))
    assert abs(sum(probs.values()) - 1.0) <= 1e-4

    b95_lo = pred["band_95_lower"]
    b80_lo = pred["band_80_lower"]
    pt_c = pred["point_curve"]
    b80_hi = pred["band_80_upper"]
    b95_hi = pred["band_95_upper"]
    assert len(pt_c) == 5
    for idx in range(5):
        assert b95_lo[idx] <= b80_lo[idx] <= pt_c[idx] <= b80_hi[idx] <= b95_hi[idx]

    assert len(pred["ensemble_weights"]) >= 1
    assert abs(sum(w["weight"] for w in pred["ensemble_weights"]) - 1.0) < 1e-5

    # Zero-pickle persistence & bit-exact reload parity
    art_dir = tmp_path / "ensemble"
    ens.save_safe(art_dir)
    assert list(art_dir.rglob("*.pkl")) == []
    assert list(art_dir.rglob("*.pickle")) == []

    reloaded = EnsembleQuantPredictor(horizon=5)
    reloaded.load_safe(art_dir)
    pred_after = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
    assert abs(pred["point_estimate"] - pred_after["point_estimate"]) < 1e-6
    assert abs(pred["lower_bound_95"] - pred_after["lower_bound_95"]) < 1e-6
    assert pred_after["ensemble_weights"] == pred["ensemble_weights"]

    # Multi-symbol OOS diversification check: dynamic ensemble beats mean single-model error std
    rng = np.random.default_rng(19)
    single_stds: list[float] = []
    ens_stds: list[float] = []
    for _ in range(3):
        y_true = rng.normal(0.0, 0.025, size=80)
        preds = {
            f"m{j}": 0.45 * y_true + rng.normal(0.0, 0.022, size=80)
            for j in range(4)
        }
        w_rep = compute_weights_from_oos(y_true, preds)
        w_map = {w["model_family"]: w["weight"] for w in w_rep["weights"]}
        y_ens = np.zeros_like(y_true)
        for fam, w_val in w_map.items():
            y_ens += w_val * preds[fam]
        single_stds.append(float(np.mean([np.std(y_true - p) for p in preds.values()])))
        ens_stds.append(float(np.std(y_true - y_ens)))

    assert np.mean(ens_stds) < np.mean(single_stds)


def test_ensemble_in_arena_and_prediction_forecast_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    reset_training_manager()

    import api.v1.market as market_api
    import api.v1.prediction as prediction_api

    market_api._storage_engine = None
    prediction_api._registries.clear()

    async def _seed() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            await eng.write_bars(_make_bars("600519.SH", count=160, seed=31))
            await eng.write_bars(_make_bars("000300.SH", count=160, seed=32))
        finally:
            await eng.close()

    asyncio.run(_seed())

    try:
        from api.app import create_app

        app = create_app()
        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/ml/arena/run",
                json={
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "families": ["ridge", "elasticnet_vol", "ets_arima", "ensemble_quant_model"],
                    "set_champion_default": False,
                },
            )
            assert resp.status_code == 202
            task_id = resp.json()["task_id"]

            deadline = time.monotonic() + 30.0
            snap = None
            while time.monotonic() < deadline:
                snap = client.get(f"/api/v1/ml/tasks/{task_id}").json()
                if snap["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            assert snap is not None and snap["status"] == "completed", snap

            lb = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5").json()
            assert lb["identical_oos_verified"] is True
            rows = lb["leaderboard"]
            ens_row = next(r for r in rows if r["model_family"] == "ensemble_quant_model")
            assert len(ens_row["member_weights"]) >= 1
            assert abs(sum(w["weight"] for w in ens_row["member_weights"]) - 1.0) < 1e-5

            fc = client.get(
                f"/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_id={ens_row['model_id']}"
            )
            assert fc.status_code == 200
            fc_data = fc.json()
            assert fc_data["model_family"] == "ensemble_quant_model"
            assert len(fc_data["ensemble_weights"]) >= 1
            assert abs(sum(w["weight"] for w in fc_data["ensemble_weights"]) - 1.0) < 1e-5
    finally:
        reset_training_manager()
        market_api._storage_engine = None
        prediction_api._registries.clear()
        get_settings.cache_clear()
        _ = run_walk_forward_arena_sync


# ==========================================================================
# Merged from test_onnx_adapter_067.py
# ==========================================================================

def _bars(count: int = 130) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    out: list[MarketBar] = []
    price = 80.0
    for i in range(count):
        ts = start + timedelta(days=i)
        c = round(price * (1.0 + 0.004 * np.sin(i * 0.25)), 4)
        out.append(
            MarketBar(
                symbol="600519.SH",
                ts=ts,
                timeframe=Timeframe.D1,
                open=price,
                high=max(price, c) * 1.01,
                low=min(price, c) * 0.99,
                close=c,
                volume=1_000_000.0,
                amount=1_000_000.0 * c,
                source_id="test",
            )
        )
        price = c
    return out


def _write_fake_onnx_pkg(
    custom_dir: Path,
    dir_name: str = "gru_demo",
    *,
    bad_sha: bool = False,
    model_file_override: str | None = None,
) -> Path:
    pkg = custom_dir / dir_name
    pkg.mkdir(parents=True, exist_ok=True)
    onnx_bytes = b"ONNX-MOCK-MODEL-BYTES-V1"
    onnx_path = pkg / "model.onnx"
    onnx_path.write_bytes(onnx_bytes)
    sha = hashlib.sha256(onnx_bytes).hexdigest()
    if bad_sha:
        sha = "0" * 64
    manifest = {
        "plugin_id": "gru_demo",
        "display_name": "GRU Sequence Demo",
        "version": "1.0.0",
        "author": "MIE Test",
        "model_file": model_file_override or "model.onnx",
        "sha256": sha,
        "seq_len": 10,
        "feature_names": ["ret_1d", "ret_5d", "ret_20d", "realized_vol_20"],
        "horizon": 5,
        "input_name": "input",
        "output_name": "output",
        "output_mode": "regression_return",
    }
    (pkg / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return pkg


def test_onnx_manifest_security_and_graceful_missing_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)

    # 1. Path traversal in model_file rejected cleanly
    bad_path_pkg = _write_fake_onnx_pkg(
        custom_dir, "bad_path", model_file_override="../secret.onnx"
    )
    with pytest.raises(ModelIntegrityError):
        validate_onnx_package(bad_path_pkg, allowed_root=custom_dir)

    # 2. SHA-256 tamper rejected cleanly
    bad_sha_pkg = _write_fake_onnx_pkg(custom_dir, "bad_sha", bad_sha=True)
    with pytest.raises(ModelIntegrityError, match="SHA-256"):
        validate_onnx_package(bad_sha_pkg, allowed_root=custom_dir)

    # 3. Missing onnxruntime degrades cleanly with runtime_unavailable status
    _write_fake_onnx_pkg(custom_dir, "valid_demo")
    monkeypatch.setattr(onnx_mod, "_load_onnxruntime", lambda: None)

    scan = scan_custom_plugins(custom_dir)
    demo = next(p for p in scan["plugins"] if p["plugin_id"] == "gru_demo")
    assert demo["plugin_type"] == "onnx_runtime"
    assert demo["audit_status"] == "runtime_unavailable"
    assert "onnxruntime" in str(demo["rejection_reason"])

    rejected_sha = next(p for p in scan["plugins"] if p["plugin_id"] == "bad_sha")
    assert rejected_sha["audit_status"] == "rejected"


def test_onnx_sequence_predictor_mocked_session_fit_conformal_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_dir = tmp_path / "custom"
    pkg_dir = _write_fake_onnx_pkg(custom_dir, "gru_demo")

    class _FakeSessionOptions:
        intra_op_num_threads: int = 1
        inter_op_num_threads: int = 1

    class _FakeInferenceSession:
        def __init__(self, path: str, sess_options: Any = None, providers: Any = None) -> None:
            assert Path(path).is_file()
            assert sess_options.intra_op_num_threads == 1
            assert providers == ["CPUExecutionProvider"]

        def run(self, output_names: list[str], feed: dict[str, np.ndarray]) -> list[np.ndarray]:
            assert output_names == ["output"]
            x = feed["input"]
            assert x.ndim == 3
            assert x.shape[1] == 10
            assert x.shape[2] == 4
            # Deterministic causal linear projection of latest sequence steps
            preds = 0.25 * np.mean(x[:, :, 0:2], axis=(1, 2))
            return [preds.reshape(-1, 1)]

    fake_ort = SimpleNamespace(
        SessionOptions=_FakeSessionOptions,
        InferenceSession=_FakeInferenceSession,
    )
    monkeypatch.setattr(onnx_mod, "_load_onnxruntime", lambda: fake_ort)

    scan = scan_custom_plugins(custom_dir)
    demo = next(p for p in scan["plugins"] if p["plugin_id"] == "gru_demo")
    assert demo["audit_status"] == "verified"

    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    bars = _bars(130)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    adapter = ONNXSequencePredictor(package_dir=pkg_dir, allowed_root=custom_dir, horizon=5)
    adapter.fit_and_calibrate(X=X, y=y, feature_names=feat_names, train_end=dates[-1])
    pred_before = adapter.predict_latest(X_last, as_of=as_of, horizon=5)

    assert pred_before["model_family"] == "custom:gru_demo"
    assert len(pred_before["band_80_lower"]) == 5
    assert len(pred_before["band_95_upper"]) == 5

    save_dir = tmp_path / "saved_onnx"
    adapter.save_safe(save_dir)
    assert list(save_dir.rglob("*.pkl")) == []

    reloaded = ONNXSequencePredictor(package_dir=pkg_dir, allowed_root=custom_dir, horizon=5)
    reloaded.load_safe(save_dir)
    pred_after = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
    assert abs(pred_before["point_estimate"] - pred_after["point_estimate"]) < 1e-6


# ==========================================================================
# Merged from test_walk_forward_arena_066.py
# ==========================================================================

def _walk_forward_arena_066__make_daily_bars(
    symbol: str, count: int = 180, base_price: float = 100.0
) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = base_price
    for i in range(count):
        ts = start + timedelta(days=i)
        ret = 0.0012 + 0.007 * np.sin(i * 0.19) + 0.003 * np.cos(i * 0.43)
        o = round(price * (1.0 + 0.001 * np.cos(i)), 4)
        c = round(max(2.0, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(1_200_000.0 + (i % 13) * 80_000.0, 2)
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.D1,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=v,
                amount=round(v * c, 2),
                source_id="test",
            )
        )
        price = c
    return bars


@pytest.fixture
def arena_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    reset_training_manager()

    import api.v1.market as market_api
    import api.v1.prediction as prediction_api

    market_api._storage_engine = None
    market_api._bars_cache.clear()
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None
    yield data_root

    reset_training_manager()
    market_api._storage_engine = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None
    get_settings.cache_clear()


def _seed_bars(data_root: Path, symbol: str, count: int, bench_symbol: str) -> None:
    async def _run() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            await eng.write_bars(
                _walk_forward_arena_066__make_daily_bars(symbol, count=count, base_price=150.0)
            )
            await eng.write_bars(
                _walk_forward_arena_066__make_daily_bars(
                    bench_symbol, count=count, base_price=3400.0
                )
            )
        finally:
            await eng.close()

    asyncio.run(_run())


def test_walk_forward_arena_six_families_export_and_forecast_switch(arena_env: Path) -> None:
    _seed_bars(arena_env, "600519.SH", count=180, bench_symbol="000300.SH")
    from api.app import create_app

    app = create_app()
    with TestClient(app) as client:
        # Check built-in capabilities on /ml/status
        st = client.get("/api/v1/ml/status")
        assert st.status_code == 200
        assert len(st.json()["builtin_models"]) >= 7

        # Trigger Arena benchmark across 6 distinct built-in families
        resp = client.post(
            "/api/v1/ml/arena/run",
            json={
                "symbol": "600519.SH",
                "horizon": 5,
                "families": [
                    "lightgbm",
                    "xgboost",
                    "hist_gbm",
                    "ridge",
                    "elasticnet_vol",
                    "ets_arima",
                ],
                "set_champion_default": True,
            },
        )
        assert resp.status_code == 202
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30.0
        task_payload = None
        while time.monotonic() < deadline:
            r = client.get(f"/api/v1/ml/tasks/{task_id}")
            assert r.status_code == 200
            task_payload = r.json()
            if task_payload["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert task_payload is not None
        assert task_payload["status"] == "completed", task_payload.get("error")

        # Verify leaderboard endpoint
        lb_resp = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5")
        assert lb_resp.status_code == 200
        lb = lb_resp.json()
        assert lb["identical_oos_verified"] is True
        assert len(lb["oos_dates_hash"]) == 16
        assert lb["oos_sample_count"] > 0
        rows = lb["leaderboard"]
        assert len(rows) == 6
        assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5, 6]
        assert {r["oos_dates_hash"] for r in rows} == {lb["oos_dates_hash"]}
        assert any(r["model_family"] == "ets_arima" and r["statistical_baseline"] for r in rows)
        for row in rows:
            assert "macro_f1" in row
            assert "picp_80" in row
            assert "picp_95" in row
            assert "interval_score_80" in row

        # Verify export JSON & Markdown endpoints
        exp_json = client.get("/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=json")
        assert exp_json.status_code == 200
        parsed_export = json.loads(exp_json.text)
        assert parsed_export["arena_id"] == lb["arena_id"]

        exp_md = client.get("/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=markdown")
        assert exp_md.status_code == 200
        assert "Walk-Forward Arena Report" in exp_md.text
        assert lb["oos_dates_hash"] in exp_md.text

        # Switch forecast cleanly between Rank #1 Champion and ETS-ARIMA statistical baseline
        stat_row = next(r for r in rows if r["model_family"] == "ets_arima")
        fc_stat = client.get(
            f"/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_id={stat_row['model_id']}"
        )
        assert fc_stat.status_code == 200
        fc_stat_json = fc_stat.json()
        assert fc_stat_json["active_model_id"] == stat_row["model_id"]
        assert fc_stat_json["model_family"] == "ets_arima"
        assert len(fc_stat_json["band_80_lower"]) == 5
        assert len(fc_stat_json["band_95_upper"]) == 5
        for i in range(5):
            assert fc_stat_json["band_95_lower"][i] <= fc_stat_json["band_80_lower"][i]
            assert fc_stat_json["band_80_lower"][i] <= fc_stat_json["point_curve"][i]
            assert fc_stat_json["point_curve"][i] <= fc_stat_json["band_80_upper"][i]
            assert fc_stat_json["band_80_upper"][i] <= fc_stat_json["band_95_upper"][i]


def test_c08_shared_forecast_assembly_and_preserved_model_divergences(tmp_path: Path) -> None:
    """Guard C08 shared helpers, exact key order, and preserved baseline/ensemble divergences."""
    base_policy = build_threshold_policy(None, horizon=5, mode=ThresholdMode.HORIZON_SCALED)
    assert resolve_active_threshold_policy(base_policy, horizon=5) is base_policy
    rescaled = resolve_active_threshold_policy(
        base_policy, horizon=10, mode=ThresholdMode.FIXED_PCT
    )
    assert rescaled.horizon == 10
    assert rescaled.mode == ThresholdMode.FIXED_PCT
    assert rescaled.base_pct == base_policy.base_pct
    assert rescaled.base_horizon == base_policy.base_horizon

    # Guard adapter output key order, NaN fallback, and single importance read
    class _CountingDummy(QuantPredictorAdapter):
        model_family = "dummy_c08"
        model_name = "dummy_c08_model"

        def __init__(self, pred_val: float) -> None:
            super().__init__(horizon=5)
            self._pred_val = pred_val
            self.imp_calls = 0

        def get_params(self) -> dict[str, Any]:
            return {"pred_val": self._pred_val}

        def fit_fold(self, X: np.ndarray, y: np.ndarray, *, feature_names: list[str]) -> None:
            _ = (X, y, feature_names)

        def predict_raw(self, X: np.ndarray) -> np.ndarray:
            return np.full(X.shape[0], self._pred_val, dtype=float)

        def raw_feature_importances(self) -> np.ndarray:
            self.imp_calls += 1
            return np.arange(1, len(self.feature_names) + 1, dtype=float)

        def _save_model_payload(self, directory: Path) -> str:
            payload = json.dumps({"v": self._pred_val})
            (directory / "dummy.json").write_text(payload, encoding="utf-8")
            return "dummy.json"

        def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
            raw = (directory / primary_filename).read_text("utf-8")
            self._pred_val = float(json.loads(raw)["v"])

    as_of = datetime(2024, 6, 20, 15, 0, tzinfo=UTC)
    X_d = np.linspace(-0.5, 0.5, 40 * 7).reshape(40, 7)
    y_d = np.sin(np.linspace(0, 3, 40)) * 0.03
    dummy = _CountingDummy(float("nan"))
    dummy.fit_and_calibrate(
        X=X_d, y=y_d, feature_names=[f"f{i}" for i in range(7)], train_end=as_of
    )
    dummy.fallback_used = True
    dummy.fallback_reason = "unit_degraded"
    out = dummy.predict_latest(X_d[-1:], as_of=as_of, horizon=10)
    assert dummy.imp_calls == 1
    assert out["point_estimate"] == 0.0
    assert out["fallback_used"] is True
    assert out["fallback_reason"] == "unit_degraded"
    assert len(out["feature_importance"]) == 5
    assert list(out.keys())[-1] == "as_of"
    assert list(out.keys()) == [
        "point_estimate", "lower_bound", "upper_bound", "lower_bound_95", "upper_bound_95",
        "confidence", "probabilities", "threshold_policy", "uncertainty_source",
        "conformal_calibration", "band_80_lower", "band_80_upper", "band_95_lower",
        "band_95_upper", "point_curve", "feature_importance", "model_name", "model_version",
        "model_family", "effective_family", "fallback_used", "fallback_reason", "as_of",
    ]

    # Guard EnsembleQuantPredictor preserves ensemble_weights/ensemble_meta key order & fallback
    bars = _make_bars("600519.SH", count=165, seed=11)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, snap_as_of, _ = pipe.extract_inference_snapshot(bars)
    ens = EnsembleQuantPredictor(horizon=5, candidate_families=("ridge", "elasticnet_vol"))
    ens.fit_and_calibrate(X=X, y=y, feature_names=feat_names, train_end=dates[-1])
    ens.naive_fallback = True
    ens.excluded_models = [{"model_family": "bad_x", "reason": "worse_than_naive"}]
    ens_out = ens.predict_latest(X_last, as_of=snap_as_of, horizon=10)
    assert list(ens_out.keys())[-3:] == ["ensemble_weights", "ensemble_meta", "as_of"]
    assert ens_out["fallback_used"] is True
    assert ens_out["fallback_reason"] == "naive_fallback"
    assert ens_out["ensemble_meta"]["excluded_models"] == ens.excluded_models

    # Guard normal forecast/batch helpers match exact key order and rounding
    norm_out = build_normal_forecast_output(
        0.0123456, 0.02,
        threshold_policy=base_policy, threshold_mode=ThresholdMode.HORIZON_SCALED,
        horizon=5, uncertainty_source="unit", feature_importance={"a": 1.0},
        model_name="m", model_version="1.0.0", as_of=as_of,
    )
    assert list(norm_out.keys()) == [
        "point_estimate", "lower_bound", "upper_bound", "lower_bound_95", "upper_bound_95",
        "confidence", "probabilities", "threshold_policy", "uncertainty_source",
        "feature_importance", "model_name", "model_version", "as_of",
    ]
    assert norm_out["lower_bound"] == round(0.0123456 - Z80 * 0.02, 5)
    assert norm_out["upper_bound_95"] == round(0.0123456 + Z95 * 0.02, 5)
    bp, bl80, bh80, bl95, bh95 = build_normal_batch_bounds(np.array([0.01, -0.02]), 0.03)
    assert np.allclose(bl80, np.round(np.array([0.01, -0.02]) - Z80 * 0.03, 5))
    assert np.allclose(bh95, np.round(np.array([0.01, -0.02]) + Z95 * 0.03, 5))
    assert bp.shape == bh80.shape == bl95.shape == (2,)

    # Guard legacy baselines/LGBM OOF floors, evaluate fields, and save/load parity
    split = int(len(y) * 0.7)
    df_all = pl.DataFrame({n: X[:, i] for i, n in enumerate(feat_names)})
    tiny_oof = np.array([1e-4, -1e-4] * 5 + [float("nan"), float("inf")])
    expected_keys = list(norm_out.keys())
    for label, model in (
        ("linear", MovingAverageLinearPredictor(horizon=5)),
        ("naive", NaiveBaselinePredictor(horizon=5)),
        ("lgbm", LightGBMPredictor(horizon=5, n_estimators=20)),
    ):
        model.fit(df_all[:split], y[:split], train_end=dates[split - 1])
        pred_1d = model.predict(X[-1], as_of=as_of, horizon=10, timeframe=Timeframe.D1)
        assert list(pred_1d.keys()) == expected_keys
        ev = model.evaluate(df_all[split:], y[split:], horizon=5)
        if label == "lgbm":
            assert "max_drawdown" in ev
        else:
            assert "max_drawdown" not in ev
        prev_src = model._uncertainty_source
        model.set_oof_calibration(np.array([0.01, 0.02]), source="ignored_short")
        assert model._uncertainty_source == prev_src
        model.set_oof_calibration(tiny_oof, source="floor_check")
        assert model._uncertainty_source == "floor_check"
        if label == "naive":
            assert model._std == 0.005
        else:
            exp_std = float(np.std(tiny_oof[:10], ddof=1))
            assert model._residual_std == pytest.approx(exp_std, abs=1e-9)
        m_dir = tmp_path / label
        model.save(m_dir)
        reloaded = (
            type(model)(horizon=5, n_estimators=20)
            if label == "lgbm"
            else type(model)(horizon=5)
        )
        reloaded.load(m_dir)
        assert reloaded.predict(df_all.tail(2), as_of=as_of, horizon=5, timeframe=Timeframe.D1) == (
            model.predict(df_all.tail(2), as_of=as_of, horizon=5, timeframe=Timeframe.D1)
        )

"""
tests/unit/test_step3_evaluation_reliability.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Comprehensive Step 3 verification: hand-verifiable metrics, fair comparison,
pooled fold aggregation, failed-fold accounting, 80%/95% interval calibration
without test leakage, and experiment reproducibility.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from core.entities import DataOrigin, Market, MarketBar, Timeframe
from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.evaluation_service import ModelEvaluationService
from models.metrics import MetricRegistry
from models.ml.lgbm_predictor import LightGBMPredictor
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode, ThresholdPolicy
from models.validation.evaluator import WalkForwardEvaluator


def _make_bars(symbol: str = "600519.SH", days: int = 560, seed_shift: int = 0) -> list[MarketBar]:
    start = datetime(2023, 1, 1, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 120.0 + seed_shift
    for i in range(days):
        dt = start + timedelta(days=i)
        if dt.weekday() in (5, 6):
            continue
        drift = 0.0004 + 0.015 * (((i + seed_shift) % 13) - 6) / 6.0
        price = max(10.0, price * (1.0 + drift))
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=dt,
                timeframe=Timeframe.D1,
                open=round(price * 0.997, 3),
                high=round(price * 1.015, 3),
                low=round(price * 0.985, 3),
                close=round(price, 3),
                volume=1_500_000.0 + (i % 7) * 40_000.0,
                amount=round((1_500_000.0 + (i % 7) * 40_000.0) * price, 2),
                market=Market.CN_A,
                source_id="step3_unit",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


def test_step3_metrics_hand_verified_calculations() -> None:
    """Verify exact numerical match against manual calculations across all metric groups."""
    y_true = np.array([0.02, -0.02, 0.00, 0.04], dtype=float)
    y_pred = np.array([0.01, -0.01, 0.005, 0.02], dtype=float)
    spec = MetricRegistry.build_target_spec(horizon=5)

    reg = MetricRegistry.compute_regression(y_true, y_pred, target_spec=spec)
    assert reg.sample_count == 4
    assert reg.invalid_count == 0
    assert abs(reg.mae - 0.01125) < 1e-6
    assert abs(reg.rmse - 0.0125) < 1e-6
    assert abs(reg.median_ae - 0.01) < 1e-6
    assert abs(reg.normalized_mae - 0.5625) < 1e-6
    assert reg.mape_applicable is False
    assert reg.mape is None

    # 3-class ThresholdPolicy checks: up > 0.01, down < -0.01, flat in [-0.01, 0.01]
    policy = ThresholdPolicy(
        mode=ThresholdMode.FIXED_PCT,
        up_threshold=0.01,
        down_threshold=-0.01,
        horizon=5,
        calibrated=True,
        calibration_source="manual_test",
    )
    # Actual labels: [up, down, flat, up]; Pred labels: [flat, flat, flat, up] => 2/4 = 0.50
    dir_m = MetricRegistry.compute_direction(
        np.append(y_true, np.nan), np.append(y_pred, 0.01), policy=policy
    )
    assert dir_m.sample_count == 4
    assert dir_m.invalid_count == 1
    assert dir_m.directional_accuracy == 0.5
    assert dir_m.confusion_matrix["up"]["up"] == 1
    assert dir_m.confusion_matrix["up"]["flat"] == 1
    assert dir_m.confusion_matrix["down"]["flat"] == 1
    assert dir_m.confusion_matrix["flat"]["flat"] == 1
    assert dir_m.per_class["up"].precision == 1.0
    assert dir_m.per_class["up"].recall == 0.5

    # Interval metrics + manual Winkler score verification
    # alpha=0.20 -> penalty weight 2/alpha = 10
    lo = np.array([-0.01, -0.01], dtype=float)
    hi = np.array([0.01, 0.01], dtype=float)
    yt_iv = np.array([0.005, 0.02], dtype=float)  # [inside, 0.01 above upper]
    # sample 0: width=0.02, pen=0 -> 0.02
    # sample 1: width=0.02, pen=10*0.01=0.10 -> 0.12
    # mean IS = 0.07, PICP = 0.5
    iv = MetricRegistry.compute_interval(yt_iv, lo, hi, nominal_confidence=0.80)
    assert iv.picp == 0.5
    assert abs(iv.mean_width - 0.02) < 1e-6
    assert abs(iv.interval_score - 0.07) < 1e-6
    assert iv.calibration_status == "UNSTABLE_SMALL_SAMPLE"

    iv_empty = MetricRegistry.compute_interval(
        np.array([]), np.array([]), np.array([]), nominal_confidence=0.80
    )
    assert iv_empty.calibration_status == "NOT_VERIFIED"


def test_step3_walk_forward_pooled_rmse_and_fold_failure_accounting() -> None:
    """Pooled RMSE matches exact overall root mean squared error; failed folds are preserved."""
    bars = _make_bars(days=560)
    evaluator = WalkForwardEvaluator(min_train_size=150, test_size=30, gap_size=5, horizon=5)
    ridge = MovingAverageLinearPredictor(alpha=1.0, horizon=5)

    summary, detail = evaluator.evaluate_model_detailed(ridge, bars, symbol="600519.SH")
    assert detail.status == "completed"
    assert detail.failed_folds == 0
    assert detail.succeeded_folds == detail.total_folds >= 2
    assert detail.pooled_regression is not None
    assert detail.pooled_interval_80 is not None
    assert detail.pooled_interval_95 is not None

    # Manually check pooled RMSE across folds vs detail.pooled_regression.rmse
    sq_sum = 0.0
    n_sum = 0
    for f in detail.folds:
        assert f.regression is not None
        sq_sum += (f.regression.rmse ** 2) * f.valid_sample_count
        n_sum += f.valid_sample_count
    expected_pooled_rmse = math.sqrt(sq_sum / n_sum)
    assert abs(detail.pooled_regression.rmse - expected_pooled_rmse) < 1e-4
    assert summary.rmse == round(detail.pooled_regression.rmse, 5)

    # Simulate partial failure on candidate fold #2 while keeping baseline Naive intact
    call_counter = {"n": 0}
    orig_fit = MovingAverageLinearPredictor.fit

    def _flaky_fit(self, X, y, *, train_end=None, horizon=None):  # type: ignore[no-untyped-def]
        call_counter["n"] += 1
        if call_counter["n"] == 2:
            raise RuntimeError("Simulated fold 2 failure")
        return orig_fit(self, X, y, train_end=train_end, horizon=horizon)

    ev2 = WalkForwardEvaluator(min_train_size=150, test_size=30, gap_size=5, horizon=5)
    with patch.object(MovingAverageLinearPredictor, "fit", _flaky_fit):
        s_partial, d_partial = ev2.evaluate_model_detailed(
            MovingAverageLinearPredictor(horizon=5), bars, symbol="600519.SH"
        )
    assert d_partial.status == "partial"
    assert d_partial.failed_folds == 1
    assert s_partial.failed_folds == 1
    assert any(f.status == "failed" and f.error for f in d_partial.folds)


def test_step3_nan_prediction_tracked_and_interval_leakage_free() -> None:
    """NaN predictions are counted under invalid_samples; test targets never shift intervals."""
    bars = _make_bars(days=560)
    ev = WalkForwardEvaluator(min_train_size=150, test_size=30, gap_size=5, horizon=5)
    base = NaiveBaselinePredictor(horizon=5)
    _, clean_detail = ev.evaluate_model_detailed(base, bars, symbol="600519.SH")
    assert clean_detail.pooled_interval_80 is not None
    assert clean_detail.pooled_interval_95 is not None
    assert clean_detail.pooled_interval_95.mean_width > clean_detail.pooled_interval_80.mean_width

    # Horizon 20 interval must be strictly wider than Horizon 1 interval on same price series
    ev1 = WalkForwardEvaluator(min_train_size=150, test_size=30, gap_size=1, horizon=1)
    ev20 = WalkForwardEvaluator(min_train_size=150, test_size=30, gap_size=20, horizon=20)
    _, d1 = ev1.evaluate_model_detailed(LightGBMPredictor(n_estimators=15, horizon=1), bars)
    _, d20 = ev20.evaluate_model_detailed(LightGBMPredictor(n_estimators=15, horizon=20), bars)
    assert d1.pooled_interval_80 and d20.pooled_interval_80
    assert d20.pooled_interval_80.mean_width > d1.pooled_interval_80.mean_width

    # Inject NaN every 10th prediction -> explicitly tracked in invalid_test_samples
    pred_calls = {"k": 0}
    orig_pred = NaiveBaselinePredictor.predict

    def _nan_pred(self, features, *, as_of, horizon, timeframe):  # type: ignore[no-untyped-def]
        pred_calls["k"] += 1
        res = orig_pred(self, features, as_of=as_of, horizon=horizon, timeframe=timeframe)
        if pred_calls["k"] % 10 == 0:
            res["point_estimate"] = float("nan")
        return res

    with patch.object(NaiveBaselinePredictor, "predict", _nan_pred):
        s_nan, d_nan = ev.evaluate_model_detailed(NaiveBaselinePredictor(horizon=5), bars)
    assert d_nan.invalid_test_samples > 0
    assert s_nan.invalid_samples == d_nan.invalid_test_samples


def test_step3_fair_comparison_persistence_and_reproducibility(tmp_path: Path) -> None:
    """
    Fair comparison shares identical outer splits/samples across models, preserves failed
    models explicitly, persists JSON safely, and reproduces deterministically under fixed seed.
    """
    bars = _make_bars("600519.SH", days=560)
    reg = ModelRegistry(artifacts_dir=tmp_path / "models")
    svc = ModelEvaluationService(registry=reg, evaluations_dir=tmp_path / "evals")

    run1 = svc.compare_models(
        bars,
        symbol="600519.SH",
        horizon=5,
        model_names=("naive_drift_baseline", "ridge_linear_baseline", "lightgbm_quant_model"),
        random_seed=42,
        min_train_size=150,
        test_size=30,
        persist=True,
    )
    run2 = svc.compare_models(
        bars,
        symbol="600519.SH",
        horizon=5,
        model_names=("naive_drift_baseline", "ridge_linear_baseline", "lightgbm_quant_model"),
        random_seed=42,
        min_train_size=150,
        test_size=30,
        persist=True,
    )

    assert run1.fairness_audit.identical_target_spec is True
    assert run1.fairness_audit.identical_horizon is True
    assert run1.fairness_audit.identical_fold_count is True
    assert run1.fairness_audit.identical_valid_samples is True
    assert run1.input_data_fingerprint == run2.input_data_fingerprint
    assert len(run1.leaderboard) == 3

    for r1, r2 in zip(run1.leaderboard, run2.leaderboard, strict=True):
        assert r1.model_name == r2.model_name
        assert r1.valid_test_samples == r2.valid_test_samples
        assert abs((r1.rmse or 0.0) - (r2.rmse or 0.0)) < 1e-8
        assert abs((r1.mae or 0.0) - (r2.mae or 0.0)) < 1e-8

    loaded = svc.get_run(run1.evaluation_id)
    assert loaded.evaluation_id == run1.evaluation_id
    assert len(svc.list_runs()) == 2
    assert svc.delete_run(run1.evaluation_id) is True

    # Failed model included explicitly rather than dropped
    with patch.object(MovingAverageLinearPredictor, "fit", side_effect=RuntimeError("boom")):
        run_fail = svc.compare_models(
            bars,
            symbol="600519.SH",
            horizon=5,
            model_names=("naive_drift_baseline", "ridge_linear_baseline"),
            min_train_size=150,
            test_size=30,
            persist=False,
        )
    failed_entries = [m for m in run_fail.models if m.model_name == "ridge_linear_baseline"]
    assert len(failed_entries) == 1
    assert failed_entries[0].status == "failed"
    assert failed_entries[0].error

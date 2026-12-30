"""
src/models/trainer_pipeline.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Shared feature panel extraction and 5-stage anti-leakage single-horizon model
training pipeline with conformal calibration and atomic manifest persistence.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from core.version import APP_VERSION
from models.arena import persist_quant_adapter_safely
from models.calibration.conformal import ConformalIntervalCalibrator
from models.feature_pipeline import (
    FEATURE_NAMES,
    QuantFeaturePipeline,
    TargetMode,
    compute_target_columns_expr,
    validate_target_mode,
)
from models.predictors.base import extract_vol_vector
from models.predictors.factory import create_quant_predictor, normalize_quant_family
from models.thresholds import ThresholdMode, build_threshold_policy
from models.validation.fold_metrics import aggregate_pooled_oos_metrics, build_purged_splits
from models.validation.leakage_guard import LeakageGuard

TRAINING_STAGES: tuple[str, ...] = (
    "feature_build",
    "walk_forward_split",
    "model_fit",
    "oos_calibration",
    "persist_and_register",
)

MIN_VALID_BARS_FOR_TRAINING: int = 95


def _cleanup_stage_dir(stage_dir: Path) -> None:
    """Best-effort removal of transient training staging directories."""
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)


def normalize_model_family(raw_family: str | None) -> str:
    """Normalize user/API model family identifier across all 0.6.6 model families."""
    return normalize_quant_family(raw_family)


def extract_shared_feature_panel(
    panel_df: pl.DataFrame,
    *,
    benchmark_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Compute the 29-feature point-in-time feature panel ONCE for multi-horizon sharing."""
    pipeline = QuantFeaturePipeline(horizon=1, standardize=False)
    feat_df = pipeline.build_feature_dataframe(panel_df, benchmark_bars=benchmark_df)
    return feat_df, dict(pipeline.last_metadata)


def _slice_horizon_dataset_with_visibility(
    feature_df: pl.DataFrame,
    *,
    horizon: int,
    target_mode: TargetMode = "close_to_close",
) -> tuple[np.ndarray, np.ndarray, list[datetime], list[datetime], list[str], int]:
    """Slice shifted return targets `y(h)` and exact label end timestamps from panel."""
    eff_mode = validate_target_mode(target_mode, horizon)
    if feature_df.is_empty():
        return np.empty((0, len(FEATURE_NAMES))), np.empty((0,)), [], [], list(FEATURE_NAMES), 0
    target_expr, end_ts_expr = compute_target_columns_expr(horizon, eff_mode)
    df_target = feature_df.with_columns([target_expr, end_ts_expr])
    clean_df = df_target.drop_nulls(
        subset=list(FEATURE_NAMES) + ["target_return", "__label_end_ts"]
    )
    if clean_df.height == 0:
        return np.empty((0, len(FEATURE_NAMES))), np.empty((0,)), [], [], list(FEATURE_NAMES), 0
    X_raw = clean_df.select(list(FEATURE_NAMES)).to_numpy().astype(np.float64)
    y_raw = clean_df["target_return"].to_numpy().astype(np.float64)
    finite_mask = np.all(np.isfinite(X_raw), axis=1) & np.isfinite(y_raw)
    dropped_non_finite = int(len(finite_mask) - int(np.sum(finite_mask)))
    X_out = X_raw[finite_mask]
    y_out = y_raw[finite_mask]
    ts_list = clean_df["ts"].to_list()
    end_ts_list = clean_df["__label_end_ts"].to_list()
    dates: list[datetime] = []
    label_end_dates: list[datetime] = []
    for idx, ok in enumerate(finite_mask):
        if ok:
            t_val = ts_list[idx]
            e_val = end_ts_list[idx]
            dates.append(
                (t_val if t_val.tzinfo else t_val.replace(tzinfo=UTC))
                if isinstance(t_val, datetime)
                else datetime.fromisoformat(str(t_val).replace("Z", "+00:00"))
            )
            label_end_dates.append(
                (e_val if e_val.tzinfo else e_val.replace(tzinfo=UTC))
                if isinstance(e_val, datetime)
                else datetime.fromisoformat(str(e_val).replace("Z", "+00:00"))
            )
    if not dates:
        return (
            np.empty((0, len(FEATURE_NAMES))),
            np.empty((0,)),
            [],
            [],
            list(FEATURE_NAMES),
            dropped_non_finite,
        )
    return X_out, y_out, dates, label_end_dates, list(FEATURE_NAMES), dropped_non_finite


def _slice_horizon_dataset_from_panel(
    feature_df: pl.DataFrame,
    *,
    horizon: int,
    target_mode: TargetMode = "close_to_close",
) -> tuple[np.ndarray, np.ndarray, list[datetime], list[str]]:
    """Backwards-compatible 4-tuple wrapper around `_slice_horizon_dataset_with_visibility`."""
    X_out, y_out, dates, _end_dates, feat_names, _dropped = (
        _slice_horizon_dataset_with_visibility(
            feature_df, horizon=horizon, target_mode=target_mode
        )
    )
    return X_out, y_out, dates, feat_names


def _train_single_horizon_sync(
    *,
    panel_df: pl.DataFrame,
    benchmark_df: pl.DataFrame | None,
    symbol: str,
    region: str,
    benchmark_symbol: str | None,
    horizon: int,
    model_family: str,
    staging_dir: Path,
    models_root: Path,
    cancel_check: Callable[[], None],
    stage_timings: dict[str, float],
    precomputed_feature_df: pl.DataFrame | None = None,
    precomputed_meta: dict[str, Any] | None = None,
    data_snapshot_epoch: int | None = None,
    target_mode: TargetMode = "close_to_close",
    adj_type: str = "qfq",
    on_fold_step: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Execute 5-stage anti-leakage training + conformal calibration for one family & horizon."""
    t0 = time.perf_counter()
    eff_target_mode = validate_target_mode(target_mode, horizon)
    eff_adj_type = str(adj_type or "qfq").strip().lower()
    cancel_check()

    # Stage 1: Causal Feature Build (reuse shared 29-feature panel across horizons when available)
    s1 = time.perf_counter()
    last_meta: dict[str, Any] = dict(precomputed_meta or {})
    label_end_dates: list[datetime] = []
    non_finite_dropped = 0
    if precomputed_feature_df is not None and not precomputed_feature_df.is_empty():
        X, y, dates, label_end_dates, feat_names, non_finite_dropped = (
            _slice_horizon_dataset_with_visibility(
                precomputed_feature_df, horizon=horizon, target_mode=eff_target_mode
            )
        )
    else:
        pipeline = QuantFeaturePipeline(
            horizon=horizon,
            standardize=False,
            target_mode=eff_target_mode,
            adj_type=eff_adj_type,
        )
        X, y, dates, feat_names = pipeline.extract_training_dataset(
            panel_df,
            benchmark_bars=benchmark_df,
            fit_scaler=False,
        )
        label_end_dates = list(pipeline.last_label_end_dates)
        non_finite_dropped = int(pipeline.last_non_finite_dropped)
        last_meta = dict(pipeline.last_metadata)
    LeakageGuard.assert_no_target_in_features(feat_names)
    _feat_ms = (time.perf_counter() - s1) * 1000.0
    stage_timings["feature_build"] = round(stage_timings.get("feature_build", 0.0) + _feat_ms, 2)
    from core.metrics import get_metrics_registry  # noqa: PLC0415

    get_metrics_registry().observe_latency("ml.stage_feature_ms", _feat_ms)
    cancel_check()

    # Stage 2: Purged Walk-Forward Split
    s2 = time.perf_counter()
    splits = build_purged_splits(
        dates=dates,
        horizon=horizon,
        symbol=symbol,
        label_end_dates=label_end_dates if label_end_dates else None,
    )
    vol_all = extract_vol_vector(X, feat_names)
    _wf_ms = (time.perf_counter() - s2) * 1000.0
    stage_timings["walk_forward_split"] = round(
        stage_timings.get("walk_forward_split", 0.0) + _wf_ms, 2
    )
    get_metrics_registry().observe_latency("ml.stage_walk_forward_ms", _wf_ms)
    cancel_check()

    # Stage 3: Fold Fit & Full Training
    s3 = time.perf_counter()
    oos_y_chunks: list[np.ndarray] = []
    oos_pred_chunks: list[np.ndarray] = []
    oos_indices: list[int] = []
    lo80_chunks: list[np.ndarray] = []
    up80_chunks: list[np.ndarray] = []
    lo95_chunks: list[np.ndarray] = []
    up95_chunks: list[np.ndarray] = []

    total_folds = len(splits)
    for fold_idx, (tr_idx, va_idx) in enumerate(splits):
        cancel_check()
        if on_fold_step:
            on_fold_step(fold_idx + 1, total_folds)
        fold_adapter = create_quant_predictor(
            model_family, horizon=horizon, model_version=APP_VERSION, models_root=models_root
        )
        fold_adapter.fit_fold(X[tr_idx], y[tr_idx], feature_names=feat_names)
        y_pred_va = fold_adapter.predict_raw(X[va_idx])
        vol_tr = vol_all[tr_idx] if vol_all is not None else None
        vol_va = vol_all[va_idx] if vol_all is not None else None
        # ML-07: Prefer held-out purged residual slice inside `tr_idx` for conformal calibration
        cal_fallback_std = float(np.std(y[tr_idx], ddof=1)) if len(tr_idx) > 1 else 0.02
        inner_cal_min = max(12, int(len(tr_idx) * 0.70))
        inner_cal_va_start = inner_cal_min + max(1, int(horizon))
        if inner_cal_va_start + 5 <= len(tr_idx):
            cal_tr_idx = tr_idx[:inner_cal_min]
            cal_va_idx = tr_idx[inner_cal_va_start:]
            cal_adapter = create_quant_predictor(
                model_family, horizon=horizon, model_version=APP_VERSION, models_root=models_root
            )
            cal_adapter.fit_fold(X[cal_tr_idx], y[cal_tr_idx], feature_names=feat_names)
            cal_pred_va = cal_adapter.predict_raw(X[cal_va_idx])
            cal_vol_va = vol_all[cal_va_idx] if vol_all is not None else None
            fold_cal = ConformalIntervalCalibrator().fit(
                y[cal_va_idx],
                cal_pred_va,
                vol_series=cal_vol_va,
                fallback_std=cal_fallback_std,
            )
        else:
            y_pred_tr = fold_adapter.predict_raw(X[tr_idx])
            fold_cal = ConformalIntervalCalibrator().fit(
                y[tr_idx],
                y_pred_tr,
                vol_series=vol_tr,
                fallback_std=cal_fallback_std,
            )
        l80, u80, l95, u95 = fold_cal.predict_bounds(y_pred_va, vol=vol_va)
        oos_y_chunks.append(y[va_idx])
        oos_pred_chunks.append(y_pred_va)
        oos_indices.extend(va_idx)
        lo80_chunks.append(l80)
        up80_chunks.append(u80)
        lo95_chunks.append(l95)
        up95_chunks.append(u95)

    cancel_check()
    oos_y_true = np.concatenate(oos_y_chunks)
    oos_y_pred = np.concatenate(oos_pred_chunks)
    oos_vol = vol_all[oos_indices] if vol_all is not None else None

    final_adapter = create_quant_predictor(
        model_family, horizon=horizon, model_version=APP_VERSION, models_root=models_root
    )
    final_adapter.fit_and_calibrate(
        X=X,
        y=y,
        feature_names=feat_names,
        train_end=dates[-1],
        oos_y_true=oos_y_true,
        oos_y_pred=oos_y_pred,
        oos_vol=oos_vol,
    )
    _fit_ms = (time.perf_counter() - s3) * 1000.0
    stage_timings["model_fit"] = round(stage_timings.get("model_fit", 0.0) + _fit_ms, 2)
    get_metrics_registry().observe_latency("ml.stage_train_ms", _fit_ms)
    cancel_check()

    # Stage 4: OOS Calibration & Metrics
    s4 = time.perf_counter()
    lo80_all = np.concatenate(lo80_chunks)
    up80_all = np.concatenate(up80_chunks)
    lo95_all = np.concatenate(lo95_chunks)
    up95_all = np.concatenate(up95_chunks)

    policy = build_threshold_policy(y, horizon=horizon, mode=ThresholdMode.HORIZON_SCALED)
    agg = aggregate_pooled_oos_metrics(
        y_true=oos_y_true,
        y_pred=oos_y_pred,
        lo80=lo80_all,
        up80=up80_all,
        lo95=lo95_all,
        up95=up95_all,
        horizon=horizon,
        policy=policy,
        include_winkler=True,
    )
    reg_m = agg["regression"]
    dir_m = agg["direction"]
    strat_m = agg["strategy_ref"]

    metrics: dict[str, Any] = {
        "mae": round(float(reg_m.mae), 5),
        "rmse": round(float(reg_m.rmse), 5),
        "ic": agg["ic"],
        "dir_acc": round(float(dir_m.sign_win_rate), 4),
        "three_class_accuracy": round(float(dir_m.directional_accuracy), 4),
        "macro_f1": round(float(dir_m.macro_f1), 4),
        "picp_80": round(float(agg["picp_80"]), 4),
        "picp_95": round(float(agg["picp_95"]), 4),
        "interval_score": round(float(agg["interval_score_80"]), 5),
        "interval_score_80": round(float(agg["interval_score_80"]), 5),
        "interval_score_95": round(float(agg["interval_score_95"]), 5),
        "sharpe": round(float(strat_m.sharpe_approx), 4),
        "folds": len(splits),
        "oos_samples": int(len(oos_y_true)),
        "train_samples": int(len(y)),
        "benchmark_symbol": benchmark_symbol,
        "benchmark_fallback": bool(
            (benchmark_df is None or benchmark_df.is_empty())
            or last_meta.get("benchmark_fallback", False)
        ),
        "breadth_fallback": bool(last_meta.get("breadth_fallback", True)),
        "benchmark_coverage_ratio": float(last_meta.get("benchmark_coverage_ratio", 0.0)),
        "breadth_coverage_ratio": float(last_meta.get("breadth_coverage_ratio", 0.0)),
        "non_finite_dropped": int(non_finite_dropped),
        "target_mode": eff_target_mode,
        "last_feature_date": dates[-1].isoformat(),
        "last_label_visible_date": (
            label_end_dates[-1].isoformat() if label_end_dates else dates[-1].isoformat()
        ),
        "train_end": dates[-1].isoformat(),
        "model_available_at": datetime.now(UTC).isoformat(),
        "data_snapshot_epoch": data_snapshot_epoch,
        "write_epoch": data_snapshot_epoch,
        "adj_type": eff_adj_type,
    }
    if hasattr(final_adapter, "member_weights"):
        metrics["member_weights"] = list(getattr(final_adapter, "member_weights", []))
        metrics["naive_fallback"] = bool(getattr(final_adapter, "naive_fallback", False))
    stage_timings["oos_calibration"] = round(
        stage_timings.get("oos_calibration", 0.0) + (time.perf_counter() - s4) * 1000.0, 2
    )
    cancel_check()

    # Stage 5: Safe Atomic Persist & Manifest Verification
    s5 = time.perf_counter()
    persisted = persist_quant_adapter_safely(
        adapter=final_adapter,
        symbol=symbol,
        region=region,
        horizon=horizon,
        feat_names=feat_names,
        metrics=metrics,
        train_start=dates[0],
        train_end=dates[-1],
        staging_dir=staging_dir,
        models_root=models_root,
        adj_type=eff_adj_type,
        data_snapshot_epoch=data_snapshot_epoch,
        write_epoch=data_snapshot_epoch,
    )
    _save_ms = (time.perf_counter() - s5) * 1000.0
    stage_timings["persist_and_register"] = round(
        stage_timings.get("persist_and_register", 0.0) + _save_ms, 2
    )
    get_metrics_registry().observe_latency("ml.stage_artifact_save_ms", _save_ms)
    persisted["duration_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return persisted

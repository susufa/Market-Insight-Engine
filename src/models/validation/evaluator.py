"""
models/validation/evaluator.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Walk-forward model evaluation and baseline benchmarking engine (Step 3 hardened).

Guarantees:
- Strict point-in-time isolation with purged label boundaries (`gap >= horizon`).
- Fresh predictor clones per fold so training/OOF scales never leak across folds.
- Pooled outer sample aggregation (`MetricRegistry`) rather than naive RMSE averaging.
- Full fold-level traceability, 80% & 95% interval verification, and explicit failure reporting.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from datetime import UTC, datetime

import numpy as np

from core.entities import MarketBar, Timeframe
from core.interfaces.predictor import BasePredictor
from core.security import sanitize_public_error
from models.baselines.naive import NaiveBaselinePredictor
from models.entities import ModelEvaluationSummary
from models.evaluation_entities import (
    FoldDistributionStats,
    FoldEvaluationRecord,
    ModelEvaluationDetail,
)
from models.execution import PredictionCancelledError
from models.features import FEATURE_SCHEMA_HASH, FeaturePipeline
from models.metrics import MetricRegistry
from models.thresholds import ThresholdMode, ThresholdPolicy, build_threshold_policy
from models.validation.leakage_guard import DataLeakageGuard
from models.validation.splitter import TimeSeriesSplitter


def _clone_fresh_predictor(
    predictor: BasePredictor,
    *,
    horizon: int,
    random_state_override: int | None = None,
) -> BasePredictor:
    """Create a fresh unfitted predictor clone for isolated fold evaluation."""
    cls = type(predictor)
    threshold_mode = getattr(predictor, "_threshold_mode", None)
    kwargs: dict[str, object] = {
        "model_version": predictor.model_version,
        "horizon": horizon,
    }
    if threshold_mode is not None:
        kwargs["threshold_mode"] = threshold_mode
    alpha = getattr(predictor, "_alpha", None)
    if alpha is not None:
        kwargs["alpha"] = alpha
    params = getattr(predictor, "_params", None)
    if isinstance(params, dict):
        for k in (
            "n_estimators",
            "learning_rate",
            "max_depth",
            "num_leaves",
            "subsample",
            "colsample_bytree",
            "random_state",
        ):
            if k in params:
                kwargs[k] = params[k]
        if random_state_override is not None and "random_state" in params:
            kwargs["random_state"] = random_state_override
    return cls(**kwargs)


def _compute_fold_dist_stats(
    metric_name: str,
    values: list[float],
    weights: list[int],
    aggregation_note: str,
) -> FoldDistributionStats | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    w_arr = np.asarray(weights, dtype=float)
    total_w = float(np.sum(w_arr))
    w_mean = float(np.sum(arr * w_arr) / total_w) if total_w > 0 else float(np.mean(arr))
    return FoldDistributionStats(
        metric=metric_name,
        aggregation_note=aggregation_note,
        mean=round(float(np.mean(arr)), 6),
        std=round(float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0, 6),
        min_fold=round(float(np.min(arr)), 6),
        max_fold=round(float(np.max(arr)), 6),
        weighted_mean=round(w_mean, 6),
    )


class WalkForwardEvaluator:
    """
    Executes walk-forward backtest evaluation across expanding folds,
    producing pooled metrics, 80%/95% interval calibration metrics, and fold records.
    """

    def __init__(
        self,
        min_train_size: int = 250,
        test_size: int = 60,
        gap_size: int = 5,
        horizon: int = 5,
    ) -> None:
        safe_horizon = max(1, min(60, int(horizon)))
        effective_gap = max(int(gap_size), safe_horizon)
        self.splitter = TimeSeriesSplitter(
            min_train_size=min_train_size,
            test_size=test_size,
            gap_size=effective_gap,
            mode="expanding",
            label_horizon=safe_horizon,
        )
        self.pipeline = FeaturePipeline(horizon=safe_horizon)
        self.guard = DataLeakageGuard()
        self.last_oof_residuals: np.ndarray = np.empty(0, dtype=float)
        self.last_detail: ModelEvaluationDetail | None = None

    def evaluate_model_detailed(
        self,
        predictor: BasePredictor,
        bars: Sequence[MarketBar],
        baseline: BasePredictor | None = None,
        *,
        symbol: str | None = None,
        timeframe: str = "1d",
        model_id: str | None = None,
        random_seed: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[ModelEvaluationSummary, ModelEvaluationDetail]:
        """
        Run strictly isolated walk-forward evaluation returning both backward-compatible
        `ModelEvaluationSummary` and complete Step 3 `ModelEvaluationDetail`.
        """
        sorted_bars = sorted(bars, key=lambda b: b.ts)
        for idx in range(len(sorted_bars) - 1):
            if sorted_bars[idx].ts >= sorted_bars[idx + 1].ts:
                raise ValueError("Duplicate or non-increasing timestamps detected in market bars.")

        horizon = self.pipeline.horizon
        X_full, y_full, full_dates, _ = self.pipeline.extract_training_dataset(sorted_bars)
        n_samples = len(y_full)
        min_req = self.splitter.min_train_size + self.splitter.gap_size + self.splitter.test_size
        if n_samples < min_req:
            raise ValueError(
                f"Insufficient sample points ({n_samples}) for walk-forward evaluation "
                f"(require >= {min_req})."
            )

        ts_to_raw_idx = {b.ts: idx for idx, b in enumerate(sorted_bars)}
        sample_raw_indices = [ts_to_raw_idx[dt] for dt in full_dates]

        if baseline is None:
            baseline = NaiveBaselinePredictor(horizon=horizon)

        target_spec = MetricRegistry.build_target_spec(horizon=horizon)
        cfg_fp = (
            predictor.config_fingerprint()
            if hasattr(predictor, "config_fingerprint")
            else f"h{horizon}"
        )
        t_mode_raw = getattr(predictor, "_threshold_mode", ThresholdMode.HORIZON_SCALED)
        threshold_mode = (
            t_mode_raw
            if isinstance(t_mode_raw, ThresholdMode)
            else ThresholdMode(str(t_mode_raw))
        )

        fold_records: list[FoldEvaluationRecord] = []
        baseline_metrics: list[dict[str, float]] = []

        pooled_y_true: list[float] = []
        pooled_y_pred: list[float] = []
        pooled_lo80: list[float] = []
        pooled_hi80: list[float] = []
        pooled_lo95: list[float] = []
        pooled_hi95: list[float] = []
        fold_maes: list[float] = []
        fold_rmses: list[float] = []
        fold_accs: list[float] = []
        fold_picp80s: list[float] = []
        fold_picp95s: list[float] = []
        fold_weights: list[int] = []

        last_threshold_policy: dict[str, object] = {}
        active_policy_obj: ThresholdPolicy | None = None
        eval_timeframe = sorted_bars[0].timeframe if sorted_bars else Timeframe.D1
        eff_symbol = symbol or (sorted_bars[0].symbol if sorted_bars else "GLOBAL")

        for fold_idx, (train_idx, test_idx) in enumerate(self.splitter.split(n_samples)):
            if cancel_event is not None and cancel_event.is_set():
                raise PredictionCancelledError("Walk-forward evaluation cancelled cooperatively.")

            train_dates = [full_dates[i] for i in train_idx]
            test_dates = [full_dates[i] for i in test_idx]

            # 1. Point-in-time anti-leakage & purged label horizon audit
            self.guard.assert_strict_chronology(
                train_dates,
                test_dates,
                label_horizon_bars=horizon,
                calendar_dates=full_dates,
            )

            first_test_raw_idx = sample_raw_indices[test_idx[0]]
            last_train_label_end_raw = sample_raw_indices[train_idx[-1]] + horizon + 1
            if last_train_label_end_raw > first_test_raw_idx:
                raise RuntimeError("Purging invariant violated: train labels overlap test start.")
            purged_count = int(test_idx[0] - train_idx[-1] - 1)

            fold_train_bars = sorted_bars[:last_train_label_end_raw]
            fold_pipeline = FeaturePipeline(horizon=horizon)
            X_tr_raw, y_tr_raw, train_raw_dates, _ = fold_pipeline.fit_transform_training(
                fold_train_bars
            )
            train_date_set = set(train_dates)
            keep_tr_mask = [d in train_date_set for d in train_raw_dates]
            X_train = X_tr_raw[keep_tr_mask]
            y_train = y_tr_raw[keep_tr_mask]

            last_test_label_end_raw = sample_raw_indices[test_idx[-1]] + horizon + 1
            fold_eval_bars = sorted_bars[:last_test_label_end_raw]
            X_ev_raw, y_ev_raw, ev_raw_dates, _ = FeaturePipeline(
                horizon=horizon
            ).extract_training_dataset(fold_eval_bars)
            test_date_set = set(test_dates)
            keep_te_mask = [d in test_date_set for d in ev_raw_dates]
            X_test = X_ev_raw[keep_te_mask]
            y_test = y_ev_raw[keep_te_mask]

            if len(y_train) == 0 or len(y_test) == 0:
                raise ValueError("Empty fold dataset after strict boundary slicing.")

            train_cutoff = max(train_dates)
            fold_model = _clone_fresh_predictor(
                predictor, horizon=horizon, random_state_override=random_seed
            )

            try:
                fold_model.fit(X_train, y_train, train_end=train_cutoff)
                fold_preds_list: list[float] = []
                fold_lo80_list: list[float] = []
                fold_hi80_list: list[float] = []
                fold_lo95_list: list[float] = []
                fold_hi95_list: list[float] = []

                for row_i in range(len(y_test)):
                    pred_out = fold_model.predict(
                        X_test[row_i : row_i + 1],
                        as_of=test_dates[row_i],
                        horizon=horizon,
                        timeframe=eval_timeframe,
                    )
                    pt = float(pred_out["point_estimate"])
                    l80 = float(pred_out["lower_bound"])
                    u80 = float(pred_out["upper_bound"])
                    l95 = float(
                        pred_out.get(
                            "lower_bound_95",
                            pt - 1.960 * max(1e-4, (u80 - l80) / (2.0 * 1.2816)),
                        )
                    )
                    u95 = float(
                        pred_out.get(
                            "upper_bound_95",
                            pt + 1.960 * max(1e-4, (u80 - l80) / (2.0 * 1.2816)),
                        )
                    )
                    fold_preds_list.append(pt)
                    fold_lo80_list.append(l80)
                    fold_hi80_list.append(u80)
                    fold_lo95_list.append(l95)
                    fold_hi95_list.append(u95)

                fp = np.asarray(fold_preds_list, dtype=float)
                fl80 = np.asarray(fold_lo80_list, dtype=float)
                fh80 = np.asarray(fold_hi80_list, dtype=float)
                fl95 = np.asarray(fold_lo95_list, dtype=float)
                fh95 = np.asarray(fold_hi95_list, dtype=float)

                policy_obj = getattr(fold_model, "_threshold_policy", None)
                if not isinstance(policy_obj, ThresholdPolicy):
                    policy_obj = build_threshold_policy(
                        y_train, horizon=horizon, mode=threshold_mode
                    )
                active_policy_obj = policy_obj
                last_threshold_policy = policy_obj.model_dump(mode="json")

                reg_m = MetricRegistry.compute_regression(y_test, fp, target_spec=target_spec)
                dir_m = MetricRegistry.compute_direction(y_test, fp, policy=policy_obj)
                iv80_m = MetricRegistry.compute_interval(
                    y_test, fl80, fh80, nominal_confidence=0.80
                )
                iv95_m = MetricRegistry.compute_interval(
                    y_test, fl95, fh95, nominal_confidence=0.95
                )
                strat_m = MetricRegistry.compute_strategy_reference(y_test, fp, horizon=horizon)

                invalid_cnt = reg_m.invalid_count
                valid_cnt = reg_m.sample_count
                fold_status = (
                    "failed"
                    if valid_cnt == 0
                    else ("partial" if invalid_cnt > 0 else "ok")
                )

                oof_scale = float(
                    getattr(fold_model, "_residual_std", getattr(fold_model, "_std", 0.02))
                )
                fold_unc_src = str(getattr(fold_model, "_uncertainty_source", "uncalibrated"))

                fold_records.append(
                    FoldEvaluationRecord(
                        fold_index=fold_idx,
                        status=fold_status,
                        model_id=model_id,
                        feature_schema_hash=FEATURE_SCHEMA_HASH,
                        horizon=horizon,
                        gap_size=self.splitter.gap_size,
                        purged_count=purged_count,
                        train_start=train_dates[0].isoformat(),
                        train_end=train_dates[-1].isoformat(),
                        test_start=test_dates[0].isoformat(),
                        test_end=test_dates[-1].isoformat(),
                        train_sample_count=len(y_train),
                        test_sample_count=len(y_test),
                        valid_sample_count=valid_cnt,
                        invalid_prediction_count=invalid_cnt,
                        oof_calibrated_std=round(oof_scale, 6),
                        uncertainty_source=fold_unc_src,
                        regression=reg_m,
                        direction=dir_m,
                        interval_80=iv80_m,
                        interval_95=iv95_m,
                        strategy_ref=strat_m,
                    )
                )

                if valid_cnt > 0:
                    valid_mask = (
                        np.isfinite(y_test)
                        & np.isfinite(fp)
                        & np.isfinite(fl80)
                        & np.isfinite(fh80)
                        & np.isfinite(fl95)
                        & np.isfinite(fh95)
                    )
                    pooled_y_true.extend(y_test[valid_mask].tolist())
                    pooled_y_pred.extend(fp[valid_mask].tolist())
                    pooled_lo80.extend(fl80[valid_mask].tolist())
                    pooled_hi80.extend(fh80[valid_mask].tolist())
                    pooled_lo95.extend(fl95[valid_mask].tolist())
                    pooled_hi95.extend(fh95[valid_mask].tolist())
                    fold_maes.append(reg_m.mae)
                    fold_rmses.append(reg_m.rmse)
                    fold_accs.append(dir_m.directional_accuracy)
                    fold_picp80s.append(iv80_m.picp)
                    fold_picp95s.append(iv95_m.picp)
                    fold_weights.append(valid_cnt)
            except PredictionCancelledError:
                raise
            except Exception as exc:
                fold_records.append(
                    FoldEvaluationRecord(
                        fold_index=fold_idx,
                        status="failed",
                        error=sanitize_public_error(str(exc)),
                        model_id=model_id,
                        feature_schema_hash=FEATURE_SCHEMA_HASH,
                        horizon=horizon,
                        gap_size=self.splitter.gap_size,
                        purged_count=purged_count,
                        train_start=train_dates[0].isoformat(),
                        train_end=train_dates[-1].isoformat(),
                        test_start=test_dates[0].isoformat(),
                        test_end=test_dates[-1].isoformat(),
                        train_sample_count=len(y_train),
                        test_sample_count=len(y_test),
                        valid_sample_count=0,
                        invalid_prediction_count=len(y_test),
                    )
                )

            # Baseline on exact same split
            fold_baseline = _clone_fresh_predictor(baseline, horizon=horizon)
            try:
                fold_baseline.fit(X_train, y_train, train_end=train_cutoff)
                if isinstance(fold_baseline, NaiveBaselinePredictor):
                    b_res = fold_baseline.evaluate(
                        X_test, y_test, eval_start=min(test_dates), horizon=horizon
                    )
                else:
                    b_res = fold_baseline.evaluate(X_test, y_test, eval_start=min(test_dates))
                baseline_metrics.append(b_res)
            except Exception:
                baseline_metrics.append({"win_rate": 0.5, "sharpe": 0.0})

        yt_all = np.asarray(pooled_y_true, dtype=float)
        yp_all = np.asarray(pooled_y_pred, dtype=float)
        lo80_all = np.asarray(pooled_lo80, dtype=float)
        hi80_all = np.asarray(pooled_hi80, dtype=float)
        lo95_all = np.asarray(pooled_lo95, dtype=float)
        hi95_all = np.asarray(pooled_hi95, dtype=float)

        oof_arr = yt_all - yp_all if len(yt_all) > 0 else np.empty(0, dtype=float)
        self.last_oof_residuals = oof_arr
        oof_std = float(np.std(oof_arr, ddof=1)) if len(oof_arr) > 1 else None

        succeeded_folds = sum(1 for f in fold_records if f.status in ("ok", "partial"))
        failed_folds = sum(1 for f in fold_records if f.status == "failed")
        total_test_samples = sum(f.test_sample_count for f in fold_records)
        valid_test_samples = len(yt_all)
        invalid_test_samples = max(0, total_test_samples - valid_test_samples)

        eff_policy = active_policy_obj or build_threshold_policy(
            None, horizon=horizon, mode=threshold_mode
        )
        pooled_reg = MetricRegistry.compute_regression(yt_all, yp_all, target_spec=target_spec)
        pooled_dir = MetricRegistry.compute_direction(yt_all, yp_all, policy=eff_policy)
        pooled_iv80 = MetricRegistry.compute_interval(
            yt_all, lo80_all, hi80_all, nominal_confidence=0.80
        )
        pooled_iv95 = MetricRegistry.compute_interval(
            yt_all, lo95_all, hi95_all, nominal_confidence=0.95
        )
        pooled_strat = MetricRegistry.compute_strategy_reference(yt_all, yp_all, horizon=horizon)

        distributions: dict[str, FoldDistributionStats] = {}
        for key_name, vals, note in (
            ("mae", fold_maes, "Per-fold MAE distribution"),
            ("rmse", fold_rmses, "Overall RMSE uses pooled sqrt(mean(e^2)), not arithmetic mean"),
            ("directional_accuracy", fold_accs, "3-class Up/Flat/Down accuracy across folds"),
            ("picp_80", fold_picp80s, "80% prediction interval empirical coverage across folds"),
            ("picp_95", fold_picp95s, "95% prediction interval empirical coverage across folds"),
        ):
            st = _compute_fold_dist_stats(key_name, vals, fold_weights, note)
            if st is not None:
                distributions[key_name] = st

        overall_status = (
            "failed"
            if succeeded_folds == 0
            else ("partial" if failed_folds > 0 or invalid_test_samples > 0 else "completed")
        )
        detail = ModelEvaluationDetail(
            model_name=predictor.model_name,
            model_version=predictor.model_version,
            model_id=model_id,
            symbol=eff_symbol,
            horizon=horizon,
            timeframe=timeframe,
            target_spec=target_spec,
            feature_schema_hash=FEATURE_SCHEMA_HASH,
            config_fingerprint=cfg_fp,
            status=overall_status,
            error=(
                "All walk-forward folds failed during evaluation."
                if overall_status == "failed"
                else None
            ),
            total_folds=len(fold_records),
            succeeded_folds=succeeded_folds,
            failed_folds=failed_folds,
            total_test_samples=total_test_samples,
            valid_test_samples=valid_test_samples,
            invalid_test_samples=invalid_test_samples,
            pooled_regression=pooled_reg,
            pooled_direction=pooled_dir,
            pooled_interval_80=pooled_iv80,
            pooled_interval_95=pooled_iv95,
            pooled_strategy_ref=pooled_strat,
            fold_distributions=distributions,
            folds=fold_records,
            test_start=fold_records[0].test_start if fold_records else None,
            test_end=fold_records[-1].test_end if fold_records else None,
        )
        self.last_detail = detail

        b_win_rate = (
            float(np.mean([m.get("win_rate", 0.5) for m in baseline_metrics]))
            if baseline_metrics
            else 0.5
        )
        b_sharpe = (
            float(np.mean([m.get("sharpe", 0.0) for m in baseline_metrics]))
            if baseline_metrics
            else 0.0
        )
        outperformed = bool(
            succeeded_folds > 0
            and pooled_dir.sign_win_rate >= b_win_rate
            and pooled_strat.sharpe_approx >= b_sharpe
        )

        summary = ModelEvaluationSummary(
            model_name=predictor.model_name,
            model_version=predictor.model_version,
            model_id=model_id,
            symbol=symbol,
            horizon=horizon,
            timeframe=timeframe,
            sample_count=n_samples,
            fold_count=len(fold_records),
            failed_folds=failed_folds,
            invalid_samples=invalid_test_samples,
            win_rate=round(pooled_dir.sign_win_rate, 4),
            directional_accuracy=pooled_dir.directional_accuracy,
            macro_f1=pooled_dir.macro_f1,
            picp_80=pooled_iv80.picp,
            picp_95=pooled_iv95.picp,
            interval_score_80=pooled_iv80.interval_score,
            sharpe_ratio=pooled_strat.sharpe_approx,
            max_drawdown=pooled_strat.max_drawdown_approx,
            mae=round(pooled_reg.mae, 5),
            rmse=round(pooled_reg.rmse, 5),
            baseline_win_rate=round(b_win_rate, 4),
            baseline_sharpe=round(b_sharpe, 4),
            outperformed_baseline=outperformed,
            oof_residual_std=round(oof_std, 6) if oof_std is not None else None,
            threshold_policy=last_threshold_policy,
            uncertainty_source=(
                "purged_walk_forward_oof" if oof_std is not None else "uncalibrated"
            ),
            evaluation_detail=detail.model_dump(mode="json"),
            evaluation_time=datetime.now(UTC),
        )
        return summary, detail

    def evaluate_model(
        self,
        predictor: BasePredictor,
        bars: Sequence[MarketBar],
        baseline: BasePredictor | None = None,
        *,
        symbol: str | None = None,
        timeframe: str = "1d",
        cancel_event: threading.Event | None = None,
    ) -> ModelEvaluationSummary:
        """Execute Step 3 walk-forward validation and return enriched `ModelEvaluationSummary`."""
        summary, _ = self.evaluate_model_detailed(
            predictor,
            bars,
            baseline=baseline,
            symbol=symbol,
            timeframe=timeframe,
            cancel_event=cancel_event,
        )
        return summary

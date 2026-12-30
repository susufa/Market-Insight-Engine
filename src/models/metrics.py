"""
src/models/metrics.py
~~~~~~~~~~~~~~~~~~~~~
Unified prediction target specifications and canonical `MetricRegistry` (Step 3).

Design invariants:
- Explicitly separates return regression, price regression, 3-class direction
  classification, uncertainty interval evaluation, and strategy simulation reference.
- Direction classification uses Step 2 `ThresholdPolicy` boundaries (`up`, `flat`, `down`)
  consistently without inventing conflicting cutoffs or merging `flat` into `up/down`.
- Explicitly disables MAPE for return targets near/crossing zero.
- Uses pooled sample vectors for RMSE/MAE/PICP/IntervalScore across folds rather than
  naive arithmetic averaging of per-fold RMSEs.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from pydantic import BaseModel, Field

from models.entities import PredictionTaskType
from models.thresholds import ThresholdPolicy


class PredictionTargetSpec(BaseModel):
    """Canonical specification of what a model predicts and in what unit."""

    task_type: PredictionTaskType = PredictionTaskType.RETURN_REGRESSION
    target_name: str = "forward_return"
    unit: str = "decimal_return"
    horizon: int = Field(default=5, ge=1, le=60)
    mape_applicable: bool = False
    mape_note: str = (
        "MAPE is disabled for return targets because returns frequently cross or equal 0."
    )


class RegressionMetrics(BaseModel):
    sample_count: int
    invalid_count: int = 0
    mae: float
    rmse: float
    median_ae: float
    normalized_mae: float
    mape: float | None = None
    mape_applicable: bool = False


class ClassMetrics(BaseModel):
    precision: float
    recall: float
    f1: float
    support: int


class DirectionMetrics(BaseModel):
    sample_count: int
    invalid_count: int = 0
    directional_accuracy: float
    sign_win_rate: float
    macro_f1: float
    per_class: dict[str, ClassMetrics]
    confusion_matrix: dict[str, dict[str, int]]
    threshold_policy: dict[str, Any] = Field(default_factory=dict)


class IntervalMetrics(BaseModel):
    nominal_confidence: float
    sample_count: int
    invalid_count: int = 0
    picp: float
    coverage_gap: float
    mean_width: float
    interval_score: float
    calibration_status: str  # "VERIFIED" | "UNSTABLE_SMALL_SAMPLE" | "NOT_VERIFIED"


class StrategyReferenceMetrics(BaseModel):
    """Signal-conditioned horizon-strided return approximation (not a full trading backtest)."""

    is_backtest_approximation: bool = True
    disclaimer: str = (
        "Conditional non-overlapping signal return approximation; not live execution."
    )
    horizon: int
    long_only: bool = True
    friction_bps: float = 25.0
    non_overlapping_samples: int
    sharpe_approx: float
    max_drawdown_approx: float
    mean_net_return: float


class PredictionScorecard(BaseModel):
    """Unified prediction scorecard separating abstentions, flat actuals & unsettled tail."""

    total_rows: int
    settled_count: int
    unsettled_count: int
    abstain_count: int
    flat_actual_count: int
    directional_pred_count: int
    comparable_non_flat_count: int
    prediction_coverage: float
    directional_hit_rate: float | None = None
    always_up_baseline_rate: float | None = None
    flat_threshold: float = 0.0
    note: str = ""


def _classify_array(values: np.ndarray, policy: ThresholdPolicy) -> list[str]:
    labels: list[str] = []
    for v in values:
        if not np.isfinite(v):
            labels.append("invalid")
        elif v > policy.up_threshold:
            labels.append("up")
        elif v < policy.down_threshold:
            labels.append("down")
        else:
            labels.append("flat")
    return labels


class MetricRegistry:
    """Authoritative calculator for regression, direction, interval, and strategy metrics."""

    _CLASSES: tuple[str, ...] = ("up", "flat", "down")

    @staticmethod
    def build_target_spec(
        *,
        horizon: int,
        task_type: PredictionTaskType = PredictionTaskType.RETURN_REGRESSION,
    ) -> PredictionTargetSpec:
        if task_type == PredictionTaskType.RETURN_REGRESSION:
            return PredictionTargetSpec(
                task_type=task_type,
                target_name=f"forward_return_{horizon}d",
                unit="decimal_return",
                horizon=horizon,
                mape_applicable=False,
            )
        return PredictionTargetSpec(
            task_type=task_type,
            target_name=f"direction_state_{horizon}d",
            unit="class_probability",
            horizon=horizon,
            mape_applicable=False,
            mape_note="MAPE applies only to strictly positive ratio scales.",
        )

    @staticmethod
    def compute_regression(
        y_true: np.ndarray,
        y_pred: np.ndarray,
        *,
        target_spec: PredictionTargetSpec | None = None,
    ) -> RegressionMetrics:
        yt = np.asarray(y_true, dtype=float)
        yp = np.asarray(y_pred, dtype=float)
        if len(yt) != len(yp):
            raise ValueError(f"Mismatched length: len(y_true)={len(yt)} != len(y_pred)={len(yp)}")

        valid_mask = np.isfinite(yt) & np.isfinite(yp)
        invalid_count = int(len(yt) - int(np.sum(valid_mask)))
        if int(np.sum(valid_mask)) == 0:
            return RegressionMetrics(
                sample_count=0,
                invalid_count=invalid_count,
                mae=0.0,
                rmse=0.0,
                median_ae=0.0,
                normalized_mae=0.0,
                mape=None,
                mape_applicable=False,
            )

        yt_v = yt[valid_mask]
        yp_v = yp[valid_mask]
        abs_err = np.abs(yt_v - yp_v)
        mae = float(np.mean(abs_err))
        rmse = float(np.sqrt(np.mean((yt_v - yp_v) ** 2)))
        median_ae = float(np.median(abs_err))
        mean_abs_true = float(np.mean(np.abs(yt_v)))
        norm_mae = float(mae / max(mean_abs_true, 1e-6))

        mape_val: float | None = None
        mape_ok = bool(target_spec.mape_applicable) if target_spec else False
        if mape_ok and np.all(np.abs(yt_v) > 1e-6):
            mape_val = round(float(np.mean(abs_err / np.abs(yt_v))), 6)
        else:
            mape_ok = False

        return RegressionMetrics(
            sample_count=len(yt_v),
            invalid_count=invalid_count,
            mae=round(mae, 6),
            rmse=round(rmse, 6),
            median_ae=round(median_ae, 6),
            normalized_mae=round(norm_mae, 6),
            mape=mape_val,
            mape_applicable=mape_ok,
        )

    @classmethod
    def compute_direction(
        cls,
        y_true: np.ndarray,
        y_pred: np.ndarray,
        *,
        policy: ThresholdPolicy,
    ) -> DirectionMetrics:
        yt = np.asarray(y_true, dtype=float)
        yp = np.asarray(y_pred, dtype=float)
        if len(yt) != len(yp):
            raise ValueError("Mismatched length between y_true and y_pred.")

        matrix: dict[str, dict[str, int]] = {
            actual: dict.fromkeys(cls._CLASSES, 0) for actual in cls._CLASSES
        }
        valid_mask = np.isfinite(yt) & np.isfinite(yp)
        invalid_count = int(len(yt) - int(np.sum(valid_mask)))
        yt_v = yt[valid_mask]
        yp_v = yp[valid_mask]

        if len(yt_v) == 0:
            zero_classes = {
                c: ClassMetrics(precision=0.0, recall=0.0, f1=0.0, support=0) for c in cls._CLASSES
            }
            return DirectionMetrics(
                sample_count=0,
                invalid_count=invalid_count,
                directional_accuracy=0.0,
                sign_win_rate=0.0,
                macro_f1=0.0,
                per_class=zero_classes,
                confusion_matrix=matrix,
                threshold_policy=policy.model_dump(mode="json"),
            )

        true_labels = _classify_array(yt_v, policy)
        pred_labels = _classify_array(yp_v, policy)

        exact_matches = 0
        for t_lbl, p_lbl in zip(true_labels, pred_labels, strict=True):
            if t_lbl in matrix and p_lbl in matrix[t_lbl]:
                matrix[t_lbl][p_lbl] += 1
            if t_lbl == p_lbl:
                exact_matches += 1

        directional_accuracy = float(exact_matches / len(yt_v))
        sign_win_rate = float(np.mean(np.sign(yp_v) == np.sign(yt_v)))

        per_class: dict[str, ClassMetrics] = {}
        f1_values: list[float] = []
        for label in cls._CLASSES:
            tp = matrix[label][label]
            fn = sum(matrix[label][p] for p in cls._CLASSES if p != label)
            fp = sum(matrix[t][label] for t in cls._CLASSES if t != label)
            support = tp + fn
            prec = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
            rec = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
            f1 = float((2.0 * prec * rec) / (prec + rec)) if (prec + rec) > 0 else 0.0
            per_class[label] = ClassMetrics(
                precision=round(prec, 4),
                recall=round(rec, 4),
                f1=round(f1, 4),
                support=support,
            )
            if support > 0:
                f1_values.append(f1)

        macro_f1 = float(np.mean(f1_values)) if f1_values else 0.0

        return DirectionMetrics(
            sample_count=len(yt_v),
            invalid_count=invalid_count,
            directional_accuracy=round(directional_accuracy, 4),
            sign_win_rate=round(sign_win_rate, 4),
            macro_f1=round(macro_f1, 4),
            per_class=per_class,
            confusion_matrix=matrix,
            threshold_policy=policy.model_dump(mode="json"),
        )

    @staticmethod
    def compute_interval(
        y_true: np.ndarray,
        lower: np.ndarray,
        upper: np.ndarray,
        *,
        nominal_confidence: float,
        min_verified_samples: int = 20,
    ) -> IntervalMetrics:
        yt = np.asarray(y_true, dtype=float)
        lo = np.asarray(lower, dtype=float)
        hi = np.asarray(upper, dtype=float)
        if not (len(yt) == len(lo) == len(hi)):
            raise ValueError("Mismatched array lengths for interval evaluation.")
        if not (0.0 < nominal_confidence < 1.0):
            raise ValueError("nominal_confidence must be strictly inside (0, 1).")

        valid = np.isfinite(yt) & np.isfinite(lo) & np.isfinite(hi) & (hi >= lo)
        invalid_count = int(len(yt) - int(np.sum(valid)))
        n_valid = int(np.sum(valid))

        if n_valid == 0:
            return IntervalMetrics(
                nominal_confidence=round(nominal_confidence, 4),
                sample_count=0,
                invalid_count=invalid_count,
                picp=0.0,
                coverage_gap=round(-nominal_confidence, 4),
                mean_width=0.0,
                interval_score=0.0,
                calibration_status="NOT_VERIFIED",
            )

        yt_v = yt[valid]
        lo_v = lo[valid]
        hi_v = hi[valid]

        covered = (yt_v >= lo_v) & (yt_v <= hi_v)
        picp = float(np.mean(covered))
        widths = hi_v - lo_v
        mean_width = float(np.mean(widths))

        alpha = max(1e-6, 1.0 - float(nominal_confidence))
        below_pen = np.where(yt_v < lo_v, (2.0 / alpha) * (lo_v - yt_v), 0.0)
        above_pen = np.where(yt_v > hi_v, (2.0 / alpha) * (yt_v - hi_v), 0.0)
        interval_score = float(np.mean(widths + below_pen + above_pen))

        status = "VERIFIED" if n_valid >= min_verified_samples else "UNSTABLE_SMALL_SAMPLE"
        return IntervalMetrics(
            nominal_confidence=round(nominal_confidence, 4),
            sample_count=n_valid,
            invalid_count=invalid_count,
            picp=round(picp, 4),
            coverage_gap=round(picp - nominal_confidence, 4),
            mean_width=round(mean_width, 6),
            interval_score=round(interval_score, 6),
            calibration_status=status,
        )

    @staticmethod
    def compute_strategy_reference(
        y_true: np.ndarray,
        y_pred: np.ndarray,
        *,
        horizon: int = 5,
        long_only: bool = True,
        friction_bps: float = 25.0,
    ) -> StrategyReferenceMetrics:
        yt = np.asarray(y_true, dtype=float)
        yp = np.asarray(y_pred, dtype=float)
        valid = np.isfinite(yt) & np.isfinite(yp)
        yt_v = yt[valid]
        yp_v = yp[valid]
        safe_h = max(1, int(horizon))

        if len(yt_v) == 0:
            return StrategyReferenceMetrics(
                horizon=safe_h,
                long_only=long_only,
                friction_bps=friction_bps,
                non_overlapping_samples=0,
                sharpe_approx=0.0,
                max_drawdown_approx=0.0,
                mean_net_return=0.0,
            )

        pred_sign = np.sign(yp_v)
        positions = np.where(yp_v > 0.0, 1.0, 0.0) if long_only else pred_sign
        turnover = np.abs(np.diff(positions, prepend=0.0))
        net_ret = positions * yt_v - turnover * (friction_bps / 10000.0)

        non_overlap = net_ret[::safe_h]
        if len(non_overlap) < 2:
            non_overlap = net_ret

        mean_ret = float(np.mean(non_overlap))
        std_ret = float(np.std(non_overlap, ddof=1)) + 1e-6 if len(non_overlap) > 1 else 1e-6
        sharpe = float((mean_ret / std_ret) * math.sqrt(252.0 / float(safe_h)))

        cum = np.cumprod(1.0 + np.clip(non_overlap, -0.99, 10.0))
        running_max = np.maximum.accumulate(cum)
        dd = (running_max - cum) / np.maximum(running_max, 1e-6)
        max_dd = float(np.max(dd)) if len(dd) > 0 else 0.0

        return StrategyReferenceMetrics(
            horizon=safe_h,
            long_only=long_only,
            friction_bps=friction_bps,
            non_overlapping_samples=len(non_overlap),
            sharpe_approx=round(sharpe, 4),
            max_drawdown_approx=round(max_dd, 4),
            mean_net_return=round(mean_ret, 6),
        )

    @staticmethod
    def compute_prediction_scorecard(
        y_true: np.ndarray,
        y_pred: np.ndarray,
        *,
        flat_threshold: float = 0.0,
    ) -> PredictionScorecard:
        """
        Unified evaluation scorecard (`v0.11.3` 3B.4):
        - Zero predictions (`|y_pred| <= flat_threshold`) are counted as abstentions.
        - Flat actuals (`|y_true| <= flat_threshold`) are counted separately.
        - Unsettled / NaN outcomes are excluded from coverage and accuracy denominators.
        - `always_up_baseline_rate` uses the exact same comparable non-flat date set.
        """
        yt = np.asarray(y_true, dtype=float)
        yp = np.asarray(y_pred, dtype=float)
        if len(yt) != len(yp):
            raise ValueError(f"Mismatched length: len(y_true)={len(yt)} != len(y_pred)={len(yp)}")
        th = max(0.0, float(flat_threshold))
        total_rows = int(len(yt))
        settled_mask = np.isfinite(yt)
        unsettled_count = total_rows - int(np.sum(settled_mask))

        yt_s = yt[settled_mask]
        yp_s = yp[settled_mask]
        valid_pred_mask = np.isfinite(yp_s)
        settled_valid = int(np.sum(valid_pred_mask))
        yt_v = yt_s[valid_pred_mask]
        yp_v = yp_s[valid_pred_mask]

        abstain_mask = np.abs(yp_v) <= th
        abstain_count = int(np.sum(abstain_mask))
        flat_actual_mask = np.abs(yt_v) <= th
        flat_actual_count = int(np.sum(flat_actual_mask))

        dir_pred_mask = ~abstain_mask
        directional_pred_count = int(np.sum(dir_pred_mask))
        coverage = (directional_pred_count / settled_valid) if settled_valid > 0 else 0.0

        comparable_mask = dir_pred_mask & (~flat_actual_mask)
        comparable_count = int(np.sum(comparable_mask))
        if comparable_count > 0:
            yt_c = yt_v[comparable_mask]
            yp_c = yp_v[comparable_mask]
            hit_rate: float | None = round(float(np.mean(np.sign(yp_c) == np.sign(yt_c))), 4)
            always_up: float | None = round(float(np.mean(yt_c > 0.0)), 4)
            note = ""
        else:
            hit_rate = None
            always_up = None
            note = "No comparable non-flat directional predictions with settled outcomes."

        return PredictionScorecard(
            total_rows=total_rows,
            settled_count=settled_valid,
            unsettled_count=unsettled_count,
            abstain_count=abstain_count,
            flat_actual_count=flat_actual_count,
            directional_pred_count=directional_pred_count,
            comparable_non_flat_count=comparable_count,
            prediction_coverage=round(coverage, 4),
            directional_hit_rate=hit_rate,
            always_up_baseline_rate=always_up,
            flat_threshold=th,
            note=note,
        )

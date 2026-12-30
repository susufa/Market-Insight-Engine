"""
src/models/validation/fold_metrics.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Shared purged walk-forward split construction and pooled OOS metric aggregation
helpers reused across `arena.py`, `validation/evaluator.py`, and `trainer_pipeline.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import numpy as np

from models.calibration.conformal import compute_winkler_interval_score
from models.metrics import MetricRegistry
from models.thresholds import ThresholdPolicy
from models.validation.leakage_guard import LeakageGuard
from models.validation.splitter import TimeSeriesSplitter


def build_purged_splits(
    *,
    dates: list[datetime],
    horizon: int,
    symbol: str,
    label_end_dates: Sequence[datetime] | None = None,
) -> list[tuple[list[int], list[int]]]:
    """Build strictly chronological purged expanding walk-forward splits."""
    n_samples = len(dates)
    if n_samples < 12:
        raise ValueError(
            f"Insufficient valid samples ({n_samples}) after warmup for '{symbol}' @ h={horizon}."
        )
    min_train = max(12, min(int(n_samples * 0.50), max(24, n_samples - horizon - 8)))
    remaining = max(0, n_samples - min_train - horizon)
    splits: list[tuple[list[int], list[int]]] = []
    if remaining >= 4:
        test_size = max(4, min(20, remaining // 3 or remaining))
        step_size = max(4, test_size)
        splitter = TimeSeriesSplitter(
            min_train_size=min_train,
            test_size=test_size,
            step_size=step_size,
            gap_size=horizon,
            mode="expanding",
            label_horizon=horizon,
        )
        splits = list(splitter.split(n_samples))
    if not splits:
        eff_train = max(10, n_samples - horizon - 3)
        if eff_train >= 8 and eff_train + horizon < n_samples:
            splits = [(list(range(0, eff_train)), list(range(eff_train + horizon, n_samples)))]
    if not splits:
        raise ValueError(
            f"Unable to construct purged walk-forward split (n={n_samples}, h={horizon})."
        )

    # Extra label-overlap purge when exact label_end_dates are supplied (e.g. open_to_open j+2 <= t)
    purged_splits: list[tuple[list[int], list[int]]] = []
    for tr_idx, va_idx in splits:
        if label_end_dates is not None and len(label_end_dates) == n_samples and va_idx:
            val_start_dt = dates[va_idx[0]]
            eff_tr = [j for j in tr_idx if label_end_dates[j] < val_start_dt]
        else:
            eff_tr = tr_idx
        if len(eff_tr) < 8 or not va_idx:
            continue
        LeakageGuard.assert_purged_walk_forward_split(eff_tr, va_idx, dates, horizon=horizon)
        purged_splits.append((eff_tr, va_idx))

    if not purged_splits:
        raise ValueError(
            f"Insufficient samples after strict label-end purging for '{symbol}' "
            f"(n={n_samples}, h={horizon}). Purge gap was NOT shrunk."
        )
    return purged_splits


def safe_ic(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Compute bounded Pearson correlation (information coefficient) safely."""
    if len(y_true) < 3:
        return 0.0
    std_t = float(np.std(y_true))
    std_p = float(np.std(y_pred))
    if std_t < 1e-12 or std_p < 1e-12:
        return 0.0
    val = float(np.corrcoef(y_true, y_pred)[0, 1])
    if not np.isfinite(val):
        return 0.0
    return round(max(-1.0, min(1.0, val)), 4)


def aggregate_pooled_oos_metrics(
    *,
    y_true: np.ndarray,
    y_pred: np.ndarray,
    lo80: np.ndarray,
    up80: np.ndarray,
    lo95: np.ndarray,
    up95: np.ndarray,
    horizon: int,
    policy: ThresholdPolicy,
    target_spec: Any | None = None,
    include_winkler: bool = True,
) -> dict[str, Any]:
    """Compute pooled regression, direction, interval, and strategy metrics over OOS arrays."""
    reg_m = (
        MetricRegistry.compute_regression(y_true, y_pred, target_spec=target_spec)
        if target_spec is not None
        else MetricRegistry.compute_regression(y_true, y_pred)
    )
    dir_m = MetricRegistry.compute_direction(y_true, y_pred, policy=policy)
    strat_m = MetricRegistry.compute_strategy_reference(y_true, y_pred, horizon=horizon)
    picp_80 = (
        float(np.mean((y_true >= lo80) & (y_true <= up80))) if len(y_true) > 0 else 0.0
    )
    picp_95 = (
        float(np.mean((y_true >= lo95) & (y_true <= up95))) if len(y_true) > 0 else 0.0
    )
    out: dict[str, Any] = {
        "regression": reg_m,
        "direction": dir_m,
        "strategy_ref": strat_m,
        "ic": safe_ic(y_true, y_pred),
        "picp_80": picp_80,
        "picp_95": picp_95,
    }
    if include_winkler:
        out["interval_score_80"] = compute_winkler_interval_score(
            y_true, lo80, up80, alpha=0.20
        )
        out["interval_score_95"] = compute_winkler_interval_score(
            y_true, lo95, up95, alpha=0.05
        )
    return out

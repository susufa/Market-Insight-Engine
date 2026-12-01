"""
src/models/validation/oof.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Purged out-of-sample (OOF) residual estimation utilities for uncertainty calibration.
Strictly prevents label-overlap leakage across internal validation splits by enforcing
`gap >= horizon` between every training fold end and validation fold start.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np


def compute_purged_oof_scale(
    fit_predict_fn: Callable[[np.ndarray, np.ndarray, np.ndarray], np.ndarray],
    X: np.ndarray,
    y: np.ndarray,
    *,
    horizon: int,
    n_splits: int = 4,
    min_train_samples: int = 20,
    min_oof_residuals: int = 10,
    floor: float = 1e-4,
    fallback_std: float | None = None,
) -> tuple[float, str, np.ndarray]:
    """
    Estimate out-of-sample residual standard deviation via purged sequential folds.

    Every fold enforces `train_end = val_start - max(1, horizon)`, ensuring that no
    training label window `(i, i + horizon]` overlaps `val_start..val_end`.
    Returns `(residual_std, uncertainty_source, oof_residuals_array)`.
    """
    n_samples = len(y)
    gap = max(1, int(horizon))
    oof_errors: list[float] = []

    if n_samples >= min_train_samples + gap + 5:
        usable = n_samples - min_train_samples - gap
        fold_size = max(5, usable // max(1, n_splits))
        actual_folds = max(1, usable // fold_size)

        for fold_idx in range(actual_folds):
            val_start = min_train_samples + gap + fold_idx * fold_size
            val_end = (
                n_samples
                if fold_idx == actual_folds - 1
                else min(n_samples, val_start + fold_size)
            )
            train_end = val_start - gap
            if train_end < min_train_samples or val_end <= val_start:
                continue
            assert train_end + gap <= val_start
            preds = fit_predict_fn(X[:train_end], y[:train_end], X[val_start:val_end])
            errs = np.asarray(y[val_start:val_end], dtype=float) - np.asarray(preds, dtype=float)
            finite_errs = errs[np.isfinite(errs)]
            if len(finite_errs) > 0:
                oof_errors.extend(finite_errs.tolist())

    oof_arr = np.asarray(oof_errors, dtype=float)
    if len(oof_arr) >= min_oof_residuals:
        std_val = float(np.std(oof_arr, ddof=1))
        return max(floor, std_val), "purged_oof_residuals", oof_arr

    # Explicit conservative fallback flagged as uncalibrated in metadata
    if fallback_std is not None and np.isfinite(fallback_std) and fallback_std > 0:
        est = float(fallback_std)
    elif len(y) > 1:
        est = float(np.std(y, ddof=1))
    else:
        est = 0.02
    return max(floor, est), "fallback_in_sample_uncalibrated", oof_arr

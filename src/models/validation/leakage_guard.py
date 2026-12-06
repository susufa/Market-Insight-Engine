"""
models/validation/leakage_guard.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Data leakage detection and point-in-time correctness verification.

Raises DataLeakageDetectedError upon any violation.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

import numpy as np
import polars as pl

from core.exceptions import DataLeakageDetectedError


class DataLeakageGuard:
    """
    Automated inspector and assertions for time-series point-in-time integrity.
    """

    @staticmethod
    def assert_strict_chronology(
        train_dates: Sequence[datetime | str],
        test_dates: Sequence[datetime | str],
        label_horizon_bars: int = 0,
        calendar_dates: Sequence[datetime | str] | None = None,
    ) -> None:
        """
        Verify that all training timestamps strictly precede all test timestamps.
        If label_horizon_bars > 0 and calendar_dates is provided, verifies that
        the latest training sample's forward label window has fully expired before min(test_dates).
        """
        if not train_dates or not test_dates:
            raise DataLeakageDetectedError("Train or test sequence is empty.")

        def _to_iso(d: datetime | str) -> str:
            return d.isoformat() if isinstance(d, datetime) else str(d)

        train_isos = [_to_iso(d) for d in train_dates]
        test_isos = [_to_iso(d) for d in test_dates]

        max_train = max(train_isos)
        min_test = min(test_isos)

        if max_train >= min_test:
            raise DataLeakageDetectedError(
                f"Temporal overlap detected: max(train_date)={max_train} >= "
                f"min(test_date)={min_test}. Future data leaked into training."
            )

        if label_horizon_bars > 0 and calendar_dates:
            cal_isos = [_to_iso(d) for d in calendar_dates]
            if max_train in cal_isos:
                train_idx = cal_isos.index(max_train)
                label_end_idx = train_idx + label_horizon_bars
                if label_end_idx < len(cal_isos):
                    label_end_iso = cal_isos[label_end_idx]
                    if label_end_iso >= min_test:
                        raise DataLeakageDetectedError(
                            f"Label lookahead overlap detected: train sample at {max_train} has a "
                            f"{label_horizon_bars}-bar label horizon expiring at {label_end_iso}, "
                            f"which overlaps with test start {min_test}."
                        )

    @staticmethod
    def assert_no_future_features(
        features_df: pl.DataFrame,
        as_of: datetime,
        timestamp_col: str = "ts",
    ) -> None:
        """
        Verify that no feature row in `features_df` has a timestamp > `as_of`.
        """
        if timestamp_col not in features_df.columns:
            return

        ts_series = features_df[timestamp_col]
        # Filter rows exceeding as_of
        if ts_series.dtype == pl.Utf8:
            as_of_str = as_of.isoformat()
            future_mask = ts_series > as_of_str
        else:
            future_mask = ts_series > as_of

        future_count = future_mask.sum()
        if future_count > 0:
            raise DataLeakageDetectedError(
                f"Features contain {future_count} rows with timestamps after as_of ({as_of})."
            )

    @staticmethod
    def assert_no_target_in_features(
        feature_columns: Sequence[str],
        target_name: str = "target",
    ) -> None:
        """
        Ensure the prediction target column is not present among the features.
        """
        forbidden_substrings = [target_name.lower(), "future_", "next_", "lead_", "label"]
        for col in feature_columns:
            col_lower = col.lower()
            is_suspicious = col_lower == target_name.lower() or any(
                sub in col_lower for sub in forbidden_substrings
            )
            if is_suspicious:
                raise DataLeakageDetectedError(
                    f"Suspicious feature column '{col}' detected. Target or future indicator "
                    f"must never be passed as an explanatory variable."
                )

    @staticmethod
    def assert_scaler_isolation(
        scaler_mean: np.ndarray | float,
        train_mean: np.ndarray | float,
        tol: float = 1e-5,
    ) -> None:
        """
        Ensure standardization scaler parameters match the training set alone,
        verifying the test set was not used in preprocessing.
        """
        diff = np.max(np.abs(scaler_mean - train_mean))
        if diff > tol:
            raise DataLeakageDetectedError(
                f"Scaler mean differs from training split mean (max diff={diff:.6f} > {tol}). "
                "Global or test-inclusive fitting detected."
            )

    @staticmethod
    def inspect_lookahead_correlation(
        features: np.ndarray,
        labels: np.ndarray,
        feature_names: list[str],
        threshold: float = 0.98,
    ) -> None:
        """
        Detect accidental target leakage where a feature has near-perfect correlation
        with the future label (e.g. leaking future close price).
        """
        for idx, col in enumerate(feature_names):
            feat = features[:, idx]
            # Avoid division by zero on flat feature
            std_f = np.std(feat)
            std_l = np.std(labels)
            if std_f < 1e-9 or std_l < 1e-9:
                continue

            corr = np.corrcoef(feat, labels)[0, 1]
            if np.abs(corr) >= threshold:
                raise DataLeakageDetectedError(
                    f"Feature '{col}' exhibits suspicious correlation ({corr:.4f} >= {threshold}) "
                    f"with the future target label. Possible future information leakage."
                )

    @staticmethod
    def assert_prefix_invariance(
        feature_fn: Callable[[Sequence[Any]], pl.DataFrame | np.ndarray],
        bars: Sequence[Any],
        *,
        cutoff_indices: Sequence[int] | None = None,
        feature_cols: Sequence[str] | None = None,
        tol: float = 1e-12,
    ) -> float:
        """
        Verify strict causal prefix invariance:
        evaluating `feature_fn(bars[:T+1])` yields identical features at row `T`
        as evaluating `feature_fn(bars[:N])`, within `tol` (`< 1e-12`).
        Returns observed maximum absolute drift.
        """
        n = len(bars)
        if n < 5:
            raise ValueError("Need at least 5 bars to test prefix invariance.")

        full_out = feature_fn(bars)
        ohlcv_cols = ("symbol", "ts", "open", "high", "low", "close", "volume", "amount")
        if isinstance(full_out, pl.DataFrame):
            cols = (
                list(feature_cols)
                if feature_cols is not None
                else [c for c in full_out.columns if c not in ohlcv_cols]
            )
            full_arr = full_out.select(cols).to_numpy().astype(np.float64)
            full_len = full_out.height
        else:
            full_arr = np.asarray(full_out, dtype=np.float64)
            full_len = full_arr.shape[0]

        if cutoff_indices is None:
            cand = [max(2, full_len - 20), max(2, full_len - 10), max(2, full_len - 2)]
            cutoffs = sorted({c for c in cand if 0 < c < n})
        else:
            cutoffs = [c for c in cutoff_indices if 0 <= c < min(n, full_len)]

        if not cutoffs:
            raise ValueError("No valid cutoff indices provided for prefix invariance check.")

        max_drift = 0.0
        for idx in cutoffs:
            pref_out = feature_fn(bars[: idx + 1])
            if isinstance(pref_out, pl.DataFrame):
                cols = (
                    list(feature_cols)
                    if feature_cols is not None
                    else [c for c in pref_out.columns if c not in ohlcv_cols]
                )
                pref_arr = pref_out.select(cols).to_numpy().astype(np.float64)
            else:
                pref_arr = np.asarray(pref_out, dtype=np.float64)

            if pref_arr.shape[0] <= idx:
                raise DataLeakageDetectedError(
                    f"Prefix feature output truncated unexpectedly at cutoff index {idx}."
                )
            v_pref = pref_arr[idx]
            v_full = full_arr[idx]
            finite_mask = np.isfinite(v_pref) & np.isfinite(v_full)
            nan_mismatch = np.isnan(v_pref) != np.isnan(v_full)
            if bool(np.any(nan_mismatch)):
                raise DataLeakageDetectedError(
                    f"Null/NaN warmup mismatch at index {idx} between prefix and full bars."
                )
            if bool(np.any(finite_mask)):
                drift = float(np.max(np.abs(v_pref[finite_mask] - v_full[finite_mask])))
                max_drift = max(max_drift, drift)
                if drift > tol:
                    raise DataLeakageDetectedError(
                        f"Prefix invariance violated at index {idx}: "
                        f"max_abs_diff={drift:.3e} > {tol:.1e}."
                    )
        return max_drift

    @staticmethod
    def assert_purged_walk_forward_split(
        train_indices: Sequence[int],
        test_indices: Sequence[int],
        dates: Sequence[datetime | str],
        horizon: int,
    ) -> None:
        """
        Verify strict unshuffled chronological walk-forward split with `gap >= horizon`.
        """
        if not train_indices or not test_indices:
            raise DataLeakageDetectedError("Train or test fold indices are empty.")
        if max(train_indices) >= min(test_indices):
            raise DataLeakageDetectedError("Chronological overlap between train and test indices.")
        gap = min(test_indices) - max(train_indices) - 1
        if gap < max(1, int(horizon)):
            raise DataLeakageDetectedError(
                f"Purged walk-forward gap ({gap}) < prediction horizon ({horizon})."
            )
        train_dates = [dates[i] for i in train_indices]
        test_dates = [dates[i] for i in test_indices]
        DataLeakageGuard.assert_strict_chronology(
            train_dates=train_dates,
            test_dates=test_dates,
            label_horizon_bars=horizon,
            calendar_dates=dates,
        )


LeakageGuard = DataLeakageGuard

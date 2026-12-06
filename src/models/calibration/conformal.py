"""
src/models/calibration/conformal.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Volatility-adaptive Conformal / Residual-Quantile prediction interval calibrator (`0.6.6`).

Fits split-conformal residual quantiles strictly on OOS residuals inside the
Walk-Forward calibration slice to shrink the empirical-vs-nominal gap for
both 80% (`[q10, q90]`) and 95% (`[q025, q975]`) intervals while enforcing strict
quantile monotonicity (`q025 <= q10 <= median <= q90 <= q975`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np


def compute_winkler_interval_score(
    y_true: np.ndarray,
    lower: np.ndarray,
    upper: np.ndarray,
    *,
    alpha: float,
) -> float:
    """
    Compute mean Winkler / Interval Score at miscoverage level `alpha`
    (`alpha = 0.20` for 80%, `alpha = 0.05` for 95%). Lower is better.
    """
    yt = np.asarray(y_true, dtype=float)
    lo = np.asarray(lower, dtype=float)
    hi = np.asarray(upper, dtype=float)
    valid = np.isfinite(yt) & np.isfinite(lo) & np.isfinite(hi) & (hi >= lo)
    if int(np.sum(valid)) == 0:
        return 0.0
    yt_v = yt[valid]
    lo_v = lo[valid]
    hi_v = hi[valid]
    safe_alpha = max(1e-6, min(0.999, float(alpha)))
    width = hi_v - lo_v
    pen_low = np.where(yt_v < lo_v, (2.0 / safe_alpha) * (lo_v - yt_v), 0.0)
    pen_high = np.where(yt_v > hi_v, (2.0 / safe_alpha) * (yt_v - hi_v), 0.0)
    return float(np.mean(width + pen_low + pen_high))


def _sanitize_vol_scale(
    vol_values: np.ndarray | None,
    *,
    ref_vol: float,
    count: int,
) -> np.ndarray:
    """Compute bounded positive multiplicative volatility factor (`[0.55, 2.25]`)."""
    if vol_values is None or len(vol_values) != count:
        return np.ones(count, dtype=float)
    arr = np.asarray(vol_values, dtype=float)
    safe_ref = max(1e-4, float(ref_vol))
    ratio = np.where(np.isfinite(arr) & (arr > 1e-6), arr / safe_ref, 1.0)
    return np.asarray(np.clip(ratio, 0.55, 2.25), dtype=float)


def _conformal_finite_sample_quantile(scores: np.ndarray, confidence: float) -> float:
    """Finite-sample conformal quantile ceiling((n+1) * confidence) / n capped cleanly."""
    clean = np.sort(np.asarray(scores, dtype=float))
    n = len(clean)
    if n == 0:
        return 0.02
    q_idx = min(n - 1, max(0, math.ceil((n + 1) * confidence) - 1))
    return max(1e-4, float(clean[q_idx]))


@dataclass
class ConformalIntervalCalibrator:
    """Split-conformal volatility-normalized residual quantile calibrator."""

    radius_80: float = 0.025
    radius_95: float = 0.045
    ref_vol: float = 0.20
    sample_count: int = 0
    method: str = "uncalibrated_default"

    def fit(
        self,
        y_true: np.ndarray,
        y_pred: np.ndarray,
        *,
        vol_series: np.ndarray | None = None,
        fallback_std: float | None = None,
    ) -> ConformalIntervalCalibrator:
        """
        Fit conformal 80% and 95% calibration radii from OOS residuals `(y_true - y_pred)`.
        Optional causal volatility vector (`vol_series`, strictly `<= T`) adapts width
        by regime while clipping the multiplier inside `[0.55, 2.25]`.
        """
        yt = np.asarray(y_true, dtype=float)
        yp = np.asarray(y_pred, dtype=float)
        mask = np.isfinite(yt) & np.isfinite(yp)
        n = int(np.sum(mask))
        if n < 5:
            std = max(1e-4, float(fallback_std)) if fallback_std and fallback_std > 0 else 0.02
            self.radius_80 = round(1.2816 * std, 6)
            self.radius_95 = round(max(self.radius_80 * 1.15, 1.960 * std), 6)
            self.sample_count = n
            self.method = "gaussian_fallback"
            return self

        yt_v = yt[mask]
        yp_v = yp[mask]
        abs_err = np.abs(yt_v - yp_v)

        ref_v = 0.20
        scales = np.ones(n, dtype=float)
        if vol_series is not None and len(vol_series) == len(yt):
            vol_v = np.asarray(vol_series, dtype=float)[mask]
            finite_vol = vol_v[np.isfinite(vol_v) & (vol_v > 1e-6)]
            if len(finite_vol) >= 3:
                ref_v = float(np.median(finite_vol))
                scales = _sanitize_vol_scale(vol_v, ref_vol=ref_v, count=n)

        norm_scores = abs_err / scales
        q80 = _conformal_finite_sample_quantile(norm_scores, 0.80)
        q95 = _conformal_finite_sample_quantile(norm_scores, 0.95)
        q95 = max(q95, q80)

        self.ref_vol = round(max(1e-4, ref_v), 6)
        self.radius_80 = round(max(1e-4, q80), 6)
        self.radius_95 = round(max(self.radius_80, q95), 6)
        self.sample_count = n
        self.method = "adaptive_conformal_quantile"
        return self

    def predict_bounds(
        self,
        y_pred: np.ndarray | float,
        *,
        vol: np.ndarray | float | None = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        Return strictly non-crossing `(lo_80, up_80, lo_95, up_95)` preserving:
        `lo_95 <= lo_80 <= y_pred <= up_80 <= up_95`.
        """
        pred_arr = np.atleast_1d(np.asarray(y_pred, dtype=float))
        n = len(pred_arr)
        if vol is None:
            scales = np.ones(n, dtype=float)
        elif isinstance(vol, (int, float)):
            scales = _sanitize_vol_scale(
                np.full(n, float(vol), dtype=float), ref_vol=self.ref_vol, count=n
            )
        else:
            scales = _sanitize_vol_scale(
                np.asarray(vol, dtype=float), ref_vol=self.ref_vol, count=n
            )

        half_80 = np.maximum(1e-5, self.radius_80 * scales)
        half_95 = np.maximum(half_80, self.radius_95 * scales)

        lo_80 = pred_arr - half_80
        up_80 = pred_arr + half_80
        lo_95 = np.minimum(lo_80, pred_arr - half_95)
        up_95 = np.maximum(up_80, pred_arr + half_95)
        return lo_80, up_80, lo_95, up_95

    def evaluate_oos(
        self,
        y_true: np.ndarray,
        y_pred: np.ndarray,
        *,
        vol_series: np.ndarray | None = None,
    ) -> dict[str, float]:
        """Compute empirical PICP 80/95 and Winkler Interval Scores cleanly."""
        yt = np.asarray(y_true, dtype=float)
        yp = np.asarray(y_pred, dtype=float)
        lo_80, up_80, lo_95, up_95 = self.predict_bounds(yp, vol=vol_series)
        valid = np.isfinite(yt) & np.isfinite(yp)
        if int(np.sum(valid)) == 0:
            return {
                "picp_80": 0.0,
                "picp_95": 0.0,
                "interval_score_80": 0.0,
                "interval_score_95": 0.0,
                "coverage_gap_80": -0.80,
                "coverage_gap_95": -0.95,
            }
        yt_v = yt[valid]
        picp_80 = float(np.mean((yt_v >= lo_80[valid]) & (yt_v <= up_80[valid])))
        picp_95 = float(np.mean((yt_v >= lo_95[valid]) & (yt_v <= up_95[valid])))
        is_80 = compute_winkler_interval_score(yt_v, lo_80[valid], up_80[valid], alpha=0.20)
        is_95 = compute_winkler_interval_score(yt_v, lo_95[valid], up_95[valid], alpha=0.05)
        return {
            "picp_80": round(picp_80, 4),
            "picp_95": round(picp_95, 4),
            "interval_score_80": round(is_80, 6),
            "interval_score_95": round(is_95, 6),
            "coverage_gap_80": round(picp_80 - 0.80, 4),
            "coverage_gap_95": round(picp_95 - 0.95, 4),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "radius_80": float(self.radius_80),
            "radius_95": float(self.radius_95),
            "ref_vol": float(self.ref_vol),
            "sample_count": int(self.sample_count),
            "method": str(self.method),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> ConformalIntervalCalibrator:
        if not isinstance(payload, dict):
            return cls()
        r80 = max(1e-5, float(payload.get("radius_80", 0.025)))
        r95 = max(r80, float(payload.get("radius_95", max(r80 * 1.2, 0.045))))
        return cls(
            radius_80=r80,
            radius_95=r95,
            ref_vol=max(1e-4, float(payload.get("ref_vol", 0.20))),
            sample_count=max(0, int(payload.get("sample_count", 0))),
            method=str(payload.get("method", "loaded_conformal")),
        )

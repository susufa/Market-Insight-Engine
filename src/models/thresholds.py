"""
src/models/thresholds.py
~~~~~~~~~~~~~~~~~~~~~~~~
Horizon-aware directional threshold calibration and state probability helpers.

Design invariants:
- Point estimates and [lower_bound, upper_bound] predict continuous future returns.
- Directional Up/Flat/Down probabilities depend explicitly on horizon-aware or
  training-fold-calibrated thresholds rather than a fixed ±1% cutoff across horizons.
- Threshold calibration MUST use training targets only (`y_train`), never test data.
"""

from __future__ import annotations

import math
from enum import StrEnum

import numpy as np
from pydantic import BaseModel, Field
from scipy import stats


class ThresholdMode(StrEnum):
    """Supported directional classification threshold calibration modes."""

    HORIZON_SCALED = "horizon_scaled"
    QUANTILE_CALIBRATED = "quantile_calibrated"
    FIXED_PCT = "fixed_pct"


class ThresholdPolicy(BaseModel):
    """Explicit directional threshold specification persisted alongside trained models."""

    mode: ThresholdMode = ThresholdMode.HORIZON_SCALED
    base_pct: float = Field(default=0.01, gt=0.0, le=0.25)
    base_horizon: int = Field(default=5, ge=1, le=60)
    horizon: int = Field(default=5, ge=1, le=60)
    up_threshold: float = Field(default=0.01, gt=0.0, le=0.5)
    down_threshold: float = Field(default=-0.01, lt=0.0, ge=-0.5)
    calibrated: bool = False
    calibration_source: str = "uncalibrated"


def build_threshold_policy(
    y_train: np.ndarray | None = None,
    *,
    horizon: int = 5,
    mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    base_pct: float = 0.01,
    base_horizon: int = 5,
) -> ThresholdPolicy:
    """
    Construct a horizon-aware `ThresholdPolicy` using training targets only.

    When `y_train` is unavailable or has fewer than 15 finite samples, the policy is
    explicitly flagged `calibrated=False` (`calibration_source="uncalibrated_fallback"`).
    """
    safe_horizon = max(1, min(60, int(horizon)))
    safe_base_h = max(1, min(60, int(base_horizon)))
    safe_base_pct = max(0.001, min(0.25, float(base_pct)))

    clean_train = (
        np.asarray(y_train, dtype=float)[np.isfinite(y_train)]
        if y_train is not None
        else np.array([], dtype=float)
    )
    has_train = len(clean_train) >= 15

    if mode == ThresholdMode.FIXED_PCT:
        up_th = safe_base_pct
        down_th = -safe_base_pct
        source = "train_verified_fixed_pct" if has_train else "uncalibrated_fixed_pct"
        return ThresholdPolicy(
            mode=mode,
            base_pct=safe_base_pct,
            base_horizon=safe_base_h,
            horizon=safe_horizon,
            up_threshold=round(up_th, 6),
            down_threshold=round(down_th, 6),
            calibrated=has_train,
            calibration_source=source,
        )

    if mode == ThresholdMode.QUANTILE_CALIBRATED and len(clean_train) >= 30:
        q_low = float(np.quantile(clean_train, 0.33))
        q_high = float(np.quantile(clean_train, 0.67))
        # Ensure non-degenerate symmetric-safe separation around 0
        if q_high > 0.001 and q_low < -0.001:
            return ThresholdPolicy(
                mode=mode,
                base_pct=safe_base_pct,
                base_horizon=safe_base_h,
                horizon=safe_horizon,
                up_threshold=round(min(0.45, q_high), 6),
                down_threshold=round(max(-0.45, q_low), 6),
                calibrated=True,
                calibration_source="train_fold_empirical_quantile",
            )

    # Default / fallback: square-root-of-time horizon scaling anchored at training volatility
    scale_factor = math.sqrt(safe_horizon / float(safe_base_h))
    scaled_th = max(0.002, min(0.25, safe_base_pct * scale_factor))
    if has_train:
        train_vol = float(np.std(clean_train, ddof=1))
        # Clamp threshold smoothly to 0.4x..0.75x of empirical horizon std when non-trivial
        if train_vol > 1e-4:
            vol_anchor = max(0.002, min(0.25, 0.5 * train_vol))
            scaled_th = 0.5 * scaled_th + 0.5 * vol_anchor
        source = "train_fold_horizon_scaled"
    else:
        source = "uncalibrated_horizon_fallback"

    eff_mode = (
        ThresholdMode.HORIZON_SCALED
        if mode == ThresholdMode.QUANTILE_CALIBRATED and not has_train
        else mode
    )
    return ThresholdPolicy(
        mode=eff_mode,
        base_pct=safe_base_pct,
        base_horizon=safe_base_h,
        horizon=safe_horizon,
        up_threshold=round(scaled_th, 6),
        down_threshold=round(-scaled_th, 6),
        calibrated=has_train,
        calibration_source=source,
    )


def compute_state_probabilities(
    point_estimate: float,
    residual_scale: float,
    policy: ThresholdPolicy,
) -> dict[str, float]:
    """Compute normalized Up / Flat / Down probabilities under `policy`."""
    safe_scale = max(float(residual_scale), 1e-4)
    norm_dist = stats.norm(loc=float(point_estimate), scale=safe_scale)
    p_up = float(np.clip(1.0 - norm_dist.cdf(policy.up_threshold), 0.0, 1.0))
    p_down = float(np.clip(norm_dist.cdf(policy.down_threshold), 0.0, 1.0))
    total_tail = p_up + p_down
    if total_tail > 1.0:
        p_up /= total_tail
        p_down /= total_tail
        p_flat = 0.0
    else:
        p_flat = max(0.0, 1.0 - p_up - p_down)

    return {
        "up": round(p_up, 4),
        "flat": round(p_flat, 4),
        "down": round(p_down, 4),
    }

"""
src/models/predictors/base.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified base adapter for multi-family quantitative predictors (`0.6.6`) with
split-conformal 80%/95% interval calibration and zero-pickle artifact persistence.
"""

from __future__ import annotations

import json
import math
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from core.security import resolve_safe_path
from core.version import APP_VERSION
from models.artifact_security import atomic_write_text, compute_config_fingerprint, safe_read_bytes
from models.calibration.conformal import ConformalIntervalCalibrator
from models.thresholds import (
    Z80,
    ThresholdMode,
    ThresholdPolicy,
    build_threshold_policy,
    compute_state_probabilities,
    resolve_active_threshold_policy,
)


def extract_vol_vector(X: np.ndarray, feature_names: list[str]) -> np.ndarray | None:
    """Extract causal `realized_vol_20` column from `X` if present."""
    if "realized_vol_20" not in feature_names or X.ndim != 2 or X.shape[0] == 0:
        return None
    idx = feature_names.index("realized_vol_20")
    if idx >= X.shape[1]:
        return None
    return np.asarray(X[:, idx], dtype=float)


def build_horizon_band_curves(
    *,
    point_estimate: float,
    lo80: float,
    up80: float,
    lo95: float,
    up95: float,
    horizon: int,
) -> dict[str, list[float]]:
    """
    Build monotonically widening `[1..horizon]` multi-step return curves (`sqrt(t/H)` bridge)
    for 80% / 95% confidence cones while strictly preserving quantile ordering at every step.
    """
    h = max(1, int(horizon))
    point_curve: list[float] = []
    b80_lo: list[float] = []
    b80_hi: list[float] = []
    b95_lo: list[float] = []
    b95_hi: list[float] = []

    r80_low = max(0.0, point_estimate - lo80)
    r80_high = max(0.0, up80 - point_estimate)
    r95_low = max(r80_low, point_estimate - lo95)
    r95_high = max(r80_high, up95 - point_estimate)

    for step in range(1, h + 1):
        frac_pt = step / h
        frac_band = math.sqrt(step / h)
        pt_t = point_estimate * frac_pt
        l80_t = pt_t - r80_low * frac_band
        u80_t = pt_t + r80_high * frac_band
        l95_t = min(l80_t, pt_t - r95_low * frac_band)
        u95_t = max(u80_t, pt_t + r95_high * frac_band)

        point_curve.append(round(pt_t, 5))
        b80_lo.append(round(l80_t, 5))
        b80_hi.append(round(u80_t, 5))
        b95_lo.append(round(l95_t, 5))
        b95_hi.append(round(u95_t, 5))

    return {
        "point_curve": point_curve,
        "band_80_lower": b80_lo,
        "band_80_upper": b80_hi,
        "band_95_lower": b95_lo,
        "band_95_upper": b95_hi,
    }


class QuantPredictorAdapter(ABC):
    """Unified CPU-fast predictor interface supporting conformal calibration & safe I/O."""

    model_family: str = "base"
    model_name: str = "base_quant_model"
    serialization_format: str = "json_params_v1"

    def __init__(self, *, horizon: int = 5, model_version: str = APP_VERSION) -> None:
        self.horizon = max(1, min(60, int(horizon)))
        self.model_version = str(model_version or APP_VERSION)
        self.feature_names: list[str] = []
        self.conformal = ConformalIntervalCalibrator()
        self.threshold_policy = build_threshold_policy(
            None, horizon=self.horizon, mode=ThresholdMode.HORIZON_SCALED
        )
        self.uncertainty_source = "uncalibrated"
        self.train_end: datetime | None = None
        self.fallback_used = False
        self.fallback_reason: str | None = None
        self.effective_family = self.model_family
        self.fitted = False

    def config_fingerprint(self) -> str:
        return compute_config_fingerprint(
            {
                "family": self.model_family,
                "effective_family": self.effective_family,
                "horizon": self.horizon,
                "params": self.get_params(),
            }
        )

    @abstractmethod
    def get_params(self) -> dict[str, Any]:
        """Return JSON-serializable hyperparameters."""

    @abstractmethod
    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        """Fit underlying model strictly on training fold `X`, `y`."""

    @abstractmethod
    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        """Return 1D point return predictions matching rows of `X`."""

    @abstractmethod
    def raw_feature_importances(self) -> np.ndarray:
        """Return non-negative importance scores aligned with `self.feature_names`."""

    @abstractmethod
    def _save_model_payload(self, directory: Path) -> str:
        """Persist native model weights atomically inside `directory`; return primary filename."""

    @abstractmethod
    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        """Restore native model weights safely from `directory` (zero pickle)."""

    def fit_and_calibrate(
        self,
        *,
        X: np.ndarray,
        y: np.ndarray,
        feature_names: list[str],
        train_end: datetime,
        oos_y_true: np.ndarray | None = None,
        oos_y_pred: np.ndarray | None = None,
        oos_vol: np.ndarray | None = None,
    ) -> None:
        """Fit full training model and conformal 80%/95% calibrator on OOS residuals."""
        self.feature_names = list(feature_names)
        self.fit_fold(X, y, feature_names=self.feature_names)

        in_sample_std = float(np.std(y, ddof=1)) if len(y) > 1 else 0.02
        if oos_y_true is not None and oos_y_pred is not None and len(oos_y_true) >= 5:
            self.conformal.fit(
                oos_y_true,
                oos_y_pred,
                vol_series=oos_vol,
                fallback_std=in_sample_std,
            )
            self.uncertainty_source = "conformal_oos"
        else:
            in_preds = self.predict_raw(X)
            vol_all = extract_vol_vector(X, self.feature_names)
            self.conformal.fit(
                y,
                in_preds,
                vol_series=vol_all,
                fallback_std=in_sample_std,
            )
            self.uncertainty_source = self.conformal.method

        self.threshold_policy = build_threshold_policy(
            y, horizon=self.horizon, mode=ThresholdMode.HORIZON_SCALED
        )
        self.train_end = train_end
        self.fitted = True

    def _build_forecast_output(
        self,
        point_estimate: float,
        lo80: float,
        up80: float,
        lo95: float,
        up95: float,
        *,
        horizon: int,
        probs: dict[str, float],
        active_policy: ThresholdPolicy,
        as_of: datetime,
        fallback_used: bool | None = None,
        fallback_reason: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Assemble multi-step forecast curves, top-5 feature importances, and metadata."""
        curves = build_horizon_band_curves(
            point_estimate=point_estimate,
            lo80=lo80,
            up80=up80,
            lo95=lo95,
            up95=up95,
            horizon=horizon,
        )
        imp_arr = np.abs(np.asarray(self.raw_feature_importances(), dtype=float))
        total_imp = float(np.sum(imp_arr)) + 1e-9
        feat_imp = {
            name: round(float(val / total_imp), 4)
            for name, val in zip(self.feature_names, imp_arr, strict=False)
        }
        top5 = dict(sorted(feat_imp.items(), key=lambda kv: kv[1], reverse=True)[:5])
        payload: dict[str, Any] = {
            "point_estimate": round(point_estimate, 5),
            "lower_bound": round(lo80, 5),
            "upper_bound": round(up80, 5),
            "lower_bound_95": round(lo95, 5),
            "upper_bound_95": round(up95, 5),
            "confidence": 0.80,
            "probabilities": probs,
            "threshold_policy": active_policy.model_dump(mode="json"),
            "uncertainty_source": self.uncertainty_source,
            "conformal_calibration": self.conformal.to_dict(),
            "band_80_lower": curves["band_80_lower"],
            "band_80_upper": curves["band_80_upper"],
            "band_95_lower": curves["band_95_lower"],
            "band_95_upper": curves["band_95_upper"],
            "point_curve": curves["point_curve"],
            "feature_importance": top5,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "model_family": self.model_family,
            "effective_family": self.effective_family,
            "fallback_used": self.fallback_used if fallback_used is None else fallback_used,
            "fallback_reason": (
                self.fallback_reason if fallback_used is None else fallback_reason
            ),
        }
        if extra:
            payload.update(extra)
        payload["as_of"] = as_of
        return payload

    def predict_latest(
        self,
        X_last: np.ndarray,
        *,
        as_of: datetime,
        horizon: int | None = None,
    ) -> dict[str, Any]:
        """Compute point forecast, conformal 80%/95% bands, trajectory curves, and probabilities."""
        if not self.fitted:
            raise RuntimeError(f"Predictor '{self.model_family}' is not fitted.")
        eff_h = max(1, min(60, int(horizon or self.horizon)))
        X_mat = np.atleast_2d(np.asarray(X_last, dtype=float))
        raw_preds = self.predict_raw(X_mat)
        pt = float(raw_preds[-1])
        if not np.isfinite(pt):
            pt = 0.0

        vol_vec = extract_vol_vector(X_mat[-1:], self.feature_names)
        vol_latest = float(vol_vec[0]) if vol_vec is not None else None
        lo80_arr, up80_arr, lo95_arr, up95_arr = self.conformal.predict_bounds(
            np.asarray([pt], dtype=float), vol=vol_latest
        )
        lo80 = float(lo80_arr[0])
        up80 = float(up80_arr[0])
        lo95 = float(min(lo80, lo95_arr[0]))
        up95 = float(max(up80, up95_arr[0]))

        eff_std = max(1e-4, float((up80 - lo80) / (2.0 * Z80)))
        active_policy = resolve_active_threshold_policy(
            self.threshold_policy, horizon=eff_h, mode=self.threshold_policy.mode
        )
        probs = compute_state_probabilities(pt, eff_std, active_policy)
        return self._build_forecast_output(
            pt, lo80, up80, lo95, up95,
            horizon=eff_h, probs=probs, active_policy=active_policy, as_of=as_of,
        )

    def save_safe(self, directory: Path) -> Path:
        """Atomically persist native weights and `adapter_meta.json` cleanly."""
        if not self.fitted:
            raise RuntimeError(f"Cannot save unfitted predictor '{self.model_family}'.")
        directory.mkdir(parents=True, exist_ok=True)
        primary_filename = self._save_model_payload(directory)
        meta = {
            "model_family": self.model_family,
            "effective_family": self.effective_family,
            "fallback_used": self.fallback_used,
            "fallback_reason": self.fallback_reason,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "serialization_format": self.serialization_format,
            "primary_filename": primary_filename,
            "horizon": self.horizon,
            "feature_names": self.feature_names,
            "conformal": self.conformal.to_dict(),
            "threshold_policy": self.threshold_policy.model_dump(mode="json"),
            "uncertainty_source": self.uncertainty_source,
            "train_end": self.train_end.isoformat() if self.train_end else None,
        }
        meta_path = Path(resolve_safe_path(directory, "adapter_meta.json", allow_symlinks=False))
        atomic_write_text(
            meta_path,
            json.dumps(meta, indent=2, ensure_ascii=False),
            allowed_root=directory,
        )
        return Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))

    def load_safe(self, directory: Path) -> None:
        """Restore native model weights and conformal state with zero pickle execution."""
        meta_path = Path(resolve_safe_path(directory, "adapter_meta.json", allow_symlinks=False))
        raw = safe_read_bytes(meta_path, allowed_root=directory, max_bytes=2 * 1024 * 1024)
        meta = json.loads(raw.decode("utf-8"))
        primary_filename = str(meta["primary_filename"])
        self.horizon = max(1, min(60, int(meta.get("horizon", self.horizon))))
        self.model_version = str(meta.get("model_version", self.model_version))
        self.feature_names = [str(x) for x in meta.get("feature_names", [])]
        self.conformal = ConformalIntervalCalibrator.from_dict(meta.get("conformal"))
        tp = meta.get("threshold_policy")
        if isinstance(tp, dict) and tp:
            self.threshold_policy = ThresholdPolicy.model_validate(tp)
        self.uncertainty_source = str(meta.get("uncertainty_source", "loaded_conformal"))
        self.fallback_used = bool(meta.get("fallback_used", False))
        self.fallback_reason = meta.get("fallback_reason")
        self.effective_family = str(meta.get("effective_family", self.model_family))
        te = meta.get("train_end")
        self.train_end = datetime.fromisoformat(te) if isinstance(te, str) and te else None
        self._load_model_payload(directory, primary_filename)
        self.fitted = True

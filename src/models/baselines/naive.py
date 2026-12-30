"""
models/baselines/naive.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Baseline naive statistical model (Random Walk with Drift).
Serves as the mandatory performance benchmark floor for all advanced ML models.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from core.entities import Timeframe
from core.interfaces.predictor import BasePredictor
from core.security import resolve_safe_path
from models.artifact_security import atomic_write_text, compute_config_fingerprint, safe_read_bytes
from models.thresholds import (
    ThresholdMode,
    ThresholdPolicy,
    build_threshold_policy,
    compute_state_probabilities,
)
from models.validation.oof import compute_purged_oof_scale


class NaiveBaselinePredictor(BasePredictor):
    """
    Naive persistence / random walk benchmark.
    Assumes future returns follow the empirical historical mean and purged OOF volatility.
    """

    def __init__(
        self,
        model_version: str = "1.0.0",
        horizon: int = 5,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    ) -> None:
        self._version = model_version
        self._horizon = max(1, min(60, int(horizon)))
        self._threshold_mode = threshold_mode
        self._drift: float = 0.0
        self._std: float = 0.02
        self._train_count: int = 0
        self._train_end: datetime | None = None
        self._fitted: bool = False
        self._uncertainty_source: str = "uncalibrated"
        self._threshold_policy: ThresholdPolicy = build_threshold_policy(
            None, horizon=self._horizon, mode=self._threshold_mode
        )

    @property
    def model_name(self) -> str:
        return "naive_drift_baseline"

    @property
    def model_version(self) -> str:
        return self._version

    @property
    def task_description(self) -> str:
        return "Empirical random walk with drift statistical baseline"

    def get_default_params(self) -> dict[str, Any]:
        return {
            "horizon": self._horizon,
            "threshold_mode": self._threshold_mode.value,
        }

    def config_fingerprint(self) -> str:
        return compute_config_fingerprint(
            {
                "model_name": self.model_name,
                "horizon": self._horizon,
                "threshold_mode": self._threshold_mode.value,
            }
        )

    def set_oof_calibration(
        self,
        residuals: np.ndarray,
        source: str = "purged_walk_forward_oof",
    ) -> None:
        arr = np.asarray(residuals, dtype=float)
        arr = arr[np.isfinite(arr)]
        if len(arr) >= 10:
            self._std = max(0.005, float(np.std(arr, ddof=1)))
            self._uncertainty_source = source

    def fit(
        self,
        features: pl.DataFrame | np.ndarray,
        labels: pl.Series | np.ndarray,
        *,
        train_end: datetime | None = None,
        horizon: int | None = None,
    ) -> None:
        """
        Fit baseline statistics strictly on the training set with purged OOF volatility.
        """
        if horizon is not None:
            self._horizon = max(1, min(60, int(horizon)))

        X_arr = features.to_numpy() if isinstance(features, pl.DataFrame) else np.asarray(features)
        y = labels.to_numpy() if isinstance(labels, pl.Series) else np.asarray(labels, dtype=float)

        if len(y) == 0:
            raise ValueError("Training target labels are empty.")

        self._drift = float(np.mean(y))
        in_sample_std = float(np.std(y, ddof=1)) if len(y) > 1 else 0.02

        def _fit_pred(_X_tr: np.ndarray, y_tr: np.ndarray, X_val: np.ndarray) -> np.ndarray:
            drift = float(np.mean(y_tr))
            return np.full(len(X_val), fill_value=drift, dtype=float)

        oof_std, source, _ = compute_purged_oof_scale(
            _fit_pred,
            X_arr,
            y,
            horizon=self._horizon,
            floor=0.005,
            fallback_std=max(0.01, in_sample_std),
        )
        self._std = max(0.01, oof_std) if source != "purged_oof_residuals" else oof_std
        self._uncertainty_source = source
        self._threshold_policy = build_threshold_policy(
            y, horizon=self._horizon, mode=self._threshold_mode
        )
        self._train_count = len(y)
        self._train_end = train_end
        self._fitted = True

    def predict(
        self,
        features: pl.DataFrame | np.ndarray,
        *,
        as_of: datetime,
        horizon: int,
        timeframe: Timeframe,
    ) -> dict[str, Any]:
        """
        Predict future return and uncertainty bounds.
        """
        # 80% confidence interval: z = 1.2816; 95% confidence interval: z = 1.960
        z80 = 1.2816
        z95 = 1.960
        lower = self._drift - z80 * self._std
        upper = self._drift + z80 * self._std
        lower_95 = self._drift - z95 * self._std
        upper_95 = self._drift + z95 * self._std

        active_policy = (
            self._threshold_policy
            if self._threshold_policy.horizon == horizon
            else build_threshold_policy(
                None,
                horizon=horizon,
                mode=self._threshold_mode,
                base_pct=self._threshold_policy.base_pct,
                base_horizon=self._threshold_policy.base_horizon,
            )
        )
        probs = compute_state_probabilities(self._drift, self._std, active_policy)

        return {
            "point_estimate": round(self._drift, 5),
            "lower_bound": round(lower, 5),
            "upper_bound": round(upper, 5),
            "lower_bound_95": round(lower_95, 5),
            "upper_bound_95": round(upper_95, 5),
            "confidence": 0.80,
            "probabilities": probs,
            "threshold_policy": active_policy.model_dump(mode="json"),
            "uncertainty_source": self._uncertainty_source,
            "feature_importance": {"drift_historical": 1.0},
            "model_name": self.model_name,
            "model_version": self.model_version,
            "as_of": as_of,
        }

    def predict_batch(
        self,
        features: pl.DataFrame | np.ndarray,
        *,
        horizon: int | None = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Vectorized batch predictions matching row-by-row `predict` outputs."""
        _ = horizon
        n = (
            features.height
            if isinstance(features, pl.DataFrame)
            else int(np.asarray(features).reshape(-1, 1).shape[0]
                     if np.asarray(features).ndim == 1
                     else np.asarray(features).shape[0])
        )
        z80 = 1.2816
        z95 = 1.960
        pt = round(self._drift, 5)
        lo80 = round(self._drift - z80 * self._std, 5)
        hi80 = round(self._drift + z80 * self._std, 5)
        lo95 = round(self._drift - z95 * self._std, 5)
        hi95 = round(self._drift + z95 * self._std, 5)
        return (
            np.full(n, pt, dtype=float),
            np.full(n, lo80, dtype=float),
            np.full(n, hi80, dtype=float),
            np.full(n, lo95, dtype=float),
            np.full(n, hi95, dtype=float),
        )

    def evaluate(
        self,
        features: pl.DataFrame | np.ndarray,
        labels: pl.Series | np.ndarray,
        *,
        eval_start: datetime | None = None,
        horizon: int | None = None,
        **kwargs: Any,
    ) -> dict[str, float]:
        """
        Compute out-of-sample metrics on validation set using non-overlapping horizon stride.
        """
        y_true = (
            labels.to_numpy()
            if isinstance(labels, pl.Series)
            else np.asarray(labels, dtype=float)
        )

        if len(y_true) == 0:
            return {"mae": 0.0, "rmse": 0.0, "win_rate": 0.50, "sharpe": 0.0}

        y_pred = np.full_like(y_true, fill_value=self._drift, dtype=float)
        mae = float(np.mean(np.abs(y_true - y_pred)))
        rmse = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))

        # Directional win rate: sign(predicted drift) == sign(actual return)
        pred_sign = np.sign(self._drift) if abs(self._drift) > 1e-4 else 1.0
        actual_sign = np.sign(y_true)
        correct = np.sum(pred_sign == actual_sign)
        win_rate = float(correct / len(y_true))

        # Sharpe ratio annualized using true horizon stride (non-overlapping samples)
        eval_horizon = max(1, int(horizon if horizon is not None else self._horizon))
        non_overlap = y_true[::eval_horizon]
        if len(non_overlap) < 2:
            non_overlap = y_true
        mean_ret = float(np.mean(non_overlap))
        std_ret = float(np.std(non_overlap, ddof=1)) + 1e-6
        sharpe = float((mean_ret / std_ret) * np.sqrt(252.0 / float(eval_horizon)))

        return {
            "mae": round(mae, 5),
            "rmse": round(rmse, 5),
            "win_rate": round(win_rate, 4),
            "sharpe": round(sharpe, 4),
        }

    def save(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"{self.model_name}_{self.model_version}.json"
        path = resolve_safe_path(directory, filename, allow_symlinks=False)
        data = {
            "serialization_format": "json_params_v1",
            "model_name": self.model_name,
            "model_version": self.model_version,
            "horizon": self._horizon,
            "threshold_mode": self._threshold_mode.value,
            "threshold_policy": self._threshold_policy.model_dump(mode="json"),
            "uncertainty_source": self._uncertainty_source,
            "drift": self._drift,
            "std": self._std,
            "residual_std": self._std,
            "train_count": self._train_count,
            "fitted": self._fitted,
            "train_end": self._train_end.isoformat() if self._train_end else None,
        }
        return atomic_write_text(path, json.dumps(data, indent=2), allowed_root=directory)

    def load(self, directory: Path) -> None:
        filename = f"{self.model_name}_{self.model_version}.json"
        path = resolve_safe_path(directory, filename, allow_symlinks=False)
        if not path.exists():
            raise FileNotFoundError(f"Model file {filename} not found.")
        raw = safe_read_bytes(path, allowed_root=directory)
        data = json.loads(raw.decode("utf-8"))
        if data.get("model_name") != self.model_name:
            raise ValueError("Serialized model_name mismatch.")
        self._drift = float(data["drift"])
        self._std = max(1e-4, float(data["std"]))
        self._horizon = max(1, min(60, int(data.get("horizon", 5))))
        self._train_count = int(data["train_count"])
        self._fitted = bool(data.get("fitted", True))
        self._uncertainty_source = str(data.get("uncertainty_source", "loaded_artifact"))
        if "threshold_mode" in data:
            self._threshold_mode = ThresholdMode(data["threshold_mode"])
        if "threshold_policy" in data and isinstance(data["threshold_policy"], dict):
            self._threshold_policy = ThresholdPolicy.model_validate(data["threshold_policy"])
        self._train_end = (
            datetime.fromisoformat(data["train_end"]) if data.get("train_end") else None
        )

    def release(self) -> None:
        pass

"""
models/baselines/template_predictor.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Minimal reference custom predictor (`TemplateMomentumPredictor`) demonstrating
how to extend Market Insight Engine (`beta0.3.0`) via `BasePredictor` and the
`mie.predictors` entry-point contract without touching core registry internals.

Security & Engineering Rules Demonstrated:
1. Pure JSON parameter persistence (`json_params_v1`) via `atomic_write_text` +
   `resolve_safe_path` + `safe_read_bytes` (zero `pickle`/`joblib`/`eval`).
2. Strictly leakage-free training-set standardization (`_scaler_mean`/`_scaler_scale`
   fitted inside `fit()` and purged OOF fold loop only).
3. Horizon-aware threshold policy & uncertainty interval calibration compatible
   with `ModelRegistry`, `ModelEvaluationService`, and FastAPI endpoints.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
import polars as pl

from core.entities import Timeframe
from core.interfaces.predictor import BasePredictor
from core.security import resolve_safe_path
from models.artifact_security import (
    atomic_write_text,
    compute_config_fingerprint,
    safe_read_bytes,
)
from models.thresholds import (
    ThresholdMode,
    ThresholdPolicy,
    build_threshold_policy,
    compute_state_probabilities,
)
from models.validation.oof import compute_purged_oof_scale


def _fit_momentum_weights(
    X: np.ndarray,
    y: np.ndarray,
    damping: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Fit Z-score parameters and damped linear weights purely in NumPy."""
    mean = np.mean(X, axis=0)
    scale = np.std(X, axis=0, ddof=0)
    scale = np.where(scale < 1e-8, 1.0, scale)
    X_scaled = (X - mean) / scale

    n_features = X_scaled.shape[1]
    y_mean = float(np.mean(y))
    y_centered = y - y_mean
    gram = X_scaled.T @ X_scaled + float(damping) * np.eye(n_features, dtype=float)
    rhs = X_scaled.T @ y_centered
    weights = np.linalg.solve(gram, rhs)
    return mean, scale, weights, y_mean


class TemplateMomentumPredictor(BasePredictor):
    """Minimal extensible momentum predictor suitable for plugins and templates."""

    def __init__(
        self,
        model_version: str = "0.1.0",
        damping: float = 2.5,
        horizon: int = 5,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    ) -> None:
        self._version = model_version
        self._damping = max(1e-3, float(damping))
        self._horizon = max(1, min(60, int(horizon)))
        self._threshold_mode = threshold_mode
        self._train_end: datetime | None = None
        self._feature_names: list[str] = []
        self._scaler_mean: list[float] = []
        self._scaler_scale: list[float] = []
        self._weights: list[float] = []
        self._intercept: float = 0.0
        self._residual_std: float = 0.02
        self._uncertainty_source: str = "uncalibrated"
        self._threshold_policy: ThresholdPolicy = build_threshold_policy(
            None,
            horizon=self._horizon,
            mode=self._threshold_mode,
        )
        self._fitted = False

    @property
    def model_name(self) -> str:
        return "template_momentum_example"

    @property
    def model_version(self) -> str:
        return self._version

    @property
    def task_description(self) -> str:
        return (
            "Minimal damped momentum plugin template predicting horizon returns "
            "and calibrated state probabilities."
        )

    @property
    def serialization_format(self) -> str:
        return "json_params_v1"

    @property
    def preferred_device(self) -> Literal["auto", "cpu", "gpu"]:
        return "cpu"

    def get_default_params(self) -> dict[str, Any]:
        return {
            "damping": self._damping,
            "horizon": self._horizon,
            "threshold_mode": self._threshold_mode.value,
        }

    def set_feature_names(self, feature_names: list[str]) -> None:
        self._feature_names = list(feature_names)

    def config_fingerprint(self) -> str:
        return compute_config_fingerprint(
            {
                "model_name": self.model_name,
                "damping": float(self._damping),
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
            self._residual_std = max(1e-4, float(np.std(arr, ddof=1)))
            self._uncertainty_source = source

    @staticmethod
    def _to_matrix(features: pl.DataFrame | np.ndarray) -> np.ndarray:
        if isinstance(features, pl.DataFrame):
            return features.to_numpy()
        arr = np.asarray(features, dtype=float)
        return arr.reshape(1, -1) if arr.ndim == 1 else arr

    def _predict_array(self, X: np.ndarray) -> np.ndarray:
        mean = np.asarray(self._scaler_mean, dtype=float)
        scale = np.asarray(self._scaler_scale, dtype=float)
        weights = np.asarray(self._weights, dtype=float)
        X_scaled = (X - mean) / scale
        return np.asarray(X_scaled @ weights + self._intercept, dtype=float)

    def fit(
        self,
        features: pl.DataFrame | np.ndarray,
        labels: pl.Series | np.ndarray,
        *,
        train_end: datetime | None = None,
        horizon: int | None = None,
        progress_callback: Callable[[float], None] | None = None,
    ) -> None:
        if horizon is not None:
            self._horizon = max(1, min(60, int(horizon)))

        if isinstance(features, pl.DataFrame):
            self._feature_names = list(features.columns)
            X = features.to_numpy()
        else:
            X = np.asarray(features, dtype=float)
            self._feature_names = [f"f_{i}" for i in range(X.shape[1])]

        y = labels.to_numpy() if isinstance(labels, pl.Series) else np.asarray(labels, dtype=float)
        if len(y) == 0:
            raise ValueError("Training targets are empty.")

        if progress_callback is not None:
            progress_callback(0.25)

        mean, scale, weights, intercept = _fit_momentum_weights(X, y, self._damping)
        self._scaler_mean = mean.tolist()
        self._scaler_scale = scale.tolist()
        self._weights = weights.tolist()
        self._intercept = intercept

        in_sample = self._predict_array(X)
        in_sample_std = float(np.std(y - in_sample, ddof=1)) * 1.25 if len(y) > 1 else 0.02

        if progress_callback is not None:
            progress_callback(0.65)

        damping = self._damping

        def _fold_fit_pred(X_tr: np.ndarray, y_tr: np.ndarray, X_val: np.ndarray) -> np.ndarray:
            f_mean, f_scale, f_w, f_b = _fit_momentum_weights(X_tr, y_tr, damping)
            return np.asarray(((X_val - f_mean) / f_scale) @ f_w + f_b, dtype=float)

        oof_std, source, _ = compute_purged_oof_scale(
            _fold_fit_pred,
            X,
            y,
            horizon=self._horizon,
            floor=0.01,
            fallback_std=max(0.01, in_sample_std),
        )
        self._residual_std = oof_std
        self._uncertainty_source = source
        self._threshold_policy = build_threshold_policy(
            y, horizon=self._horizon, mode=self._threshold_mode
        )
        self._train_end = train_end
        self._fitted = True

        if progress_callback is not None:
            progress_callback(1.0)

    def predict(
        self,
        features: pl.DataFrame | np.ndarray,
        *,
        as_of: datetime,
        horizon: int,
        timeframe: Timeframe,
    ) -> dict[str, Any]:
        if not self._fitted:
            raise RuntimeError("Model has not been fitted yet.")
        _ = timeframe  # Template uses stationary pre-extracted timeframe features

        X = self._to_matrix(features)
        y_pred = float(self._predict_array(X)[-1])

        z80 = 1.2816
        z95 = 1.960
        lower = y_pred - z80 * self._residual_std
        upper = y_pred + z80 * self._residual_std
        lower_95 = y_pred - z95 * self._residual_std
        upper_95 = y_pred + z95 * self._residual_std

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
        probs = compute_state_probabilities(y_pred, self._residual_std, active_policy)

        weights = np.asarray(self._weights, dtype=float)
        total_w = float(np.sum(np.abs(weights))) + 1e-9
        feat_imp = {
            name: round(float(np.abs(w) / total_w), 4)
            for name, w in zip(self._feature_names, weights, strict=False)
        }

        return {
            "point_estimate": round(y_pred, 5),
            "lower_bound": round(lower, 5),
            "upper_bound": round(upper, 5),
            "lower_bound_95": round(lower_95, 5),
            "upper_bound_95": round(upper_95, 5),
            "confidence": 0.80,
            "probabilities": probs,
            "threshold_policy": active_policy.model_dump(mode="json"),
            "uncertainty_source": self._uncertainty_source,
            "feature_importance": feat_imp,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "as_of": as_of,
        }

    def evaluate(
        self,
        features: pl.DataFrame | np.ndarray,
        labels: pl.Series | np.ndarray,
        *,
        eval_start: datetime | None = None,
        horizon: int | None = None,
        **kwargs: Any,
    ) -> dict[str, float]:
        if not self._fitted:
            raise RuntimeError("Model has not been fitted yet.")
        _ = (eval_start, kwargs)

        X = self._to_matrix(features)
        y_true = (
            labels.to_numpy() if isinstance(labels, pl.Series) else np.asarray(labels, dtype=float)
        )
        if len(y_true) == 0:
            return {"mae": 0.0, "rmse": 0.0, "win_rate": 0.50, "sharpe": 0.0}

        y_pred = self._predict_array(X)
        mae = float(np.mean(np.abs(y_true - y_pred)))
        rmse = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))

        pred_sign = np.sign(y_pred)
        win_rate = float(np.sum(pred_sign == np.sign(y_true)) / len(y_true))

        eval_horizon = max(1, int(horizon if horizon is not None else self._horizon))
        strategy_returns = pred_sign * y_true
        non_overlap = strategy_returns[::eval_horizon]
        if len(non_overlap) < 2:
            non_overlap = strategy_returns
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
            "serialization_format": self.serialization_format,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "damping": self._damping,
            "horizon": self._horizon,
            "weights": self._weights,
            "intercept": self._intercept,
            "scaler_mean": self._scaler_mean,
            "scaler_scale": self._scaler_scale,
            "residual_std": self._residual_std,
            "uncertainty_source": self._uncertainty_source,
            "threshold_mode": self._threshold_mode.value,
            "threshold_policy": self._threshold_policy.model_dump(mode="json"),
            "feature_names": self._feature_names,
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
        self._damping = max(1e-3, float(data["damping"]))
        self._horizon = max(1, min(60, int(data.get("horizon", 5))))
        self._weights = [float(v) for v in data["weights"]]
        self._intercept = float(data["intercept"])
        self._scaler_mean = [float(v) for v in data["scaler_mean"]]
        self._scaler_scale = [float(v) for v in data["scaler_scale"]]
        self._residual_std = max(1e-4, float(data["residual_std"]))
        self._uncertainty_source = str(data.get("uncertainty_source", "loaded_artifact"))
        self._feature_names = [str(f) for f in data["feature_names"]]
        if "threshold_mode" in data:
            self._threshold_mode = ThresholdMode(data["threshold_mode"])
        if "threshold_policy" in data and isinstance(data["threshold_policy"], dict):
            self._threshold_policy = ThresholdPolicy.model_validate(data["threshold_policy"])
        self._train_end = (
            datetime.fromisoformat(data["train_end"]) if data.get("train_end") else None
        )
        self._fitted = bool(data["fitted"])

    def release(self) -> None:
        pass

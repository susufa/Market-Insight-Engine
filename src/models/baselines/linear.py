"""
models/baselines/linear.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
LEGACY COMPATIBILITY ADAPTER (v0.6.5 artifact deserialization & registry baseline).

Retained exclusively so pre-`predictors/` Ridge artifacts saved under
`ridge_linear_baseline` remain loadable and comparable in `ModelRegistry` /
`models/artifact_cache.py`. New multi-family predictor development should use
`models/predictors/linear_stat_predictors.py` (`RidgePredictor`).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sklearn.linear_model import Ridge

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


def _fit_standard_params(X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute column mean and safe standard deviation strictly on training features."""
    mean = np.mean(X, axis=0)
    scale = np.std(X, axis=0, ddof=0)
    scale = np.where(scale < 1e-8, 1.0, scale)
    return mean, scale


class MovingAverageLinearPredictor(BasePredictor):
    """
    Multivariate regularized linear regression (Ridge) predictor with
    fit-only feature scaling and purged OOF uncertainty calibration.
    """

    def __init__(
        self,
        model_version: str = "1.0.0",
        alpha: float = 1.0,
        horizon: int = 5,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    ) -> None:
        self._version = model_version
        self._alpha = alpha
        self._horizon = max(1, min(60, int(horizon)))
        self._threshold_mode = threshold_mode
        self._model = Ridge(alpha=alpha)
        self._train_end: datetime | None = None
        self._feature_names: list[str] = []
        self._scaler_mean: list[float] = []
        self._scaler_scale: list[float] = []
        self._residual_std: float = 0.02
        self._fitted: bool = False
        self._uncertainty_source: str = "uncalibrated"
        self._threshold_policy: ThresholdPolicy = build_threshold_policy(
            None, horizon=self._horizon, mode=self._threshold_mode
        )

    @property
    def model_name(self) -> str:
        return "ridge_linear_baseline"

    @property
    def model_version(self) -> str:
        return self._version

    @property
    def task_description(self) -> str:
        return "Multivariate regularized linear baseline with analytical confidence bands"

    def get_default_params(self) -> dict[str, Any]:
        return {
            "alpha": self._alpha,
            "horizon": self._horizon,
            "threshold_mode": self._threshold_mode.value,
        }

    def set_feature_names(self, feature_names: list[str]) -> None:
        self._feature_names = list(feature_names)

    def config_fingerprint(self) -> str:
        return compute_config_fingerprint(
            {
                "model_name": self.model_name,
                "alpha": float(self._alpha),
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

    def _transform_X(self, X: np.ndarray) -> np.ndarray:
        if (
            self._scaler_mean
            and self._scaler_scale
            and len(self._scaler_mean) == X.shape[1]
            and len(self._scaler_scale) == X.shape[1]
        ):
            mean = np.asarray(self._scaler_mean, dtype=float)
            scale = np.asarray(self._scaler_scale, dtype=float)
            scaled: np.ndarray = np.asarray((X - mean) / scale, dtype=float)
            return scaled
        return X

    def fit(
        self,
        features: pl.DataFrame | np.ndarray,
        labels: pl.Series | np.ndarray,
        *,
        train_end: datetime | None = None,
        horizon: int | None = None,
    ) -> None:
        if horizon is not None:
            self._horizon = max(1, min(60, int(horizon)))

        if isinstance(features, pl.DataFrame):
            self._feature_names = features.columns
            X = features.to_numpy()
        else:
            X = np.asarray(features, dtype=float)
            self._feature_names = [f"f_{i}" for i in range(X.shape[1])]

        y = labels.to_numpy() if isinstance(labels, pl.Series) else np.asarray(labels, dtype=float)

        if len(y) == 0:
            raise ValueError("Training targets are empty.")

        mean, scale = _fit_standard_params(X)
        self._scaler_mean = mean.tolist()
        self._scaler_scale = scale.tolist()
        X_scaled = (X - mean) / scale

        self._model = Ridge(alpha=self._alpha)
        self._model.fit(X_scaled, y)
        in_sample_preds = self._model.predict(X_scaled)
        in_sample_std = (
            float(np.std(y - in_sample_preds, ddof=1)) * 1.25 if len(y) > 1 else 0.02
        )

        alpha_val = self._alpha

        def _fold_fit_pred(X_tr: np.ndarray, y_tr: np.ndarray, X_val: np.ndarray) -> np.ndarray:
            f_mean, f_scale = _fit_standard_params(X_tr)
            f_model = Ridge(alpha=alpha_val)
            f_model.fit((X_tr - f_mean) / f_scale, y_tr)
            return np.asarray(f_model.predict((X_val - f_mean) / f_scale), dtype=float)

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

        X = (
            features.to_numpy()
            if isinstance(features, pl.DataFrame)
            else np.asarray(features, dtype=float)
        )

        if X.ndim == 1:
            X = X.reshape(1, -1)

        X_scaled = self._transform_X(X)
        y_pred = float(self._model.predict(X_scaled)[-1])

        z80 = 1.2816  # 80% confidence
        z95 = 1.960   # 95% confidence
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

        # Normalized feature weights
        coefs = self._model.coef_
        total_weight = float(np.sum(np.abs(coefs))) + 1e-9
        feat_imp: dict[str, float] = {}
        for name, c in zip(self._feature_names, coefs, strict=False):
            feat_imp[name] = round(float(np.abs(c) / total_weight), 4)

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

    def predict_batch(
        self,
        features: pl.DataFrame | np.ndarray,
        *,
        horizon: int | None = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Vectorized batch predictions parity-matched to row-by-row `predict`."""
        _ = horizon
        if not self._fitted:
            raise RuntimeError("Model has not been fitted yet.")
        X = (
            features.to_numpy()
            if isinstance(features, pl.DataFrame)
            else np.asarray(features, dtype=float)
        )
        if X.ndim == 1:
            X = X.reshape(1, -1)
        X_scaled = self._transform_X(X)
        y_raw = np.asarray(self._model.predict(X_scaled), dtype=float)
        z80 = 1.2816
        z95 = 1.960
        lo80 = np.round(y_raw - z80 * self._residual_std, 5)
        hi80 = np.round(y_raw + z80 * self._residual_std, 5)
        lo95 = np.round(y_raw - z95 * self._residual_std, 5)
        hi95 = np.round(y_raw + z95 * self._residual_std, 5)
        y_preds = np.round(y_raw, 5)
        return y_preds, lo80, hi80, lo95, hi95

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

        X = (
            features.to_numpy()
            if isinstance(features, pl.DataFrame)
            else np.asarray(features, dtype=float)
        )
        y_true = (
            labels.to_numpy()
            if isinstance(labels, pl.Series)
            else np.asarray(labels, dtype=float)
        )

        if len(y_true) == 0:
            return {"mae": 0.0, "rmse": 0.0, "win_rate": 0.50, "sharpe": 0.0}

        y_pred = self._model.predict(self._transform_X(X))
        mae = float(np.mean(np.abs(y_true - y_pred)))
        rmse = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))

        # Directional win rate
        pred_sign = np.sign(y_pred)
        actual_sign = np.sign(y_true)
        correct = np.sum(pred_sign == actual_sign)
        win_rate = float(correct / len(y_true))

        # Strategy return sampled at non-overlapping horizon stride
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
            "serialization_format": "json_params_v1",
            "model_name": self.model_name,
            "model_version": self.model_version,
            "horizon": self._horizon,
            "alpha": self._alpha,
            "coef": self._model.coef_.tolist() if hasattr(self._model, "coef_") else [],
            "intercept": (
                float(self._model.intercept_) if hasattr(self._model, "intercept_") else 0.0
            ),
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
        self._alpha = float(data["alpha"])
        self._horizon = max(1, min(60, int(data.get("horizon", 5))))
        self._residual_std = max(1e-4, float(data["residual_std"]))
        self._feature_names = [str(f) for f in data["feature_names"]]
        self._scaler_mean = [float(v) for v in data.get("scaler_mean", [])]
        self._scaler_scale = [float(v) for v in data.get("scaler_scale", [])]
        self._fitted = bool(data["fitted"])
        self._uncertainty_source = str(data.get("uncertainty_source", "loaded_artifact"))
        if "threshold_mode" in data:
            self._threshold_mode = ThresholdMode(data["threshold_mode"])
        if "threshold_policy" in data and isinstance(data["threshold_policy"], dict):
            self._threshold_policy = ThresholdPolicy.model_validate(data["threshold_policy"])
        self._train_end = (
            datetime.fromisoformat(data["train_end"]) if data.get("train_end") else None
        )

        self._model = Ridge(alpha=self._alpha)
        self._model.coef_ = np.asarray(data["coef"], dtype=float)
        self._model.intercept_ = float(data["intercept"])

    def release(self) -> None:
        pass

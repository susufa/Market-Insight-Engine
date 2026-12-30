"""
models/ml/lgbm_predictor.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
LEGACY COMPATIBILITY ADAPTER (v0.6.5 artifact deserialization & registry baseline).

Retained exclusively so pre-`predictors/` LightGBM artifacts saved under
`lightgbm_quant_model` remain loadable and comparable in `ModelRegistry` /
`models/artifact_cache.py`. New multi-family predictor development should use
`models/predictors/tree_predictors.py` (`LightGBMAdapter`).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import polars as pl

from core.entities import Timeframe
from core.exceptions import ModelIntegrityError
from core.interfaces.predictor import BasePredictor
from core.security import resolve_safe_path
from models.artifact_security import (
    atomic_write_text,
    compute_config_fingerprint,
    safe_read_bytes,
    validate_lgbm_params,
)
from models.thresholds import (
    ThresholdMode,
    ThresholdPolicy,
    build_threshold_policy,
    compute_state_probabilities,
)
from models.validation.oof import compute_purged_oof_scale

logger = logging.getLogger(__name__)


class LightGBMPredictor(BasePredictor):
    """
    LightGBM Gradient Boosted Decision Tree model for financial time series.
    """

    def __init__(
        self,
        model_version: str = "1.0.0",
        n_estimators: int = 100,
        learning_rate: float = 0.03,
        max_depth: int = 4,
        num_leaves: int = 15,
        subsample: float = 0.8,
        colsample_bytree: float = 0.8,
        random_state: int = 42,
        horizon: int = 5,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    ) -> None:
        self._version = model_version
        self._horizon = max(1, min(60, int(horizon)))
        self._threshold_mode = threshold_mode
        self._params: dict[str, Any] = validate_lgbm_params(
            {
                "n_estimators": n_estimators,
                "learning_rate": learning_rate,
                "max_depth": max_depth,
                "num_leaves": num_leaves,
                "subsample": subsample,
                "colsample_bytree": colsample_bytree,
                "random_state": random_state,
                "verbose": -1,
                "n_jobs": 2,
            }
        )
        self._model = lgb.LGBMRegressor(**self._params)
        self._booster: lgb.Booster | None = None
        self._train_end: datetime | None = None
        self._feature_names: list[str] = []
        self._residual_std: float = 0.02
        self._fitted: bool = False
        self._uncertainty_source: str = "uncalibrated"
        self._threshold_policy: ThresholdPolicy = build_threshold_policy(
            None, horizon=self._horizon, mode=self._threshold_mode
        )

    @property
    def model_name(self) -> str:
        return "lightgbm_quant_model"

    @property
    def model_version(self) -> str:
        return self._version

    @property
    def task_description(self) -> str:
        return "Gradient Boosted Decision Trees for multi-day return and trend probability"

    @property
    def serialization_format(self) -> str:
        return "lgbm_text_v1"

    def get_default_params(self) -> dict[str, Any]:
        return dict(self._params)

    def set_feature_names(self, feature_names: list[str]) -> None:
        self._feature_names = list(feature_names)

    def config_fingerprint(self) -> str:
        return compute_config_fingerprint(
            {
                "model_name": self.model_name,
                "params": self._params,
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

        self._model = lgb.LGBMRegressor(**self._params)
        self._model.fit(X, y)
        self._booster = self._model.booster_
        preds = np.asarray(self._model.predict(X), dtype=float)
        in_sample_std = float(np.std(y - preds, ddof=1)) * 1.25 if len(y) > 1 else 0.015

        params_copy = dict(self._params)

        def _fold_fit_pred(X_tr: np.ndarray, y_tr: np.ndarray, X_val: np.ndarray) -> np.ndarray:
            fold_model = lgb.LGBMRegressor(**params_copy)
            fold_model.fit(X_tr, y_tr)
            return np.asarray(fold_model.predict(X_val), dtype=float)

        # Purged OOF CV strictly enforces gap >= horizon between fold train and validation
        oof_std, source, _ = compute_purged_oof_scale(
            _fold_fit_pred,
            X,
            y,
            horizon=self._horizon,
            floor=1e-4,
            fallback_std=max(0.015, in_sample_std),
        )
        self._residual_std = max(oof_std, 0.015) if oof_std < 1e-4 else oof_std
        self._uncertainty_source = source
        self._threshold_policy = build_threshold_policy(
            y, horizon=self._horizon, mode=self._threshold_mode
        )
        self._train_end = train_end
        self._fitted = True

    def _feature_importances_array(self) -> np.ndarray:
        if self._booster is not None:
            try:
                imp = np.asarray(
                    self._booster.feature_importance(importance_type="split"), dtype=float
                )
                if len(imp) > 0:
                    return imp
            except (AttributeError, TypeError, ValueError) as exc:
                logger.debug("LightGBM booster importance fallback: %s", exc)
        if hasattr(self._model, "_Booster") and self._model._Booster is not None:
            return np.asarray(self._model.feature_importances_, dtype=float)
        return np.ones(max(1, len(self._feature_names)), dtype=float)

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

        y_preds = (
            self._booster.predict(X)
            if self._booster is not None
            else self._model.predict(X)
        )
        y_pred = float(y_preds[-1])

        # 80% confidence interval: z = 1.2816; 95% confidence interval: z = 1.960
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

        # Normalized feature importance from active booster (works cleanly after artifact load)
        importances = self._feature_importances_array()
        total_imp = float(np.sum(importances)) + 1e-9
        feat_imp: dict[str, float] = {}
        for name, imp in zip(self._feature_names, importances, strict=False):
            feat_imp[name] = round(float(imp / total_imp), 4)

        sorted_imp = dict(sorted(feat_imp.items(), key=lambda kv: kv[1], reverse=True)[:5])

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
            "feature_importance": sorted_imp,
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
        raw = (
            self._booster.predict(X)
            if self._booster is not None
            else self._model.predict(X)
        )
        y_raw = np.asarray(raw, dtype=float)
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
        long_only: bool = True,
        friction_bps: float = 25.0,
        horizon: int | None = None,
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
            return {"mae": 0.0, "rmse": 0.0, "win_rate": 0.50, "sharpe": 0.0, "max_drawdown": 0.0}

        if self._booster is not None:
            y_arr = np.asarray(self._booster.predict(X), dtype=float)
        else:
            y_arr = np.asarray(self._model.predict(X), dtype=float)
        mae = float(np.mean(np.abs(y_true - y_arr)))
        rmse = float(np.sqrt(np.mean((y_true - y_arr) ** 2)))

        # Directional win rate (accuracy)
        pred_sign = np.sign(y_arr)
        actual_sign = np.sign(y_true)
        correct = np.sum(pred_sign == actual_sign)
        win_rate = float(correct / len(y_true))

        # Realistic execution: A-share long-only constraint and 25 bps transaction friction
        positions = np.where(y_arr > 0.0, 1.0, 0.0) if long_only else pred_sign

        # Deduct transaction friction on position changes
        turnover = np.abs(np.diff(positions, prepend=0.0))
        friction_cost = turnover * (friction_bps / 10000.0)
        net_ret = positions * y_true - friction_cost

        # Sample at non-overlapping stride = horizon to avoid compounding correlation
        eval_horizon = max(1, int(horizon if horizon is not None else self._horizon))
        stride = max(1, eval_horizon)
        non_overlap_ret = net_ret[::stride]
        if len(non_overlap_ret) < 2:
            non_overlap_ret = net_ret

        mean_ret = float(np.mean(non_overlap_ret))
        std_ret = float(np.std(non_overlap_ret, ddof=1)) + 1e-6
        periods_per_year = 252.0 / float(stride)
        sharpe = float((mean_ret / std_ret) * np.sqrt(periods_per_year))

        # Max drawdown calculation on equity curve
        cum_ret = np.cumprod(1.0 + np.clip(non_overlap_ret, -0.99, 10.0))
        running_max = np.maximum.accumulate(cum_ret)
        drawdowns = (running_max - cum_ret) / np.maximum(running_max, 1e-6)
        max_dd = float(np.max(drawdowns)) if len(drawdowns) > 0 else 0.0

        return {
            "mae": round(mae, 5),
            "rmse": round(rmse, 5),
            "win_rate": round(win_rate, 4),
            "sharpe": round(sharpe, 4),
            "max_drawdown": round(max_dd, 4),
        }

    def save(self, directory: Path) -> Path:
        if not self._fitted or self._booster is None:
            raise RuntimeError("Cannot save an unfitted LightGBM model.")
        directory.mkdir(parents=True, exist_ok=True)
        model_filename = f"{self.model_name}_{self.model_version}.txt"
        meta_filename = f"{self.model_name}_{self.model_version}_meta.json"
        model_path = resolve_safe_path(directory, model_filename, allow_symlinks=False)
        meta_path = resolve_safe_path(directory, meta_filename, allow_symlinks=False)

        # Native LightGBM text serialization written atomically (zero pickle)
        model_str = self._booster.model_to_string()
        atomic_write_text(model_path, model_str, allowed_root=directory)

        meta = {
            "serialization_format": "lgbm_text_v1",
            "model_name": self.model_name,
            "model_version": self.model_version,
            "horizon": self._horizon,
            "params": self._params,
            "residual_std": self._residual_std,
            "uncertainty_source": self._uncertainty_source,
            "threshold_mode": self._threshold_mode.value,
            "threshold_policy": self._threshold_policy.model_dump(mode="json"),
            "feature_names": self._feature_names,
            "fitted": self._fitted,
            "train_end": self._train_end.isoformat() if self._train_end else None,
        }
        atomic_write_text(meta_path, json.dumps(meta, indent=2), allowed_root=directory)

        return model_path

    def load(self, directory: Path) -> None:
        model_filename = f"{self.model_name}_{self.model_version}.txt"
        meta_filename = f"{self.model_name}_{self.model_version}_meta.json"
        model_path = resolve_safe_path(directory, model_filename, allow_symlinks=False)
        meta_path = resolve_safe_path(directory, meta_filename, allow_symlinks=False)

        if not model_path.exists() or not meta_path.exists():
            raise FileNotFoundError(f"Model artifacts not found in {directory}.")

        meta_bytes = safe_read_bytes(meta_path, allowed_root=directory, max_bytes=1024 * 1024)
        meta = json.loads(meta_bytes.decode("utf-8"))
        if meta.get("model_name") != self.model_name:
            raise ModelIntegrityError("Serialized LightGBM model_name mismatch.")
        if meta.get("serialization_format", "lgbm_text_v1") != "lgbm_text_v1":
            raise ModelIntegrityError("Unsupported LightGBM serialization_format.")

        validated_params = validate_lgbm_params(meta["params"])
        model_bytes = safe_read_bytes(model_path, allowed_root=directory)
        booster = lgb.Booster(model_str=model_bytes.decode("utf-8"))

        feature_names = [str(f) for f in meta["feature_names"]]
        if feature_names and booster.num_feature() != len(feature_names):
            raise ModelIntegrityError(
                f"Loaded LightGBM booster feature count ({booster.num_feature()}) does not "
                f"match metadata feature_names ({len(feature_names)})."
            )

        self._params = validated_params
        self._horizon = max(1, min(60, int(meta.get("horizon", 5))))
        self._residual_std = max(1e-4, float(meta["residual_std"]))
        self._feature_names = feature_names
        self._fitted = bool(meta["fitted"])
        self._uncertainty_source = str(meta.get("uncertainty_source", "loaded_artifact"))
        if "threshold_mode" in meta:
            self._threshold_mode = ThresholdMode(meta["threshold_mode"])
        if "threshold_policy" in meta and isinstance(meta["threshold_policy"], dict):
            self._threshold_policy = ThresholdPolicy.model_validate(meta["threshold_policy"])
        self._train_end = (
            datetime.fromisoformat(meta["train_end"]) if meta.get("train_end") else None
        )

        self._booster = booster
        self._model = lgb.LGBMRegressor(**self._params)
        self._model._Booster = booster
        self._model.fitted_ = True
        self._model.n_features_in_ = len(self._feature_names)

    def release(self) -> None:
        pass

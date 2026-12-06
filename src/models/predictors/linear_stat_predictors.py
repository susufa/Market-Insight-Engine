"""
src/models/predictors/linear_stat_predictors.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regularized linear and classical statistical time-series benchmarks (`ridge`,
`elasticnet_vol`, `ets_arima`) with fold-only causal scaling & pure JSON persistence.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import minimize_scalar
from sklearn.linear_model import ElasticNet, Ridge

from core.security import resolve_safe_path
from core.version import APP_VERSION
from models.artifact_security import atomic_write_text, safe_read_bytes
from models.feature_pipeline import CausalScalerState
from models.predictors.base import QuantPredictorAdapter, extract_vol_vector


def _step_vol_scale(X: np.ndarray, feature_names: list[str], horizon: int) -> np.ndarray:
    """Convert annualized `realized_vol_20` strictly <= T into bounded horizon scale."""
    vol_ann = extract_vol_vector(X, feature_names)
    n = X.shape[0]
    if vol_ann is None:
        return np.full(n, 0.02 * math.sqrt(max(1, horizon) / 5.0), dtype=float)
    step_scale = vol_ann * math.sqrt(max(1, horizon) / 252.0)
    return np.asarray(
        np.where(np.isfinite(step_scale), np.clip(step_scale, 0.005, 0.35), 0.025),
        dtype=float,
    )


class RidgeLinearQuantPredictor(QuantPredictorAdapter):
    """Regularized L2 Ridge linear regression with fold-isolated causal scaler."""

    model_family = "ridge"
    model_name = "ridge_linear_baseline"
    serialization_format = "json_params_v1"

    def __init__(
        self,
        *,
        horizon: int = 5,
        model_version: str = APP_VERSION,
        alpha: float = 2.0,
    ) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._alpha = float(alpha)
        self._scaler = CausalScalerState(feature_names=[])
        self._coef = np.empty((0,), dtype=float)
        self._intercept = 0.0

    def get_params(self) -> dict[str, Any]:
        return {"alpha": self._alpha}

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        self._scaler = CausalScalerState(feature_names=self.feature_names).fit(X)
        Xs = self._scaler.transform(X)
        reg = Ridge(alpha=self._alpha)
        reg.fit(Xs, y)
        self._coef = np.asarray(reg.coef_, dtype=float)
        self._intercept = float(reg.intercept_)

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        Xs = self._scaler.transform(np.atleast_2d(X))
        return np.asarray(Xs @ self._coef + self._intercept, dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        if len(self._coef) == len(self.feature_names):
            return np.abs(self._coef)
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def _save_model_payload(self, directory: Path) -> str:
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        payload = {
            "serialization_format": self.serialization_format,
            "model_family": self.model_family,
            "alpha": self._alpha,
            "coef": self._coef.tolist(),
            "intercept": self._intercept,
            "scaler": self._scaler.to_dict(),
        }
        atomic_write_text(target, json.dumps(payload, indent=2), allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        data = json.loads(safe_read_bytes(target, allowed_root=directory).decode("utf-8"))
        self._alpha = float(data.get("alpha", self._alpha))
        self._coef = np.asarray(data["coef"], dtype=float)
        self._intercept = float(data["intercept"])
        self._scaler = CausalScalerState.from_dict(data["scaler"])


class ElasticNetVolScaledPredictor(QuantPredictorAdapter):
    """
    Volatility-scaled ElasticNet (L1+L2): normalizes fold targets by strictly causal
    `realized_vol_20` before fitting sparse+dense linear weights, then rescales predictions.
    """

    model_family = "elasticnet_vol"
    model_name = "elasticnet_vol_scaled"
    serialization_format = "json_params_v1"

    def __init__(
        self,
        *,
        horizon: int = 5,
        model_version: str = APP_VERSION,
        alpha: float = 0.05,
        l1_ratio: float = 0.5,
    ) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._alpha = float(alpha)
        self._l1_ratio = float(l1_ratio)
        self._scaler = CausalScalerState(feature_names=[])
        self._coef = np.empty((0,), dtype=float)
        self._intercept = 0.0

    def get_params(self) -> dict[str, Any]:
        return {"alpha": self._alpha, "l1_ratio": self._l1_ratio}

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        vol_tr = _step_vol_scale(X, self.feature_names, self.horizon)
        y_norm = np.asarray(y, dtype=float) / vol_tr
        self._scaler = CausalScalerState(feature_names=self.feature_names).fit(X)
        Xs = self._scaler.transform(X)
        model = ElasticNet(
            alpha=self._alpha,
            l1_ratio=self._l1_ratio,
            max_iter=3000,
            random_state=42,
        )
        model.fit(Xs, y_norm)
        self._coef = np.asarray(model.coef_, dtype=float)
        self._intercept = float(model.intercept_)

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        arr = np.atleast_2d(X)
        Xs = self._scaler.transform(arr)
        y_norm_hat = Xs @ self._coef + self._intercept
        vol_t = _step_vol_scale(arr, self.feature_names, self.horizon)
        return np.asarray(y_norm_hat * vol_t, dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        if len(self._coef) == len(self.feature_names):
            return np.abs(self._coef)
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def _save_model_payload(self, directory: Path) -> str:
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        payload = {
            "serialization_format": self.serialization_format,
            "model_family": self.model_family,
            "alpha": self._alpha,
            "l1_ratio": self._l1_ratio,
            "coef": self._coef.tolist(),
            "intercept": self._intercept,
            "scaler": self._scaler.to_dict(),
        }
        atomic_write_text(target, json.dumps(payload, indent=2), allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        data = json.loads(safe_read_bytes(target, allowed_root=directory).decode("utf-8"))
        self._alpha = float(data.get("alpha", self._alpha))
        self._l1_ratio = float(data.get("l1_ratio", self._l1_ratio))
        self._coef = np.asarray(data["coef"], dtype=float)
        self._intercept = float(data["intercept"])
        self._scaler = CausalScalerState.from_dict(data["scaler"])


_STAT_LAG_FEATURES: tuple[str, ...] = ("ret_1d", "ret_5d", "ret_10d", "ret_20d", "ret_60d")


class ETSArimaStatPredictor(QuantPredictorAdapter):
    """
    Classical ETS damped-level + AR(p) statistical time-series benchmark (`ets_arima`).
    Fits an optimal SES/ETS exponential decay parameter via `scipy.optimize.minimize_scalar`
    blended with a Ridge-regularized AR return lag projection strictly over causal lagged
    returns `[ret_1d, ret_5d, ret_10d, ret_20d, ret_60d]`.
    """

    model_family = "ets_arima"
    model_name = "ets_arima_stat_benchmark"
    serialization_format = "json_params_v1"

    def __init__(self, *, horizon: int = 5, model_version: str = APP_VERSION) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._alpha_ets: float = 0.25
        self._ets_level: float = 0.0
        self._ar_weights: list[float] = [0.0] * len(_STAT_LAG_FEATURES)
        self._ar_intercept: float = 0.0
        self._lag_indices: list[int] = []
        self._ets_blend: float = 0.45

    def get_params(self) -> dict[str, Any]:
        return {"alpha_ets": round(self._alpha_ets, 4), "ets_blend": self._ets_blend}

    def _extract_lag_matrix(self, X: np.ndarray, feature_names: list[str]) -> np.ndarray:
        arr = np.atleast_2d(np.asarray(X, dtype=float))
        self._lag_indices = [
            feature_names.index(col) for col in _STAT_LAG_FEATURES if col in feature_names
        ]
        if not self._lag_indices:
            return arr[:, : min(5, arr.shape[1])]
        return np.asarray(arr[:, self._lag_indices], dtype=float)

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        y_arr = np.asarray(y, dtype=float)
        if len(y_arr) >= 6:
            # Causal one-step SES objective to optimize exponential smoothing alpha
            def _ets_loss(alpha: float) -> float:
                lvl = float(y_arr[0])
                sq_err = 0.0
                for val in y_arr[1:]:
                    err = float(val) - lvl
                    sq_err += err * err
                    lvl = alpha * float(val) + (1.0 - alpha) * lvl
                return sq_err / max(1, len(y_arr) - 1)

            opt = minimize_scalar(_ets_loss, bounds=(0.05, 0.80), method="bounded")
            self._alpha_ets = float(opt.x)
            lvl = float(y_arr[0])
            for val in y_arr[1:]:
                lvl = self._alpha_ets * float(val) + (1.0 - self._alpha_ets) * lvl
            self._ets_level = float(lvl)
        else:
            self._ets_level = float(np.mean(y_arr)) if len(y_arr) > 0 else 0.0

        L = self._extract_lag_matrix(X, self.feature_names)
        L_clean = np.where(np.isfinite(L), L, 0.0)
        ar = Ridge(alpha=10.0)
        ar.fit(L_clean, y_arr)
        self._ar_weights = [float(w) for w in ar.coef_]
        self._ar_intercept = float(ar.intercept_)

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        L = self._extract_lag_matrix(X, self.feature_names)
        L_clean = np.where(np.isfinite(L), L, 0.0)
        w = np.asarray(self._ar_weights, dtype=float)
        ar_pred = L_clean @ w + self._ar_intercept
        blended = self._ets_blend * self._ets_level + (1.0 - self._ets_blend) * ar_pred
        return np.asarray(blended, dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        imp = np.zeros(max(1, len(self.feature_names)), dtype=float)
        for idx_pos, feat_idx in enumerate(self._lag_indices):
            if idx_pos < len(self._ar_weights) and feat_idx < len(imp):
                imp[feat_idx] = abs(self._ar_weights[idx_pos])
        if float(np.sum(imp)) <= 1e-12:
            imp[:] = 1.0
        return imp

    def _save_model_payload(self, directory: Path) -> str:
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        payload = {
            "serialization_format": self.serialization_format,
            "model_family": self.model_family,
            "alpha_ets": self._alpha_ets,
            "ets_level": self._ets_level,
            "ar_weights": self._ar_weights,
            "ar_intercept": self._ar_intercept,
            "lag_indices": self._lag_indices,
            "ets_blend": self._ets_blend,
        }
        atomic_write_text(target, json.dumps(payload, indent=2), allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        data = json.loads(safe_read_bytes(target, allowed_root=directory).decode("utf-8"))
        self._alpha_ets = float(data.get("alpha_ets", 0.25))
        self._ets_level = float(data.get("ets_level", 0.0))
        self._ar_weights = [float(x) for x in data.get("ar_weights", [])]
        self._ar_intercept = float(data.get("ar_intercept", 0.0))
        self._lag_indices = [int(x) for x in data.get("lag_indices", [])]
        self._ets_blend = float(data.get("ets_blend", 0.45))

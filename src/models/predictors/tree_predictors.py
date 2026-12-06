"""
src/models/predictors/tree_predictors.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Multi-family gradient boosted tree predictors (`lightgbm`, `xgboost`, `catboost`, `hist_gbm`)
with zero-pickle native persistence and graceful downgrade to `HistGradientBoostingQuantPredictor`
whenever optional external packages (`xgboost` or `catboost`) are unavailable.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from core.security import resolve_safe_path
from core.version import APP_VERSION
from models.artifact_security import (
    atomic_write_bytes,
    atomic_write_text,
    safe_read_bytes,
    validate_lgbm_params,
)
from models.predictors.base import QuantPredictorAdapter


def _optional_module(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _export_hgb_trees(model: HistGradientBoostingRegressor) -> dict[str, Any]:
    """Serialize `HistGradientBoostingRegressor` trees purely into JSON primitives (zero pickle)."""
    trees_out: list[list[dict[str, Any]]] = []
    n_features = int(getattr(model, "n_features_in_", 0))
    imp = np.zeros(max(1, n_features), dtype=float)
    for stage in model._predictors:
        for tree in stage:
            nodes = tree.nodes
            tree_nodes: list[dict[str, Any]] = []
            for idx in range(len(nodes)):
                node = nodes[idx]
                fidx = int(node["feature_idx"])
                is_leaf = bool(node["is_leaf"])
                gain = float(node["gain"])
                if not is_leaf and 0 <= fidx < len(imp):
                    imp[fidx] += max(0.0, gain)
                tree_nodes.append(
                    {
                        "value": float(node["value"]),
                        "feature_idx": fidx,
                        "num_threshold": float(node["num_threshold"]),
                        "missing_go_to_left": bool(node["missing_go_to_left"]),
                        "left": int(node["left"]),
                        "right": int(node["right"]),
                        "is_leaf": is_leaf,
                    }
                )
            trees_out.append(tree_nodes)

    baseline = float(np.asarray(model._baseline_prediction, dtype=float).ravel()[0])
    return {
        "serialization_format": "hist_gbm_json_v1",
        "baseline": baseline,
        "trees": trees_out,
        "feature_importances": imp.tolist(),
    }


def _eval_hgb_trees(payload: dict[str, Any], X: np.ndarray) -> np.ndarray:
    """Deterministic bit-accurate JSON tree walker matching scikit-learn HGBRegressor."""
    arr = np.atleast_2d(np.asarray(X, dtype=float))
    preds = np.full(arr.shape[0], float(payload["baseline"]), dtype=float)
    trees: list[list[dict[str, Any]]] = payload["trees"]
    for tree_nodes in trees:
        for row_idx in range(arr.shape[0]):
            node_idx = 0
            row = arr[row_idx]
            while True:
                nd = tree_nodes[node_idx]
                if nd["is_leaf"]:
                    preds[row_idx] += float(nd["value"])
                    break
                val = row[int(nd["feature_idx"])]
                if not np.isfinite(val):
                    go_left = bool(nd["missing_go_to_left"])
                else:
                    go_left = val <= float(nd["num_threshold"])
                node_idx = int(nd["left"] if go_left else nd["right"])
    return preds


class LightGBMQuantPredictor(QuantPredictorAdapter):
    """LightGBM GBDT predictor saved in native `lgbm_text_v1` format."""

    model_family = "lightgbm"
    model_name = "lightgbm_quant_model"
    serialization_format = "lgbm_text_v1"

    def __init__(self, *, horizon: int = 5, model_version: str = APP_VERSION) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._params = validate_lgbm_params(
            {
                "n_estimators": 96,
                "learning_rate": 0.04,
                "max_depth": 4,
                "num_leaves": 15,
                "subsample": 0.85,
                "colsample_bytree": 0.85,
                "random_state": 42,
                "verbose": -1,
                "n_jobs": 2,
            }
        )
        self._booster: lgb.Booster | None = None

    def get_params(self) -> dict[str, Any]:
        return dict(self._params)

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        model = lgb.LGBMRegressor(**self._params)
        model.fit(X, y)
        self._booster = model.booster_

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        if self._booster is None:
            raise RuntimeError("LightGBM booster not fitted.")
        return np.asarray(self._booster.predict(np.atleast_2d(X)), dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        if self._booster is not None:
            imp = np.asarray(self._booster.feature_importance(importance_type="split"), dtype=float)
            if len(imp) == len(self.feature_names):
                return imp
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def _save_model_payload(self, directory: Path) -> str:
        if self._booster is None:
            raise RuntimeError("Cannot save unfitted LightGBM model.")
        fname = f"{self.model_name}_{self.model_version}.txt"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        atomic_write_text(target, self._booster.model_to_string(), allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        raw = safe_read_bytes(target, allowed_root=directory)
        self._booster = lgb.Booster(model_str=raw.decode("utf-8"))


class HistGradientBoostingQuantPredictor(QuantPredictorAdapter):
    """Built-in scikit-learn HistGradientBoosting predictor with pure-JSON tree export."""

    model_family = "hist_gbm"
    model_name = "hist_gbm_quant_model"
    serialization_format = "hist_gbm_json_v1"

    def __init__(self, *, horizon: int = 5, model_version: str = APP_VERSION) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._params: dict[str, Any] = {
            "max_iter": 80,
            "learning_rate": 0.05,
            "max_depth": 4,
            "min_samples_leaf": 10,
            "l2_regularization": 1.0,
            "random_state": 42,
        }
        self._tree_payload: dict[str, Any] | None = None

    def get_params(self) -> dict[str, Any]:
        return dict(self._params)

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        model = HistGradientBoostingRegressor(**self._params)
        model.fit(X, y)
        self._tree_payload = _export_hgb_trees(model)

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        if self._tree_payload is None:
            raise RuntimeError("HistGradientBoosting trees not fitted.")
        return _eval_hgb_trees(self._tree_payload, X)

    def raw_feature_importances(self) -> np.ndarray:
        if self._tree_payload and self._tree_payload.get("feature_importances"):
            arr = np.asarray(self._tree_payload["feature_importances"], dtype=float)
            if len(arr) == len(self.feature_names):
                return arr
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def _save_model_payload(self, directory: Path) -> str:
        if self._tree_payload is None:
            raise RuntimeError("Cannot save unfitted HistGradientBoosting model.")
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        atomic_write_text(target, json.dumps(self._tree_payload), allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        raw = safe_read_bytes(target, allowed_root=directory)
        self._tree_payload = json.loads(raw.decode("utf-8"))


class XGBoostQuantPredictor(QuantPredictorAdapter):
    """
    XGBoost GBDT predictor (`xgb_json_v1` native JSON format).
    Gracefully degrades to `HistGradientBoostingQuantPredictor` if `xgboost` is unavailable.
    """

    model_family = "xgboost"
    model_name = "xgboost_quant_model"
    serialization_format = "xgb_json_v1"

    def __init__(self, *, horizon: int = 5, model_version: str = APP_VERSION) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._params: dict[str, Any] = {
            "n_estimators": 96,
            "learning_rate": 0.04,
            "max_depth": 4,
            "subsample": 0.85,
            "colsample_bytree": 0.85,
            "reg_lambda": 2.0,
            "random_state": 42,
            "n_jobs": 2,
            "tree_method": "hist",
        }
        self._xgb_model: Any | None = None
        self._fallback_hgb: HistGradientBoostingQuantPredictor | None = None
        if _optional_module("xgboost") is None:
            self._activate_fallback("xgboost_unavailable")

    def _activate_fallback(self, reason: str) -> None:
        self.fallback_used = True
        self.fallback_reason = reason
        self.effective_family = "hist_gbm"
        self.serialization_format = "hist_gbm_json_v1"
        self._fallback_hgb = HistGradientBoostingQuantPredictor(
            horizon=self.horizon, model_version=self.model_version
        )

    def get_params(self) -> dict[str, Any]:
        return dict(self._params)

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        xgb = _optional_module("xgboost")
        if xgb is None:
            if self._fallback_hgb is None:
                self._activate_fallback("xgboost_unavailable")
            assert self._fallback_hgb is not None
            self._fallback_hgb.fit_fold(X, y, feature_names=feature_names)
            return

        self.fallback_used = False
        self.fallback_reason = None
        self.effective_family = "xgboost"
        self.serialization_format = "xgb_json_v1"
        model = xgb.XGBRegressor(**self._params)
        model.fit(X, y)
        self._xgb_model = model

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        if self._fallback_hgb is not None and self.fallback_used:
            return self._fallback_hgb.predict_raw(X)
        if self._xgb_model is None:
            raise RuntimeError("XGBoost model is not fitted.")
        return np.asarray(self._xgb_model.predict(np.atleast_2d(X)), dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        if self._fallback_hgb is not None and self.fallback_used:
            return self._fallback_hgb.raw_feature_importances()
        if self._xgb_model is not None and hasattr(self._xgb_model, "feature_importances_"):
            return np.asarray(self._xgb_model.feature_importances_, dtype=float)
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def _save_model_payload(self, directory: Path) -> str:
        if self._fallback_hgb is not None and self.fallback_used:
            return self._fallback_hgb._save_model_payload(directory)
        if self._xgb_model is None:
            raise RuntimeError("Cannot save unfitted XGBoost model.")
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        raw_bytes = bytes(self._xgb_model.get_booster().save_raw(raw_format="json"))
        atomic_write_bytes(target, raw_bytes, allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        if self.fallback_used:
            self._fallback_hgb = HistGradientBoostingQuantPredictor(
                horizon=self.horizon, model_version=self.model_version
            )
            self._fallback_hgb.feature_names = list(self.feature_names)
            self._fallback_hgb._load_model_payload(directory, primary_filename)
            return
        xgb = _optional_module("xgboost")
        if xgb is None:
            raise RuntimeError("Cannot load native xgb_json_v1 artifact without xgboost installed.")
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        model = xgb.XGBRegressor(**self._params)
        model.load_model(str(target))
        self._xgb_model = model


class CatBoostQuantPredictor(QuantPredictorAdapter):
    """
    CatBoost GBDT predictor (`cbm_binary_v1` native CBM format when `catboost` is installed).
    Transparently degrades with explicit telemetry to `HistGradientBoostingQuantPredictor`
    when `catboost` is absent in slim portable environments.
    """

    model_family = "catboost"
    model_name = "catboost_quant_model"
    serialization_format = "cbm_binary_v1"

    def __init__(self, *, horizon: int = 5, model_version: str = APP_VERSION) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        self._params: dict[str, Any] = {
            "iterations": 120,
            "learning_rate": 0.04,
            "depth": 4,
            "l2_leaf_reg": 3.0,
            "random_seed": 42,
            "verbose": False,
        }
        self._cb_model: Any | None = None
        self._fallback_hgb: HistGradientBoostingQuantPredictor | None = None
        if _optional_module("catboost") is None:
            self._activate_fallback("catboost_unavailable")

    def _activate_fallback(self, reason: str) -> None:
        self.fallback_used = True
        self.fallback_reason = reason
        self.effective_family = "hist_gbm"
        self.serialization_format = "hist_gbm_json_v1"
        self._fallback_hgb = HistGradientBoostingQuantPredictor(
            horizon=self.horizon, model_version=self.model_version
        )

    def get_params(self) -> dict[str, Any]:
        return dict(self._params)

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        cb = _optional_module("catboost")
        if cb is None:
            if self._fallback_hgb is None:
                self._activate_fallback("catboost_unavailable")
            assert self._fallback_hgb is not None
            self._fallback_hgb.fit_fold(X, y, feature_names=feature_names)
            return

        self.fallback_used = False
        self.fallback_reason = None
        self.effective_family = "catboost"
        self.serialization_format = "cbm_binary_v1"
        model = cb.CatBoostRegressor(**self._params)
        model.fit(X, y)
        self._cb_model = model

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        if self._fallback_hgb is not None and self.fallback_used:
            return self._fallback_hgb.predict_raw(X)
        if self._cb_model is None:
            raise RuntimeError("CatBoost model is not fitted.")
        return np.asarray(self._cb_model.predict(np.atleast_2d(X)), dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        if self._fallback_hgb is not None and self.fallback_used:
            return self._fallback_hgb.raw_feature_importances()
        if self._cb_model is not None:
            return np.asarray(self._cb_model.get_feature_importance(), dtype=float)
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def _save_model_payload(self, directory: Path) -> str:
        if self._fallback_hgb is not None and self.fallback_used:
            return self._fallback_hgb._save_model_payload(directory)
        if self._cb_model is None:
            raise RuntimeError("Cannot save unfitted CatBoost model.")
        fname = f"{self.model_name}_{self.model_version}.cbm"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        self._cb_model.save_model(str(target), format="cbm")
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        if self.fallback_used:
            self._fallback_hgb = HistGradientBoostingQuantPredictor(
                horizon=self.horizon, model_version=self.model_version
            )
            self._fallback_hgb.feature_names = list(self.feature_names)
            self._fallback_hgb._load_model_payload(directory, primary_filename)
            return
        cb = _optional_module("catboost")
        if cb is None:
            raise RuntimeError(
                "Cannot load native cbm_binary_v1 artifact without catboost installed."
            )
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        model = cb.CatBoostRegressor()
        model.load_model(str(target), format="cbm")
        self._cb_model = model

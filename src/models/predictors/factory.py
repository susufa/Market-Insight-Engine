"""
src/models/predictors/factory.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified factory and capability directory for built-in quantitative model families,
dynamic weighted ensemble, and audited custom plugins (`0.6.7`).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from config import get_settings
from core.security import sanitize_path_component
from core.version import APP_VERSION
from models.predictors.base import QuantPredictorAdapter
from models.predictors.ensemble_predictor import EnsembleQuantPredictor
from models.predictors.linear_stat_predictors import (
    ElasticNetVolScaledPredictor,
    ETSArimaStatPredictor,
    RidgeLinearQuantPredictor,
)
from models.predictors.tree_predictors import (
    CatBoostQuantPredictor,
    HistGradientBoostingQuantPredictor,
    LightGBMQuantPredictor,
    XGBoostQuantPredictor,
)

BUILTIN_MODEL_FAMILIES: tuple[str, ...] = (
    "lightgbm",
    "xgboost",
    "hist_gbm",
    "catboost",
    "ridge",
    "elasticnet_vol",
    "ets_arima",
    "ensemble_quant_model",
)

# Default 7-family set used when running Walk-Forward Arena without explicit subset
DEFAULT_ARENA_FAMILIES: tuple[str, ...] = (
    "lightgbm",
    "xgboost",
    "hist_gbm",
    "ridge",
    "elasticnet_vol",
    "ets_arima",
    "ensemble_quant_model",
)

_FAMILY_ALIASES: dict[str, str] = {
    "lgbm": "lightgbm",
    "lightgbm": "lightgbm",
    "lightgbm_quant_model": "lightgbm",
    "xgb": "xgboost",
    "xgboost": "xgboost",
    "xgboost_quant_model": "xgboost",
    "catboost": "catboost",
    "cbm": "catboost",
    "catboost_quant_model": "catboost",
    "hist_gbm": "hist_gbm",
    "histgbm": "hist_gbm",
    "hgb": "hist_gbm",
    "hist_gbm_quant_model": "hist_gbm",
    "ridge": "ridge",
    "linear": "ridge",
    "ridge_linear_baseline": "ridge",
    "elasticnet_vol": "elasticnet_vol",
    "elasticnet": "elasticnet_vol",
    "elasticnet_vol_scaled": "elasticnet_vol",
    "ets_arima": "ets_arima",
    "ets": "ets_arima",
    "arima": "ets_arima",
    "ets_arima_stat_benchmark": "ets_arima",
    "ensemble": "ensemble_quant_model",
    "ensemble_quant_model": "ensemble_quant_model",
}

_PREDICTOR_CLASSES: dict[str, type[QuantPredictorAdapter]] = {
    "lightgbm": LightGBMQuantPredictor,
    "xgboost": XGBoostQuantPredictor,
    "hist_gbm": HistGradientBoostingQuantPredictor,
    "catboost": CatBoostQuantPredictor,
    "ridge": RidgeLinearQuantPredictor,
    "elasticnet_vol": ElasticNetVolScaledPredictor,
    "ets_arima": ETSArimaStatPredictor,
    "ensemble_quant_model": EnsembleQuantPredictor,
}


def is_custom_family(family: str | None) -> bool:
    """Return True if identifier names a `custom:<plugin_id>` adapter."""
    return str(family or "").strip().lower().startswith("custom:")


def normalize_quant_family(raw_family: str | None) -> str:
    """Resolve user/API family string, ensemble, or `custom:<id>` cleanly."""
    raw = str(raw_family or "lightgbm").strip()
    lowered = raw.lower()
    if lowered.startswith("custom:"):
        pid = raw.split(":", 1)[1].strip()
        clean_pid = sanitize_path_component(pid, field_name="plugin_id")
        return f"custom:{clean_pid}"
    if lowered in _FAMILY_ALIASES:
        return _FAMILY_ALIASES[lowered]
    raise ValueError(
        f"Unsupported model_family '{raw_family}'. Expected one of: {list(BUILTIN_MODEL_FAMILIES)} "
        "or 'custom:<plugin_id>'."
    )


def create_quant_predictor(
    model_family: str,
    *,
    horizon: int = 5,
    model_version: str = APP_VERSION,
    models_root: Path | None = None,
) -> QuantPredictorAdapter:
    """Instantiate built-in, ensemble, or verified custom plugin predictor cleanly."""
    canonical = normalize_quant_family(model_family)
    if canonical.startswith("custom:"):
        from models.plugin_sdk import resolve_custom_predictor

        custom_dir = (models_root or get_settings().models_dir) / "custom"
        return resolve_custom_predictor(
            canonical,
            custom_dir=custom_dir,
            horizon=horizon,
            model_version=model_version,
        )
    if canonical == "ensemble_quant_model":
        return EnsembleQuantPredictor(
            horizon=horizon,
            model_version=model_version,
            models_root=models_root,
        )
    cls = _PREDICTOR_CLASSES[canonical]
    return cls(horizon=horizon, model_version=model_version)


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def list_builtin_model_specs() -> list[dict[str, Any]]:
    """Describe all built-in predictors, dynamic ensemble, categories, and fallback readiness."""
    has_xgb = _has_module("xgboost")
    has_cbm = _has_module("catboost")
    return [
        {
            "family": "lightgbm",
            "category": "tree",
            "native_available": True,
            "fallback_family": None,
            "serialization": "lgbm_text_v1",
            "statistical_baseline": False,
        },
        {
            "family": "xgboost",
            "category": "tree",
            "native_available": has_xgb,
            "fallback_family": None if has_xgb else "hist_gbm",
            "serialization": "xgb_json_v1" if has_xgb else "hist_gbm_json_v1",
            "statistical_baseline": False,
        },
        {
            "family": "hist_gbm",
            "category": "tree",
            "native_available": True,
            "fallback_family": None,
            "serialization": "hist_gbm_json_v1",
            "statistical_baseline": False,
        },
        {
            "family": "catboost",
            "category": "tree",
            "native_available": has_cbm,
            "fallback_family": None if has_cbm else "hist_gbm",
            "serialization": "cbm_binary_v1" if has_cbm else "hist_gbm_json_v1",
            "statistical_baseline": False,
        },
        {
            "family": "ridge",
            "category": "linear",
            "native_available": True,
            "fallback_family": None,
            "serialization": "json_params_v1",
            "statistical_baseline": False,
        },
        {
            "family": "elasticnet_vol",
            "category": "linear",
            "native_available": True,
            "fallback_family": None,
            "serialization": "json_params_v1",
            "statistical_baseline": False,
        },
        {
            "family": "ets_arima",
            "category": "statistical",
            "native_available": True,
            "fallback_family": None,
            "serialization": "json_params_v1",
            "statistical_baseline": True,
        },
        {
            "family": "ensemble_quant_model",
            "category": "ensemble",
            "native_available": True,
            "fallback_family": None,
            "serialization": "ensemble_json_v1",
            "statistical_baseline": False,
        },
    ]

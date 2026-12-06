"""
src/models/predictors/__init__.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified multi-family predictors package (`0.6.7`).
"""

from models.predictors.base import QuantPredictorAdapter
from models.predictors.ensemble_predictor import EnsembleQuantPredictor
from models.predictors.factory import (
    BUILTIN_MODEL_FAMILIES,
    DEFAULT_ARENA_FAMILIES,
    create_quant_predictor,
    list_builtin_model_specs,
    normalize_quant_family,
)
from models.predictors.linear_stat_predictors import (
    ElasticNetVolScaledPredictor,
    ETSArimaStatPredictor,
    RidgeLinearQuantPredictor,
)
from models.predictors.onnx_predictor import ONNXSequencePredictor
from models.predictors.tree_predictors import (
    CatBoostQuantPredictor,
    HistGradientBoostingQuantPredictor,
    LightGBMQuantPredictor,
    XGBoostQuantPredictor,
)

__all__ = [
    "BUILTIN_MODEL_FAMILIES",
    "DEFAULT_ARENA_FAMILIES",
    "CatBoostQuantPredictor",
    "ETSArimaStatPredictor",
    "ElasticNetVolScaledPredictor",
    "EnsembleQuantPredictor",
    "HistGradientBoostingQuantPredictor",
    "LightGBMQuantPredictor",
    "ONNXSequencePredictor",
    "QuantPredictorAdapter",
    "RidgeLinearQuantPredictor",
    "XGBoostQuantPredictor",
    "create_quant_predictor",
    "list_builtin_model_specs",
    "normalize_quant_family",
]

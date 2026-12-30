"""
models
~~~~~~
Prediction framework, time-series validation, and machine learning models.
"""

from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.entities import (
    ModelEvaluationSummary,
    PredictionHorizon,
    PredictionResult,
    PredictionTaskType,
)
from models.feature_pipeline import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, QuantFeaturePipeline
from models.ml.lgbm_predictor import LightGBMPredictor
from models.registry import ModelRegistry
from models.validation.evaluator import WalkForwardEvaluator
from models.validation.leakage_guard import DataLeakageGuard
from models.validation.splitter import TimeSeriesSplitter

FeaturePipeline = QuantFeaturePipeline

__all__ = [
    "PredictionHorizon",
    "PredictionTaskType",
    "PredictionResult",
    "ModelEvaluationSummary",
    "FEATURE_NAMES",
    "FEATURE_SCHEMA_VERSION",
    "FeaturePipeline",
    "QuantFeaturePipeline",
    "NaiveBaselinePredictor",
    "MovingAverageLinearPredictor",
    "LightGBMPredictor",
    "TimeSeriesSplitter",
    "DataLeakageGuard",
    "WalkForwardEvaluator",
    "ModelRegistry",
]

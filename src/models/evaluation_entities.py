"""
src/models/evaluation_entities.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Structured entities for Step 3 fold-level traceability, pooled aggregations,
uncertainty interval verification (80% & 95%), fair multi-model comparison,
and reproducible evaluation run tracking.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from core.entities import DataOrigin
from models.metrics import (
    DirectionMetrics,
    IntervalMetrics,
    PredictionTargetSpec,
    RegressionMetrics,
    StrategyReferenceMetrics,
)


class FoldEvaluationRecord(BaseModel):
    """Per-fold out-of-sample traceability and failure diagnostics."""

    fold_index: int
    status: str = "ok"  # "ok" | "partial" | "failed"
    error: str | None = None
    model_id: str | None = None
    feature_schema_hash: str
    horizon: int
    gap_size: int
    purged_count: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    train_sample_count: int
    test_sample_count: int
    valid_sample_count: int = 0
    invalid_prediction_count: int = 0
    oof_calibrated_std: float | None = None
    uncertainty_source: str = "uncalibrated"
    regression: RegressionMetrics | None = None
    direction: DirectionMetrics | None = None
    interval_80: IntervalMetrics | None = None
    interval_95: IntervalMetrics | None = None
    strategy_ref: StrategyReferenceMetrics | None = None


class FoldDistributionStats(BaseModel):
    """Summary of cross-fold variance and best/worst fold metrics."""

    metric: str
    aggregation_note: str
    mean: float
    std: float
    min_fold: float
    max_fold: float
    weighted_mean: float


class ModelEvaluationDetail(BaseModel):
    """Comprehensive Step 3 single-model walk-forward evaluation breakdown."""

    model_name: str
    model_version: str
    model_id: str | None = None
    symbol: str
    horizon: int
    timeframe: str
    target_spec: PredictionTargetSpec
    feature_schema_hash: str
    config_fingerprint: str = "default"
    status: str = "completed"  # "completed" | "partial" | "failed"
    error: str | None = None
    total_folds: int = 0
    succeeded_folds: int = 0
    failed_folds: int = 0
    total_test_samples: int = 0
    valid_test_samples: int = 0
    invalid_test_samples: int = 0
    pooled_regression: RegressionMetrics | None = None
    pooled_direction: DirectionMetrics | None = None
    pooled_interval_80: IntervalMetrics | None = None
    pooled_interval_95: IntervalMetrics | None = None
    pooled_strategy_ref: StrategyReferenceMetrics | None = None
    fold_distributions: dict[str, FoldDistributionStats] = Field(default_factory=dict)
    folds: list[FoldEvaluationRecord] = Field(default_factory=list)
    test_start: str | None = None
    test_end: str | None = None


class LeaderboardRow(BaseModel):
    """Fair single-row comparison summary under identical outer test splits."""

    rank: int
    model_name: str
    model_id: str | None = None
    status: str
    valid_test_samples: int
    failed_folds: int
    mae: float | None = None
    rmse: float | None = None
    median_ae: float | None = None
    normalized_mae: float | None = None
    directional_accuracy: float | None = None
    macro_f1: float | None = None
    picp_80: float | None = None
    mean_width_80: float | None = None
    interval_score_80: float | None = None
    picp_95: float | None = None
    mean_width_95: float | None = None
    interval_score_95: float | None = None
    sharpe_approx: float | None = None
    error: str | None = None


class FairnessAuditSummary(BaseModel):
    """Verifies identical outer sample slices and target across compared models."""

    identical_target_spec: bool
    identical_horizon: bool
    identical_fold_count: bool
    identical_valid_samples: bool
    common_valid_sample_count: int
    notes: list[str] = Field(default_factory=list)


class EvaluationRunRecord(BaseModel):
    """
    Reproducible multi-model evaluation & comparison experiment record persisted as pure JSON.
    Contains zero tokens, environment variables, or local host paths.
    """

    evaluation_id: str
    symbol: str
    horizon: int
    timeframe: str
    threshold_mode: str
    target_spec: PredictionTargetSpec
    random_seed: int = 42
    code_version: str
    dependency_versions: dict[str, str] = Field(default_factory=dict)
    feature_schema_hash: str
    input_data_fingerprint: str
    sample_count: int
    sample_start: str
    sample_end: str
    baseline_model: str = "naive_drift_baseline"
    models: list[ModelEvaluationDetail] = Field(default_factory=list)
    leaderboard: list[LeaderboardRow] = Field(default_factory=list)
    fairness_audit: FairnessAuditSummary
    data_origin: DataOrigin = DataOrigin.UNKNOWN
    is_synthetic: bool = False
    data_source: str = "storage"
    warning_message: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

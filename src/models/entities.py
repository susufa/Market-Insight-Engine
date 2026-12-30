"""
models/entities.py
~~~~~~~~~~~~~~~~~~
Standard data models and schemas for the prediction framework.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator

from core.entities import DataOrigin
from core.security import sanitize_path_component, validate_model_name, validate_symbol


class PredictionHorizon(int, Enum):
    """Supported prediction forecast horizons in trading days."""

    D1 = 1
    D3 = 3
    D5 = 5
    D10 = 10
    D20 = 20


class PredictionTaskType(StrEnum):
    """Prediction task category."""

    RETURN_REGRESSION = "return_regression"
    TREND_CLASSIFICATION = "trend_classification"


class ModelScope(StrEnum):
    """Isolation scope for trained predictive models."""

    PER_SYMBOL = "per_symbol"
    GLOBAL = "global"


class ModelIdentity(BaseModel):
    """
    Canonical multi-dimensional identity key preventing cross-symbol,
    cross-horizon, cross-timeframe, or schema contamination in ModelRegistry.
    """

    model_name: str
    model_version: str = "1.0.0"
    scope: ModelScope = ModelScope.PER_SYMBOL
    symbol: str = "GLOBAL"
    market: str = "CN_A"
    timeframe: str = "1d"
    horizon: int = Field(default=5, ge=1, le=60)
    feature_schema_hash: str
    config_fingerprint: str = "default"

    @model_validator(mode="after")
    def _validate_identity_fields(self) -> ModelIdentity:
        object.__setattr__(self, "model_name", validate_model_name(self.model_name))
        object.__setattr__(
            self,
            "model_version",
            sanitize_path_component(self.model_version, field_name="model_version"),
        )
        object.__setattr__(
            self,
            "market",
            sanitize_path_component(self.market, field_name="market"),
        )
        object.__setattr__(
            self,
            "timeframe",
            sanitize_path_component(self.timeframe, field_name="timeframe"),
        )
        if self.scope == ModelScope.PER_SYMBOL:
            object.__setattr__(self, "symbol", validate_symbol(self.symbol))
        else:
            object.__setattr__(self, "symbol", "GLOBAL")
        object.__setattr__(
            self,
            "feature_schema_hash",
            sanitize_path_component(self.feature_schema_hash, field_name="feature_schema_hash"),
        )
        object.__setattr__(
            self,
            "config_fingerprint",
            sanitize_path_component(self.config_fingerprint, field_name="config_fingerprint"),
        )
        return self

    def canonical_string(self) -> str:
        """Return unambiguous canonical string identifying this model configuration."""
        return (
            f"{self.model_name}:{self.model_version}:{self.scope.value}:"
            f"{self.symbol}:{self.market}:{self.timeframe}:h{self.horizon}:"
            f"{self.feature_schema_hash}:{self.config_fingerprint}"
        )

    def digest(self) -> str:
        """Return short SHA-256 hex fingerprint of canonical key."""
        return hashlib.sha256(self.canonical_string().encode("utf-8")).hexdigest()[:16]

    @property
    def model_id(self) -> str:
        """Compact filesystem-safe unique identifier (<= 64 chars)."""
        suffix = f"_h{self.horizon}_{self.digest()[:10]}"
        prefix_budget = max(8, 64 - len(suffix))
        clean_prefix = self.model_name[:prefix_budget].rstrip("_-")
        return f"{clean_prefix}{suffix}"

    def relative_segments(self) -> tuple[str, str, str]:
        """Return safe 3-level relative directory segments under `artifacts_dir`."""
        variant_dir = f"{self.timeframe}_h{self.horizon}_{self.digest()[:12]}"
        return (self.model_name, self.symbol, variant_dir)


class PredictionResult(BaseModel):
    """
    Standard structured prediction output across all model types.
    Strictly forbids naked single-point signals; requires confidence,
    uncertainty bounds, probability distribution, and explicit disclaimer.
    """

    symbol: str = Field(..., description="Target security symbol, e.g. '600519.SH'")
    as_of: datetime = Field(..., description="Cutoff timestamp (strict point-in-time)")
    horizon: int = Field(default=5, description="Forecast horizon in trading days")
    timeframe: str = Field(default="1d", description="Bar timeframe, e.g. '1d'")
    model_name: str = Field(..., description="Name of predictive model")
    model_version: str = Field(..., description="Semantic version of model")
    point_estimate: float = Field(
        ..., description="Expected return over horizon, e.g. 0.024 (+2.4%)"
    )
    lower_bound: float = Field(..., description="Lower 80% uncertainty bound (10th percentile)")
    upper_bound: float = Field(..., description="Upper 80% uncertainty bound (90th percentile)")
    lower_bound_95: float | None = Field(
        default=None, description="Lower 95% uncertainty bound (2.5th percentile)"
    )
    upper_bound_95: float | None = Field(
        default=None, description="Upper 95% uncertainty bound (97.5th percentile)"
    )
    target_name: str = Field(default="forward_return", description="Predicted target identifier")
    target_unit: str = Field(
        default="decimal_return", description="Unit of point_estimate and bounds"
    )
    confidence: float = Field(
        default=0.80, description="Primary confidence interval level, e.g. 0.80 for 80%"
    )
    probabilities: dict[str, float] = Field(
        default_factory=dict,
        description="Probability across states, e.g. {'up': 0.58, 'flat': 0.14, 'down': 0.28}",
    )
    feature_importance: dict[str, float] = Field(
        default_factory=dict,
        description="Top contributing feature importances for interpretability",
    )
    train_date_range: tuple[str, str] = Field(
        default=("", ""), description="Date range of training samples used"
    )
    test_evaluation: dict[str, float] = Field(
        default_factory=dict,
        description="Out-of-sample validation metrics (win_rate, sharpe, max_drawdown, mae)",
    )
    disclaimer: str = Field(
        default="学术研究与量化回测参考，不构成任何投资建议或确定性交易依据",
        description="Mandatory compliance disclaimer",
    )
    data_origin: DataOrigin = Field(
        default=DataOrigin.UNKNOWN,
        description="Origin of input market data (real_provider, synthetic_test, etc.)",
    )
    is_synthetic: bool = Field(
        default=False,
        description="Explicit flag indicating whether prediction is based on synthetic/demo data",
    )
    data_source: str = Field(
        default="storage",
        description="Underlying data source name or interface",
    )
    warning_message: str | None = Field(
        default=None,
        description="Operational warning, insufficient data notice, or demo disclaimer",
    )
    model_id: str | None = Field(
        default=None,
        description="Canonical isolated model key identifier",
    )
    model_scope: str = Field(
        default=ModelScope.PER_SYMBOL.value,
        description="Model training isolation scope ('per_symbol' or 'global')",
    )
    threshold_policy: dict[str, Any] = Field(
        default_factory=dict,
        description="Horizon-aware directional threshold calibration metadata",
    )
    uncertainty_source: str = Field(
        default="uncalibrated",
        description="Provenance of residual scale used for confidence bounds",
    )
    loaded_from_artifact: bool = Field(
        default=False,
        description="Whether weights were restored from verified persisted artifact",
    )
    active_model_id: str | None = Field(
        default=None,
        description="Registered default model ID used for this prediction if any",
    )
    model_family: str | None = Field(
        default=None,
        description="Registered model family (e.g. lightgbm, ridge) in model_registry",
    )
    effective_family: str | None = Field(
        default=None,
        description="Effective executing family (equals fallback target when optional dep absent)",
    )
    fallback_used: bool = Field(default=False)
    fallback_reason: str | None = Field(default=None)
    trained_at: str | None = Field(
        default=None,
        description="UTC ISO8601 timestamp when the active registered model was trained",
    )
    conformal_calibration: dict[str, Any] | None = Field(default=None)
    band_80_lower: list[float] = Field(default_factory=list)
    band_80_upper: list[float] = Field(default_factory=list)
    band_95_lower: list[float] = Field(default_factory=list)
    band_95_upper: list[float] = Field(default_factory=list)
    point_curve: list[float] = Field(default_factory=list)
    ensemble_weights: list[dict[str, Any]] = Field(default_factory=list)
    ensemble_meta: dict[str, Any] | None = Field(default=None)
    plugin_id: str | None = Field(default=None)
    status: str = Field(
        default="ready",
        description="Read-only state ('ready' for trained artifact or 'model_missing')",
    )
    requires_training: bool = Field(
        default=False,
        description="True when no persisted trained model exists for this symbol/horizon yet",
    )
    guidance: str | None = Field(
        default=None,
        description="Actionable user guidance when trained artifact is missing",
    )
    adj_type: str = Field(default="qfq", description="Bar adjustment basis used for features/model")
    data_snapshot_epoch: int | None = Field(default=None)
    write_epoch: int | None = Field(default=None)
    feature_schema_version: str = Field(default="0.6.5.v1")

    @model_validator(mode="after")
    def validate_bounds_and_probs(self) -> PredictionResult:
        if self.lower_bound > self.point_estimate:
            msg = f"lower_bound ({self.lower_bound}) must be <= point ({self.point_estimate})"
            raise ValueError(msg)
        if self.upper_bound < self.point_estimate:
            msg = f"upper_bound ({self.upper_bound}) must be >= point ({self.point_estimate})"
            raise ValueError(msg)
        if self.probabilities:
            prob_sum = sum(self.probabilities.values())
            if not (0.95 <= prob_sum <= 1.05):
                msg = f"Probabilities must sum to ~1.0, got sum={prob_sum:.4f}"
                raise ValueError(msg)
        return self


class ModelEvaluationSummary(BaseModel):
    """Out-of-sample walk-forward validation evaluation report."""

    model_name: str
    model_version: str
    model_id: str | None = None
    symbol: str | None = None
    horizon: int = Field(default=5, ge=1, le=60)
    timeframe: str = Field(default="1d")
    sample_count: int
    fold_count: int
    win_rate: float = Field(..., description="Directional accuracy / win rate, e.g. 0.562")
    sharpe_ratio: float = Field(..., description="Annualized strategy Sharpe ratio")
    max_drawdown: float = Field(..., description="Maximum drawdown during out-of-sample period")
    mae: float = Field(..., description="Mean Absolute Error on return regression")
    rmse: float = Field(..., description="Root Mean Squared Error")
    baseline_win_rate: float = Field(default=0.50, description="Baseline model win rate")
    baseline_sharpe: float = Field(default=0.80, description="Baseline model Sharpe ratio")
    outperformed_baseline: bool = Field(
        default=True, description="Whether model passed the admission gate"
    )
    oof_residual_std: float | None = Field(
        default=None, description="Purged out-of-sample residual standard deviation"
    )
    threshold_policy: dict[str, Any] = Field(
        default_factory=dict, description="Horizon-aware threshold calibration summary"
    )
    uncertainty_source: str = Field(
        default="purged_walk_forward_oof",
        description="Provenance of out-of-sample residual estimation",
    )
    artifact_persisted: bool = Field(
        default=False, description="Whether validated model artifact was safely saved to disk"
    )
    failed_folds: int = Field(default=0, description="Count of failed walk-forward folds")
    invalid_samples: int = Field(
        default=0, description="Count of NaN/Inf or invalid predictions excluded from aggregates"
    )
    directional_accuracy: float | None = Field(
        default=None, description="3-class Up/Flat/Down accuracy under ThresholdPolicy"
    )
    macro_f1: float | None = Field(
        default=None, description="Macro-averaged F1 across Up/Flat/Down classes"
    )
    picp_80: float | None = Field(
        default=None, description="Empirical coverage of nominal 80% prediction intervals"
    )
    picp_95: float | None = Field(
        default=None, description="Empirical coverage of nominal 95% prediction intervals"
    )
    interval_score_80: float | None = Field(
        default=None, description="Winkler interval score at 80% nominal level"
    )
    evaluation_detail: dict[str, Any] | None = Field(
        default=None, description="Full Step 3 fold-level and pooled evaluation breakdown"
    )
    data_origin: DataOrigin = Field(
        default=DataOrigin.UNKNOWN, description="Origin of evaluation dataset"
    )
    is_synthetic: bool = Field(
        default=False,
        description="Explicit flag indicating whether evaluation used synthetic/demo data",
    )
    data_source: str = Field(
        default="storage", description="Underlying evaluation data source name"
    )
    warning_message: str | None = Field(
        default=None,
        description="Operational warning, insufficient data notice, or demo disclaimer",
    )
    status: str = Field(
        default="ready",
        description="Evaluation status ('ready' or 'model_missing' when absent)",
    )
    requires_training: bool = Field(default=False)
    guidance: str | None = Field(default=None)
    adj_type: str = Field(default="qfq")
    feature_schema_version: str = Field(default="0.6.5.v1")
    evaluation_time: datetime = Field(default_factory=lambda: datetime.now(UTC))

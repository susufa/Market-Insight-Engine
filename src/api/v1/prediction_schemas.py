"""
src/api/v1/prediction_schemas.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Request schemas and pure response/consensus helpers extracted from `api.v1.prediction`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from config import get_settings
from core.entities import Timeframe
from core.exceptions import ModelIntegrityError
from models.entities import ModelEvaluationSummary, ModelScope, PredictionResult
from models.feature_pipeline import FEATURE_SCHEMA_VERSION
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode


class TrainRequest(BaseModel):
    symbol: str = Field(default="600519.SH", description="Security symbol to train on")
    model_name: str = Field(default="lightgbm_quant_model", description="Model identifier")
    horizon: int = Field(default=5, ge=1, le=60, description="Prediction horizon in trading days")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    scope: ModelScope = Field(default=ModelScope.PER_SYMBOL, description="Model isolation scope")
    threshold_mode: ThresholdMode = Field(
        default=ThresholdMode.HORIZON_SCALED, description="Directional probability threshold policy"
    )
    allow_synthetic: bool = Field(default=False, description="Allow offline synthetic mock data")
    async_mode: bool = Field(
        default=False,
        description="When true, enqueue training asynchronously and return task_id immediately.",
    )


class LoadModelRequest(BaseModel):
    model_id: str | None = Field(default=None, description="Exact saved artifact model_id")
    model_name: str = Field(default="lightgbm_quant_model", description="Model identifier")
    symbol: str = Field(default="600519.SH", description="Target symbol")
    horizon: int = Field(default=5, ge=1, le=60, description="Prediction horizon in trading days")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    scope: ModelScope = Field(default=ModelScope.PER_SYMBOL, description="Model isolation scope")
    threshold_mode: ThresholdMode = Field(
        default=ThresholdMode.HORIZON_SCALED, description="Directional threshold policy"
    )


class CompareModelsRequest(BaseModel):
    symbol: str = Field(default="600519.SH", description="Target security symbol")
    model_names: list[str] = Field(
        default_factory=lambda: [
            "naive_drift_baseline",
            "ridge_linear_baseline",
            "lightgbm_quant_model",
        ],
        min_length=1,
        max_length=8,
        description="Candidate models to compare on identical outer walk-forward splits",
    )
    horizon: int = Field(default=5, ge=1, le=60, description="Forecast horizon in trading days")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    scope: ModelScope = Field(default=ModelScope.PER_SYMBOL, description="Model isolation scope")
    threshold_mode: ThresholdMode = Field(
        default=ThresholdMode.HORIZON_SCALED, description="Directional threshold policy"
    )
    random_seed: int = Field(default=42, ge=0, le=2**31 - 1, description="Reproducibility seed")
    allow_synthetic: bool = Field(default=False, description="Allow offline synthetic mock data")
    persist: bool = Field(default=True, description="Persist reproducible evaluation JSON")


class PredictionRunRequest(BaseModel):
    symbol: str = Field(default="600519.SH", description="Canonical stock symbol")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    horizon: int = Field(default=5, ge=1, le=60, description="Forecast horizon in trading days")
    mode: Literal["recommended", "compare_all"] = Field(
        default="recommended",
        description="recommended runs primary model; compare_all runs built-in ensemble",
    )
    model_name: str = Field(
        default="lightgbm_quant_model",
        description="Primary model identifier under recommended mode",
    )
    model_id: str | None = Field(
        default=None,
        description="Optional registered model ID override",
    )
    model_family: str | None = Field(
        default=None,
        description="Optional registered model family override",
    )
    force_retrain: bool = Field(
        default=False,
        description="Force background retraining even if verified weights already exist",
    )
    device_preference: Literal["auto", "cpu", "gpu"] = Field(
        default="auto",
        description="Compute device preference (falls back honestly to CPU when GPU absent)",
    )
    allow_synthetic: bool = Field(
        default=False,
        description="Allow offline synthetic mock fallback in non-production environments",
    )


def _resolve_compute_device(pref: Literal["auto", "cpu", "gpu"]) -> tuple[str, str | None]:
    """Resolve compute backend honestly without failing when optional GPU is unavailable."""
    settings = get_settings()
    if pref == "gpu" and not settings.enable_gpu:
        return (
            "cpu",
            "未检测到可用独立 GPU 加速（内置模型运行于有界 CPU 线程池），已切换 CPU 执行。",
        )
    return ("cpu", None)


def _format_train_date(raw: Any, fallback_date: str) -> str:
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, str) and len(raw) >= 10:
        return raw[:10]
    return fallback_date


def _check_weights_ready(
    reg: ModelRegistry,
    model_name: str,
    symbol: str,
    timeframe: Timeframe,
    horizon: int,
) -> tuple[bool, str | None]:
    """Return `(is_ready, weights_trained_as_of)` checking RAM first, then verified disk."""
    ident = reg.resolve_identity(
        model_name=model_name,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        scope=ModelScope.PER_SYMBOL,
        threshold_mode=ThresholdMode.HORIZON_SCALED,
    )
    key = ident.canonical_string()
    in_ram = reg.get_model(model_name, key=key)
    if getattr(in_ram, "_fitted", False):
        return True, _format_train_date(getattr(in_ram, "_train_end", None), "")

    try:
        loaded = reg.load_model(
            model_name,
            identity=ident,
            symbol=symbol,
            horizon=horizon,
            timeframe=timeframe,
            scope=ModelScope.PER_SYMBOL,
            threshold_mode=ThresholdMode.HORIZON_SCALED,
        )
        return True, _format_train_date(getattr(loaded, "_train_end", None), "")
    except (FileNotFoundError, ModelIntegrityError):
        return False, None


def _prediction_result_from_registry_dict(
    *,
    reg_pred_dict: dict[str, Any],
    symbol: str,
    timeframe: Timeframe,
    horizon: int,
    scope: ModelScope = ModelScope.PER_SYMBOL,
) -> PredictionResult:
    """Construct a `PredictionResult` cleanly from SHA-256 verified registered inference."""
    return PredictionResult(
        symbol=symbol,
        model_name=str(reg_pred_dict["model_name"]),
        model_version=str(reg_pred_dict["model_version"]),
        timeframe=timeframe,
        horizon=horizon,
        as_of=reg_pred_dict["as_of"],
        point_estimate=float(reg_pred_dict["point_estimate"]),
        lower_bound=float(reg_pred_dict["lower_bound"]),
        upper_bound=float(reg_pred_dict["upper_bound"]),
        lower_bound_95=float(reg_pred_dict.get("lower_bound_95", reg_pred_dict["lower_bound"])),
        upper_bound_95=float(reg_pred_dict.get("upper_bound_95", reg_pred_dict["upper_bound"])),
        confidence=float(reg_pred_dict.get("confidence", 0.80)),
        probabilities=dict(reg_pred_dict.get("probabilities", {})),
        threshold_policy=dict(reg_pred_dict.get("threshold_policy", {})),
        uncertainty_source=str(reg_pred_dict.get("uncertainty_source", "walk_forward_oos")),
        feature_importance=dict(reg_pred_dict.get("feature_importance", {})),
        model_id=reg_pred_dict.get("active_model_id"),
        model_scope=scope.value,
        loaded_from_artifact=True,
        active_model_id=reg_pred_dict.get("active_model_id"),
        model_family=reg_pred_dict.get("model_family"),
        effective_family=reg_pred_dict.get("effective_family"),
        fallback_used=bool(reg_pred_dict.get("fallback_used", False)),
        fallback_reason=reg_pred_dict.get("fallback_reason"),
        trained_at=reg_pred_dict.get("trained_at"),
        conformal_calibration=reg_pred_dict.get("conformal_calibration"),
        band_80_lower=list(reg_pred_dict.get("band_80_lower", [])),
        band_80_upper=list(reg_pred_dict.get("band_80_upper", [])),
        band_95_lower=list(reg_pred_dict.get("band_95_lower", [])),
        band_95_upper=list(reg_pred_dict.get("band_95_upper", [])),
        point_curve=list(reg_pred_dict.get("point_curve", [])),
        ensemble_weights=list(reg_pred_dict.get("ensemble_weights", [])),
        ensemble_meta=reg_pred_dict.get("ensemble_meta"),
        plugin_id=reg_pred_dict.get("plugin_id"),
        status="ready",
        requires_training=False,
        adj_type=str(reg_pred_dict.get("adj_type") or "qfq"),
        data_snapshot_epoch=reg_pred_dict.get("data_snapshot_epoch"),
        write_epoch=reg_pred_dict.get("write_epoch"),
        feature_schema_version=str(
            reg_pred_dict.get("feature_schema_version") or FEATURE_SCHEMA_VERSION
        ),
    )


def _build_consensus_summary(predictions: list[PredictionResult]) -> dict[str, Any]:
    """Aggregate directional votes and return consensus bounds across models."""
    total = len(predictions)
    bullish = bearish = neutral = 0
    for pred in predictions:
        if pred.point_estimate > 0.002:
            bullish += 1
        elif pred.point_estimate < -0.002:
            bearish += 1
        else:
            neutral += 1

    if total == 0:
        return {
            "total_models": 0,
            "bullish_count": 0,
            "bearish_count": 0,
            "neutral_count": 0,
            "agreement_level": "divergent",
            "consensus_direction": "neutral",
            "consensus_return_low": 0.0,
            "consensus_return_high": 0.0,
            "summary_text": "暂无模型预测输出",
        }

    top_votes = max(bullish, bearish, neutral)
    ratio = top_votes / total
    if ratio >= 0.99:
        agreement_level = "strong"
    elif ratio >= 0.6:
        agreement_level = "moderate"
    else:
        agreement_level = "divergent"

    if bullish > bearish and bullish > neutral:
        consensus_direction = "bullish"
    elif bearish > bullish and bearish > neutral:
        consensus_direction = "bearish"
    elif neutral > bullish and neutral > bearish:
        consensus_direction = "neutral"
    else:
        consensus_direction = "mixed"

    if total == 1:
        p0 = predictions[0]
        low_r = float(p0.lower_bound)
        high_r = float(p0.upper_bound)
        dir_zh = "看涨" if bullish else ("看跌" if bearish else "震荡中性")
        summary_text = (
            f"推荐模型输出{dir_zh}信号，点估计 {p0.point_estimate * 100:+.2f}%，"
            f"80% 置信区间 [{low_r * 100:+.2f}%, {high_r * 100:+.2f}%]"
        )
    else:
        low_r = min(float(p.point_estimate) for p in predictions)
        high_r = max(float(p.point_estimate) for p in predictions)
        if agreement_level == "divergent":
            summary_text = (
                f"{total} 个模型中看涨 {bullish} / 看跌 {bearish} / 中性 {neutral}，"
                "模型间方向分歧较大，建议谨慎参考"
            )
        else:
            dir_zh = (
                "看涨"
                if consensus_direction == "bullish"
                else ("看跌" if consensus_direction == "bearish" else "中性")
            )
            summary_text = (
                f"{total} 个模型中 {top_votes} 个{dir_zh}，"
                f"点估计共识区间 [{low_r * 100:+.2f}%, {high_r * 100:+.2f}%]"
            )

    return {
        "total_models": total,
        "bullish_count": bullish,
        "bearish_count": bearish,
        "neutral_count": neutral,
        "agreement_level": agreement_level,
        "consensus_direction": consensus_direction,
        "consensus_return_low": round(low_r, 6),
        "consensus_return_high": round(high_r, 6),
        "summary_text": summary_text,
    }


def _build_baseline_check(
    reg: ModelRegistry,
    primary_model: str,
    symbol: str,
    timeframe: Timeframe,
    horizon: int,
    bars_count: int,
) -> dict[str, Any]:
    """Inspect out-of-sample evaluation record to surface honest baseline comparison."""
    ident = reg.resolve_identity(
        model_name=primary_model,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        scope=ModelScope.PER_SYMBOL,
        threshold_mode=ThresholdMode.HORIZON_SCALED,
    )
    summary: ModelEvaluationSummary | None = reg._evaluations.get(ident.canonical_string())
    if summary is None:
        return {
            "beats_naive_baseline": None,
            "direction_accuracy": None,
            "mae": None,
            "reliability_status": "UNSTABLE_SMALL_SAMPLE" if bars_count < 320 else "NOT_VERIFIED",
        }

    detail = summary.evaluation_detail or {}
    iv80 = detail.get("pooled_interval_80") if isinstance(detail, dict) else None
    cal_status = (
        str(iv80.get("calibration_status"))
        if isinstance(iv80, dict) and iv80.get("calibration_status")
        else None
    )
    if bars_count < 320 or summary.sample_count < 50:
        reliability = "UNSTABLE_SMALL_SAMPLE"
    elif cal_status:
        reliability = cal_status
    else:
        reliability = "VERIFIED"

    dir_acc = (
        summary.directional_accuracy
        if summary.directional_accuracy is not None
        else summary.win_rate
    )
    return {
        "beats_naive_baseline": bool(summary.outperformed_baseline),
        "direction_accuracy": float(dir_acc),
        "mae": float(summary.mae),
        "reliability_status": reliability,
    }


__all__ = [
    "CompareModelsRequest",
    "LoadModelRequest",
    "PredictionRunRequest",
    "TrainRequest",
    "_build_baseline_check",
    "_build_consensus_summary",
    "_check_weights_ready",
    "_format_train_date",
    "_prediction_result_from_registry_dict",
    "_resolve_compute_device",
]

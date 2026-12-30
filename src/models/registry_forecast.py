"""
src/models/registry_forecast.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Read-only statistical baseline forecasting helper extracted from `models.registry`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from core.entities import DataOrigin, MarketBar, Timeframe
from core.security import validate_symbol
from models.entities import ModelScope, PredictionResult
from models.feature_pipeline import FEATURE_SCHEMA_VERSION, QuantFeaturePipeline
from models.predictors.base import build_horizon_band_curves
from models.thresholds import ThresholdMode, build_threshold_policy, compute_state_probabilities


def build_statistical_baseline_forecast(
    *,
    symbol: str,
    bars: Sequence[MarketBar],
    requested_model_name: str = "lightgbm_quant_model",
    horizon: int = 5,
    timeframe: Timeframe = Timeframe.D1,
    scope: ModelScope = ModelScope.PER_SYMBOL,
    threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
) -> PredictionResult:
    """Purely read-only lightweight statistical baseline forecast with zero fitting/writes."""
    clean_symbol = validate_symbol(symbol)
    safe_h = max(1, min(60, int(horizon)))
    pipeline = QuantFeaturePipeline(horizon=safe_h, standardize=False)
    _, as_of, _ = pipeline.extract_inference_snapshot(bars)

    sorted_bars = sorted(bars, key=lambda b: b.ts)
    closes = np.asarray([float(b.close) for b in sorted_bars if b.close > 0], dtype=float)
    if len(closes) < 30:
        raise ValueError("Insufficient historical bars for baseline forecast.")

    daily_rets = np.diff(closes) / np.maximum(1e-9, closes[:-1])
    finite_rets = daily_rets[np.isfinite(daily_rets)]
    recent_rets = finite_rets[-min(120, len(finite_rets)):]
    mean_1d = float(np.mean(recent_rets)) if len(recent_rets) else 0.0
    vol_1d = float(np.std(recent_rets, ddof=1)) if len(recent_rets) > 1 else 0.015
    vol_1d = max(0.004, min(0.12, vol_1d))

    pt_val = round(float(np.clip(mean_1d * safe_h, -0.35, 0.35)), 5)
    scale_h = max(1e-4, vol_1d * math.sqrt(safe_h))
    lo80 = round(pt_val - 1.2816 * scale_h, 5)
    hi80 = round(pt_val + 1.2816 * scale_h, 5)
    lo95 = round(pt_val - 1.960 * scale_h, 5)
    hi95 = round(pt_val + 1.960 * scale_h, 5)

    policy = build_threshold_policy(None, horizon=safe_h, mode=threshold_mode)
    probs = compute_state_probabilities(pt_val, scale_h, policy)
    curves = build_horizon_band_curves(
        point_estimate=pt_val,
        lo80=lo80,
        up80=hi80,
        lo95=lo95,
        up95=hi95,
        horizon=safe_h,
    )

    sample_bar = sorted_bars[0]
    data_origin = getattr(sample_bar, "data_origin", DataOrigin.UNKNOWN)
    src_id = str(getattr(sample_bar, "source_id", "") or "")
    is_synthetic = bool(data_origin == DataOrigin.SYNTHETIC_TEST or src_id == "mock_synth")
    data_source = str(getattr(sample_bar, "source_interface", "") or src_id or "storage")
    warning_msg = (
        "⚠️ 当前预测基于离线合成数据，仅用于演示，非实盘推断。" if is_synthetic else None
    )
    guidance_msg = (
        f"尚未为 {clean_symbol} ({safe_h}D) 训练注册模型，当前展示纯只读统计基线；"
        "请通过“一键预测”或“模型训练”发起本地训练。"
    )
    tf_str = timeframe.value if isinstance(timeframe, Timeframe) else str(timeframe)
    return PredictionResult(
        symbol=clean_symbol,
        as_of=as_of,
        horizon=safe_h,
        timeframe=tf_str,
        model_name=str(requested_model_name or "naive_drift_baseline"),
        model_version="baseline-readonly",
        model_id=None,
        model_scope=scope.value,
        threshold_policy=policy.model_dump(mode="json"),
        uncertainty_source="statistical_baseline_readonly",
        loaded_from_artifact=False,
        active_model_id=None,
        point_estimate=pt_val,
        lower_bound=lo80,
        upper_bound=hi80,
        lower_bound_95=lo95,
        upper_bound_95=hi95,
        point_curve=curves["point_curve"],
        band_80_lower=curves["band_80_lower"],
        band_80_upper=curves["band_80_upper"],
        band_95_lower=curves["band_95_lower"],
        band_95_upper=curves["band_95_upper"],
        confidence=0.80,
        probabilities=probs,
        feature_importance={"historical_drift": 0.6, "realized_vol_20": 0.4},
        train_date_range=(sorted_bars[0].ts.isoformat(), as_of.isoformat()),
        test_evaluation={},
        disclaimer="学术研究与量化回测参考，不构成任何投资建议或确定性交易依据",
        data_origin=data_origin,
        is_synthetic=is_synthetic,
        data_source=data_source,
        warning_message=warning_msg,
        status="model_missing",
        requires_training=True,
        guidance=guidance_msg,
        adj_type="qfq",
        feature_schema_version=FEATURE_SCHEMA_VERSION,
    )


__all__ = ["build_statistical_baseline_forecast"]

"""
tests/unit/test_multifamily_predictors_066.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic offline unit tests for all 7 built-in model families (`0.6.6`):
`lightgbm`, `xgboost`, `hist_gbm`, `catboost` (including graceful fallback to `hist_gbm`),
`ridge`, `elasticnet_vol`, and `ets_arima`. Verifies training, zero-pickle native persistence,
reload parity, and graceful optional dependency degradation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

import models.predictors.tree_predictors as tree_mod
from core.entities import MarketBar, Timeframe
from models.feature_pipeline import FEATURE_NAMES, QuantFeaturePipeline
from models.predictors.factory import (
    BUILTIN_MODEL_FAMILIES,
    create_quant_predictor,
    list_builtin_model_specs,
)


def _sample_bars(count: int = 160) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 100.0
    for idx in range(count):
        ts = start + timedelta(days=idx)
        ret = 0.001 + 0.008 * np.sin(idx * 0.21) + 0.003 * np.cos(idx * 0.37)
        o = round(price * (1.0 + 0.001 * np.sin(idx)), 4)
        c = round(max(2.0, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.014, 4)
        lo = round(min(o, c) * 0.986, 4)
        v = round(1_000_000.0 + (idx % 11) * 75_000.0, 2)
        bars.append(
            MarketBar(
                symbol="600519.SH",
                ts=ts,
                timeframe=Timeframe.D1,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=v,
                amount=round(v * c, 2),
                source_id="test",
            )
        )
        price = c
    return bars


@pytest.mark.parametrize("family", BUILTIN_MODEL_FAMILIES)
def test_all_builtin_families_fit_persist_reload_zero_pickle(
    tmp_path: Path, family: str
) -> None:
    bars = _sample_bars(160)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    adapter = create_quant_predictor(family, horizon=5)
    adapter.fit_and_calibrate(
        X=X,
        y=y,
        feature_names=feat_names,
        train_end=dates[-1],
    )
    pred_before = adapter.predict_latest(X_last, as_of=as_of, horizon=5)
    assert pred_before["model_family"] == family
    assert len(pred_before["band_80_lower"]) == 5
    assert len(pred_before["band_95_upper"]) == 5

    art_dir = tmp_path / family
    adapter.save_safe(art_dir)
    assert list(art_dir.rglob("*.pkl")) == []
    assert list(art_dir.rglob("*.pickle")) == []
    assert (art_dir / "adapter_meta.json").is_file()

    reloaded = create_quant_predictor(family, horizon=5)
    reloaded.load_safe(art_dir)
    pred_after = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
    assert abs(pred_before["point_estimate"] - pred_after["point_estimate"]) < 1e-6
    assert abs(pred_before["lower_bound"] - pred_after["lower_bound"]) < 1e-6
    assert abs(pred_before["upper_bound_95"] - pred_after["upper_bound_95"]) < 1e-6


def test_optional_xgboost_and_catboost_graceful_degradation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tree_mod, "_optional_module", lambda name: None)
    bars = _sample_bars(140)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    for opt_fam, expected_reason in (
        ("xgboost", "xgboost_unavailable"),
        ("catboost", "catboost_unavailable"),
    ):
        adapter = create_quant_predictor(opt_fam, horizon=5)
        adapter.fit_and_calibrate(
            X=X,
            y=y,
            feature_names=feat_names,
            train_end=dates[-1],
        )
        assert adapter.fallback_used is True
        assert adapter.fallback_reason == expected_reason
        assert adapter.effective_family == "hist_gbm"

        pred = adapter.predict_latest(X_last, as_of=as_of, horizon=5)
        assert pred["fallback_used"] is True
        assert pred["effective_family"] == "hist_gbm"

        art_dir = tmp_path / f"degraded_{opt_fam}"
        adapter.save_safe(art_dir)
        reloaded = create_quant_predictor(opt_fam, horizon=5)
        reloaded.load_safe(art_dir)
        pred_re = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
        assert abs(pred["point_estimate"] - pred_re["point_estimate"]) < 1e-6


def test_builtin_specs_count_at_least_five_executable() -> None:
    specs = list_builtin_model_specs()
    assert len(specs) >= 7
    executable = [s for s in specs if s["native_available"] or s["fallback_family"] is not None]
    assert len(executable) >= 6
    assert len(FEATURE_NAMES) == 29

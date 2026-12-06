"""
tests/unit/test_ensemble_predictor_067.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic offline unit & integration tests for `EnsembleQuantPredictor` (`0.6.7`):
- Dynamic non-negative OOS weighting (`sum(w_i) == 1`) from `MAE + Interval Score`
- Automatic pruning of insufficient / worse-than-Naive degenerate models
- Safe `naive_fallback=True` top-2 retention when every model underperforms Naive
- Fused 3-state probabilities (`prob_up + prob_flat + prob_down == 1.0`),
  strictly non-crossing 80%/95% curves, and zero-pickle `ensemble_json_v1` persistence
- Multi-symbol OOS error volatility reduction & same-footprint Walk-Forward Arena integration
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import get_settings
from core.entities import MarketBar, Timeframe
from models.arena import run_walk_forward_arena_sync
from models.feature_pipeline import QuantFeaturePipeline
from models.predictors.ensemble_predictor import (
    EnsembleQuantPredictor,
    compute_dynamic_ensemble_weights,
    compute_weights_from_oos,
)
from models.training_manager import reset_training_manager
from storage.composite_engine import CompositeStorageEngine


def _make_bars(symbol: str, *, count: int = 170, seed: int = 7) -> list[MarketBar]:
    rng = np.random.default_rng(seed)
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 120.0
    for i in range(count):
        ts = start + timedelta(days=i)
        drift = 0.001 + 0.006 * np.sin(i * 0.23) + float(rng.normal(0.0, 0.006))
        o = round(price * (1.0 + 0.001 * np.cos(i)), 4)
        c = round(max(2.0, price * (1.0 + drift)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(900_000.0 + (i % 9) * 60_000.0, 2)
        bars.append(
            MarketBar(
                symbol=symbol,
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


def test_dynamic_weights_prune_degraded_and_normalize_exact() -> None:
    report = compute_dynamic_ensemble_weights(
        [
            {
                "model_family": "ets_arima",
                "oos_mae": 0.015,
                "interval_score": 0.08,
                "picp_80": 0.81,
                "sample_count": 60,
            },
            {
                "model_family": "elasticnet_vol",
                "oos_mae": 0.018,
                "interval_score": 0.09,
                "picp_80": 0.79,
                "sample_count": 60,
            },
            {
                "model_family": "bad_worse_naive",
                "oos_mae": 0.042,
                "interval_score": 0.25,
                "picp_80": 0.40,
                "sample_count": 60,
            },
            {
                "model_family": "tiny_sample",
                "oos_mae": 0.005,
                "interval_score": 0.04,
                "picp_80": 0.80,
                "sample_count": 3,
            },
        ],
        naive_mae=0.025,
        min_oos_samples=5,
    )
    assert report["naive_fallback"] is False
    weights = report["weights"]
    families = [w["model_family"] for w in weights]
    assert set(families) == {"ets_arima", "elasticnet_vol"}
    assert all(0.0 <= w["weight"] <= 1.0 for w in weights)
    assert abs(sum(w["weight"] for w in weights) - 1.0) < 1e-6
    assert weights[0]["model_family"] == "ets_arima"
    reasons = {e["model_family"]: e["reason"] for e in report["excluded"]}
    assert reasons["bad_worse_naive"] == "worse_than_naive"
    assert reasons["tiny_sample"] == "insufficient_oos_samples"


def test_dynamic_weights_naive_fallback_retains_top_two() -> None:
    report = compute_dynamic_ensemble_weights(
        [
            {
                "model_family": "ridge",
                "oos_mae": 0.031,
                "interval_score": 0.14,
                "picp_80": 0.78,
                "sample_count": 40,
            },
            {
                "model_family": "lightgbm",
                "oos_mae": 0.035,
                "interval_score": 0.16,
                "picp_80": 0.75,
                "sample_count": 40,
            },
            {
                "model_family": "xgboost",
                "oos_mae": 0.044,
                "interval_score": 0.20,
                "picp_80": 0.65,
                "sample_count": 40,
            },
        ],
        naive_mae=0.020,
        min_oos_samples=5,
    )
    assert report["naive_fallback"] is True
    kept = report["weights"]
    assert [w["model_family"] for w in kept] == ["ridge", "lightgbm"]
    assert abs(sum(w["weight"] for w in kept) - 1.0) < 1e-6


def test_ensemble_fit_bounds_probs_and_multi_symbol_vol_reduction(tmp_path: Path) -> None:
    bars = _make_bars("600519.SH", count=165, seed=11)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    ens = EnsembleQuantPredictor(
        horizon=5,
        candidate_families=("ridge", "elasticnet_vol", "ets_arima"),
    )
    ens.fit_and_calibrate(X=X, y=y, feature_names=feat_names, train_end=dates[-1])
    pred = ens.predict_latest(X_last, as_of=as_of, horizon=5)

    assert pred["model_family"] == "ensemble_quant_model"
    probs = pred["probabilities"]
    assert all(probs[k] >= 0.0 for k in ("up", "flat", "down"))
    assert abs(sum(probs.values()) - 1.0) <= 1e-4

    b95_lo = pred["band_95_lower"]
    b80_lo = pred["band_80_lower"]
    pt_c = pred["point_curve"]
    b80_hi = pred["band_80_upper"]
    b95_hi = pred["band_95_upper"]
    assert len(pt_c) == 5
    for idx in range(5):
        assert b95_lo[idx] <= b80_lo[idx] <= pt_c[idx] <= b80_hi[idx] <= b95_hi[idx]

    assert len(pred["ensemble_weights"]) >= 1
    assert abs(sum(w["weight"] for w in pred["ensemble_weights"]) - 1.0) < 1e-5

    # Zero-pickle persistence & bit-exact reload parity
    art_dir = tmp_path / "ensemble"
    ens.save_safe(art_dir)
    assert list(art_dir.rglob("*.pkl")) == []
    assert list(art_dir.rglob("*.pickle")) == []

    reloaded = EnsembleQuantPredictor(horizon=5)
    reloaded.load_safe(art_dir)
    pred_after = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
    assert abs(pred["point_estimate"] - pred_after["point_estimate"]) < 1e-6
    assert abs(pred["lower_bound_95"] - pred_after["lower_bound_95"]) < 1e-6
    assert pred_after["ensemble_weights"] == pred["ensemble_weights"]

    # Multi-symbol OOS diversification check: dynamic ensemble beats mean single-model error std
    rng = np.random.default_rng(19)
    single_stds: list[float] = []
    ens_stds: list[float] = []
    for _ in range(3):
        y_true = rng.normal(0.0, 0.025, size=80)
        preds = {
            f"m{j}": 0.45 * y_true + rng.normal(0.0, 0.022, size=80)
            for j in range(4)
        }
        w_rep = compute_weights_from_oos(y_true, preds)
        w_map = {w["model_family"]: w["weight"] for w in w_rep["weights"]}
        y_ens = np.zeros_like(y_true)
        for fam, w_val in w_map.items():
            y_ens += w_val * preds[fam]
        single_stds.append(float(np.mean([np.std(y_true - p) for p in preds.values()])))
        ens_stds.append(float(np.std(y_true - y_ens)))

    assert np.mean(ens_stds) < np.mean(single_stds)


def test_ensemble_in_arena_and_prediction_forecast_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    reset_training_manager()

    import api.v1.market as market_api
    import api.v1.prediction as prediction_api

    market_api._storage_engine = None
    prediction_api._registries.clear()

    async def _seed() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            await eng.write_bars(_make_bars("600519.SH", count=160, seed=31))
            await eng.write_bars(_make_bars("000300.SH", count=160, seed=32))
        finally:
            await eng.close()

    asyncio.run(_seed())

    try:
        from api.app import create_app

        app = create_app()
        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/ml/arena/run",
                json={
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "families": ["ridge", "elasticnet_vol", "ets_arima", "ensemble_quant_model"],
                    "set_champion_default": False,
                },
            )
            assert resp.status_code == 202
            task_id = resp.json()["task_id"]

            deadline = time.monotonic() + 30.0
            snap = None
            while time.monotonic() < deadline:
                snap = client.get(f"/api/v1/ml/tasks/{task_id}").json()
                if snap["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            assert snap is not None and snap["status"] == "completed", snap

            lb = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5").json()
            assert lb["identical_oos_verified"] is True
            rows = lb["leaderboard"]
            ens_row = next(r for r in rows if r["model_family"] == "ensemble_quant_model")
            assert len(ens_row["member_weights"]) >= 1
            assert abs(sum(w["weight"] for w in ens_row["member_weights"]) - 1.0) < 1e-5

            fc = client.get(
                f"/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_id={ens_row['model_id']}"
            )
            assert fc.status_code == 200
            fc_data = fc.json()
            assert fc_data["model_family"] == "ensemble_quant_model"
            assert len(fc_data["ensemble_weights"]) >= 1
            assert abs(sum(w["weight"] for w in fc_data["ensemble_weights"]) - 1.0) < 1e-5
    finally:
        reset_training_manager()
        market_api._storage_engine = None
        prediction_api._registries.clear()
        get_settings.cache_clear()
        _ = run_walk_forward_arena_sync

"""
tests/unit/test_step2_algorithm_integrity.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Comprehensive Step 2 algorithm integrity, persistence lifecycle, anti-leakage,
horizon-aware threshold calibration, and non-blocking async execution tests.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest

from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from api.v1.market import get_storage
from config.settings import get_settings
from core.entities import DataOrigin, Market, MarketBar, Timeframe
from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.execution import PredictionExecutionManager, PredictionExecutionTimeoutError
from models.features import FeaturePipeline
from models.ml.lgbm_predictor import LightGBMPredictor
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode
from models.validation.evaluator import WalkForwardEvaluator
from models.validation.splitter import TimeSeriesSplitter


def _make_bars(
    symbol: str,
    *,
    count_calendar: int = 500,
    seed_offset: float = 0.0,
) -> list[MarketBar]:
    start = datetime(2023, 1, 1, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 100.0 + seed_offset
    for i in range(count_calendar):
        dt = start + timedelta(days=i)
        if dt.weekday() in (5, 6):
            continue
        drift = 0.0004 + 0.014 * (((i + int(seed_offset)) % 13) - 6) / 6.0
        price = max(5.0, price * (1.0 + drift))
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=dt,
                timeframe=Timeframe.D1,
                open=round(price * 0.997, 3),
                high=round(price * 1.015, 3),
                low=round(price * 0.985, 3),
                close=round(price, 3),
                volume=1_500_000.0 + (i % 9) * 50_000.0,
                amount=round((1_500_000.0 + (i % 9) * 50_000.0) * price, 2),
                market=Market.CN_A,
                source_id="test_unit",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


def test_alg01_cross_symbol_and_horizon_isolation(tmp_path: Path) -> None:
    """Training/forecasting symbol B or horizon 20 must never overwrite symbol A or horizon 5."""
    registry = ModelRegistry(artifacts_dir=tmp_path)
    bars_a = _make_bars("600519.SH", count_calendar=520, seed_offset=2.0)
    bars_b = _make_bars("000001.SZ", count_calendar=520, seed_offset=45.0)

    sum_a5 = registry.train_and_evaluate(
        "lightgbm_quant_model", bars_a, horizon=5, symbol="600519.SH"
    )
    pred_a5_before = registry.forecast("600519.SH", bars_a, horizon=5)

    sum_b10 = registry.train_and_evaluate(
        "lightgbm_quant_model", bars_b, horizon=10, symbol="000001.SZ"
    )
    assert sum_a5.model_id != sum_b10.model_id
    assert sum_a5.artifact_persisted is True
    assert sum_b10.artifact_persisted is True

    # Reloaded prediction for A(h=5) must remain exact and uncontaminated by B(h=10)
    pred_a5_after = registry.forecast("600519.SH", bars_a, horizon=5)
    assert pred_a5_after.model_id == pred_a5_before.model_id
    assert pred_a5_after.point_estimate == pred_a5_before.point_estimate
    assert pred_a5_after.horizon == 5

    # Concurrent multi-symbol forecasts must run cleanly without state corruption
    def _worker(sym: str, b_list: list[MarketBar], h: int) -> str | None:
        return registry.forecast(
            sym, b_list, model_name="ridge_linear_baseline", horizon=h
        ).model_id

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(_worker, "600519.SH", bars_a, 3),
            pool.submit(_worker, "000001.SZ", bars_b, 5),
            pool.submit(_worker, "600519.SH", bars_a, 10),
            pool.submit(_worker, "000001.SZ", bars_b, 10),
        ]
        ids = [f.result(timeout=15) for f in futs]
    assert len(set(ids)) == 4


def test_alg02_lifecycle_persist_restart_load_predict_consistency(tmp_path: Path) -> None:
    """End-to-end save -> cold restart ModelRegistry -> verified load -> identical forecast."""
    bars = _make_bars("600519.SH", count_calendar=520, seed_offset=5.0)
    reg1 = ModelRegistry(artifacts_dir=tmp_path)
    summary = reg1.train_and_evaluate(
        "lightgbm_quant_model",
        bars,
        horizon=5,
        symbol="600519.SH",
        persist=True,
    )
    assert summary.artifact_persisted is True
    pred_mem = reg1.forecast("600519.SH", bars, model_name="lightgbm_quant_model", horizon=5)

    # Fresh registry instance simulating process restart (allow_autofit=False forces disk load!)
    reg2 = ModelRegistry(artifacts_dir=tmp_path)
    artifacts = reg2.list_saved_artifacts()
    assert len(artifacts) == 1
    assert artifacts[0]["integrity_ok"] is True
    assert artifacts[0]["model_id"] == summary.model_id

    pred_disk = reg2.forecast(
        "600519.SH",
        bars,
        model_name="lightgbm_quant_model",
        horizon=5,
        allow_autofit=False,
    )
    assert pred_disk.loaded_from_artifact is True
    assert pred_disk.model_id == pred_mem.model_id
    assert abs(pred_disk.point_estimate - pred_mem.point_estimate) < 1e-6
    assert abs(pred_disk.lower_bound - pred_mem.lower_bound) < 1e-6
    assert abs(pred_disk.upper_bound - pred_mem.upper_bound) < 1e-6
    assert len(pred_disk.feature_importance) > 0


def test_alg03_adversarial_future_mutation_and_purged_oof() -> None:
    """Mutating future bars > T must have zero effect on features at T or pipeline fit stats."""
    bars = _make_bars("600519.SH", count_calendar=520, seed_offset=1.0)
    prefix = bars[:400]

    mutated = list(bars)
    for i in range(400, len(mutated)):
        b = mutated[i]
        mutated[i] = b.model_copy(
            update={
                "open": b.open * 8.0,
                "high": b.high * 9.0,
                "low": b.low * 6.0,
                "close": b.close * 10.0,
                "volume": b.volume * 20.0,
            }
        )

    pipe_clean = FeaturePipeline(horizon=5).fit(prefix)
    pipe_mutated = FeaturePipeline(horizon=5).fit(mutated[:400])
    assert pipe_clean.fitted_feature_means == pipe_mutated.fitted_feature_means

    X_prefix, as_of_prefix, _ = FeaturePipeline(horizon=5).extract_inference_snapshot(prefix)
    X_slice_mutated, as_of_slice, _ = FeaturePipeline(horizon=5).extract_inference_snapshot(
        mutated[:400]
    )
    assert as_of_prefix == as_of_slice
    np.testing.assert_allclose(X_prefix, X_slice_mutated, rtol=0, atol=1e-12)

    # TimeSeriesSplitter must reject gap_size < label_horizon
    with pytest.raises(ValueError, match="Purging violation"):
        TimeSeriesSplitter(min_train_size=100, test_size=20, gap_size=2, label_horizon=5)

    # WalkForwardEvaluator collects purged outer OOF residuals & horizon-aware calibration
    evaluator = WalkForwardEvaluator(min_train_size=180, test_size=40, gap_size=5, horizon=5)
    lgbm = LightGBMPredictor(n_estimators=20, max_depth=3, horizon=5)
    summary = evaluator.evaluate_model(lgbm, bars, symbol="600519.SH")
    assert summary.fold_count >= 2
    assert summary.uncertainty_source == "purged_walk_forward_oof"
    assert summary.oof_residual_std is not None and summary.oof_residual_std > 0
    assert len(evaluator.last_oof_residuals) >= 40


def test_alg03_purged_oof_in_predictors_and_horizon_eval() -> None:
    """Ridge & LightGBM compute purged OOF uncertainty rather than raw in-sample residuals."""
    np.random.seed(7)
    X = np.random.randn(180, 6)
    y = 0.01 * X[:, 0] - 0.008 * X[:, 1] + np.random.normal(0, 0.02, size=180)
    as_of = datetime(2024, 8, 1, tzinfo=UTC)

    ridge = MovingAverageLinearPredictor(alpha=1.0, horizon=10)
    ridge.fit(X, y, train_end=as_of)
    assert ridge._uncertainty_source == "purged_oof_residuals"
    eval_10 = ridge.evaluate(X[-40:], y[-40:], horizon=10)
    eval_1 = ridge.evaluate(X[-40:], y[-40:], horizon=1)
    assert eval_10["sharpe"] != eval_1["sharpe"]

    lgbm = LightGBMPredictor(n_estimators=25, max_depth=3, horizon=10)
    lgbm.fit(X, y, train_end=as_of)
    assert lgbm._uncertainty_source == "purged_oof_residuals"

    # Short dataset (<40) cleanly falls back with explicit uncalibrated provenance flag
    naive_short = NaiveBaselinePredictor(horizon=5)
    naive_short.fit(X[:20], y[:20], train_end=as_of)
    assert naive_short._uncertainty_source == "fallback_in_sample_uncalibrated"


def test_alg04_horizon_aware_threshold_policy() -> None:
    """Thresholds scale cleanly with horizon and quantile calibration rather than fixed ±1%."""
    bars = _make_bars("600519.SH", count_calendar=480, seed_offset=3.0)
    X, y1, dates, _ = FeaturePipeline(horizon=1).extract_training_dataset(bars)
    _, y20, _, _ = FeaturePipeline(horizon=20).extract_training_dataset(bars)

    m1 = LightGBMPredictor(n_estimators=20, horizon=1, threshold_mode=ThresholdMode.HORIZON_SCALED)
    m1.fit(X, y1, train_end=dates[-1])
    p1 = m1.predict(X[-1:], as_of=dates[-1], horizon=1, timeframe=Timeframe.D1)

    m20 = LightGBMPredictor(
        n_estimators=20, horizon=20, threshold_mode=ThresholdMode.HORIZON_SCALED
    )
    m20.fit(X[: len(y20)], y20, train_end=dates[len(y20) - 1])
    p20 = m20.predict(X[-1:], as_of=dates[-1], horizon=20, timeframe=Timeframe.D1)

    th1 = p1["threshold_policy"]["up_threshold"]
    th20 = p20["threshold_policy"]["up_threshold"]
    assert th20 > th1
    assert p1["threshold_policy"]["calibrated"] is True
    assert abs(sum(p20["probabilities"].values()) - 1.0) <= 0.02

    mq = MovingAverageLinearPredictor(horizon=10, threshold_mode=ThresholdMode.QUANTILE_CALIBRATED)
    mq.fit(X[: len(y20)], y20, train_end=dates[-1])
    pq = mq.predict(X[-1:], as_of=dates[-1], horizon=10, timeframe=Timeframe.D1)
    assert pq["threshold_policy"]["calibration_source"] == "train_fold_empirical_quantile"


@pytest.mark.asyncio
async def test_alg05_execution_manager_offload_dedupe_and_timeout() -> None:
    """Heavy synchronous CPU tasks run offloaded, dedupe concurrent callers, and enforce timeout."""
    mgr = PredictionExecutionManager(max_concurrency=2, timeout_seconds=5.0)
    calls = 0
    lock = threading.Lock()
    main_tid = threading.get_ident()
    worker_tids: list[int] = []

    def _slow_cpu() -> str:
        nonlocal calls
        with lock:
            calls += 1
        worker_tids.append(threading.get_ident())
        time.sleep(0.08)
        return "ok"

    results = await asyncio.gather(
        mgr.run_offloaded(_slow_cpu, dedupe_key="same_key"),
        mgr.run_offloaded(_slow_cpu, dedupe_key="same_key"),
    )
    assert results == ["ok", "ok"]
    assert calls == 1
    assert worker_tids[0] != main_tid

    def _too_slow() -> str:
        time.sleep(0.35)
        return "late"

    with pytest.raises(PredictionExecutionTimeoutError):
        await mgr.run_offloaded(_too_slow, timeout_seconds=0.05)

    mgr.shutdown()


@pytest.mark.asyncio
async def test_alg05_fastapi_nonblocking_and_async_task_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Async API event loop stays responsive while CPU training runs, plus async_mode=True works."""
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "50")
    monkeypatch.setenv("MIE_RATE_LIMIT_HEAVY_MAX", "50")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()

    from api.v1 import market as market_api
    from api.v1 import prediction as pred_api

    if market_api._storage_engine is not None:
        await market_api._storage_engine.close()
        market_api._storage_engine = None

    app = create_app()
    token, _ = resolve_active_api_token(get_settings())
    engine = await get_storage()
    bars = _make_bars("600519.SH", count_calendar=520, seed_offset=4.0)
    await engine.write_bars(bars)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as ac:
            headers = {"Authorization": f"Bearer {token}"}

            # Trigger heavy sync training and concurrent health check simultaneously
            t0 = time.perf_counter()
            train_coro = ac.post(
                "/api/v1/prediction/train",
                json={"symbol": "600519.SH", "model_name": "lightgbm_quant_model", "horizon": 5},
                headers=headers,
            )
            await asyncio.sleep(0.01)
            health_resp = await ac.get("/api/v1/system/health")
            health_elapsed = time.perf_counter() - t0
            train_resp = await train_coro

            assert health_resp.status_code == 200
            assert health_elapsed < 1.5
            assert train_resp.status_code == 200
            train_body = train_resp.json()
            assert train_body["artifact_persisted"] is True
            model_id = train_body["model_id"]

            # Verify persisted artifact listing, explicit reload, forecast, and deletion
            r_art = await ac.get("/api/v1/prediction/artifacts", headers=headers)
            assert r_art.status_code == 200
            assert any(a["model_id"] == model_id for a in r_art.json()["artifacts"])

            r_load = await ac.post(
                "/api/v1/prediction/models/load",
                json={"model_id": model_id},
                headers=headers,
            )
            assert r_load.status_code == 200

            # Submit async_mode training task
            r_async = await ac.post(
                "/api/v1/prediction/train",
                json={
                    "symbol": "600519.SH",
                    "model_name": "ridge_linear_baseline",
                    "horizon": 10,
                    "async_mode": True,
                },
                headers=headers,
            )
            assert r_async.status_code == 202
            task_id = r_async.json()["task"]["task_id"]

            final_status = None
            for _ in range(40):
                r_poll = await ac.get(f"/api/v1/prediction/tasks/{task_id}", headers=headers)
                assert r_poll.status_code == 200
                final_status = r_poll.json()["status"]
                if final_status in ("completed", "failed", "timeout"):
                    break
                await asyncio.sleep(0.05)
            assert final_status == "completed"

            r_del = await ac.delete(f"/api/v1/prediction/models/{model_id}", headers=headers)
            assert r_del.status_code == 200
            assert r_del.json()["status"] == "deleted"
    finally:
        if pred_api._execution_manager is not None:
            pred_api._execution_manager.shutdown()
            pred_api._execution_manager = None
        await engine.close()
        market_api._storage_engine = None
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()

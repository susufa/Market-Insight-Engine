"""
tests/unit/test_models_registry_and_training.py
Consolidated domain test suite merged from:
  - test_api_prediction.py
  - test_api_prediction_run.py
  - test_ml_sse_and_artifact_prune_094.py
  - test_model_plane_readonly_and_unified_registry_094.py
  - test_plugin_sdk_security_067.py
  - test_training_acceleration_and_executors_094.py
  - test_training_scheduler_and_registry_065.py
  - test_v0104_ml_vault_and_benchmarks.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from api.market_stream_hub import MarketStreamHub
from config import get_settings
from config.settings import Settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from core.executors import get_runtime_executors
from core.market_profile import get_default_benchmark_symbol
from core.secret_vault import reset_secret_vault_cache
from llm.secret_store import (
    get_llm_gateway_config_path,
    load_llm_gateway_store,
    resolve_llm_api_key,
    resolve_llm_fallback_api_key,
)
from models import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, FeaturePipeline, WalkForwardEvaluator
from models.arena import persist_quant_adapter_safely
from models.artifact_security import atomic_write_text, load_json_payload, save_json_payload
from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.execution import (
    PredictionExecutionManager,
    PredictionExecutionTimeoutError,
    PredictionPoolExhaustedError,
)
from models.feature_pipeline import FEATURE_NAMES as PIPELINE_29_NAMES
from models.feature_pipeline import QuantFeaturePipeline
from models.ml.lgbm_predictor import LightGBMPredictor
from models.plugin_sdk import (
    PluginASTAuditor,
    PluginExecutionError,
    PluginExecutionTimeoutError,
    ensure_example_template,
    resolve_custom_predictor,
    run_plugin_with_timeout,
    scan_custom_plugins,
)
from models.predictors.factory import create_quant_predictor
from models.training_manager import (
    TrainingQueueFullError,
    TrainingTaskManager,
    _ActiveTrainingState,
    _load_verified_artifact_cached,
    _slice_horizon_dataset_from_panel,
    extract_shared_feature_panel,
    get_artifact_cache_stats,
    invalidate_artifact_cache,
    predict_with_registered_model,
    reset_training_manager,
)
from news.secret_store import (
    get_news_providers_config_path,
    load_news_providers_store,
    resolve_provider_api_key,
)
from portfolio.health_brief import PortfolioHealthBriefEngine
from storage.composite_engine import CompositeStorageEngine

# ==========================================================================
# Merged from test_api_prediction.py
# ==========================================================================

def _build_seed_bars(symbol: str = "600519.SH", count: int = 420) -> list[MarketBar]:
    """Generate deterministic real-provider daily bars for offline cold-start tests."""
    rng = np.random.default_rng(2026)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 1600.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0005, 0.015))
            open_p = max(10.0, price)
            close_p = max(10.0, open_p * (1.0 + ret))
            high_p = max(open_p, close_p) * 1.01
            low_p = min(open_p, close_p) * 0.99
            vol = 2_000_000.0 + float(rng.uniform(0.0, 500_000.0))
            bars.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=cur,
                    open=round(open_p, 2),
                    high=round(high_p, 2),
                    low=round(low_p, 2),
                    close=round(close_p, 2),
                    volume=round(vol, 2),
                    amount=round(vol * close_p, 2),
                    source_id="akshare",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    source_interface="akshare:stock_zh_a_daily",
                    checksum=f"seed_{len(bars):04d}",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    data_root = tmp_path / "data"
    cache_root = tmp_path / ".cache"
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_ENV", "development")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())
    asyncio.run(engine.write_bars(_build_seed_bars("600519.SH", count=420)))

    orig_storage = market_api._storage_engine
    orig_exec_mgr = prediction_api._execution_manager
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    prediction_api._execution_manager = None

    try:
        with TestClient(create_app()) as test_client:
            yield test_client
    finally:
        market_api._bars_cache.clear()
        market_api._storage_engine = orig_storage
        prediction_api._execution_manager = orig_exec_mgr
        asyncio.run(engine.close())
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()


def test_api_list_models(client: TestClient) -> None:
    resp = client.get("/api/v1/prediction/models")
    assert resp.status_code == 200
    data = resp.json()
    assert "count" in data
    assert data["count"] >= 3
    models = data["models"]
    model_names = [m["model_name"] for m in models]
    assert "naive_drift_baseline" in model_names
    assert "lightgbm_quant_model" in model_names


def test_api_forecast_structure_and_disclaimer(client: TestClient) -> None:
    endpoint = (
        "/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_name=lightgbm_quant_model"
    )
    resp = client.get(endpoint)
    assert resp.status_code == 200
    data = resp.json()

    assert data["symbol"] == "600519.SH"
    assert data["horizon"] == 5
    assert "point_estimate" in data
    assert "lower_bound" in data
    assert "upper_bound" in data
    assert data["lower_bound"] <= data["point_estimate"] <= data["upper_bound"]

    # Must include probabilities
    probs = data["probabilities"]
    assert "up" in probs and "down" in probs and "flat" in probs

    # Must include mandatory compliance disclaimer
    assert "disclaimer" in data
    assert "学术研究与量化回测参考" in data["disclaimer"]
    assert "不构成任何投资建议" in data["disclaimer"]


def test_api_walk_forward_report(client: TestClient) -> None:
    token, _ = resolve_active_api_token()
    # Cold GET must be strictly read-only without implicit training or disk writes
    cold_resp = client.get(
        "/api/v1/prediction/walk-forward-report?symbol=600519.SH&horizon=5",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert cold_resp.status_code == 200
    cold_data = cold_resp.json()
    assert cold_data["status"] == "model_missing"
    assert cold_data["requires_training"] is True
    assert cold_data["artifact_persisted"] is False
    assert cold_data["fold_count"] == 0

    # Explicit POST /train persists report, then GET reads it without re-fitting
    time.sleep(1.05)
    train_resp = client.post(
        "/api/v1/prediction/train",
        json={"symbol": "600519.SH", "model_name": "lightgbm_quant_model", "horizon": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert train_resp.status_code == 200

    time.sleep(1.05)
    resp = client.get(
        "/api/v1/prediction/walk-forward-report?symbol=600519.SH&horizon=5",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["status"] == "ready"
    assert data["requires_training"] is False
    assert data["artifact_persisted"] is True
    assert data["model_name"] == "lightgbm_quant_model"
    assert data["fold_count"] >= 1
    assert "win_rate" in data
    assert "sharpe_ratio" in data
    assert "baseline_win_rate" in data
    assert "outperformed_baseline" in data


def test_api_train_trigger(client: TestClient) -> None:
    token, _ = resolve_active_api_token()
    resp = client.post(
        "/api/v1/prediction/train",
        json={"symbol": "600519.SH", "model_name": "lightgbm_quant_model", "horizon": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert "summary" in data
    assert data["summary"]["model_name"] == "lightgbm_quant_model"


def test_insufficient_bars_logs_single_line_warning_without_traceback(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = market_api._storage_engine
    assert storage is not None
    asyncio.run(storage.write_bars(_build_seed_bars(symbol="688836.SH", count=60)))

    caplog.clear()
    with caplog.at_level("WARNING"):
        resp = client.get(
            "/api/v1/prediction/forecast?symbol=688836.SH&horizon=5&model_name=lightgbm_quant_model"
        )

    assert resp.status_code == 422
    pred_warnings = [
        r for r in caplog.records
        if r.name.endswith("api.v1.prediction") and r.levelname == "WARNING"
    ]
    pred_errors = [
        r for r in caplog.records
        if r.name.endswith("api.v1.prediction") and r.levelname == "ERROR"
    ]
    assert len(pred_warnings) == 1
    assert "Forecast skipped for 688836.SH" in pred_warnings[0].getMessage()
    assert len(pred_errors) == 0
    assert "Traceback" not in caplog.text


# ==========================================================================
# Merged from test_api_prediction_run.py
# ==========================================================================

_TEST_TOKEN = "step8_prediction_run_bearer_token_1234567890"


def _api_prediction_run__seed_bars(symbol: str = "600519.SH", count: int = 420) -> list[MarketBar]:
    rng = np.random.default_rng(2026)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 1600.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0006, 0.014))
            open_p = max(10.0, price)
            close_p = max(10.0, open_p * (1.0 + ret))
            high_p = max(open_p, close_p) * 1.01
            low_p = min(open_p, close_p) * 0.99
            vol = 2_000_000.0 + float(rng.uniform(0.0, 400_000.0))
            bars.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=cur,
                    open=round(open_p, 2),
                    high=round(high_p, 2),
                    low=round(low_p, 2),
                    close=round(close_p, 2),
                    volume=round(vol, 2),
                    amount=round(vol * close_p, 2),
                    source_id="akshare",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    source_interface="akshare:stock_zh_a_daily",
                    checksum=f"step8_seed_{len(bars):04d}",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


@pytest.fixture
def isolated_pred_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, dict[str, str]], None, None]:
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _TEST_TOKEN)
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())
    asyncio.run(engine.write_bars(_api_prediction_run__seed_bars("600519.SH", count=420)))

    orig_storage = market_api._storage_engine
    orig_exec_mgr = prediction_api._execution_manager
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    prediction_api._execution_manager = None

    try:
        with TestClient(create_app()) as test_client:
            yield test_client, {"Authorization": f"Bearer {_TEST_TOKEN}"}
    finally:
        if prediction_api._execution_manager is not None:
            prediction_api._execution_manager.shutdown(wait=False)
        prediction_api._execution_manager = orig_exec_mgr
        market_api._bars_cache.clear()
        market_api._storage_engine = orig_storage
        get_settings.cache_clear()
        reset_ephemeral_tokens_cache()


def _wait_task_done(
    client: TestClient, headers: dict[str, str], task_id: str, timeout_s: float = 20.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/prediction/tasks/{task_id}", headers=headers)
        assert r.status_code == 200
        body = r.json()
        if body["status"] in ("completed", "failed", "timeout", "cancel_requested"):
            return dict(body)
        time.sleep(0.1)
    raise AssertionError(f"Prediction task {task_id} did not finish within {timeout_s}s")


def test_prediction_run_and_cancel_open_local_without_auth(
    isolated_pred_api: tuple[TestClient, dict[str, str]],
) -> None:
    client, _headers = isolated_pred_api

    r_run = client.post("/api/v1/prediction/run", json={"symbol": "600519.SH"})
    assert r_run.status_code != 401

    r_cancel = client.post("/api/v1/prediction/tasks/pred_missing123/cancel")
    assert r_cancel.status_code == 404


def test_cold_start_async_training_then_fast_inference_and_force_retrain(
    isolated_pred_api: tuple[TestClient, dict[str, str]],
) -> None:
    client, headers = isolated_pred_api

    # 1. Cold start (no local weights) + GPU preference fallback check -> 202 async_training
    r_cold = client.post(
        "/api/v1/prediction/run",
        headers=headers,
        json={
            "symbol": "600519.SH",
            "horizon": 5,
            "mode": "recommended",
            "model_name": "ridge_linear_baseline",
            "force_retrain": False,
            "device_preference": "gpu",
        },
    )
    assert r_cold.status_code == 202
    cold_body = r_cold.json()
    assert cold_body["execution_path"] == "async_training"
    assert cold_body["device_used"] == "cpu"
    assert cold_body["device_notice"]
    task_id = cold_body["task"]["task_id"]

    # 2. Poll until completed and inspect persisted result + consensus + baseline_check
    done = _wait_task_done(client, headers, task_id)
    assert done["status"] == "completed", done
    assert done["stage"] == "completed"
    res = done["result"]
    assert res is not None
    assert res["primary_prediction"]["symbol"] == "600519.SH"
    assert res["primary_prediction"]["horizon"] == 5
    assert res["consensus"]["total_models"] == 1
    assert "beats_naive_baseline" in res["baseline_check"]

    r_art = client.get("/api/v1/prediction/artifacts", headers=headers)
    assert r_art.status_code == 200
    assert r_art.json()["count"] >= 1

    # 3. Subsequent request with weights persisted -> 200 fast_inference
    r_fast = client.post(
        "/api/v1/prediction/run",
        headers=headers,
        json={
            "symbol": "600519.SH",
            "horizon": 5,
            "mode": "recommended",
            "model_name": "ridge_linear_baseline",
            "force_retrain": False,
        },
    )
    assert r_fast.status_code == 200
    fast_body = r_fast.json()
    assert fast_body["execution_path"] == "fast_inference"
    assert fast_body["weights_trained_as_of"]
    assert fast_body["primary_prediction"]["model_name"] == "ridge_linear_baseline"
    assert fast_body["consensus"]["total_models"] == 1
    assert fast_body["baseline_check"]["mae"] is not None

    # 4. Explicit force_retrain=True forces slow async_training path (202)
    r_retrain = client.post(
        "/api/v1/prediction/run",
        headers=headers,
        json={
            "symbol": "600519.SH",
            "horizon": 5,
            "mode": "recommended",
            "model_name": "ridge_linear_baseline",
            "force_retrain": True,
        },
    )
    assert r_retrain.status_code == 202
    retrain_task_id = r_retrain.json()["task"]["task_id"]
    _wait_task_done(client, headers, retrain_task_id)


def test_compare_all_consensus_and_cooperative_cancel(
    isolated_pred_api: tuple[TestClient, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers = isolated_pred_api

    # 1. compare_all executes all 3 models & produces consensus + baseline_check
    r_cmp = client.post(
        "/api/v1/prediction/run",
        headers=headers,
        json={
            "symbol": "600519.SH",
            "horizon": 5,
            "mode": "compare_all",
            "model_name": "lightgbm_quant_model",
            "force_retrain": False,
        },
    )
    assert r_cmp.status_code == 202
    cmp_done = _wait_task_done(client, headers, r_cmp.json()["task"]["task_id"], timeout_s=30.0)
    assert cmp_done["status"] == "completed", cmp_done
    cmp_res = cmp_done["result"]
    assert cmp_res is not None
    assert cmp_res["consensus"]["total_models"] == 3
    assert len(cmp_res["model_predictions"]) == 3
    assert "summary_text" in cmp_res["consensus"]

    # 2. Nonexistent task cancel returns 404 NOT_FOUND
    r_missing = client.post("/api/v1/prediction/tasks/pred_unknown_999/cancel", headers=headers)
    assert r_missing.status_code == 404
    assert r_missing.json()["code"] == "NOT_FOUND"

    # 3. Slow controllable training task to verify cooperative cancellation
    started_ev = threading.Event()
    reg = prediction_api.get_prediction_registry()
    orig_train = reg.train_and_evaluate

    def _slow_train_stub(*args: Any, **kwargs: Any) -> Any:
        cancel_ev = kwargs.get("cancel_event")
        started_ev.set()
        for _ in range(50):
            if cancel_ev is not None and cancel_ev.is_set():
                from models.execution import PredictionCancelledError

                raise PredictionCancelledError("cancelled by test")
            time.sleep(0.05)
        return orig_train(*args, **kwargs)

    monkeypatch.setattr(reg, "train_and_evaluate", _slow_train_stub)

    r_run = client.post(
        "/api/v1/prediction/run",
        headers=headers,
        json={
            "symbol": "600519.SH",
            "horizon": 10,
            "mode": "recommended",
            "model_name": "ridge_linear_baseline",
            "force_retrain": True,
        },
    )
    assert r_run.status_code == 202
    task_id = r_run.json()["task"]["task_id"]
    assert started_ev.wait(timeout=5.0)

    r_cancel = client.post(f"/api/v1/prediction/tasks/{task_id}/cancel", headers=headers)
    assert r_cancel.status_code == 200
    cancel_body = r_cancel.json()
    assert cancel_body["cancel_requested"] is True
    assert cancel_body["status"] == "cancel_requested"

    done = _wait_task_done(client, headers, task_id)
    assert done["status"] == "cancel_requested"


# ==========================================================================
# Merged from test_ml_sse_and_artifact_prune_094.py
# ==========================================================================

def _ml_sse_and_artifact_prune_094__make_bars(
    symbol: str = "600519.SH", count: int = 180
) -> list[MarketBar]:
    rng = np.random.default_rng(9403)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 100.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0005, 0.015))
            open_p = round(max(5.0, price), 4)
            close_p = round(max(5.0, open_p * (1.0 + ret)), 4)
            high_p = round(max(open_p, close_p) * 1.01, 4)
            low_p = round(min(open_p, close_p) * 0.99, 4)
            vol = round(1_000_000.0 + float(rng.uniform(0, 200_000)), 2)
            bars.append(
                MarketBar(
                    symbol=symbol,
                    ts=cur,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.QFQ,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=close_p,
                    volume=vol,
                    amount=round(vol * close_p, 2),
                    source_id="akshare",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    checksum=f"sse_{len(bars):04d}",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


def test_ml_task_sse_streams_and_terminates_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data"
    cache_root = tmp_path / ".cache"
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_ENV", "development")
    reset_ephemeral_tokens_cache()
    reset_training_manager()
    get_settings.cache_clear()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())
    asyncio.run(
        engine.write_bars(_ml_sse_and_artifact_prune_094__make_bars("600519.SH", count=180))
    )

    orig_storage = market_api._storage_engine
    orig_exec_mgr = prediction_api._execution_manager
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    prediction_api._execution_manager = None

    try:
        with TestClient(create_app(), client=("127.0.0.1", 50000)) as client:
            token, _ = resolve_active_api_token()
            headers = {"Authorization": f"Bearer {token}"}

            # Unknown task_id returns 404 immediately
            r_missing = client.get("/api/v1/ml/tasks/trn_nonexistent/events", headers=headers)
            assert r_missing.status_code == 404

            tr = client.post(
                "/api/v1/ml/train",
                json={"symbol": "600519.SH", "horizons": [1, 5], "model_family": "ridge"},
                headers=headers,
            )
            assert tr.status_code == 202
            task_id = tr.json()["task_id"]

            frames: list[dict[str, object]] = []
            with client.stream(
                "GET", f"/api/v1/ml/tasks/{task_id}/events", headers=headers
            ) as stream_resp:
                assert stream_resp.status_code == 200
                assert "text/event-stream" in stream_resp.headers.get("content-type", "")
                for line in stream_resp.iter_lines():
                    if line.startswith("data:"):
                        frames.append(json.loads(line[5:].strip()))

            assert len(frames) >= 1
            last = frames[-1]
            assert last["task_id"] == task_id
            assert last["status"] == "completed"
            assert last["progress_pct"] == 100
            assert "current_horizon" in last
            assert "current_fold" in last
            assert "elapsed_ms" in last

            # Loopback SSE stream must remain exempt from read rate limiting even past 120 calls
            for _ in range(130):
                ok_probe = client.get(f"/api/v1/ml/tasks/{task_id}/events", headers=headers)
                assert ok_probe.status_code == 200
    finally:
        reset_training_manager()
        market_api._bars_cache.clear()
        market_api._storage_engine = orig_storage
        prediction_api._execution_manager = orig_exec_mgr
        asyncio.run(engine.close())
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()


def test_ml_models_prune_keeps_default_best_oos_and_latest_n(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data"
    cache_root = tmp_path / ".cache"
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_ENV", "development")
    reset_ephemeral_tokens_cache()
    reset_training_manager()
    get_settings.cache_clear()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())
    bars = _ml_sse_and_artifact_prune_094__make_bars("600519.SH", count=140)
    X, y, dates, feat_names = QuantFeaturePipeline(
        horizon=5, standardize=False
    ).extract_training_dataset(bars)

    orig_storage = market_api._storage_engine
    market_api._storage_engine = engine
    try:
        settings = get_settings()
        models_root = settings.models_dir
        stage_dir = models_root / ".stage_prune"
        stage_dir.mkdir(parents=True, exist_ok=True)
        adapter = create_quant_predictor("ridge", horizon=5, models_root=models_root)
        adapter.fit_and_calibrate(
            X=X,
            y=y,
            feature_names=feat_names,
            train_end=dates[-1],
            oos_y_true=y,
            oos_y_pred=y * 0.5,
        )

        # Create 6 versions of (600519.SH, ridge, 5D):
        # v0: default, v1: best OOS mae=0.001, v2..v5 newer (latest 3 -> v3,v4,v5)
        created_ids: list[str] = []
        maes = [0.05, 0.001, 0.04, 0.03, 0.025, 0.02]
        for idx in range(6):
            p = persist_quant_adapter_safely(
                adapter=adapter,
                symbol="600519.SH",
                region="CN",
                horizon=5,
                feat_names=feat_names,
                metrics={"mae": maes[idx], "dir_acc": 0.55},
                train_start=dates[0],
                train_end=dates[-1],
                staging_dir=stage_dir,
                models_root=models_root,
            )
            created_ids.append(p["model_id"])
            ts_str = f"2026-12-0{idx + 1}T00:00:00+00:00"
            asyncio.run(
                engine.sqlite.upsert_model_registry(
                    model_id=p["model_id"],
                    symbol="600519.SH",
                    model_name=p["model_name"],
                    model_version=p["model_version"],
                    horizon=5,
                    timeframe="1d",
                    artifact_path=p["artifact_path"],
                    model_family="ridge",
                    feature_schema_version=p["feature_schema_version"],
                    sha256=p["sha256"],
                    file_size_bytes=p["file_size_bytes"],
                    is_default=(idx == 0),
                    metrics_json={"mae": maes[idx], "dir_acc": 0.55},
                    status="ready",
                    created_at=ts_str,
                    updated_at=ts_str,
                )
            )

        with TestClient(create_app()) as client:
            token, _ = resolve_active_api_token()
            headers = {"Authorization": f"Bearer {token}"}
            resp = client.post(
                "/api/v1/ml/models/prune",
                json={"symbol": "600519.SH", "keep_latest": 3},
                headers=headers,
            )
            assert resp.status_code == 200
            body = resp.json()
            # v2 is older and neither default(v0), best OOS(v1), nor in latest 3 -> 1 pruned
            assert body["pruned_count"] == 1
            assert body["pruned_model_ids"] == [created_ids[2]]
            assert body["kept_count"] == 5
            assert body["freed_bytes"] > 0
            assert not (models_root / created_ids[2]).exists()
            assert (models_root / created_ids[0]).is_dir()
            assert (models_root / created_ids[1]).is_dir()
    finally:
        reset_training_manager()
        market_api._storage_engine = orig_storage
        asyncio.run(engine.close())
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()


def test_training_manager_queue_capacity_and_ttl_cleanup() -> None:
    mgr = TrainingTaskManager(max_queued_tasks=2, task_ttl_seconds=5.0)
    mgr._tasks["old_done"] = _ActiveTrainingState(
        task_id="old_done",
        symbol="600519.SH",
        horizons=[5],
        model_family="ridge",
        set_as_default=False,
        status="completed",
        created_mono=0.0,
    )
    mgr._tasks["q1"] = _ActiveTrainingState(
        task_id="q1", symbol="600519.SH", horizons=[5], model_family="ridge", set_as_default=False
    )
    mgr._tasks["q2"] = _ActiveTrainingState(
        task_id="q2", symbol="600519.SH", horizons=[5], model_family="ridge", set_as_default=False
    )
    with pytest.raises(TrainingQueueFullError):
        mgr._enforce_queue_capacity()
    assert "old_done" not in mgr._tasks


# ==========================================================================
# Merged from test_model_plane_readonly_and_unified_registry_094.py
# ==========================================================================

def _model_plane_readonly_and_unified_registry_094__make_bars(
    symbol: str = "600519.SH", count: int = 420
) -> list[MarketBar]:
    rng = np.random.default_rng(9401)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 1500.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0006, 0.014))
            open_p = round(max(10.0, price), 2)
            close_p = round(max(10.0, open_p * (1.0 + ret)), 2)
            high_p = round(max(open_p, close_p) * 1.01, 2)
            low_p = round(min(open_p, close_p) * 0.99, 2)
            vol = round(1_800_000.0 + float(rng.uniform(0.0, 400_000.0)), 2)
            bars.append(
                MarketBar(
                    symbol=symbol,
                    ts=cur,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.QFQ,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=close_p,
                    volume=vol,
                    amount=round(vol * close_p, 2),
                    source_id="akshare",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    source_interface="akshare:daily",
                    checksum=f"u094_{len(bars):04d}",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


def test_unified_29_feature_pipeline_retired_13_track() -> None:
    assert len(PIPELINE_29_NAMES) == 29
    assert FEATURE_NAMES == PIPELINE_29_NAMES
    assert FEATURE_SCHEMA_VERSION == "0.6.5.v1"

    pipe = FeaturePipeline(horizon=5, standardize=False)
    ev = WalkForwardEvaluator(min_train_size=200, test_size=40, gap_size=5, horizon=5)
    assert len(ev.pipeline.feature_names) == 29
    assert len(pipe.feature_names) == 29


def test_get_endpoints_zero_side_effects_and_unified_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data"
    cache_root = tmp_path / ".cache"
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    reset_ephemeral_tokens_cache()
    reset_training_manager()
    get_settings.cache_clear()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())
    asyncio.run(
        engine.write_bars(
            _model_plane_readonly_and_unified_registry_094__make_bars("600519.SH", count=420)
        )
    )

    orig_storage = market_api._storage_engine
    orig_exec_mgr = prediction_api._execution_manager
    market_api._storage_engine = engine
    market_api._bars_cache.clear()
    prediction_api._execution_manager = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()

    try:
        with TestClient(create_app()) as client:
            token, _ = resolve_active_api_token()
            headers = {"Authorization": f"Bearer {token}"}
            models_dir = get_settings().models_dir

            # Cold GET /walk-forward-report must NEVER train or write files/DB rows
            wf_cold = client.get(
                "/api/v1/prediction/walk-forward-report?symbol=600519.SH&horizon=5",
                headers=headers,
            )
            assert wf_cold.status_code == 200
            wf_json = wf_cold.json()
            assert wf_json["status"] == "model_missing"
            assert wf_json["requires_training"] is True
            assert wf_json["artifact_persisted"] is False
            assert wf_json["fold_count"] == 0

            # Cold GET /forecast must return read-only statistical baseline with zero side effects
            fc_cold = client.get(
                "/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_name=lightgbm_quant_model",
                headers=headers,
            )
            assert fc_cold.status_code == 200
            fc_json = fc_cold.json()
            assert fc_json["status"] == "model_missing"
            assert fc_json["requires_training"] is True
            assert fc_json["loaded_from_artifact"] is False
            assert fc_json["active_model_id"] is None
            assert fc_json["adj_type"] == "qfq"

            saved_files = (
                [p for p in models_dir.rglob("*") if p.is_file()]
                if models_dir.exists()
                else []
            )
            assert saved_files == []
            assert client.get("/api/v1/ml/models", headers=headers).json() == []

            # Explicit POST /ml/train persists unified artifact + SQLite registry row
            tr_resp = client.post(
                "/api/v1/ml/train",
                json={"symbol": "600519.SH", "horizons": [5], "model_family": "ridge"},
                headers=headers,
            )
            assert tr_resp.status_code == 202
            task_id = tr_resp.json()["task_id"]

            for _ in range(80):
                st = client.get(f"/api/v1/ml/tasks/{task_id}", headers=headers).json()
                if st["status"] in ("completed", "failed", "cancelled"):
                    assert st["status"] == "completed"
                    break
                asyncio.run(asyncio.sleep(0.05))

            ml_models: list[dict[str, Any]] = client.get(
                "/api/v1/ml/models?symbol=600519.SH", headers=headers
            ).json()
            pred_arts = client.get(
                "/api/v1/prediction/artifacts?symbol=600519.SH", headers=headers
            ).json()

            ml_ids = {m["model_id"] for m in ml_models}
            art_ids = {a["model_id"] for a in pred_arts["artifacts"]}
            assert ml_ids and ml_ids == art_ids
            first = ml_models[0]
            assert first["adj_type"] == "qfq"
            assert first["feature_schema_version"] == FEATURE_SCHEMA_VERSION
            assert first["data_snapshot_epoch"] is not None
            assert first["write_epoch"] == first["data_snapshot_epoch"]
            assert isinstance(first["oos_metrics"], dict)

            # After training, GET /forecast & GET /walk-forward-report report status="ready"
            fc_ready = client.get(
                "/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_name=ridge_linear_baseline",
                headers=headers,
            ).json()
            assert fc_ready["status"] == "ready"
            assert fc_ready["requires_training"] is False
            assert fc_ready["loaded_from_artifact"] is True

            wf_ready = client.get(
                "/api/v1/prediction/walk-forward-report?symbol=600519.SH&horizon=5&model_name=ridge_linear_baseline",
                headers=headers,
            ).json()
            assert wf_ready["status"] == "ready"
            assert wf_ready["requires_training"] is False
            assert wf_ready["fold_count"] >= 1
    finally:
        reset_training_manager()
        market_api._bars_cache.clear()
        market_api._storage_engine = orig_storage
        prediction_api._execution_manager = orig_exec_mgr
        asyncio.run(engine.close())
        reset_ephemeral_tokens_cache()
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_plugin_sdk_security_067.py
# ==========================================================================

def _sample_bars(symbol: str = "600519.SH", count: int = 160) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 100.0
    for i in range(count):
        ts = start + timedelta(days=i)
        ret = 0.001 + 0.007 * np.sin(i * 0.21) + 0.003 * np.cos(i * 0.37)
        o = round(price * (1.0 + 0.001 * np.sin(i)), 4)
        c = round(max(2.0, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(1_000_000.0 + (i % 11) * 70_000.0, 2)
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


@pytest.mark.parametrize(
    ("snippet", "expected_token"),
    [
        ("import os\nos.system('whoami')", "os.system"),
        ("import os\nos.popen('ls')", "os.popen"),
        ("from os import remove\nremove('x.txt')", "os.remove"),
        ("import subprocess\nsubprocess.run(['echo'])", "subprocess"),
        ("import shutil\nshutil.rmtree('data')", "shutil.rmtree"),
        ("import ctypes", "ctypes"),
        ("import socket", "socket"),
        ("x = eval('1+1')", "eval"),
        ("exec('print(1)')", "exec"),
        ("c = compile('x=1', '<x>', 'exec')", "compile"),
        ("m = __import__('os')", "__import__"),
        ("import importlib\nimportlib.import_module('os')", "importlib"),
    ],
)
def test_ast_auditor_rejects_dangerous_constructs(snippet: str, expected_token: str) -> None:
    source = f"""
from models.plugin_sdk import CustomPredictorPlugin, PluginMetadata, PluginPrediction
{snippet}
class BadPlugin(CustomPredictorPlugin):
    def metadata(self):
        return PluginMetadata(plugin_id="bad", display_name="Bad")
    def fit(self, panel_df, horizon):
        return {{}}
    def predict(self, panel_df, horizon):
        return PluginPrediction(point_estimate=0.0)
"""
    res = PluginASTAuditor().audit_source(source)
    assert res.passed is False
    combined = "; ".join(v.reason for v in res.violations)
    assert expected_token in combined


def test_ast_auditor_rejects_missing_base_class() -> None:
    res = PluginASTAuditor().audit_source("class PlainClass:\n    pass\n")
    assert res.passed is False
    assert "CustomPredictorPlugin" in (res.first_error or "")


def test_template_sync_and_timeout_exception_isolation(tmp_path: Path) -> None:
    custom_dir = tmp_path / "custom"
    tpl_path = ensure_example_template(custom_dir)
    assert tpl_path.is_file()

    # Preserve user edits cleanly on re-sync
    tpl_path.write_text("# user customized template\n", encoding="utf-8")
    ensure_example_template(custom_dir)
    assert tpl_path.read_text(encoding="utf-8") == "# user customized template\n"

    # Malicious plugin rejected safely without import side effect
    marker = tmp_path / "pwned_marker.txt"
    evil = custom_dir / "evil_plugin.py"
    evil.write_text(
        "import os\n"
        f"os.system('echo oops > {marker.as_posix()}')\n"
        "from models.plugin_sdk import CustomPredictorPlugin, PluginMetadata\n"
        "class Evil(CustomPredictorPlugin):\n"
        "    def metadata(self): return PluginMetadata(plugin_id='evil', display_name='Evil')\n"
        "    def fit(self, panel_df, horizon): return {}\n"
        "    def predict(self, panel_df, horizon): return {'point_estimate': 0.0}\n",
        encoding="utf-8",
    )
    scan = scan_custom_plugins(custom_dir)
    evil_rec = next(p for p in scan["plugins"] if p["plugin_id"] == "evil_plugin")
    assert evil_rec["audit_status"] == "rejected"
    assert "os.system" in str(evil_rec["rejection_reason"])
    assert not marker.exists()

    # Timeout isolation guardrail
    def _slow_op() -> float:
        time.sleep(0.5)
        return 1.0

    with pytest.raises(PluginExecutionTimeoutError):
        run_plugin_with_timeout(_slow_op, timeout_seconds=0.1, op_name="slow_test")

    # Runtime exception isolation guardrail
    def _boom() -> float:
        raise ZeroDivisionError("broken plugin math")

    with pytest.raises(PluginExecutionError, match="ZeroDivisionError"):
        run_plugin_with_timeout(_boom, timeout_seconds=1.0, op_name="err_test")


def test_example_template_scan_train_and_arena_integration(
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
            await eng.write_bars(_sample_bars("600519.SH", count=160))
            await eng.write_bars(_sample_bars("000300.SH", count=160))
        finally:
            await eng.close()

    asyncio.run(_seed())

    try:
        from api.app import create_app

        app = create_app()
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            # First scan syncs template; copying .template -> .py enables plugin cleanly
            res0 = client.post("/api/v1/ml/plugins/scan")
            assert res0.status_code == 200
            tpl = Path(res0.json()["template_file"])
            assert tpl.is_file()

            active_py = tpl.parent / "example_momentum_plugin.py"
            active_py.write_text(tpl.read_text(encoding="utf-8"), encoding="utf-8")

            # Also drop an AST-rejected plugin to confirm mixed scan telemetry
            bad_py = tpl.parent / "malicious_test.py"
            bad_py.write_text("import subprocess\n", encoding="utf-8")

            scan = client.post("/api/v1/ml/plugins/scan").json()
            assert scan["verified_count"] >= 1
            assert scan["rejected_count"] >= 1
            plg_ok = next(
                p for p in scan["plugins"] if p["plugin_id"] == "example_momentum_plugin"
            )
            assert plg_ok["audit_status"] == "verified"

            # Zero-trust enforcement (v0.11.1 ML-01): pin plugin SHA-256 before loading/running
            trust_resp = client.post("/api/v1/ml/plugins/example_momentum_plugin/trust")
            assert trust_resp.status_code == 200
            assert trust_resp.json()["trust_status"] == "trusted"

            # Direct adapter resolution sanity check
            adapter = resolve_custom_predictor(
                "custom:example_momentum_plugin",
                custom_dir=tpl.parent,
                horizon=5,
            )
            assert adapter.model_family == "custom:example_momentum_plugin"

            # Enter same-footprint Walk-Forward Arena against built-ins & ensemble
            ar = client.post(
                "/api/v1/ml/arena/run",
                json={
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "families": [
                        "ridge",
                        "ets_arima",
                        "custom:example_momentum_plugin",
                        "ensemble_quant_model",
                    ],
                    "set_champion_default": False,
                },
            )
            assert ar.status_code == 202
            tid = ar.json()["task_id"]

            deadline = time.monotonic() + 90.0
            snap = None
            while time.monotonic() < deadline:
                snap = client.get(f"/api/v1/ml/tasks/{tid}").json()
                if snap["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            assert snap is not None and snap["status"] == "completed", snap

            lb = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5").json()
            assert lb["identical_oos_verified"] is True
            rows = lb["leaderboard"]
            cust_row = next(
                r for r in rows if r["model_family"] == "custom:example_momentum_plugin"
            )
            assert cust_row["oos_dates_hash"] == lb["oos_dates_hash"]

            # Inference endpoint serves SHA-256 verified custom plugin forecast
            fc = client.get(
                f"/api/v1/prediction/forecast?symbol=600519.SH"
                f"&horizon=5&model_id={cust_row['model_id']}"
            )
            assert fc.status_code == 200
            fc_json = fc.json()
            assert fc_json["model_family"] == "custom:example_momentum_plugin"
            assert fc_json["plugin_id"] == "example_momentum_plugin"
            assert len(fc_json["point_curve"]) == 5
    finally:
        reset_training_manager()
        market_api._storage_engine = None
        prediction_api._registries.clear()
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_training_acceleration_and_executors_094.py
# ==========================================================================

def _training_acceleration_and_executors_094__make_bars(
    symbol: str = "600519.SH", count: int = 360
) -> list[MarketBar]:
    rng = np.random.default_rng(9402)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 100.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0005, 0.015))
            open_p = round(max(5.0, price), 4)
            close_p = round(max(5.0, open_p * (1.0 + ret)), 4)
            high_p = round(max(open_p, close_p) * 1.01, 4)
            low_p = round(min(open_p, close_p) * 0.99, 4)
            vol = round(1_000_000.0 + float(rng.uniform(0, 200_000)), 2)
            bars.append(
                MarketBar(
                    symbol=symbol,
                    ts=cur,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.QFQ,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=close_p,
                    volume=vol,
                    amount=round(vol * close_p, 2),
                    source_id="akshare",
                    data_origin=DataOrigin.REAL_PROVIDER,
                    checksum=f"acc_{len(bars):04d}",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


def test_shared_multi_horizon_feature_panel_parity() -> None:
    bars = _training_acceleration_and_executors_094__make_bars("600519.SH", count=180)
    panel_df = QuantFeaturePipeline._bars_to_panel(bars)
    shared_df, _ = extract_shared_feature_panel(panel_df, benchmark_df=None)

    for h in (1, 5, 10, 20):
        X_sh, y_sh, d_sh, _ = _slice_horizon_dataset_from_panel(shared_df, horizon=h)
        X_ref, y_ref, d_ref, _ = QuantFeaturePipeline(
            horizon=h, standardize=False
        ).extract_training_dataset(panel_df)
        assert d_sh == d_ref
        assert np.allclose(X_sh, X_ref, atol=1e-12)
        assert np.allclose(y_sh, y_ref, atol=1e-12)


def test_vectorized_predict_batch_matches_row_by_row_and_evaluator() -> None:
    bars = _training_acceleration_and_executors_094__make_bars("600519.SH", count=340)
    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_tr, y_tr = X[:220], y[:220]
    X_te = X[220:260]
    te_dates = dates[220:260]

    for model in (
        NaiveBaselinePredictor(horizon=5),
        MovingAverageLinearPredictor(horizon=5),
        LightGBMPredictor(horizon=5, n_estimators=20),
    ):
        model.set_feature_names(feat_names)
        model.fit(X_tr, y_tr, train_end=dates[219])
        bp, bl80, bh80, bl95, bh95 = model.predict_batch(X_te, horizon=5)
        for i in range(len(X_te)):
            out = model.predict(
                X_te[i : i + 1], as_of=te_dates[i], horizon=5, timeframe=Timeframe.D1
            )
            assert bp[i] == pytest.approx(float(out["point_estimate"]), abs=1e-5)
            assert bl80[i] == pytest.approx(float(out["lower_bound"]), abs=1e-5)
            assert bh80[i] == pytest.approx(float(out["upper_bound"]), abs=1e-5)
            assert bl95[i] == pytest.approx(float(out["lower_bound_95"]), abs=1e-5)
            assert bh95[i] == pytest.approx(float(out["upper_bound_95"]), abs=1e-5)

    ev = WalkForwardEvaluator(min_train_size=180, test_size=40, gap_size=5, horizon=5)
    summary, detail = ev.evaluate_model_detailed(
        MovingAverageLinearPredictor(horizon=5), bars, symbol="600519.SH"
    )
    assert summary.fold_count >= 1
    assert detail.valid_test_samples >= 20


def test_physical_executor_split_prevents_training_from_blocking_inference() -> None:
    execs = get_runtime_executors()
    execs.ensure_initialized()
    assert execs.inference_executor is not execs.training_executor

    mgr = PredictionExecutionManager(max_concurrency=2, training_concurrency=1, timeout_seconds=5.0)
    gate = threading.Event()
    started = threading.Event()

    def _heavy_train(cancel_event: threading.Event | None = None) -> str:
        _ = cancel_event
        started.set()
        gate.wait(timeout=2.0)
        return "trained"

    async def _scenario() -> tuple[str, str]:
        train_task = asyncio.create_task(
            mgr.run_offloaded(_heavy_train, pool="training", acquire_wait_seconds=0.05)
        )
        while not started.is_set():
            await asyncio.sleep(0.01)

        t0 = time.perf_counter()
        fast_out = await mgr.run_offloaded(
            lambda: "fast_ok", pool="inference", acquire_wait_seconds=0.05
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 400.0
        gate.set()
        tr_out = await train_task
        return fast_out, tr_out

    try:
        fast_res, train_res = asyncio.run(_scenario())
        assert fast_res == "fast_ok"
        assert train_res == "trained"
    finally:
        mgr.shutdown(wait=False)


def test_warm_artifact_cache_hits_and_detects_tamper(tmp_path: Path) -> None:
    from models.arena import persist_quant_adapter_safely
    from models.predictors.factory import create_quant_predictor

    invalidate_artifact_cache()
    bars = _training_acceleration_and_executors_094__make_bars("600519.SH", count=160)
    X, y, dates, feat_names = QuantFeaturePipeline(
        horizon=5, standardize=False
    ).extract_training_dataset(bars)
    adapter = create_quant_predictor("ridge", horizon=5, models_root=tmp_path)
    adapter.fit_and_calibrate(
        X=X, y=y, feature_names=feat_names, train_end=dates[-1], oos_y_true=y, oos_y_pred=y * 0.5
    )
    stage_dir = tmp_path / ".stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    persisted = persist_quant_adapter_safely(
        adapter=adapter,
        symbol="600519.SH",
        region="CN",
        horizon=5,
        feat_names=feat_names,
        metrics={"mae": 0.01, "dir_acc": 0.55},
        train_start=dates[0],
        train_end=dates[-1],
        staging_dir=stage_dir,
        models_root=tmp_path,
    )

    art_dir = Path(persisted["artifact_path"])
    before = get_artifact_cache_stats()
    entry = {
        "model_id": persisted["model_id"],
        "model_family": "ridge",
        "model_version": persisted["model_version"],
        "sha256": persisted["sha256"],
        "created_at": persisted["created_at"],
    }
    first = _load_verified_artifact_cached(
        model_id=persisted["model_id"],
        art_dir=art_dir,
        models_root=tmp_path,
        entry=entry,
        horizon=5,
    )
    second = _load_verified_artifact_cached(
        model_id=persisted["model_id"],
        art_dir=art_dir,
        models_root=tmp_path,
        entry=entry,
        horizon=5,
    )
    assert first is not None and second is not None
    after = get_artifact_cache_stats()
    assert after["hits"] >= before["hits"] + 1

    # Tamper weight file on disk -> mtime_ns/size mismatch bypasses warm cache & catches bad SHA-256
    primary_file = Path(persisted["primary_artifact"])
    atomic_write_text(primary_file, '{"tampered": true}', allowed_root=art_dir)
    with pytest.raises(ModelIntegrityError):
        _load_verified_artifact_cached(
            model_id=persisted["model_id"],
            art_dir=art_dir,
            models_root=tmp_path,
            entry=entry,
            horizon=5,
        )


def test_portfolio_health_brief_shares_benchmark_lookup_across_holdings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from config import get_settings

    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")

    async def _run() -> int:
        await engine.initialise()
        try:
            bars_a = _training_acceleration_and_executors_094__make_bars("600519.SH", count=140)
            bars_b = _training_acceleration_and_executors_094__make_bars("000858.SZ", count=140)
            bars_idx = _training_acceleration_and_executors_094__make_bars("000300.SH", count=140)
            await engine.write_bars(bars_a)
            await engine.write_bars(bars_b)
            await engine.write_bars(bars_idx)

            models_root = get_settings().models_dir
            stage_dir = models_root / ".stage_bench"
            stage_dir.mkdir(parents=True, exist_ok=True)
            for sym, b_list in (("600519.SH", bars_a), ("000858.SZ", bars_b)):
                X, y, dates, fnames = QuantFeaturePipeline(
                    horizon=5, standardize=False
                ).extract_training_dataset(b_list)
                adapter = create_quant_predictor("ridge", horizon=5, models_root=models_root)
                adapter.fit_and_calibrate(
                    X=X,
                    y=y,
                    feature_names=fnames,
                    train_end=dates[-1],
                    oos_y_true=y,
                    oos_y_pred=y * 0.5,
                )
                persisted = persist_quant_adapter_safely(
                    adapter=adapter,
                    symbol=sym,
                    region="CN",
                    horizon=5,
                    feat_names=fnames,
                    metrics={"mae": 0.01},
                    train_start=dates[0],
                    train_end=dates[-1],
                    staging_dir=stage_dir,
                    models_root=models_root,
                )
                await engine.sqlite.upsert_model_registry(
                    model_id=persisted["model_id"],
                    symbol=sym,
                    model_name=persisted["model_name"],
                    model_version=persisted["model_version"],
                    horizon=5,
                    timeframe="1d",
                    artifact_path=persisted["artifact_path"],
                    model_family="ridge",
                    feature_schema_version=persisted["feature_schema_version"],
                    sha256=persisted["sha256"],
                    file_size_bytes=persisted["file_size_bytes"],
                    is_default=True,
                    metrics_json={"mae": 0.01},
                    status="ready",
                    created_at=persisted["created_at"],
                )

            bench_reads = 0
            orig_aread = engine.aread_panel

            async def _spy_aread_panel(**kwargs: Any) -> Any:
                nonlocal bench_reads
                if kwargs.get("symbols") == ["000300.SH"]:
                    bench_reads += 1
                return await orig_aread(**kwargs)

            monkeypatch.setattr(engine, "aread_panel", _spy_aread_panel)

            shared_cache: dict[str, Any] = {}
            p1 = await predict_with_registered_model(
                storage=engine,
                symbol="600519.SH",
                horizon=5,
                bars=bars_a,
                requested_model="ridge",
                benchmark_cache=shared_cache,
            )
            p2 = await predict_with_registered_model(
                storage=engine,
                symbol="000858.SZ",
                horizon=5,
                bars=bars_b,
                requested_model="ridge",
                benchmark_cache=shared_cache,
            )
            assert p1 is not None and p2 is not None

            brief_engine = PortfolioHealthBriefEngine()
            d1, _ = await brief_engine._collect_symbol_forecast(
                storage=engine, symbol="600519.SH", language="zh-CN", benchmark_cache=shared_cache
            )
            assert d1 != "no_forecast_data"
            return bench_reads
        finally:
            await engine.close()
            get_settings.cache_clear()

    # 3 inferences across 2 CN holdings read benchmark panel 000300.SH only ONCE
    assert asyncio.run(_run()) == 1


# ==========================================================================
# Merged from test_training_scheduler_and_registry_065.py
# ==========================================================================

def _make_daily_bars(symbol: str, count: int = 160, base_price: float = 120.0) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = base_price
    for i in range(count):
        ts = start + timedelta(days=i)
        ret = 0.0015 + 0.006 * np.sin(i * 0.23) + 0.002 * np.cos(i * 0.41)
        open_p = round(price * (1.0 + 0.001 * np.sin(i)), 4)
        close_p = round(max(2.0, price * (1.0 + ret)), 4)
        high_p = round(max(open_p, close_p) * 1.012, 4)
        low_p = round(min(open_p, close_p) * 0.988, 4)
        vol = round(1_200_000.0 + (i % 9) * 90_000.0, 2)
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.D1,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=vol,
                amount=round(vol * close_p, 2),
                source_id="test",
            )
        )
        price = close_p
    return bars


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    reset_training_manager()

    import api.v1.market as market_api
    import api.v1.prediction as prediction_api

    market_api._storage_engine = None
    market_api._bars_cache.clear()
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None
    yield data_root

    reset_training_manager()
    market_api._storage_engine = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None
    get_settings.cache_clear()


def _training_scheduler_and_registry_065__seed_bars(
    data_root: Path, symbol: str, count: int, bench_symbol: str | None = None
) -> None:
    async def _run() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            await eng.write_bars(_make_daily_bars(symbol, count=count))
            if bench_symbol:
                await eng.write_bars(_make_daily_bars(bench_symbol, count=count, base_price=3500.0))
        finally:
            await eng.close()

    asyncio.run(_run())


def _wait_terminal(client: TestClient, task_id: str, timeout_sec: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/ml/tasks/{task_id}")
        assert res.status_code == 200
        payload = res.json()
        if payload["status"] in ("completed", "failed", "cancelled"):
            return payload
        time.sleep(0.1)
    raise AssertionError(f"Training task {task_id} timed out.")


def test_ml_train_rejects_under_95_bars_with_422(isolated_env: Path) -> None:
    _training_scheduler_and_registry_065__seed_bars(isolated_env, "600519.SH", count=80)
    from api.app import create_app

    app = create_app()
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ml/train",
            json={"symbol": "600519.SH", "horizons": [5], "model_family": "lgbm"},
        )
        assert resp.status_code == 422
        assert "95" in resp.json()["detail"]


def test_full_local_training_registry_promotion_inference_and_delete(isolated_env: Path) -> None:
    _training_scheduler_and_registry_065__seed_bars(
        isolated_env, "600519.SH", count=160, bench_symbol="000300.SH"
    )
    from api.app import create_app

    app = create_app()
    with TestClient(app) as client:
        # 1. Enqueue LightGBM training for 1D & 5D
        res_lgb = client.post(
            "/api/v1/ml/train",
            json={"symbol": "600519.SH", "horizons": [1, 5], "model_family": "lgbm"},
        )
        assert res_lgb.status_code == 202
        task_lgb = _wait_terminal(client, res_lgb.json()["task_id"])
        assert task_lgb["status"] == "completed", task_lgb.get("error")
        assert task_lgb["progress_pct"] == 100
        for stage_key in (
            "feature_build",
            "walk_forward_split",
            "model_fit",
            "oos_calibration",
            "persist_and_register",
        ):
            assert stage_key in task_lgb["stage_timings"]

        # 2. Verify zero pickle files in data/models and valid manifest + SHA-256
        models_dir = isolated_env / "models"
        assert models_dir.is_dir()
        assert list(models_dir.rglob("*.pkl")) == []
        assert list(models_dir.rglob("*.pickle")) == []

        # 3. Enqueue Ridge training for h=5 (`set_as_default=False` keeps LightGBM active)
        res_ridge = client.post(
            "/api/v1/ml/train",
            json={
                "symbol": "600519.SH",
                "horizons": [5],
                "model_family": "ridge",
                "set_as_default": False,
            },
        )
        assert res_ridge.status_code == 202
        task_ridge = _wait_terminal(client, res_ridge.json()["task_id"])
        assert task_ridge["status"] == "completed", task_ridge.get("error")

        # 4. List models via /api/v1/ml/models
        list_resp = client.get("/api/v1/ml/models?symbol=600519.SH")
        assert list_resp.status_code == 200
        models = list_resp.json()
        assert len(models) == 3  # lightgbm h1, lightgbm h5, ridge h5
        lgb_h5 = next(
            m
            for m in models
            if m["horizon"] == 5 and m["model_family"] in ("lgbm", "lightgbm")
        )
        ridge_h5 = next(m for m in models if m["horizon"] == 5 and m["model_family"] == "ridge")
        assert lgb_h5["is_default"] is True
        assert ridge_h5["is_default"] is False
        assert len(lgb_h5["sha256"]) == 64
        assert "dir_acc" in lgb_h5["metrics_json"]
        assert "ic" in lgb_h5["metrics_json"]

        # 5. Forecast prefers active default model (`lgb_h5`)
        fc1 = client.get("/api/v1/prediction/forecast?symbol=600519.SH&horizon=5")
        assert fc1.status_code == 200
        fc1_json = fc1.json()
        assert fc1_json["active_model_id"] == lgb_h5["model_id"]
        assert fc1_json["model_family"] in ("lgbm", "lightgbm")
        assert fc1_json["loaded_from_artifact"] is True

        # 6. /api/v1/prediction/run also uses default registered artifact (respect 1s CD)
        time.sleep(1.05)
        run1 = client.post(
            "/api/v1/prediction/run",
            json={"symbol": "600519.SH", "horizon": 5, "timeframe": "1d"},
        )
        assert run1.status_code == 200
        assert run1.json()["execution_path"] == "fast_inference"
        assert run1.json()["primary_prediction"]["active_model_id"] == lgb_h5["model_id"]

        # 7. PATCH promotes ridge_h5 as active default and switches prediction output
        patch_resp = client.patch(
            f"/api/v1/ml/models/{ridge_h5['model_id']}",
            json={"is_default": True},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_default"] is True

        time.sleep(1.05)
        fc2 = client.get("/api/v1/prediction/forecast?symbol=600519.SH&horizon=5")
        assert fc2.status_code == 200
        assert fc2.json()["active_model_id"] == ridge_h5["model_id"]
        assert fc2.json()["model_family"] == "ridge"

        # 8. Tamper SHA-256 on disk -> prediction safely refuses corrupted artifact & falls back
        ridge_dir = Path(ridge_h5["artifact_path"])
        primary_json = next(ridge_dir.glob("ridge_linear_baseline_*.json"))
        atomic_write_text(primary_json, '{"tampered": true}', allowed_root=ridge_dir)
        time.sleep(1.05)
        fc_tampered = client.get(
            "/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_name=ridge_linear_baseline"
        )
        assert fc_tampered.status_code == 200
        assert fc_tampered.json()["active_model_id"] is None

        # 9. DELETE removes SQLite row & purges disk folder
        del_resp = client.delete(f"/api/v1/ml/models/{ridge_h5['model_id']}")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True
        assert not ridge_dir.exists()

        # 10. Status reflects updated count
        st_resp = client.get("/api/v1/ml/status")
        assert st_resp.status_code == 200
        assert st_resp.json()["status"] == "active"
        assert st_resp.json()["registered_models"] == 2


@pytest.mark.asyncio
async def test_training_queue_cancel_and_cleanup(isolated_env: Path) -> None:
    eng = CompositeStorageEngine(data_root=isolated_env)
    await eng.initialise()
    try:
        await eng.write_bars(_make_daily_bars("600519.SH", count=140))
        mgr = TrainingTaskManager(settings=get_settings())
        assert mgr.max_concurrent == 1

        t1 = await mgr.submit_training(
            storage=eng, symbol="600519.SH", horizons=[1, 5, 20], model_family="lgbm"
        )
        t2 = await mgr.submit_training(
            storage=eng, symbol="600519.SH", horizons=[5], model_family="ridge"
        )
        # Second queued task can be cancelled immediately without leaving partial staging artifacts
        cancelled = await mgr.cancel_task(eng, t2["task_id"])
        assert cancelled is not None
        assert cancelled["status"] == "cancelled"

        # Wait for t1 completion cleanly
        for _ in range(100):
            cur = await mgr.get_task(eng, t1["task_id"])
            if cur and cur["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)

        t1_done = await mgr.get_task(eng, t1["task_id"])
        assert t1_done is not None and t1_done["status"] == "completed"
        staging_leftovers = list(get_settings().models_dir.glob(".staging_*"))
        assert staging_leftovers == []
    finally:
        await eng.close()


# ==========================================================================
# Merged from test_v0104_ml_vault_and_benchmarks.py
# ==========================================================================

def test_shared_json_payload_helpers_roundtrip(tmp_path: Path) -> None:
    fname = save_json_payload(tmp_path, "model.json", {"alpha": 0.5, "names": ["a", "b"]})
    assert fname == "model.json"
    loaded = load_json_payload(tmp_path, fname)
    assert loaded == {"alpha": 0.5, "names": ["a", "b"]}


def test_default_region_benchmark_map() -> None:
    assert get_default_benchmark_symbol("CN") == "000001.SH"
    assert get_default_benchmark_symbol("CN_A") == "000001.SH"
    assert get_default_benchmark_symbol("HK") == "HSI.HK"
    assert get_default_benchmark_symbol("CN_HK") == "HSI.HK"
    assert get_default_benchmark_symbol("US") == "SPX.US"
    assert get_default_benchmark_symbol("TW") == "TWII.TW"
    assert get_default_benchmark_symbol("JP") == "N225.JP"
    assert get_default_benchmark_symbol("KR") == "KS11.KR"


def test_legacy_plaintext_llm_and_news_secrets_auto_migrate_to_vault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_secret_vault_cache()
    settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
    monkeypatch.setattr("core.secret_vault.get_settings", lambda: settings)

    # 1. Seed legacy plaintext LLM config
    llm_path = get_llm_gateway_config_path(settings)
    llm_path.parent.mkdir(parents=True, exist_ok=True)
    llm_path.write_text(
        json.dumps(
            {
                "provider_type": "cloud",
                "provider_preset": "deepseek",
                "enabled": True,
                "api_key": "sk-legacy-primary-key-1234",
                "fallback_enabled": True,
                "fallback_api_key": "sk-legacy-fallback-key-5678",
            }
        ),
        encoding="utf-8",
    )

    llm_store = load_llm_gateway_store(settings)
    assert llm_store.api_key == "sk-legacy-primary-key-1234"
    assert llm_store.fallback_api_key == "sk-legacy-fallback-key-5678"
    assert resolve_llm_api_key(settings) == ("sk-legacy-primary-key-1234", "local_store")
    assert resolve_llm_fallback_api_key(settings) == ("sk-legacy-fallback-key-5678", "local_store")
    llm_disk = llm_path.read_text(encoding="utf-8")
    assert "sk-legacy-primary-key-1234" not in llm_disk
    assert "sk-legacy-fallback-key-5678" not in llm_disk
    assert "$vault_ref" in llm_disk

    # 2. Seed legacy plaintext News provider config
    news_path = get_news_providers_config_path(settings)
    news_path.write_text(
        json.dumps(
            {
                "providers": {
                    "finnhub": {"enabled": True, "api_key": "fh_legacy_plain_9988"},
                },
                "retention_days": 60,
            }
        ),
        encoding="utf-8",
    )
    news_store = load_news_providers_store(settings)
    assert news_store.providers["finnhub"].api_key == "fh_legacy_plain_9988"
    assert resolve_provider_api_key("finnhub", settings) == ("fh_legacy_plain_9988", "local_store")
    news_disk = news_path.read_text(encoding="utf-8")
    assert "fh_legacy_plain_9988" not in news_disk
    assert "$vault_ref" in news_disk

    reset_secret_vault_cache()


@pytest.mark.asyncio
async def test_training_manager_persist_state_logs_warning_on_failure(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
    mgr = TrainingTaskManager(settings=settings)
    storage = MagicMock()
    storage.sqlite.upsert_ml_training_task = AsyncMock(side_effect=RuntimeError("disk full"))
    state = _ActiveTrainingState(
        task_id="trn_test_warn",
        symbol="600519.SH",
        horizons=[5],
        model_family="ridge",
        set_as_default=False,
    )
    with caplog.at_level(logging.WARNING, logger="ml_training_manager"):
        await mgr._persist_state(storage, state)
    assert mgr.persist_failures == 1
    assert "Failed to persist ML training task state" in caplog.text


def test_global_prediction_exception_handlers() -> None:
    app: FastAPI = create_app()

    @app.get("/_test/timeout")
    def _boom_timeout() -> None:
        raise PredictionExecutionTimeoutError("took too long")

    @app.get("/_test/busy")
    def _boom_busy() -> None:
        raise PredictionPoolExhaustedError("pool full")

    @app.get("/_test/integrity")
    def _boom_integrity() -> None:
        raise ModelIntegrityError("sha256 mismatch")

    client = TestClient(app, raise_server_exceptions=False)
    r1 = client.get("/_test/timeout")
    assert r1.status_code == 504
    assert r1.json()["code"] == "PREDICTION_TIMEOUT"

    r2 = client.get("/_test/busy")
    assert r2.status_code == 503
    assert r2.json()["code"] == "PREDICTION_POOL_BUSY"
    assert r2.headers.get("retry-after") == "2"

    r3 = client.get("/_test/integrity")
    assert r3.status_code == 500
    assert "sha256" in r3.json()["detail"].lower()


@pytest.mark.asyncio
async def test_market_stream_hub_emits_system_status_frame() -> None:
    hub = MarketStreamHub()
    sub = hub.subscribe(
        watch_symbols=[],
        include_indices=False,
        include_alerts=False,
        interval_sec=5.0,
        storage=MagicMock(),
        quote_collector=AsyncMock(return_value=[]),
        indices_summary_fn=AsyncMock(return_value={}),
    )
    try:
        await hub.collect_once()
        event_name, payload = sub.queue.get_nowait()
        assert event_name == "system_status"
        assert payload["status"] == "live"
        assert "version" in payload
        assert isinstance(payload["error_count"], int)
    finally:
        hub.unsubscribe(sub)
        await hub.shutdown()

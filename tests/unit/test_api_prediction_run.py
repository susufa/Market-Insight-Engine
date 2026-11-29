"""
tests/unit/test_api_prediction_run.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for Step 8 unified one-click prediction & cooperative cancellation:
- POST /api/v1/prediction/run (auth 401, cold-start 202 async training,
  fast-path 200 inference with weights_trained_as_of, force_retrain=True 202,
  GPU fallback notice, compare_all consensus & baseline_check)
- POST /api/v1/prediction/tasks/{task_id}/cancel (cooperative cancel & 404)
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine

_TEST_TOKEN = "step8_prediction_run_bearer_token_1234567890"


def _seed_bars(symbol: str = "600519.SH", count: int = 420) -> list[MarketBar]:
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
    asyncio.run(engine.write_bars(_seed_bars("600519.SH", count=420)))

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


def test_prediction_run_and_cancel_require_auth(
    isolated_pred_api: tuple[TestClient, dict[str, str]],
) -> None:
    client, _headers = isolated_pred_api

    r_run = client.post("/api/v1/prediction/run", json={"symbol": "600519.SH"})
    assert r_run.status_code == 401
    assert r_run.json()["code"] == "AUTH_REQUIRED"

    r_cancel = client.post("/api/v1/prediction/tasks/pred_missing123/cancel")
    assert r_cancel.status_code == 401
    assert r_cancel.json()["code"] == "AUTH_REQUIRED"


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

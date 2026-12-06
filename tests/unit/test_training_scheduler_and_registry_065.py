"""
tests/unit/test_training_scheduler_and_registry_065.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
End-to-end offline tests for single-concurrency `TrainingTaskManager`, `/api/v1/ml/*`,
SQLite V6 `model_registry` CRUD, SHA-256 verification, cancellation cleanup,
and registry-backed inference integration in `/api/v1/prediction/*`.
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
from models.artifact_security import atomic_write_text
from models.training_manager import TrainingTaskManager, reset_training_manager
from storage.composite_engine import CompositeStorageEngine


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


def _seed_bars(data_root: Path, symbol: str, count: int, bench_symbol: str | None = None) -> None:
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
    _seed_bars(isolated_env, "600519.SH", count=80)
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
    _seed_bars(isolated_env, "600519.SH", count=160, bench_symbol="000300.SH")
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

"""
tests/unit/test_forecast_1d_horizon_072.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
End-to-end tests confirming `horizon=1` (`1D`) short-horizon prediction across
baseline fallback (`ModelRegistry.forecast`), registered trained inference,
monotonic 80%/95% curve outputs, and `/api/v1/prediction/forecast` + `/ml/train`.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from api.app import create_app
from config import get_settings
from core.entities import AssetType, DataOrigin, Market, MarketBar, Security, Timeframe
from models.training_manager import (
    TrainingTaskManager,
    predict_with_registered_model,
    reset_training_manager,
)


def _make_daily_bars(symbol: str = "600519.SH", count: int = 180) -> list[MarketBar]:
    start = datetime(2026, 4, 1, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 1500.0
    for idx in range(count):
        ts = start + timedelta(days=idx)
        delta = 4.0 * ((idx % 5) - 2) + 1.1
        open_p = round(price, 2)
        close_p = round(max(100.0, price + delta), 2)
        high_p = round(max(open_p, close_p) + 6.5, 2)
        low_p = round(min(open_p, close_p) - 5.5, 2)
        vol = 120000.0 + idx * 500.0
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
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
            )
        )
        price = close_p
    return bars


async def _seed_and_train_1d_model(bars: list[MarketBar]) -> dict[str, object] | None:
    engine = await market_api.get_storage()
    try:
        await engine.sqlite.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="贵州茅台",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    region="CN",
                    exchange="SSE",
                    currency="CNY",
                ),
                Security(
                    symbol="000001.SZ",
                    name="平安银行",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    region="CN",
                    exchange="SZSE",
                    currency="CNY",
                ),
            ]
        )
        await engine.write_bars(bars)
        await engine.write_bars(_make_daily_bars("000001.SZ", 160))

        mgr = TrainingTaskManager()
        try:
            await mgr.submit_training(
                storage=engine,
                symbol="600519.SH",
                horizons=[1],
                model_family="ridge",
                set_as_default=True,
            )
            for _ in range(120):
                tasks = await engine.sqlite.list_ml_training_tasks(limit=5)
                if tasks and tasks[0]["status"] in ("completed", "failed"):
                    assert tasks[0]["status"] == "completed"
                    break
                await asyncio.sleep(0.1)
        finally:
            mgr.shutdown()

        return await predict_with_registered_model(
            storage=engine,
            symbol="600519.SH",
            horizon=1,
            bars=bars,
            requested_model="ridge_linear_baseline",
        )
    finally:
        reset_training_manager()
        await engine.close()
        market_api._storage_engine = None


def test_1d_forecast_baseline_and_registered_model_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    market_api._storage_engine = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()

    bars = _make_daily_bars("600519.SH", 240)
    reg_pred = asyncio.run(_seed_and_train_1d_model(bars))
    assert reg_pred is not None
    assert len(reg_pred["point_curve"]) == 1  # type: ignore[arg-type]

    app = create_app()
    with TestClient(app) as client:
        # 1. Registered 1D model path via /forecast
        f_resp = client.get(
            "/api/v1/prediction/forecast",
            params={
                "symbol": "600519.SH",
                "horizon": 1,
                "model_name": "ridge_linear_baseline",
            },
        )
        assert f_resp.status_code == 200
        f_data = f_resp.json()
        assert f_data["horizon"] == 1
        assert f_data["loaded_from_artifact"] is True
        assert len(f_data["point_curve"]) == 1
        assert (
            f_data["band_95_lower"][0]
            <= f_data["band_80_lower"][0]
            <= f_data["point_curve"][0]
            <= f_data["band_80_upper"][0]
            <= f_data["band_95_upper"][0]
        )

        # 2. Untrained baseline fallback path via /forecast (after 1s prediction cooldown)
        time.sleep(1.15)
        b_resp = client.get(
            "/api/v1/prediction/forecast",
            params={
                "symbol": "000001.SZ",
                "horizon": 1,
                "model_name": "naive_drift_baseline",
            },
        )
        assert b_resp.status_code == 200
        b_data = b_resp.json()
        assert b_data["horizon"] == 1
        assert b_data["loaded_from_artifact"] is False
        assert len(b_data["point_curve"]) == 1
        assert (
            b_data["band_95_lower"][0]
            <= b_data["band_80_lower"][0]
            <= b_data["point_curve"][0]
            <= b_data["band_80_upper"][0]
            <= b_data["band_95_upper"][0]
        )

        # 3. Fast inference /prediction/run path for horizon=1
        time.sleep(1.15)
        run_resp = client.post(
            "/api/v1/prediction/run",
            json={
                "symbol": "600519.SH",
                "horizon": 1,
                "model_name": "ridge_linear_baseline",
                "mode": "recommended",
                "force_retrain": False,
            },
        )
        assert run_resp.status_code == 200
        run_data = run_resp.json()
        assert run_data["horizon"] == 1
        p = run_data["primary_prediction"]
        assert len(p["point_curve"]) == 1
        assert (
            p["band_95_lower"][0]
            <= p["band_80_lower"][0]
            <= p["point_curve"][0]
            <= p["band_80_upper"][0]
            <= p["band_95_upper"][0]
        )

"""
tests/unit/test_api_prediction.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for the FastAPI prediction and walk-forward verification endpoints.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from config.settings import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from storage.composite_engine import CompositeStorageEngine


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
    resp = client.get(
        "/api/v1/prediction/walk-forward-report?symbol=600519.SH&horizon=5",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()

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

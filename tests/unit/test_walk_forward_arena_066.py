"""
tests/unit/test_walk_forward_arena_066.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic offline integration tests for same-footprint `WalkForwardArena` (`0.6.6`),
SQLite Schema V7 `ml_arena_runs`, `/api/v1/ml/arena/{run,leaderboard,export}`,
and model_id / model_family switching in `/api/v1/prediction/*`.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import get_settings
from core.entities import MarketBar, Timeframe
from models.training_manager import reset_training_manager
from storage.composite_engine import CompositeStorageEngine


def _make_daily_bars(symbol: str, count: int = 180, base_price: float = 100.0) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = base_price
    for i in range(count):
        ts = start + timedelta(days=i)
        ret = 0.0012 + 0.007 * np.sin(i * 0.19) + 0.003 * np.cos(i * 0.43)
        o = round(price * (1.0 + 0.001 * np.cos(i)), 4)
        c = round(max(2.0, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(1_200_000.0 + (i % 13) * 80_000.0, 2)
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


@pytest.fixture
def arena_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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


def _seed_bars(data_root: Path, symbol: str, count: int, bench_symbol: str) -> None:
    async def _run() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            await eng.write_bars(_make_daily_bars(symbol, count=count, base_price=150.0))
            await eng.write_bars(_make_daily_bars(bench_symbol, count=count, base_price=3400.0))
        finally:
            await eng.close()

    asyncio.run(_run())


def test_walk_forward_arena_six_families_export_and_forecast_switch(arena_env: Path) -> None:
    _seed_bars(arena_env, "600519.SH", count=180, bench_symbol="000300.SH")
    from api.app import create_app

    app = create_app()
    with TestClient(app) as client:
        # Check built-in capabilities on /ml/status
        st = client.get("/api/v1/ml/status")
        assert st.status_code == 200
        assert len(st.json()["builtin_models"]) >= 7

        # Trigger Arena benchmark across 6 distinct built-in families
        resp = client.post(
            "/api/v1/ml/arena/run",
            json={
                "symbol": "600519.SH",
                "horizon": 5,
                "families": [
                    "lightgbm",
                    "xgboost",
                    "hist_gbm",
                    "ridge",
                    "elasticnet_vol",
                    "ets_arima",
                ],
                "set_champion_default": True,
            },
        )
        assert resp.status_code == 202
        task_id = resp.json()["task_id"]

        deadline = time.monotonic() + 30.0
        task_payload = None
        while time.monotonic() < deadline:
            r = client.get(f"/api/v1/ml/tasks/{task_id}")
            assert r.status_code == 200
            task_payload = r.json()
            if task_payload["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert task_payload is not None
        assert task_payload["status"] == "completed", task_payload.get("error")

        # Verify leaderboard endpoint
        lb_resp = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5")
        assert lb_resp.status_code == 200
        lb = lb_resp.json()
        assert lb["identical_oos_verified"] is True
        assert len(lb["oos_dates_hash"]) == 16
        assert lb["oos_sample_count"] > 0
        rows = lb["leaderboard"]
        assert len(rows) == 6
        assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5, 6]
        assert {r["oos_dates_hash"] for r in rows} == {lb["oos_dates_hash"]}
        assert any(r["model_family"] == "ets_arima" and r["statistical_baseline"] for r in rows)
        for row in rows:
            assert "macro_f1" in row
            assert "picp_80" in row
            assert "picp_95" in row
            assert "interval_score_80" in row

        # Verify export JSON & Markdown endpoints
        exp_json = client.get("/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=json")
        assert exp_json.status_code == 200
        parsed_export = json.loads(exp_json.text)
        assert parsed_export["arena_id"] == lb["arena_id"]

        exp_md = client.get("/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=markdown")
        assert exp_md.status_code == 200
        assert "Walk-Forward Arena Report" in exp_md.text
        assert lb["oos_dates_hash"] in exp_md.text

        # Switch forecast cleanly between Rank #1 Champion and ETS-ARIMA statistical baseline
        stat_row = next(r for r in rows if r["model_family"] == "ets_arima")
        fc_stat = client.get(
            f"/api/v1/prediction/forecast?symbol=600519.SH&horizon=5&model_id={stat_row['model_id']}"
        )
        assert fc_stat.status_code == 200
        fc_stat_json = fc_stat.json()
        assert fc_stat_json["active_model_id"] == stat_row["model_id"]
        assert fc_stat_json["model_family"] == "ets_arima"
        assert len(fc_stat_json["band_80_lower"]) == 5
        assert len(fc_stat_json["band_95_upper"]) == 5
        for i in range(5):
            assert fc_stat_json["band_95_lower"][i] <= fc_stat_json["band_80_lower"][i]
            assert fc_stat_json["band_80_lower"][i] <= fc_stat_json["point_curve"][i]
            assert fc_stat_json["point_curve"][i] <= fc_stat_json["band_80_upper"][i]
            assert fc_stat_json["band_80_upper"][i] <= fc_stat_json["band_95_upper"][i]

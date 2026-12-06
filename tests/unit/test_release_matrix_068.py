"""
tests/unit/test_release_matrix_068.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Joint `0.6.8` capstone stress & regression tests covering:
- All 6 global market profiles (`CN`, `HK`, `US`, `TW`, `JP`, `KR`) & catalog counts
- Daily + intraday (`5m`) storage isolation, rolling prune, & intraday batch `HTTP 422` guard
- Cross-market Walk-Forward Arena (`custom:<plugin_id>` + built-ins + `ensemble_quant_model`)
- Concurrent reads + single-concurrency training queue + cancellation with zero SQLite lock errors
"""

from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import get_settings
from core.entities import MarketBar, Timeframe
from models.training_manager import reset_training_manager
from storage.composite_engine import CompositeStorageEngine


def _make_daily_series(
    symbol: str, *, count: int = 160, base_price: float = 100.0, seed: int = 1
) -> list[MarketBar]:
    rng = np.random.default_rng(seed)
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = base_price
    for i in range(count):
        ts = start + timedelta(days=i)
        ret = 0.001 + 0.006 * np.sin(i * 0.21) + float(rng.normal(0.0, 0.005))
        o = round(price * (1.0 + 0.001 * np.cos(i)), 4)
        c = round(max(1.5, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(800_000.0 + (i % 13) * 55_000.0, 2)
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
                source_id="test_matrix",
            )
        )
        price = c
    return bars


def _make_intraday_series(
    symbol: str, *, days_ago: int = 1, bars_count: int = 24, base_price: float = 100.0
) -> list[MarketBar]:
    base_dt = (datetime.now(UTC) - timedelta(days=days_ago)).replace(
        hour=9, minute=35, second=0, microsecond=0
    )
    out: list[MarketBar] = []
    price = base_price
    for idx in range(bars_count):
        ts = base_dt + timedelta(minutes=5 * idx)
        c = round(price * (1.0 + 0.0015 * np.sin(idx * 0.4)), 4)
        out.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.M5,
                open=price,
                high=round(max(price, c) * 1.004, 4),
                low=round(min(price, c) * 0.996, 4),
                close=c,
                volume=50_000.0 + idx * 1_000.0,
                amount=round((50_000.0 + idx * 1_000.0) * c, 2),
                source_id="test_intraday",
            )
        )
        price = c
    return out


def test_six_markets_intraday_ensemble_plugin_and_concurrency_stress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    get_settings.cache_clear()
    reset_training_manager()

    import api.v1.market as market_api
    import api.v1.prediction as prediction_api

    market_api._storage_engine = None
    market_api._bars_cache.clear()
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None

    regional_tickers = [
        ("600519.SH", "CN", 1500.0, 11),
        ("000001.SH", "CN", 3200.0, 12),
        ("0700.HK", "HK", 410.0, 13),
        ("NVDA.US", "US", 135.0, 14),
        ("SPX.US", "US", 5900.0, 15),
        ("2330.TW", "TW", 1050.0, 16),
        ("7203.JP", "JP", 2700.0, 17),
        ("005930.KS", "KR", 56000.0, 18),
    ]

    async def _seed_all() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            for sym, _, px, sd in regional_tickers:
                await eng.write_bars(_make_daily_series(sym, count=160, base_price=px, seed=sd))
                if not sym.startswith(("000001.SH", "SPX.US")):
                    await eng.write_bars(_make_intraday_series(sym, days_ago=1, base_price=px))
            # Seed expired 5m slice (60 days old) for hot-zone pruning verification
            await eng.write_bars(
                _make_intraday_series("600519.SH", days_ago=60, bars_count=8, base_price=1450.0)
            )
        finally:
            await eng.close()

    asyncio.run(_seed_all())

    try:
        from api.app import create_app

        app = create_app()
        with TestClient(app) as client:
            # 1. All 6 global markets must be live_supported=True + accurate counts
            prof_res = client.get("/api/v1/market/profiles")
            assert prof_res.status_code == 200
            profiles = {p["region"]: p for p in prof_res.json()["profiles"]}
            assert set(profiles.keys()) == {"CN", "HK", "US", "TW", "JP", "KR"}
            assert all(p["live_supported"] is True for p in profiles.values())

            cnt_res = client.get("/api/v1/market/securities/counts")
            assert cnt_res.status_code == 200
            assert cnt_res.json()["total"] >= 8

            # 2. Verify intraday isolation from cold/ & HTTP 422 batch intraday guard
            intraday_files = list((data_root / "parquet" / "intraday").rglob("*.parquet"))
            assert len(intraday_files) >= 6
            cold_dir = data_root / "parquet" / "cold"
            if cold_dir.exists():
                for p in cold_dir.rglob("*.parquet"):
                    assert "intraday" not in p.name.lower()

            batch_guard = client.post(
                "/api/v1/acquisition/tasks",
                json={
                    "symbols": ["600519.SH", "NVDA.US"],
                    "scope": "symbols",
                    "timeframe": "5m",
                    "date_mode": "incremental",
                },
            )
            assert batch_guard.status_code == 422

            prune_res = client.post("/api/v1/system/storage/intraday/prune")
            assert prune_res.status_code == 200
            assert prune_res.json()["status"] in ("completed", "ok")

            # Verify 5m bars query + stats endpoint cleanly across regions
            for sym in ("600519.SH", "0700.HK", "NVDA.US", "2330.TW", "7203.JP", "005930.KS"):
                r_5m = client.get(f"/api/v1/market/bars?symbol={sym}&timeframe=5m&limit=50")
                assert r_5m.status_code == 200
                assert len(r_5m.json()) >= 10

            # 3. Enable example_momentum_plugin.py -> AST audit -> Multi-market Arena + Ensemble
            scan0 = client.post("/api/v1/ml/plugins/scan").json()
            tpl_path = Path(scan0["template_file"])
            active_py = tpl_path.parent / "example_momentum_plugin.py"
            active_py.write_text(tpl_path.read_text(encoding="utf-8"), encoding="utf-8")

            scan1 = client.post("/api/v1/ml/plugins/scan").json()
            assert scan1["verified_count"] >= 1

            arena_cn = client.post(
                "/api/v1/ml/arena/run",
                json={
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "families": [
                        "lightgbm",
                        "xgboost",
                        "ridge",
                        "elasticnet_vol",
                        "ets_arima",
                        "custom:example_momentum_plugin",
                        "ensemble_quant_model",
                    ],
                    "set_champion_default": True,
                },
            )
            assert arena_cn.status_code == 202
            tid_cn = arena_cn.json()["task_id"]

            # Queue second single training task and test cooperative cancel under load
            trn_cancel = client.post(
                "/api/v1/ml/train",
                json={"symbol": "NVDA.US", "horizons": [5], "model_family": "ridge"},
            )
            assert trn_cancel.status_code == 202
            cancel_resp = client.post(
                f"/api/v1/ml/tasks/{trn_cancel.json()['task_id']}/cancel"
            )
            assert cancel_resp.status_code == 200

            # Fire concurrent HTTP reads while Arena computes (verify zero SQLite locked errors)
            read_urls = [
                "/api/v1/system/storage/stats",
                "/api/v1/ml/tasks",
                "/api/v1/ml/models",
                "/api/v1/market/bars?symbol=600519.SH&timeframe=1d&limit=30",
                "/api/v1/market/bars?symbol=NVDA.US&timeframe=1d&limit=30",
                "/api/v1/market/profiles",
            ]
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = [pool.submit(client.get, url) for url in read_urls * 2]
                for fut in futs:
                    assert fut.result().status_code == 200

            deadline = time.monotonic() + 60.0
            snap = None
            while time.monotonic() < deadline:
                snap = client.get(f"/api/v1/ml/tasks/{tid_cn}").json()
                if snap["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            assert snap is not None and snap["status"] == "completed", snap

            lb = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5").json()
            assert lb["identical_oos_verified"] is True
            assert len(lb["leaderboard"]) == 7

            ens_row = next(
                r for r in lb["leaderboard"] if r["model_family"] == "ensemble_quant_model"
            )
            assert abs(sum(w["weight"] for w in ens_row["member_weights"]) - 1.0) < 1e-5

            exp_json = client.get("/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=json")
            assert exp_json.status_code == 200
            assert json.loads(exp_json.text)["arena_id"] == lb["arena_id"]

            exp_md = client.get(
                "/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=markdown"
            )
            assert exp_md.status_code == 200
            assert "Dynamic Ensemble Composition" in exp_md.text

            fc = client.get(
                f"/api/v1/prediction/forecast?symbol=600519.SH"
                f"&horizon=5&model_id={ens_row['model_id']}"
            )
            assert fc.status_code == 200
            assert len(fc.json()["ensemble_weights"]) >= 1
    finally:
        reset_training_manager()
        market_api._storage_engine = None
        market_api._bars_cache.clear()
        prediction_api._registries.clear()
        prediction_api._eval_services.clear()
        prediction_api._execution_manager = None
        get_settings.cache_clear()

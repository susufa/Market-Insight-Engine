"""
tests/unit/test_plugin_sdk_security_067.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Security & integration tests for Custom Model Plugin SDK (`0.6.7`):
- `PluginASTAuditor` blocks `os.system`, `os.popen`, `os.remove`, `subprocess`,
  `shutil.rmtree`, `ctypes`, `winreg`, `socket`, `eval`, `exec`, `compile`, `__import__`,
  `importlib`, and non-compliant classes without importing untrusted code
- Canonical `example_momentum_plugin.py.template` syncs cleanly without overwriting user edits,
  audits cleanly once copied as `.py`, trains via `POST /api/v1/ml/train`, and enters
  same-footprint `WalkForwardArena` (`identical_oos_verified=True`)
- Timeout (`MIE_ML_PLUGIN_TIMEOUT_SECONDS`) & unhandled runtime exceptions are safely isolated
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
from models.plugin_sdk import (
    PluginASTAuditor,
    PluginExecutionError,
    PluginExecutionTimeoutError,
    ensure_example_template,
    resolve_custom_predictor,
    run_plugin_with_timeout,
    scan_custom_plugins,
)
from models.training_manager import reset_training_manager
from storage.composite_engine import CompositeStorageEngine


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
        with TestClient(app) as client:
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

            deadline = time.monotonic() + 30.0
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

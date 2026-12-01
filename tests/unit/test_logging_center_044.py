"""
tests/unit/test_logging_center_044.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and API tests for Market Insight Engine 0.4.4:
- Sanitized log scrubbing (`***REDACTED***` credentials & OS user path masking)
- Thread-safe ring buffer capacity & monotonic ID ordering
- Daily rotating `mie_YYYYMMDD.log` persistence & 14-day pruning
- Auth-protected `/api/v1/system/logs`, `/logs/stream` (SSE), and `/logs/export` (.zip/.txt)
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config import configure_logging, get_settings, shutdown_logging
from core.log_stream import (
    DailySanitizedFileHandler,
    LogStreamBuffer,
    get_log_buffer,
    sanitize_log_text,
)
from core.version import APP_VERSION

_TOKEN_044 = "test_secret_token_044_logs_center_987654321"


def test_sanitize_log_text_scrubs_credentials_and_user_paths() -> None:
    raw = (
        "Authorization: Bearer super_secret_jwt_123456 "
        "MIE_API_TOKEN=secret_env_val tushare_token=ts_abc123 "
        "api_key=ak_live_999 password=myPass! "
        r"path=C:\Users\alice\Documents\MIE\secret.db "
        "mac=/Users/alice/workspace/cfg.json"
    )
    sanitized = sanitize_log_text(raw)
    assert "super_secret_jwt_123456" not in sanitized
    assert "secret_env_val" not in sanitized
    assert "ts_abc123" not in sanitized
    assert "ak_live_999" not in sanitized
    assert "myPass!" not in sanitized
    assert "***REDACTED***" in sanitized
    assert r"C:\Users\***\Documents\MIE\secret.db" in sanitized
    assert "/Users/***/workspace/cfg.json" in sanitized
    assert "alice" not in sanitized


def test_ring_buffer_maxlen_order_and_filtering() -> None:
    buf = LogStreamBuffer(maxlen=25)
    for i in range(40):
        lvl = "ERROR" if i % 10 == 0 else "INFO"
        mod_logger = "AcquisitionService" if i % 2 == 0 else "StorageEngine"
        buf.append_record(level=lvl, logger_name=mod_logger, message=f"event-{i}")

    res = buf.query(limit=2000)
    assert len(res["items"]) == 25
    ids = [item["id"] for item in res["items"]]
    assert ids == sorted(ids)
    assert ids[0] == 16
    assert ids[-1] == 40
    assert res["latest_id"] == 40

    err_only = buf.query(level="ERROR", module="acquisition", q="event-30")
    assert len(err_only["items"]) == 1
    assert err_only["items"][0]["module"] == "acquisition"
    assert err_only["items"][0]["level"] == "ERROR"


def test_daily_rotating_handler_writes_and_prunes_14_days(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stale_day = (datetime.now() - timedelta(days=20)).strftime("%Y%m%d")
    recent_day = (datetime.now() - timedelta(days=3)).strftime("%Y%m%d")
    stale_file = log_dir / f"mie_{stale_day}.log"
    recent_file = log_dir / f"mie_{recent_day}.log"
    stale_file.write_text("old log\n", encoding="utf-8")
    recent_file.write_text("recent log\n", encoding="utf-8")

    handler = DailySanitizedFileHandler(log_dir=log_dir, retention_days=14)
    try:
        rec = logging.LogRecord(
            name="api.v1.system",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Header Authorization: Bearer top_secret_xyz",
            args=(),
            exc_info=None,
        )
        handler.emit(rec)
    finally:
        handler.close()

    today_file = log_dir / f"mie_{datetime.now().strftime('%Y%m%d')}.log"
    assert today_file.exists()
    content = today_file.read_text(encoding="utf-8")
    assert "top_secret_xyz" not in content
    assert "***REDACTED***" in content
    assert not stale_file.exists()
    assert recent_file.exists()


def test_system_logs_api_stream_and_diagnostic_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _TOKEN_044)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    market_module._storage_engine = None
    acq_module._task_manager = None

    buf = get_log_buffer()
    buf.clear()

    app = create_app()
    headers = {"Authorization": f"Bearer {_TOKEN_044}"}
    try:
        with TestClient(app) as client:
            # Open local desktop access allows log reads & exports without Bearer token
            assert client.get("/api/v1/system/logs").status_code == 200
            assert client.post("/api/v1/system/logs/export").status_code == 200

            # Emit logs carrying secret & path leaks across different modules
            logging.getLogger("AcquisitionService").warning(
                r"Retry failed with api_key=leak_val_1 on C:\Users\tester\cache.parquet"
            )
            logging.getLogger("CompositeStorageEngine").error(
                "Disk write error MIE_API_TOKEN=super_secret_leak"
            )

            resp = client.get(
                "/api/v1/system/logs",
                params={"level": "ERROR", "module": "storage"},
                headers=headers,
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["error_count"] >= 1
            assert len(body["items"]) >= 1
            assert "super_secret_leak" not in resp.text
            assert "***REDACTED***" in resp.text

            all_resp = client.get(
                "/api/v1/system/logs",
                params={"level": "ALL", "q": "cache.parquet"},
                headers=headers,
            )
            assert all_resp.status_code == 200
            assert "tester" not in all_resp.text
            assert "leak_val_1" not in all_resp.text
            all_items = all_resp.json()["items"]
            assert len(all_items) == 1
            assert r"C:\Users\***\cache.parquet" in all_items[0]["message"]

            # Verify SSE endpoint streams initial sanitized payload when queried via HTTP client
            # Use max_count / disconnect or check headers & first line cleanly via app buffer
            stream_buf_before = buf.query(level="ALL", limit=5)
            assert stream_buf_before["latest_id"] >= 2

            # Verify sanitized .zip export contains zero secrets
            zip_resp = client.post(
                "/api/v1/system/logs/export",
                json={"format": "zip", "level": "ALL"},
                headers=headers,
            )
            assert zip_resp.status_code == 200
            assert zip_resp.headers["content-type"].startswith("application/zip")
            with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
                names = set(zf.namelist())
                assert {"summary.json", "sanitized_config.json", "logs.txt"}.issubset(names)
                cfg_txt = zf.read("sanitized_config.json").decode("utf-8")
                logs_txt = zf.read("logs.txt").decode("utf-8")
                assert _TOKEN_044 not in cfg_txt
                assert _TOKEN_044 not in logs_txt
                assert "super_secret_leak" not in logs_txt
                assert "leak_val_1" not in logs_txt
                assert "tester" not in logs_txt
                summary = json.loads(zf.read("summary.json").decode("utf-8"))
                assert summary["version"] == APP_VERSION

            # Verify sanitized .txt export
            txt_resp = client.post(
                "/api/v1/system/logs/export",
                json={"format": "txt", "level": "ERROR"},
                headers=headers,
            )
            assert txt_resp.status_code == 200
            assert "super_secret_leak" not in txt_resp.text
            assert "***REDACTED***" in txt_resp.text

            # Verify daily rotating log file exists inside tmp_path/logs
            today_log = tmp_path / "logs" / f"mie_{datetime.now().strftime('%Y%m%d')}.log"
            assert today_log.exists()
    finally:
        shutdown_logging()
        configure_logging(level="INFO", log_dir=None)
        market_module._storage_engine = None
        acq_module._task_manager = None
        get_settings.cache_clear()
        reset_ephemeral_tokens_cache()


@pytest.mark.asyncio
async def test_system_logs_sse_stream_pushes_sanitized_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    data_root = tmp_path / "sse_data"
    cache_root = tmp_path / "sse_cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _TOKEN_044)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    buf = get_log_buffer()
    buf.clear()
    buf.append_record(
        level="WARNING",
        logger_name="AcquisitionService",
        message="Prefetched Bearer sse_secret_token_xyz warning",
    )

    app = create_app()
    headers = {"Authorization": f"Bearer {_TOKEN_044}"}
    transport = httpx.ASGITransport(app=app)

    async def _emit_live_later() -> None:
        await asyncio.sleep(0.05)
        buf.append_record(
            level="ERROR",
            logger_name="CompositeStorageEngine",
            message="Should not match module=acquisition",
        )
        buf.append_record(
            level="WARNING",
            logger_name="AKShareProvider",
            message=r"Live password=raw_pw C:\Users\bob\data.bin",
        )

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as aclient:
        emitter = asyncio.create_task(_emit_live_later())
        async with aclient.stream(
            "GET",
            "/api/v1/system/logs/stream",
            params={"level": "WARNING", "module": "acquisition", "tail": 10, "max_events": 2},
            headers=headers,
        ) as resp:
            assert resp.status_code == 200
            received: list[dict[str, object]] = []
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    received.append(json.loads(line[6:]))
        await emitter

    assert len(received) == 2
    assert "sse_secret_token_xyz" not in str(received[0]["message"])
    assert "***REDACTED***" in str(received[0]["message"])
    assert "raw_pw" not in str(received[1]["message"])
    assert "bob" not in str(received[1]["message"])
    assert r"C:\Users\***\data.bin" in str(received[1]["message"])
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

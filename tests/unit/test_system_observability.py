"""
tests/unit/test_system_observability.py
Consolidated domain test suite merged from:
  - test_api_system.py
  - test_logging_center_044.py
  - test_metrics_and_benchmark_0912.py
  - test_async_io_non_blocking_092.py
  - test_v0101_concurrency_and_fixes.py
  - test_v0103_di_hub_and_hotpaths.py
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import io
import json
import logging
import pathlib
import sqlite3
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import polars as pl
import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
from acquisition.providers.akshare_provider import (
    get_provider_cooldown_remaining,
    is_eastmoney_in_cooldown,
    trigger_eastmoney_cooldown,
    trigger_provider_cooldown,
)
from acquisition.providers.health import ProviderHealthTracker, get_provider_health_tracker
from acquisition.scheduler import AcquisitionScheduler
from api.app import app, create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from api.container import AppContainer
from api.market_stream_hub import MarketStreamHub
from api.v1 import market as market_api
from config import configure_logging, get_settings, shutdown_logging
from config.settings import (
    Settings,
    _detect_storage_io_profile_cached,
    detect_storage_io_profile,
)
from core.data_view import aload_data_view
from core.entities import (
    AdjustType,
    AssetType,
    DataOrigin,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.executors import (
    RuntimeExecutors,
    resolve_compute_worker_count,
    resolve_io_worker_count,
    run_in_compute_executor,
)
from core.log_stream import (
    DailySanitizedFileHandler,
    LogStreamBuffer,
    get_log_buffer,
    sanitize_log_text,
)
from core.market_profile import is_provider_compatible_with_market, resolve_market_provider_order
from core.metrics import (
    MetricsRegistry,
    classify_api_route,
    get_metrics_registry,
    summarize_series,
)
from core.provider_config import (
    ProviderConfigUpdateRequest,
    TushareConfigUpdate,
    invalidate_provider_secrets_cache,
    load_provider_secrets,
    save_provider_config,
)
from core.version import APP_VERSION, STEP_VERSION
from models.plugin_sandbox import run_in_subprocess_sandbox
from models.training_manager import TrainingTaskManager
from portfolio.engine import PortfolioLedgerEngine, replay_account_trades
from portfolio.entities import PortfolioAccountCreateRequest, PortfolioTradeCreateRequest
from storage.composite_engine import CompositeStorageEngine
from storage.read_cache import EpochMaterializedCache
from storage.sqlite_meta import SQLiteMetadataManager

# ==========================================================================
# Merged from test_api_system.py
# ==========================================================================

client = TestClient(app)


def test_root_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify root endpoint handles both API-only mode (200 JSON) and built UI mode (307 /ui/)."""
    # Branch A: no frontend dist bundle -> returns service status JSON
    missing_dist = tmp_path / "missing_dist"
    monkeypatch.setenv("MIE_WEB_DIST_DIR", str(missing_dist))
    # Force fallback-to-None so source web/dist on disk does not intercept Branch A
    import api.app as app_module

    orig_resolver = app_module._resolve_web_dist_dir
    monkeypatch.setattr(app_module, "_resolve_web_dist_dir", lambda: None)
    no_ui_client = TestClient(create_app())
    response = no_ui_client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["service"] == "Market Insight Engine"
    assert data["status"] == "ok"
    assert data["version"] == APP_VERSION
    assert data["step"] == STEP_VERSION

    # Branch B: built frontend dist bundle -> redirects root '/' to '/ui/'
    fake_dist = tmp_path / "fake_dist"
    fake_dist.mkdir(parents=True, exist_ok=True)
    (fake_dist / "index.html").write_text("<html><body>MIE UI</body></html>", encoding="utf-8")
    monkeypatch.setattr(app_module, "_resolve_web_dist_dir", orig_resolver)
    monkeypatch.setenv("MIE_WEB_DIST_DIR", str(fake_dist))
    get_settings.cache_clear()
    ui_client = TestClient(create_app())
    r_redirect = ui_client.get("/", follow_redirects=False)
    assert r_redirect.status_code == 307
    assert r_redirect.headers["location"] == "/ui/"
    get_settings.cache_clear()


def test_system_health() -> None:
    response = client.get("/api/v1/system/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["version"] == APP_VERSION
    assert data["step"] == STEP_VERSION
    assert "timestamp" in data


def test_system_info() -> None:
    token, _ = resolve_active_api_token()
    response = client.get("/api/v1/system/info", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    data = response.json()
    assert data["version"] == APP_VERSION
    assert data["step"] == STEP_VERSION
    assert data["env"] in ("development", "test", "production")
    assert "python_version" in data
    assert "platform" in data
    assert "data_root" in data
    assert data["gpu_enabled"] is False


def test_default_listen_host_is_loopback() -> None:
    """Security invariant: the API must default strictly to 127.0.0.1 (local loopback)."""
    from config.settings import get_settings

    settings = get_settings()
    assert settings.host == "127.0.0.1", f"Expected default host 127.0.0.1, got {settings.host}"
    assert settings.port == 8000


def test_cors_origins_are_local_only() -> None:
    """Security invariant: CORS origins must only permit localhost/127.0.0.1."""
    from starlette.middleware.cors import CORSMiddleware

    cors_middlewares = [m for m in app.user_middleware if issubclass(m.cls, CORSMiddleware)]
    assert len(cors_middlewares) == 1
    allowed_origins = cors_middlewares[0].kwargs.get("allow_origins", [])
    for origin in allowed_origins:
        assert "localhost" in origin or "127.0.0.1" in origin, f"Non-local CORS origin: {origin}"


def test_system_info_extended_fields_and_proxy_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify custom_theme_active, io_profile, cooldown, and boolean-only proxy_configured."""
    cache_root = tmp_path / "cache"
    data_root = tmp_path / "data"
    cache_root.mkdir(parents=True, exist_ok=True)
    data_root.mkdir(parents=True, exist_ok=True)
    theme_file = tmp_path / "custom_theme.css"

    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_CUSTOM_THEME_PATH", str(theme_file))
    monkeypatch.setenv("MIE_PROXY_URL", "http://alice:supersecret99@127.0.0.1:7890")
    monkeypatch.setenv("MIE_ACQ_EM_COOLDOWN_SECONDS", "420")
    get_settings.cache_clear()

    token, _ = resolve_active_api_token()
    headers = {"Authorization": f"Bearer {token}"}
    try:
        # 1. Missing custom_theme.css -> custom_theme_active=False; proxy credentials never leaked
        r1 = client.get("/api/v1/system/info", headers=headers)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["custom_theme_active"] is False
        assert d1["custom_theme_path"] == "config/custom_theme.css"
        assert d1["effective_io_profile"] in ("hdd", "ssd")
        assert d1["em_cooldown_seconds"] == pytest.approx(420.0)
        assert d1["proxy_configured"] is True
        assert "supersecret99" not in r1.text
        assert "7890" not in r1.text

        # 2. Comment-only custom_theme.css -> custom_theme_active=False
        theme_file.write_text("/* only a comment */\n   \n", encoding="utf-8")
        r2 = client.get("/api/v1/system/info", headers=headers)
        assert r2.status_code == 200
        assert r2.json()["custom_theme_active"] is False

        # 3. Effective CSS rule -> custom_theme_active=True
        theme_file.write_text("/* comment */\n:root { --accent: #FF00AA; }\n", encoding="utf-8")
        r3 = client.get("/api/v1/system/info", headers=headers)
        assert r3.status_code == 200
        assert r3.json()["custom_theme_active"] is True
    finally:
        get_settings.cache_clear()


def test_system_cache_clear_evicts_all_three_layers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify POST /api/v1/system/cache/clear clears bars, analytics, and sqlite read caches."""
    import asyncio

    import polars as pl

    import api.v1.analysis as analysis_api
    import api.v1.market as market_api
    from storage.composite_engine import CompositeStorageEngine

    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    get_settings.cache_clear()

    engine = CompositeStorageEngine(data_root=data_root, meta_db_path=data_root / "meta.db")
    asyncio.run(engine.initialise())
    orig_engine = market_api._storage_engine
    market_api._storage_engine = engine
    token, _ = resolve_active_api_token()
    headers = {"Authorization": f"Bearer {token}"}
    try:
        market_api._bars_cache.clear()
        analysis_api._analytics_cache.invalidate_all()
        market_api._bars_cache[("600519.SH", "1d", "none", "", "", 500)] = {"bars": []}
        analysis_api._analytics_cache.put(
            "600519.SH:1d:none:standard", "fp1", pl.DataFrame({"a": [1]})
        )
        engine.sqlite.read_cache.set("overview:system", {"ok": True})

        res = client.post("/api/v1/system/cache/clear", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "completed"
        assert body["bars_cache_cleared"] == 1
        assert body["analytics_cache_cleared"] == 1
        assert body["sqlite_read_cache_cleared"] == 1
        assert body["cleared_entries"] == 3
        assert body["cleared_at"]
        assert len(market_api._bars_cache) == 0
        assert len(analysis_api._analytics_cache._cache) == 0
        assert engine.sqlite.read_cache.get("overview:system") is None
    finally:
        asyncio.run(engine.close())
        market_api._storage_engine = orig_engine
        market_api._bars_cache.clear()
        analysis_api._analytics_cache.invalidate_all()
        get_settings.cache_clear()


def test_auth_status_and_meta_db_empty_string_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify /auth-status reflects MIE_ENFORCE_API_TOKEN and blank MIE_META_DB_PATH=''."""
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", "")
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true")
    monkeypatch.setenv("MIE_API_TOKEN", "sys-test-token-2026")
    get_settings.cache_clear()
    try:
        assert get_settings().meta_db_path is None
        sys_client = TestClient(create_app())
        assert sys_client.get("/api/v1/system/auth-status").json() == {
            "auth_required": True,
            "read_auth_required": False,
            "authenticated": False,
        }
        assert sys_client.get("/api/v1/system/info").status_code == 401
        assert (
            sys_client.get(
                "/api/v1/system/info",
                headers={"Authorization": "Bearer sys-test-token-2026"},
            ).status_code
            == 200
        )
    finally:
        get_settings.cache_clear()


def test_loopback_read_stream_exempt_while_non_loopback_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify loopback read/SSE bypass while writes & remote peers remain rate-limited."""
    from fastapi import HTTPException
    from starlette.requests import Request

    from api.rate_limit import SlidingWindowRateLimiter, enforce_rate_limit
    from config.settings import Settings

    monkeypatch.delenv("MIE_ENFORCE_LOOPBACK_RATE_LIMIT", raising=False)
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("MIE_RATE_LIMIT_READ_MAX", "2")
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "2")
    get_settings.cache_clear()

    limiter = SlidingWindowRateLimiter()
    cfg = Settings()

    def make_req(host: str, path: str) -> Request:
        app_state = type("S", (), {"rate_limiter": limiter, "settings": cfg})()
        stub_app = type("StubApp", (), {"state": app_state})()
        scope: dict[str, object] = {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "client": (host, 50001),
            "app": stub_app,
        }
        return Request(scope)

    try:
        # Loopback read / events / stream / logs / write / heavy / prediction bypass sliding window
        for path in (
            "/api/v1/market/bars",
            "/api/v1/acquisition/tasks/t1/events",
            "/api/v1/system/logs/stream",
            "/api/v1/system/logs",
        ):
            for _ in range(6):
                enforce_rate_limit(make_req("127.0.0.1", path), "read", 2)

        for _ in range(4):
            enforce_rate_limit(make_req("127.0.0.1", "/api/v1/acquisition/tasks"), "write", 2)
            enforce_rate_limit(make_req("127.0.0.1", "/api/v1/analysis/breadth"), "heavy", 2)

        # Explicit env override still enforces loopback write throttling when requested
        monkeypatch.setenv("MIE_ENFORCE_LOOPBACK_RATE_LIMIT", "1")
        enforce_rate_limit(make_req("127.0.0.1", "/api/v1/acquisition/tasks"), "write", 2)
        enforce_rate_limit(make_req("127.0.0.1", "/api/v1/acquisition/tasks"), "write", 2)
        with pytest.raises(HTTPException) as write_exc:
            enforce_rate_limit(make_req("127.0.0.1", "/api/v1/acquisition/tasks"), "write", 2)
        assert write_exc.value.status_code == 429
        monkeypatch.delenv("MIE_ENFORCE_LOOPBACK_RATE_LIMIT", raising=False)

        # Non-loopback peer remains rate-limited on read bucket
        enforce_rate_limit(make_req("203.0.113.10", "/api/v1/market/bars"), "read", 2)
        enforce_rate_limit(make_req("203.0.113.10", "/api/v1/market/bars"), "read", 2)
        with pytest.raises(HTTPException) as rem_exc:
            enforce_rate_limit(make_req("203.0.113.10", "/api/v1/market/bars"), "read", 2)
        assert rem_exc.value.status_code == 429
    finally:
        get_settings.cache_clear()


def test_read_recent_log_file_tail_multi_chunk_and_filters(tmp_path: Path) -> None:
    """Verify backward chunked tail reader returns only trailing lines cleanly."""
    from core.log_stream import read_recent_log_file_tail

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    older = log_dir / "mie_20261201.log"
    older.write_text("2026-12-01 00:00:00 INFO old.mod old line\n", encoding="utf-8")

    newer = log_dir / "mie_20261213.log"
    lines: list[str] = []
    for idx in range(250):
        lvl = "ERROR" if idx % 25 == 0 else ("WARNING" if idx % 10 == 0 else "INFO")
        pad = "x" * 60
        lines.append(
            f"2026-12-13 12:{idx // 60:02d}:{idx % 60:02d} | {lvl:<7} | "
            f"api.worker | msg_index={idx} {pad}"
        )
    newer.write_text("\n".join(lines) + "\n", encoding="utf-8")

    tail_all = read_recent_log_file_tail(log_dir, limit=10, chunk_size=1024)
    assert len(tail_all["items"]) == 10
    assert "msg_index=249" in tail_all["items"][-1]["message"]
    assert "msg_index=0" not in tail_all["items"][0]["message"]

    tail_err = read_recent_log_file_tail(log_dir, limit=3, level="ERROR", chunk_size=1024)
    assert len(tail_err["items"]) == 3
    assert all(item["level"] == "ERROR" for item in tail_err["items"])
    assert "msg_index=225" in tail_err["items"][-1]["message"]


# ==========================================================================
# Merged from test_logging_center_044.py
# ==========================================================================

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


# ==========================================================================
# Merged from test_metrics_and_benchmark_0912.py
# ==========================================================================

def test_metrics_registry_ring_buffer_percentiles_and_classifier() -> None:
    reg = MetricsRegistry(maxlen=32)
    for i in range(1, 51):
        reg.observe_latency("api.quote", float(i))
    reg.inc_counter("cache.epoch_hits", 3)
    reg.inc_counter("cache.epoch_misses", 1)
    reg.set_gauge("sse.market_active", 2.0)

    snap = reg.snapshot()
    q = snap["latencies"]["api.quote"]
    assert q["count"] == 32  # ring buffer capped at maxlen=32
    assert q["max_ms"] == 50.0
    assert q["p50_ms"] <= q["p95_ms"] <= q["p99_ms"] <= q["max_ms"]
    assert snap["cache_hit_rate"]["hit_rate_pct"] == 75.0
    assert snap["gauges"]["sse.market_active"] == 2.0

    assert classify_api_route("/api/v1/market/quote") == "api.quote"
    assert classify_api_route("/api/v1/market/quotes/600519.SH") == "api.quote"
    assert classify_api_route("/api/v1/market/indices/summary") == "api.indices_summary"
    assert classify_api_route("/api/v1/analysis/breadth") == "api.breadth"
    assert classify_api_route("/api/v1/analysis/indicators") == "api.indicators"
    assert classify_api_route("/api/v1/news/items") == "api.news_search"
    assert classify_api_route("/api/v1/news/event-study") == "api.event_study"
    assert classify_api_route("/api/v1/portfolio/nav") == "api.portfolio_nav"
    assert classify_api_route("/api/v1/analysis/backtest/run") == "api.backtest"
    assert classify_api_route("/api/v1/fundamentals/600519.SH") == "api.fundamentals"
    assert classify_api_route("/api/v1/prediction/forecast") == "api.prediction"
    assert classify_api_route("/api/v1/system/health") == "api.other"
    assert summarize_series([])["count"] == 0


@pytest.mark.asyncio
async def test_instrumentation_cache_health_executor_and_sandbox_kill() -> None:
    reg = get_metrics_registry()
    reg.reset()

    cache = EpochMaterializedCache(maxsize=16, ttl_seconds=60)
    assert cache.get(1, "s", "k") == (False, None)
    cache.set(1, "s", "k", {"v": 1})
    assert cache.get(1, "s", "k") == (True, {"v": 1})
    assert reg.get_counter("cache.epoch_misses") == 1
    assert reg.get_counter("cache.epoch_hits") == 1

    tracker = ProviderHealthTracker(failure_threshold=2, cooldown_seconds=30.0)
    tracker.record_failure("demo_prov", "boom 1")
    assert reg.get_counter("providers.circuit_open_trips") == 0
    tracker.record_failure("demo_prov", "boom 2")
    assert reg.get_counter("providers.circuit_open_trips") == 1

    out = await run_in_compute_executor(lambda x: x * 2, 21)
    assert out == 42
    assert reg.get_gauge("executor.compute_pending") == 0.0

    # Timeout kill increments killed_total counter
    sbx = await asyncio.to_thread(
        run_in_subprocess_sandbox,
        code="import time\ntime.sleep(5)",
        mode="raw_snippet",
        timeout_seconds=0.3,
    )
    assert sbx.timed_out is True
    assert sbx.killed_pid is not None
    assert reg.get_counter("plugin_sandbox.killed_total") == 1
    assert reg.snapshot()["latencies"]["plugin_sandbox.exec_ms"]["count"] == 1


@pytest.mark.asyncio
async def test_system_metrics_endpoint_live_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_metrics_registry().reset()
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        settings = Settings(
            env="test",
            data_root=tmp_path / "data",
            cache_root=tmp_path / "cache",
        )
        monkeypatch.setattr("api.app.get_settings", lambda: settings)
        monkeypatch.setattr("api.auth.get_settings", lambda: settings)
        monkeypatch.setattr("api.v1.system.get_settings", lambda: settings)
        monkeypatch.setattr(market_api, "_storage_engine", storage)

        app = create_app()
        with TestClient(app) as client:
            r_health = client.get("/api/v1/system/health")
            assert r_health.status_code == 200
            r_met = client.get("/api/v1/system/metrics")
            assert r_met.status_code == 200
            body = r_met.json()
            assert body["app_version"]
            assert body["counters"]["http_2xx"] >= 1
            assert "executors" in body
            assert "sse" in body
            assert "cache_hit_rate" in body
    finally:
        await storage.close()


def test_benchmark_threshold_evaluator() -> None:
    bench_path = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_hdd_storage.py"
    spec = importlib.util.spec_from_file_location("mie_bench_mod", bench_path)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    good = {k: {"p95_ms": 1.0} for k in mod.DEFAULT_P95_THRESHOLDS_MS}
    ok, checks = mod.evaluate_thresholds(good)
    assert ok is True
    assert len(checks) == 8

    bad = dict(good)
    bad["news_hybrid_rrf"] = {"p95_ms": 9999.0}
    ok2, checks2 = mod.evaluate_thresholds(bad)
    assert ok2 is False
    failed = [c["scenario"] for c in checks2 if not c["passed"]]
    assert failed == ["news_hybrid_rrf"]


# ==========================================================================
# Merged from test_async_io_non_blocking_092.py
# ==========================================================================

def _make_bars(symbol: str, count: int = 30) -> list[MarketBar]:
    base = datetime(2025, 1, 1, 7, 0, tzinfo=UTC)
    out: list[MarketBar] = []
    for idx in range(count):
        px = 100.0 + idx * 0.5
        out.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=base + timedelta(days=idx),
                open=px,
                high=px + 1.5,
                low=px - 1.5,
                close=px + 0.4,
                volume=10_000.0 + idx * 100.0,
                amount=1_000_000.0 + idx * 10_000.0,
                source_id="test_092",
            )
        )
    return out


def test_bounded_executor_worker_counts_and_shutdown(tmp_path: Path) -> None:
    hdd_cfg = Settings(
        data_root=tmp_path / "hdd",
        max_worker_threads=8,
        max_cpu_percent=100.0,
        storage_io_profile="hdd",
    )
    assert resolve_io_worker_count(hdd_cfg, effective_io_profile="hdd") == 2
    assert resolve_compute_worker_count(hdd_cfg) == 8

    ssd_cfg = Settings(
        data_root=tmp_path / "ssd",
        max_worker_threads=6,
        max_cpu_percent=100.0,
        storage_io_profile="ssd",
    )
    assert resolve_io_worker_count(ssd_cfg, effective_io_profile="ssd") == 6
    assert resolve_compute_worker_count(ssd_cfg) == 6

    capped_cfg = Settings(
        data_root=tmp_path / "cap",
        max_worker_threads=64,
        storage_io_profile="ssd",
    )
    assert resolve_io_worker_count(capped_cfg, effective_io_profile="ssd") == 16
    assert resolve_compute_worker_count(capped_cfg) == 16

    reg = RuntimeExecutors()
    io_pool, cpu_pool = reg.ensure_initialized(ssd_cfg, effective_io_profile="ssd")
    assert io_pool is reg.io_executor
    assert cpu_pool is reg.compute_executor
    assert reg.stats["io_initialized"] is True
    assert reg.stats["compute_initialized"] is True
    assert reg.stats["io_max_workers"] == 6
    reg.shutdown(wait=True, cancel_futures=False)
    assert reg.stats["io_initialized"] is False
    assert reg.stats["compute_initialized"] is False


@pytest.mark.asyncio
async def test_storage_reads_and_training_offload_without_blocking_event_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = RuntimeExecutors()
    cfg = Settings(
        data_root=tmp_path / "data",
        max_worker_threads=4,
        storage_io_profile="ssd",
    )
    io_exec, _ = reg.ensure_initialized(cfg, effective_io_profile="ssd")
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
        io_profile="ssd",
        io_executor=io_exec,
    )
    await engine.initialise()
    try:
        bars = _make_bars("600519.SH", count=40)
        written = await engine.write_bars(bars)
        assert written == 40

        main_tid = threading.get_ident()
        observed_threads: list[int] = []
        orig_read_bars = engine.parquet.read_bars

        def _slow_read_bars(*args: Any, **kwargs: Any) -> pl.DataFrame:
            observed_threads.append(threading.get_ident())
            time.sleep(0.20)
            return orig_read_bars(*args, **kwargs)

        monkeypatch.setattr(engine.parquet, "read_bars", _slow_read_bars)

        ticks: list[float] = []
        stop = False

        async def _heartbeat() -> None:
            while not stop:
                t0 = time.perf_counter()
                await asyncio.sleep(0.005)
                ticks.append((time.perf_counter() - t0) * 1000.0)

        hb_task = asyncio.create_task(_heartbeat())
        try:
            df = await engine.read_bars(
                "600519.SH",
                Timeframe.D1,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2026, 1, 1, tzinfo=UTC),
            )
            assert df.height == 40
        finally:
            stop = True
            await hb_task

        assert observed_threads and observed_threads[0] != main_tid
        assert len(ticks) >= 6
        assert max(ticks) < 80.0

        # Verify DataView + TrainingTaskManager offload cleanly via aread_panel
        panel_threads: list[int] = []
        orig_read_panel = engine.read_panel

        def _tracked_panel(*args: Any, **kwargs: Any) -> pl.DataFrame:
            panel_threads.append(threading.get_ident())
            return orig_read_panel(*args, **kwargs)

        monkeypatch.setattr(engine, "read_panel", _tracked_panel)
        dv = await aload_data_view(
            engine, "600519.SH", timeframe=Timeframe.D1, adj_type=AdjustType.QFQ
        )
        assert len(dv.bars) == 40
        mgr = TrainingTaskManager()
        cnt = await mgr.count_valid_training_bars(engine, "600519.SH")
        assert cnt == 40
        assert all(tid != main_tid for tid in panel_threads)
    finally:
        await engine.close()
        reg.shutdown(wait=True, cancel_futures=False)


def test_sensitive_system_logs_and_provider_config_require_auth_when_enforced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_META_DB_PATH", str(tmp_path / "meta.db"))
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true")
    monkeypatch.setenv("MIE_API_TOKEN", "test-secret-092-token")
    get_settings.cache_clear()
    try:
        app = create_app()
        with TestClient(app) as client:
            r_logs_unauth = client.get("/api/v1/system/logs")
            assert r_logs_unauth.status_code == 401
            r_prov_unauth = client.get("/api/v1/system/provider-config")
            assert r_prov_unauth.status_code == 401

            hdr = {"Authorization": "Bearer test-secret-092-token"}
            r_logs_ok = client.get("/api/v1/system/logs", headers=hdr)
            assert r_logs_ok.status_code == 200
            r_prov_ok = client.get("/api/v1/system/provider-config", headers=hdr)
            assert r_prov_ok.status_code == 200
    finally:
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_v0101_concurrency_and_fixes.py
# ==========================================================================

@pytest.mark.asyncio
async def test_sqlite_write_section_and_catalog_bootstrap_flag(tmp_path: Path) -> None:
    db = SQLiteMetadataManager(tmp_path / "meta.db")
    await db.connect()
    try:
        db._catalog_bootstrapped = True
        sec = Security(
            symbol="600519.SH",
            name="贵州茅台",
            market=Market.CN_A,
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
            currency="CNY",
        )
        await db.upsert_securities([sec])
        # v0.10.1: upsert_securities must not reset _catalog_bootstrapped and trigger repair storms.
        assert db._catalog_bootstrapped is True

        # Verify sync_securities_from_coverage honors outer batch_transaction() rollback.
        await db.update_coverage(
            symbol="000858.SZ",
            timeframe=Timeframe.D1,
            start_date=datetime(2025, 1, 1, tzinfo=UTC),
            end_date=datetime(2025, 1, 10, tzinfo=UTC),
            row_count=5,
            file_path=tmp_path / "000858.SZ.parquet",
            file_hash="abc",
        )
        with pytest.raises(RuntimeError, match="force rollback"):
            async with db.batch_transaction():
                inserted = await db.sync_securities_from_coverage()
                assert inserted >= 1
                raise RuntimeError("force rollback")

        rolled_back = await db.get_security("000858.SZ")
        assert rolled_back is None
    finally:
        await db.close()


def test_sync_batch_commit_writes_retries_on_locked_error(tmp_path: Path) -> None:
    db = SQLiteMetadataManager(tmp_path / "retry.db")

    async def _init() -> None:
        await db.connect()

    asyncio.run(_init())
    try:
        real_conn = db.get_sync_connection()
        attempts = {"count": 0}

        class _FlakyConn:
            def __getattr__(self, name: str):
                return getattr(real_conn, name)

            def execute(self, sql: str, *args, **kwargs):
                if sql.strip().upper().startswith("BEGIN IMMEDIATE") and attempts["count"] < 2:
                    attempts["count"] += 1
                    raise sqlite3.OperationalError("database is locked")
                return real_conn.execute(sql, *args, **kwargs)

        with (
            patch.object(db, "get_sync_connection", return_value=_FlakyConn()),
            patch("storage.sqlite.coverage.time.sleep") as mock_sleep,
        ):
            written = db.sync_batch_commit_writes(
                coverage_entries=[
                    {
                        "symbol": "600519.SH",
                        "timeframe": Timeframe.D1,
                        "start_date": datetime(2025, 1, 1, tzinfo=UTC),
                        "end_date": datetime(2025, 1, 5, tzinfo=UTC),
                        "row_count": 5,
                        "file_path": str(tmp_path / "a.parquet"),
                        "file_hash": "deadbeef",
                    }
                ]
            )
        assert written == 1
        assert attempts["count"] == 2
        assert mock_sleep.call_count == 2
    finally:
        asyncio.run(db.close())


def test_bars_cache_thread_safety() -> None:
    market_api._bars_cache.clear()
    errors: list[Exception] = []
    stop = threading.Event()

    def _writer() -> None:
        try:
            for i in range(400):
                sym = f"60000{i % 5}.SH"
                key = (sym, "1d", "qfq", "", "", 500)
                market_api._bars_cache[key] = {"symbol": sym, "bars": []}
                _ = market_api._bars_cache.get(key)
        except Exception as exc:
            errors.append(exc)
        finally:
            stop.set()

    def _invalidator() -> None:
        try:
            idx = 0
            while not stop.is_set():
                market_api.invalidate_bars_cache(f"60000{idx % 5}.SH")
                idx += 1
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=_writer),
        threading.Thread(target=_writer),
        threading.Thread(target=_invalidator),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    market_api._bars_cache.clear()
    assert not errors


def test_scheduler_us_close_time_dst_aware() -> None:
    sched = AcquisitionScheduler(market=Market.US, market_close_buffer_minutes=45)
    # Summer EDT (UTC-4): 16:00 EDT == 04:00 next day CST
    summer_close_cst = sched.get_market_close_time(datetime(2026, 7, 15, 18, 0, tzinfo=UTC))
    # Winter EST (UTC-5): 16:00 EST == 05:00 next day CST
    winter_close_cst = sched.get_market_close_time(datetime(2026, 1, 15, 18, 0, tzinfo=UTC))
    assert (summer_close_cst.hour, summer_close_cst.minute) == (4, 0)
    assert (winter_close_cst.hour, winter_close_cst.minute) == (5, 0)

    # 2026-07-15 20:30 UTC == 16:30 EDT (before 45m buffer ending 16:45 EDT)
    eligible, reason = sched.evaluate_sync_window(datetime(2026, 7, 15, 20, 30, tzinfo=UTC))
    assert eligible is False
    assert "America/New_York" in reason

    # 2026-07-15 20:50 UTC == 16:50 EDT (after 45m buffer)
    eligible_after, _ = sched.evaluate_sync_window(datetime(2026, 7, 15, 20, 50, tzinfo=UTC))
    assert eligible_after is True


@pytest.mark.asyncio
async def test_scheduler_alert_job_not_blocked_by_storage_maintenance(tmp_path: Path) -> None:
    from storage.composite_engine import CompositeStorageEngine

    engine = CompositeStorageEngine(data_root=tmp_path)
    await engine.initialise()
    try:
        sched = AcquisitionScheduler(storage=engine)
        compaction_started = asyncio.Event()
        allow_compaction_exit = asyncio.Event()
        alert_finished_while_blocked = {"ok": False}

        async def _fake_exec(job_id: str, *, manual: bool = False):
            if job_id == "auto_compaction":
                compaction_started.set()
                await allow_compaction_exit.wait()
                return {"status": "SUCCESS"}
            if job_id == "alert_rule_evaluator":
                alert_finished_while_blocked["ok"] = not allow_compaction_exit.is_set()
                return {"status": "SUCCESS", "triggered_count": 0}
            return {"status": "SUCCESS"}

        with patch.object(sched, "_execute_job_impl", side_effect=_fake_exec):
            t_comp = asyncio.create_task(sched.run_job_now("auto_compaction"))
            await asyncio.wait_for(compaction_started.wait(), timeout=2.0)
            await asyncio.wait_for(sched.run_job_now("alert_rule_evaluator"), timeout=2.0)
            assert alert_finished_while_blocked["ok"] is True
            allow_compaction_exit.set()
            await asyncio.wait_for(t_comp, timeout=2.0)
    finally:
        await engine.close()


def test_provider_reset_circuit_clears_eastmoney_and_provider_cooldowns() -> None:
    tracker = get_provider_health_tracker()
    tracker.reset_all()
    trigger_eastmoney_cooldown(seconds=300.0, reason="remote disconnected")
    trigger_provider_cooldown("akshare", 180.0)
    tracker.record_failure("akshare", "boom", open_immediately=True)

    active, rem, _ = is_eastmoney_in_cooldown()
    assert active is True and rem > 0
    assert get_provider_cooldown_remaining("akshare") > 0

    snap = tracker.reset_circuit("akshare")
    assert snap["circuit_state"] == "closed"
    active_after, rem_after, _ = is_eastmoney_in_cooldown()
    assert active_after is False and rem_after == 0.0
    assert get_provider_cooldown_remaining("akshare") == 0.0


def test_diagnostics_quick_check_endpoint(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from api.app import create_app

    app = create_app()
    with TestClient(app) as client:
        res = client.get("/api/v1/system/diagnostics/quick-check")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] in ("ok", "degraded")
        assert "proxy" in data
        assert "providers" in data and "items" in data["providers"]
        assert "coverage" in data and "covered_symbols" in data["coverage"]


def test_single_instance_focus_does_not_restore_non_iconic() -> None:
    from desktop import single_instance as si

    calls: list[tuple[int, int]] = []

    class _FakeUser32:
        def FindWindowW(self, _cls, _title):
            return 12345

        def IsIconic(self, _hwnd):
            return 0

        def ShowWindow(self, hwnd, cmd):
            calls.append((hwnd, cmd))

        def SetForegroundWindow(self, _hwnd):
            return 1

    class _FakeWindll:
        user32 = _FakeUser32()

    guard = si.SingleInstanceGuard()
    with (
        patch.object(si.sys, "platform", "win32"),
        patch.object(si.ctypes, "windll", _FakeWindll(), create=True),
    ):
        assert guard.focus_existing_window("MIE") is True
    assert calls == [(12345, si._SW_SHOW)]


# ==========================================================================
# Merged from test_v0103_di_hub_and_hotpaths.py
# ==========================================================================

def test_app_container_mounted_on_app_state() -> None:
    app = create_app()
    assert isinstance(app.state.container, AppContainer)


def test_detect_storage_io_profile_is_cached(tmp_path: Path) -> None:
    _detect_storage_io_profile_cached.cache_clear()
    first = detect_storage_io_profile(tmp_path)
    second = detect_storage_io_profile(tmp_path)
    info = _detect_storage_io_profile_cached.cache_info()
    assert first == second
    assert info.hits >= 1


def test_provider_secrets_cache_hit_and_invalidation(tmp_path: Path) -> None:
    settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
    invalidate_provider_secrets_cache()
    save_provider_config(
        ProviderConfigUpdateRequest(
            tushare=TushareConfigUpdate(enabled=True, token="tok_alpha_1234")
        ),
        settings,
    )
    loaded1 = load_provider_secrets(settings)
    loaded2 = load_provider_secrets(settings)
    assert loaded1 is loaded2
    assert loaded1.tushare.token == "tok_alpha_1234"

    save_provider_config(
        ProviderConfigUpdateRequest(
            tushare=TushareConfigUpdate(enabled=True, token="tok_beta_5678")
        ),
        settings,
    )
    loaded3 = load_provider_secrets(settings)
    assert loaded3 is not loaded1
    assert loaded3.tushare.token == "tok_beta_5678"


def test_market_provider_compatibility_matrix() -> None:
    assert not is_provider_compatible_with_market("TW", "baostock")
    assert not is_provider_compatible_with_market("TW", "akshare")
    assert not is_provider_compatible_with_market("US", "akshare", is_index=True)
    assert is_provider_compatible_with_market("CN", "baostock")
    order_tw = resolve_market_provider_order("TW", configured_route=["baostock", "yahoo"])
    assert order_tw[0] == "yahoo"
    assert "baostock" not in order_tw


@pytest.mark.asyncio
async def test_market_stream_hub_single_collector_and_auto_stop() -> None:
    quote_calls: list[list[str]] = []
    idx_calls = 0

    async def _fake_quotes(_storage: object, syms: list[str]) -> list[dict[str, object]]:
        quote_calls.append(list(syms))
        return [
            {
                "symbol": s,
                "last_price": 100.0,
                "prev_close": 99.0,
                "pct_change": 1.01,
                "volume": 1000.0,
                "last_trade_date": "2026-12-24",
            }
            for s in syms
        ]

    async def _fake_indices() -> dict[str, object]:
        nonlocal idx_calls
        idx_calls += 1
        return {"total": 1, "items": [{"symbol": "000001.SH", "last_price": 3400.0}]}

    hub = MarketStreamHub()
    sub1 = hub.subscribe(
        watch_symbols=["600519.SH", "000001.SZ"],
        include_indices=True,
        include_alerts=False,
        interval_sec=5.0,
        storage=object(),
        quote_collector=_fake_quotes,
        indices_summary_fn=_fake_indices,
    )
    sub2 = hub.subscribe(
        watch_symbols=["000001.SZ", "AAPL.US"],
        include_indices=True,
        include_alerts=False,
        interval_sec=5.0,
        storage=object(),
        quote_collector=_fake_quotes,
        indices_summary_fn=_fake_indices,
    )
    try:
        assert hub.subscriber_count == 2
        assert hub.is_collector_running
        await asyncio.sleep(0.05)
        # Single batched call covering union of both subscribers
        assert len(quote_calls) == 1
        assert sorted(quote_calls[0]) == ["000001.SZ", "600519.SH", "AAPL.US"]
        assert idx_calls == 1
        # Both subscribers received their scoped deltas
        ev1 = sub1.queue.get_nowait()
        assert ev1[0] == "quote_delta"
        assert {it["symbol"] for it in ev1[1]["items"]} == {"000001.SZ", "600519.SH"}
        ev2 = sub2.queue.get_nowait()
        assert ev2[0] == "quote_delta"
        assert {it["symbol"] for it in ev2[1]["items"]} == {"000001.SZ", "AAPL.US"}
    finally:
        hub.unsubscribe(sub1)
        assert hub.is_collector_running
        hub.unsubscribe(sub2)
        await asyncio.sleep(0)
        assert not hub.is_collector_running
        assert hub.subscriber_count == 0


@pytest.mark.asyncio
async def test_watchlist_and_portfolio_batch_no_n_plus_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        syms = [f"6000{i:02d}.SH" for i in range(1, 21)]
        secs = [
            Security(
                symbol=s,
                name=f"Stock {i}",
                market=Market.CN_A,
                region="CN",
                exchange="SSE",
                asset_type=AssetType.STOCK,
                currency="CNY",
            )
            for i, s in enumerate(syms, start=1)
        ]
        await storage.sqlite.upsert_securities(secs)
        base = datetime(2026, 12, 10, tzinfo=UTC)
        for s in syms:
            await storage.sqlite.upsert_watchlist_item(s)
            await storage.write_bars(
                [
                    MarketBar(
                        symbol=s,
                        timeframe=Timeframe.D1,
                        adj_type=AdjustType.NONE,
                        ts=base + timedelta(days=d),
                        open=10.0,
                        high=11.0,
                        low=9.5,
                        close=10.0 + d,
                        volume=1000.0,
                        amount=10000.0,
                        source_id="test_seed",
                        data_origin=DataOrigin.SYNTHETIC_TEST,
                    )
                    for d in range(2)
                ]
            )

        batch_spy = AsyncMock(wraps=storage.sqlite.get_securities_batch)
        single_spy = AsyncMock(wraps=storage.sqlite.get_security)
        monkeypatch.setattr(storage.sqlite, "get_securities_batch", batch_spy)
        monkeypatch.setattr(storage.sqlite, "get_security", single_spy)
        monkeypatch.setattr(market_api, "_storage_engine", storage)

        wl_resp = await market_api.list_watchlist(include_quotes=True)
        assert wl_resp.total == 20
        assert batch_spy.await_count == 1
        assert single_spy.await_count == 0
        assert all(it.has_data and it.last_price == 11.0 for it in wl_resp.items)

        # Portfolio summary batches securities & tail bars and keeps Decimal precision
        batch_spy.reset_mock()
        single_spy.reset_mock()
        tail_spy = AsyncMock(wraps=storage.aread_tail_batch)
        monkeypatch.setattr(storage, "aread_tail_batch", tail_spy)

        engine = PortfolioLedgerEngine(storage)
        acc = await engine.create_account(
            PortfolioAccountCreateRequest(
                name="BatchTest", base_currency="CNY", initial_cash="100000.00"
            )
        )
        for s in syms[:5]:
            await engine.create_trade(
                PortfolioTradeCreateRequest(
                    account_id=acc.account_id,
                    trade_type="BUY",
                    symbol=s,
                    currency="CNY",
                    price="10.00",
                    quantity="100",
                    fee="5.00",
                    trade_date="2026-12-10",
                )
            )
        batch_spy.reset_mock()
        single_spy.reset_mock()
        tail_spy.reset_mock()

        summary = await engine.get_summary(account_id=acc.account_id)
        assert summary.positions_count == 5
        assert batch_spy.await_count == 1
        assert single_spy.await_count == 0
        assert tail_spy.await_count == 1
        assert Decimal(summary.total_market_value) == Decimal("5500.00")

        # Verify precomputed_outcome skips redundant replay
        acc_row = await storage.sqlite.get_portfolio_account(acc.account_id)
        trades = await storage.sqlite.list_portfolio_trades(account_id=acc.account_id)
        assert acc_row is not None
        outcome = replay_account_trades(acc_row, trades, {"USD": 1.0, "CNY": 7.2})
        reused = await engine.recompute_account(acc.account_id, precomputed_outcome=outcome)
        assert reused is outcome
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_get_bars_5000_d1_fast_path_and_intraday_vwap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        base = datetime(2012, 1, 1, tzinfo=UTC)
        bars_5k = [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=base + timedelta(days=i),
                open=100.0 + i * 0.1,
                high=101.0 + i * 0.1,
                low=99.0 + i * 0.1,
                close=100.5 + i * 0.1,
                volume=1000.0 + i,
                amount=100500.0 + i * 10.0,
                source_id="test_seed",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
            for i in range(5000)
        ]
        await storage.write_bars(bars_5k)

        m5_base = datetime(2026, 12, 24, 1, 30, tzinfo=UTC)
        bars_m5 = [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.M5,
                adj_type=AdjustType.NONE,
                ts=m5_base + timedelta(minutes=5 * i),
                open=1500.0 + i,
                high=1505.0 + i,
                low=1498.0 + i,
                close=1502.0 + i,
                volume=500.0,
                amount=751000.0,
                source_id="test_seed",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
            for i in range(10)
        ]
        await storage.write_bars(bars_m5)
        monkeypatch.setattr(market_api, "_storage_engine", storage)
        market_api.invalidate_bars_cache()

        resp_d1 = await market_api.get_bars(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            limit=5000,
            start=None,
            end=None,
        )
        assert resp_d1.count == 5000
        assert resp_d1.bars[0].ts < resp_d1.bars[-1].ts

        resp_m5 = await market_api.get_bars(
            symbol="600519.SH",
            timeframe=Timeframe.M5,
            adj_type=AdjustType.NONE,
            limit=100,
            start=None,
            end=None,
        )
        assert resp_m5.count == 10
        assert resp_m5.has_intraday_data
        assert all(b.vwap is not None for b in resp_m5.bars)
    finally:
        await storage.close()


def test_zero_pseudo_async_routes_in_api_v1() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent.parent / "src" / "api" / "v1"
    pseudo: list[str] = []
    for f in sorted(root.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        for node in tree.body:
            if isinstance(node, ast.AsyncFunctionDef):
                is_route = any(
                    isinstance(d, ast.Call)
                    and isinstance(d.func, ast.Attribute)
                    and d.func.attr in ("get", "post", "put", "delete", "patch")
                    for d in node.decorator_list
                )
                if is_route and not any(
                    isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for n in ast.walk(node)
                ):
                    pseudo.append(f"{f.name}:{node.lineno} {node.name}")
    assert pseudo == []

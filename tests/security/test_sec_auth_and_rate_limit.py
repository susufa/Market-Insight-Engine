"""
tests/security/test_sec_auth_and_rate_limit.py
Consolidated domain test suite merged from:
  - test_auth_session_and_tiers_091.py
  - test_ml_auth_and_rate_limit_091.py
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import MIE_SESSION_COOKIE_NAME, resolve_auth_mode_summary
from api.v1 import market as market_api
from config.settings import get_settings
from core.security import clear_registered_secrets

# ==========================================================================
# Merged from test_auth_session_and_tiers_091.py
# ==========================================================================

def _env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    host: str = "127.0.0.1",
    enforce: bool = False,
    token: str = "",
) -> None:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_HOST", host)
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true" if enforce else "false")
    if token:
        monkeypatch.setenv("MIE_API_TOKEN", token)
    else:
        monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None


def test_session_cookie_lifecycle_and_sensitive_read_protection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = "sess-secret-091-xyz"
    _env(monkeypatch, tmp_path, enforce=True, token=token)
    try:
        assert resolve_auth_mode_summary(get_settings()) == "enforced_token"
        with TestClient(create_app()) as client:
            # Unauthenticated sensitive reads must fail closed with 401
            assert client.get("/api/v1/portfolio/accounts").status_code == 401
            assert client.get("/api/v1/news/providers").status_code == 401
            assert client.get("/api/v1/llm/config").status_code == 401
            assert client.get("/api/v1/system/info").status_code == 401
            assert client.get("/api/v1/system/logs").status_code == 401
            assert client.get("/api/v1/system/auth-status").json()["authenticated"] is False

            # URL query credentials strictly rejected
            assert (
                client.get(f"/api/v1/portfolio/accounts?token={token}").status_code == 401
            )

            # Wrong token rejected on POST /auth/session
            bad_sess = client.post(
                "/api/v1/system/auth/session",
                json={"token": "wrong-token"},
            )
            assert bad_sess.status_code == 401

            # Valid token exchanges for HttpOnly SameSite=Strict cookie
            ok_sess = client.post(
                "/api/v1/system/auth/session",
                json={"token": token},
            )
            assert ok_sess.status_code == 200
            assert ok_sess.json()["authenticated"] is True
            cookie_val = ok_sess.cookies.get(MIE_SESSION_COOKIE_NAME)
            assert cookie_val
            assert token not in cookie_val
            set_cookie_hdr = ok_sess.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie_hdr
            assert "samesite=strict" in set_cookie_hdr

            # Subsequent sensitive reads succeed via session cookie cleanly
            assert client.get("/api/v1/system/auth-status").json()["authenticated"] is True
            assert client.get("/api/v1/portfolio/accounts").status_code == 200
            assert client.get("/api/v1/news/providers").status_code == 200
            assert client.get("/api/v1/llm/config").status_code == 200

            # Cross-site POST rejected by CSRF guard even with valid cookie
            csrf_resp = client.post(
                "/api/v1/portfolio/accounts",
                json={"name": "Bad", "base_currency": "CNY", "initial_cash": "1000"},
                headers={"Sec-Fetch-Site": "cross-site"},
            )
            assert csrf_resp.status_code == 403

            # DELETE /auth/session revokes session cookie
            del_resp = client.delete("/api/v1/system/auth/session")
            assert del_resp.status_code == 200
            assert del_resp.json()["authenticated"] is False
            assert client.get("/api/v1/portfolio/accounts").status_code == 401
    finally:
        get_settings.cache_clear()


def test_open_local_and_non_loopback_fail_closed_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _env(monkeypatch, tmp_path, host="127.0.0.1", enforce=False, token="")
    try:
        assert resolve_auth_mode_summary(get_settings()) == "open_local"
        with TestClient(create_app()) as client:
            assert client.get("/api/v1/portfolio/accounts").status_code == 200
            assert client.get("/api/v1/system/auth-status").json()["auth_required"] is False
    finally:
        get_settings.cache_clear()

    _env(monkeypatch, tmp_path, host="0.0.0.0", enforce=False, token="")
    try:
        assert resolve_auth_mode_summary(get_settings()) == "non_loopback_fail_closed"
        with TestClient(create_app()) as client:
            assert client.get("/api/v1/portfolio/accounts").status_code == 401
            assert (
                client.post(
                    "/api/v1/system/auth/session",
                    json={"token": "any"},
                ).status_code
                == 503
            )
    finally:
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_ml_auth_and_rate_limit_091.py
# ==========================================================================

def _setup_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    enforce_token: bool = True,
    token: str = "ml-sec-token-091",
    host: str = "127.0.0.1",
) -> None:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_HOST", host)
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true" if enforce_token else "false")
    if token:
        monkeypatch.setenv("MIE_API_TOKEN", token)
    else:
        monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.setenv("MIE_TRUSTED_PROXIES", '["testclient"]')
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None


def test_ml_endpoints_require_auth_when_enforced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_env(monkeypatch, tmp_path, enforce_token=True, token="ml-sec-token-091")
    try:
        with TestClient(create_app()) as client:
            assert client.get("/api/v1/ml/status").status_code == 401
            assert client.get("/api/v1/ml/tasks").status_code == 401
            assert client.get("/api/v1/ml/models").status_code == 401
            assert (
                client.post(
                    "/api/v1/ml/train",
                    json={"symbol": "600519.SH", "horizons": [5], "model_family": "lgbm"},
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/api/v1/ml/arena/run",
                    json={"symbol": "600519.SH", "horizon": 5},
                ).status_code
                == 401
            )
            assert client.post("/api/v1/ml/plugins/scan").status_code == 401
            assert (
                client.patch("/api/v1/ml/models/m1", json={"is_default": True}).status_code
                == 401
            )
            assert client.delete("/api/v1/ml/models/m1").status_code == 401
            assert client.post("/api/v1/ml/tasks/t1/cancel").status_code == 401

            headers = {"Authorization": "Bearer ml-sec-token-091"}
            assert client.get("/api/v1/ml/status", headers=headers).status_code == 200
            assert client.post("/api/v1/ml/plugins/scan", headers=headers).status_code == 200
    finally:
        get_settings.cache_clear()


def test_ml_plugin_scan_rejects_unauthenticated_proxied_remote(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_env(monkeypatch, tmp_path, enforce_token=False, token="")
    try:
        with TestClient(create_app()) as client:
            resp = client.post(
                "/api/v1/ml/plugins/scan",
                headers={"X-Forwarded-For": "203.0.113.99"},
            )
            assert resp.status_code == 403
    finally:
        get_settings.cache_clear()


def test_ml_write_rate_limit_and_queue_capacity_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_env(monkeypatch, tmp_path, enforce_token=False, token="")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "2")
    monkeypatch.setenv("MIE_ENFORCE_LOOPBACK_RATE_LIMIT", "1")
    get_settings.cache_clear()
    try:
        with TestClient(create_app(), client=("127.0.0.1", 50000)) as client:
            r1 = client.post("/api/v1/ml/plugins/scan")
            r2 = client.post("/api/v1/ml/plugins/scan")
            r3 = client.post("/api/v1/ml/plugins/scan")
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers

        from api.v1.ml import _enforce_ml_capacity_and_cooldown

        async def _check_cap() -> None:
            fake_mgr = SimpleNamespace(
                list_tasks=lambda *_args, **_kw: _async_val(
                    [{"symbol": f"00000{i}.SZ", "status": "running"} for i in range(4)]
                )
            )
            with pytest.raises(Exception) as exc_info:
                await _enforce_ml_capacity_and_cooldown(
                    None, fake_mgr, action="train", symbol="600519.SH"
                )
            assert getattr(exc_info.value, "status_code", None) == 429

        import asyncio

        asyncio.run(_check_cap())
    finally:
        get_settings.cache_clear()


async def _async_val(val: object) -> object:
    return val

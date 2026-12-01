"""
tests/unit/test_api_system.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for the FastAPI application and system endpoints.

Verifies:
- GET /                     → Root status check
- GET /api/v1/system/health → Liveness probe
- GET /api/v1/system/info   → Runtime configuration metadata
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import app, create_app
from api.auth import resolve_active_api_token
from config.settings import get_settings
from core.version import APP_VERSION, STEP_VERSION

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

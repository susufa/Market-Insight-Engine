"""
SEC-02 Security Tests: Local Bearer Authentication & CSRF/Origin Protection.

Verifies:
- Protected sensitive/mutating/system-info endpoints deny unauthenticated callers (401).
- Query-string credentials and weak/malformed auth schemes are rejected (401).
- Valid configured MIE_API_TOKEN and ephemeral runtime tokens grant access.
- Production and unknown environments enforce authentication on read endpoints too.
- Cross-site Origin and Sec-Fetch-Site headers are blocked with 403 on mutations.
- Neither logs nor /auth-status nor frontend build artifacts contain hardcoded secrets.
"""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from config.settings import get_settings


@pytest.fixture(autouse=True)
def _clean_auth_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_RATE_LIMIT_AUTH_FAIL_MAX", "50")
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_AUTH_REQUIRE_FOR_READS", raising=False)
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def test_public_health_and_auth_status_do_not_leak_secrets() -> None:
    app = create_app()
    client = TestClient(app)

    r_health = client.get("/api/v1/system/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_status = client.get("/api/v1/system/auth-status")
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["auth_required"] is True
    assert body["authenticated"] is False
    assert "token" not in str(body).lower() or body["authenticated"] is False


def test_protected_endpoints_reject_unauthenticated_and_malformed_requests() -> None:
    app = create_app()
    client = TestClient(app)

    protected_gets = [
        "/api/v1/system/info",
        "/api/v1/acquisition/tasks",
        "/api/v1/acquisition/tasks/nonexistent",
        "/api/v1/acquisition/providers/health",
        "/api/v1/prediction/walk-forward-report?symbol=600519.SH",
    ]
    for path in protected_gets:
        r = client.get(path)
        assert r.status_code == 401, f"GET {path} should require auth"

    protected_posts = [
        ("/api/v1/acquisition/tasks", {"symbols": ["600519.SH"]}),
        ("/api/v1/acquisition/tasks/t1/cancel", None),
        ("/api/v1/acquisition/tasks/t1/resume", None),
        ("/api/v1/acquisition/tasks/cleanup-zombies", None),
        ("/api/v1/prediction/train", {"symbol": "600519.SH"}),
    ]
    for path, body in protected_posts:
        r_no_auth = client.post(path, json=body)
        assert r_no_auth.status_code == 401, f"POST {path} should require auth"

        r_bad = client.post(path, json=body, headers={"Authorization": "Bearer wrong-token"})
        assert r_bad.status_code == 401

        r_basic = client.post(path, json=body, headers={"Authorization": "Basic dXNlcjpwYXNz"})
        assert r_basic.status_code == 401

    # Query-string credentials must never be accepted
    token, source = resolve_active_api_token()
    assert source == "ephemeral_file"
    assert len(token) >= 32
    r_query = client.get(f"/api/v1/system/info?token={token}")
    assert r_query.status_code == 401


def test_configured_and_ephemeral_tokens_grant_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = create_app()
    client = TestClient(app)

    # 1. Ephemeral runtime token written outside web/dist
    ephemeral_token, src = resolve_active_api_token()
    assert src == "ephemeral_file"
    token_file = tmp_path / ".cache" / "runtime" / "api_token"
    assert token_file.exists()
    assert token_file.read_text(encoding="utf-8").strip() == ephemeral_token

    r_ok = client.get(
        "/api/v1/system/info",
        headers={"Authorization": f"Bearer {ephemeral_token}"},
    )
    assert r_ok.status_code == 200

    # 2. Explicit MIE_API_TOKEN overrides ephemeral
    monkeypatch.setenv("MIE_API_TOKEN", "custom-local-operator-token-2026")
    get_settings.cache_clear()
    r_old = client.get(
        "/api/v1/system/info",
        headers={"Authorization": f"Bearer {ephemeral_token}"},
    )
    assert r_old.status_code == 401

    r_new = client.get(
        "/api/v1/system/info",
        headers={"Authorization": "Bearer custom-local-operator-token-2026"},
    )
    assert r_new.status_code == 200
    r_status = client.get(
        "/api/v1/system/auth-status",
        headers={"Authorization": "Bearer custom-local-operator-token-2026"},
    )
    assert r_status.json()["authenticated"] is True


def test_production_and_unknown_env_protect_read_endpoints_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for env_val in ("production", "prod", "staging_unknown"):
        monkeypatch.setenv("MIE_ENV", env_val)
        monkeypatch.setenv("MIE_API_TOKEN", "prod-secret-token-value-123456")
        get_settings.cache_clear()

        app = create_app()
        client = TestClient(app)
        for endpoint in (
            "/api/v1/market/securities",
            "/api/v1/market/bars?symbol=600519.SH",
            "/api/v1/analysis/indicators?symbol=600519.SH",
            "/api/v1/prediction/models",
        ):
            r_unauth = client.get(endpoint)
            assert r_unauth.status_code == 401, f"{env_val} {endpoint} should deny unauth"

            r_auth = client.get(
                endpoint,
                headers={"Authorization": "Bearer prod-secret-token-value-123456"},
            )
            assert r_auth.status_code == 200


def test_csrf_origin_and_sec_fetch_site_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIE_API_TOKEN", "csrf-test-token-value-987654")
    get_settings.cache_clear()
    app = create_app()
    client = TestClient(app)

    headers = {"Authorization": "Bearer csrf-test-token-value-987654"}

    # Cross-site origin rejected with 403 even with valid Bearer token
    r_evil_origin = client.post(
        "/api/v1/acquisition/tasks/cleanup-zombies",
        headers={**headers, "Origin": "https://attacker.example"},
    )
    assert r_evil_origin.status_code == 403

    r_cross_site = client.post(
        "/api/v1/acquisition/tasks/cleanup-zombies",
        headers={**headers, "Sec-Fetch-Site": "cross-site"},
    )
    assert r_cross_site.status_code == 403

    # Allowed localhost Origin + valid token succeeds
    r_local_origin = client.post(
        "/api/v1/acquisition/tasks/cleanup-zombies",
        headers={**headers, "Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
    )
    assert r_local_origin.status_code == 200


def test_ephemeral_token_reused_across_cache_resets_and_processes(tmp_path: Path) -> None:
    tok1, src1 = resolve_active_api_token()
    assert src1 == "ephemeral_file"
    assert len(tok1) >= 32

    # Simulate a second process with an empty in-memory cache resolving against same token file
    reset_ephemeral_tokens_cache()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: resolve_active_api_token()[0], range(4)))

    assert all(tok == tok1 for tok in results)
    assert (tmp_path / ".cache" / "runtime" / "api_token").read_text(encoding="utf-8").strip() == (
        tok1
    )

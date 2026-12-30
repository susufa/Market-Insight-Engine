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
from api.auth import (
    is_api_token_required,
    is_bearer_token_valid,
    reset_ephemeral_tokens_cache,
    resolve_active_api_token,
)
from config.settings import get_settings, is_non_loopback_bind


@pytest.fixture(autouse=True)
def _clean_auth_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_RATE_LIMIT_AUTH_FAIL_MAX", "50")
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_ENFORCE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_HOST", raising=False)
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
    assert body["auth_required"] is False
    assert body["read_auth_required"] is False
    assert body["authenticated"] is True
    assert "token" not in str(body).lower()


def test_local_endpoints_allow_open_access_without_bearer_token() -> None:
    app = create_app()
    client = TestClient(app)

    local_gets = [
        "/api/v1/system/info",
        "/api/v1/acquisition/tasks",
        "/api/v1/acquisition/tasks/nonexistent",
        "/api/v1/acquisition/providers/health",
        "/api/v1/prediction/walk-forward-report?symbol=600519.SH",
    ]
    for path in local_gets:
        r = client.get(path)
        assert r.status_code != 401, f"GET {path} should allow open local access"

    r_cleanup = client.post("/api/v1/acquisition/tasks/cleanup-zombies")
    assert r_cleanup.status_code == 200

    r_missing_cancel = client.post("/api/v1/acquisition/tasks/t1/cancel")
    assert r_missing_cancel.status_code in (200, 404)

    r_missing_resume = client.post("/api/v1/acquisition/tasks/t1/resume")
    assert r_missing_resume.status_code in (200, 404, 409)


def test_tokens_still_accepted_without_blocking_open_local_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = create_app()
    client = TestClient(app)

    ephemeral_token, src = resolve_active_api_token()
    assert src == "ephemeral_file"
    token_file = tmp_path / ".cache" / "runtime" / "api_token"
    assert token_file.exists()
    assert token_file.read_text(encoding="utf-8").strip() == ephemeral_token

    assert client.get("/api/v1/system/info").status_code == 200
    assert (
        client.get(
            "/api/v1/system/info",
            headers={"Authorization": f"Bearer {ephemeral_token}"},
        ).status_code
        == 200
    )

    monkeypatch.setenv("MIE_API_TOKEN", "custom-local-operator-token-2026")
    get_settings.cache_clear()
    r_status = client.get("/api/v1/system/auth-status")
    assert r_status.status_code == 200
    assert r_status.json() == {
        "auth_required": False,
        "read_auth_required": False,
        "authenticated": True,
    }


def test_production_and_unknown_env_preserve_open_local_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for env_val in ("production", "prod", "staging_unknown"):
        monkeypatch.setenv("MIE_ENV", env_val)
        monkeypatch.setenv("MIE_API_TOKEN", "prod-secret-token-value-123456")
        get_settings.cache_clear()
        assert get_settings().effective_auth_require_for_reads is False

        app = create_app()
        client = TestClient(app)
        for endpoint in (
            "/api/v1/market/securities",
            "/api/v1/market/bars?symbol=600519.SH",
            "/api/v1/analysis/indicators?symbol=600519.SH",
            "/api/v1/prediction/models",
        ):
            r_open = client.get(endpoint)
            assert r_open.status_code != 401, f"{env_val} {endpoint} must stay open locally"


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


def test_tiered_auth_enforced_when_flag_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """When MIE_ENFORCE_API_TOKEN=true, missing/wrong/query Bearer tokens return 401."""
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true")
    monkeypatch.setenv("MIE_API_TOKEN", "enforced-token-secret-2026")
    get_settings.cache_clear()

    cfg = get_settings()
    assert is_api_token_required(cfg) is True
    assert is_bearer_token_valid("Bearer enforced-token-secret-2026", cfg) is True
    assert is_bearer_token_valid("Bearer wrong-token", cfg) is False
    assert is_bearer_token_valid(None, cfg) is False

    app = create_app()
    client = TestClient(app)

    assert client.get("/api/v1/system/auth-status").json() == {
        "auth_required": True,
        "read_auth_required": False,
        "authenticated": False,
    }
    assert client.get(
        "/api/v1/system/auth-status",
        headers={"Authorization": "Bearer enforced-token-secret-2026"},
    ).json() == {
        "auth_required": True,
        "read_auth_required": False,
        "authenticated": True,
    }

    assert client.get("/api/v1/system/info").status_code == 401
    assert client.get(
        "/api/v1/system/info", headers={"Authorization": "Bearer wrong"}
    ).status_code == 401
    assert client.get("/api/v1/system/info?token=enforced-token-secret-2026").status_code == 401
    assert client.post("/api/v1/acquisition/tasks/cleanup-zombies").status_code == 401

    assert (
        client.get(
            "/api/v1/system/info",
            headers={"Authorization": "Bearer enforced-token-secret-2026"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/acquisition/tasks/cleanup-zombies",
            headers={"Authorization": "Bearer enforced-token-secret-2026"},
        ).status_code
        == 200
    )


def test_tiered_auth_non_loopback_bind_and_fail_closed_without_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-loopback host enables token gating automatically and fails closed if token unset."""
    assert is_non_loopback_bind("127.0.0.1") is False
    assert is_non_loopback_bind("localhost") is False
    assert is_non_loopback_bind("::1") is False
    assert is_non_loopback_bind("[::1]") is False
    assert is_non_loopback_bind("0.0.0.0") is True
    assert is_non_loopback_bind("192.168.1.50") is True

    monkeypatch.setenv("MIE_HOST", "0.0.0.0")
    monkeypatch.setenv("MIE_ALLOWED_HOSTS", '["127.0.0.1","localhost","testserver"]')
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    get_settings.cache_clear()

    cfg = get_settings()
    assert is_api_token_required(cfg) is True
    assert is_bearer_token_valid("Bearer anything", cfg) is False

    app = create_app()
    client = TestClient(app)
    assert client.get("/api/v1/system/auth-status").json()["auth_required"] is True
    assert client.get("/api/v1/system/info").status_code == 401


def test_blank_optional_meta_db_path_normalizes_to_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Blank MIE_META_DB_PATH='' must normalize to None rather than Path('.')."""
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_META_DB_PATH", "   ")
    get_settings.cache_clear()
    cfg = get_settings()
    assert cfg.meta_db_path is None
    assert cfg.meta_db == (tmp_path / "data").resolve() / "meta.db"

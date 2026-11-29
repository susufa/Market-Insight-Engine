"""
SEC-03 Security Tests: API Rate Limiting & Abuse Protection.

Verifies:
- Low-frequency calls pass within quota.
- High-frequency calls trigger HTTP 429 with `Retry-After`.
- Independent rate-limit buckets (read vs heavy vs write).
- Auth failure lockout (429 after repeated invalid Bearer tokens).
- Window recovery once timestamps expire.
- Untrusted `X-Forwarded-For` spoofing cannot bypass rate limits.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from api.rate_limit import SlidingWindowRateLimiter, extract_client_ip
from config.settings import Settings, get_settings


@pytest.fixture(autouse=True)
def _clean_rl_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_API_TOKEN", "rate-limit-test-token-123456")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("MIE_RATE_LIMIT_WINDOW_SECONDS", "60")
    monkeypatch.setenv("MIE_RATE_LIMIT_READ_MAX", "4")
    monkeypatch.setenv("MIE_RATE_LIMIT_HEAVY_MAX", "2")
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "2")
    monkeypatch.setenv("MIE_RATE_LIMIT_AUTH_FAIL_MAX", "3")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def test_sliding_window_limiter_recovers_after_window() -> None:
    clock = [100.0]
    limiter = SlidingWindowRateLimiter(time_fn=lambda: clock[0])

    assert limiter.check_and_consume("read", "10.0.0.1", limit=2, window_seconds=10)[0] is True
    clock[0] = 101.0
    assert limiter.check_and_consume("read", "10.0.0.1", limit=2, window_seconds=10)[0] is True

    allowed, remaining, retry_after = limiter.check_and_consume(
        "read", "10.0.0.1", limit=2, window_seconds=10
    )
    assert allowed is False
    assert remaining == 0
    assert retry_after >= 1

    # Different client IP remains unaffected
    assert limiter.check_and_consume("read", "10.0.0.2", limit=2, window_seconds=10)[0] is True

    # Advance past first hit expiration (100.0 + 10.0 = 110.0)
    clock[0] = 110.1
    assert limiter.check_and_consume("read", "10.0.0.1", limit=2, window_seconds=10)[0] is True


def test_read_and_write_buckets_independent_and_return_429() -> None:
    app = create_app()
    client = TestClient(app)
    headers = {"Authorization": "Bearer rate-limit-test-token-123456"}

    # Write bucket cap = 2
    r1 = client.post("/api/v1/acquisition/tasks/cleanup-zombies", headers=headers)
    r2 = client.post("/api/v1/acquisition/tasks/cleanup-zombies", headers=headers)
    assert r1.status_code == 200
    assert r2.status_code == 200
    r_write_429 = client.post("/api/v1/acquisition/tasks/cleanup-zombies", headers=headers)
    assert r_write_429.status_code == 429
    assert int(r_write_429.headers["Retry-After"]) >= 1

    # Read bucket cap = 4 remains unaffected
    for _ in range(4):
        assert client.get("/api/v1/market/securities").status_code == 200
    r_read_429 = client.get("/api/v1/market/securities")
    assert r_read_429.status_code == 429
    assert int(r_read_429.headers["Retry-After"]) >= 1


def test_heavy_bucket_rate_limited_independently() -> None:
    app = create_app()
    client = TestClient(app)
    headers = {"Authorization": "Bearer rate-limit-test-token-123456"}

    assert client.get("/api/v1/analysis/breadth").status_code == 200
    assert client.get("/api/v1/analysis/sectors").status_code == 200
    r_heavy_429 = client.get("/api/v1/analysis/breadth")
    assert r_heavy_429.status_code == 429

    # Protected read endpoint remains available
    assert client.get("/api/v1/system/info", headers=headers).status_code == 200


def test_auth_failure_lockout_and_xff_spoofing_ignored() -> None:
    app = create_app()
    client = TestClient(app)

    # Spoofing X-Forwarded-For with untrusted peer must NOT evade auth failure bucket (cap=3)
    for idx in range(3):
        r = client.get(
            "/api/v1/system/info",
            headers={
                "Authorization": f"Bearer wrong-{idx}",
                "X-Forwarded-For": f"198.51.100.{idx + 1}",
            },
        )
        assert r.status_code == 401

    r_locked = client.get(
        "/api/v1/system/info",
        headers={
            "Authorization": "Bearer wrong-final",
            "X-Forwarded-For": "203.0.113.99",
        },
    )
    assert r_locked.status_code == 429
    assert int(r_locked.headers["Retry-After"]) >= 1


def _make_xff_request(peer_ip: str, xff_value: str | None) -> Request:
    headers = []
    if xff_value is not None:
        headers.append((b"x-forwarded-for", xff_value.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/system/info",
        "headers": headers,
        "client": (peer_ip, 12345),
    }
    return Request(scope)


def test_xff_rightmost_untrusted_ip_prevents_spoofing_and_supports_cidr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = Settings(trusted_proxies=["10.0.0.0/8"])
    # Spoofed leftmost IP must NOT override rightmost client IP appended by trusted proxy
    assert (
        extract_client_ip(_make_xff_request("10.0.0.1", "198.51.100.1, 203.0.113.5"), cfg)
        == "203.0.113.5"
    )
    # Multi-hop trusted proxy chain skips intermediate trusted proxy on the right
    assert (
        extract_client_ip(
            _make_xff_request("10.0.0.1", "198.51.100.9, 203.0.113.5, 10.0.0.2"), cfg
        )
        == "203.0.113.5"
    )
    # Unparseable/junk XFF falls back safely instead of creating arbitrary bucket keys
    assert extract_client_ip(_make_xff_request("10.0.0.1", "not-an-ip"), cfg) == "10.0.0.1"
    # All-trusted chain falls back cleanly to leftmost trusted proxy
    assert extract_client_ip(_make_xff_request("10.0.0.1", "10.0.0.5, 10.0.0.2"), cfg) == "10.0.0.5"

    # End-to-end API auth-failure lockout cannot be bypassed by forging leftmost XFF
    monkeypatch.setenv("MIE_TRUSTED_PROXIES", '["testclient"]')
    get_settings.cache_clear()
    app = create_app()
    client = TestClient(app)

    for idx in range(3):
        r = client.get(
            "/api/v1/system/info",
            headers={
                "Authorization": f"Bearer wrong-{idx}",
                "X-Forwarded-For": f"198.51.100.{idx + 10}, 203.0.113.5",
            },
        )
        assert r.status_code == 401

    r_locked = client.get(
        "/api/v1/system/info",
        headers={
            "Authorization": "Bearer wrong-bypass",
            "X-Forwarded-For": "198.51.100.99, 203.0.113.5",
        },
    )
    assert r_locked.status_code == 429


def test_sliding_window_limiter_prunes_empty_and_caps_max_keys() -> None:
    clock = [100.0]
    limiter = SlidingWindowRateLimiter(time_fn=lambda: clock[0], max_keys=50)

    # is_blocked on unseen keys must never allocate entries
    blocked, _ = limiter.is_blocked("read", "192.0.2.1", limit=5, window_seconds=10)
    assert blocked is False
    assert limiter.active_key_count == 0

    for i in range(200):
        clock[0] = 100.0 + i * 0.01
        allowed, _, _ = limiter.check_and_consume(
            "read", f"198.18.0.{i}", limit=5, window_seconds=10
        )
        assert allowed is True
        assert limiter.active_key_count <= 50

    assert limiter.active_key_count == 50

    # Advance clock past window; inspecting keys prunes empty buckets
    clock[0] = 200.0
    for i in range(150, 200):
        limiter.is_blocked("read", f"198.18.0.{i}", limit=5, window_seconds=10)
    assert limiter.active_key_count == 0

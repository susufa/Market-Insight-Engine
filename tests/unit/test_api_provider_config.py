"""
tests/unit/test_api_provider_config.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for Step 5 endpoints:
- GET/PUT /api/v1/system/provider-config (auth, masking, keep/clear, ACL, SSRF)
- OPTIONS CORS preflight allowing PUT
- POST /api/v1/acquisition/providers/test (connectivity probe, SSL/rate-limit/SSRF)
- AcquisitionTaskManager elapsed/ETA/current_symbol & SSE task events stream
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.acquisition as acq_module
import api.v1.market as market_module
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import Timeframe
from core.exceptions import DataSourceRateLimitError
from core.provider_config import get_provider_secrets_path
from storage.composite_engine import CompositeStorageEngine

_TEST_TOKEN = "step5_test_bearer_token_abcdef_1234567890"


@pytest.fixture
def isolated_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, dict[str, str], Path], None, None]:
    """Provide an isolated FastAPI TestClient with temp data/cache roots and auth token."""
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _TEST_TOKEN)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    orig_engine = market_module._storage_engine
    orig_mgr = acq_module._task_manager
    market_module._storage_engine = None
    acq_module._task_manager = None

    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}

    try:
        yield client, headers, cache_root
    finally:
        if acq_module._task_manager is not None:
            asyncio.run(acq_module._task_manager.shutdown())
        acq_module._task_manager = orig_mgr
        if (
            market_module._storage_engine is not None
            and market_module._storage_engine is not orig_engine
        ):
            asyncio.run(market_module._storage_engine.close())
        market_module._storage_engine = orig_engine
        get_settings.cache_clear()
        reset_ephemeral_tokens_cache()


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch, ip: str = "93.184.216.34") -> None:
    def _fake_getaddrinfo(
        host: str, port: Any, *args: Any, **kwargs: Any
    ) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443)))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def test_provider_config_allows_open_local_access(
    isolated_api: tuple[TestClient, dict[str, str], Path],
) -> None:
    client, _headers, _cache = isolated_api

    r_get = client.get("/api/v1/system/provider-config")
    assert r_get.status_code == 200

    r_put = client.put("/api/v1/system/provider-config", json={"akshare": {"enabled": True}})
    assert r_put.status_code == 200


def test_cors_preflight_allows_put(
    isolated_api: tuple[TestClient, dict[str, str], Path],
) -> None:
    client, _headers, _cache = isolated_api
    resp = client.options(
        "/api/v1/system/provider-config",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "PUT",
        },
    )
    assert resp.status_code == 200
    allow_methods = resp.headers.get("access-control-allow-methods", "")
    assert "PUT" in [m.strip().upper() for m in allow_methods.split(",")]


def test_provider_config_put_get_masking_keep_and_clear(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, cache_root = isolated_api
    _mock_public_dns(monkeypatch)

    # 1. Save secret tokens & public HTTPS endpoint
    tushare_secret = "ts_super_secret_token_9876"
    custom_secret = "cu_secret_key_4321"
    r_put = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={
            "akshare": {"enabled": True},
            "tushare": {"enabled": True, "token": tushare_secret},
            "custom": {
                "enabled": True,
                "base_url": "https://api.example.com/v1",
                "token": custom_secret,
            },
        },
    )
    assert r_put.status_code == 200
    body = r_put.json()
    assert tushare_secret not in r_put.text
    assert custom_secret not in r_put.text
    assert body["tushare"] == {
        "enabled": True,
        "token_configured": True,
        "token_masked": "****9876",
    }
    assert body["custom"] == {
        "enabled": True,
        "base_url": "https://api.example.com/v1",
        "token_configured": True,
        "token_masked": "****4321",
    }

    # Secrets file resides strictly under isolated cache/runtime/
    secrets_path = get_provider_secrets_path(get_settings())
    assert secrets_path == (cache_root / "runtime" / "provider_secrets.json").resolve()
    assert secrets_path.exists()

    # 2. GET returns the same masked view
    r_get = client.get("/api/v1/system/provider-config", headers=headers)
    assert r_get.status_code == 200
    assert tushare_secret not in r_get.text
    assert r_get.json()["tushare"]["token_masked"] == "****9876"

    # 3. Omitting token (None) preserves the stored token
    r_keep = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"tushare": {"enabled": False}},
    )
    assert r_keep.status_code == 200
    assert r_keep.json()["tushare"] == {
        "enabled": False,
        "token_configured": True,
        "token_masked": "****9876",
    }

    # 4. Empty string explicitly clears stored token
    r_clear = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"tushare": {"token": ""}},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["tushare"] == {
        "enabled": False,
        "token_configured": False,
        "token_masked": None,
    }


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://api.example.com/v1",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.12/internal",
        "https://user:pass@api.example.com/v1",
    ],
)
def test_provider_config_ssrf_literal_and_scheme_blocked(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    bad_url: str,
) -> None:
    client, headers, _cache = isolated_api
    resp = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"custom": {"enabled": True, "base_url": bad_url}},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_REQUEST"


def test_provider_config_ssrf_dns_private_ip_blocked(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, _cache = isolated_api
    _mock_public_dns(monkeypatch, ip="192.168.1.50")

    resp = client.put(
        "/api/v1/system/provider-config",
        headers=headers,
        json={"custom": {"enabled": True, "base_url": "https://rebind.example.com/v1"}},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "INVALID_REQUEST"


def test_provider_connectivity_probe_auth_success_and_error_mapping(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, _cache = isolated_api

    # 1. Open local call without Bearer header works
    monkeypatch.setattr(AKShareProvider, "check_health", AsyncMock(return_value=True))
    r_open = client.post("/api/v1/acquisition/providers/test", json={"provider_id": "akshare"})
    assert r_open.status_code == 200

    # 2. AKShare probe success with headers
    monkeypatch.setattr(AKShareProvider, "check_health", AsyncMock(return_value=True))
    r_ok = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "akshare"},
    )
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["ok"] is True
    assert d_ok["error_code"] is None
    assert d_ok["latency_ms"] >= 0.0

    # 3. SSL error mapping
    monkeypatch.setattr(
        AKShareProvider,
        "check_health",
        AsyncMock(side_effect=ssl.SSLError("CERTIFICATE_VERIFY_FAILED")),
    )
    r_ssl = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "akshare"},
    )
    assert r_ssl.status_code == 200
    assert r_ssl.json()["ok"] is False
    assert r_ssl.json()["error_code"] == "DATA_SOURCE_SSL_ERROR"

    # 4. Rate-limit error mapping
    monkeypatch.setattr(
        AKShareProvider,
        "check_health",
        AsyncMock(side_effect=DataSourceRateLimitError("akshare", retry_after=15.0)),
    )
    r_rl = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "akshare"},
    )
    assert r_rl.status_code == 200
    assert r_rl.json()["ok"] is False
    assert r_rl.json()["error_code"] == "DATA_SOURCE_RATE_LIMITED"

    # 5. SSRF URL rejected on direct test endpoint
    r_ssrf = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "custom", "base_url": "http://127.0.0.1:9000/hook"},
    )
    assert r_ssrf.status_code == 422
    assert r_ssrf.json()["code"] == "INVALID_REQUEST"

    # 6. Custom HTTPS endpoint probe with public DNS & mocked httpx.AsyncClient
    _mock_public_dns(monkeypatch, ip="93.184.216.34")
    captured_kwargs: dict[str, Any] = {}

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.update(kwargs)

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            return httpx.Response(status_code=200, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    r_custom = client.post(
        "/api/v1/acquisition/providers/test",
        headers=headers,
        json={"provider_id": "custom", "base_url": "https://api.example.com/ping"},
    )
    assert r_custom.status_code == 200
    assert r_custom.json()["ok"] is True
    assert captured_kwargs.get("follow_redirects") is False


def test_task_progress_metrics_and_sse_stream_termination(
    isolated_api: tuple[TestClient, dict[str, str], Path],
    tmp_path: Path,
) -> None:
    client, headers, _cache = isolated_api

    async def _seed_and_check() -> str:
        engine = CompositeStorageEngine(
            data_root=tmp_path / "data",
            meta_db_path=tmp_path / "data" / "metadata" / "mie_meta.db",
        )
        await engine.initialise()
        market_module._storage_engine = engine
        registry = ProviderRegistry(environment="development", allow_mock=True)
        service = AcquisitionService(registry=registry, storage=engine)
        manager = AcquisitionTaskManager(service=service, storage=engine)
        acq_module._task_manager = manager

        task_id = await manager.create_task(
            symbols=["600519.SH", "000001.SZ"],
            timeframe=Timeframe.D1,
            start_date=datetime(2024, 1, 1, tzinfo=UTC),
            end_date=datetime(2024, 12, 31, tzinfo=UTC),
        )
        # Simulate task started 10s ago with 1/2 items done
        started_at = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_tasks
            SET status = 'RUNNING', started_at = ?, completed_symbols = 1, failed_symbols = 0
            WHERE task_id = ?;
            """,
            (started_at, task_id),
        )
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_task_items
            SET status = 'SUCCESS'
            WHERE task_id = ? AND symbol = '600519.SH';
            """,
            (task_id,),
        )
        await engine.sqlite.conn.commit()

        in_prog = await manager.get_task_status(task_id)
        assert in_prog is not None
        assert in_prog["progress_percent"] == pytest.approx(50.0)
        assert in_prog["elapsed_seconds"] is not None
        assert in_prog["elapsed_seconds"] >= 9.0
        assert in_prog["eta_seconds"] is not None
        assert in_prog["eta_seconds"] > 0.0
        assert in_prog["current_symbol"] == "000001.SZ"

        # Transition task to terminal SUCCESS state so SSE terminates immediately
        finished_at = datetime.now(UTC).isoformat()
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_tasks
            SET status = 'SUCCESS', finished_at = ?, completed_symbols = 2
            WHERE task_id = ?;
            """,
            (finished_at, task_id),
        )
        await engine.sqlite.conn.execute(
            """
            UPDATE acquisition_task_items
            SET status = 'SUCCESS'
            WHERE task_id = ?;
            """,
            (task_id,),
        )
        await engine.sqlite.conn.commit()

        done_rec = await manager.get_task_status(task_id)
        assert done_rec is not None
        assert done_rec["eta_seconds"] == 0.0
        assert done_rec["current_symbol"] is None
        return task_id

    task_id = asyncio.run(_seed_and_check())

    # Stream SSE events for terminal task -> emits snapshot and closes cleanly
    with client.stream(
        "GET",
        f"/api/v1/acquisition/tasks/{task_id}/events",
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        lines = [line for line in resp.iter_lines() if line.startswith("data: ")]

    assert len(lines) == 1
    payload = json.loads(lines[0].removeprefix("data: "))
    assert payload["task_id"] == task_id
    assert payload["status"] == "SUCCESS"
    assert payload["progress_percent"] == 100.0
    assert payload["eta_seconds"] == 0.0
    assert payload["current_symbol"] is None

    # Nonexistent task -> 404 NOT_FOUND
    r_missing = client.get(
        "/api/v1/acquisition/tasks/task_missing_999/events",
        headers=headers,
    )
    assert r_missing.status_code == 404
    assert r_missing.json()["code"] == "NOT_FOUND"

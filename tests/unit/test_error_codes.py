"""
tests/unit/test_error_codes.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests verifying unified ErrorCode enum, structured exception handlers,
and sensitive-data redaction inside error `meta` payloads (Step 4).
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.exceptions import (
    DataQualityError,
    DataSourceRateLimitError,
    DataSourceSchemaChangedError,
    DataSourceSSLError,
    DataSourceUnavailableError,
    DiskSpaceLowError,
    ErrorCode,
    GPUOutOfMemoryError,
    GPUUnavailableError,
    InvalidRequestError,
    MIEError,
    ModelIntegrityError,
    NoLocalDataError,
    NotFoundError,
    StorageCorruptionError,
)


@pytest.fixture(autouse=True)
def _isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / ".cache"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_API_TOKEN", "error-code-test-token-123456")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def test_error_code_enum_contains_all_contract_codes() -> None:
    expected = {
        "MIE_ERROR",
        "INVALID_REQUEST",
        "VALIDATION_ERROR",
        "NOT_FOUND",
        "INTERNAL_ERROR",
        "AUTH_REQUIRED",
        "AUTH_INVALID_TOKEN",
        "AUTH_LOCKED",
        "RATE_LIMIT_EXCEEDED",
        "DATA_SOURCE_UNAVAILABLE",
        "DATA_SOURCE_RATE_LIMITED",
        "DATA_SOURCE_SSL_ERROR",
        "DATA_SOURCE_SCHEMA_CHANGED",
        "NO_LOCAL_DATA",
        "DATA_QUALITY_REJECTED",
        "DATA_LEAKAGE_DETECTED",
        "STORAGE_ATOMIC_WRITE_FAILED",
        "STORAGE_CORRUPTION",
        "STORAGE_DISK_SPACE_LOW",
        "MODEL_INTEGRITY_ERROR",
        "PREDICTION_POOL_EXHAUSTED",
        "PREDICTION_TIMEOUT",
        "SMALL_SAMPLE_WARNING",
        "GPU_UNAVAILABLE",
        "GPU_OOM",
    }
    assert expected.issubset({code.value for code in ErrorCode})


def test_mie_error_subclasses_map_to_structured_http_responses() -> None:
    app = create_app()

    cases: list[tuple[str, MIEError, int, str, dict[str, object]]] = [
        (
            "/api/v1/_err/rate_limit",
            DataSourceRateLimitError("akshare", retry_after=12.5),
            429,
            ErrorCode.DATA_SOURCE_RATE_LIMITED,
            {"source_id": "akshare", "retry_after": 12.5},
        ),
        (
            "/api/v1/_err/ssl",
            DataSourceSSLError("eastmoney", "cert verify failed"),
            502,
            ErrorCode.DATA_SOURCE_SSL_ERROR,
            {"source_id": "eastmoney"},
        ),
        (
            "/api/v1/_err/unavailable",
            DataSourceUnavailableError("sina", "timeout"),
            503,
            ErrorCode.DATA_SOURCE_UNAVAILABLE,
            {"source_id": "sina"},
        ),
        (
            "/api/v1/_err/schema",
            DataSourceSchemaChangedError("akshare", "missing close"),
            502,
            ErrorCode.DATA_SOURCE_SCHEMA_CHANGED,
            {"source_id": "akshare"},
        ),
        (
            "/api/v1/_err/no_local",
            NoLocalDataError("600519.SH"),
            404,
            ErrorCode.NO_LOCAL_DATA,
            {"symbol": "600519.SH"},
        ),
        (
            "/api/v1/_err/not_found",
            NotFoundError("Security", "000001.SZ"),
            404,
            ErrorCode.NOT_FOUND,
            {"resource": "Security", "identifier": "000001.SZ"},
        ),
        (
            "/api/v1/_err/invalid",
            InvalidRequestError("bad symbol"),
            422,
            ErrorCode.INVALID_REQUEST,
            {},
        ),
        (
            "/api/v1/_err/quality",
            DataQualityError("600519.SH", "negative price"),
            422,
            ErrorCode.DATA_QUALITY_REJECTED,
            {"symbol": "600519.SH"},
        ),
        (
            "/api/v1/_err/model_integrity",
            ModelIntegrityError("sha256 mismatch"),
            500,
            ErrorCode.MODEL_INTEGRITY_ERROR,
            {},
        ),
        (
            "/api/v1/_err/gpu_unavail",
            GPUUnavailableError(),
            503,
            ErrorCode.GPU_UNAVAILABLE,
            {},
        ),
        (
            "/api/v1/_err/gpu_oom",
            GPUOutOfMemoryError("lgbm"),
            503,
            ErrorCode.GPU_OOM,
            {"model_name": "lgbm"},
        ),
        (
            "/api/v1/_err/disk",
            DiskSpaceLowError(0.4, 2.0),
            507,
            ErrorCode.STORAGE_DISK_SPACE_LOW,
            {},
        ),
    ]

    def _register_error_route(path: str, exc_to_raise: MIEError) -> None:
        @app.get(path)
        async def _raise() -> None:
            raise exc_to_raise

    for route_path, exc_instance, _status, _code, _meta in cases:
        _register_error_route(route_path, exc_instance)

    client = TestClient(app, raise_server_exceptions=False)
    for route_path, _exc, expected_status, expected_code, expected_meta in cases:
        resp = client.get(route_path)
        assert resp.status_code == expected_status
        body = resp.json()
        assert body["code"] == expected_code
        assert isinstance(body["detail"], str) and len(body["detail"]) > 0
        assert body["meta"] == expected_meta
        assert isinstance(body["request_id"], str) and len(body["request_id"]) > 0
        if expected_code == ErrorCode.DATA_SOURCE_RATE_LIMITED:
            assert resp.headers.get("Retry-After") == "13"


def test_error_meta_and_storage_details_are_sanitized() -> None:
    app = create_app()

    @app.get("/api/v1/_err/leaky_meta")
    async def _leaky() -> None:
        raise MIEError(
            "Failed with Bearer supersecret_tok_999 at C:\\Users\\alice\\db.sqlite",
            code=ErrorCode.MIE_ERROR,
            meta={
                "token_hint": "Bearer secret_token_abc123",
                "host_path": "C:\\Users\\alice\\secrets\\key.pem",
                "unix_path": "/Users/alice/private/data.db",
                "nested": {"safe_count": 3, "raw": "/etc/passwd"},
            },
            http_status=400,
        )

    @app.get("/api/v1/_err/storage_leak")
    async def _storage_leak() -> None:
        raise StorageCorruptionError("C:\\Users\\alice\\production\\secret.parquet")

    client = TestClient(app, raise_server_exceptions=False)

    r_meta = client.get("/api/v1/_err/leaky_meta")
    assert r_meta.status_code == 400
    body = r_meta.json()
    assert set(body.keys()) >= {"code", "detail", "meta", "request_id"}
    assert "supersecret_tok_999" not in body["detail"]
    assert "C:\\Users\\alice" not in body["detail"]
    assert "secret_token_abc123" not in str(body["meta"])
    assert "C:\\Users\\alice" not in str(body["meta"])
    assert "/Users/alice" not in str(body["meta"])
    assert "/etc/passwd" not in str(body["meta"])
    assert body["meta"]["nested"]["safe_count"] == 3

    r_stor = client.get("/api/v1/_err/storage_leak")
    assert r_stor.status_code == 500
    stor_body = r_stor.json()
    assert stor_body["code"] == ErrorCode.STORAGE_CORRUPTION
    assert stor_body["meta"] == {}
    assert "C:\\Users\\alice" not in stor_body["detail"]


def test_http_and_validation_handlers_include_structured_code_and_meta() -> None:
    app = create_app()
    client = TestClient(app, raise_server_exceptions=False)

    # 401 missing auth -> AUTH_REQUIRED
    r_unauth = client.get("/api/v1/system/info")
    assert r_unauth.status_code == 401
    b_unauth = r_unauth.json()
    assert b_unauth["code"] == ErrorCode.AUTH_REQUIRED
    assert b_unauth["meta"] == {}
    assert "request_id" in b_unauth

    # 401 query token -> AUTH_INVALID_TOKEN
    r_query = client.get("/api/v1/system/info?token=badtok")
    assert r_query.status_code == 401
    b_query = r_query.json()
    assert b_query["code"] == ErrorCode.AUTH_INVALID_TOKEN
    assert b_query["meta"] == {}

    # 422 validation error -> VALIDATION_ERROR + meta + errors
    r_val = client.get("/api/v1/market/bars")
    assert r_val.status_code == 422
    b_val = r_val.json()
    assert b_val["code"] == ErrorCode.VALIDATION_ERROR
    assert isinstance(b_val["meta"], dict) and b_val["meta"]["error_count"] >= 1
    assert isinstance(b_val["errors"], list) and len(b_val["errors"]) >= 1
    assert "request_id" in b_val

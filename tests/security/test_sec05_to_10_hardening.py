"""
SEC-05..SEC-10 Security Tests:
- SEC-05: Strict parameter validation (dates, range, horizon, task_id, status, model_name).
- SEC-06: Sanitized exception handling, path redaction, X-Request-ID correlation.
- SEC-07: SQL LIKE wildcard escaping & DuckDB read-only / path boundary guards.
- SEC-08: TrustedHostMiddleware, explicit CORS headers, security response headers.
- SEC-09: Log secret redaction filter.
- SEC-10: Batch size, date span, pagination resource limits.
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.logging_config import SecretRedactingFilter
from config.settings import get_settings
from core.entities import AssetType, ListingStatus, Market, Security
from core.exceptions import InvalidRequestError, StorageCorruptionError
from core.security import sanitize_public_error
from storage.composite_engine import CompositeStorageEngine
from storage.duckdb_engine import DuckDBEngine, _validate_analytical_sql


@pytest.fixture(autouse=True)
def _clean_sec05_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_API_TOKEN", "sec05-hardening-token-123456")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def test_sec05_and_10_api_parameter_validation_and_limits() -> None:
    app = create_app()
    client = TestClient(app)
    headers = {"Authorization": "Bearer sec05-hardening-token-123456"}

    # Bad dates -> 422 (never 500)
    r_bad_date = client.post(
        "/api/v1/acquisition/tasks",
        json={"symbols": ["600519.SH"], "start_date": "not-a-date"},
        headers=headers,
    )
    assert r_bad_date.status_code == 422

    # Inverted date range -> 422
    r_inv_range = client.post(
        "/api/v1/acquisition/tasks",
        json={"symbols": ["600519.SH"], "start_date": "2024-05-01", "end_date": "2024-01-01"},
        headers=headers,
    )
    assert r_inv_range.status_code == 422

    # Excessive batch count -> 422
    r_huge_batch = client.post(
        "/api/v1/acquisition/tasks",
        json={"symbols": [f"60{i:04d}.SH" for i in range(105)]},
        headers=headers,
    )
    assert r_huge_batch.status_code == 422

    # Invalid status enum -> 422
    r_bad_status = client.get("/api/v1/acquisition/tasks?status=DROP_TABLE", headers=headers)
    assert r_bad_status.status_code == 422

    # Invalid task_id -> 422
    r_bad_tid = client.get("/api/v1/acquisition/tasks/bad$id!", headers=headers)
    assert r_bad_tid.status_code == 422

    # Negative / oversized train horizon -> 422
    r_bad_h = client.post(
        "/api/v1/prediction/train",
        json={"symbol": "600519.SH", "horizon": 500},
        headers=headers,
    )
    assert r_bad_h.status_code == 422

    # Unknown model -> 404 (not 500 KeyError)
    r_bad_model = client.get("/api/v1/prediction/forecast?model_name=no_such_model")
    assert r_bad_model.status_code == 404


def test_sec06_error_sanitization_and_request_id() -> None:
    app = create_app()
    headers = {"Authorization": "Bearer sec05-hardening-token-123456"}

    @app.get("/api/v1/_test_crash")
    async def _crash() -> dict[str, str]:
        raise RuntimeError(
            "Internal DB error at C:\\Users\\secret\\data.db Bearer supersecret_token_999"
        )

    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/api/v1/_test_crash", headers={"X-Request-ID": "req-abc-123"})
    assert r.status_code == 500
    assert r.headers["X-Request-ID"] == "req-abc-123"
    body = r.json()
    assert body["code"] == "INTERNAL_ERROR"
    assert body["request_id"] == "req-abc-123"
    assert "supersecret" not in str(body)
    assert "C:\\Users" not in str(body)
    assert "Traceback" not in str(body)

    # StorageError must sanitize disk paths
    with patch("api.v1.market.get_storage", side_effect=StorageCorruptionError("C:\\secret\\p.pq")):
        r_stor = client.get("/api/v1/market/bars?symbol=600519.SH")
        assert r_stor.status_code == 500
        assert "C:\\secret" not in r_stor.text
        assert r_stor.json()["code"] == "STORAGE_CORRUPTION"

    # System info sanitizes platform details and requires auth
    r_info = client.get("/api/v1/system/info", headers=headers)
    assert r_info.status_code == 200
    info = r_info.json()
    assert ":\\" not in info["data_root"]
    assert "\n" not in info["python_version"]


def test_sec07_sql_like_escaping_and_duckdb_hardening(tmp_path: Path) -> None:
    import asyncio

    engine = CompositeStorageEngine(
        data_root=tmp_path / "like_data",
        meta_db_path=tmp_path / "like_meta.db",
    )
    asyncio.run(engine.initialise())
    orig = market_module._storage_engine
    market_module._storage_engine = engine
    try:
        sec_normal = Security(
            symbol="600519.SH",
            name="贵州茅台",
            market=Market.CN_A,
            asset_type=AssetType.STOCK,
            listing_status=ListingStatus.LISTED,
        )
        sec_pct = Security(
            symbol="100_PCT",
            name="Test 50% Index",
            market=Market.INDEX,
            asset_type=AssetType.INDEX,
            listing_status=ListingStatus.LISTED,
        )
        asyncio.run(engine.sqlite.upsert_securities([sec_normal, sec_pct]))

        app = create_app()
        client = TestClient(app)

        # '%' wildcard must NOT match all records!
        r_pct = client.get("/api/v1/market/securities", params={"search": "50%"})
        assert r_pct.status_code == 200
        assert r_pct.json()["total"] == 1
        assert r_pct.json()["items"][0]["symbol"] == "100_PCT"

        r_only_pct = client.get("/api/v1/market/securities", params={"search": "%%%"})
        assert r_only_pct.status_code == 200
        assert r_only_pct.json()["total"] == 0
    finally:
        market_module._storage_engine = orig
        asyncio.run(engine.close())

    # DuckDB hardening
    prod_dir = tmp_path / "like_data" / "production"
    ddb = DuckDBEngine(production_dir=prod_dir)
    ddb.connect()
    try:
        # Allowed read query
        df_ok = asyncio.run(ddb.query("SELECT 1 AS ok"))
        assert df_ok["ok"][0] == 1

        # Reject DDL/DML/multi-stmt/remote URI/outside LFI
        for bad_sql in (
            "SELECT 1; DROP TABLE t",
            "ATTACH '/tmp/x.db' AS x",
            "COPY (SELECT 1) TO 'out.parquet'",
            "SELECT * FROM read_parquet('https://evil.example/a.parquet')",
            "SELECT * FROM read_parquet('C:/Windows/win.ini')",
            "SELECT * FROM read_parquet('../../outside.parquet')",
        ):
            with pytest.raises(InvalidRequestError):
                asyncio.run(ddb.query(bad_sql))
    finally:
        ddb.close()


def test_sec08_trusted_host_cors_and_security_headers() -> None:
    from starlette.middleware.cors import CORSMiddleware

    app = create_app()
    cors_mw = [m for m in app.user_middleware if issubclass(m.cls, CORSMiddleware)]
    assert len(cors_mw) == 1
    assert "*" not in cors_mw[0].kwargs.get("allow_headers", [])

    client = TestClient(app)
    r_bad_host = client.get("/api/v1/system/health", headers={"Host": "evil.attacker.com"})
    assert r_bad_host.status_code == 400

    r_ok = client.get("/api/v1/system/health", headers={"Host": "127.0.0.1:8000"})
    assert r_ok.status_code == 200
    assert r_ok.headers["X-Content-Type-Options"] == "nosniff"
    assert r_ok.headers["X-Frame-Options"] == "DENY"
    assert r_ok.headers["Referrer-Policy"] == "no-referrer"
    assert r_ok.headers["Cache-Control"] == "no-store"
    assert "X-Request-ID" in r_ok.headers


def test_sec09_log_secret_redacting_filter() -> None:
    flt = SecretRedactingFilter()
    rec = logging.LogRecord(
        name="test.sec09",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Auth header Authorization: Bearer my_super_secret_token_99 and password=hunter2",
        args=(),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    final_msg = rec.getMessage()
    assert "my_super_secret_token_99" not in final_msg
    assert "hunter2" not in final_msg
    assert "[REDACTED]" in final_msg


def test_sec07_duckdb_extended_sandbox_and_cross_platform_paths(tmp_path: Path) -> None:
    import asyncio

    import duckdb
    import polars as pl

    data_root = tmp_path / "ddb_data"
    prod_dir = data_root / "production"
    prod_dir.mkdir(parents=True, exist_ok=True)
    sample_pq = prod_dir / "sample.parquet"
    pl.DataFrame({"symbol": ["600519.SH"], "close": [1800.0]}).write_parquet(sample_pq)

    ddb = DuckDBEngine(production_dir=prod_dir)
    ddb.connect()
    try:
        # Allowed read within allowed_directories works cleanly
        safe_arg = str(sample_pq.resolve()).replace("\\", "/")
        df_ok = asyncio.run(
            ddb.query(f"SELECT COUNT(*) AS cnt FROM read_parquet('{safe_arg}')")
        )
        assert df_ok["cnt"][0] == 1

        # Block all bypass vectors in validator
        bypass_queries = (
            "SELECT * FROM read_json('/etc/passwd')",
            "SELECT * FROM read_json_auto('/etc/passwd')",
            "SELECT * FROM read_text('/etc/passwd')",
            "SELECT * FROM read_blob('/etc/passwd')",
            "SELECT * FROM glob('/etc/*')",
            "SELECT * FROM sniff_csv('/etc/passwd')",
            "SELECT * FROM '/etc/passwd'",
            "SELECT * FROM read_parquet(['/etc/passwd'])",
            f"SELECT * FROM read_parquet(['{safe_arg}', '../../outside.parquet'])",
            "SELECT * FROM read_parquet('C:/Windows/win.ini')",
            "SELECT * FROM read_parquet('\\\\server\\share\\secret.parquet')",
        )
        for bad_sql in bypass_queries:
            with pytest.raises(InvalidRequestError):
                asyncio.run(ddb.query(bad_sql))

        # Native DuckDB engine sandbox blocks out-of-bounds read_text even bypassing validator
        with pytest.raises(duckdb.PermissionException):
            ddb.connection.sql("SELECT * FROM read_text('C:/Windows/win.ini')").pl()
    finally:
        ddb.close()

    # Simulate POSIX host to verify Windows drive letters cannot bypass containment
    with (
        patch("storage.duckdb_engine.os.name", "posix"),
        pytest.raises(InvalidRequestError),
    ):
        _validate_analytical_sql(
            "SELECT * FROM read_parquet('C:/Windows/win.ini')",
            allowed_root=data_root,
        )


def test_sec08_csp_cors_no_credentials_and_hsts(monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.middleware.cors import CORSMiddleware

    app = create_app()
    cors_mw = [m for m in app.user_middleware if issubclass(m.cls, CORSMiddleware)]
    assert len(cors_mw) == 1
    assert cors_mw[0].kwargs.get("allow_credentials") is False

    client = TestClient(app)
    r_root = client.get("/", headers={"Host": "127.0.0.1:8000"})
    assert r_root.status_code == 200
    csp = r_root.headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp

    # Production + trusted proxy X-Forwarded-Proto: https emits HSTS
    monkeypatch.setenv("MIE_ENV", "production")
    monkeypatch.setenv("MIE_TRUSTED_PROXIES", '["testclient"]')
    get_settings.cache_clear()
    prod_app = create_app()
    prod_client = TestClient(prod_app)
    r_https = prod_client.get(
        "/api/v1/system/health",
        headers={"Host": "127.0.0.1:8000", "X-Forwarded-Proto": "https"},
    )
    assert r_https.status_code == 200
    assert (
        r_https.headers.get("Strict-Transport-Security")
        == "max-age=31536000; includeSubDomains"
    )


def test_sec06_and_09_bearer_redaction_preserves_header_word() -> None:
    prose = "Credentials must be sent via Authorization Bearer header, not URL query."
    assert sanitize_public_error(prose) == prose

    assert sanitize_public_error("Bearer secret_token_123") == "Bearer [REDACTED]"
    assert "secret_token_123" not in sanitize_public_error("Authorization: Bearer secret_token_123")
    jwt_like = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature123"
    assert sanitize_public_error(jwt_like) == "Bearer [REDACTED]"
    long_alpha = "Bearer abcdefghijklmnopqr"
    assert sanitize_public_error(long_alpha) == "Bearer [REDACTED]"

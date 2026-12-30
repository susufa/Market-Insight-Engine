"""
tests/security/test_sec_plugins_and_vault.py
Consolidated domain test suite merged from:
  - test_plugin_subprocess_sandbox_0910.py
  - test_secret_vault_readonly_and_audit_0910.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import reset_security_runtime_state
from api.v1 import market as market_api
from config.settings import Settings
from core.audit_log import record_audit_event, sanitize_audit_detail
from core.provider_config import get_provider_secrets_path, load_provider_secrets
from core.secret_vault import SecretVault, reset_secret_vault_cache
from models.plugin_sandbox import (
    compute_plugin_sha256,
    evaluate_trust_status,
    run_in_subprocess_sandbox,
    verify_plugin_source_for_execution,
)
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import LATEST_SCHEMA_VERSION

# ==========================================================================
# Merged from test_plugin_subprocess_sandbox_0910.py
# ==========================================================================

def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_subprocess_sandbox_kills_infinite_loop_process_on_timeout() -> None:
    res = run_in_subprocess_sandbox(
        code="while True:\n    pass\n",
        mode="raw_snippet",
        timeout_seconds=0.6,
    )
    assert res.ok is False
    assert res.timed_out is True
    assert res.killed_pid is not None
    assert not _pid_alive(res.killed_pid)


def test_subprocess_sandbox_blocks_outbound_network_and_strips_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIE_API_TOKEN", "top-secret-parent-token")
    code = (
        "import os, socket\n"
        "def sandbox_entry(payload):\n"
        "    net_err = ''\n"
        "    try:\n"
        "        socket.create_connection(('1.1.1.1', 443), timeout=1)\n"
        "    except Exception as exc:\n"
        "        net_err = type(exc).__name__ + ': ' + str(exc)\n"
        "    return {'leaked_token': os.environ.get('MIE_API_TOKEN'), 'net_err': net_err}\n"
    )
    res = run_in_subprocess_sandbox(code=code, mode="raw_snippet", timeout_seconds=5.0)
    assert res.ok is True
    assert res.output["leaked_token"] is None
    assert "PermissionError" in res.output["net_err"]


def test_plugin_zero_trust_and_tamper_detection(tmp_path: Path) -> None:
    plugin_file = tmp_path / "demo_plugin.py"
    plugin_file.write_text("VALUE = 1\n", encoding="utf-8")
    sha1 = compute_plugin_sha256(plugin_file)

    # Untrusted by default
    allowed0, st0, _, err0 = verify_plugin_source_for_execution("demo", plugin_file, {})
    assert allowed0 is False
    assert st0 == "untrusted"
    assert err0 == "PLUGIN_UNTRUSTED"

    # Trusted once pinned
    trust_map = {"demo": {"plugin_id": "demo", "sha256": sha1, "status": "trusted"}}
    allowed1, st1, _, err1 = verify_plugin_source_for_execution("demo", plugin_file, trust_map)
    assert allowed1 is True
    assert st1 == "trusted"
    assert err1 is None

    # Modified file triggers tamper rejection
    plugin_file.write_text("VALUE = 2 # tampered\n", encoding="utf-8")
    allowed2, st2, _, err2 = verify_plugin_source_for_execution("demo", plugin_file, trust_map)
    assert allowed2 is False
    assert st2 == "tampered"
    assert err2 == "PLUGIN_TAMPERED"

    # Explicitly disabled
    disabled_map = {"demo": {"plugin_id": "demo", "sha256": sha1, "status": "disabled"}}
    assert evaluate_trust_status("demo", sha1, disabled_map) == "disabled"


# ==========================================================================
# Merged from test_secret_vault_readonly_and_audit_0910.py
# ==========================================================================

def test_secret_vault_dpapi_and_local_cipher_roundtrip(tmp_path: Path) -> None:
    if sys.platform == "win32":
        v_dpapi = SecretVault(tmp_path / "vault_dpapi.json", backend="windows_dpapi")
        ref = v_dpapi.set_secret("llm.api_key", "super-secret-dpapi-value")
        assert "$vault_ref" in ref
        raw_disk = (tmp_path / "vault_dpapi.json").read_text(encoding="utf-8")
        assert "super-secret-dpapi-value" not in raw_disk
        assert v_dpapi.get_secret("llm.api_key") == "super-secret-dpapi-value"
        assert v_dpapi.status()["backend"] == "windows_dpapi"

    v_local = SecretVault(tmp_path / "vault_local.json", backend="local_derived_cipher")
    v_local.set_secret("tushare.token", "ts_local_secret_9988")
    raw_local = (tmp_path / "vault_local.json").read_text(encoding="utf-8")
    assert "ts_local_secret_9988" not in raw_local
    assert v_local.get_secret("tushare.token") == "ts_local_secret_9988"


def test_legacy_plaintext_provider_secrets_auto_migrated_to_vault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_secret_vault_cache()
    settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
    monkeypatch.setattr("core.provider_config.get_settings", lambda: settings)
    monkeypatch.setattr("core.secret_vault.get_settings", lambda: settings)

    legacy_path = get_provider_secrets_path(settings)
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(
        json.dumps(
            {
                "tushare": {"enabled": True, "token": "legacy_plain_ts_token_1234"},
                "custom": {
                    "enabled": True,
                    "token": "legacy_plain_custom_tok_5678",
                    "custom_headers": {"X-Api-Key": "legacy_hdr_secret_9999"},
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = load_provider_secrets(settings)
    assert loaded.tushare.token == "legacy_plain_ts_token_1234"
    assert loaded.custom.token == "legacy_plain_custom_tok_5678"
    assert loaded.custom.custom_headers["X-Api-Key"] == "legacy_hdr_secret_9999"

    # On-disk JSON must no longer contain ANY plaintext secret
    disk_after = legacy_path.read_text(encoding="utf-8")
    assert "legacy_plain_ts_token_1234" not in disk_after
    assert "legacy_plain_custom_tok_5678" not in disk_after
    assert "legacy_hdr_secret_9999" not in disk_after
    assert "$vault_ref" in disk_after
    reset_secret_vault_cache()


@pytest.mark.asyncio
async def test_readonly_mode_pin_lock_and_redacted_audit_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_security_runtime_state()
    reset_secret_vault_cache()
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        assert await storage.sqlite.get_schema_version() == LATEST_SCHEMA_VERSION == 19
        settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
        monkeypatch.setattr("api.auth.get_settings", lambda: settings)
        monkeypatch.setattr("api.v1.system.get_settings", lambda: settings)
        monkeypatch.setattr("core.secret_vault.get_settings", lambda: settings)
        monkeypatch.setattr("api.app.get_settings", lambda: settings)
        monkeypatch.setattr(market_api, "_storage_engine", storage)

        # Redaction unit check
        clean = sanitize_audit_detail(
            {
                "api_key": "raw-api-key",
                "nested": {"token": "tok123", "pin": "9876", "ok_field": "visible"},
                "note": "Authorization: Bearer super_secret_bearer_token_abc",
            }
        )
        assert clean["api_key"] == "[REDACTED]"
        assert clean["nested"]["token"] == "[REDACTED]"
        assert clean["nested"]["pin"] == "[REDACTED]"
        assert clean["nested"]["ok_field"] == "visible"
        assert "super_secret_bearer_token_abc" not in clean["note"]

        await record_audit_event(
            storage.sqlite,
            action="secret.update",
            target="provider_config",
            actor_ip="127.0.0.1",
            status="success",
            detail={"password": "never_store_this_password", "section": "tushare"},
        )

        app = create_app()
        with TestClient(app) as client:
            # 1. Configure PIN (scrypt hashed)
            r_pin = client.post("/api/v1/system/security/pin", json={"new_pin": "246810"})
            assert r_pin.status_code == 200
            assert r_pin.json()["pin_enabled"] is True
            stored_pin = await storage.sqlite.get_security_state("pin_hash")
            assert stored_pin is not None
            assert stored_pin["alg"] == "scrypt"
            assert "246810" not in json.dumps(stored_pin)

            # 2. Enable Read-Only share mode
            r_ro = client.post("/api/v1/system/security/read-only", json={"enabled": True})
            assert r_ro.status_code == 200
            assert r_ro.json()["read_only_mode"] is True

            # 3. Verify writes, secret views & audit exports are blocked with 403
            r_blk_write = client.post(
                "/api/v1/alerts/rules",
                json={
                    "symbol": "600519.SH",
                    "rule_type": "price_breakout",
                    "params": {"target_price": 1500},
                },
            )
            assert r_blk_write.status_code == 403
            assert r_blk_write.json()["code"] == "READ_ONLY_MODE_ACTIVE"
            assert client.get("/api/v1/system/provider-config").status_code == 403
            assert client.get("/api/v1/system/audit-logs/export?format=json").status_code == 403

            # 4. Wrong PIN rejected on exit; correct PIN unlocks
            assert (
                client.post(
                    "/api/v1/system/security/read-only",
                    json={"enabled": False, "pin": "000000"},
                ).status_code
                == 403
            )
            r_ok = client.post(
                "/api/v1/system/security/read-only",
                json={"enabled": False, "pin": "246810"},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["read_only_mode"] is False

            # 5. Audit log query & export contain zero plaintext secrets
            r_logs = client.get("/api/v1/system/audit-logs")
            assert r_logs.status_code == 200
            assert "never_store_this_password" not in r_logs.text
            assert "246810" not in r_logs.text
            r_csv = client.get("/api/v1/system/audit-logs/export?format=csv")
            assert r_csv.status_code == 200
            assert "text/csv" in r_csv.headers.get("content-type", "")
    finally:
        reset_security_runtime_state()
        reset_secret_vault_cache()
        await storage.close()

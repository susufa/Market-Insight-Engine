"""
tests/security/test_sec_v0111_hardening.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Comprehensive regression tests for v0.11.1 security blockers:
- ML-01~04, API-04, API-11: Static AST scan, sandbox/trust enforcement, path traversal, TOCTOU
- LLM-01~02, API-01, CORE-01~02, CORE-04, CORE-06: Key leaks, SSRF, header strip, IPv6, proxy mask
- ALR-01~02, ALR-05: Webhook SSRF blocking, legacy migration no RecursionError, secret redaction
- API-02~03, API-12, CORE-03, CORE-05: CORS PATCH, persistent RO mode, auth lock, vault fail-closed
- PTF-01, API-10, SCR-01, OPS-01: CSV escape, diagnostics ERROR logs, clean_cache, .dockerignore
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from alerts.webhook import (
    get_public_webhook_config,
    load_webhook_config,
    save_webhook_config,
    send_webhook_message,
)
from api.app import create_app
from api.auth import reset_security_runtime_state
from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError, LLMGatewayError
from core.log_stream import get_log_buffer
from core.network_proxy import send_with_pinned_ssrf_guard, send_with_ssrf_redirect_guard
from core.provider_config import (
    CustomConfigUpdate,
    NetworkConfigUpdate,
    ProviderConfigUpdateRequest,
    YahooConfigUpdate,
    get_public_provider_config,
    is_disallowed_ip,
    load_provider_secrets,
    save_provider_config,
)
from core.secret_vault import SecretVault, get_secret_vault, reset_secret_vault_cache
from core.security import escape_csv_cell, register_sensitive_secret, sanitize_public_error
from llm.secret_store import build_llm_client_from_config, update_llm_gateway_config
from models.plugin_sdk import (
    CustomPythonPluginAdapter,
    PluginASTAuditor,
    PluginAuditError,
    PluginMetadata,
    scan_custom_plugins,
)
from models.predictors.ensemble_predictor import EnsembleQuantPredictor
from storage.composite_engine import CompositeStorageEngine


def _test_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    enforce_token: bool = False,
    token: str = "",
) -> Settings:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_HOST", "127.0.0.1")
    monkeypatch.setenv("MIE_ENFORCE_API_TOKEN", "true" if enforce_token else "false")
    if token:
        monkeypatch.setenv("MIE_API_TOKEN", token)
    else:
        monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    get_settings.cache_clear()
    reset_security_runtime_state()
    reset_secret_vault_cache()
    market_api._storage_engine = None
    return get_settings()


# --------------------------------------------------------------------------- #
# 1. ML-01 ~ ML-04, API-04, API-11
# --------------------------------------------------------------------------- #


def test_ml_scan_does_not_execute_untrusted_code_and_blocks_dynamic_getattr(
    tmp_path: Path,
) -> None:
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir()
    marker = tmp_path / "executed.flag"

    # Valid-looking plugin with top-level side effect (not AST-forbidden print/assignment to marker)
    # Using class body code that would run if exec_module were called!
    safe_src = """
from models.plugin_sdk import CustomPredictorPlugin, PluginMetadata, PluginPrediction
SIDE_EFFECT = [][0]  # would crash with IndexError if executed during scan

class DemoSafePlugin(CustomPredictorPlugin):
    def metadata(self):
        return PluginMetadata(
            plugin_id="demo_static",
            display_name="Demo Static",
            version="1.0.0",
            author="tester",
        )
    def fit(self, panel_df, horizon):
        return {}
    def predict(self, panel_df, horizon):
        return PluginPrediction(point_estimate=0.0)
"""
    (custom_dir / "demo_static.py").write_text(safe_src, encoding="utf-8")
    scan = scan_custom_plugins(custom_dir)
    rec = next(p for p in scan["plugins"] if p["plugin_id"] == "demo_static")
    # Static AST scan succeeds WITHOUT executing SIDE_EFFECT = [][0]
    assert rec["audit_status"] == "verified"
    assert rec["display_name"] == "Demo Static"
    assert not marker.exists()

    # Dynamic getattr, reflection attrs, and newly blocked modules
    auditor = PluginASTAuditor()
    for bad_snippet in (
        "x = getattr(self, k)",
        "x = self.__class__.__bases__[0]",
        "import pathlib",
        "import io",
        "import shlex",
        "import sqlite3",
        "g = globals()",
        "l = locals()",
        "v = vars()",
        "import math as m\nsetattr(m, 'pi', 3)",
    ):
        src = (
            "from models.plugin_sdk import CustomPredictorPlugin, PluginMetadata\n"
            f"{bad_snippet}\n"
            "class BadP(CustomPredictorPlugin):\n"
            "    def metadata(self): return PluginMetadata(plugin_id='b', display_name='B')\n"
            "    def fit(self, panel_df, horizon): return {}\n"
            "    def predict(self, panel_df, horizon): return {'point_estimate': 0.0}\n"
        )
        res = auditor.audit_source(src)
        assert res.passed is False, f"Expected AST rejection for: {bad_snippet}"


def test_plugin_path_and_ensemble_original_primary_filename_traversal_blocked(
    tmp_path: Path,
) -> None:
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir()
    good_py = custom_dir / "good_plugin.py"
    good_py.write_text(
        "from models.plugin_sdk import CustomPredictorPlugin, PluginMetadata, PluginPrediction\n"
        "class GoodP(CustomPredictorPlugin):\n"
        "    def metadata(self): return PluginMetadata(plugin_id='good_p', display_name='Good')\n"
        "    def fit(self, panel_df, horizon): return {}\n"
        "    def predict(self, panel_df, horizon): return PluginPrediction(point_estimate=0.0)\n",
        encoding="utf-8",
    )
    meta = PluginMetadata(plugin_id="good_p", display_name="Good")
    adapter = CustomPythonPluginAdapter(
        plugin_id="good_p",
        plugin_path=good_py,
        class_name="GoodP",
        meta=meta,
        custom_dir=custom_dir,
        trust_map={},
    )
    save_dir = tmp_path / "saved"
    save_dir.mkdir()
    evil_payload = {
        "serialization_format": "custom_python_v1",
        "plugin_id": "good_p",
        "plugin_path": "../../evil.py",
        "class_name": "GoodP",
        "metadata": meta.model_dump(mode="json"),
        "fit_state": {},
        "source_sha256": "deadbeef",
    }
    (save_dir / "custom_good_p.json").write_text(json.dumps(evil_payload), encoding="utf-8")
    with pytest.raises(PluginAuditError):
        adapter._load_model_payload(save_dir, "custom_good_p.json")

    # Ensemble original_primary_filename traversal
    ens_dir = tmp_path / "ens"
    ens_dir.mkdir()
    (ens_dir / "member_00_adapter_meta.json").write_text("{}", encoding="utf-8")
    (ens_dir / "member_00_model.json").write_text("{}", encoding="utf-8")
    ens_main = {
        "serialization_format": "ensemble_json_v1",
        "model_family": "ensemble_quant_model",
        "members": [
            {
                "model_family": "ridge",
                "adapter_meta_file": "member_00_adapter_meta.json",
                "primary_file": "member_00_model.json",
                "original_primary_filename": "../../pwned.txt",
            }
        ],
    }
    (ens_dir / "ens.json").write_text(json.dumps(ens_main), encoding="utf-8")
    ens = EnsembleQuantPredictor(horizon=5)
    with pytest.raises(InvalidRequestError):
        ens._load_model_payload(ens_dir, "ens.json")
    assert not (tmp_path / "pwned.txt").exists()


def test_ml_plugin_trust_disable_selftest_enforce_local_access(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _test_env(monkeypatch, tmp_path, enforce_token=False, token="")
    with TestClient(create_app()) as client:
        fwd = {"X-Forwarded-For": "203.0.113.55"}
        assert client.post("/api/v1/ml/plugins/demo/trust", headers=fwd).status_code == 403
        assert client.post("/api/v1/ml/plugins/demo/disable", headers=fwd).status_code == 403
        assert client.post("/api/v1/ml/plugins/demo/self-test", headers=fwd).status_code == 403
    get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# 2. LLM-01, LLM-02, API-01, CORE-01, CORE-02, CORE-04, CORE-06
# --------------------------------------------------------------------------- #


def test_llm_cross_origin_blocks_stored_key_and_clears_on_url_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _test_env(monkeypatch, tmp_path)
    monkeypatch.delenv("MIE_LLM_API_KEY", raising=False)
    update_llm_gateway_config(
        base_url="https://api.deepseek.com/v1",
        api_key="sk-secret-deepseek-123456",
        enabled=True,
        settings=settings,
    )
    # Cross-origin test-connection without explicit new key must raise 422
    with pytest.raises(LLMGatewayError) as exc_info:
        build_llm_client_from_config(
            base_url="https://evil.example.com/v1",
            settings=settings,
        )
    assert exc_info.value.http_status == 422

    # Updating base_url without supplying a new key clears stored key & disables
    pub = update_llm_gateway_config(
        base_url="https://other.example.com/v1",
        settings=settings,
    )
    assert pub.has_api_key is False
    assert pub.enabled is False


def test_providers_test_blocks_cross_origin_override_with_stored_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _test_env(monkeypatch, tmp_path)
    with patch("core.provider_config.socket.getaddrinfo") as mock_dns:
        mock_dns.return_value = [(2, 1, 6, "", ("93.184.216.34", 443))]
        save_provider_config(
            ProviderConfigUpdateRequest(
                custom=CustomConfigUpdate(
                    enabled=True,
                    base_url="https://api.trusted.example/v1",
                    token="cust_secret_tok_123456",
                )
            ),
            settings=settings,
        )
        with TestClient(create_app()) as client:
            resp = client.post(
                "/api/v1/acquisition/providers/test",
                json={"provider_id": "custom", "base_url": "https://evil.example/v1"},
            )
            assert resp.status_code == 422
            assert "cross-origin" in resp.text.lower()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_ssrf_redirects_strip_sensitive_headers_cross_origin() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        if str(request.url).startswith("https://a.example"):
            return httpx.Response(302, headers={"Location": "https://b.example/hook"})
        return httpx.Response(200, json={"ok": True})

    def allow_all_https(url: str) -> str:
        return url

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await send_with_ssrf_redirect_guard(
            client,
            "GET",
            "https://a.example/start",
            headers={
                "Authorization": "Bearer secret-tok",
                "x-api-key": "k123",
                "x-finnhub-token": "f123",
                "Cookie": "sid=abc",
                "Accept": "application/json",
            },
            url_validator=allow_all_https,
        )
    assert resp.status_code == 200
    assert len(seen_headers) == 2
    second = seen_headers[1]
    assert "authorization" not in second
    assert "x-api-key" not in second
    assert "x-finnhub-token" not in second
    assert "cookie" not in second
    assert second.get("accept") == "application/json"

    # Also verify pinned SSRF guard strips cross-origin credentials
    pinned_seen: list[dict[str, str]] = []

    def pinned_handler(request: httpx.Request) -> httpx.Response:
        pinned_seen.append({k.lower(): v for k, v in request.headers.items()})
        if request.headers.get("host") == "a.example":
            return httpx.Response(302, headers={"Location": "https://b.example/hook"})
        return httpx.Response(200, json={"ok": True})

    with patch("core.network_proxy.socket.getaddrinfo") as mock_dns:
        mock_dns.return_value = [(2, 1, 6, "", ("93.184.216.34", 443))]
        async with httpx.AsyncClient(transport=httpx.MockTransport(pinned_handler)) as client:
            r2 = await send_with_pinned_ssrf_guard(
                "GET",
                "https://a.example/start",
                headers={"Authorization": "Bearer top", "Cookie": "c=1"},
                client=client,
            )
    assert r2.status_code == 200
    assert "authorization" not in pinned_seen[1]
    assert "cookie" not in pinned_seen[1]


def test_disallowed_ip_blocks_6to4_teredo_and_proxy_view_masked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert is_disallowed_ip(ipaddress.ip_address("2002:7f00:0001::")) is True
    assert is_disallowed_ip(ipaddress.ip_address("2001:0000:4136:e378:8000:63bf:3fff:fdd2")) is True
    assert is_disallowed_ip(ipaddress.ip_address("169.254.169.254")) is True
    assert is_disallowed_ip(ipaddress.ip_address("93.184.216.34")) is False

    settings = _test_env(monkeypatch, tmp_path)
    save_provider_config(
        ProviderConfigUpdateRequest(
            yahoo=YahooConfigUpdate(proxy_url="http://alice:hunter2@proxy.example.com:8080"),
            network=NetworkConfigUpdate(
                http_proxy="http://bob:superpass@proxy.example.com:3128"
            ),
            custom=CustomConfigUpdate(custom_headers={"X-First": "secret_one_1234"}),
        ),
        settings=settings,
    )
    pub = get_public_provider_config(settings)
    assert "hunter2" not in str(pub.yahoo.proxy_url)
    assert "superpass" not in str(pub.network.http_proxy)
    assert pub.yahoo.proxy_credentials_configured is True
    assert pub.network.http_proxy_credentials_configured is True

    # Submitting masked proxy placeholder preserves stored secret; adding X-Second preserves X-First
    save_provider_config(
        ProviderConfigUpdateRequest(
            yahoo=YahooConfigUpdate(proxy_url=pub.yahoo.proxy_url),
            custom=CustomConfigUpdate(custom_headers={"X-Second": "secret_two_5678"}),
        ),
        settings=settings,
    )
    loaded = load_provider_secrets(settings)
    assert loaded.yahoo.proxy_url == "http://alice:hunter2@proxy.example.com:8080"
    assert loaded.custom.custom_headers["X-First"] == "secret_one_1234"
    assert loaded.custom.custom_headers["X-Second"] == "secret_two_5678"

    # Removing X-First cleans orphaned Vault entry
    save_provider_config(
        ProviderConfigUpdateRequest(custom=CustomConfigUpdate(custom_headers={"X-First": ""})),
        settings=settings,
    )
    vault_keys = get_secret_vault(settings).list_keys()
    assert "provider.custom.header.X-First" not in vault_keys


# --------------------------------------------------------------------------- #
# 3. ALR-01, ALR-02, ALR-05
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_webhook_blocks_ssrf_and_migrates_legacy_without_recursion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _test_env(monkeypatch, tmp_path)
    # SSRF blocked on save
    for bad_url in (
        "http://example.com/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data",
    ):
        with pytest.raises(InvalidRequestError):
            save_webhook_config({"url": bad_url, "enabled": True}, settings=settings)

    # Legacy plaintext migration MUST NOT trigger RecursionError
    wh_path = settings.cache_root / "runtime" / "alert_webhook.json"
    wh_path.parent.mkdir(parents=True, exist_ok=True)
    wh_path.write_text(
        json.dumps(
            {
                "enabled": False,
                "channel": "telegram",
                "url": "https://api.telegram.org/bot99887766:AAFakeSecretBotToken/sendMessage",
                "secret": "legacy_wh_secret_123",
                "chat_id": "12345",
            }
        ),
        encoding="utf-8",
    )
    cfg = load_webhook_config(settings)
    assert cfg["channel"] == "telegram"
    disk_after = json.loads(wh_path.read_text(encoding="utf-8"))
    assert "$vault_ref" in disk_after["url"]
    assert "$vault_ref" in disk_after["secret"]
    assert "AAFakeSecretBotToken" not in sanitize_public_error(
        "Failed calling AAFakeSecretBotToken"
    )
    # Masked roundtrip preserves secret
    pub = get_public_webhook_config(settings)
    save_webhook_config(
        {"url": pub["url_preview"], "secret": pub["secret_preview"]},
        settings=settings,
    )
    assert load_webhook_config(settings)["secret"] == "legacy_wh_secret_123"

    # Direct SSRF blocked on send even if disk file tampered
    vault = get_secret_vault(settings)
    vault.set_secret("alerts.webhook.url", "https://127.0.0.1/evil")
    res = await send_webhook_message(
        title="t", message="m", force_send=True, settings=settings
    )
    assert res["sent"] is False


# --------------------------------------------------------------------------- #
# 4. API-02, API-03, API-12, CORE-03, CORE-05
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_cors_patch_persistent_readonly_and_auth_lockout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _test_env(monkeypatch, tmp_path, enforce_token=True, token="tok-lock-0111")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("MIE_RATE_LIMIT_AUTH_FAIL_MAX", "3")
    get_settings.cache_clear()
    storage = CompositeStorageEngine(data_root=settings.data_root)
    await storage.initialise()
    try:
        monkeypatch.setattr(market_api, "_storage_engine", storage)
        # Pre-seed read-only mode in SQLite to simulate app restart
        await storage.sqlite.set_security_state("read_only_mode", {"enabled": True})
        reset_security_runtime_state()

        with TestClient(create_app()) as client:
            # CORS PATCH preflight allowed for all 4 PATCH routes
            origin = settings.cors_origins[0]
            for path in (
                "/api/v1/alerts/rules/r1",
                "/api/v1/market/watchlist/w1",
                "/api/v1/ml/models/m1",
                "/api/v1/portfolio/accounts/a1",
            ):
                pre = client.options(
                    path,
                    headers={
                        "Origin": origin,
                        "Access-Control-Request-Method": "PATCH",
                    },
                )
                assert pre.status_code == 200
                assert "PATCH" in pre.headers.get("access-control-allow-methods", "")

            # Read-only mode restored at boot & blocks sensitive reads
            for ro_path in (
                "/api/v1/portfolio/accounts",
                "/api/v1/system/audit-logs",
                "/api/v1/system/diagnostics/export",
                "/api/v1/system/metrics",
                "/api/v1/system/security/status",
                "/api/v1/llm/config",
                "/api/v1/news/config",
            ):
                assert client.get(ro_path).status_code == 403, f"Expected 403 for {ro_path}"

            # Disable read-only and verify auth failure lockout triggers 429
            reset_security_runtime_state()
            r1 = client.post("/api/v1/system/auth/session", json={"token": "bad1"})
            r2 = client.post("/api/v1/system/auth/session", json={"token": "bad2"})
            r3 = client.post("/api/v1/system/auth/session", json={"token": "bad3"})
            r4 = client.post("/api/v1/system/auth/session", json={"token": "bad4"})
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 401
            assert r4.status_code == 429
    finally:
        reset_security_runtime_state()
        await storage.close()
        get_settings.cache_clear()


def test_secret_vault_fail_closed_and_master_key_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("MIE_VAULT_MASTER_KEY", "unit-test-high-entropy-master-key-xyz")
    v_path = tmp_path / "vault.json"
    vault = SecretVault(v_path, backend="local_derived_cipher")
    vault.set_secret("k1", "secret_val_1")
    st = vault.status()
    assert st["key_source"] == "env_master_key"
    assert st["degraded"] is False
    assert vault.get_secret("k1") == "secret_val_1"

    # Corrupt file must raise (fail-closed) rather than returning empty envelope
    v_path.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="fail-closed"):
        vault.get_secret("k1")

    # Without env master key, creates owner-ACL CSPRNG key file & flags degraded
    monkeypatch.delenv("MIE_VAULT_MASTER_KEY", raising=False)
    v2_path = tmp_path / "sub" / "vault2.json"
    v2 = SecretVault(v2_path, backend="local_derived_cipher")
    v2.set_secret("k2", "val2")
    assert (v2_path.parent / ".vault_master.key").is_file()
    st2 = v2.status()
    assert st2["key_source"] == "local_key_file"
    assert st2["degraded"] is True
    assert v2.get_secret("k2") == "val2"
    register_sensitive_secret("unit-test-dummy-sec")


# --------------------------------------------------------------------------- #
# 5. PTF-01, API-10, SCR-01, OPS-01
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_csv_formula_escaping_diagnostics_error_logs_and_ops_guards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert escape_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert escape_csv_cell("+1+1") == "'+1+1"
    assert escape_csv_cell("-2+3") == "'-2+3"
    assert escape_csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert escape_csv_cell("\tfoo") == "'\tfoo"
    assert escape_csv_cell("\rbar") == "'\rbar"
    assert escape_csv_cell("normal") == "normal"

    settings = _test_env(monkeypatch, tmp_path)
    storage = CompositeStorageEngine(data_root=settings.data_root)
    await storage.initialise()
    try:
        monkeypatch.setattr(market_api, "_storage_engine", storage)
        get_log_buffer().append_record(
            level="ERROR",
            logger_name="test.diag",
            message="Simulated critical error for diagnostics",
        )
        with TestClient(create_app()) as client:
            diag = client.get("/api/v1/system/diagnostics/export")
            assert diag.status_code == 200
            logs = diag.json().get("recent_error_logs") or []
            err_logs = [e for e in logs if e.get("level") == "ERROR"]
            assert err_logs, f"Expected ERROR logs in diagnostics bundle, got: {logs}"
            assert err_logs[-1]["timestamp"] != ""
    finally:
        await storage.close()
        get_settings.cache_clear()

    # Verify clean_cache.py excludes logs/ by default
    import importlib.util

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "clean_cache.py"
    spec = importlib.util.spec_from_file_location("clean_cache_mod", str(script_path))
    assert spec and spec.loader
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "logs" not in mod._DEFAULT_CACHE_SUBDIRS
    assert "logs" not in mod._LEGACY_ROOT_PATHS

    # Verify .dockerignore exists and excludes sensitive paths
    di_path = Path(__file__).resolve().parents[2] / ".dockerignore"
    assert di_path.is_file()
    di_text = di_path.read_text(encoding="utf-8")
    for pat in (".git/", ".env", "!.env.example", "/data/", "/logs/", "web/node_modules/"):
        assert pat in di_text

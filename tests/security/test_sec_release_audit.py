"""
tests/security/test_sec_release_audit.py
Consolidated domain test suite merged from:
  - test_release_security_audit_0912.py
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from analysis.report_exporter import ResearchReportExportRequest, export_research_report
from api.app import create_app
from api.auth import hash_pin, reset_security_runtime_state
from api.v1 import market as market_api
from config.settings import Settings
from core.metrics import redact_diagnostics_payload
from portfolio.engine import PortfolioLedgerEngine
from portfolio.entities import PortfolioAccountCreateRequest, PortfolioTradeCreateRequest
from storage.composite_engine import CompositeStorageEngine

# ==========================================================================
# Merged from test_release_security_audit_0912.py
# ==========================================================================

def test_recursive_redactor_strips_secrets_and_portfolio_data() -> None:
    sample = {
        "llm_api_key": "sk-fakeLLMKey9999999999999999",
        "tushare_token": "ts_token_secret_888888",
        "custom_headers": {"Authorization": "Bearer super_secret_header_token"},
        "proxy_url": "http://alice:hunter2@127.0.0.1:7890",
        "vault_ref": "$vault:llm.deepseek_key",
        "positions": [{"symbol": "600519.SH", "qty": 500}],
        "account_name": "MyPrivateFamilyAccount",
        "cash_balance": 999888.77,
        "note": r"Failed loading C:\Users\AlicePrivate\secret\file.txt",
        "safe_flag": True,
        "proxy_configured": True,
        "pin_enabled": True,
    }
    redacted = redact_diagnostics_payload(sample)
    flat = str(redacted)
    for forbidden in (
        "sk-fakeLLMKey9999999999999999",
        "ts_token_secret_888888",
        "super_secret_header_token",
        "hunter2",
        "$vault:llm.deepseek_key",
        "MyPrivateFamilyAccount",
        "999888.77",
        "AlicePrivate",
    ):
        assert forbidden not in flat, f"Leaked forbidden value: {forbidden}"
    assert redacted["safe_flag"] is True
    assert redacted["proxy_configured"] is True
    assert redacted["pin_enabled"] is True


@pytest.mark.asyncio
async def test_diagnostics_export_zero_leaks_and_readonly_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_llm_key = "sk-InjectedLlmSecretKeyABCDEF123456"
    fake_tushare_tok = "TUSHARE_SUPER_SECRET_TOK_99887766"
    fake_auth_header = "Bearer CUSTOM_HTTP_HEADER_SECRET_XYZ"
    fake_pin_raw = "8492"
    fake_account_name = "PrivateWealthVaultAccount_0912"
    fake_proxy_pass = "P@ssw0rdProxy99"
    fake_user_path = r"C:\Users\SecretOwnerName\Desktop\keys.txt"

    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        # Inject real PIN hash & secret-bearing portfolio ledger records
        pin_rec = hash_pin(fake_pin_raw)
        await storage.sqlite.set_security_state("pin_hash", pin_rec)

        ledger = PortfolioLedgerEngine(storage=storage)
        acc = await ledger.create_account(
            PortfolioAccountCreateRequest(
                name=fake_account_name,
                base_currency="CNY",
                initial_cash="1234567.89",
            )
        )
        await ledger.create_trade(
            PortfolioTradeCreateRequest(
                account_id=acc.account_id,
                trade_type="BUY",
                symbol="600519.SH",
                quantity="300",
                price="1555.55",
                trade_date="2026-12-10",
                fee="12",
            )
        )

        # Emit sensitive warning log lines to verify tail scrubbing
        log = logging.getLogger("test.release_security_0912")
        log.warning(
            "Upstream error key=%s token=%s auth=%s path=%s proxy=http://u:%s@127.0.0.1:8080",
            fake_llm_key,
            fake_tushare_tok,
            fake_auth_header,
            fake_user_path,
            fake_proxy_pass,
        )

        for ro_flag in (False, True):
            settings = Settings(
                env="test",
                data_root=tmp_path / "data",
                cache_root=tmp_path / "cache",
                api_token="",
                proxy_url=f"http://user:{fake_proxy_pass}@127.0.0.1:8888",
                read_only_mode=ro_flag,
            )
            reset_security_runtime_state()
            monkeypatch.setattr("api.app.get_settings", lambda s=settings: s)
            monkeypatch.setattr("api.auth.get_settings", lambda s=settings: s)
            monkeypatch.setattr("api.v1.system.get_settings", lambda s=settings: s)
            monkeypatch.setattr("core.secret_vault.get_settings", lambda s=settings: s)
            monkeypatch.setattr(market_api, "_storage_engine", storage)

            app = create_app()
            with TestClient(app) as client:
                resp = client.get("/api/v1/system/diagnostics/export")
                if ro_flag:
                    # v0.11.1 (API-02): read-only share mode blocks diagnostics export
                    assert resp.status_code == 403
                    assert resp.json()["code"] == "READ_ONLY_MODE_ACTIVE"
                    continue
                assert resp.status_code == 200
                assert resp.headers.get("x-mie-redacted") == "true"
                assert "attachment;" in resp.headers.get("content-disposition", "")
                raw_text = resp.text

                for secret_val in (
                    fake_llm_key,
                    fake_tushare_tok,
                    fake_auth_header,
                    str(pin_rec.get("hash") or ""),
                    str(pin_rec.get("salt") or ""),
                    fake_account_name,
                    "1234567.89",
                    "1555.55",
                    fake_proxy_pass,
                    "SecretOwnerName",
                ):
                    assert secret_val not in raw_text, (
                        f"Diagnostics export (ro={ro_flag}) leaked: {secret_val}"
                    )
                assert "mie.diagnostics.v1" in raw_text
    finally:
        await storage.close()


def test_offline_pdf_export_handles_chinese_symbols() -> None:
    req = ResearchReportExportRequest(
        report_type="backtest",
        format="pdf",
        title="贵州茅台双均线回测报告",
        symbol="600519.SH 贵州茅台",
        adj_type="qfq",
        write_epoch=3,
        language="zh-CN",
        metrics={"total_return_pct": 14.25, "max_drawdown_pct": -6.32, "sharpe": 1.48},
        series=[
            {"trade_date": "2026-12-01", "portfolio_nav": 1.0, "benchmark_nav": 1.0},
            {"trade_date": "2026-12-10", "portfolio_nav": 1.08, "benchmark_nav": 1.03},
            {"trade_date": "2026-12-20", "portfolio_nav": 1.1425, "benchmark_nav": 1.05},
        ],
        trades=[
            {
                "trade_date": "2026-12-02",
                "symbol": "600519.SH",
                "side": "BUY",
                "qty": 100,
                "price": 1500.0,
                "fee": 5.0,
            }
        ],
    )
    payload = export_research_report(req)
    assert payload.content_bytes.startswith(b"%PDF-1.4")
    assert payload.filename.endswith(".pdf")
    assert len(payload.content_bytes) > 500
    assert len(payload.sha256) == 64

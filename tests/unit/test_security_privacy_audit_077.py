"""
tests/unit/test_security_privacy_audit_077.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Comprehensive `0.7.7` privacy, secret-sanitization & offline resilience audit:
1. End-to-end Canary zero-leakage verification across News Keys, Primary/Fallback
   Cloud LLM Keys, private Portfolio capital/trade notes, rotating disk log files
   (`logs/mie_*.log`), in-memory log ring buffer (`/api/v1/system/logs`), diagnostic
   exports (`/api/v1/system/logs/export`), read-only config masking, and 422 guards
   (`provider_type="local"` and generic web search engines).
2. Full offline / zero-API-Key graceful degradation across market reads, `0.6.x`
   quantitative forecast baselines, private `0.7.5-0.7.6` portfolio lifecycle & soft
   warnings, and structured `llm_invalid_api` / `llm_network_proxy_required` triage.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from config.logging_config import configure_logging, shutdown_logging
from core.entities import AdjustType, DataOrigin, MarketBar, Security, Timeframe
from core.log_stream import clear_registered_secrets, get_log_buffer
from storage.composite_engine import CompositeStorageEngine

CANARY_FINNHUB = "fh-canary-key-987654"
CANARY_ALPHAVANTAGE = "av-canary-key-112233"
CANARY_MARKETAUX = "mx-canary-key-445566"
CANARY_LLM_PRIMARY = "sk-primary-canary-778899"
CANARY_LLM_FALLBACK = "sk-fallback-canary-665544"
CANARY_CASH = "884321.95"
CANARY_TRADE_NOTE = "PRIVATE_CANARY_HOLDING_NOTE_999"

ALL_CANARIES = (
    CANARY_FINNHUB,
    CANARY_ALPHAVANTAGE,
    CANARY_MARKETAUX,
    CANARY_LLM_PRIMARY,
    CANARY_LLM_FALLBACK,
    CANARY_CASH,
    CANARY_TRADE_NOTE,
)


def _setup_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "audit_app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "100")
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    get_log_buffer().clear()
    market_api._storage_engine = None
    return root


def _seed_bars(symbol: str, *, count: int = 120) -> list[MarketBar]:
    now = datetime.now(UTC)
    bars: list[MarketBar] = []
    for i in range(count):
        dt = now - timedelta(days=count - i)
        px = round(1400.0 + i * 2.0, 4)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=dt,
                open=px * 0.995,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=1_100_000.0,
                amount=1_100_000.0 * px,
                source_id="audit_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
                checksum=f"audit-{symbol}-{i}",
            )
        )
    return bars


def _assert_zero_canaries(blob: str, *, context: str) -> None:
    for secret in ALL_CANARIES:
        assert secret not in blob, f"Canary '{secret}' leaked inside {context}!"


def test_canary_zero_leakage_across_logs_exports_and_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _setup_isolated_env(monkeypatch, tmp_path)
    cfg = get_settings()
    cfg.ensure_data_dirs()

    async def _seed() -> None:
        storage = await market_api.get_storage()
        assert isinstance(storage, CompositeStorageEngine)
        try:
            await storage.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SSE",
                        industry="Food & Beverage",
                    )
                ]
            )
            await storage.write_bars(_seed_bars("600519.SH"), overwrite_existing=True)
            raw_u = "https://finnhub.io/api/v1/news?id=077audit"
            await storage.sqlite.upsert_news_items(
                [
                    {
                        "news_id": "nw_audit_077",
                        "url_hash": hashlib.sha256(raw_u.encode("utf-8")).hexdigest(),
                        "title": "贵州茅台审计测试关联资讯",
                        "summary": "权威披露信息。",
                        "source_name": "Finnhub",
                        "source_tier": "tier1_wire",
                        "category": "finance",
                        "published_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "related_symbols": ["600519.SH"],
                        "raw_url": raw_u,
                        "provider_id": "finnhub",
                        "language": "zh-CN",
                    }
                ]
            )
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed())
    configure_logging(level="DEBUG", log_dir=root / "logs")

    try:
        app = create_app()
        with TestClient(app) as client:
            # 1. Write 3 News API keys (finnhub, alphavantage, marketaux)
            for pid, key in (
                ("finnhub", CANARY_FINNHUB),
                ("alphavantage", CANARY_ALPHAVANTAGE),
                ("marketaux", CANARY_MARKETAUX),
            ):
                r = client.put(
                    f"/api/v1/news/providers/{pid}",
                    json={"enabled": True, "api_key": key},
                )
                assert r.status_code == 200
                _assert_zero_canaries(r.text, context=f"PUT /news/providers/{pid}")

            # 2. Write Primary + Fallback LLM keys
            r_llm = client.put(
                "/api/v1/llm/config",
                json={
                    "provider_preset": "openai",
                    "base_url": "https://primary.canary.local/v1",
                    "model_name": "gpt-canary",
                    "api_key": CANARY_LLM_PRIMARY,
                    "enabled": True,
                    "fallback_enabled": True,
                    "fallback_provider_preset": "deepseek",
                    "fallback_base_url": "https://api.deepseek.com/v1",
                    "fallback_model_name": "deepseek-chat",
                    "fallback_api_key": CANARY_LLM_FALLBACK,
                    "primary_failover_timeout_seconds": 5.0,
                },
            )
            assert r_llm.status_code == 200
            _assert_zero_canaries(r_llm.text, context="PUT /llm/config")

            # 3. Mock network requests: trigger URLs containing keys + timeout primary -> fallback
            async def _fake_get(
                self_client: httpx.AsyncClient, url: str, **kwargs: Any
            ) -> httpx.Response:
                del self_client, kwargs
                if "finnhub.io" in url:
                    return httpx.Response(
                        status_code=200,
                        json=[
                            {
                                "id": 7701,
                                "headline": "Finnhub canary live headline",
                                "summary": "Test summary",
                                "url": "https://finnhub.io/news/7701",
                                "datetime": int(datetime.now(UTC).timestamp()),
                                "related": "600519.SH",
                            }
                        ],
                        request=httpx.Request("GET", f"{url}?token={CANARY_FINNHUB}"),
                    )
                if "alphavantage.co" in url:
                    return httpx.Response(
                        status_code=200,
                        json={"feed": []},
                        request=httpx.Request("GET", f"{url}?apikey={CANARY_ALPHAVANTAGE}"),
                    )
                return httpx.Response(
                    status_code=200,
                    json={"data": []},
                    request=httpx.Request("GET", f"{url}?api_token={CANARY_MARKETAUX}"),
                )

            async def _fake_post(
                self_client: httpx.AsyncClient, url: str, **kwargs: Any
            ) -> httpx.Response:
                del self_client
                raw_body = json.dumps(
                    kwargs.get("json") or kwargs.get("content") or {}, ensure_ascii=False
                )
                if "primary.canary.local" in url:
                    # Simulate upstream error with canary secret embedded in exception message!
                    raise httpx.ConnectError(
                        f"Failed connecting with Bearer {CANARY_LLM_PRIMARY} to {url}",
                        request=httpx.Request("POST", url),
                    )
                if "_LLMHealthBrief" in raw_body or "position_diagnosis" in raw_body:
                    payload: dict[str, Any] = {
                        "headline": "审计持仓结构稳健，请继续保持风险边界。",
                        "health_level": "healthy",
                        "position_diagnosis": "资金使用比例低，现金安全垫充足。",
                        "holding_cards": [
                            {"symbol": "600519.SH", "takeaway": "趋势平稳", "risk_flags": []}
                        ],
                        "risk_highlights": [],
                    }
                else:
                    payload = {
                        "credibility_score": 82,
                        "credibility_grade": "high",
                        "credibility_rationale": "Audited",
                        "importance_level": "P1",
                        "event_type": "公告",
                        "sentiment": "neutral",
                        "core_logic": "测试核验",
                        "risk_warnings": [],
                        "affected_symbols": ["600519.SH"],
                        "affected_sectors": ["Food & Beverage"],
                        "reaction_regime": "pending_market",
                        "reaction_summary": "测试对比",
                    }
                raw_json = json.dumps(payload, ensure_ascii=False)
                return httpx.Response(
                    status_code=200,
                    json={
                        "choices": [{"message": {"content": raw_json}}],
                        "usage": {"total_tokens": 99},
                    },
                    request=httpx.Request("POST", url),
                )

            monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)
            monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)

            # Test news providers + LLM connection (triggers primary fail + fallback)
            for pid in ("finnhub", "alphavantage", "marketaux"):
                client.post(f"/api/v1/news/providers/{pid}/test")
            assert (
                client.post("/api/v1/llm/test-connection", json={"slot": "primary"}).status_code
                == 200
            )
            assert (
                client.post("/api/v1/llm/test-connection", json={"slot": "fallback"}).status_code
                == 200
            )

            # Analyze news (triggers failover logging with scrubbed exception text)
            ana_resp = client.post("/api/v1/news/nw_audit_077/analyze", json={"force": True})
            assert ana_resp.status_code == 200
            _assert_zero_canaries(ana_resp.text, context="POST /news/{id}/analyze")

            # 4. Private Portfolio Account + Trade + Summary
            acc = client.post(
                "/api/v1/portfolio/accounts",
                json={
                    "name": "Canary Vault",
                    "base_currency": "CNY",
                    "initial_cash": CANARY_CASH,
                    "notes": CANARY_TRADE_NOTE,
                },
            )
            assert acc.status_code == 200
            aid = acc.json()["account_id"]

            tr = client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "600519.SH",
                    "price": "1500",
                    "quantity": "10",
                    "fee": "5",
                    "trade_date": "2026-12-01",
                    "notes": CANARY_TRADE_NOTE,
                },
            )
            assert tr.status_code == 200
            assert client.get(f"/api/v1/portfolio/summary?account_id={aid}").status_code == 200
            hb = client.post(
                "/api/v1/portfolio/health-brief",
                json={"account_id": aid, "language": "zh-CN"},
            )
            assert hb.status_code == 200
            _assert_zero_canaries(hb.text, context="POST /portfolio/health-brief")

            # Emit intentional warning with all 5 API keys to test dynamic secret scrubber
            audit_logger = logging.getLogger("api.audit_probe")
            audit_logger.warning(
                "Probe keys=%s,%s,%s,%s,%s",
                CANARY_FINNHUB,
                CANARY_ALPHAVANTAGE,
                CANARY_MARKETAUX,
                CANARY_LLM_PRIMARY,
                CANARY_LLM_FALLBACK,
            )

            # 5. Check read-only endpoints return ONLY masked secrets (never plaintext)
            for ep in ("/api/v1/news/config", "/api/v1/news/providers", "/api/v1/llm/config"):
                res_ro = client.get(ep)
                assert res_ro.status_code == 200
                _assert_zero_canaries(res_ro.text, context=f"GET {ep}")
            llm_ro = client.get("/api/v1/llm/config").json()
            assert "***" in str(llm_ro.get("masked_key") or "")
            assert "***" in str(llm_ro.get("fallback_masked_key") or "")

            # 6. Check in-memory ring buffer GET /api/v1/system/logs
            logs_res = client.get("/api/v1/system/logs?limit=500")
            assert logs_res.status_code == 200
            _assert_zero_canaries(logs_res.text, context="GET /api/v1/system/logs")

            # 7. Check diagnostic export .zip and .txt
            exp_zip = client.post(
                "/api/v1/system/logs/export", json={"format": "zip", "limit": 500}
            )
            assert exp_zip.status_code == 200
            with zipfile.ZipFile(io.BytesIO(exp_zip.content), "r") as zf:
                names = zf.namelist()
                for n in names:
                    assert not n.startswith("data/config/")
                    assert "portfolio" not in n.lower()
                    content = zf.read(n).decode("utf-8", errors="replace")
                    _assert_zero_canaries(content, context=f"export zip member {n}")
                    assert "portfolio_accounts" not in content
                    assert "portfolio_trades" not in content

            exp_txt = client.post(
                "/api/v1/system/logs/export", json={"format": "txt", "limit": 500}
            )
            assert exp_txt.status_code == 200
            _assert_zero_canaries(exp_txt.text, context="export txt")

            # 8. Confirm security boundaries (local LLM & web search engines stay 422 blocked)
            bad_local = client.put(
                "/api/v1/llm/config",
                json={"provider_type": "local", "provider_preset": "custom", "enabled": True},
            )
            assert bad_local.status_code == 422

            for forbidden_search in ("google", "bing", "baidu", "serpapi", "tavily"):
                bad_news = client.put(
                    f"/api/v1/news/providers/{forbidden_search}",
                    json={"enabled": True, "api_key": "k-blocked"},
                )
                assert bad_news.status_code == 422

        # 9. Flush & verify rotating disk log files logs/mie_*.log have 0 canary occurrences
        shutdown_logging()
        log_files = list((root / "logs").glob("mie_*.log"))
        assert log_files, "Expected rotating disk log file under logs/mie_*.log"
        for lf in log_files:
            _assert_zero_canaries(lf.read_text(encoding="utf-8", errors="replace"), context=lf.name)
    finally:
        shutdown_logging()


def test_complete_offline_and_zero_api_key_graceful_degradation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)

    async def _seed_offline_market() -> None:
        storage = await market_api.get_storage()
        try:
            await storage.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SSE",
                        industry="Food & Beverage",
                    )
                ]
            )
            await storage.write_bars(_seed_bars("600519.SH", count=120), overwrite_existing=True)
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed_offline_market())

    # Simulate total network outage on all external HTTP requests
    async def _always_offline(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise httpx.ConnectError("Simulated total offline environment")

    monkeypatch.setattr(httpx.AsyncClient, "get", _always_offline)
    monkeypatch.setattr(httpx.AsyncClient, "post", _always_offline)
    monkeypatch.setattr(httpx.AsyncClient, "request", _always_offline)

    app = create_app()
    with TestClient(app) as client:
        # 1. Core market bars & 0.6.x quantitative baseline prediction operate cleanly offline
        bars_res = client.get("/api/v1/market/bars?symbol=600519.SH&timeframe=1d")
        assert bars_res.status_code == 200
        assert len(bars_res.json().get("bars") or []) >= 95

        pred_res = client.get(
            "/api/v1/prediction/forecast?symbol=600519.SH&model_name=ridge_linear_baseline&horizon=5"
        )
        assert pred_res.status_code == 200
        assert "point_estimate" in pred_res.json()

        # 2. Private Portfolio account + BUY + DIVIDEND + summary + CSV/JSON work offline
        acc = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Offline Vault", "base_currency": "CNY", "initial_cash": "50000"},
        )
        assert acc.status_code == 200
        aid = acc.json()["account_id"]

        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "600519.SH",
                    "price": "1500",
                    "quantity": "15",
                    "fee": "5",
                    "trade_date": "2026-12-01",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "DIVIDEND",
                    "symbol": "600519.SH",
                    "price": "300",
                    "quantity": "1",
                    "fee": "0",
                    "trade_date": "2026-12-02",
                },
            ).status_code
            == 200
        )
        summary = client.get(f"/api/v1/portfolio/summary?account_id={aid}")
        assert summary.status_code == 200
        s_json = summary.json()
        assert any(a["alert_type"] == "single_stock_concentration" for a in s_json["risk_alerts"])
        assert client.get("/api/v1/portfolio/export?format=csv").status_code == 200
        assert client.get("/api/v1/portfolio/export?format=json").status_code == 200

        # 3. Zero-key health brief & news brief gracefully triage to llm_invalid_api (never 500)
        brief_no_key = client.post("/api/v1/portfolio/health-brief", json={"account_id": aid})
        assert brief_no_key.status_code == 422
        assert brief_no_key.json().get("error_code") == "llm_invalid_api"

        # 4. Configured LLM when completely offline triages cleanly to llm_network_proxy_required
        assert (
            client.put(
                "/api/v1/llm/config",
                json={
                    "provider_preset": "openai",
                    "base_url": "https://api.openai.com/v1",
                    "model_name": "gpt-4o-mini",
                    "api_key": "sk-offline-test-key",
                    "enabled": True,
                },
            ).status_code
            == 200
        )
        brief_offline = client.post("/api/v1/portfolio/health-brief", json={"account_id": aid})
        assert brief_offline.status_code == 503
        assert brief_offline.json().get("error_code") == "llm_network_proxy_required"

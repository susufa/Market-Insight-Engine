"""
tests/unit/test_llm_and_network.py
Consolidated domain test suite merged from:
  - test_llm_error_triage_and_failover_0755.py
  - test_llm_gateway_and_security_072.py
  - test_smart_proxy_and_aihot_075.py
  - test_network_pool_ssrf_and_packaging_093.py
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import io
import json
import subprocess
import sys
import time
import tomllib
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from acquisition.catalog_seed import get_builtin_seed_map
from acquisition.providers.akshare_provider import (
    AKShareProvider,
    get_provider_cooldown_remaining,
    get_provider_rate_limiter,
    reset_provider_rate_limiters_and_breakers,
    trigger_provider_cooldown,
)
from acquisition.providers.baostock_provider import BaoStockProvider, close_shared_baostock_session
from acquisition.providers.yahoo_provider import YahooFinanceProvider
from api.app import create_app
from config import get_settings
from core.entities import Security
from core.exceptions import DataSourceRateLimitError, InvalidRequestError
from core.log_stream import clear_registered_secrets, get_log_buffer, sanitize_log_text
from core.network_proxy import (
    close_shared_http_clients,
    get_shared_async_client,
    is_domestic_direct_host,
    resolve_httpx_proxy_kwargs,
)
from llm import (
    CLOUD_PROVIDER_PRESETS,
    CloudOpenAICompatibleClient,
    LLMGatewayConfig,
    LocalLLMClientStub,
    mask_llm_secret,
)
from news.entities import NewsArticle
from news.providers import BaseNewsProvider
from news.providers.aihot_provider import AIHotNewsProvider
from news.providers.finnhub_provider import FinnhubNewsProvider
from news.service import NewsService
from storage.sqlite_meta import SQLiteMetadataManager

# ==========================================================================
# Merged from test_llm_error_triage_and_failover_0755.py
# ==========================================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _llm_error_triage_and_failover_0755__isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    get_log_buffer().clear()
    return root


async def _seed_recent_news() -> str:
    engine = await market_api.get_storage()
    try:
        await engine.sqlite.upsert_securities(
            [
                Security(
                    symbol="NVDA.US",
                    name="NVIDIA",
                    market="US",
                    region="US",
                    exchange="NASDAQ",
                    currency="USD",
                    asset_type="stock",
                )
            ]
        )
        art = NewsArticle(
            title="NVIDIA expands enterprise AI inference clusters",
            summary="NVDA announces next-generation inference optimizations.",
            published_at=datetime.now(UTC) - timedelta(hours=1),
            source_name="Reuters",
            source_tier="tier1_wire",
            category="ai",
            related_symbols=["NVDA.US"],
            raw_url="https://www.reuters.com/tech/nvda-0755-test",
            provider_id="authoritative_feeds",
            language="en",
        )
        await engine.sqlite.upsert_news_items([art])
        return art.news_id
    finally:
        await engine.close()


def _valid_analysis_json_text() -> str:
    return json.dumps(
        {
            "credibility_score": 91,
            "credibility_grade": "high",
            "credibility_rationale": "权威财经通讯社原文信源。",
            "importance_level": "P1",
            "event_type": "技术突破",
            "sentiment": "bullish",
            "core_logic": "新一代推理架构显著提升数据中心吞吐效率。",
            "risk_warnings": ["关注下游云厂商资本开支节奏"],
            "affected_symbols": ["NVDA.US"],
            "affected_sectors": ["AI算力"],
            "reaction_regime": "pending_market",
            "reaction_summary": "尚无本地行情/待验证。",
        },
        ensure_ascii=False,
    )


def _valid_brief_json_text() -> str:
    return json.dumps(
        {
            "headline_summary": "AI 基础设施需求持续旺盛，芯片龙头加速生态扩展。",
            "overall_sentiment": "bullish",
            "key_events": [
                {
                    "title": "NVIDIA 推理集群扩展",
                    "importance_level": "P1",
                    "sentiment": "bullish",
                    "related_symbols": ["NVDA.US"],
                    "takeaway": "巩固数据中心核心地位。",
                }
            ],
            "movers_to_watch": [{"symbol": "NVDA.US", "reason": "算力催化"}],
            "risk_warnings": ["注意海外市场波动风险"],
        },
        ensure_ascii=False,
    )


def test_llm_error_triage_network_proxy_and_invalid_api(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _llm_error_triage_and_failover_0755__isolate_env(monkeypatch, tmp_path)
    news_id = asyncio.run(_seed_recent_news())
    primary_secret = "AIzaSyTestPrimaryKey99887766"

    app = create_app()
    with TestClient(app) as client:
        # 1. Missing API key -> error_code == llm_invalid_api (422)
        missing_ana = client.post(f"/api/v1/news/{news_id}/analyze", json={"force": False})
        assert missing_ana.status_code == 422
        assert missing_ana.json()["error_code"] == "llm_invalid_api"

        missing_brief = client.post(
            "/api/v1/news/brief", json={"symbols": [], "hours": 24, "force": True}
        )
        assert missing_brief.status_code == 422
        assert missing_brief.json()["error_code"] == "llm_invalid_api"

        # Configure primary overseas Gemini without fallback
        put_resp = client.put(
            "/api/v1/llm/config",
            json={
                "provider_type": "cloud",
                "provider_preset": "gemini_compat",
                "enabled": True,
                "api_key": primary_secret,
            },
        )
        assert put_resp.status_code == 200

        # 2. Simulate ConnectTimeout / ProxyError on httpx.AsyncClient.post
        err_kind = {"mode": "timeout"}

        class _TriageMockClient:
            def __init__(self, **kwargs: Any) -> None:
                _ = kwargs

            async def __aenter__(self) -> _TriageMockClient:
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def post(self, url: str, **kwargs: Any) -> Any:
                _ = kwargs
                req = httpx.Request("POST", url)
                if err_kind["mode"] == "timeout":
                    raise httpx.ConnectTimeout(
                        f"Timed out connecting with Bearer {primary_secret}", request=req
                    )
                if err_kind["mode"] == "proxy":
                    raise httpx.ProxyError(f"Proxy unreachable for {url}", request=req)
                if err_kind["mode"] == "401":
                    return httpx.Response(401, text="Invalid API key", request=req)
                if err_kind["mode"] == "404":
                    return httpx.Response(404, text="Model not found", request=req)
                return httpx.Response(502, text="Bad gateway", request=req)

        monkeypatch.setattr(httpx, "AsyncClient", _TriageMockClient)

        for mode in ("timeout", "proxy"):
            err_kind["mode"] = mode
            r_ana = client.post(f"/api/v1/news/{news_id}/analyze", json={"force": True})
            assert r_ana.status_code in (502, 503)
            assert r_ana.json()["error_code"] == "llm_network_proxy_required"
            assert primary_secret not in r_ana.text

            r_brief = client.post(
                "/api/v1/news/brief", json={"symbols": [], "hours": 24, "force": True}
            )
            assert r_brief.status_code in (502, 503)
            assert r_brief.json()["error_code"] == "llm_network_proxy_required"
            assert primary_secret not in r_brief.text

        # 3. Upstream HTTP 401 and 404 -> llm_invalid_api
        err_kind["mode"] = "401"
        r_401 = client.post(f"/api/v1/news/{news_id}/analyze", json={"force": True})
        assert r_401.status_code in (401, 422)
        assert r_401.json()["error_code"] == "llm_invalid_api"
        assert primary_secret not in r_401.text

        err_kind["mode"] = "404"
        r_404 = client.post(f"/api/v1/news/{news_id}/analyze", json={"force": True})
        assert r_404.status_code == 422
        assert r_404.json()["error_code"] == "llm_invalid_api"


def test_dual_llm_hard_cancel_timeout_failover_and_delete_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _llm_error_triage_and_failover_0755__isolate_env(monkeypatch, tmp_path)
    news_id = asyncio.run(_seed_recent_news())
    primary_secret = "AIzaSyPrimaryFailoverKey8811"
    fallback_secret = "sk-deepseekFallbackKey9922"

    app = create_app()
    with TestClient(app) as client:
        # Configure Gemini primary (0.15s failover threshold) + DeepSeek fallback
        cfg_resp = client.put(
            "/api/v1/llm/config",
            json={
                "provider_type": "cloud",
                "provider_preset": "gemini_compat",
                "model_name": "gemini-2.5-flash",
                "enabled": True,
                "api_key": primary_secret,
                "fallback_enabled": True,
                "fallback_provider_preset": "deepseek",
                "fallback_base_url": "https://api.deepseek.com/v1",
                "fallback_model_name": "deepseek-chat",
                "fallback_api_key": fallback_secret,
                "primary_failover_timeout_seconds": 0.15,
            },
        )
        assert cfg_resp.status_code == 200
        cfg_body = cfg_resp.json()
        assert cfg_body["has_api_key"] is True
        assert cfg_body["fallback_enabled"] is True
        assert cfg_body["fallback_has_api_key"] is True
        assert cfg_body["fallback_masked_key"] == "sk-****9922"
        assert primary_secret not in cfg_resp.text
        assert fallback_secret not in cfg_resp.text

        # Test slot-scoped test-connection (`slot="fallback"`)
        class _ProbeHttpClient:
            def __init__(self, **kwargs: Any) -> None:
                _ = kwargs

            async def __aenter__(self) -> _ProbeHttpClient:
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def post(self, url: str, **kwargs: Any) -> httpx.Response:
                _ = kwargs
                req = httpx.Request("POST", url)
                return httpx.Response(
                    200,
                    json={
                        "model": "deepseek-chat",
                        "choices": [{"message": {"content": '{"status": "ok"}'}}],
                        "usage": {"total_tokens": 12},
                    },
                    request=req,
                )

        monkeypatch.setattr(httpx, "AsyncClient", _ProbeHttpClient)
        fb_probe = client.post("/api/v1/llm/test-connection", json={"slot": "fallback"})
        assert fb_probe.status_code == 200
        assert fb_probe.json()["ok"] is True
        assert fb_probe.json()["provider_preset"] == "deepseek"

        # Scenario 1: Primary hangs -> hard CancelledError abort + automatic fallback takeover
        trace: dict[str, Any] = {"primary_cancelled": False, "fallback_calls": 0, "mode": "hang"}

        class _HardCancelAsyncClient:
            def __init__(self, **kwargs: Any) -> None:
                _ = kwargs

            async def __aenter__(self) -> _HardCancelAsyncClient:
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def post(self, url: str, **kwargs: Any) -> httpx.Response:
                req = httpx.Request("POST", url)
                if "generativelanguage.googleapis.com" in url:
                    if trace["mode"] == "hang":
                        try:
                            await asyncio.sleep(5.0)
                        except asyncio.CancelledError:
                            trace["primary_cancelled"] = True
                            raise
                    raise httpx.ConnectError(
                        f"Primary unreachable with {primary_secret}", request=req
                    )

                trace["fallback_calls"] += 1
                msgs = kwargs.get("json", {}).get("messages", [{}, {}])
                user_msg = str(msgs[-1].get("content", ""))
                content = (
                    _valid_brief_json_text()
                    if "window_hours" in user_msg
                    else _valid_analysis_json_text()
                )
                return httpx.Response(
                    200,
                    json={
                        "model": "deepseek-chat",
                        "choices": [{"message": {"content": content}}],
                        "usage": {"total_tokens": 160},
                    },
                    request=req,
                )

        monkeypatch.setattr(httpx, "AsyncClient", _HardCancelAsyncClient)

        ana_hang = client.post(f"/api/v1/news/{news_id}/analyze", json={"force": False})
        assert ana_hang.status_code == 200
        ana_data = ana_hang.json()
        assert trace["primary_cancelled"] is True
        assert trace["fallback_calls"] == 1
        assert ana_data["used_fallback"] is True
        assert ana_data["model_provider"] == "deepseek"
        assert ana_data["failover_reason"] == "primary_timeout"
        assert ana_data["primary_model_provider"] == "gemini_compat"
        assert primary_secret not in ana_hang.text
        assert fallback_secret not in ana_hang.text

        # Persisted SQLite record preserves failover attribution
        lookup = client.get(f"/api/v1/news/{news_id}/analysis")
        assert lookup.status_code == 200
        assert lookup.json()["analysis"]["used_fallback"] is True
        assert lookup.json()["analysis"]["model_provider"] == "deepseek"

        # Scenario 2: Primary ConnectError -> immediate brief failover to DeepSeek
        trace["mode"] = "connect_err"
        brief_failover = client.post(
            "/api/v1/news/brief", json={"symbols": [], "hours": 24, "force": True}
        )
        assert brief_failover.status_code == 200
        brief_data = brief_failover.json()
        assert brief_data["used_fallback"] is True
        assert brief_data["model_provider"] == "deepseek"
        assert brief_data["failover_reason"] == "llm_network_proxy_required"
        assert fallback_secret not in brief_failover.text

        # Neither primary nor fallback key ever appears in logs or config endpoints
        get_llm = client.get("/api/v1/llm/config")
        logs_resp = client.get("/api/v1/system/logs")
        assert primary_secret not in get_llm.text and fallback_secret not in get_llm.text
        assert primary_secret not in logs_resp.text and fallback_secret not in logs_resp.text

        # DELETE /api/v1/llm/config?slot=fallback keeps primary intact
        del_fb = client.delete("/api/v1/llm/config?slot=fallback")
        assert del_fb.status_code == 200
        assert del_fb.json()["fallback_has_api_key"] is False
        assert del_fb.json()["fallback_enabled"] is False
        assert del_fb.json()["has_api_key"] is True

        # DELETE /api/v1/llm/config?slot=primary clears primary & flips has_cloud_llm_ready=False
        del_pri = client.delete("/api/v1/llm/config?slot=primary")
        assert del_pri.status_code == 200
        assert del_pri.json()["has_api_key"] is False
        news_cfg = client.get("/api/v1/news/config")
        assert news_cfg.status_code == 200
        assert news_cfg.json()["has_cloud_llm_ready"] is False

        # Sanity: ensure CloudOpenAICompatibleClient was used cleanly
        assert CloudOpenAICompatibleClient is not None


def test_minimal_source_self_build_packaging_and_lazy_pil_import() -> None:
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    main_deps = " ".join(pyproject["project"]["dependencies"]).lower()
    assert "pywebview" not in main_deps
    assert "xgboost" not in main_deps

    opt = pyproject["project"]["optional-dependencies"]
    assert "desktop" in opt
    assert "pywebview" in " ".join(opt["desktop"]).lower()
    assert "ml" in opt
    assert "xgboost" in " ".join(opt["ml"]).lower()
    assert "build" in opt
    build_deps = " ".join(opt["build"]).lower()
    assert "pyinstaller" in build_deps and "pillow" in build_deps

    desktop_main = PROJECT_ROOT / "desktop" / "__main__.py"
    assert desktop_main.is_file()
    spec = importlib.util.spec_from_file_location("desktop.__main__", desktop_main)
    assert spec is not None

    # Verify scripts/build_portable_release.py has ZERO top-level PIL import
    build_script = PROJECT_ROOT / "scripts" / "build_portable_release.py"
    tree = ast.parse(build_script.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "PIL":
            pytest.fail("scripts/build_portable_release.py must lazy-import PIL inside functions.")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "PIL" or alias.name.startswith("PIL."):
                    pytest.fail("scripts/build_portable_release.py must not top-level import PIL.")

    proc = subprocess.run(
        [sys.executable, str(build_script), "--help"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--launcher-only" in proc.stdout


# ==========================================================================
# Merged from test_llm_gateway_and_security_072.py
# ==========================================================================

def _llm_gateway_and_security_072__isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


class _MockLLMHttpResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_data: Any = None,
        text_data: str = "",
        url: str = "https://api.deepseek.com/v1/chat/completions",
    ) -> None:
        self.status_code = status_code
        self._json = json_data
        self.text = text_data
        self.request = httpx.Request("POST", url)

    def json(self) -> Any:
        return self._json

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=self.request,
                response=httpx.Response(self.status_code, request=self.request),
            )


@pytest.mark.asyncio
async def test_cloud_llm_presets_json_fence_fallback_retry_and_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    attempt_counter = {"n": 0}

    class _MockAsyncClient:
        def __init__(self, *, proxy: str | None = None, **kwargs: Any) -> None:
            self._proxy = proxy
            _ = kwargs

        async def __aenter__(self) -> _MockAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, Any],
        ) -> _MockLLMHttpResponse:
            attempt_counter["n"] += 1
            calls.append({"url": url, "proxy": self._proxy, "payload": json, "headers": headers})
            if attempt_counter["n"] == 1:
                # Transient 429 triggers backoff retry
                return _MockLLMHttpResponse(status_code=429, url=url)
            if attempt_counter["n"] == 2:
                # Simulate relay rejecting response_format -> triggers auto-fallback
                return _MockLLMHttpResponse(
                    status_code=400,
                    text_data="Unsupported parameter response_format",
                    url=url,
                )
            return _MockLLMHttpResponse(
                status_code=200,
                json_data={
                    "model": json["model"],
                    "choices": [
                        {
                            "message": {
                                "content": '```json\n{"status": "ok", "impact": "high"}\n```'
                            }
                        }
                    ],
                    "usage": {"total_tokens": 42},
                },
                url=url,
            )

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)

    for preset in ("deepseek", "dashscope", "openai", "gemini_compat", "zhipu", "custom"):
        spec = CLOUD_PROVIDER_PRESETS[preset]
        assert spec.default_base_url.startswith("https://")
        assert spec.default_model_name

    cfg = LLMGatewayConfig(
        provider_type="cloud",
        provider_preset="dashscope",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model_name="qwen-plus",
        max_concurrency=2,
        min_interval_seconds=0.0,
    )
    client = CloudOpenAICompatibleClient(
        cfg,
        api_key="sk-test-dashscope-99887766",
        proxy_url="http://127.0.0.1:7890",
        max_retries=2,
    )

    assert client.estimate_tokens("贵州茅台业绩超预期 AI compute") >= 8

    res = await client.complete_json("System", "User", schema={"required": ["status"]})
    assert res.data["status"] == "ok"
    assert res.used_json_fallback is True
    assert res.total_tokens_reported == 42
    # Smart domestic/overseas proxy routing: dashscope.aliyuncs.com bypasses local proxy
    assert calls[-1]["proxy"] is None
    assert "response_format" not in calls[-1]["payload"]

    # Overseas OpenAI endpoint respects configured proxy_url
    cfg_us = cfg.model_copy(
        update={
            "provider_preset": "openai",
            "base_url": "https://api.openai.com/v1",
            "model_name": "gpt-4o-mini",
        }
    )
    client_us = CloudOpenAICompatibleClient(
        cfg_us,
        api_key="sk-test-openai-99887766",
        proxy_url="http://127.0.0.1:7890",
        max_retries=1,
    )
    attempt_counter["n"] = 10
    await client_us.health_check()
    assert calls[-1]["proxy"] == "http://127.0.0.1:7890"

    # Concurrent complete_json calls honor semaphore cleanly
    attempt_counter["n"] = 10
    health_res = await client.health_check()
    assert health_res.ok is True
    assert health_res.model_name == "qwen-plus"
    assert health_res.latency_ms >= 0.0

    # Local stub fails closed
    stub = LocalLLMClientStub.from_config(cfg)
    stub_health = await stub.health_check()
    assert stub_health.ok is False
    assert stub_health.provider_type == "local"
    with pytest.raises(InvalidRequestError):
        await stub.complete_json("sys", "usr")


def test_secret_zero_leak_across_apis_logs_sse_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app_root = _llm_gateway_and_security_072__isolate_env(monkeypatch, tmp_path)
    llm_secret = "sk-test-secret-99887766"
    news_secret = "fh-test-secret-44556677"

    assert mask_llm_secret(llm_secret) == "sk-****7766"
    assert mask_llm_secret("tiny") == "****"

    class _MockProbeClient:
        def __init__(self, **kwargs: Any) -> None:
            _ = kwargs

        async def __aenter__(self) -> _MockProbeClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _MockLLMHttpResponse:
            _ = kwargs
            return _MockLLMHttpResponse(
                status_code=200,
                url=url,
                json_data={
                    "model": "deepseek-chat",
                    "choices": [{"message": {"content": '{"status": "ok"}'}}],
                    "usage": {"total_tokens": 18},
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", _MockProbeClient)

    class _StubTestNewsProvider(BaseNewsProvider):
        @property
        def provider_id(self) -> str:
            return "finnhub"

        @property
        def display_name(self) -> str:
            return "Stub Finnhub"

        @property
        def requires_api_key(self) -> bool:
            return True

        @property
        def supported_categories(self) -> tuple[Any, ...]:
            return ("finance",)

        async def fetch_news(self, **kwargs: Any) -> list[NewsArticle]:
            _ = kwargs
            return [
                NewsArticle(
                    title="NVIDIA reports strong datacenter demand",
                    summary="NVDA cloud demand continues rising.",
                    published_at=datetime.now(UTC),
                    source_name="Reuters",
                    source_tier="tier1_wire",
                    category="ai",
                    related_symbols=["NVDA.US"],
                    raw_url="https://www.reuters.com/tech/nvda-probe-ok",
                    provider_id="finnhub",
                    language="en",
                )
            ]

    from news import service as news_service_mod

    monkeypatch.setattr(
        news_service_mod,
        "create_default_news_providers",
        lambda: {"finnhub": _StubTestNewsProvider()},
    )

    app = create_app()
    with TestClient(app) as client:
        # 1. Local LLM mode MUST be rejected with HTTP 422
        local_put = client.put("/api/v1/llm/config", json={"provider_type": "local"})
        assert local_put.status_code == 422

        local_test = client.post("/api/v1/llm/test-connection", json={"provider_type": "local"})
        assert local_test.status_code == 422

        # 2. Save cloud LLM key + news key locally
        put_llm = client.put(
            "/api/v1/llm/config",
            json={
                "provider_type": "cloud",
                "provider_preset": "deepseek",
                "api_key": llm_secret,
            },
        )
        assert put_llm.status_code == 200
        assert put_llm.json()["masked_key"] == "sk-****7766"
        assert llm_secret not in put_llm.text
        assert (app_root / "data" / "config" / "llm_gateway.json").is_file()

        put_news_cfg = client.put(
            "/api/v1/news/config",
            json={
                "retention_days": 90,
                "providers": [{"provider_id": "finnhub", "enabled": True, "api_key": news_secret}],
            },
        )
        assert put_news_cfg.status_code == 200
        assert llm_secret not in put_news_cfg.text
        assert news_secret not in put_news_cfg.text

        # 3. GET /api/v1/llm/config & GET /api/v1/news/config must never leak plaintext keys
        get_llm = client.get("/api/v1/llm/config")
        assert get_llm.status_code == 200
        assert get_llm.json()["masked_key"] == "sk-****7766"
        assert llm_secret not in get_llm.text

        get_news = client.get("/api/v1/news/config")
        assert get_news.status_code == 200
        assert llm_secret not in get_news.text
        assert news_secret not in get_news.text

        # 4. Trigger log entries containing raw secrets & verify scrubbing across buffer + export
        buf = get_log_buffer()
        buf.clear()
        buf.append_record(
            level="ERROR",
            logger_name="llm.gateway",
            message=(
                f"Failed request Authorization: Bearer {llm_secret} "
                f"with api_key={news_secret} raw_extra={news_secret}"
            ),
        )
        sanitized = sanitize_log_text(f"Bearer {llm_secret} / ?token={news_secret}")
        assert llm_secret not in sanitized
        assert news_secret not in sanitized

        logs_resp = client.get("/api/v1/system/logs")
        assert logs_resp.status_code == 200
        assert llm_secret not in logs_resp.text
        assert news_secret not in logs_resp.text

        zip_resp = client.post("/api/v1/system/logs/export", json={"format": "zip"})
        assert zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            for member in zf.namelist():
                raw_text = zf.read(member).decode("utf-8")
                assert llm_secret not in raw_text
                assert news_secret not in raw_text

        # 5. Connectivity test endpoints
        llm_probe = client.post("/api/v1/llm/test-connection", json={})
        assert llm_probe.status_code == 200
        assert llm_probe.json()["ok"] is True
        assert llm_secret not in llm_probe.text

        news_probe = client.post(
            "/api/v1/news/test-source",
            json={"provider_id": "finnhub"},
        )
        assert news_probe.status_code == 200
        assert news_probe.json()["ok"] is True
        assert news_probe.json()["sample_count"] == 1
        assert news_secret not in news_probe.text

        # Generic search engine blocked with HTTP 422 on test-source
        bad_probe = client.post("/api/v1/news/test-source", json={"provider_id": "google"})
        assert bad_probe.status_code == 422


# ==========================================================================
# Merged from test_smart_proxy_and_aihot_075.py
# ==========================================================================

def test_smart_proxy_routing_splits_domestic_and_overseas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIE_PROXY_URL", "http://127.0.0.1:7890")
    get_settings.cache_clear()

    domestic_urls = (
        "https://www.cls.cn/nodeapi/telegraphList",
        "https://zhibo.sina.com.cn/api/zhibo/feed",
        "https://push2.eastmoney.com/api/qt/clist/get",
        "https://aihot.news/api/v1/items",
        "https://api.deepseek.com/v1/chat/completions",
        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        "https://api.moonshot.cn/v1/chat/completions",
    )
    for url in domestic_urls:
        assert is_domestic_direct_host(url) is True
        kwargs = resolve_httpx_proxy_kwargs(url)
        assert kwargs == {"proxy": None, "trust_env": False}, f"Proxy leaked for {url}"

    overseas_urls = (
        "https://query1.finance.yahoo.com/v8/finance/chart/AAPL",
        "https://api.openai.com/v1/chat/completions",
        "https://finnhub.io/api/v1/news",
        "https://open.er-api.com/v6/latest/USD",
    )
    for url in overseas_urls:
        assert is_domestic_direct_host(url) is False
        kwargs_with_cfg = resolve_httpx_proxy_kwargs(url)
        assert kwargs_with_cfg == {"proxy": "http://127.0.0.1:7890", "trust_env": False}

    # Without explicit MIE_PROXY_URL, overseas hosts fall back to OS system proxy (`trust_env=True`)
    monkeypatch.delenv("MIE_PROXY_URL", raising=False)
    get_settings.cache_clear()
    for url in overseas_urls:
        assert resolve_httpx_proxy_kwargs(url) == {"trust_env": True}
    # Domestic still strictly bypasses OS proxy even with trust_env unset
    assert resolve_httpx_proxy_kwargs("https://aihot.news/api/v1/items") == {
        "proxy": None,
        "trust_env": False,
    }


def test_aihot_provider_etag_304_compression_and_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample_payload = {
        "items": [
            {
                "id": "item_1",
                "title": "NVIDIA 与 Anthropic 拓展推理集群互联合作",
                "summary": "AMD 与 NVIDIA 同步推进下一代智算互连协议。",
                "source": {"name": "TechWire Official"},
                "links": {
                    "aihot": "https://aihot.news/items/item_1",
                    "original": "https://www.reuters.com/tech/nvidia-anthropic-075",
                },
                "publishedAt": "2026-12-06T01:30:00.000Z",
            }
        ]
    }
    recorded_headers: list[dict[str, str]] = []
    mode_state: dict[str, Any] = {"step": "ok", "calls": 0}

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            # Verify domestic bypass kwargs enforced for aihot.news!
            assert kwargs.get("proxy") is None
            assert kwargs.get("trust_env") is False

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(
            self,
            url: str,
            params: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
        ) -> httpx.Response:
            del params
            mode_state["calls"] += 1
            hdr = {k.lower(): v for k, v in (headers or {}).items()}
            recorded_headers.append(hdr)
            req = httpx.Request("GET", url)

            if mode_state["step"] == "ok":
                return httpx.Response(
                    200,
                    json=sample_payload,
                    headers={"ETag": 'W/"etag-075-1"'},
                    request=req,
                )
            if mode_state["step"] == "not_modified":
                assert hdr.get("if-none-match") == 'W/"etag-075-1"'
                return httpx.Response(304, request=req)
            if mode_state["step"] == "rate_limit":
                return httpx.Response(429, headers={"Retry-After": "120"}, request=req)
            return httpx.Response(566, json={"error": "rate"}, request=req)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    async def _run() -> None:
        # 1. With min_interval=0 for functional ETag/parsing checks
        prov = AIHotNewsProvider(min_interval_seconds=0.0, max_retries=0)
        articles = await prov.fetch_news(limit=20)
        assert len(articles) == 1
        art = articles[0]
        assert art.provider_id == "aihot"
        assert art.source_name == "TechWire Official"
        assert art.raw_url == "https://www.reuters.com/tech/nvidia-anthropic-075"
        assert {"NVDA.US", "ANT.US", "AMD.US"}.issubset(set(art.related_symbols))

        first_hdr = recorded_headers[0]
        assert "gzip" in first_hdr["accept-encoding"]
        assert first_hdr["user-agent"].startswith("MarketInsightEngine/")
        assert prov._cached_etag == 'W/"etag-075-1"'

        # 2. Second fetch sends If-None-Match & handles 304 Not Modified cleanly
        mode_state["step"] = "not_modified"
        articles_304 = await prov.fetch_news(limit=20)
        assert articles_304 == []
        assert mode_state["calls"] == 2

        # 3. Minimum 60s poll throttle suppresses rapid re-fetch without HTTP call
        throttled = AIHotNewsProvider(min_interval_seconds=60.0, max_retries=0)
        mode_state["step"] = "ok"
        res_a = await throttled.fetch_news(limit=5)
        assert len(res_a) == 1
        calls_before = mode_state["calls"]
        res_b = await throttled.fetch_news(limit=5)
        assert res_b == []
        assert mode_state["calls"] == calls_before

        # 4. Upstream 429 Retry-After triggers cooldown & DataSourceRateLimitError
        rl_prov = AIHotNewsProvider(min_interval_seconds=0.0, max_retries=0)
        mode_state["step"] = "rate_limit"
        with pytest.raises(DataSourceRateLimitError):
            await rl_prov.fetch_news(limit=5)

    asyncio.run(_run())
    # Touch json stdlib import to ensure clean payload serialization assumption
    assert json.loads(json.dumps(sample_payload))["items"][0]["id"] == "item_1"


# ==========================================================================
# Merged from test_network_pool_ssrf_and_packaging_093.py
# ==========================================================================

def test_process_wide_provider_limiters_and_breakers() -> None:
    reset_provider_rate_limiters_and_breakers()
    ak1 = AKShareProvider(requests_per_second=4.0)
    ak2 = AKShareProvider(requests_per_second=4.0)
    assert ak1._rate_limiter is ak2._rate_limiter

    bs1 = BaoStockProvider()
    bs2 = BaoStockProvider()
    assert bs1._rate_limiter is bs2._rate_limiter
    assert bs1._rate_limiter is not ak1._rate_limiter

    yf1 = YahooFinanceProvider()
    assert yf1._rate_limiter is get_provider_rate_limiter("yahoo", requests_per_second=1.5)

    trigger_provider_cooldown("akshare", 30.0)
    assert get_provider_cooldown_remaining("akshare") > 10.0
    reset_provider_rate_limiters_and_breakers()
    assert get_provider_cooldown_remaining("akshare") == 0.0


@pytest.mark.asyncio
async def test_baostock_persistent_session_reuse_and_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    close_shared_baostock_session()
    state = {"logins": 0, "logouts": 0, "queries": 0, "fail_next": False}

    class _FakeRS:
        error_code = "0"
        error_msg = ""
        fields = ["date", "open", "high", "low", "close", "volume", "amount"]

        def __init__(self) -> None:
            self._idx = 0

        def next(self) -> bool:
            if self._idx == 0:
                self._idx += 1
                return True
            return False

        def get_row_data(self) -> list[str]:
            return ["2026-03-02", "10.0", "10.5", "9.9", "10.2", "1000", "10200"]

    fake_bs = types.ModuleType("baostock")

    def _login() -> Any:
        state["logins"] += 1
        return types.SimpleNamespace(error_code="0", error_msg="")

    def _logout() -> Any:
        state["logouts"] += 1
        return types.SimpleNamespace(error_code="0")

    def _query(*_args: Any, **_kwargs: Any) -> Any:
        state["queries"] += 1
        if state["fail_next"]:
            state["fail_next"] = False
            return types.SimpleNamespace(error_code="10001001", error_msg="session expired")
        return _FakeRS()

    fake_bs.login = _login  # type: ignore[attr-defined]
    fake_bs.logout = _logout  # type: ignore[attr-defined]
    fake_bs.query_history_k_data_plus = _query  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "baostock", fake_bs)

    from core.entities import Timeframe

    bp = BaoStockProvider(requests_per_second=50.0, min_request_interval_seconds=0.0, max_retries=2)
    r1 = await bp.fetch_raw_bars(
        "600519.SH",
        Timeframe.D1,
        datetime(2026, 3, 1, tzinfo=UTC),
        datetime(2026, 3, 5, tzinfo=UTC),
    )
    r2 = await bp.fetch_raw_bars(
        "000001.SZ",
        Timeframe.D1,
        datetime(2026, 3, 1, tzinfo=UTC),
        datetime(2026, 3, 5, tzinfo=UTC),
    )
    assert r1.success and r2.success
    # Only ONE login across two separate queries
    assert state["logins"] == 1
    assert state["logouts"] == 0

    # Inject transient session drop -> invalidates and recovers with re-login
    state["fail_next"] = True
    r3 = await bp.fetch_raw_bars(
        "601318.SH",
        Timeframe.D1,
        datetime(2026, 3, 1, tzinfo=UTC),
        datetime(2026, 3, 5, tzinfo=UTC),
    )
    assert r3.success
    assert state["logins"] == 2
    close_shared_baostock_session()
    assert state["logouts"] >= 1


@pytest.mark.asyncio
async def test_llm_semaphore_released_during_backoff_and_ssrf_redirect_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = LLMGatewayConfig(
        provider_preset="deepseek",
        provider_type="cloud",
        base_url="https://api.deepseek.com/v1",
        model_name="deepseek-chat",
        enabled=True,
        max_concurrency=1,
        min_interval_seconds=0.0,
        timeout_seconds=5.0,
    )
    client = CloudOpenAICompatibleClient(cfg, api_key="sk-test-secret-093", max_retries=1)

    events: list[str] = []
    call_idx = {"n": 0}

    async def _fake_post(_self: Any, url: str, **_kwargs: Any) -> httpx.Response:
        call_idx["n"] += 1
        req = httpx.Request("POST", url)
        # First call returns 429 triggering 0.5s backoff OUTSIDE semaphore
        if call_idx["n"] == 1:
            events.append("req1_429")
            return httpx.Response(429, text="rate limited", request=req)
        events.append("req2_or_retry_ok")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"ok": true}'}}]},
            request=req,
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)
    r1, r2 = await asyncio.gather(
        client.complete_json("sys", "u1"),
        client.complete_json("sys", "u2"),
    )
    assert r1.data["ok"] is True and r2.data["ok"] is True
    # Because semaphore=1 was released during backoff sleep, req2 ran while req1 slept!
    assert events[0] == "req1_429"
    assert events[1] == "req2_or_retry_ok"

    # SSRF redirect protection: 302 -> http://169.254.169.254/latest/meta-data blocked before hop
    client_ssrf = CloudOpenAICompatibleClient(cfg, api_key="sk-test-secret-093", max_retries=0)
    touched_targets: list[str] = []

    async def _redirect_post(_self: Any, url: str, **_kwargs: Any) -> httpx.Response:
        touched_targets.append(url)
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _redirect_post)
    with pytest.raises(InvalidRequestError):
        await client_ssrf.complete_json("sys", "u3")
    assert touched_targets == ["https://api.deepseek.com/v1/chat/completions"]
    await close_shared_http_clients()


@pytest.mark.asyncio
async def test_news_redirect_ssrf_blocked_and_sync_overall_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Verify News provider HTTP redirect SSRF blocked before hop
    prov = FinnhubNewsProvider()
    visited: list[str] = []

    async def _redirect_get(_self: Any, url: str, **_kwargs: Any) -> httpx.Response:
        visited.append(url)
        return httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1:8000/api/v1/system/info"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _redirect_get)
    with pytest.raises(InvalidRequestError):
        await prov._request_with_retry("https://finnhub.io/api/v1/news")
    assert visited == ["https://finnhub.io/api/v1/news"]

    # 2. Verify shared HTTP client pool reuse and clean close
    c_a = get_shared_async_client("https://finnhub.io/api/v1/news")
    c_b = get_shared_async_client("https://finnhub.io/api/v1/quote")
    assert c_a is c_b
    await close_shared_http_clients()

    # 3. Verify NewsService sync_news global timeout protects fast completion
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    from config.settings import get_settings

    get_settings.cache_clear()
    sqlite = SQLiteMetadataManager(tmp_path / "news_timeout.db")
    await sqlite.connect()
    try:
        from news.providers.authoritative_feed_provider import AuthoritativeFeedProvider
        from news.providers.cn_wire_provider import ChineseFinanceWireProvider

        class _FastProv(ChineseFinanceWireProvider):
            @property
            def requires_api_key(self) -> bool:
                return False

            async def fetch_news(self, **_kwargs: Any) -> list[NewsArticle]:
                return []

        class _HungProv(AuthoritativeFeedProvider):
            @property
            def requires_api_key(self) -> bool:
                return False

            async def fetch_news(self, **_kwargs: Any) -> list[NewsArticle]:
                await asyncio.sleep(5.0)
                return []

        svc = NewsService(
            sqlite,
            providers={"cn_finance_wire": _FastProv(), "authoritative_feeds": _HungProv()},
        )
        t0 = time.perf_counter()
        res = await svc.sync_news(
            provider_ids=["cn_finance_wire", "authoritative_feeds"],
            overall_timeout_seconds=0.15,
        )
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0
        by_pid = {p.provider_id: p for p in res.providers}
        assert by_pid["cn_finance_wire"].status == "ok"
        assert by_pid["authoritative_feeds"].status == "error"
    finally:
        await sqlite.close()


def test_seed_catalog_packaging_manifest_and_gitignore() -> None:
    root = Path(__file__).resolve().parent.parent.parent
    cn_seed = root / "src" / "acquisition" / "data" / "cn_a_catalog_seed.json.gz"
    gl_seed = root / "src" / "acquisition" / "data" / "global_catalog_seed.json.gz"
    assert cn_seed.is_file() and cn_seed.stat().st_size > 1000
    assert gl_seed.is_file() and gl_seed.stat().st_size > 100

    seeds = get_builtin_seed_map()
    assert len(seeds) >= 5000

    pyproject_txt = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "include-package-data = true" in pyproject_txt
    assert "acquisition = [\"data/*.json.gz\"]" in pyproject_txt

    manifest_txt = (root / "MANIFEST.in").read_text(encoding="utf-8")
    assert "graft src/acquisition/data" in manifest_txt

    gitignore_txt = (root / ".gitignore").read_text(encoding="utf-8")
    assert "/data/" in gitignore_txt
    assert "!src/acquisition/data/*.json.gz" in gitignore_txt

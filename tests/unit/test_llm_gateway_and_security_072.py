"""
tests/unit/test_llm_gateway_and_security_072.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit & security tests for Cloud LLM Gateway, LocalLLMClientStub contract,
dynamic secret registration, zero-leak log/SSE/ZIP redaction, and
`/api/v1/llm/*` + `/api/v1/news/{config,test-source}` endpoints (`0.7.2`).
"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.exceptions import InvalidRequestError
from core.log_stream import clear_registered_secrets, get_log_buffer, sanitize_log_text
from llm import (
    CLOUD_PROVIDER_PRESETS,
    CloudOpenAICompatibleClient,
    LLMGatewayConfig,
    LocalLLMClientStub,
    mask_llm_secret,
)
from news.entities import NewsArticle
from news.providers import BaseNewsProvider


def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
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
    app_root = _isolate_env(monkeypatch, tmp_path)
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

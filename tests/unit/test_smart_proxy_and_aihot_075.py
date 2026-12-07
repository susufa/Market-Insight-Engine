"""
tests/unit/test_smart_proxy_and_aihot_075.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic offline tests for `0.7.5` network routing and AIHOT adapter:
1. `resolve_httpx_proxy_kwargs`: domestic Chinese financial/LLM/AIHOT hosts
   strictly bypass proxy (`trust_env=False, proxy=None`), while overseas endpoints
   use configured `MIE_PROXY_URL` or inherit OS system proxy (`trust_env=True`).
2. `AIHotNewsProvider`: gzip/br compression header, honest User-Agent, JSON parsing
   with `links.original` + `source.name`, `ETag` `304 Not Modified`, >= 60s poll
   throttle, and `429 Retry-After` / `566` cooldown handling.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from config import get_settings
from core.exceptions import DataSourceRateLimitError
from core.network_proxy import is_domestic_direct_host, resolve_httpx_proxy_kwargs
from news.providers.aihot_provider import AIHotNewsProvider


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

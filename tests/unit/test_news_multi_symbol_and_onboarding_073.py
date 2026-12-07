"""
tests/unit/test_news_multi_symbol_and_onboarding_073.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Tests for 0.7.3 backend enhancements:
- `GET /api/v1/news/items?symbols=...` multi-symbol OR filtering & empty handling
- `GET /api/v1/news/config` onboarding readiness flags lifecycle without leaking keys
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.log_stream import clear_registered_secrets
from news.entities import NewsArticle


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


async def _seed_articles() -> None:
    engine = await market_api.get_storage()
    try:
        now = datetime.now(UTC)
        articles = [
            NewsArticle(
                title="NVIDIA announces new Blackwell interconnect",
                summary="NVDA expands datacenter throughput.",
                published_at=now - timedelta(minutes=10),
                source_name="Reuters",
                source_tier="tier1_wire",
                category="ai",
                related_symbols=["NVDA.US"],
                raw_url="https://www.reuters.com/tech/nvda-073",
                provider_id="authoritative_feeds",
                language="en",
            ),
            NewsArticle(
                title="贵州茅台三季度稳健分红",
                summary="600519.SH 现金流充足。",
                published_at=now - timedelta(minutes=20),
                source_name="财联社",
                source_tier="tier1_wire",
                category="finance",
                related_symbols=["600519.SH"],
                raw_url="https://www.cls.cn/detail/600519073",
                provider_id="cn_finance_wire",
                language="zh",
            ),
            NewsArticle(
                title="Apple unveils new edge AI SDK",
                summary="AAPL developer tools expand.",
                published_at=now - timedelta(minutes=30),
                source_name="CNBC",
                source_tier="tier1_wire",
                category="ai",
                related_symbols=["AAPL.US"],
                raw_url="https://www.cnbc.com/2026/12/06/aapl-073.html",
                provider_id="finnhub",
                language="en",
            ),
        ]
        await engine.sqlite.upsert_news_items(articles)
    finally:
        await engine.close()
        market_api._storage_engine = None


def test_multi_symbol_filter_and_onboarding_config_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    asyncio.run(_seed_articles())

    secret_llm = "sk-onb-secret-073-9a2e"
    app = create_app()
    with TestClient(app) as client:
        # 1. Multi-symbol OR query (`symbols=NVDA.US,600519.SH`) excludes AAPL.US
        multi_resp = client.get(
            "/api/v1/news/items",
            params={"symbols": "NVDA.US, 600519.SH"},
        )
        assert multi_resp.status_code == 200
        m_data = multi_resp.json()
        assert m_data["total"] == 2
        returned_titles = {it["title"] for it in m_data["items"]}
        assert "Apple unveils new edge AI SDK" not in returned_titles

        # 2. Empty `symbols=` string (empty watchlist) safely returns 0 items
        empty_resp = client.get("/api/v1/news/items", params={"symbols": ""})
        assert empty_resp.status_code == 200
        assert empty_resp.json()["total"] == 0
        assert empty_resp.json()["items"] == []

        # 3. Initial cold config: keyless news is ready, LLM is not -> onboarding_required=True
        cfg_init = client.get("/api/v1/news/config")
        assert cfg_init.status_code == 200
        init_json = cfg_init.json()
        assert init_json["has_authoritative_news_ready"] is True
        assert init_json["has_cloud_llm_ready"] is False
        assert init_json["onboarding_required"] is True

        # 4. Save cloud LLM key -> onboarding_required flips to False without leaking key
        put_llm = client.put(
            "/api/v1/llm/config",
            json={
                "provider_type": "cloud",
                "provider_preset": "deepseek",
                "api_key": secret_llm,
                "enabled": True,
            },
        )
        assert put_llm.status_code == 200
        assert secret_llm not in put_llm.text

        cfg_ready = client.get("/api/v1/news/config")
        assert cfg_ready.status_code == 200
        ready_json = cfg_ready.json()
        assert ready_json["has_authoritative_news_ready"] is True
        assert ready_json["has_cloud_llm_ready"] is True
        assert ready_json["onboarding_required"] is False
        assert secret_llm not in cfg_ready.text
        assert ready_json["llm_gateway"]["masked_key"] == "sk-****9a2e"

        # 5. Disable all keyless/enabled news providers -> onboarding_required becomes True again
        disable_resp = client.put(
            "/api/v1/news/config",
            json={
                "providers": [
                    {"provider_id": p["provider_id"], "enabled": False}
                    for p in init_json["providers"]
                    if not p["requires_api_key"]
                ]
            },
        )
        assert disable_resp.status_code == 200
        assert disable_resp.json()["has_authoritative_news_ready"] is False
        assert disable_resp.json()["onboarding_required"] is True

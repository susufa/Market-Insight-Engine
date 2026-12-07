"""
tests/unit/test_news_storage_and_api_071.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Integration tests for SQLite Schema V8 (`news_items` + `news_analyses`), URL SHA-256
deduplication & symbol merging, 90-day retention pruning with cascade delete,
and `/api/v1/news/*` REST endpoints (`0.7.1`).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import storage.sqlite_meta as sqlite_meta_mod
from api.app import create_app
from config import get_settings
from news.entities import NewsArticle
from news.providers import BaseNewsProvider


def _isolate_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_NEWS_RETENTION_DAYS", "90")
    get_settings.cache_clear()
    market_api._storage_engine = None
    return root


@pytest.mark.asyncio
async def test_sqlite_v7_to_v8_migration_dedup_query_and_cascade_prune(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "news_v7_to_v8.db"
    async with aiosqlite.connect(db_path) as conn:
        for ver, fn in sqlite_meta_mod.MIGRATIONS:
            if ver <= 7:
                await fn(conn)
        await conn.execute(
            """
            INSERT INTO securities
            (symbol, name, market, asset_type, listing_status, currency, updated_at)
            VALUES (
                '600519.SH', '贵州茅台', 'CN_A', 'stock', 'listed',
                'CNY', '2026-12-01T00:00:00Z'
            );
            """
        )
        await conn.execute("PRAGMA user_version = 7;")
        await conn.commit()

    mgr = sqlite_meta_mod.SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() >= 8
        sec = await mgr.get_security("600519.SH")
        assert sec is not None and sec.name == "贵州茅台"

        now = datetime.now(UTC)
        fresh = NewsArticle(
            title="NVIDIA expands enterprise AI cluster",
            summary="New rack-scale inference rollout.",
            published_at=now - timedelta(days=2),
            source_name="Reuters",
            source_tier="tier1_wire",
            category="ai",
            related_symbols=["NVDA.US"],
            raw_url="https://www.reuters.com/tech/nvda-rack?utm_source=feed",
            provider_id="finnhub",
            language="en",
        )
        dup_fresh = NewsArticle(
            title="NVIDIA expands enterprise AI cluster",
            summary="New rack-scale inference rollout.",
            published_at=now - timedelta(days=2),
            source_name="Reuters",
            source_tier="tier1_wire",
            category="ai",
            related_symbols=["MSFT.US"],
            raw_url="https://www.reuters.com/tech/nvda-rack",
            provider_id="alphavantage",
            language="en",
        )
        expired = NewsArticle(
            title="Legacy macro bulletin over 120 days old",
            summary="Historical central bank note.",
            published_at=now - timedelta(days=120),
            source_name="Federal Reserve",
            source_tier="tier1_official",
            category="geopolitics",
            related_symbols=["SPX.US"],
            raw_url="https://www.federalreserve.gov/legacy-bulletin-120d",
            provider_id="authoritative_feeds",
            language="en",
        )

        ins1, dedup1 = await mgr.upsert_news_items([fresh, dup_fresh, expired])
        assert ins1 == 2
        assert dedup1 == 1

        # Re-upsert fresh item alone -> 0 inserted, 1 deduplicated
        ins2, dedup2 = await mgr.upsert_news_items([fresh])
        assert ins2 == 0
        assert dedup2 == 1

        rows, total = await mgr.query_news_items(symbol="MSFT.US", category="ai", q="enterprise")
        assert total == 1
        assert set(rows[0]["related_symbols"]) == {"NVDA.US", "MSFT.US"}

        # Attach analysis to expired record and verify cascade delete on prune(90)
        await mgr.upsert_news_analysis(
            {
                "analysis_id": "anl_expired_1",
                "news_id": expired.news_id,
                "model_provider": "openai",
                "model_name": "gpt-4.1-mini",
                "authenticity_score": 0.96,
                "importance_level": "medium",
                "sentiment_polarity": "neutral",
            }
        )
        assert len(await mgr.get_news_analyses_for_item(expired.news_id)) == 1

        pruned = await mgr.prune_expired_news(retention_days=90)
        assert pruned == 1
        assert await mgr.get_news_analyses_for_item(expired.news_id) == []

        stats = await mgr.get_news_stats()
        assert stats["total_count"] == 1
        assert stats["by_category"]["ai"] == 1
        assert stats["analyses_count"] == 0
    finally:
        await mgr.close()


class _StubNewsAdapter(BaseNewsProvider):
    def __init__(self, pid: str, articles: list[NewsArticle]) -> None:
        super().__init__()
        self._pid = pid
        self._articles = articles

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def display_name(self) -> str:
        return f"Stub {self._pid}"

    @property
    def requires_api_key(self) -> bool:
        return self._pid == "finnhub"

    @property
    def supported_categories(self) -> tuple[Any, ...]:
        return ("finance", "ai", "geopolitics")

    async def fetch_news(
        self,
        *,
        symbols: list[str] | None = None,
        categories: list[str] | None = None,
        since: datetime | None = None,
        limit: int = 50,
        api_key: str | None = None,
        proxy_url: str | None = None,
        linker: Any = None,
    ) -> list[NewsArticle]:
        _ = symbols, categories, since, limit, api_key, proxy_url, linker
        return list(self._articles)


def test_news_rest_api_end_to_end_and_secret_safety(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app_root = _isolate_app(monkeypatch, tmp_path)
    secret_key = "fh_super_secret_key_8c2b"
    now = datetime.now(UTC)

    stub_articles_cn = [
        NewsArticle(
            title="贵州茅台季度营收稳健增长",
            summary="600519.SH 核心产品动销平稳。",
            published_at=now - timedelta(hours=1),
            source_name="财联社",
            source_tier="tier1_wire",
            category="finance",
            related_symbols=["600519.SH"],
            raw_url="https://www.cls.cn/detail/20261206",
            provider_id="cn_finance_wire",
            language="zh",
        )
    ]
    stub_articles_fh = [
        NewsArticle(
            title="Anthropic expands strategic cloud capacity with NVIDIA",
            summary="AI infrastructure demand accelerates.",
            published_at=now - timedelta(hours=2),
            source_name="CNBC",
            source_tier="tier1_wire",
            category="ai",
            related_symbols=["ANT.US", "NVDA.US"],
            raw_url="https://www.cnbc.com/2026/12/06/anthropic-nvidia.html",
            provider_id="finnhub",
            language="en",
        )
    ]

    from news import service as news_service_mod

    monkeypatch.setattr(
        news_service_mod,
        "create_default_news_providers",
        lambda: {
            "cn_finance_wire": _StubNewsAdapter("cn_finance_wire", stub_articles_cn),
            "finnhub": _StubNewsAdapter("finnhub", stub_articles_fh),
        },
    )

    app = create_app()
    with TestClient(app) as client:
        # 1. Generic search engine rejection
        bad_put = client.put("/api/v1/news/providers/google", json={"enabled": True})
        assert bad_put.status_code == 422
        assert "forbidden" in bad_put.json()["detail"].lower()

        bad_put_2 = client.put("/api/v1/news/providers/tavily", json={"enabled": True})
        assert bad_put_2.status_code == 422

        # 2. Save Finnhub key locally and assert strict masking in responses
        put_resp = client.put(
            "/api/v1/news/providers/finnhub",
            json={"enabled": True, "api_key": secret_key},
        )
        assert put_resp.status_code == 200
        put_data = put_resp.json()
        assert put_data["has_api_key"] is True
        assert put_data["masked_key"] == "***8c2b"
        assert secret_key not in json.dumps(put_data)

        vault_file = app_root / "data" / "config" / "news_providers.json"
        assert vault_file.is_file()

        providers_resp = client.get("/api/v1/news/providers")
        assert providers_resp.status_code == 200
        assert secret_key not in providers_resp.text
        pids = {p["provider_id"]: p for p in providers_resp.json()["providers"]}
        assert pids["finnhub"]["masked_key"] == "***8c2b"
        assert pids["cn_finance_wire"]["enabled"] is True

        # 3. Sync twice -> first inserts 2, second deduplicates 2 (0 inserted)
        sync_1 = client.post(
            "/api/v1/news/sync",
            json={"provider_ids": ["cn_finance_wire", "finnhub"]},
        )
        assert sync_1.status_code == 200
        s1 = sync_1.json()
        assert s1["fetched"] == 2
        assert s1["inserted"] == 2
        assert s1["deduplicated"] == 0

        sync_2 = client.post(
            "/api/v1/news/sync",
            json={"provider_ids": ["cn_finance_wire", "finnhub"]},
        )
        assert sync_2.status_code == 200
        s2 = sync_2.json()
        assert s2["fetched"] == 2
        assert s2["inserted"] == 0
        assert s2["deduplicated"] == 2

        # 4. Query items by symbol & category
        q_ai = client.get("/api/v1/news/items", params={"symbol": "NVDA.US", "category": "ai"})
        assert q_ai.status_code == 200
        assert q_ai.json()["total"] == 1
        assert q_ai.json()["items"][0]["provider_id"] == "finnhub"

        q_cn = client.get("/api/v1/news/items", params={"symbol": "600519.SH", "q": "茅台"})
        assert q_cn.status_code == 200
        assert q_cn.json()["total"] == 1

        # 5. Status & prune endpoints
        st = client.get("/api/v1/news/status")
        assert st.status_code == 200
        st_json = st.json()
        assert st_json["total_count"] == 2
        assert st_json["by_category"]["finance"] == 1
        assert st_json["by_category"]["ai"] == 1
        assert st_json["retention_days"] == 90

        prune_resp = client.post("/api/v1/news/prune", json={"retention_days": 90})
        assert prune_resp.status_code == 200
        assert prune_resp.json()["pruned"] == 0
        assert prune_resp.json()["remaining_total"] == 2

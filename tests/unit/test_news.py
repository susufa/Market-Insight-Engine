"""
tests/unit/test_news.py
Consolidated domain test suite merged from:
  - test_news_ai_analyzer_and_cache_074.py
  - test_news_event_study_098.py
  - test_news_governance_and_providers_071.py
  - test_news_multi_symbol_and_onboarding_073.py
  - test_news_semantic_search_098.py
  - test_news_storage_and_api_071.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import socket
import statistics
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import storage.sqlite_meta as sqlite_meta_mod
from acquisition.scheduler import AcquisitionScheduler
from api.app import create_app
from config import get_settings
from core.entities import AdjustType, DataOrigin, Market, MarketBar, Security, Timeframe
from core.exceptions import InvalidRequestError
from core.log_stream import clear_registered_secrets, sanitize_log_text
from llm.entities import LLMJsonResponse
from news.analyzer import PriceReactionExtractor
from news.entities import NewsArticle, canonicalize_news_url, compute_url_hash
from news.governance import (
    AuthoritativeFeedSpec,
    SymbolMentionLinker,
    assert_authoritative_provider,
    is_blocked_search_engine,
)
from news.providers import (
    AlphaVantageNewsProvider,
    AuthoritativeFeedProvider,
    BaseNewsProvider,
    ChineseFinanceWireProvider,
    FinnhubNewsProvider,
    MarketauxNewsProvider,
    redact_url_secrets,
)
from news.secret_store import (
    list_news_provider_views,
    mask_secret,
    resolve_provider_api_key,
    update_news_provider_config,
)
from news.semantic_search import get_news_semantic_index_manager
from storage.sqlite_meta import (
    LATEST_SCHEMA_VERSION,
    SQLiteMetadataManager,
    _migrate_v1,
    _migrate_v2,
    _migrate_v3,
    _migrate_v4,
    _migrate_v5,
    _migrate_v6,
    _migrate_v7,
    _migrate_v8,
    _migrate_v9,
    _migrate_v10,
    _migrate_v11,
    _migrate_v12,
    _migrate_v13,
)

# ==========================================================================
# Merged from test_news_ai_analyzer_and_cache_074.py
# ==========================================================================

def _news_ai_analyzer_and_cache_074__isolate_env(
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


async def _seed_market_and_news() -> tuple[str, str]:
    """
    Seed:
    - Daily OHLCV bars for `600519.SH` (CN market) across 2026-03-04..2026-03-11
      so 2026-03-09 (T-1), 2026-03-10 (T0), 2026-03-11 (T+1) have exact measurable returns.
    - NO bars for `NVDA.US` so `PriceReactionExtractor` reports `data_available=False`.
    - Two news articles:
      1) `art_cn`: `600519.SH`, published 2026-03-10 02:30 UTC (10:30 Asia/Shanghai market hours).
      2) `art_us`: `NVDA.US`, published 2026-03-10 15:00 UTC (no local bars -> pending_market).
    """
    engine = await market_api.get_storage()
    try:
        await engine.sqlite.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="贵州茅台",
                    market="CN_A",
                    region="CN",
                    exchange="SSE",
                    currency="CNY",
                    asset_type="stock",
                ),
                Security(
                    symbol="NVDA.US",
                    name="NVIDIA",
                    market="US",
                    region="US",
                    exchange="NASDAQ",
                    currency="USD",
                    asset_type="stock",
                ),
            ]
        )

        # Closes: Mar 06 = 100.0, Mar 09 (T-1) = 102.0 (+2.00%),
        # Mar 10 (T0) = 107.1 (+5.00%), Mar 11 (T+1) = 109.242 (+2.00%)
        daily_spec = [
            ("2026-03-04", 98.0, 99.0, 1000.0),
            ("2026-03-05", 99.0, 100.0, 1000.0),
            ("2026-03-06", 100.0, 100.0, 1000.0),
            ("2026-03-09", 100.5, 102.0, 1200.0),
            ("2026-03-10", 103.0, 107.1, 3000.0),
            ("2026-03-11", 107.2, 109.242, 1800.0),
        ]
        bars = [
            MarketBar(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=datetime.fromisoformat(f"{d}T07:00:00+00:00"),
                open=op,
                high=cl * 1.01,
                low=op * 0.99,
                close=cl,
                volume=vol,
                amount=cl * vol,
                source_id="test_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
                source_interface="unit_test",
                checksum="",
                fetched_at=datetime.now(UTC),
            )
            for d, op, cl, vol in daily_spec
        ]
        await engine.write_bars(bars, overwrite_existing=True)

        now = datetime.now(UTC)
        # Keep art_cn & art_us within recent 24h window when testing `/brief`, OR test exact
        # bar dates cleanly by picking `now` vs fixed date: `art_cn` uses fixed historical bars,
        # plus add a recent bar or test `/events` on `2026-03-10` AND `/brief` with recent article.
        art_cn = NewsArticle(
            title="贵州茅台宣布回购并提升现金分红比例",
            summary="600519.SH 董事会上调年度分红比例并启动专项回购计划。",
            published_at=datetime(2026, 3, 10, 2, 30, tzinfo=UTC),  # 10:30 Asia/Shanghai
            source_name="上交所公告",
            source_tier="tier1_official",
            category="finance",
            related_symbols=["600519.SH"],
            raw_url="https://www.sse.com.cn/disclosure/600519-074",
            provider_id="cn_finance_wire",
            language="zh",
        )
        art_us = NewsArticle(
            title="NVIDIA 发布下一代数据中心互联芯片",
            summary="NVDA.US 推出全新 NVLink 拓扑方案。",
            published_at=now - timedelta(hours=2),
            source_name="Reuters",
            source_tier="tier1_wire",
            category="ai",
            related_symbols=["NVDA.US"],
            raw_url="https://www.reuters.com/tech/nvda-074-test",
            provider_id="authoritative_feeds",
            language="en",
        )
        await engine.sqlite.upsert_news_items([art_cn, art_us])
        return art_cn.news_id, art_us.news_id
    finally:
        await engine.close()
        market_api._storage_engine = None


def test_price_reaction_extractor_local_and_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _news_ai_analyzer_and_cache_074__isolate_env(monkeypatch, tmp_path)
    asyncio.run(_seed_market_and_news())

    async def _run() -> None:
        engine = await market_api.get_storage()
        try:
            extractor = PriceReactionExtractor()
            snaps = await extractor.extract(
                ["600519.SH", "NVDA.US"],
                datetime(2026, 3, 10, 2, 30, tzinfo=UTC),
                engine,
            )
            assert len(snaps) == 2
            cn_snap = snaps[0]
            us_snap = snaps[1]

            assert cn_snap.symbol == "600519.SH"
            assert cn_snap.data_available is True
            assert cn_snap.event_trade_date == "2026-03-10"
            assert cn_snap.after_hours is False
            assert cn_snap.t_minus_1 is not None
            assert cn_snap.t_minus_1.trade_date == "2026-03-09"
            assert cn_snap.t_minus_1.pct_change == pytest.approx(2.0, abs=0.05)

            assert cn_snap.t_0 is not None
            assert cn_snap.t_0.trade_date == "2026-03-10"
            assert cn_snap.t_0.pct_change == pytest.approx(5.0, abs=0.05)
            # mean([1000, 1000, 1000, 1200, 3000]) = 1440 -> 3000 / 1440 = 2.08
            assert cn_snap.t_0.volume_ratio == pytest.approx(2.08, abs=0.05)

            assert cn_snap.t_plus_1 is not None
            assert cn_snap.t_plus_1.trade_date == "2026-03-11"
            assert cn_snap.t_plus_1.pct_change == pytest.approx(2.0, abs=0.05)

            # NVDA.US has zero local bars -> explicit data_available=False (no invented numbers)
            assert us_snap.symbol == "NVDA.US"
            assert us_snap.data_available is False
            assert us_snap.t_0 is None

            # After-hours news (2026-03-10 18:00 CST) aligns T0 to next bar (2026-03-11)
            ah_snaps = await extractor.extract(
                ["600519.SH"],
                datetime(2026, 3, 10, 10, 0, tzinfo=UTC),  # 18:00 CST > 15:00 close
                engine,
            )
            assert ah_snaps[0].after_hours is True
            assert ah_snaps[0].t_0 is not None
            assert ah_snaps[0].t_0.trade_date == "2026-03-11"
            assert ah_snaps[0].t_minus_1 is not None
            assert ah_snaps[0].t_minus_1.trade_date == "2026-03-10"
        finally:
            await engine.close()
            market_api._storage_engine = None

    asyncio.run(_run())


def test_analyzer_cache_anti_duplicate_brief_and_events(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _news_ai_analyzer_and_cache_074__isolate_env(monkeypatch, tmp_path)
    art_cn_id, art_us_id = asyncio.run(_seed_market_and_news())

    app = create_app()
    with TestClient(app) as client:
        # 1. Missing cloud LLM key -> POST /analyze returns HTTP 422 cleanly
        missing_resp = client.post(f"/api/v1/news/{art_cn_id}/analyze", json={"force": False})
        assert missing_resp.status_code == 422

        # Configure fake cloud LLM key in isolated vault
        cfg_resp = client.put(
            "/api/v1/llm/config",
            json={
                "provider_type": "cloud",
                "provider_preset": "deepseek",
                "enabled": True,
                "api_key": "sk-test-074-secret-9911",
            },
        )
        assert cfg_resp.status_code == 200

        # Mock CloudOpenAICompatibleClient.complete_json to count exact invocations
        from llm.cloud_client import CloudOpenAICompatibleClient

        call_state: dict[str, Any] = {"analyze_calls": 0, "brief_calls": 0, "attempt": 0}

        async def _mock_complete_json(
            self: CloudOpenAICompatibleClient,
            system_prompt: str,
            user_prompt: str,
            schema: Any = None,
        ) -> LLMJsonResponse:
            if "daily brief" in system_prompt.lower():
                call_state["brief_calls"] += 1
                return LLMJsonResponse(
                    data={
                        "headline_summary": "今日关注标的聚焦算力芯片发布。",
                        "overall_sentiment": "bullish",
                        "key_events": [
                            {
                                "title": "NVIDIA 发布下一代数据中心互联芯片",
                                "importance_level": "P1",
                                "sentiment": "bullish",
                                "related_symbols": ["NVDA.US"],
                                "takeaway": "巩固数据中心互联壁垒。",
                            }
                        ],
                        "movers_to_watch": [{"symbol": "NVDA.US", "reason": "新一代平台发布"}],
                        "risk_warnings": ["关注下游云厂商资本开支节奏"],
                    },
                    raw_text="{}",
                    model_name="deepseek-chat",
                    provider_preset="deepseek",
                    latency_ms=42.0,
                    prompt_tokens_est=120,
                    completion_tokens_est=80,
                    total_tokens_reported=200,
                )

            call_state["attempt"] += 1
            # Simulate transient validation failure on very first attempt to exercise retry!
            if call_state["attempt"] == 1:
                raise ValueError("Transient invalid JSON format from upstream")

            call_state["analyze_calls"] += 1
            if "600519.SH" in user_prompt:
                payload = {
                    "credibility_score": 94,
                    "credibility_grade": "high",
                    "credibility_rationale": "上交所官方披露公告，真实可信。",
                    "importance_level": "P0",
                    "event_type": "分红回购",
                    "sentiment": "bullish",
                    "core_logic": "高比例分红与回购增强股东回报预期。",
                    "risk_warnings": ["关注宏观消费复苏节奏"],
                    "affected_symbols": ["600519.SH"],
                    "affected_sectors": ["白酒消费"],
                    "reaction_regime": "capital_resonance",
                    "reaction_summary": "T0 放量上涨 +5.00%（量比 2.08x），资金强烈共振。",
                }
            else:
                # Even if model tried to claim non-pending, backend enforces pending_market
                payload = {
                    "credibility_score": 88,
                    "credibility_grade": "high",
                    "credibility_rationale": "路透一线通讯社直连。",
                    "importance_level": "P1",
                    "event_type": "技术突破",
                    "sentiment": "bullish",
                    "core_logic": "互联带宽提升带动数据中心需求。",
                    "risk_warnings": ["尚需验证量产节奏"],
                    "affected_symbols": ["NVDA"],
                    "affected_sectors": ["AI芯片"],
                    "reaction_regime": "capital_resonance",
                    "reaction_summary": "预期利好。",
                }
            return LLMJsonResponse(
                data=payload,
                raw_text="{}",
                model_name="deepseek-chat",
                provider_preset="deepseek",
                latency_ms=55.0,
                prompt_tokens_est=150,
                completion_tokens_est=100,
                total_tokens_reported=250,
            )

        monkeypatch.setattr(CloudOpenAICompatibleClient, "complete_json", _mock_complete_json)

        # 2. Passive GET before analysis -> has_analysis=False, 0 LLM calls
        pre_get = client.get(f"/api/v1/news/{art_cn_id}/analysis")
        assert pre_get.status_code == 200
        assert pre_get.json()["has_analysis"] is False
        assert call_state["analyze_calls"] == 0

        # 3. First POST /analyze retries malformed 1st attempt and succeeds -> cached=False
        first = client.post(f"/api/v1/news/{art_cn_id}/analyze", json={"force": False})
        assert first.status_code == 200
        f_json = first.json()
        assert f_json["cached"] is False
        assert f_json["tokens_used"] == 250
        assert f_json["importance_level"] == "P0"
        assert f_json["credibility_score"] == 94.0
        assert f_json["reaction_regime"] == "capital_resonance"
        assert f_json["symbol_snapshots"][0]["t_0"]["pct_change"] == pytest.approx(5.0, abs=0.05)
        assert call_state["analyze_calls"] == 1

        # 4. Second POST /analyze (force=False) MUST hit SQLite cache -> ZERO extra LLM calls!
        second = client.post(f"/api/v1/news/{art_cn_id}/analyze", json={"force": False})
        assert second.status_code == 200
        s_json = second.json()
        assert s_json["cached"] is True
        assert s_json["tokens_used"] == 0
        assert s_json["importance_level"] == "P0"
        assert call_state["analyze_calls"] == 1  # Still 1!

        # 5. Read-only GET /analysis returns cached without incrementing LLM call count
        post_get = client.get(f"/api/v1/news/{art_cn_id}/analysis")
        assert post_get.status_code == 200
        assert post_get.json()["has_analysis"] is True
        assert post_get.json()["analysis"]["cached"] is True
        assert call_state["analyze_calls"] == 1

        # 6. Explicit force=True triggers fresh LLM invocation
        forced = client.post(f"/api/v1/news/{art_cn_id}/analyze", json={"force": True})
        assert forced.status_code == 200
        assert forced.json()["cached"] is False
        assert forced.json()["tokens_used"] == 250
        assert call_state["analyze_calls"] == 2

        # 7. Uncached NVDA with NO local OHLCV -> forced pending_market + NVDA.US aligned
        us_ana = client.post(f"/api/v1/news/{art_us_id}/analyze", json={"force": False})
        assert us_ana.status_code == 200
        u_json = us_ana.json()
        assert u_json["reaction_regime"] == "pending_market"
        assert "尚无本地行情/待验证" in u_json["reaction_summary"]
        assert "NVDA.US" in u_json["affected_symbols"]

        # 8. List items LEFT JOIN automatically surfaces P0/P1 & sentiment badges
        items_resp = client.get("/api/v1/news/items", params={"limit": 10})
        assert items_resp.status_code == 200
        by_id = {it["news_id"]: it for it in items_resp.json()["items"]}
        assert by_id[art_cn_id]["has_analysis"] is True
        assert by_id[art_cn_id]["importance_level"] == "P0"
        assert by_id[art_cn_id]["sentiment_polarity"] == "bullish"
        assert by_id[art_us_id]["importance_level"] == "P1"

        # 9. K-line major events endpoint aggregates `600519.SH` event onto `2026-03-10`
        ev_resp = client.get(
            "/api/v1/news/events",
            params={"symbol": "600519.SH", "min_importance": "P1"},
        )
        assert ev_resp.status_code == 200
        ev_json = ev_resp.json()
        assert ev_json["total_events"] == 1
        assert ev_json["days"][0]["trade_date"] == "2026-03-10"
        assert ev_json["days"][0]["highest_importance"] == "P0"
        assert ev_json["days"][0]["events"][0]["news_id"] == art_cn_id

        # 10. Daily Brief endpoint generates once & second call hits cache (tokens_used=0)
        brief1 = client.post("/api/v1/news/brief", json={"symbols": ["NVDA.US"], "hours": 24})
        assert brief1.status_code == 200
        assert brief1.json()["cached"] is False
        assert brief1.json()["tokens_used"] == 200
        assert call_state["brief_calls"] == 1

        brief2 = client.post("/api/v1/news/brief", json={"symbols": ["NVDA.US"], "hours": 24})
        assert brief2.status_code == 200
        assert brief2.json()["cached"] is True
        assert brief2.json()["tokens_used"] == 0
        assert call_state["brief_calls"] == 1


# ==========================================================================
# Merged from test_news_event_study_098.py
# ==========================================================================

def _news_event_study_098__isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


def _make_bars_from_dates(
    symbol: str,
    series: list[tuple[str, float, float]],
    *,
    adj_type: AdjustType = AdjustType.QFQ,
) -> list[MarketBar]:
    """Build MarketBar list from `(YYYY-MM-DD, close, volume)` tuples (15:00+08:00 -> 07:00 UTC)."""
    bars: list[MarketBar] = []
    for ds, close_px, vol in series:
        dt = datetime.fromisoformat(f"{ds}T07:00:00+00:00")
        halted = vol == 0.0
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=adj_type,
                ts=dt,
                open=close_px if halted else close_px * 0.995,
                high=close_px if halted else close_px * 1.01,
                low=close_px if halted else close_px * 0.99,
                close=close_px,
                volume=vol,
                amount=vol * close_px,
                source_id="test_098",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


@pytest.mark.asyncio
async def test_event_study_car_weekend_after_hours_suspension_and_drilldown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _news_event_study_098__isolate_env(monkeypatch, tmp_path)
    storage = await market_api.get_storage()
    try:
        await storage.sqlite.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    market=Market.CN_A,
                    region="CN",
                    exchange="SSE",
                    asset_type="stock",
                    name="Kweichow Moutai",
                    industry="白酒饮料",
                    currency="CNY",
                ),
                Security(
                    symbol="600000.SH",
                    market=Market.CN_A,
                    region="CN",
                    exchange="SSE",
                    asset_type="stock",
                    name="SPDB",
                    industry="银行",
                    currency="CNY",
                ),
                Security(
                    symbol="000300.SH",
                    market=Market.CN_A,
                    region="CN",
                    exchange="SSE",
                    asset_type="index",
                    name="CSI 300",
                    industry="Index",
                    currency="CNY",
                ),
            ]
        )

        # Trading calendar (11 weekdays spanning 2026-01-05 .. 2026-01-19):
        # 0: 01-05, 1: 01-06, 2: 01-07, 3: 01-08 (T-2), 4: 01-09 (Fri, T-1)
        # Sat 01-10 news -> shifts T0 to Mon 01-12 (index 5)!
        # 5: 01-12 (T0), 6: 01-13 (T+1), 7: 01-14 (T+2), 8: 01-15 (T+3), 10: 01-19 (T+5)
        dates = [
            "2026-01-05",
            "2026-01-06",
            "2026-01-07",
            "2026-01-08",
            "2026-01-09",
            "2026-01-12",
            "2026-01-13",
            "2026-01-14",
            "2026-01-15",
            "2026-01-16",
            "2026-01-19",
        ]
        # 600519 closes: T-2=100, T-1=100 -> T0=105 (+5%), T+1=110 (+10%), T+5=120 (+20%)
        moutai_closes = [
            98.0, 99.0, 100.0, 100.0, 100.0, 105.0, 110.0, 111.0, 112.0, 115.0, 120.0,
        ]
        # 000300 closes: T-2=1000, T-1=1000 -> T0=1010 (+1%), T+1=1020 (+2%), T+5=1050 (+5%)
        bench_closes = [
            990.0, 995.0, 1000.0, 1000.0, 1000.0, 1010.0, 1020.0, 1020.0, 1020.0, 1030.0, 1050.0,
        ]
        # 600000 has volume == 0 on 2026-01-12 (suspended on T0!)
        spdb_series = [
            (d, 10.0, 0.0 if d == "2026-01-12" else 500_000.0)
            for d in dates
        ]

        await storage.write_bars(
            _make_bars_from_dates(
                "600519.SH",
                [(d, c, 500_000.0) for d, c in zip(dates, moutai_closes, strict=True)],
                adj_type=AdjustType.QFQ,
            ),
            overwrite_existing=True,
        )
        await storage.write_bars(
            _make_bars_from_dates(
                "600000.SH",
                spdb_series,
                adj_type=AdjustType.QFQ,
            ),
            overwrite_existing=True,
        )
        await storage.write_bars(
            _make_bars_from_dates(
                "000300.SH",
                [(d, c, 5_000_000.0) for d, c in zip(dates, bench_closes, strict=True)],
                adj_type=AdjustType.NONE,
            ),
            overwrite_existing=True,
        )

        # Event 1: Weekend Saturday 2026-01-10 -> shifts T0 to Mon 2026-01-12
        # Event 2: Friday after-hours 16:30 CST -> shifts T0 to Mon 2026-01-12
        # Event 3: 600000.SH suspended on Mon 2026-01-12 -> excluded!
        await storage.sqlite.upsert_news_items(
            [
                NewsArticle(
                    news_id="nws_ev_sat",
                    url_hash="1" * 64,
                    title="贵州茅台一季报业绩预增公告",
                    summary="核心产品动销超预期。",
                    published_at=datetime(2026, 1, 10, 2, 0, tzinfo=UTC),
                    source_name="SSE",
                    source_tier="tier1_official",
                    category="finance",
                    related_symbols=["600519.SH"],
                    raw_url="https://example.org/ev1",
                    provider_id="cls_wire",
                    language="zh-CN",
                ),
                NewsArticle(
                    news_id="nws_ev_after",
                    url_hash="2" * 64,
                    title="贵州茅台披露年度业绩快报超预期",
                    summary="净利润稳步增长。",
                    published_at=datetime(2026, 1, 9, 8, 30, tzinfo=UTC),  # 16:30 CST after close
                    source_name="CLS",
                    source_tier="tier1_wire",
                    category="finance",
                    related_symbols=["600519.SH"],
                    raw_url="https://example.org/ev2",
                    provider_id="cls_wire",
                    language="zh-CN",
                ),
                NewsArticle(
                    news_id="nws_ev_susp",
                    url_hash="3" * 64,
                    title="浦发银行重大重组停牌核查公告",
                    summary="停牌期间暂停交易。",
                    published_at=datetime(2026, 1, 11, 4, 0, tzinfo=UTC),
                    source_name="SSE",
                    source_tier="tier1_official",
                    category="finance",
                    related_symbols=["600000.SH"],
                    raw_url="https://example.org/ev3",
                    provider_id="cls_wire",
                    language="zh-CN",
                ),
            ]
        )
    finally:
        await storage.close()
        market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        res = client.get(
            "/api/v1/news/event-study",
            params={"matrix_mode": "sector_mcap", "matrix_window": "t_plus_1"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["total_candidate_events"] == 3
        assert body["valid_sample_count"] == 2
        assert body["excluded_suspended_count"] == 1

        by_win = {w["window"]: w for w in body["overview_windows"]}
        # Analytical CAR: T-1=0, T0=(5-1)=4%, T+1=(10-2)=8%, T+3=(12-2)=10%, T+5=(20-5)=15%
        assert math.isclose(by_win["t_minus_1"]["mean_car_pct"], 0.0, abs_tol=1e-4)
        assert math.isclose(by_win["t_0"]["mean_car_pct"], 4.0, abs_tol=1e-4)
        assert math.isclose(by_win["t_plus_1"]["mean_car_pct"], 8.0, abs_tol=1e-4)
        assert math.isclose(by_win["t_plus_3"]["mean_car_pct"], 10.0, abs_tol=1e-4)
        assert math.isclose(by_win["t_plus_5"]["mean_car_pct"], 15.0, abs_tol=1e-4)
        assert by_win["t_plus_1"]["win_rate_pct"] == 100.0

        # Group dimensions & heatmap populated cleanly
        assert any(g["group_key"] == "earnings" for g in body["by_event_type"])
        assert any(g["group_key"] == "白酒饮料" for g in body["by_sector"])
        assert "白酒饮料" in body["heatmap_rows"]
        assert "large_cap" in body["heatmap_cols"]
        assert len(body["heatmap_cells"]) >= 1

        # Drilldown samples with T-3..T+5 K-line reaction bars
        samp = client.get(
            "/api/v1/news/event-study/samples",
            params={"sector": "白酒饮料", "mcap_bucket": "large_cap", "window": "t_plus_1"},
        )
        assert samp.status_code == 200
        sbody = samp.json()
        assert sbody["total"] == 2
        first = sbody["samples"][0]
        assert first["t0_date"] == "2026-01-12"
        assert len(first["ohlcv_window"]) == 9  # T-3..T+5 = 9 trading days
        t0_bars = [b for b in first["ohlcv_window"] if b["is_t0"]]
        assert len(t0_bars) == 1
        assert t0_bars[0]["trade_date"] == "2026-01-12"
        assert t0_bars[0]["rel_day"] == 0


# ==========================================================================
# Merged from test_news_governance_and_providers_071.py
# ==========================================================================

def _news_governance_and_providers_071__isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()


class _FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_data: Any = None,
        text_data: str = "",
        url: str = "https://example.com/news",
    ) -> None:
        self.status_code = status_code
        self._json = json_data
        self.text = text_data
        self.request = httpx.Request("GET", url)

    def json(self) -> Any:
        return self._json

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code} for url '{self.request.url}'",
                request=self.request,
                response=httpx.Response(self.status_code, request=self.request),
            )


def test_anti_search_engine_blocker_and_authoritative_allowlist() -> None:
    blocked_cases = [
        "google",
        "google_news",
        "bing",
        "baidu",
        "duckduckgo",
        "serpapi",
        "serper",
        "tavily",
        "exa",
        "https://news.google.com/rss",
        "https://www.bing.com/news/search?q=NVDA",
        "https://www.baidu.com/s?wd=茅台",
        "https://api.tavily.com/search",
        "https://serpapi.com/search.json",
    ]
    for item in blocked_cases:
        assert is_blocked_search_engine(item), f"Expected blocked: {item}"
        with pytest.raises(InvalidRequestError):
            assert_authoritative_provider(
                "finnhub" if "://" in item else item,
                url=item if "://" in item else None,
            )

    allowed_pids = (
        "finnhub",
        "alphavantage",
        "marketaux",
        "cn_finance_wire",
        "authoritative_feeds",
    )
    for allowed in allowed_pids:
        assert assert_authoritative_provider(allowed) == allowed


def test_url_canonicalization_and_symbol_mention_linker() -> None:
    u1 = "HTTPS://Example.COM:443/article/123/?utm_source=x&id=42&fbclid=abc#section"
    u2 = "https://example.com/article/123?id=42"
    assert canonicalize_news_url(u1) == canonicalize_news_url(u2)
    assert compute_url_hash(u1) == compute_url_hash(u2)

    linker = SymbolMentionLinker(include_builtin_seed=True)
    syms = linker.extract_symbols(
        "英伟达携手Anthropic发布新算力方案，腾讯与贵州茅台公告披露合作进展",
        "NVIDIA GPU clusters expand while NVDA partners closely with 茅台生态.",
    )
    assert "NVDA.US" in syms
    assert "ANT.US" in syms
    assert "00700.HK" in syms
    assert "600519.SH" in syms


@pytest.mark.asyncio
async def test_finnhub_alphavantage_marketaux_providers_and_proxy_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []

    class _MockAsyncClient:
        def __init__(self, *, proxy: str | None = None, **kwargs: Any) -> None:
            self._proxy = proxy
            _ = kwargs

        async def __aenter__(self) -> _MockAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(
            self,
            url: str,
            *,
            params: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
        ) -> _FakeResponse:
            captured.append(
                {"url": url, "proxy": self._proxy, "params": params, "headers": headers}
            )
            if "finnhub.io" in url:
                return _FakeResponse(
                    json_data=[
                        {
                            "headline": "NVIDIA unveils Blackwell Ultra inference stack",
                            "summary": "Reuters reports Anthropic adopts new cluster.",
                            "source": "Reuters",
                            "url": "https://www.reuters.com/technology/nvda-blackwell?utm_medium=rss",
                            "datetime": 1765000000,
                            "related": "NVDA",
                        }
                    ]
                )
            if "alphavantage.co" in url:
                return _FakeResponse(
                    json_data={
                        "feed": [
                            {
                                "title": "Federal Reserve signals steady policy rate path",
                                "summary": "FOMC minutes highlight macro stability.",
                                "source": "Bloomberg",
                                "url": "https://www.bloomberg.com/news/fed-policy-2026",
                                "time_published": "20261206T053000",
                                "topics": [{"topic": "economy_macro"}],
                                "ticker_sentiment": [{"ticker": "SPY"}],
                            }
                        ]
                    }
                )
            return _FakeResponse(
                json_data={
                    "data": [
                        {
                            "title": "Apple expands hardware silicon R&D",
                            "description": "AAPL boosts chip pipeline in 2026.",
                            "source": "CNBC",
                            "url": "https://www.cnbc.com/2026/12/06/apple-silicon.html",
                            "published_at": "2026-12-06T04:15:00Z",
                            "language": "en",
                            "entities": [{"symbol": "AAPL"}],
                        }
                    ]
                }
            )

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)
    proxy = "http://127.0.0.1:7890"

    fh = FinnhubNewsProvider()
    fh_items = await fh.fetch_news(api_key="fh_secret_12345678", proxy_url=proxy)
    assert len(fh_items) == 1
    assert fh_items[0].category == "ai"
    assert fh_items[0].source_tier == "tier1_wire"
    assert "NVDA.US" in fh_items[0].related_symbols
    assert "ANT.US" in fh_items[0].related_symbols
    assert fh_items[0].published_at.tzinfo == UTC

    av = AlphaVantageNewsProvider()
    av_items = await av.fetch_news(api_key="av_secret_98765432", proxy_url=proxy)
    assert len(av_items) == 1
    assert av_items[0].category == "geopolitics"
    assert av_items[0].source_tier == "tier1_wire"
    assert av_items[0].published_at == datetime(2026, 12, 6, 5, 30, tzinfo=UTC)

    mx = MarketauxNewsProvider()
    mx_items = await mx.fetch_news(api_key="mx_secret_abcdef01", proxy_url=proxy)
    assert len(mx_items) == 1
    assert mx_items[0].category == "finance"
    assert "AAPL.US" in mx_items[0].related_symbols

    assert all(call["proxy"] == proxy for call in captured)


@pytest.mark.asyncio
async def test_cn_wire_partial_isolation_and_authoritative_feeds_xxe_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _MockWireClient:
        def __init__(self, **kwargs: Any) -> None:
            _ = kwargs

        async def __aenter__(self) -> _MockWireClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, **kwargs: Any) -> _FakeResponse:
            _ = kwargs
            if "cls.cn" in url:
                return _FakeResponse(
                    json_data={
                        "data": {
                            "roll_data": [
                                {
                                    "id": 9981,
                                    "title": "贵州茅台发布年度分红预案",
                                    "brief": "【贵州茅台：拟派发现金红利】600519公告披露稳健增长。",
                                    "ctime": 1765000800,
                                    "shareurl": "https://www.cls.cn/detail/9981",
                                    "stock_list": [{"StockID": "SH600519"}],
                                }
                            ]
                        }
                    }
                )
            if "sina.com.cn" in url:
                raise httpx.ConnectTimeout("simulated sina timeout")
            if "openai.com" in url:
                return _FakeResponse(
                    text_data="""<?xml version="1.0" encoding="UTF-8"?>
                    <rss version="2.0"><channel><item>
                      <title>OpenAI introduces next-generation reasoning API</title>
                      <link>https://openai.com/index/next-gen-api</link>
                      <description>LLM reasoning for enterprise developers.</description>
                      <pubDate>Sun, 06 Dec 2026 06:00:00 GMT</pubDate>
                    </item></channel></rss>"""
                )
            return _FakeResponse(
                text_data="""<?xml version="1.0" encoding="UTF-8"?>
                <feed xmlns="http://www.w3.org/2005/Atom">
                  <entry>
                    <title>Federal Reserve issues monetary policy update</title>
                    <link href="https://www.federalreserve.gov/newsevents/pressreleases/monetary20261206a.htm"/>
                    <summary>Central bank keeps benchmark rate corridor unchanged.</summary>
                    <updated>2026-12-06T07:00:00Z</updated>
                  </entry>
                </feed>"""
            )

    monkeypatch.setattr(httpx, "AsyncClient", _MockWireClient)

    cn_wire = ChineseFinanceWireProvider(max_retries=0)
    cn_articles = await cn_wire.fetch_news()
    assert len(cn_articles) == 1
    assert cn_articles[0].source_name == "财联社"
    assert "600519.SH" in cn_articles[0].related_symbols

    feeds = (
        AuthoritativeFeedSpec(
            feed_id="openai_news",
            source_name="OpenAI News",
            url="https://openai.com/news/rss.xml",
            category="ai",
            source_tier="tier2_industry",
            language="en",
            default_symbols=("MSFT.US",),
        ),
        AuthoritativeFeedSpec(
            feed_id="fed_press",
            source_name="Federal Reserve",
            url="https://www.federalreserve.gov/feeds/press_all.xml",
            category="geopolitics",
            source_tier="tier1_official",
            language="en",
            default_symbols=("SPX.US",),
        ),
    )
    rss_provider = AuthoritativeFeedProvider(feeds=feeds, max_retries=0)
    feed_articles = await rss_provider.fetch_news()
    assert {a.category for a in feed_articles} == {"ai", "geopolitics"}

    # XXE rejection check
    xxe_payload = """<?xml version="1.0"?>
    <!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
    <rss version="2.0"><channel><item><title>&xxe;</title><link>https://openai.com/x</link></item></channel></rss>"""
    with pytest.raises(ValueError, match="Unsafe XML"):
        rss_provider.parse_feed_xml(xxe_payload, feeds[0])


def test_secret_store_masking_and_log_url_redaction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _news_governance_and_providers_071__isolate_env(monkeypatch, tmp_path)
    secret = "fh_live_secret_token_4f8a"

    assert mask_secret(secret) == "***4f8a"
    assert mask_secret("ab") == "***"

    view = update_news_provider_config("finnhub", api_key=secret, enabled=True)
    assert view.has_api_key is True
    assert view.masked_key == "***4f8a"
    assert secret not in view.model_dump_json()

    views = list_news_provider_views()
    assert all(secret not in v.model_dump_json() for v in views)

    resolved, key_src = resolve_provider_api_key("finnhub")
    assert resolved == secret
    assert key_src == "local_store"

    # URL & KV log redaction guarantee
    leaked_url = (
        "Request failed for https://www.alphavantage.co/query"
        f"?function=NEWS_SENTIMENT&apikey={secret}&limit=50"
    )
    scrubbed_url = redact_url_secrets(leaked_url)
    scrubbed_log = sanitize_log_text(f"MIE_FINNHUB_API_KEY={secret} X-Finnhub-Token: {secret}")
    assert secret not in scrubbed_url
    assert secret not in scrubbed_log
    assert "REDACTED" in scrubbed_url

    with caplog.at_level(logging.WARNING):
        logging.getLogger("news.service").warning("upstream failed: %s", scrubbed_url)
    assert secret not in caplog.text


# ==========================================================================
# Merged from test_news_multi_symbol_and_onboarding_073.py
# ==========================================================================

def _news_multi_symbol_and_onboarding_073__isolate_env(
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
    _news_multi_symbol_and_onboarding_073__isolate_env(monkeypatch, tmp_path)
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


# ==========================================================================
# Merged from test_news_semantic_search_098.py
# ==========================================================================

def _news_semantic_search_098__isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None
    return root


def _make_article(
    idx: int,
    *,
    title: str,
    summary: str,
    category: str = "finance",
    symbols: list[str] | None = None,
    published_at: datetime | None = None,
) -> NewsArticle:
    pub = published_at or (datetime(2026, 2, 1, 8, 0, tzinfo=UTC) - timedelta(hours=idx))
    return NewsArticle(
        news_id=f"nws_098_{idx:06d}",
        url_hash=f"{idx:064x}",
        title=title,
        summary=summary,
        published_at=pub,
        source_name="Authoritative Wire",
        source_tier="tier1_wire",
        category=category,  # type: ignore[arg-type]
        related_symbols=symbols or [],
        raw_url=f"https://example.org/news/{idx}",
        provider_id="cls_wire",
        language="zh-CN",
    )


@pytest.mark.asyncio
async def test_sqlite_v13_to_v14_migration_preserves_data(tmp_path: Path) -> None:
    db_path = tmp_path / "v13_upgrade.db"
    async with aiosqlite.connect(db_path) as conn:
        for fn in (
            _migrate_v1,
            _migrate_v2,
            _migrate_v3,
            _migrate_v4,
            _migrate_v5,
            _migrate_v6,
            _migrate_v7,
            _migrate_v8,
            _migrate_v9,
            _migrate_v10,
            _migrate_v11,
            _migrate_v12,
            _migrate_v13,
        ):
            await fn(conn)
        await conn.execute("PRAGMA user_version = 13;")
        await conn.commit()

    meta = SQLiteMetadataManager(db_path)
    await meta.connect()
    try:
        assert await meta.get_schema_version() == LATEST_SCHEMA_VERSION == 19
        idx_meta = await meta.get_news_semantic_index_meta()
        assert idx_meta["index_id"] == "default"
        assert idx_meta["backend"] == "tfidf_svd"
        sched = await meta.get_maintenance_schedule("news_semantic_index_sync")
        assert sched is not None
        assert sched["enabled"] is True
    finally:
        await meta.close()


@pytest.mark.asyncio
async def test_hybrid_rrf_offline_zero_network_and_scheduler_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _news_semantic_search_098__isolate_env(monkeypatch, tmp_path)

    # Hard block any outbound socket or real HTTP transport call to guarantee 100% offline execution
    def _deny_network(*args: object, **kwargs: object) -> None:
        raise RuntimeError("Outbound network call is forbidden in offline semantic search!")

    monkeypatch.setattr(socket, "create_connection", _deny_network)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _deny_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _deny_network)

    storage = await market_api.get_storage()
    try:
        articles = [
            _make_article(
                1,
                title="央行释放降息预期，LPR 下调与货币宽松支撑成长板块",
                summary="多机构预计短期降息预期升温，市场流动性继续充裕。",
                symbols=["600519.SH"],
            ),
            _make_article(
                2,
                title="美联储释放货币宽松信号，下月 LPR 利率下调空间打开",
                summary="鸽派表态强化流动性释放，债券与科技成长股受益明显。",
                symbols=["600519.SH"],
            ),
            _make_article(
                3,
                title="国内云厂商加码 AI 服务器与数据中心 CapEx 投资计划",
                summary="GPU 智算中心与服务器扩容驱动算力基础设施需求高增。",
                category="ai",
                symbols=["300750.SZ"],
            ),
            _make_article(
                4,
                title="本地生鲜供应链物流周报与蔬菜水果批发价格保持稳定",
                summary="各地社区菜篮子供应充足，冬季蔬菜运价微幅波动。",
            ),
            _make_article(
                5,
                title="食品饮料消费渠道库存温和回落，白酒礼盒动销稳定",
                summary="经销商反馈节前备货节奏平稳，终端价格体系稳固。",
            ),
        ]
        await storage.sqlite.upsert_news_items(articles)

        # Scheduler incremental index sync job runs cleanly offline
        sched = AcquisitionScheduler(storage_provider=market_api.get_storage)
        job_out = await sched.run_job_now("news_semantic_index_sync", manual=True)
        assert job_out["result"]["status"] == "SUCCESS"
        assert job_out["result"]["backend"] == "tfidf_svd"
        assert job_out["result"]["indexed_count"] == 5
    finally:
        await storage.close()
        market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        # 1. Concept query "降息预期": dual-hit article #1 ranks first; concept #2 recalled
        res = client.get("/api/v1/news/search", params={"q": "降息预期", "mode": "hybrid"})
        assert res.status_code == 200
        body = res.json()
        assert body["backend"] == "tfidf_svd"
        assert body["indexed_count"] == 5
        ids = [it["news_id"] for it in body["items"]]
        assert ids[0] == "nws_098_000001"
        assert body["items"][0]["match_type"] == "hybrid"
        assert "nws_098_000002" in ids
        hit2 = next(it for it in body["items"] if it["news_id"] == "nws_098_000002")
        assert hit2["match_type"] == "semantic"
        assert "nws_098_000004" not in ids

        # 2. Concept query "算力资本开支": zero contiguous literal overlap -> recalls article #3
        res2 = client.get("/api/v1/news/search", params={"q": "算力资本开支", "mode": "hybrid"})
        assert res2.status_code == 200
        ids2 = [it["news_id"] for it in res2.json()["items"]]
        assert "nws_098_000003" in ids2

        # 3. Incremental insert + rebuild endpoint -> immediately searchable
        async def _append_new() -> None:
            st = await market_api.get_storage()
            await st.sqlite.upsert_news_items(
                [
                    _make_article(
                        99,
                        title="头部芯片制造商宣布新一轮回购与现金分红预案",
                        summary="公司计划注销股份回馈股东，彰显长期现金流信心。",
                    )
                ]
            )

        await _append_new()
        rb = client.post("/api/v1/news/semantic-index/rebuild", params={"wait": "true"})
        assert rb.status_code == 200
        assert rb.json()["indexed_count"] == 6

        res3 = client.get("/api/v1/news/search", params={"q": "回购分红", "mode": "hybrid"})
        assert res3.status_code == 200
        assert any(it["news_id"] == "nws_098_000099" for it in res3.json()["items"])


@pytest.mark.asyncio
async def test_10k_corpus_hybrid_search_p95_under_150ms(tmp_path: Path) -> None:
    """Construct 10,000 bilingual news items and assert search P95 latency < 150ms."""
    db_path = tmp_path / "bench_10k.db"
    mgr = SQLiteMetadataManager(db_path)
    await mgr.connect()
    try:
        topics = [
            ("央行降息降准预期升温，货币宽松改善实体融资成本", "LPR 利率调整带动流动性宽松。"),
            ("AI 服务器与智算中心 CapEx 资本开支维持高景气", "GPU 算力集群扩产拉动光模块需求。"),
            ("半导体晶圆厂先进封装与 HBM 存储芯片产能释放", "产业链景气度稳步回升。"),
            ("公司发布一季报业绩预增公告，净利润同比增长超预期", "主营业务盈利能力持续改善。"),
            ("大型央企推进产业链并购重组与优质资产注入", "提升协同效率与资产回报率。"),
            ("新能源动力电池储能装机量创阶段新高", "上游碳酸锂价格企稳回升。"),
            ("消费板块估值修复，上市公司加大股份回购及特别分红", "股息率吸引力提升。"),
            ("海外关税与贸易政策扰动引发出口链汇率波动关注", "企业加速多元市场布局。"),
        ]
        now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        batch: list[NewsArticle] = []
        for i in range(10000):
            tt, ss = topics[i % len(topics)]
            batch.append(
                NewsArticle(
                    news_id=f"nws_10k_{i:05d}",
                    url_hash=f"{i + 10000:064x}",
                    title=f"{tt} #{i}",
                    summary=f"{ss} 样本编号 {i} 市场追踪。",
                    published_at=now - timedelta(minutes=i),
                    source_name="Benchmark Wire",
                    source_tier="tier1_wire",
                    category="finance" if i % 2 == 0 else "ai",
                    related_symbols=["600519.SH"] if i % 10 == 0 else [],
                    raw_url=f"https://example.org/b/{i}",
                    provider_id="cls_wire",
                    language="zh-CN",
                )
            )
        await mgr.upsert_news_items(batch)

        sem_mgr = get_news_semantic_index_manager(db_path)
        t_build0 = time.perf_counter()
        snap = await sem_mgr.ensure_index(mgr, force=True)
        build_ms = (time.perf_counter() - t_build0) * 1000.0
        assert len(snap.docs) == 10000

        queries = [
            "降息预期",
            "算力资本开支",
            "半导体芯片",
            "业绩超预期",
            "并购重组",
            "新能源储能",
            "回购分红",
        ]
        latencies_ms: list[float] = []
        for q_idx in range(35):
            q_str = queries[q_idx % len(queries)]
            t_q0 = time.perf_counter()
            out = await sem_mgr.search(mgr, q=q_str, mode="hybrid", limit=20)
            elapsed = (time.perf_counter() - t_q0) * 1000.0
            latencies_ms.append(elapsed)
            assert len(out["items"]) > 0

        sorted_lat = sorted(latencies_ms)
        p50 = statistics.median(sorted_lat)
        p95 = sorted_lat[max(0, int(0.95 * len(sorted_lat)) - 1)]
        p99 = sorted_lat[-1]
        print(
            f"[BENCH_10K_NEWS] indexed={len(snap.docs)} build_ms={build_ms:.2f} "
            f"p50_ms={p50:.2f} p95_ms={p95:.2f} p99_ms={p99:.2f}"
        )
        assert p95 < 150.0, f"10k semantic/hybrid search P95={p95:.2f}ms exceeded 150ms!"
    finally:
        await mgr.close()


# ==========================================================================
# Merged from test_news_storage_and_api_071.py
# ==========================================================================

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


def test_c02_news_shared_helpers_and_exchange_close_divergence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from news import analyzer as analyzer_mod
    from news import price_reaction as pr_mod

    # Identical pure helpers are reused from lower-level price_reaction with compat re-exports.
    assert analyzer_mod._parse_utc_datetime is pr_mod._parse_utc_datetime
    assert analyzer_mod._compute_volume_ratio is pr_mod._compute_volume_ratio
    assert analyzer_mod._exchange_close_hm is not pr_mod._exchange_close_hm

    # _parse_utc_datetime: Z, offset, naive str/datetime, aware datetime, invalid/empty.
    expected = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    assert analyzer_mod._parse_utc_datetime("2026-12-30T12:00:00Z") == expected
    assert analyzer_mod._parse_utc_datetime("2026-12-30T20:00:00+08:00") == expected
    assert analyzer_mod._parse_utc_datetime("2026-12-30T12:00:00") == expected
    assert analyzer_mod._parse_utc_datetime(datetime(2026, 12, 30, 12, 0, 0)) == expected
    assert analyzer_mod._parse_utc_datetime(expected) == expected
    with pytest.raises(ValueError):
        analyzer_mod._parse_utc_datetime("not-a-date")
    with pytest.raises(ValueError):
        analyzer_mod._parse_utc_datetime("")

    # _compute_volume_ratio: negative/OOB idx, zero/negative vol, empty, <20 and >20 windows.
    assert analyzer_mod._compute_volume_ratio([100.0, 200.0], -1) is None
    assert analyzer_mod._compute_volume_ratio([100.0, 200.0], 2) is None
    assert analyzer_mod._compute_volume_ratio([], 0) is None
    assert analyzer_mod._compute_volume_ratio([0.0, 0.0], 1) is None
    assert analyzer_mod._compute_volume_ratio([-5.0, 100.0], 0) is None
    assert analyzer_mod._compute_volume_ratio([100.0, 0.0, 200.0], 2) == 1.33
    assert analyzer_mod._compute_volume_ratio([10.0] * 10 + [20.0], 10) == 1.83
    assert analyzer_mod._compute_volume_ratio([10.0] * 25 + [30.0], 25) == 2.73

    # _exchange_close_hm preserves divergent trading_sessions vs close_hour/close_minute behavior.
    mismatch_a = SimpleNamespace(trading_sessions="09:30-16:00", close_hour=15, close_minute=30)
    monkeypatch.setattr(analyzer_mod, "get_market_profile", lambda _r: mismatch_a)
    monkeypatch.setattr(pr_mod, "get_market_profile", lambda _r: mismatch_a)
    assert analyzer_mod._exchange_close_hm("XX") == (16, 0)
    assert pr_mod._exchange_close_hm("XX") == (15, 30)

    mismatch_b = SimpleNamespace(trading_sessions="NO_TIMES", close_hour=14, close_minute=15)
    monkeypatch.setattr(analyzer_mod, "get_market_profile", lambda _r: mismatch_b)
    monkeypatch.setattr(pr_mod, "get_market_profile", lambda _r: mismatch_b)
    assert analyzer_mod._exchange_close_hm("YY") == (15, 0)
    assert pr_mod._exchange_close_hm("YY") == (14, 15)


@pytest.mark.asyncio
async def test_c07_news_adapters_key_guard_filtering_dedup_and_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C07: Verify shared key check and per-call collector preserve news adapter semantics."""
    from core.exceptions import DataSourceUnavailableError
    from news.providers import base as news_base

    since = datetime(2026, 12, 6, 4, 0, tzinfo=UTC)
    recent_ts = int(datetime(2026, 12, 6, 5, 0, tzinfo=UTC).timestamp())
    linker = SymbolMentionLinker(include_builtin_seed=True)
    attempts: dict[str, int] = {}
    captured: list[tuple[str, dict[str, Any] | None, dict[str, str] | None]] = []

    class _Resp:
        def __init__(self, status: int, data: Any) -> None:
            self.status_code = status
            self._data = data
            self.headers: dict[str, str] = {}

        def json(self) -> Any:
            return self._data

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    async def _fake_send(_client: Any, _method: str, url: str, **kwargs: Any) -> Any:
        captured.append((url, kwargs.get("params"), kwargs.get("headers")))
        attempts[url] = attempts.get(url, 0) + 1
        if "alphavantage" in url:
            if attempts[url] == 1:
                return _Resp(500, {})
            return _Resp(
                200,
                {
                    "feed": [
                        "non-dict",
                        {
                            "title": "Bad time",
                            "url": "https://reuters.com/bad",
                            "time_published": "invalid",
                        },
                        {
                            "title": "Too old",
                            "url": "https://reuters.com/old",
                            "time_published": "20261205T000000",
                        },
                        {
                            "title": "",
                            "url": "https://reuters.com/empty",
                            "time_published": "20261206T053000",
                        },
                        {
                            "title": "Fed holds rates",
                            "summary": "<b>FOMC</b> update.",
                            "source": "Bloomberg",
                            "url": "https://www.bloomberg.com/fed-1",
                            "time_published": "20261206T053000",
                            "topics": [{"topic": "economy_macro"}],
                            "ticker_sentiment": [{"ticker": "SPY"}, {"ticker": "CRYPTO:BTC"}],
                        },
                        {
                            "title": "Fed holds rates dup",
                            "summary": "dup",
                            "source": "Bloomberg",
                            "url": "https://www.bloomberg.com/fed-1",
                            "time_published": "20261206T053100",
                        },
                        {
                            "title": "OpenAI chips launch",
                            "summary": "AI infra",
                            "source": "Reuters",
                            "url": "https://www.reuters.com/ai-1",
                            "time_published": "20261206T060000",
                            "topics": [{"topic": "technology"}],
                            "ticker_sentiment": [{"ticker": "NVDA"}],
                        },
                        {
                            "title": "Over limit",
                            "summary": "ignored",
                            "source": "Reuters",
                            "url": "https://www.reuters.com/extra",
                            "time_published": "20261206T061000",
                        },
                    ]
                },
            )
        if "company-news" in url:
            return _Resp(
                200,
                [
                    {
                        "headline": "NVIDIA unveils Blackwell Ultra AI inference stack",
                        "summary": "Anthropic adopts GPU cluster.",
                        "source": "CNBC",
                        "url": "https://www.cnbc.com/nvda-1",
                        "datetime": recent_ts,
                        "related": "NVDA, AMD",
                    },
                    {
                        "headline": "NVDA dup",
                        "summary": "dup",
                        "source": "CNBC",
                        "url": "https://www.cnbc.com/nvda-1",
                        "datetime": recent_ts + 10,
                    },
                    {"headline": "Missing url", "url": "", "datetime": recent_ts + 20},
                    {
                        "headline": "Macro bond yield update",
                        "summary": "Treasury auction steady.",
                        "source": "Reuters",
                        "url": "https://www.reuters.com/bond-1",
                        "datetime": recent_ts + 30,
                    },
                ],
            )
        return _Resp(
            200,
            {
                "data": [
                    "bad",
                    {
                        "title": "Apple silicon",
                        "description": "",
                        "snippet": "<p>Fallback snippet.</p>",
                        "source": "",
                        "url": "https://www.cnbc.com/aapl-1",
                        "published_at": "2026-12-06T04:15:00Z",
                        "language": "EN",
                        "entities": [{"symbol": "AAPL"}],
                    },
                ]
            },
        )

    async def _noop_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(news_base, "send_with_ssrf_redirect_guard", _fake_send)
    monkeypatch.setattr(news_base.asyncio, "sleep", _noop_sleep)

    for prov, label in (
        (AlphaVantageNewsProvider(), "Alpha Vantage"),
        (FinnhubNewsProvider(), "Finnhub"),
        (MarketauxNewsProvider(), "Marketaux"),
    ):
        with pytest.raises(DataSourceUnavailableError) as exc_info:
            await prov.fetch_news(api_key="   ")
        assert f"{label} API key is not configured." in str(exc_info.value)

    av_items = await AlphaVantageNewsProvider(max_retries=2).fetch_news(
        symbols=["AAPL.US", "MSFT.US", "NVDA.US", "AMD.US", "TSM.US", "INTC.US"],
        since=since,
        limit=2,
        api_key="synth_av_key",
        linker=linker,
    )
    assert [a.title for a in av_items] == ["Fed holds rates", "OpenAI chips launch"]
    assert av_items[0].category == "geopolitics"
    assert av_items[0].related_symbols == ["SPY.US"]
    assert attempts["https://www.alphavantage.co/query"] == 2
    assert captured[0][1] is not None and captured[0][1]["tickers"] == "AAPL,MSFT,NVDA,AMD,TSM"

    fh_items = await FinnhubNewsProvider().fetch_news(
        symbols=["NVDA.US"],
        categories=["ai"],
        since=since,
        limit=5,
        api_key="synth_fh_key",
        linker=linker,
    )
    assert [a.title for a in fh_items] == ["NVIDIA unveils Blackwell Ultra AI inference stack"]
    assert "NVDA.US" in fh_items[0].related_symbols
    assert "AMD" in fh_items[0].related_symbols
    assert "ANT.US" in fh_items[0].related_symbols
    assert captured[2][2] is not None and captured[2][2]["X-Finnhub-Token"] == "synth_fh_key"

    mx_items = await MarketauxNewsProvider().fetch_news(
        symbols=["AAPL.US"],
        since=since,
        limit=5,
        api_key="synth_mx_key",
        linker=linker,
    )
    assert len(mx_items) == 1
    assert mx_items[0].summary == "Fallback snippet."
    assert mx_items[0].source_name == "Marketaux"
    assert mx_items[0].language == "en"

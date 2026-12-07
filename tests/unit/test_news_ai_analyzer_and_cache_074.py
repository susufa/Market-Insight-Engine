"""
tests/unit/test_news_ai_analyzer_and_cache_074.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Tests for Market Insight Engine `0.7.4`:
1. `PriceReactionExtractor` local `T-1 / T0 / T+1` return & 20-day volume ratio extraction
   (plus `data_available=False` anti-hallucination handling and after-hours alignment).
2. `NewsAIAnalyzer` strict 5-dimensional JSON schema validation & retry on malformed first output.
3. Strict anti-duplicate billing cache: repeated `POST /api/v1/news/{news_id}/analyze`
   hits SQLite `news_analyses` with `cached=True`, `tokens_used=0` (Cloud LLM invoked only ONCE);
   read-only `GET /api/v1/news/{news_id}/analysis` never calls LLM; `force=True` triggers re-run.
4. `POST /api/v1/news/brief` watchlist summary + local cache hit, `GET /api/v1/news/events`
   trade-date aggregation (`P0`/`P1`), and `GET /api/v1/news/items` `LEFT JOIN` badge pass-through.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Security, Timeframe
from core.log_stream import clear_registered_secrets
from llm.entities import LLMJsonResponse
from news.analyzer import PriceReactionExtractor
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
    _isolate_env(monkeypatch, tmp_path)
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
    _isolate_env(monkeypatch, tmp_path)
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

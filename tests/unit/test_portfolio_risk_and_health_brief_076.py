"""
tests/unit/test_portfolio_risk_and_health_brief_076.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic offline tests for Market Insight Engine `0.7.6`:
1. Lossless SQLite V9 -> V10 migration preserving V1-V9 portfolio/market records and adding
   `portfolio_risk_settings` and `portfolio_price_alerts`.
2. Decimal single-stock (`>30%`) and sector (`>50%`) concentration soft alerts, plus per-symbol
   take-profit (`>=`) and stop-loss (`<=`) price triggers and `/risk-config` / `/alerts` APIs.
3. Three-pillar `POST /api/v1/portfolio/health-brief` synthesizing holdings + `0.6.x` quant
   forecasts + 24h authoritative news, local zero-duplicate atomic cache hit, unconfigured
   `llm_invalid_api` error triage, and `FailoverCloudLLMClient` hard-cancel switch to fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Security, Timeframe
from core.log_stream import clear_registered_secrets
from storage.composite_engine import CompositeStorageEngine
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
)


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


def _seed_bars(
    symbol: str, *, close_start: float = 1400.0, close_step: float = 2.0, count: int = 120
) -> list[MarketBar]:
    now = datetime.now(UTC)
    bars: list[MarketBar] = []
    for i in range(count):
        ts = now - timedelta(days=count - i)
        px = round(close_start + i * close_step, 4)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=ts,
                open=px * 0.995,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=1_200_000.0 + i * 1000.0,
                amount=(1_200_000.0 + i * 1000.0) * px,
                source_id="akshare",
                data_origin=DataOrigin.REAL_PROVIDER,
                checksum=f"chk-{symbol}-{i}",
            )
        )
    return bars


def test_sqlite_v9_to_v10_lossless_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "v9_to_v10.db"

    async def _run() -> None:
        async with aiosqlite.connect(db_path) as conn:
            for mig in (
                _migrate_v1,
                _migrate_v2,
                _migrate_v3,
                _migrate_v4,
                _migrate_v5,
                _migrate_v6,
                _migrate_v7,
                _migrate_v8,
                _migrate_v9,
            ):
                await mig(conn)
            await conn.execute(
                """
                INSERT INTO portfolio_accounts (
                    account_id, name, base_currency, initial_cash,
                    available_cash, notes, created_at, updated_at
                ) VALUES (
                    'acc_legacy', 'Legacy CNY', 'CNY', '50000.00',
                    '50000.00', '', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z'
                );
                """
            )
            await conn.execute("PRAGMA user_version = 9;")
            await conn.commit()

        mgr = SQLiteMetadataManager(db_path=db_path)
        await mgr.connect()
        try:
            assert LATEST_SCHEMA_VERSION == 10
            assert await mgr.get_schema_version() == 10
            acc = await mgr.get_portfolio_account("acc_legacy")
            assert acc is not None and acc["name"] == "Legacy CNY"

            async with mgr.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ) as cur:
                tables = {str(r[0]) for r in await cur.fetchall()}
            assert {"portfolio_risk_settings", "portfolio_price_alerts"}.issubset(tables)
        finally:
            await mgr.close()

    asyncio.run(_run())


def test_concentration_and_price_alert_soft_warnings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    async def _seed_market() -> None:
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
                    ),
                    Security(
                        symbol="000858.SZ",
                        name="五粮液",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SZSE",
                        industry="Food & Beverage",
                    ),
                ]
            )
            await storage.write_bars(
                _seed_bars("600519.SH", close_start=1500.0, close_step=0.0),
                overwrite_existing=True,
            )
            await storage.write_bars(
                _seed_bars("000858.SZ", close_start=150.0, close_step=0.0),
                overwrite_existing=True,
            )
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed_market())

    app = create_app()
    with TestClient(app) as client:

        acc = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Main", "base_currency": "CNY", "initial_cash": "100000"},
        ).json()
        aid = acc["account_id"]

        # Buy 600519.SH = 36,000 (36% > 30%) + 000858.SZ = 22,500 -> Sector = 58.5% > 50%
        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "600519.SH",
                    "price": "1500",
                    "quantity": "24",
                    "fee": "0",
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
                    "trade_type": "BUY",
                    "symbol": "000858.SZ",
                    "price": "150",
                    "quantity": "150",
                    "fee": "0",
                    "trade_date": "2026-12-01",
                },
            ).status_code
            == 200
        )

        # Set TP on 600519.SH at 1450 (latest 1500 >= 1450 -> take_profit_reached)
        # Set SL on 000858.SZ at 160 (latest 150 <= 160 -> stop_loss_reached)
        tp_res = client.put(
            "/api/v1/portfolio/alerts/600519.SH",
            json={"account_id": aid, "take_profit_price": "1450", "stop_loss_price": "1200"},
        )
        assert tp_res.status_code == 200
        sl_res = client.put(
            "/api/v1/portfolio/alerts/000858.SZ",
            json={"account_id": aid, "stop_loss_price": "160"},
        )
        assert sl_res.status_code == 200

        summary = client.get(f"/api/v1/portfolio/summary?account_id={aid}").json()
        alert_types = {a["alert_type"] for a in summary["risk_alerts"]}
        assert "single_stock_concentration" in alert_types
        assert "sector_concentration" in alert_types
        assert "take_profit_reached" in alert_types
        assert "stop_loss_reached" in alert_types

        # Tighten/loosen risk thresholds via PUT /risk-config and confirm alerts clear
        upd = client.put(
            "/api/v1/portfolio/risk-config",
            json={"max_single_weight_pct": "60", "max_sector_weight_pct": "80"},
        )
        assert upd.status_code == 200
        assert upd.json()["max_single_weight_pct"] == "60.00"
        client.delete(f"/api/v1/portfolio/alerts/600519.SH?account_id={aid}")
        client.delete(f"/api/v1/portfolio/alerts/000858.SZ?account_id={aid}")

        summary_clean = client.get(f"/api/v1/portfolio/summary?account_id={aid}").json()
        assert summary_clean["risk_alerts"] == []


def test_portfolio_health_brief_aggregation_cache_triage_and_failover(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    async def _seed_3d_pillars() -> None:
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
            await storage.write_bars(
                _seed_bars("600519.SH", close_start=1400.0, close_step=2.5),
                overwrite_existing=True,
            )
            raw_u = "https://www.cls.cn/detail/0761"
            await storage.sqlite.upsert_news_items(
                [
                    {
                        "news_id": "nw_076_moutai",
                        "url_hash": hashlib.sha256(raw_u.encode("utf-8")).hexdigest(),
                        "title": "贵州茅台发布年度分红预案与稳健经营公告",
                        "summary": "现金流充沛，分红比例稳中有升。",
                        "source_name": "财联社",
                        "source_tier": "tier1_wire",
                        "category": "finance",
                        "published_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "related_symbols": ["600519.SH"],
                        "raw_url": raw_u,
                        "provider_id": "cn_finance_wire",
                        "language": "zh-CN",
                    }
                ]
            )
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed_3d_pillars())

    app = create_app()
    with TestClient(app) as client:

        acc = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Alpha", "base_currency": "CNY", "initial_cash": "100000"},
        ).json()
        aid = acc["account_id"]
        client.post(
            "/api/v1/portfolio/trades",
            json={
                "account_id": aid,
                "trade_type": "BUY",
                "symbol": "600519.SH",
                "price": "1560",
                "quantity": "30",
                "fee": "0",
                "trade_date": "2026-12-01",
            },
        )

        # 1. No LLM configured -> 422 llm_invalid_api
        unconf = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "language": "zh-CN"},
        )
        assert unconf.status_code == 422
        assert unconf.json().get("error_code") == "llm_invalid_api"

        # 2. Configure primary (OpenAI mock URL) + fallback (DeepSeek mock URL)
        put_cfg = client.put(
            "/api/v1/llm/config",
            json={
                "provider_preset": "openai",
                "base_url": "https://primary.mock.local/v1",
                "model_name": "gpt-primary",
                "api_key": "sk-primary-secret-076-test",
                "enabled": True,
                "fallback_enabled": True,
                "fallback_provider_preset": "deepseek",
                "fallback_base_url": "https://api.deepseek.com/v1",
                "fallback_model_name": "deepseek-chat",
                "fallback_api_key": "sk-fallback-secret-076-test",
                "primary_failover_timeout_seconds": 0.25,
            },
        )
        assert put_cfg.status_code == 200

        call_log: list[str] = []
        mode = {"hang_primary": False}

        async def _fake_post(
            self_client: httpx.AsyncClient, url: str, **kwargs: Any
        ) -> httpx.Response:
            del self_client
            body = json.loads(str(kwargs.get("content") or "{}"))
            model = str(body.get("model") or "")
            call_log.append(f"{url}|{model}")
            if "primary.mock.local" in url and mode["hang_primary"]:
                await asyncio.sleep(2.5)
            payload = {
                "headline": "当前 600519.SH 单股占比超过 30%，建议适度控制单标的集中度。",
                "health_level": "caution",
                "position_diagnosis": "整体半仓偏下，现金储备充足但单一标的比重偏高。",
                "holding_cards": [
                    {
                        "symbol": "600519.SH",
                        "takeaway": "量价预测温和偏多，结合分红公告可逢高跟踪止盈线。",
                        "risk_flags": ["concentration_watch"],
                    }
                ],
                "risk_highlights": ["单股 600519.SH 占比超 30%"],
            }
            return httpx.Response(
                status_code=200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}],
                    "usage": {"total_tokens": 321},
                },
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)

        # First call invokes primary LLM
        res1 = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "language": "zh-CN"},
        )
        assert res1.status_code == 200
        d1 = res1.json()
        assert d1["cached"] is False
        assert d1["used_fallback"] is False
        assert d1["tokens_used"] == 321
        assert d1["health_level"] == "caution"
        assert "不构成任何证券买卖建议" in d1["compliance_disclaimer"]
        assert len(d1["holding_cards"]) == 1
        card = d1["holding_cards"][0]
        assert card["symbol"] == "600519.SH"
        assert card["forecast_direction"] in ("bullish", "neutral", "bearish")
        assert card["news_count_24h"] >= 1
        assert "贵州茅台" in str(card["top_news_title"])
        assert len(call_log) == 1

        # Second call hits local atomic cache cleanly (zero LLM invocation)
        res2 = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "language": "zh-CN"},
        )
        assert res2.status_code == 200
        d2 = res2.json()
        assert d2["cached"] is True
        assert d2["tokens_used"] == 0
        assert len(call_log) == 1

        # Third call with force=True & stalled primary -> hard cancel switches to fallback!
        mode["hang_primary"] = True
        res3 = client.post(
            "/api/v1/portfolio/health-brief",
            json={"account_id": aid, "force": True, "language": "zh-CN"},
        )
        assert res3.status_code == 200
        d3 = res3.json()
        assert d3["cached"] is False
        assert d3["used_fallback"] is True
        assert d3["model_provider"] == "deepseek"
        assert d3["model_name"] == "deepseek-chat"
        assert "sk-primary-secret" not in str(d3)
        assert "sk-fallback-secret" not in str(d3)

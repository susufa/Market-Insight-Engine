"""
tests/unit/test_alerts_and_backtest.py
Consolidated domain test suite merged from:
  - test_alert_engine_and_api_099.py
  - test_vectorized_backtest_engine_097.py
  - test_report_exporter_097.py
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from alerts.engine import AlertEngine, AlertEventHub
from analysis.report_exporter import ResearchReportExportRequest, export_research_report
from api.app import create_app
from api.v1 import market as market_api
from config import get_settings
from config.settings import Settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from core.log_stream import clear_registered_secrets
from core.version import APP_VERSION
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import LATEST_SCHEMA_VERSION

# ==========================================================================
# Merged from test_alert_engine_and_api_099.py
# ==========================================================================

def _bars(symbol: str, closes: list[float]) -> list[MarketBar]:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    base = today - timedelta(days=len(closes))
    return [
        MarketBar(
            symbol=symbol,
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=base + timedelta(days=i),
            open=c,
            high=c * 1.01,
            low=c * 0.99,
            close=c,
            volume=50000.0,
            amount=c * 50000.0,
            source_id="test_seed",
            data_origin=DataOrigin.SYNTHETIC_TEST,
        )
        for i, c in enumerate(closes)
    ]


@pytest.mark.asyncio
async def test_alert_engine_all_four_rules_cooldown_and_no_implicit_training(
    tmp_path: Path,
) -> None:
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        assert await storage.sqlite.get_schema_version() == LATEST_SCHEMA_VERSION == 19
        await storage.write_bars(_bars("600519.SH", [100.0, 106.0]))

        # Seed a high-impact analyzed news item
        async with storage.sqlite._acquire_write_lock():
            await storage.sqlite.conn.execute(
                """
                INSERT INTO news_items (
                    news_id, url_hash, title, summary, source_name, source_tier,
                    category, published_at, related_symbols_json, raw_url,
                    provider_id, language, created_at, latest_analysis_id
                ) VALUES (
                    'nw_hi_1', 'h1', 'Major policy catalyst', 'details', 'Gov', 'official',
                    'policy', ?, '["600519.SH"]', 'https://example.com/1',
                    'mock', 'en', ?, 'na_hi_1'
                );
                """,
                (
                    datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                ),
            )
            await storage.sqlite.conn.execute(
                """
                INSERT INTO news_item_symbols (news_id, symbol) VALUES ('nw_hi_1', '600519.SH');
                """
            )
            await storage.sqlite.conn.execute(
                """
                INSERT INTO news_analyses (
                    analysis_id, news_id, importance_level, sentiment_polarity, created_at
                ) VALUES ('na_hi_1', 'nw_hi_1', 'CRITICAL', 'positive', ?);
                """,
                (datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),),
            )
            await storage.sqlite.conn.commit()

        hub = AlertEventHub()
        q = hub.subscribe()
        notified: list[tuple[str, str, str | None]] = []
        state = {"dir": "bullish"}

        async def _fake_dir(_sym: str, _h: int) -> str | None:
            return state["dir"]

        def _fake_notify(title: str, msg: str, symbol: str | None) -> dict[str, bool]:
            notified.append((title, msg, symbol))
            return {"ok": True, "sent": True}

        engine = AlertEngine(
            storage,
            hub=hub,
            direction_provider=_fake_dir,
            notifier=_fake_notify,
        )

        # Create all 4 rules
        await storage.sqlite.create_alert_rule(
            rule_id="ar_1",
            symbol="600519.SH",
            rule_type="price_breakout",
            params={"target_price": 105.0, "direction": "above"},
            cooldown_minutes=60,
            desktop_notify=True,
        )
        await storage.sqlite.create_alert_rule(
            rule_id="ar_2",
            symbol="600519.SH",
            rule_type="daily_pct_change",
            params={"threshold_pct": 5.0, "direction": "up"},
            cooldown_minutes=60,
        )
        await storage.sqlite.create_alert_rule(
            rule_id="ar_3",
            symbol="600519.SH",
            rule_type="high_impact_news",
            params={"min_importance": "high", "lookback_hours": 24},
            cooldown_minutes=60,
        )
        await storage.sqlite.create_alert_rule(
            rule_id="ar_4",
            symbol="600519.SH",
            rule_type="ai_direction_flip",
            params={"horizon": 5},
            cooldown_minutes=0,
        )

        now_t0 = datetime.now(UTC)
        # First pass: breakout + pct + news trigger; ai_direction_flip records baseline silently
        ev1 = await engine.evaluate_for_symbols(["600519.SH"], now=now_t0)
        types_1 = {e["rule_type"] for e in ev1}
        assert types_1 == {"price_breakout", "daily_pct_change", "high_impact_news"}
        assert len(notified) == 1
        assert not q.empty()

        # Cooldown blocks immediate duplicate firing; flip fires when direction changes
        state["dir"] = "bearish"
        ev2 = await engine.evaluate_for_symbols(["600519.SH"], now=now_t0 + timedelta(minutes=10))
        assert [e["rule_type"] for e in ev2] == ["ai_direction_flip"]
        assert ev2[0]["payload"]["previous_direction"] == "bullish"
        assert ev2[0]["payload"]["current_direction"] == "bearish"

        unread = await storage.sqlite.count_unread_alert_events()
        assert unread == 4
        assert await storage.sqlite.mark_all_alert_events_read() == 4
        assert await storage.sqlite.count_unread_alert_events() == 0
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_alerts_rest_crud_and_auth_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        settings = Settings(
            env="test",
            data_root=tmp_path / "data",
            cache_root=tmp_path / "cache",
            enforce_api_token=True,
            api_token="secret-alert-token",
        )
        monkeypatch.setattr("api.auth.get_settings", lambda: settings)
        monkeypatch.setattr(market_api, "_storage_engine", storage)

        app = create_app()
        with TestClient(app) as client:
            # Unauthorized access blocked
            assert client.get("/api/v1/alerts/rules").status_code == 401
            headers = {"Authorization": "Bearer secret-alert-token"}

            create_resp = client.post(
                "/api/v1/alerts/rules",
                headers=headers,
                json={
                    "symbol": "600519.SH",
                    "rule_type": "price_breakout",
                    "params": {"target_price": 1600, "direction": "above"},
                    "cooldown_minutes": 30,
                    "note": "watch breakout",
                },
            )
            assert create_resp.status_code == 201
            rid = create_resp.json()["rule_id"]

            list_resp = client.get("/api/v1/alerts/rules", headers=headers)
            assert list_resp.status_code == 200
            assert len(list_resp.json()["rules"]) == 1

            patch_resp = client.patch(
                f"/api/v1/alerts/rules/{rid}",
                headers=headers,
                json={"enabled": False},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["enabled"] is False

            del_resp = client.delete(f"/api/v1/alerts/rules/{rid}", headers=headers)
            assert del_resp.status_code == 200
    finally:
        await storage.close()


# ==========================================================================
# Merged from test_vectorized_backtest_engine_097.py
# ==========================================================================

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


def _seed_trend_bars(
    symbol: str,
    closes: list[float],
    volumes: list[float] | None = None,
    *,
    adj_type: AdjustType = AdjustType.QFQ,
) -> list[MarketBar]:
    start = datetime(2025, 1, 2, 15, 0, tzinfo=UTC)
    out: list[MarketBar] = []
    for i, px in enumerate(closes):
        dt = start + timedelta(days=i)
        vol = volumes[i] if volumes is not None else 500_000.0
        is_halted = vol == 0.0
        out.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=adj_type,
                ts=dt,
                open=px if is_halted else px * 0.995,
                high=px if is_halted else px * 1.01,
                low=px if is_halted else px * 0.99,
                close=px,
                volume=vol,
                amount=vol * px,
                source_id="test_097",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return out


@pytest.mark.asyncio
async def test_backtest_templates_multi_symbol_and_ai_signal_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    storage = await market_api.get_storage()
    try:
        closes_a = [10.0 + (0.15 * i if i >= 12 else -0.05 * i) for i in range(45)]
        closes_b = [20.0 + (0.20 * i if i >= 10 else -0.04 * i) for i in range(45)]
        bench = [3000.0 + 3.0 * i for i in range(45)]
        await storage.write_bars(
            _seed_trend_bars("600519.SH", closes_a, adj_type=AdjustType.QFQ),
            overwrite_existing=True,
        )
        await storage.write_bars(
            _seed_trend_bars("000001.SZ", closes_b, adj_type=AdjustType.QFQ),
            overwrite_existing=True,
        )
        await storage.write_bars(
            _seed_trend_bars("000300.SH", bench, adj_type=AdjustType.NONE),
            overwrite_existing=True,
        )
    finally:
        await storage.close()
        market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        tpl_r = client.get("/api/v1/analysis/backtest/templates")
        assert tpl_r.status_code == 200
        tpl_ids = {row["template_id"] for row in tpl_r.json()}
        assert tpl_ids == {"dual_ma", "bollinger_breakout", "rsi_mean_reversion", "ai_signal"}

        # Basket multi-symbol weekly rebalance dual_ma backtest
        run_r = client.post(
            "/api/v1/analysis/backtest/run",
            json={
                "allocations": [
                    {"symbol": "600519.SH", "weight": 0.6},
                    {"symbol": "000001.SZ", "weight": 0.4},
                ],
                "template": "dual_ma",
                "params": {"fast_window": 4, "slow_window": 10},
                "rebalance_freq": "weekly",
                "benchmark": "000300.SH",
                "initial_capital": 100000.0,
                "a_share_constraints": True,
            },
        )
        assert run_r.status_code == 200
        body = run_r.json()
        assert body["adj_type"] == "qfq"
        assert len(body["data_snapshot_sha256"]) == 64
        assert len(body["equity_curve"]) == 45
        assert body["metrics"]["trade_count"] >= 1
        assert body["final_equity"] > 100000.0

        # Boltzmann/Bollinger & RSI templates work deterministically
        for tpl_id, params in (
            ("bollinger_breakout", {"window": 10, "num_std": 1.5}),
            ("rsi_mean_reversion", {"period": 6, "oversold": 35, "overbought": 65}),
        ):
            r2 = client.post(
                "/api/v1/analysis/backtest/run",
                json={
                    "allocations": [{"symbol": "600519.SH", "weight": 1.0}],
                    "template": tpl_id,
                    "params": params,
                    "rebalance_freq": "daily",
                    "benchmark": "NONE",
                },
            )
            assert r2.status_code == 200
            assert len(r2.json()["equity_curve"]) == 45

        # ai_signal MUST fail explicitly without registered model (zero implicit training)
        ai_r = client.post(
            "/api/v1/analysis/backtest/run",
            json={
                "allocations": [{"symbol": "600519.SH", "weight": 1.0}],
                "template": "ai_signal",
                "params": {"horizon": 5},
                "benchmark": "NONE",
            },
        )
        assert ai_r.status_code in (400, 422)


@pytest.mark.asyncio
async def test_backtest_a_share_limit_up_limit_down_and_suspension_blocks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    storage = await market_api.get_storage()
    try:
        # Trigger fast MA crossover BUY onto +10% limit-up,
        # suspended bar (deferred), fill, then exit onto -10% limit-down.
        closes = [
            10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0,
            9.5, 9.4, 9.8, 10.2,
            11.22,  # +10.0% limit up -> blocks BUY!
            11.22,  # suspended (vol=0) -> defers BUY!
            11.30,  # tradable normal day -> fills BUY
            11.50,
            11.60,
            10.80,  # fast MA drops below slow MA on close -> next bar wants SELL
            9.72,   # -10.0% limit down -> blocks SELL!
            9.75,   # normal day -> fills SELL
        ]
        vols = [500_000.0] * len(closes)
        vols[13] = 0.0  # suspended bar while signal wants BUY
        await storage.write_bars(
            _seed_trend_bars("600000.SH", closes, vols, adj_type=AdjustType.QFQ),
            overwrite_existing=True,
        )
    finally:
        await storage.close()
        market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/analysis/backtest/run",
            json={
                "allocations": [{"symbol": "600000.SH", "weight": 1.0}],
                "template": "dual_ma",
                "params": {"fast_window": 2, "slow_window": 5},
                "rebalance_freq": "daily",
                "benchmark": "NONE",
                "a_share_constraints": True,
            },
        )
        assert r.status_code == 200
        statuses = {tr["status"] for tr in r.json()["trades"]}
        assert "BLOCKED_LIMIT_UP" in statuses
        assert "DEFERRED_SUSPENDED" in statuses
        assert "BLOCKED_LIMIT_DOWN" in statuses
        assert "FILLED" in statuses
        assert r.json()["metrics"]["blocked_trade_count"] >= 3


# ==========================================================================
# Merged from test_report_exporter_097.py
# ==========================================================================

def _sample_request(fmt: str, *, notes: str = "Clean run") -> ResearchReportExportRequest:
    return ResearchReportExportRequest(
        report_type="backtest",
        format=fmt,  # type: ignore[arg-type]
        title="Moutai Dual MA Backtest <script>alert(1)</script>",
        symbol="600519.SH",
        adj_type="qfq",
        write_epoch=42,
        data_snapshot_sha256="a" * 64,
        model_id="mdl_demo_001",
        model_sha256="b" * 64,
        notes=notes,
        metrics={"total_return_pct": 18.4, "sharpe_ratio": 1.65, "max_drawdown_pct": -4.2},
        series=[
            {"trade_date": "2026-01-02", "portfolio_nav": 1.00, "benchmark_nav": 1.00},
            {"trade_date": "2026-01-05", "portfolio_nav": 1.08, "benchmark_nav": 1.03},
            {"trade_date": "2026-01-08", "portfolio_nav": 1.184, "benchmark_nav": 1.05},
        ],
        trades=[
            {
                "trade_date": "2026-01-02",
                "symbol": "600519.SH",
                "side": "BUY",
                "quantity": 100,
                "price": 1500.0,
                "fee": 45.0,
                "status": "FILLED",
            }
        ],
    )


def test_export_markdown_html_and_pdf_provenance_and_xss_safety() -> None:
    app_ver = APP_VERSION

    md = export_research_report(_sample_request("markdown"))
    md_text = md.content_bytes.decode("utf-8")
    assert md.filename.endswith(".md")
    assert f"v{app_ver}" in md_text
    assert "`qfq`" in md_text
    assert "`42`" in md_text
    assert "mdl_demo_001" in md_text
    assert "a" * 64 in md_text

    html_res = export_research_report(_sample_request("html", notes='<img src=x onerror="evil()">'))
    html_text = html_res.content_bytes.decode("utf-8")
    assert html_res.filename.endswith(".html")
    assert "<script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "&lt;img src=x onerror=&quot;evil()&quot;&gt;" in html_text
    assert "default-src 'none'" in html_text
    assert "backdrop-filter" not in html_text
    assert "<svg" in html_text and "<polyline" in html_text

    pdf_res = export_research_report(_sample_request("pdf"))
    assert pdf_res.filename.endswith(".pdf")
    assert pdf_res.content_bytes.startswith(b"%PDF-1.4")
    assert b"xref" in pdf_res.content_bytes
    assert b"%%EOF" in pdf_res.content_bytes
    assert b"write_epoch=42" in pdf_res.content_bytes
    assert b"adj_type=qfq" in pdf_res.content_bytes


def test_reports_export_http_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    market_api._storage_engine = None

    app = create_app()
    with TestClient(app) as client:
        for fmt, expected_ct in (
            ("markdown", "text/markdown"),
            ("html", "text/html"),
            ("pdf", "application/pdf"),
        ):
            r = client.post(
                "/api/v1/analysis/reports/export",
                json=_sample_request(fmt).model_dump(),
            )
            assert r.status_code == 200
            assert r.headers["content-type"].startswith(expected_ct)
            assert "X-Report-SHA256" in r.headers
            assert len(r.headers["X-Report-SHA256"]) == 64
            assert r.headers["X-App-Version"] == APP_VERSION

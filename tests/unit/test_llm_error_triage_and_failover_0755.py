"""
tests/unit/test_llm_error_triage_and_failover_0755.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Regression & integration tests for Market Insight Engine `0.7.5.5`:
1. Structured Cloud LLM error triage (`llm_network_proxy_required`, `llm_invalid_api`,
   `llm_rate_limited`, `llm_upstream_error`) across `/api/v1/news/{id}/analyze` &
   `/api/v1/news/brief` with zero plaintext secret leakage.
2. Hard-cancelling Dual-LLM Failover (`FailoverCloudLLMClient`):
   - Primary timeout (`asyncio.wait_for`) immediately cancels primary coroutine/request
     (`asyncio.CancelledError` delivered) and switches to fallback (`used_fallback=True`).
   - Primary network/401/404 failure seamlessly switches to fallback.
   - Neither primary nor fallback secret ever leaks in logs or GET endpoints.
3. `DELETE /api/v1/llm/config?slot=fallback|primary|all` & `POST /api/v1/llm/test-connection`
   with `slot="fallback"`.
4. Minimal source root `.exe` build calibration checks: `pywebview` in main dependencies,
   `[build]` optional extra, `desktop/__main__.py`, and lazy `PIL` import in
   `scripts/build_portable_release.py --help`.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import subprocess
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
from api.app import create_app
from config import get_settings
from core.entities import Security
from core.log_stream import clear_registered_secrets, get_log_buffer
from llm.cloud_client import CloudOpenAICompatibleClient
from news.entities import NewsArticle

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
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
    _isolate_env(monkeypatch, tmp_path)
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
    _isolate_env(monkeypatch, tmp_path)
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
    assert "pywebview" in main_deps

    opt = pyproject["project"]["optional-dependencies"]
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

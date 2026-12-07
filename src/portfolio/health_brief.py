"""
src/portfolio/health_brief.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
AI portfolio health brief synthesizer uniting:
1. Local private SQLite V10 holdings, exposure ratios, and concentration/price soft alerts;
2. Registered `0.6.x` quantitative return/interval forecasts (or fast statistical baseline);
3. Recent 24h authoritative news & cached `0.7.4` AI event judgments.

Privacy & Safety:
- Executes Cloud LLM inference through `0.7.5.5` `FailoverCloudLLMClient` (auto-failover + triage).
- Never emits raw holdings, quantities, or cash figures into system logs or diagnostics.
- Caches responses atomically under `.cache/portfolio_briefs/` to prevent repeat token charges.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from config.settings import Settings, get_settings
from core.entities import MarketBar, Timeframe
from core.market_profile import infer_listing_region
from core.security import validate_symbol
from llm.cloud_client import invoke_json_with_parse_retry
from models.entities import ModelScope
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode
from models.training_manager import predict_with_registered_model
from portfolio.engine import PortfolioLedgerEngine
from portfolio.entities import (
    PortfolioHealthBriefResponse,
    PortfolioHoldingBriefCard,
    PortfolioPositionView,
    PortfolioRiskAlertItem,
    PortfolioSummaryResponse,
)
from storage.composite_engine import CompositeStorageEngine

_COMPLIANCE_DISCLAIMERS: dict[str, str] = {
    "zh-CN": (
        "合规免责声明：本持仓健康简报由 AI 结合本机账本、量化模型输出与公开新闻整理，"
        "仅供参考，不构成任何证券买卖建议或投资收益承诺。"
    ),
    "zh-TW": (
        "合規免責聲明：本持倉健康簡報由 AI 結合本機帳本、量化模型輸出與公開新聞整理，"
        "僅供參考，不構成任何證券買賣建議或投資收益承諾。"
    ),
    "en-US": (
        "Compliance Disclaimer: This AI portfolio health brief synthesizes local ledger records, "
        "quantitative model outputs, and public news for informational purposes only. "
        "It does not constitute investment advice."
    ),
}


def get_compliance_disclaimer(language: str) -> str:
    """Return localized regulatory research disclaimer string."""
    return _COMPLIANCE_DISCLAIMERS.get(language, _COMPLIANCE_DISCLAIMERS["zh-CN"])


class _LLMHealthHoldingSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    symbol: str
    takeaway: str = Field(default="")
    risk_flags: list[str] = Field(default_factory=list)


class _LLMHealthBriefSchema(BaseModel):
    model_config = ConfigDict(extra="ignore")

    headline: str = Field(default="", min_length=1)
    health_level: Literal["healthy", "caution", "high_risk"] = "healthy"
    position_diagnosis: str = Field(default="", min_length=1)
    holding_cards: list[_LLMHealthHoldingSchema] = Field(default_factory=list)
    risk_highlights: list[str] = Field(default_factory=list)

    @field_validator("health_level", mode="before")
    @classmethod
    def _norm_health_level(cls, v: Any) -> str:
        low = str(v or "").strip().lower()
        return low if low in ("healthy", "caution", "high_risk") else "caution"

    @field_validator("risk_highlights", mode="before")
    @classmethod
    def _norm_str_list(cls, v: Any) -> list[str]:
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        if isinstance(v, str) and v.strip():
            return [v.strip()]
        return []


def _direction_from_return(pred_return: float) -> Literal["bullish", "bearish", "neutral"]:
    if pred_return >= 0.005:
        return "bullish"
    if pred_return <= -0.005:
        return "bearish"
    return "neutral"


def _write_json_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(prefix=".p_brief_", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    tmp = Path(raw_tmp)
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            with contextlib.suppress(OSError):
                tmp.unlink()


class PortfolioHealthBriefEngine:
    """Builds multi-dimensional AI health briefs grounded in local holdings, forecasts, and news."""

    async def _collect_symbol_forecast(
        self,
        *,
        storage: CompositeStorageEngine,
        symbol: str,
        language: str,
    ) -> tuple[Literal["bullish", "bearish", "neutral", "no_forecast_data"], str]:
        """Resolve latest quantitative prediction (`0.6.x`) without fabricating missing series."""
        now = datetime.now(UTC)
        start = now - timedelta(days=365 * 4)
        try:
            df = await storage.read_bars(
                symbol=symbol, timeframe=Timeframe.D1, start=start, end=now
            )
        except Exception:
            df = None

        if df is None or df.is_empty() or df.height < 50:
            no_msg = (
                "Insufficient local bars for forecast"
                if language == "en-US"
                else (
                    "本地行情不足，暫無量化預測"
                    if language == "zh-TW"
                    else "本地行情不足，暂无量化预测"
                )
            )
            return "no_forecast_data", no_msg

        rows = sorted(df.to_dicts(), key=lambda r: str(r.get("ts") or ""))[-400:]
        bars = [
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                ts=r["ts"],
                open=r["open"],
                high=r["high"],
                low=r["low"],
                close=r["close"],
                volume=r["volume"],
                amount=r["amount"],
                source_id=str(r.get("source_id") or "local_store"),
                checksum=str(r.get("checksum") or ""),
            )
            for r in rows
        ]

        with contextlib.suppress(Exception):
            reg_pred = await predict_with_registered_model(
                storage=storage,
                symbol=symbol,
                horizon=5,
                bars=bars,
                requested_model="lightgbm_quant_model",
            )
            if reg_pred is not None:
                pt = float(reg_pred.get("point_estimate") or 0.0)
                lo = float(reg_pred.get("lower_bound") or pt)
                hi = float(reg_pred.get("upper_bound") or pt)
                fam = str(
                    reg_pred.get("effective_family") or reg_pred.get("model_family") or "quant"
                )
                return (
                    _direction_from_return(pt),
                    f"5D {pt * 100:+.2f}% [{lo * 100:+.1f}%..{hi * 100:+.1f}%] ({fam})",
                )

        try:
            reg = ModelRegistry(artifacts_dir=get_settings().models_dir.resolve())
            pred = await asyncio.to_thread(
                reg.forecast,
                symbol=symbol,
                bars=bars,
                model_name="naive_drift_baseline",
                horizon=5,
                timeframe=Timeframe.D1,
                scope=ModelScope.PER_SYMBOL,
                threshold_mode=ThresholdMode.HORIZON_SCALED,
            )
            pt = float(pred.point_estimate)
            lo = float(pred.lower_bound)
            hi = float(pred.upper_bound)
            return (
                _direction_from_return(pt),
                f"5D {pt * 100:+.2f}% [{lo * 100:+.1f}%..{hi * 100:+.1f}%] (baseline)",
            )
        except Exception:
            no_msg = (
                "Forecast unavailable locally"
                if language == "en-US"
                else ("本地預測不可用" if language == "zh-TW" else "本地预测暂不可用")
            )
            return "no_forecast_data", no_msg

    async def _collect_symbol_news(
        self,
        *,
        storage: CompositeStorageEngine,
        symbol: str,
        since_iso: str,
    ) -> dict[str, Any]:
        """Fetch recent authoritative news & optional `0.7.4` AI judgment for `symbol`."""
        items, total = await storage.sqlite.query_news_items(
            symbols=[symbol],
            since=since_iso,
            limit=5,
            offset=0,
        )
        if not items:
            return {
                "count": 0,
                "latest_news_id": "",
                "top_title": None,
                "sentiment": None,
                "importance": None,
                "reaction_regime": None,
                "snippets": [],
            }
        top = items[0]
        sentiment = top.get("sentiment_polarity")
        importance = top.get("importance_level")
        reaction_regime: str | None = None
        if top.get("has_analysis"):
            with contextlib.suppress(Exception):
                ana = await storage.sqlite.get_news_analysis(str(top["news_id"]))
                if ana:
                    reaction_regime = (ana.get("price_reaction") or {}).get("reaction_regime")
        return {
            "count": int(total),
            "latest_news_id": str(top["news_id"]),
            "top_title": str(top["title"]),
            "sentiment": str(sentiment) if sentiment else None,
            "importance": str(importance) if importance else None,
            "reaction_regime": str(reaction_regime) if reaction_regime else None,
            "snippets": [
                {
                    "title": str(it["title"]),
                    "source": str(it["source_name"]),
                    "published_at": str(it["published_at"]),
                    "importance": it.get("importance_level"),
                    "sentiment": it.get("sentiment_polarity"),
                }
                for it in items[:3]
            ],
        }

    async def generate_brief(
        self,
        *,
        storage: CompositeStorageEngine,
        account_id: str | None = None,
        base_currency: str | None = None,
        hours: int = 24,
        force: bool = False,
        language: str = "zh-CN",
        settings: Settings | None = None,
    ) -> PortfolioHealthBriefResponse:
        """Synthesize cached or fresh Cloud AI portfolio health brief across 3 local pillars."""
        cfg = settings or get_settings()
        safe_hours = max(1, min(168, int(hours)))
        ledger = PortfolioLedgerEngine(storage)
        summary: PortfolioSummaryResponse = await ledger.get_summary(
            account_id=account_id,
            base_currency=cast(Any, base_currency),
        )

        # Build holding contexts cleanly in descending weight order (cap 15 positions)
        since_iso = (datetime.now(UTC) - timedelta(hours=safe_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        target_date = datetime.now(UTC).strftime("%Y-%m-%d")

        positions = summary.positions[:15]
        holding_contexts: list[dict[str, Any]] = []
        latest_news_ids: list[str] = []

        for pos in positions:
            f_dir, f_sum = await self._collect_symbol_forecast(
                storage=storage, symbol=pos.symbol, language=language
            )
            n_ctx = await self._collect_symbol_news(
                storage=storage, symbol=pos.symbol, since_iso=since_iso
            )
            if n_ctx["latest_news_id"]:
                latest_news_ids.append(n_ctx["latest_news_id"])
            holding_contexts.append(
                {
                    "pos": pos,
                    "forecast_direction": f_dir,
                    "forecast_summary": f_sum,
                    "news": n_ctx,
                }
            )

        # Cache key covers account scope, holding weights/pnl/alerts, news recency, date & locale
        fp_parts = [
            f"{ctx['pos'].symbol}:{ctx['pos'].quantity}:{ctx['pos'].weight_pct}:"
            f"{ctx['pos'].unrealized_pnl_pct}:{ctx['forecast_direction']}"
            for ctx in holding_contexts
        ]
        alerts_fp = ",".join(
            f"{a.alert_type}:{a.symbol or a.sector}:{a.actual_value}"
            for a in summary.risk_alerts
        )
        news_sig = ",".join(sorted(set(latest_news_ids))) or "none"
        digest_src = (
            f"{summary.scope}|{summary.account_id or 'ALL'}|{summary.base_currency}|"
            f"{summary.position_ratio_pct}|{'|'.join(fp_parts)}|{alerts_fp}|"
            f"{news_sig}|{target_date}|{safe_hours}|{language}"
        )
        cache_key = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:24]
        cache_path = cfg.cache_root / "portfolio_briefs" / f"{cache_key}.json"
        disclaimer = get_compliance_disclaimer(language)

        if not force and cache_path.is_file():
            with contextlib.suppress(Exception):
                raw = cache_path.read_text(encoding="utf-8")
                cached_obj = PortfolioHealthBriefResponse.model_validate_json(raw)
                return cached_obj.model_copy(
                    update={"cached": True, "tokens_used": 0, "compliance_disclaimer": disclaimer}
                )

        if summary.positions_count == 0:
            now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            empty_headline = (
                "No open stock positions yet (100% cash stance)."
                if language == "en-US"
                else (
                    "目前帳本尚無股票持倉（純現金觀望狀態）"
                    if language == "zh-TW"
                    else "当前账本暂无股票持仓（纯现金观望状态）"
                )
            )
            empty_diag = (
                f"Account scope holds available cash {summary.available_cash} "
                f"{summary.base_currency} with 0.00% equity allocation."
                if language == "en-US"
                else (
                    f"目前可用現金 {summary.available_cash} {summary.base_currency}，"
                    "股票倉位 0.00%。錄入第一筆買入流水即可開啟持倉健康診斷。"
                    if language == "zh-TW"
                    else (
                        f"当前可用现金 {summary.available_cash} {summary.base_currency}，"
                        "股票仓位 0.00%。录入首笔买入交易后即可生成三维健康诊断。"
                    )
                )
            )
            return PortfolioHealthBriefResponse(
                brief_id=f"pbrief_{cache_key}",
                scope=summary.scope,
                account_id=summary.account_id,
                base_currency=summary.base_currency,
                position_ratio_pct=summary.position_ratio_pct,
                positions_count=0,
                headline=empty_headline,
                health_level="healthy",
                position_diagnosis=empty_diag,
                holding_cards=[],
                risk_highlights=[a.message for a in summary.risk_alerts[:5]],
                cached=False,
                tokens_used=0,
                generated_at=now_iso,
                compliance_disclaimer=disclaimer,
            )

        from llm.secret_store import build_failover_llm_client

        client = build_failover_llm_client(settings=cfg)
        lang_hint = (
            "Traditional Chinese (zh-TW)"
            if language == "zh-TW"
            else ("English" if language == "en-US" else "Simplified Chinese (zh-CN)")
        )
        system_prompt = (
            f"You are a portfolio risk & health diagnostician writing in {lang_hint}. "
            "Synthesize the user's grounded position ratios, local quantitative 5D forecasts, "
            "soft concentration/price alerts, and 24h news without inventing prices or events. "
            "Respond strictly in JSON matching: "
            "{headline: string, health_level: 'healthy'|'caution'|'high_risk', "
            "position_diagnosis: string, "
            "holding_cards: [{symbol: string, takeaway: string, risk_flags: [string]}], "
            "risk_highlights: [string]}."
        )

        prompt_payload = {
            "scope": summary.scope,
            "base_currency": summary.base_currency,
            "position_ratio_pct": summary.position_ratio_pct,
            "available_cash_pct_approx": round(
                max(0.0, 100.0 - float(summary.position_ratio_pct or 0.0)), 2
            ),
            "unrealized_pnl_pct": summary.total_unrealized_pnl_pct,
            "today_estimated_pnl_pct": summary.today_estimated_pnl_pct,
            "risk_config": summary.risk_config.model_dump(),
            "triggered_risk_alerts": [a.model_dump() for a in summary.risk_alerts],
            "sector_allocation": [s.model_dump() for s in summary.sector_allocation[:6]],
            "market_allocation": [m.model_dump() for m in summary.market_allocation[:6]],
            "holdings": [
                {
                    "symbol": ctx["pos"].symbol,
                    "name": ctx["pos"].name,
                    "region": infer_listing_region(ctx["pos"].symbol),
                    "sector": ctx["pos"].sector,
                    "weight_pct": ctx["pos"].weight_pct,
                    "unrealized_pnl_pct": ctx["pos"].unrealized_pnl_pct,
                    "take_profit_price": ctx["pos"].take_profit_price,
                    "stop_loss_price": ctx["pos"].stop_loss_price,
                    "forecast_direction": ctx["forecast_direction"],
                    "forecast_summary": ctx["forecast_summary"],
                    "news_count_24h": ctx["news"]["count"],
                    "recent_news": ctx["news"]["snippets"],
                }
                for ctx in holding_contexts
            ],
        }
        user_prompt = json.dumps(prompt_payload, ensure_ascii=False)

        llm_resp, parsed = await invoke_json_with_parse_retry(
            client,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_cls=_LLMHealthBriefSchema,
            log_tag=f"portfolio_brief:{cache_key}",
        )

        by_symbol_llm: dict[str, _LLMHealthHoldingSchema] = {}
        for item in parsed.holding_cards:
            with contextlib.suppress(Exception):
                by_symbol_llm[validate_symbol(item.symbol.strip().upper())] = item

        # Merge grounded factual metrics with LLM takeaways deterministically
        alert_syms: dict[str, list[PortfolioRiskAlertItem]] = {}
        for al in summary.risk_alerts:
            if al.symbol:
                alert_syms.setdefault(al.symbol, []).append(al)

        merged_cards: list[PortfolioHoldingBriefCard] = []
        for ctx in holding_contexts:
            pos_item: PortfolioPositionView = ctx["pos"]
            n_ctx = ctx["news"]
            llm_card = by_symbol_llm.get(pos_item.symbol)
            flags: list[str] = [a.alert_type for a in alert_syms.get(pos_item.symbol, [])]
            if llm_card:
                for rf in llm_card.risk_flags:
                    if rf not in flags:
                        flags.append(rf)
            merged_cards.append(
                PortfolioHoldingBriefCard(
                    symbol=pos_item.symbol,
                    name=pos_item.name,
                    weight_pct=pos_item.weight_pct,
                    unrealized_pnl_pct=pos_item.unrealized_pnl_pct,
                    forecast_direction=ctx["forecast_direction"],
                    forecast_summary=ctx["forecast_summary"],
                    news_count_24h=int(n_ctx["count"]),
                    top_news_title=n_ctx["top_title"],
                    news_sentiment=n_ctx["sentiment"],
                    news_importance=n_ctx["importance"],
                    reaction_regime=n_ctx["reaction_regime"],
                    takeaway=(llm_card.takeaway if llm_card else ""),
                    risk_flags=flags[:4],
                )
            )

        tokens_used = int(
            llm_resp.total_tokens_reported
            if llm_resp.total_tokens_reported is not None
            else (llm_resp.prompt_tokens_est + llm_resp.completion_tokens_est)
        )
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = PortfolioHealthBriefResponse(
            brief_id=f"pbrief_{cache_key}",
            scope=summary.scope,
            account_id=summary.account_id,
            base_currency=summary.base_currency,
            position_ratio_pct=summary.position_ratio_pct,
            positions_count=summary.positions_count,
            headline=parsed.headline,
            health_level=parsed.health_level,
            position_diagnosis=parsed.position_diagnosis,
            holding_cards=merged_cards,
            risk_highlights=parsed.risk_highlights[:6],
            model_provider=llm_resp.provider_preset,
            model_name=llm_resp.model_name,
            used_fallback=llm_resp.used_fallback,
            failover_reason=llm_resp.failover_reason,
            primary_model_provider=llm_resp.primary_provider_preset,
            primary_model_name=llm_resp.primary_model_name,
            cached=False,
            tokens_used=tokens_used,
            generated_at=now_iso,
            compliance_disclaimer=disclaimer,
        )
        _write_json_atomic(cache_path, result.model_dump_json(indent=2))
        return result

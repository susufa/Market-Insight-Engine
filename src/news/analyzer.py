"""
src/news/analyzer.py
~~~~~~~~~~~~~~~~~~~~
Five-dimensional Cloud AI news analyzer, local OHLCV price-reaction extractor
(`T-1` / `T0` / `T+1` + 20-day volume ratio), anti-duplicate SQLite/file cache,
and watchlist daily brief generator for Market Insight Engine (`0.7.4`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel

from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError
from core.market_profile import get_market_profile
from core.security import validate_symbol
from llm.entities import LLMJsonResponse
from news.analyzer_schemas import (
    MajorNewsEventDay,
    MajorNewsEventItem,
    MajorNewsEventsResponse,
    NewsAnalysisResult,
    NewsBriefKeyEvent,
    NewsBriefLLMOutput,
    NewsBriefMover,
    NewsBriefResult,
    NewsLLMStructuredOutput,
    PricePointSnapshot,
    SymbolPriceReactionSnapshot,
)
from news.price_reaction import PriceReactionExtractor
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import SQLiteMetadataManager

if TYPE_CHECKING:
    from llm.cloud_client import FailoverCloudLLMClient

logger = logging.getLogger("news.analyzer")
_SchemaT = Any

CredibilityGrade = Literal["high", "medium", "low"]
ImportanceLevel = Literal["P0", "P1", "P2", "P3"]
SentimentPolarity = Literal["bullish", "neutral", "bearish"]
ReactionRegime = Literal[
    "priced_in",
    "capital_resonance",
    "divergence_warning",
    "pending_market",
]

_IMPORTANCE_RANK: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _parse_utc_datetime(raw: datetime | str) -> datetime:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    clean = str(raw or "").strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _exchange_close_hm(region: str) -> tuple[int, int]:
    profile = get_market_profile(region)
    times = re.findall(r"(\d{2}):(\d{2})", profile.trading_sessions)
    if times:
        hh, mm = times[-1]
        return int(hh), int(mm)
    return 15, 0


def _compute_volume_ratio(volumes: Sequence[float], idx: int) -> float | None:
    if idx < 0 or idx >= len(volumes):
        return None
    cur_vol = float(volumes[idx])
    if cur_vol < 0:
        return None
    start_idx = max(0, idx - 19)
    window = [float(v) for v in volumes[start_idx : idx + 1] if v is not None and float(v) > 0]
    if not window:
        return None
    ma20 = sum(window) / len(window)
    if ma20 <= 0:
        return None
    return round(cur_vol / ma20, 2)


def _row_to_analysis_result(
    row: dict[str, Any],
    *,
    cached: bool,
    tokens_used: int | None = None,
) -> NewsAnalysisResult:
    summary = row.get("summary") or {}
    reaction = row.get("price_reaction") or {}
    raw_snaps = reaction.get("symbol_snapshots") or []
    snapshots: list[SymbolPriceReactionSnapshot] = []
    for snap in raw_snaps:
        with contextlib.suppress(Exception):
            snapshots.append(SymbolPriceReactionSnapshot.model_validate(snap))

    raw_score = row.get("authenticity_score")
    score_val = float(raw_score) if raw_score is not None else 60.0
    if 0.0 < score_val <= 1.0:
        score_val = round(score_val * 100.0, 1)

    grade_raw = str(summary.get("credibility_grade") or "").strip().lower()
    if grade_raw not in ("high", "medium", "low"):
        grade_raw = "high" if score_val >= 75.0 else ("medium" if score_val >= 45.0 else "low")

    imp_raw = str(row.get("importance_level") or "P2").strip().upper()
    if imp_raw not in ("P0", "P1", "P2", "P3"):
        imp_raw = "P2"

    sent_raw = str(row.get("sentiment_polarity") or "neutral").strip().lower()
    if sent_raw not in ("bullish", "neutral", "bearish"):
        sent_raw = "neutral"

    regime_raw = str(reaction.get("reaction_regime") or "pending_market").strip().lower()
    if regime_raw not in ("priced_in", "capital_resonance", "divergence_warning", "pending_market"):
        regime_raw = "pending_market"

    resolved_tokens = (
        0
        if cached
        else int(tokens_used if tokens_used is not None else summary.get("tokens_used") or 0)
    )
    return NewsAnalysisResult(
        analysis_id=str(row["analysis_id"]),
        news_id=str(row["news_id"]),
        model_provider=str(row.get("model_provider") or ""),
        model_name=str(row.get("model_name") or ""),
        credibility_score=score_val,
        credibility_grade=cast(CredibilityGrade, grade_raw),
        credibility_rationale=str(summary.get("credibility_rationale") or ""),
        importance_level=cast(ImportanceLevel, imp_raw),
        event_type=str(summary.get("event_type") or "常规资讯"),
        sentiment=cast(SentimentPolarity, sent_raw),
        core_logic=str(summary.get("core_logic") or ""),
        risk_warnings=[str(x) for x in (summary.get("risk_warnings") or []) if str(x).strip()],
        affected_symbols=[
            str(x) for x in (summary.get("affected_symbols") or []) if str(x).strip()
        ],
        affected_sectors=[
            str(x) for x in (summary.get("affected_sectors") or []) if str(x).strip()
        ],
        reaction_regime=cast(ReactionRegime, regime_raw),
        reaction_summary=str(reaction.get("reaction_summary") or ""),
        symbol_snapshots=snapshots,
        cached=cached,
        tokens_used=resolved_tokens,
        latency_ms=float(summary.get("latency_ms") or 0.0),
        used_fallback=bool(summary.get("used_fallback", False)),
        failover_reason=(
            str(summary["failover_reason"])
            if summary.get("failover_reason")
            else None
        ),
        primary_model_provider=(
            str(summary["primary_model_provider"])
            if summary.get("primary_model_provider")
            else None
        ),
        primary_model_name=(
            str(summary["primary_model_name"])
            if summary.get("primary_model_name")
            else None
        ),
        created_at=str(row.get("created_at") or ""),
    )


async def _invoke_json_with_parse_retry(
    client: FailoverCloudLLMClient,
    *,
    system_prompt: str,
    user_prompt: str,
    schema_cls: type[BaseModel],
    log_tag: str,
) -> tuple[LLMJsonResponse, Any]:
    """Delegate JSON completion + parse retry cleanly to `llm.cloud_client`."""
    from llm.cloud_client import invoke_json_with_parse_retry

    return await invoke_json_with_parse_retry(
        client,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema_cls=schema_cls,
        log_tag=log_tag,
    )


class NewsAIAnalyzer:
    """
    Orchestrates structured 5-dimensional AI news verification, price-reaction
    alignment, anti-duplicate caching, and watchlist daily brief generation.
    """

    def __init__(self, reaction_extractor: PriceReactionExtractor | None = None) -> None:
        self._extractor = reaction_extractor or PriceReactionExtractor()

    async def get_cached_analysis(
        self,
        news_id: str,
        sqlite: SQLiteMetadataManager,
    ) -> NewsAnalysisResult | None:
        """Pure read-only SQLite lookup; never consumes cloud tokens."""
        row = await sqlite.get_news_analysis(news_id)
        if row is None:
            return None
        return _row_to_analysis_result(row, cached=True, tokens_used=0)

    async def _align_symbols_with_securities(
        self,
        candidates: Sequence[str],
        fallback_symbols: Sequence[str],
        sqlite: SQLiteMetadataManager,
    ) -> list[str]:
        """Validate predicted ticker codes against local SQLite `securities` table."""
        ordered: list[str] = []
        raw_pool = list(candidates) + list(fallback_symbols)
        for raw in raw_pool:
            token = str(raw or "").strip().upper()
            if not token:
                continue
            probe_list = [token]
            if "." not in token:
                probe_list.extend([f"{token}.US", f"{token}.SH", f"{token}.SZ", f"{token}.HK"])
            matched_sym: str | None = None
            for cand in probe_list:
                sec = await sqlite.get_security(cand)
                if sec is not None:
                    matched_sym = sec.symbol
                    break
            if matched_sym is not None and matched_sym not in ordered:
                ordered.append(matched_sym)
            elif token in fallback_symbols and token not in ordered:
                ordered.append(token)
        return ordered[:8]

    async def analyze_article(
        self,
        article: dict[str, Any],
        storage: CompositeStorageEngine | None,
        *,
        sqlite: SQLiteMetadataManager,
        force: bool = False,
        settings: Settings | None = None,
    ) -> NewsAnalysisResult:
        """
        Return cached analysis (`cached=True, tokens_used=0`) when `force=False` and a record
        exists in `news_analyses`; otherwise extract real local `T-1/T0/T+1` snapshots,
        call `CloudOpenAICompatibleClient.complete_json()`, persist and return.
        """
        news_id = str(article.get("news_id") or "").strip()
        if not news_id:
            raise InvalidRequestError("news_id is required for AI analysis.")

        if not force:
            cached = await self.get_cached_analysis(news_id, sqlite)
            if cached is not None:
                return cached

        from llm.secret_store import build_failover_llm_client

        cfg = settings or get_settings()
        client = build_failover_llm_client(settings=cfg)

        related_symbols = [str(s).strip().upper() for s in (article.get("related_symbols") or [])]
        snapshots = await self._extractor.extract(
            related_symbols=related_symbols,
            published_at=str(article.get("published_at") or datetime.now(UTC).isoformat()),
            storage=storage,
        )
        any_price_data = any(s.data_available for s in snapshots)

        system_prompt = (
            "你是一位资深卖方金融与量化事件驱动研究总监。请严格基于提供的新闻原文元数据、"
            "信源层级（source_tier）与本地真实提取的 T-1/T0/T+1 量价快照进行五维结构化研判。\n"
            "【铁律】\n"
            "1. 严禁编造或猜测未提供的任何股价、涨跌幅或成交量数据。\n"
            "2. 若所有标均显示 `data_available=false` 或本地行情为空，`reaction_regime` 必须输出 "
            '`"pending_market"`，且 `reaction_summary` 必须明确写明「尚无本地行情/待验证」。\n'
            "3. 返回严格 JSON 对象，必须包含以下字段：\n"
            "- credibility_score (0~100 数值)\n"
            '- credibility_grade ("high" | "medium" | "low")\n'
            "- credibility_rationale (真实性判据简述)\n"
            '- importance_level ("P0" | "P1" | "P2" | "P3"：P0重大政策/黑天鹅/业绩，'
            "P1核心财报/重大签约/监管，P2一般跟踪，P3噪音)\n"
            '- event_type ("业绩" | "政策" | "监管" | "技术突破" | "并购" | "宏观" | "常规资讯")\n'
            '- sentiment ("bullish" | "neutral" | "bearish")\n'
            "- core_logic (一句话因果传导逻辑)\n"
            "- risk_warnings (字符串数组，1-3条)\n"
            "- affected_symbols (标准代码数组，如 NVDA.US, 600519.SH)\n"
            "- affected_sectors (行业标签数组)\n"
            '- reaction_regime ("priced_in" | "capital_resonance" | '
            '"divergence_warning" | "pending_market")\n'
            "- reaction_summary (结合真实涨跌幅与20日量比的客观印证结论)"
        )
        user_payload = {
            "news_id": news_id,
            "title": str(article.get("title") or ""),
            "summary": str(article.get("summary") or "")[:2000],
            "source_name": str(article.get("source_name") or ""),
            "source_tier": str(article.get("source_tier") or ""),
            "category": str(article.get("category") or ""),
            "published_at": str(article.get("published_at") or ""),
            "related_symbols": related_symbols,
            "any_local_price_data_available": any_price_data,
            "price_snapshots": [s.model_dump() for s in snapshots],
        }
        user_prompt = json.dumps(user_payload, ensure_ascii=False, indent=2)

        llm_resp, parsed = await _invoke_json_with_parse_retry(
            client,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_cls=NewsLLMStructuredOutput,
            log_tag=news_id,
        )

        if not any_price_data:
            parsed.reaction_regime = "pending_market"
            if "尚无" not in parsed.reaction_summary and "待验证" not in parsed.reaction_summary:
                parsed.reaction_summary = (
                    f"尚无本地行情/待验证。{parsed.reaction_summary}".strip()
                )

        aligned_symbols = await self._align_symbols_with_securities(
            parsed.affected_symbols,
            related_symbols,
            sqlite,
        )
        tokens_used = int(
            llm_resp.total_tokens_reported
            if llm_resp.total_tokens_reported is not None
            else (llm_resp.prompt_tokens_est + llm_resp.completion_tokens_est)
        )
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        analysis_id = f"anl_{news_id}"

        persist_payload = {
            "analysis_id": analysis_id,
            "news_id": news_id,
            "model_provider": llm_resp.provider_preset,
            "model_name": llm_resp.model_name,
            "authenticity_score": parsed.credibility_score,
            "importance_level": parsed.importance_level,
            "sentiment_polarity": parsed.sentiment,
            "price_reaction": {
                "reaction_regime": parsed.reaction_regime,
                "reaction_summary": parsed.reaction_summary,
                "symbol_snapshots": [s.model_dump() for s in snapshots],
            },
            "summary": {
                "credibility_grade": parsed.credibility_grade,
                "credibility_rationale": parsed.credibility_rationale,
                "event_type": parsed.event_type,
                "core_logic": parsed.core_logic,
                "risk_warnings": parsed.risk_warnings,
                "affected_symbols": aligned_symbols,
                "affected_sectors": parsed.affected_sectors,
                "tokens_used": tokens_used,
                "latency_ms": llm_resp.latency_ms,
                "used_fallback": llm_resp.used_fallback,
                "failover_reason": llm_resp.failover_reason,
                "primary_model_provider": llm_resp.primary_provider_preset,
                "primary_model_name": llm_resp.primary_model_name,
            },
            "created_at": now_iso,
        }
        await sqlite.upsert_news_analysis(persist_payload)

        return NewsAnalysisResult(
            analysis_id=analysis_id,
            news_id=news_id,
            model_provider=llm_resp.provider_preset,
            model_name=llm_resp.model_name,
            credibility_score=parsed.credibility_score,
            credibility_grade=parsed.credibility_grade,
            credibility_rationale=parsed.credibility_rationale,
            importance_level=parsed.importance_level,
            event_type=parsed.event_type,
            sentiment=parsed.sentiment,
            core_logic=parsed.core_logic,
            risk_warnings=parsed.risk_warnings,
            affected_symbols=aligned_symbols,
            affected_sectors=parsed.affected_sectors,
            reaction_regime=parsed.reaction_regime,
            reaction_summary=parsed.reaction_summary,
            symbol_snapshots=snapshots,
            cached=False,
            tokens_used=tokens_used,
            latency_ms=llm_resp.latency_ms,
            used_fallback=llm_resp.used_fallback,
            failover_reason=llm_resp.failover_reason,
            primary_model_provider=llm_resp.primary_provider_preset,
            primary_model_name=llm_resp.primary_model_name,
            created_at=now_iso,
        )

    @staticmethod
    def _brief_cache_path(cache_key: str, settings: Settings | None = None) -> Path:
        cfg = settings or get_settings()
        return cfg.cache_root / "news_briefs" / f"{cache_key}.json"

    @staticmethod
    def _write_json_atomic(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_tmp = tempfile.mkstemp(prefix=".brief_", suffix=".tmp", dir=str(path.parent))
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

    async def generate_brief(
        self,
        *,
        symbols: list[str] | None = None,
        hours: int = 24,
        force: bool = False,
        language: str = "zh-CN",
        sqlite: SQLiteMetadataManager,
        settings: Settings | None = None,
    ) -> NewsBriefResult:
        """
        Summarize recent local news items for `symbols` (or market-wide if omitted)
        into a daily briefing card, cached by `(symbols_hash, date, hours, latest_news_id)`.
        """
        cfg = settings or get_settings()
        safe_hours = max(1, min(168, int(hours)))
        norm_symbols = sorted(
            {
                validate_symbol(s.strip().upper())
                for s in (symbols or [])
                if isinstance(s, str) and s.strip()
            }
        )
        since_iso = (datetime.now(UTC) - timedelta(hours=safe_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items, _total = await sqlite.query_news_items(
            symbols=norm_symbols if norm_symbols else None,
            since=since_iso,
            limit=40,
            offset=0,
        )
        # Keep strict if user specifically passed symbols so watchlist stays truthful.
        target_date = datetime.now(UTC).strftime("%Y-%m-%d")
        latest_news_id = str(items[0]["news_id"]) if items else "empty"
        sym_sig = ",".join(norm_symbols) if norm_symbols else "ALL"
        digest_src = f"{sym_sig}|{target_date}|{safe_hours}|{latest_news_id}|{language}"
        cache_key = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:24]
        cache_path = self._brief_cache_path(cache_key, settings=cfg)

        if not force and cache_path.is_file():
            with contextlib.suppress(Exception):
                raw = cache_path.read_text(encoding="utf-8")
                cached_obj = NewsBriefResult.model_validate_json(raw)
                return cached_obj.model_copy(update={"cached": True, "tokens_used": 0})

        if not items:
            now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            return NewsBriefResult(
                brief_id=f"brief_{cache_key}",
                target_date=target_date,
                hours=safe_hours,
                symbols=norm_symbols,
                news_count=0,
                latest_news_id=latest_news_id,
                headline_summary="选定时间窗内暂无已入库的新闻快讯，请先同步最新资讯或放宽标的筛选范围。",
                overall_sentiment="neutral",
                key_events=[],
                movers_to_watch=[],
                risk_warnings=[],
                cached=False,
                tokens_used=0,
                created_at=now_iso,
            )

        from llm.secret_store import build_failover_llm_client

        client = build_failover_llm_client(settings=cfg)
        lang_hint = (
            "Traditional Chinese (zh-TW)"
            if language == "zh-TW"
            else ("English" if language == "en-US" else "Simplified Chinese (zh-CN)")
        )
        system_prompt = (
            f"You are an institutional strategist writing a concise daily brief in {lang_hint}. "
            "Respond strictly with JSON matching: "
            "{headline_summary: string, overall_sentiment: 'bullish'|'neutral'|'bearish', "
            "key_events: [{title, importance_level: 'P0'|'P1'|'P2'|'P3', "
            "sentiment, related_symbols, takeaway}], "
            "movers_to_watch: [{symbol, reason}], risk_warnings: [string]}. "
            "Do not invent any prices or numbers not present in the news snippets."
        )
        compact_news = [
            {
                "news_id": it["news_id"],
                "title": it["title"],
                "summary": str(it.get("summary") or "")[:360],
                "source_name": it["source_name"],
                "category": it["category"],
                "published_at": it["published_at"],
                "related_symbols": it.get("related_symbols") or [],
            }
            for it in items[:25]
        ]
        user_prompt = json.dumps(
            {
                "target_date": target_date,
                "window_hours": safe_hours,
                "focus_symbols": norm_symbols,
                "items": compact_news,
            },
            ensure_ascii=False,
        )

        llm_resp, parsed_brief = await _invoke_json_with_parse_retry(
            client,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_cls=NewsBriefLLMOutput,
            log_tag=f"brief:{cache_key}",
        )

        tokens_used = int(
            llm_resp.total_tokens_reported
            if llm_resp.total_tokens_reported is not None
            else (llm_resp.prompt_tokens_est + llm_resp.completion_tokens_est)
        )
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = NewsBriefResult(
            brief_id=f"brief_{cache_key}",
            target_date=target_date,
            hours=safe_hours,
            symbols=norm_symbols,
            news_count=len(items),
            latest_news_id=latest_news_id,
            model_provider=llm_resp.provider_preset,
            model_name=llm_resp.model_name,
            headline_summary=parsed_brief.headline_summary,
            overall_sentiment=parsed_brief.overall_sentiment,
            key_events=parsed_brief.key_events[:6],
            movers_to_watch=parsed_brief.movers_to_watch[:6],
            risk_warnings=parsed_brief.risk_warnings[:5],
            cached=False,
            tokens_used=tokens_used,
            used_fallback=llm_resp.used_fallback,
            failover_reason=llm_resp.failover_reason,
            primary_model_provider=llm_resp.primary_provider_preset,
            primary_model_name=llm_resp.primary_model_name,
            created_at=now_iso,
        )
        self._write_json_atomic(cache_path, result.model_dump_json(indent=2))
        return result

    async def list_major_events(
        self,
        *,
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        min_importance: ImportanceLevel = "P1",
        sqlite: SQLiteMetadataManager,
    ) -> MajorNewsEventsResponse:
        """Aggregate `P0`..`min_importance` analyzed news items by exchange `trade_date`."""
        clean_sym = validate_symbol(symbol.strip().upper())
        raw_events = await sqlite.list_major_news_events(
            symbol=clean_sym,
            start_date=start_date,
            end_date=end_date,
            min_importance=min_importance,
        )
        grouped: dict[str, list[MajorNewsEventItem]] = {}
        for ev in raw_events:
            item = MajorNewsEventItem(
                news_id=str(ev["news_id"]),
                title=str(ev["title"]),
                source_name=str(ev["source_name"]),
                published_at=str(ev["published_at"]),
                trade_date=str(ev["trade_date"]),
                importance_level=ev["importance_level"],
                credibility_score=float(ev["credibility_score"]),
                sentiment=ev["sentiment"],
                reaction_regime=ev["reaction_regime"],
            )
            grouped.setdefault(item.trade_date, []).append(item)

        days: list[MajorNewsEventDay] = []
        for td in sorted(grouped.keys()):
            day_events = sorted(
                grouped[td],
                key=lambda x: (_IMPORTANCE_RANK.get(x.importance_level, 9), x.published_at),
            )
            highest = min(day_events, key=lambda x: _IMPORTANCE_RANK.get(x.importance_level, 9))
            pos = sum(1 for e in day_events if e.sentiment == "bullish")
            neg = sum(1 for e in day_events if e.sentiment == "bearish")
            dom_sent: SentimentPolarity = (
                "bullish" if pos > neg else ("bearish" if neg > pos else "neutral")
            )
            days.append(
                MajorNewsEventDay(
                    trade_date=td,
                    highest_importance=highest.importance_level,
                    dominant_sentiment=dom_sent,
                    event_count=len(day_events),
                    events=day_events,
                )
            )

        return MajorNewsEventsResponse(
            symbol=clean_sym,
            min_importance=min_importance,
            days=days,
            total_events=sum(d.event_count for d in days),
        )

__all__ = [
    "MajorNewsEventDay",
    "MajorNewsEventItem",
    "MajorNewsEventsResponse",
    "NewsAIAnalyzer",
    "NewsAnalysisResult",
    "NewsBriefKeyEvent",
    "NewsBriefLLMOutput",
    "NewsBriefMover",
    "NewsBriefResult",
    "NewsLLMStructuredOutput",
    "PricePointSnapshot",
    "PriceReactionExtractor",
    "SymbolPriceReactionSnapshot",
]

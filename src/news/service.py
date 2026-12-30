"""
src/news/service.py
~~~~~~~~~~~~~~~~~~~
High-level orchestration service connecting authoritative news providers, local
API key vault, SQLite V8 knowledge base, entity linker, and automatic pruning.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError
from core.log_stream import register_sensitive_secret, sanitize_log_text
from news.analyzer import (
    ImportanceLevel,
    MajorNewsEventsResponse,
    NewsAIAnalyzer,
    NewsAnalysisResult,
    NewsBriefResult,
)
from news.entities import (
    NewsArticle,
    NewsCategory,
    NewsSyncResult,
    ProviderSyncSummary,
)
from news.governance import (
    SymbolMentionLinker,
    assert_authoritative_provider,
    validate_news_article,
)
from news.providers import (
    AIHotNewsProvider,
    AlphaVantageNewsProvider,
    AuthoritativeFeedProvider,
    BaseNewsProvider,
    ChineseFinanceWireProvider,
    FinnhubNewsProvider,
    MarketauxNewsProvider,
    redact_url_secrets,
)
from news.secret_store import (
    NewsProviderPublicView,
    build_provider_public_view,
    list_news_provider_views,
    resolve_news_retention_days,
    resolve_provider_api_key,
    update_news_provider_config,
)
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import SQLiteMetadataManager

logger = logging.getLogger("news.service")


def create_default_news_providers() -> dict[str, BaseNewsProvider]:
    """Instantiate all registered authoritative direct news provider adapters."""
    providers: tuple[BaseNewsProvider, ...] = (
        FinnhubNewsProvider(),
        AlphaVantageNewsProvider(),
        MarketauxNewsProvider(),
        ChineseFinanceWireProvider(),
        AuthoritativeFeedProvider(),
        AIHotNewsProvider(),
    )
    return {p.provider_id: p for p in providers}


class NewsService:
    """Authoritative news ingestion, local secret store, AI analysis & SQLite V8 query facade."""

    def __init__(
        self,
        sqlite: SQLiteMetadataManager,
        *,
        storage: CompositeStorageEngine | None = None,
        settings: Settings | None = None,
        providers: dict[str, BaseNewsProvider] | None = None,
        analyzer: NewsAIAnalyzer | None = None,
    ) -> None:
        self._sqlite = sqlite
        self._storage = storage
        self._settings = settings or get_settings()
        self._providers = providers if providers is not None else create_default_news_providers()
        self._analyzer = analyzer or NewsAIAnalyzer()

    def list_providers(self) -> list[NewsProviderPublicView]:
        """List all authoritative providers with sanitized key status metadata."""
        return list_news_provider_views(self._settings)

    def update_provider(
        self,
        provider_id: str,
        *,
        enabled: bool | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        enabled_subfeeds: list[str] | None = None,
    ) -> NewsProviderPublicView:
        """Persist local enablement/API key for an approved authoritative source."""
        return update_news_provider_config(
            provider_id,
            enabled=enabled,
            api_key=api_key,
            clear_api_key=clear_api_key,
            enabled_subfeeds=enabled_subfeeds,
            settings=self._settings,
        )

    async def _build_symbol_linker(self) -> SymbolMentionLinker:
        extra_aliases: dict[str, str] = {}
        try:
            extra_aliases = await self._sqlite.load_symbol_alias_map()
        except Exception as exc:
            logger.debug("Falling back to built-in catalog seed aliases: %s", exc)
        return SymbolMentionLinker(extra_aliases=extra_aliases, include_builtin_seed=True)

    async def sync_news(
        self,
        *,
        categories: Sequence[NewsCategory] | None = None,
        symbols: Sequence[str] | None = None,
        provider_ids: Sequence[str] | None = None,
        since: datetime | None = None,
        limit_per_provider: int = 40,
        auto_prune: bool = True,
        max_concurrency: int = 4,
        overall_timeout_seconds: float = 25.0,
    ) -> NewsSyncResult:
        """
        Pull authoritative news concurrently across enabled providers with bounded
        concurrency and an overall timeout cap, deduplicate & store into SQLite.
        """
        requested_pids: list[str]
        if provider_ids:
            requested_pids = [assert_authoritative_provider(pid) for pid in provider_ids]
        else:
            requested_pids = list(self._providers.keys())

        cat_list = list(categories) if categories else None
        sym_list = [s.strip().upper() for s in symbols if s.strip()] if symbols else None
        safe_limit = max(1, min(100, int(limit_per_provider)))
        linker = await self._build_symbol_linker()
        sync_semaphore = asyncio.Semaphore(max(1, int(max_concurrency)))

        async def _run_provider(pid: str) -> tuple[ProviderSyncSummary, list[NewsArticle]]:
            adapter = self._providers.get(pid)
            if adapter is None:
                return (
                    ProviderSyncSummary(
                        provider_id=pid,
                        display_name=pid,
                        status="skipped",
                        fetched=0,
                        error="Adapter unavailable.",
                    ),
                    [],
                )

            pub_view = build_provider_public_view(pid, settings=self._settings)
            if not pub_view.enabled:
                return (
                    ProviderSyncSummary(
                        provider_id=pid,
                        display_name=adapter.display_name,
                        status="skipped",
                        fetched=0,
                        error="Provider is disabled.",
                    ),
                    [],
                )

            plain_key: str | None = None
            if adapter.requires_api_key:
                plain_key, _ = resolve_provider_api_key(pid, settings=self._settings)
                if not plain_key:
                    return (
                        ProviderSyncSummary(
                            provider_id=pid,
                            display_name=adapter.display_name,
                            status="skipped",
                            fetched=0,
                            error="API key not configured locally.",
                        ),
                        [],
                    )

            try:
                async with sync_semaphore:
                    kwargs: dict[str, Any] = {
                        "symbols": sym_list,
                        "categories": cat_list,
                        "since": since,
                        "limit": safe_limit,
                        "api_key": plain_key,
                        "proxy_url": self._settings.proxy_url,
                        "linker": linker,
                    }
                    if isinstance(adapter, AuthoritativeFeedProvider) and pub_view.enabled_subfeeds:
                        kwargs["enabled_subfeeds"] = pub_view.enabled_subfeeds
                    fetched = await adapter.fetch_news(**kwargs)
                    validated = [validate_news_article(art) for art in fetched]
                return (
                    ProviderSyncSummary(
                        provider_id=pid,
                        display_name=adapter.display_name,
                        status="ok",
                        fetched=len(validated),
                        error=None,
                    ),
                    validated,
                )
            except Exception as exc:
                safe_err = redact_url_secrets(str(exc))
                if plain_key:
                    safe_err = safe_err.replace(plain_key, "***REDACTED***")
                logger.warning("Authoritative news provider '%s' failed: %s", pid, safe_err)
                return (
                    ProviderSyncSummary(
                        provider_id=pid,
                        display_name=adapter.display_name,
                        status="error",
                        fetched=0,
                        error=safe_err[:240],
                    ),
                    [],
                )

        tasks_by_pid = {
            pid: asyncio.create_task(_run_provider(pid)) for pid in requested_pids
        }
        batch_results: list[tuple[ProviderSyncSummary, list[NewsArticle]]] = []
        if tasks_by_pid:
            done, pending = await asyncio.wait(
                tasks_by_pid.values(),
                timeout=max(0.1, float(overall_timeout_seconds)),
            )
            for p_task in pending:
                p_task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for pid, task_obj in tasks_by_pid.items():
                if task_obj in done and not task_obj.cancelled():
                    try:
                        batch_results.append(task_obj.result())
                        continue
                    except Exception as exc:
                        err_text = str(exc) or type(exc).__name__
                        adapter = self._providers.get(pid)
                        batch_results.append(
                            (
                                ProviderSyncSummary(
                                    provider_id=pid,
                                    display_name=adapter.display_name if adapter else pid,
                                    status="error",
                                    fetched=0,
                                    error=err_text[:240],
                                ),
                                [],
                            )
                        )
                        continue
                adapter = self._providers.get(pid)
                batch_results.append(
                    (
                        ProviderSyncSummary(
                            provider_id=pid,
                            display_name=adapter.display_name if adapter else pid,
                            status="error",
                            fetched=0,
                            error=f"News sync timed out after {overall_timeout_seconds:.1f}s.",
                        ),
                        [],
                    )
                )

        summaries: list[ProviderSyncSummary] = []
        all_articles: list[NewsArticle] = []
        for summary, articles in batch_results:
            summaries.append(summary)
            all_articles.extend(articles)

        inserted, deduplicated = await self._sqlite.upsert_news_items(all_articles)
        if inserted > 0:
            try:
                from alerts.engine import get_alert_engine  # noqa: PLC0415
                from api.v1.market import get_storage  # noqa: PLC0415

                storage = await get_storage()
                syms = sorted(
                    {
                        str(s).strip().upper()
                        for art in all_articles
                        for s in (getattr(art, "related_symbols", None) or ())
                        if str(s).strip()
                    }
                )
                await get_alert_engine(storage).evaluate_for_symbols(syms or None)
            except Exception as alert_err:
                logger.debug("Skipping post-news alert check: %s", alert_err)
        pruned = 0
        if auto_prune:
            pruned = await self._sqlite.prune_expired_news(
                resolve_news_retention_days(self._settings)
            )

        return NewsSyncResult(
            fetched=len(all_articles),
            inserted=inserted,
            deduplicated=deduplicated,
            pruned=pruned,
            providers=summaries,
            synced_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    async def query_items(
        self,
        *,
        symbol: str | None = None,
        symbols: list[str] | None = None,
        category: str | None = None,
        since: str | None = None,
        until: str | None = None,
        q: str | None = None,
        source_tier: str | None = None,
        provider_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search persisted SQLite V8 `news_items` with sanitized filters."""
        if provider_id is not None and provider_id.strip():
            assert_authoritative_provider(provider_id.strip())
        if category is not None and category.strip():
            clean_cat = category.strip().lower()
            if clean_cat not in ("finance", "ai", "geopolitics"):
                raise InvalidRequestError(
                    "Invalid category: expected one of finance, ai, geopolitics."
                )
            category = clean_cat

        items, total = await self._sqlite.query_news_items(
            symbol=symbol,
            symbols=symbols,
            category=category,
            since=since,
            until=until,
            q=q,
            source_tier=source_tier,
            provider_id=provider_id,
            limit=limit,
            offset=offset,
        )
        return {
            "total": total,
            "limit": max(1, min(200, int(limit))),
            "offset": max(0, int(offset)),
            "items": items,
        }

    async def prune_items(self, retention_days: int | None = None) -> dict[str, Any]:
        """Prune expired news items older than `retention_days` (default from Settings)."""
        days = (
            max(1, int(retention_days))
            if retention_days is not None
            else resolve_news_retention_days(self._settings)
        )
        deleted = await self._sqlite.prune_expired_news(days)
        stats = await self._sqlite.get_news_stats()
        return {
            "status": "ok",
            "retention_days": days,
            "pruned": deleted,
            "remaining_total": stats["total_count"],
        }

    async def get_status(self) -> dict[str, Any]:
        """Return knowledge store stats + enabled authoritative provider count."""
        stats = await self._sqlite.get_news_stats()
        views = self.list_providers()
        enabled_count = sum(1 for v in views if v.enabled)
        ready_count = sum(
            1 for v in views if v.enabled and (not v.requires_api_key or v.has_api_key)
        )
        return {
            **stats,
            "enabled_providers_count": enabled_count,
            "ready_providers_count": ready_count,
            "retention_days": resolve_news_retention_days(self._settings),
        }

    async def get_cached_analysis(self, news_id: str) -> NewsAnalysisResult | None:
        """Pure read-only lookup for cached 5-dim analysis in SQLite `news_analyses`."""
        return await self._analyzer.get_cached_analysis(news_id, self._sqlite)

    async def get_item_by_id(self, news_id: str) -> dict[str, Any] | None:
        """Fetch a single persisted news item by ID."""
        return await self._sqlite.get_news_item_by_id(news_id)

    async def analyze_item(
        self,
        news_id: str,
        *,
        force: bool = False,
    ) -> NewsAnalysisResult | None:
        """
        Analyze a persisted news item with Cloud LLM + local T-1/T0/T+1 price reaction.
        Returns `None` when `news_id` does not exist. Reuses cached SQLite analysis
        when `force=False`.
        """
        article = await self._sqlite.get_news_item_by_id(news_id)
        if article is None:
            return None
        return await self._analyzer.analyze_article(
            article,
            self._storage,
            sqlite=self._sqlite,
            force=force,
            settings=self._settings,
        )

    async def generate_brief(
        self,
        *,
        symbols: list[str] | None = None,
        hours: int = 24,
        force: bool = False,
        language: str = "zh-CN",
    ) -> NewsBriefResult:
        """Generate or return cached daily watchlist news brief."""
        return await self._analyzer.generate_brief(
            symbols=symbols,
            hours=hours,
            force=force,
            language=language,
            sqlite=self._sqlite,
            settings=self._settings,
        )

    async def list_major_events(
        self,
        *,
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        min_importance: ImportanceLevel = "P1",
    ) -> MajorNewsEventsResponse:
        """List major analyzed news events grouped by exchange trade date for K-line markers."""
        return await self._analyzer.list_major_events(
            symbol=symbol,
            start_date=start_date,
            end_date=end_date,
            min_importance=min_importance,
            sqlite=self._sqlite,
        )

    async def search_hybrid(
        self,
        *,
        q: str,
        mode: str = "hybrid",
        symbol: str | None = None,
        category: str | None = None,
        event_type: str | None = None,
        sentiment: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Run exact FTS5, offline semantic vector, or RRF hybrid news search."""
        from news.semantic_search import SearchMode, get_news_semantic_index_manager  # noqa: PLC0415

        clean_mode = str(mode or "hybrid").strip().lower()
        if clean_mode not in ("exact", "hybrid", "semantic"):
            raise InvalidRequestError(
                "Invalid search mode: expected one of exact, hybrid, semantic."
            )
        if category is not None and category.strip():
            clean_cat = category.strip().lower()
            if clean_cat not in ("finance", "ai", "geopolitics"):
                raise InvalidRequestError(
                    "Invalid category: expected one of finance, ai, geopolitics."
                )
            category = clean_cat

        mgr = get_news_semantic_index_manager(self._sqlite.db_path)
        mode_typed: SearchMode = clean_mode  # type: ignore[assignment]
        return await mgr.search(
            self._sqlite,
            q=q,
            mode=mode_typed,
            symbol=symbol,
            category=category,
            event_type=event_type,
            sentiment=sentiment,
            since=since,
            until=until,
            limit=limit,
            offset=offset,
        )

    async def rebuild_semantic_index(self, *, force: bool = True) -> dict[str, Any]:
        """Synchronize offline semantic vector matrix with SQLite `news_items`."""
        from news.semantic_search import get_news_semantic_index_manager  # noqa: PLC0415

        mgr = get_news_semantic_index_manager(self._sqlite.db_path)
        snap = await mgr.ensure_index(self._sqlite, force=force)
        return {
            "status": "completed",
            "backend": snap.backend_name,
            "indexed_count": len(snap.docs),
            "dimensions": snap.dimensions,
            "vocab_size": snap.vocab_size,
            "last_indexed_at": snap.built_at,
        }

    async def test_source(
        self,
        provider_id: str,
        *,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """
        Probe connectivity for an approved authoritative news source using a draft
        or locally saved API key, rejecting generic search engines cleanly.
        """
        clean_id = assert_authoritative_provider(provider_id)
        adapter = self._providers.get(clean_id)
        if adapter is None:
            return {
                "ok": False,
                "provider_id": clean_id,
                "latency_ms": 0.0,
                "sample_count": 0,
                "message": f"News adapter '{clean_id}' is unavailable.",
            }

        draft = str(api_key or "").strip()
        if draft and not draft.startswith("***"):
            register_sensitive_secret(draft)
            effective_key: str | None = draft
        elif adapter.requires_api_key:
            effective_key, _ = resolve_provider_api_key(clean_id, settings=self._settings)
        else:
            effective_key = None

        if adapter.requires_api_key and not effective_key:
            return {
                "ok": False,
                "provider_id": clean_id,
                "latency_ms": 0.0,
                "sample_count": 0,
                "message": "API key is not configured.",
            }

        started = time.perf_counter()
        try:
            items = await adapter.fetch_news(
                limit=5,
                api_key=effective_key,
                proxy_url=self._settings.proxy_url,
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "ok": True,
                "provider_id": clean_id,
                "latency_ms": elapsed_ms,
                "sample_count": len(items),
                "message": f"Connected cleanly ({len(items)} sample articles fetched).",
            }
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            safe_err = sanitize_log_text(redact_url_secrets(str(exc)))
            if effective_key and effective_key in safe_err:
                safe_err = safe_err.replace(effective_key, "***REDACTED***")
            return {
                "ok": False,
                "provider_id": clean_id,
                "latency_ms": elapsed_ms,
                "sample_count": 0,
                "message": safe_err[:240],
            }

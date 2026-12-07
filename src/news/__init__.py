"""
src/news/__init__.py
~~~~~~~~~~~~~~~~~~~~
Authoritative direct news ingestion, governance, local SQLite knowledge store,
and secret management for Market Insight Engine (`0.7.1`).
"""

from __future__ import annotations

from news.analyzer import (
    MajorNewsEventsResponse,
    NewsAIAnalyzer,
    NewsAnalysisResult,
    NewsBriefResult,
    PriceReactionExtractor,
)
from news.entities import (
    NewsArticle,
    NewsCategory,
    NewsSyncResult,
    ProviderSyncSummary,
    SourceTier,
    compute_url_hash,
)
from news.governance import (
    AUTHORITATIVE_FEED_SOURCES,
    AUTHORITATIVE_PROVIDER_IDS,
    AUTHORITATIVE_PROVIDER_SPECS,
    SymbolMentionLinker,
    assert_authoritative_provider,
    is_blocked_search_engine,
    validate_news_article,
)
from news.secret_store import (
    NewsProviderPublicView,
    get_news_providers_config_path,
    list_news_provider_views,
    mask_secret,
    resolve_provider_api_key,
    update_news_provider_config,
)

__all__ = [
    "AUTHORITATIVE_FEED_SOURCES",
    "AUTHORITATIVE_PROVIDER_IDS",
    "AUTHORITATIVE_PROVIDER_SPECS",
    "MajorNewsEventsResponse",
    "NewsAIAnalyzer",
    "NewsAnalysisResult",
    "NewsArticle",
    "NewsBriefResult",
    "NewsCategory",
    "NewsProviderPublicView",
    "NewsSyncResult",
    "PriceReactionExtractor",
    "ProviderSyncSummary",
    "SourceTier",
    "SymbolMentionLinker",
    "assert_authoritative_provider",
    "compute_url_hash",
    "get_news_providers_config_path",
    "is_blocked_search_engine",
    "list_news_provider_views",
    "mask_secret",
    "resolve_provider_api_key",
    "update_news_provider_config",
    "validate_news_article",
]

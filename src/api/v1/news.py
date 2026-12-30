"""
src/api/v1/news.py
~~~~~~~~~~~~~~~~~~
Authoritative direct news ingestion & local SQLite knowledge store REST endpoints
(`0.7.1`).

Endpoints:
- GET  /api/v1/news/providers              : List curated authoritative sources (masked keys only)
- PUT  /api/v1/news/providers/{provider_id}: Enable/disable or store/clear local API key
- POST /api/v1/news/sync                   : On-demand fetch, normalize, deduplicate & store
- GET  /api/v1/news/items                  : Filter & paginate persisted SQLite V8 news_items
- POST /api/v1/news/prune                  : Manually prune expired news items (> retention_days)
- GET  /api/v1/news/status                 : Knowledge store counts, freshness & readiness
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.auth import require_auth  # noqa: F401
from api.rate_limit import rate_limit_heavy, rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from config import get_settings
from llm.entities import LLMGatewayPublicView
from llm.secret_store import get_public_llm_gateway_config
from news.analyzer import (
    ImportanceLevel,
    MajorNewsEventsResponse,
    NewsAnalysisResult,
    NewsBriefResult,
)
from news.entities import NewsCategory, NewsSyncResult
from news.event_study import (
    EventStudyResponse,
    EventStudySamplesResponse,
    MatrixMode,
    WindowKey,
    get_event_study_samples,
    run_event_study,
)
from news.macro_calendar import (
    DEFAULT_CALENDAR_TZ,
    query_macro_calendar,
    refresh_macro_calendar,
)
from news.secret_store import (
    NewsProviderPublicView,
    resolve_news_retention_days,
    update_news_retention_days,
)
from news.semantic_search import SearchMode, get_news_semantic_index_manager
from news.service import NewsService

logger = logging.getLogger(__name__)
_REBUILD_TASKS: set[asyncio.Task[Any]] = set()
_REBUILD_LOCK = asyncio.Lock()

router = APIRouter(
    prefix="/news",
    tags=["Authoritative News"],
    dependencies=[Depends(require_auth)],
)


class NewsProviderUpdateRequest(BaseModel):
    """Payload to update enablement, local API key, or subfeed toggles."""

    enabled: bool | None = None
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    enabled_subfeeds: list[str] | None = None


class NewsProvidersResponse(BaseModel):
    """Redacted list of approved authoritative direct news sources."""

    providers: list[NewsProviderPublicView]


class NewsSyncRequest(BaseModel):
    """Optional scope filters when triggering on-demand news ingestion."""

    categories: list[NewsCategory] | None = None
    symbols: list[str] | None = None
    provider_ids: list[str] | None = None
    since: datetime | None = None
    limit_per_provider: int = Field(default=40, ge=1, le=100)
    auto_prune: bool = True


class NewsPruneRequest(BaseModel):
    """Optional retention days override for manual news pruning."""

    retention_days: int | None = Field(default=None, ge=1, le=3650)


class NewsProviderBulkUpdateItem(NewsProviderUpdateRequest):
    """Single provider entry inside bulk `PUT /api/v1/news/config`."""

    provider_id: str = Field(..., max_length=64)


class NewsConfigUpdateRequest(BaseModel):
    """Unified update request for news providers and retention window."""

    providers: list[NewsProviderBulkUpdateItem] | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)


class NewsConfigResponse(BaseModel):
    """Unified sanitized configuration view of news sources + cloud LLM gateway."""

    providers: list[NewsProviderPublicView]
    retention_days: int
    llm_gateway: LLMGatewayPublicView
    has_authoritative_news_ready: bool
    has_keyed_news_ready: bool
    has_cloud_llm_ready: bool
    onboarding_required: bool


class NewsSourceTestRequest(BaseModel):
    """Connectivity test request for an approved authoritative news source."""

    provider_id: str = Field(..., max_length=64)
    api_key: str | None = Field(default=None, max_length=512)


class NewsSourceTestResponse(BaseModel):
    """Connectivity test result for an authoritative news source."""

    ok: bool
    provider_id: str
    latency_ms: float
    sample_count: int
    message: str


class NewsAnalyzeRequest(BaseModel):
    """Trigger structured 5-dim AI analysis (defaults to zero-cost SQLite cache hit)."""

    force: bool = False


class NewsAnalysisLookupResponse(BaseModel):
    """Pure read-only lookup wrapper for `GET /api/v1/news/{news_id}/analysis`."""

    news_id: str
    has_analysis: bool
    analysis: NewsAnalysisResult | None = None


class NewsBriefRequest(BaseModel):
    """Generate or fetch cached watchlist/market daily news brief."""

    symbols: list[str] | None = None
    hours: int = Field(default=24, ge=1, le=168)
    force: bool = False
    language: str = Field(default="zh-CN", max_length=16)


async def get_news_service() -> NewsService:
    """Resolve `NewsService` bound to active CompositeStorageEngine & Settings."""
    storage = await get_storage()
    return NewsService(storage.sqlite, storage=storage, settings=get_settings())


@router.get(
    "/providers",
    response_model=NewsProvidersResponse,
    dependencies=[Depends(rate_limit_read)],
)
def list_news_providers(
    service: NewsService = Depends(get_news_service),
) -> NewsProvidersResponse:
    """List authoritative news sources with masked credential indicators (`***4f8a`)."""
    return NewsProvidersResponse(providers=service.list_providers())


@router.put(
    "/providers/{provider_id}",
    response_model=NewsProviderPublicView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def configure_news_provider(
    provider_id: str,
    body: NewsProviderUpdateRequest,
    service: NewsService = Depends(get_news_service),
) -> NewsProviderPublicView:
    """Configure enablement or save/clear local API key for an approved source."""
    return service.update_provider(
        provider_id,
        enabled=body.enabled,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
        enabled_subfeeds=body.enabled_subfeeds,
    )


@router.post(
    "/sync",
    response_model=NewsSyncResult,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def sync_authoritative_news(
    body: NewsSyncRequest | None = None,
    service: NewsService = Depends(get_news_service),
) -> NewsSyncResult:
    """Fetch authoritative direct news, deduplicate by URL SHA-256, and store to SQLite."""
    req = body or NewsSyncRequest()
    return await service.sync_news(
        categories=req.categories,
        symbols=req.symbols,
        provider_ids=req.provider_ids,
        since=req.since,
        limit_per_provider=req.limit_per_provider,
        auto_prune=req.auto_prune,
    )


def _validate_optional_iso8601(value: str | None, field_name: str) -> str | None:
    """Validate optional ISO-8601 date/datetime query parameter, raising HTTP 422 if invalid."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    norm = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        datetime.fromisoformat(norm)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid ISO-8601 date/datetime for '{field_name}': {value!r}",
        ) from exc
    return text


@router.get(
    "/items",
    dependencies=[Depends(rate_limit_read)],
)
async def list_news_items(
    symbol: str | None = Query(default=None, max_length=32),
    symbols: str | None = Query(default=None, max_length=1024),
    category: str | None = Query(default=None, max_length=32),
    since: str | None = Query(default=None, max_length=64),
    until: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=120),
    source_tier: str | None = Query(default=None, max_length=32),
    provider_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: NewsService = Depends(get_news_service),
) -> dict[str, Any]:
    """Query locally indexed authoritative news with symbol/symbols/topic/date/tier filtering."""
    valid_since = _validate_optional_iso8601(since, "since")
    valid_until = _validate_optional_iso8601(until, "until")
    parsed_symbols: list[str] | None = None
    if symbols is not None:
        parsed_symbols = [part.strip().upper() for part in symbols.split(",") if part.strip()]
    return await service.query_items(
        symbol=symbol,
        symbols=parsed_symbols,
        category=category,
        since=valid_since,
        until=valid_until,
        q=q,
        source_tier=source_tier,
        provider_id=provider_id,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/prune",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def prune_news_items(
    body: NewsPruneRequest | None = None,
    service: NewsService = Depends(get_news_service),
) -> dict[str, Any]:
    """Delete expired local news records and cascade-clean stale analyses."""
    req = body or NewsPruneRequest()
    return await service.prune_items(retention_days=req.retention_days)


@router.get(
    "/status",
    dependencies=[Depends(rate_limit_read)],
)
async def get_news_status(
    service: NewsService = Depends(get_news_service),
) -> dict[str, Any]:
    """Return local news store counts, topic breakdown, and enabled source readiness."""
    return await service.get_status()


def _build_news_config_response(service: NewsService) -> NewsConfigResponse:
    settings = get_settings()
    providers = service.list_providers()
    llm_gateway = get_public_llm_gateway_config(settings)
    has_auth_news = any(
        p.enabled and (not p.requires_api_key or p.has_api_key) for p in providers
    )
    has_keyed_news = any(
        p.enabled and p.requires_api_key and p.has_api_key for p in providers
    )
    has_cloud_llm = bool(
        (llm_gateway.enabled and llm_gateway.has_api_key)
        or (llm_gateway.fallback_enabled and llm_gateway.fallback_has_api_key)
    )
    onboarding_required = not (has_auth_news and has_cloud_llm)
    return NewsConfigResponse(
        providers=providers,
        retention_days=resolve_news_retention_days(settings),
        llm_gateway=llm_gateway,
        has_authoritative_news_ready=has_auth_news,
        has_keyed_news_ready=has_keyed_news,
        has_cloud_llm_ready=has_cloud_llm,
        onboarding_required=onboarding_required,
    )


@router.get(
    "/config",
    response_model=NewsConfigResponse,
    dependencies=[Depends(rate_limit_read)],
)
def get_news_config(
    service: NewsService = Depends(get_news_service),
) -> NewsConfigResponse:
    """Return unified masked news sources + cloud LLM gateway + onboarding readiness."""
    return _build_news_config_response(service)


@router.put(
    "/config",
    response_model=NewsConfigResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def put_news_config(
    body: NewsConfigUpdateRequest,
    service: NewsService = Depends(get_news_service),
) -> NewsConfigResponse:
    """Batch-update authoritative news providers & retention window locally."""
    settings = get_settings()
    if body.providers:
        for item in body.providers:
            service.update_provider(
                item.provider_id,
                enabled=item.enabled,
                api_key=item.api_key,
                clear_api_key=item.clear_api_key,
                enabled_subfeeds=item.enabled_subfeeds,
            )
    if body.retention_days is not None:
        update_news_retention_days(body.retention_days, settings=settings)

    return _build_news_config_response(service)


@router.post(
    "/test-source",
    response_model=NewsSourceTestResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def test_news_source(
    body: NewsSourceTestRequest,
    service: NewsService = Depends(get_news_service),
) -> NewsSourceTestResponse:
    """Test connectivity to a specific authoritative news provider cleanly."""
    res = await service.test_source(body.provider_id, api_key=body.api_key)
    return NewsSourceTestResponse(**res)


@router.get(
    "/events",
    response_model=MajorNewsEventsResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def list_news_events(
    symbol: str = Query(..., min_length=1, max_length=32),
    start_date: str | None = Query(default=None, max_length=16),
    end_date: str | None = Query(default=None, max_length=16),
    min_importance: ImportanceLevel = Query(default="P1"),
    service: NewsService = Depends(get_news_service),
) -> MajorNewsEventsResponse:
    """List analyzed major (`P0`/`P1`/...) news events aggregated by exchange trade date."""
    return await service.list_major_events(
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        min_importance=min_importance,
    )


@router.post(
    "/brief",
    response_model=NewsBriefResult,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def create_news_brief(
    body: NewsBriefRequest | None = None,
    service: NewsService = Depends(get_news_service),
) -> NewsBriefResult:
    """Generate or return cached watchlist/market daily briefing summary."""
    req = body or NewsBriefRequest()
    return await service.generate_brief(
        symbols=req.symbols,
        hours=req.hours,
        force=req.force,
        language=req.language,
    )


@router.get(
    "/search",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def search_news_hybrid(
    q: str = Query(default="", max_length=200),
    mode: SearchMode = Query(default="hybrid"),
    symbol: str | None = Query(default=None, max_length=32),
    category: str | None = Query(default=None, max_length=32),
    event_type: str | None = Query(default=None, max_length=64),
    sentiment: str | None = Query(default=None, max_length=32),
    start_date: str | None = Query(default=None, max_length=64),
    end_date: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: NewsService = Depends(get_news_service),
) -> dict[str, Any]:
    """Search news via exact FTS5, offline semantic vector, or RRF hybrid ranking."""
    since_iso = _validate_optional_iso8601(start_date, "start_date")
    until_iso = _validate_optional_iso8601(end_date, "end_date")
    return await service.search_hybrid(
        q=q,
        mode=mode,
        symbol=symbol,
        category=category,
        event_type=event_type,
        sentiment=sentiment,
        since=since_iso,
        until=until_iso,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/semantic-index/rebuild",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def rebuild_news_semantic_index(
    wait: bool = Query(
        default=False,
        description="Await completion if true; async background if false",
    ),
    service: NewsService = Depends(get_news_service),
) -> dict[str, Any]:
    """Trigger incremental/full offline semantic index rebuild without blocking loop."""
    if wait:
        return await service.rebuild_semantic_index(force=True)

    storage = await get_storage()
    mgr = get_news_semantic_index_manager(storage.sqlite.db_path)

    if _REBUILD_LOCK.locked():
        return {"status": "already_running", **mgr.current_status()}

    async def _bg() -> None:
        async with _REBUILD_LOCK:
            try:
                await mgr.ensure_index(storage.sqlite, force=True)
            except Exception as exc:
                logger.warning("Background news semantic index rebuild failed: %s", exc)

    task = asyncio.create_task(_bg())
    _REBUILD_TASKS.add(task)
    task.add_done_callback(_REBUILD_TASKS.discard)
    status = mgr.current_status()
    return {"status": "scheduled", **status}


@router.get(
    "/event-study",
    response_model=EventStudyResponse,
    dependencies=[Depends(rate_limit_heavy), Depends(require_auth)],
)
async def get_news_event_study(
    start_date: str | None = Query(default=None, max_length=64),
    end_date: str | None = Query(default=None, max_length=64),
    symbol: str | None = Query(default=None, max_length=32),
    event_type: str | None = Query(default=None, max_length=64),
    sentiment: str | None = Query(default=None, max_length=32),
    benchmark: str | None = Query(default=None, max_length=24),
    matrix_mode: MatrixMode = Query(default="sector_mcap"),
    matrix_window: WindowKey = Query(default="t_plus_1"),
) -> EventStudyResponse:
    """Compute `T-1..T+5` CAR event study statistics and 2D sector/mcap heatmap."""
    storage = await get_storage()
    valid_start = _validate_optional_iso8601(start_date, "start_date")
    valid_end = _validate_optional_iso8601(end_date, "end_date")
    return await run_event_study(
        storage,
        symbol=symbol,
        sentiment=sentiment,
        start_date=valid_start,
        end_date=valid_end,
        event_type=event_type,
        benchmark=benchmark,
        matrix_mode=matrix_mode,
        matrix_window=matrix_window,
    )


@router.get(
    "/event-study/samples",
    response_model=EventStudySamplesResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_news_event_study_samples(
    event_type: str | None = Query(default=None, max_length=64),
    sector: str | None = Query(default=None, max_length=64),
    mcap_bucket: str | None = Query(default=None, max_length=32),
    sentiment: str | None = Query(default=None, max_length=32),
    window: WindowKey = Query(default="t_plus_1"),
    start_date: str | None = Query(default=None, max_length=64),
    end_date: str | None = Query(default=None, max_length=64),
    symbol: str | None = Query(default=None, max_length=32),
    benchmark: str | None = Query(default=None, max_length=24),
    limit: int = Query(default=50, ge=1, le=200),
) -> EventStudySamplesResponse:
    """Return drilldown event samples & `T-3..T+5` OHLCV price reaction curves."""
    storage = await get_storage()
    valid_start = _validate_optional_iso8601(start_date, "start_date")
    valid_end = _validate_optional_iso8601(end_date, "end_date")
    return await get_event_study_samples(
        storage,
        event_type=event_type,
        sector=sector,
        mcap_bucket=mcap_bucket,
        sentiment=sentiment,
        window=window,
        start_date=valid_start,
        end_date=valid_end,
        symbol=symbol,
        benchmark=benchmark,
        limit=limit,
    )


class MacroCalendarEventItem(BaseModel):
    event_key: str
    category: str
    title: str
    country_or_market: str = "US"
    symbol: str | None = None
    event_date: str
    event_time_utc: str
    timezone: str = DEFAULT_CALENDAR_TZ
    local_date: str
    local_time: str
    local_datetime: str
    importance: str = "medium"
    actual: str | None = None
    forecast: str | None = None
    previous: str | None = None
    source: str = "seed"
    notes: str = ""


class MacroCalendarResponse(BaseModel):
    timezone: str
    total: int
    items: list[MacroCalendarEventItem] = Field(default_factory=list)


class MacroCalendarRefreshResponse(BaseModel):
    status: str
    upserted_count: int


@router.get(
    "/calendar",
    response_model=MacroCalendarResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def list_macro_calendar(
    start_date: str | None = Query(default=None, max_length=32),
    end_date: str | None = Query(default=None, max_length=32),
    symbol: str | None = Query(default=None, max_length=32),
    symbols: str | None = Query(default=None, max_length=512),
    category: str | None = Query(default=None, max_length=32),
    importance: str | None = Query(default=None, max_length=16),
    watchlist_only: bool = Query(default=False),
    tz: str = Query(default=DEFAULT_CALENDAR_TZ, max_length=64),
    limit: int = Query(default=200, ge=1, le=500),
) -> MacroCalendarResponse:
    """Return macro economic & earnings calendar localized accurately from UTC."""
    storage = await get_storage()
    sym_list = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
    items = await query_macro_calendar(
        storage.sqlite,
        start_date=start_date,
        end_date=end_date,
        symbol=symbol,
        symbols=sym_list,
        category=category,
        importance=importance,
        watchlist_only=watchlist_only,
        tz=tz,
        limit=limit,
    )
    resolved_tz = str(items[0]["timezone"]) if items else (tz.strip() or DEFAULT_CALENDAR_TZ)
    return MacroCalendarResponse(
        timezone=resolved_tz,
        total=len(items),
        items=[MacroCalendarEventItem.model_validate(it) for it in items],
    )


@router.post(
    "/calendar/refresh",
    response_model=MacroCalendarRefreshResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def post_refresh_macro_calendar() -> MacroCalendarRefreshResponse:
    """Idempotently refresh baseline macro & earnings calendar events."""
    storage = await get_storage()
    res = await refresh_macro_calendar(storage.sqlite)
    return MacroCalendarRefreshResponse.model_validate(res)


@router.get(
    "/{news_id}/analysis",
    response_model=NewsAnalysisLookupResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_news_item_analysis(
    news_id: str,
    service: NewsService = Depends(get_news_service),
) -> NewsAnalysisLookupResponse:
    """Pure read-only lookup for cached AI analysis (never calls cloud LLM)."""
    item = await service.get_item_by_id(news_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"News item '{news_id}' not found.")
    analysis = await service.get_cached_analysis(news_id)
    return NewsAnalysisLookupResponse(
        news_id=news_id,
        has_analysis=analysis is not None,
        analysis=analysis,
    )


@router.post(
    "/{news_id}/analyze",
    response_model=NewsAnalysisResult,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def analyze_news_item(
    news_id: str,
    body: NewsAnalyzeRequest | None = None,
    service: NewsService = Depends(get_news_service),
) -> NewsAnalysisResult:
    """
    Run 5-dim Cloud LLM + local price-reaction analysis for `news_id`.
    Returns cached SQLite record with `cached=true, tokens_used=0` unless `force=true`.
    """
    req = body or NewsAnalyzeRequest()
    result = await service.analyze_item(news_id, force=req.force)
    if result is None:
        raise HTTPException(status_code=404, detail=f"News item '{news_id}' not found.")
    return result

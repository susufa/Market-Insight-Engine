"""
src/api/v1/market_securities.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Market profile, security catalog search/resolve/register, and FX reference routes.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response

from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market_common import (
    FxRatesResponse,
    MarketProfilesResponse,
    MarketProfileSummary,
    OnlineSecurityCandidate,
    OnlineSecurityResolveResponse,
    RegionCatalogSyncRequest,
    RegionCatalogSyncResponse,
    RegionCountsResponse,
    SecuritiesResponse,
    SecurityRegisterRequest,
    SecurityRegisterResponse,
    _facade_settings,
    _facade_storage,
    _matches_etag,
    _resolve_effective_proxy,
)
from core.entities import (
    AssetType,
    ListingStatus,
    Market,
    Security,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)
from core.exceptions import InvalidRequestError
from core.fx_service import get_fx_service
from core.market_profile import (
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    is_index_symbol,
    list_market_profiles,
    normalize_symbol,
)
from core.security import validate_symbol

logger = logging.getLogger(__name__)

router = APIRouter()


def _parse_region_filters(region: list[str] | None) -> list[str]:
    """Normalize comma-separated or repeated `?region=` filters."""
    if not region:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in region:
        for part in str(item).split(","):
            code = part.strip().upper()
            if not code or code in seen:
                continue
            get_market_profile(code)
            seen.add(code)
            out.append(code)
    return out


@router.get("/profiles", response_model=MarketProfilesResponse)
def get_market_profiles() -> MarketProfilesResponse:
    """Return global MarketProfile metadata for all supported listing regions."""
    profiles = [
        MarketProfileSummary(
            region=p.region,
            name_zh_cn=p.name_zh_cn,
            name_zh_tw=p.name_zh_tw,
            name_en=p.name_en,
            currency=p.currency,
            currency_symbol=p.currency_symbol,
            timezone=p.timezone,
            default_color_scheme=p.default_color_scheme,
            exchanges=list(p.exchanges),
            suffixes=list(p.suffixes),
            trading_sessions=p.trading_sessions,
            price_limit_rule=p.price_limit_rule,
            live_supported=p.live_supported,
        )
        for p in list_market_profiles()
    ]
    return MarketProfilesResponse(total=len(profiles), profiles=profiles)


@router.get("/securities/counts", response_model=RegionCountsResponse)
async def get_securities_region_counts() -> RegionCountsResponse:
    """Return exact SQLite security counts grouped by region (CN, HK, TW, JP, KR, US)."""
    storage = await _facade_storage()
    allow_seed = _facade_settings().env != "test" and (
        "pytest" not in sys.modules or os.getenv("MIE_AUTO_SEED_CATALOG") == "1"
    )
    await storage.sqlite.ensure_catalog_bootstrapped(allow_seed=allow_seed, min_threshold=50)
    counts = await storage.sqlite.get_region_counts()
    return RegionCountsResponse(total=sum(counts.values()), region_counts=counts)


@router.get("/securities", response_model=SecuritiesResponse)
async def list_securities(
    request: Request,
    response: Response,
    market: Market | None = Query(
        default=None, description="Filter by market (CN_A, CN_HK, INDEX, US)"
    ),
    region: list[str] | None = Query(
        default=None,
        description="Filter by region(s): CN, HK, TW, JP, KR, US (CSV or repeated)",
    ),
    search: str | None = Query(
        default=None, max_length=64, description="Search keyword in symbol or name"
    ),
    q: str | None = Query(
        default=None, max_length=64, description="Alias for search keyword in symbol or name"
    ),
    limit: int = Query(default=50, ge=1, le=50000),
    offset: int = Query(default=0, ge=0, le=50000),
) -> Any:
    """Retrieve filtered listed securities with pagination and full SQLite region counts."""
    storage = await _facade_storage()
    allow_seed = _facade_settings().env != "test" and (
        "pytest" not in sys.modules or os.getenv("MIE_AUTO_SEED_CATALOG") == "1"
    )
    await storage.sqlite.ensure_catalog_bootstrapped(allow_seed=allow_seed, min_threshold=50)

    region_filters = _parse_region_filters(region)
    effective_search = search if search is not None else q
    stripped_search: str | None = None
    fts_expr: str | None = None
    if effective_search is not None:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in effective_search):
            raise InvalidRequestError("Search query contains illegal control characters.")
        stripped_search = effective_search.strip() or None
        if stripped_search:
            build_fts = getattr(storage.sqlite, "build_fts5_match_expr", None)
            fts_expr = build_fts(stripped_search) if callable(build_fts) else None

    epoch = int(getattr(storage, "write_epoch", 0))
    epoch_cache = getattr(storage, "epoch_cache", None)
    mkt_s = market.value if market else ""
    reg_s = ",".join(region_filters)
    count_key = f"{mkt_s}|{reg_s}|{effective_search or ''}"
    cached_total: int | None = None
    if epoch_cache is not None:
        hit_cnt, cached_cnt = epoch_cache.get(epoch, "securities_count", count_key)
        if hit_cnt and isinstance(cached_cnt, int):
            cached_total = cached_cnt

    items, total = await storage.sqlite.search_securities_paginated(
        market=market,
        region_filters=region_filters,
        search_text=stripped_search,
        fts_expr=fts_expr,
        limit=limit,
        offset=offset,
        cached_total=cached_total,
    )
    if cached_total is None and epoch_cache is not None:
        epoch_cache.set(epoch, "securities_count", count_key, total)

    region_counts = await storage.sqlite.get_region_counts()
    epoch = int(getattr(storage, "write_epoch", 0))
    digest_src = "|".join(
        [
            str(epoch),
            str(total),
            str(sorted(region_counts.items())),
            ",".join(f"{it.symbol}:{it.name}" for it in items),
        ]
    )
    etag = f'W/"sec-{epoch}-{hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]}"'
    if _matches_etag(request, etag):
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-cache"
    return SecuritiesResponse(total=total, items=items, region_counts=region_counts)


@router.post(
    "/securities/sync-catalog",
    response_model=RegionCatalogSyncResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def sync_regional_security_catalog(
    req: RegionCatalogSyncRequest,
) -> RegionCatalogSyncResponse:
    """Sync full-exchange directory (`US` NASDAQ/SEC, `TW` TWSE/TPEx, `CN` AKShare/Seed)."""
    storage = await _facade_storage()
    if req.region == "CN":
        from api.v1.acquisition import get_task_manager  # noqa: PLC0415

        mgr = await get_task_manager()
        res = await mgr.service.sync_securities(market=Market.CN_A)
        cn_rows = await storage.sqlite.list_all_securities(regions=["CN"])
        return RegionCatalogSyncResponse(
            region="CN",
            synced_count=int(res.get("synced_count", 0)),
            total_in_region=len(cn_rows),
            source=str(res.get("source", "akshare")),
            synced_at=datetime.now(UTC).isoformat(),
        )

    from acquisition.global_catalog import sync_region_exchange_catalog  # noqa: PLC0415

    res = await sync_region_exchange_catalog(
        req.region,
        storage,
        proxy_url=_resolve_effective_proxy(),
    )
    return RegionCatalogSyncResponse(**res)


@router.get(
    "/securities/resolve",
    response_model=OnlineSecurityResolveResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def resolve_online_securities(
    q: str = Query(..., min_length=1, max_length=64, description="Ticker or company keyword"),
    limit: int = Query(default=12, ge=1, le=25),
) -> OnlineSecurityResolveResponse:
    """Search remote global exchanges (`YahooFinanceProvider`) and match local DB state."""
    clean_q = q.strip()
    if not clean_q or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean_q):
        raise InvalidRequestError("Query contains empty or illegal characters.")

    storage = await _facade_storage()
    existing_all = await storage.sqlite.list_all_securities()
    local_symbols = {str(r["symbol"]).upper().strip() for r in existing_all}

    candidates: list[dict[str, Any]] = []
    source_used = "yahoo_search"
    try:
        from acquisition.providers.yahoo_provider import YahooFinanceProvider  # noqa: PLC0415

        yahoo = YahooFinanceProvider(
            max_retries=1,
            request_timeout=12.0,
            proxy_url=_resolve_effective_proxy(),
        )
        candidates = await yahoo.search_securities(clean_q, max_results=limit)
    except Exception as exc:
        logger.warning(
            "Online security resolve failed for %r (%s); falling back to local.", clean_q, exc
        )
        source_used = "local_fallback"

    merged: dict[str, OnlineSecurityCandidate] = {}
    for row in candidates:
        sym = str(row["symbol"]).upper().strip()
        merged[sym] = OnlineSecurityCandidate(
            symbol=sym,
            name=str(row.get("name") or sym),
            en_name=str(row.get("en_name") or ""),
            region=row["region"],
            exchange=str(row.get("exchange") or infer_exchange_code(sym)),
            currency=str(row.get("currency") or "USD"),
            market=Market(str(row.get("market") or "US")),
            asset_type=str(row.get("asset_type") or "stock"),
            quote_type=str(row.get("quote_type") or "EQUITY"),
            in_local_catalog=sym in local_symbols,
        )

    low_q = clean_q.lower()
    for sec in existing_all:
        if len(merged) >= limit:
            break
        sym = str(sec["symbol"]).upper().strip()
        if sym in merged:
            continue
        blob = " ".join(
            [
                sym.lower(),
                str(sec.get("name") or "").lower(),
                str(sec.get("en_name") or "").lower(),
                str(sec.get("pinyin_initials") or "").lower(),
            ]
        )
        if low_q in blob:
            reg = infer_listing_region(sym, sec.get("market"))
            merged[sym] = OnlineSecurityCandidate(
                symbol=sym,
                name=str(sec.get("name") or sym),
                en_name=str(sec.get("en_name") or ""),
                region=reg,
                exchange=str(sec.get("exchange") or infer_exchange_code(sym)),
                currency=str(sec.get("currency") or get_market_profile(reg).currency),
                market=Market(str(sec.get("market") or "US")),
                asset_type=str(sec.get("asset_type") or "stock"),
                quote_type="INDEX" if sec.get("asset_type") == "index" else "EQUITY",
                in_local_catalog=True,
            )

    out_items = list(merged.values())[:limit]
    return OnlineSecurityResolveResponse(
        query=clean_q,
        total=len(out_items),
        items=out_items,
        source=source_used,
    )


@router.post(
    "/securities/register",
    response_model=SecurityRegisterResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def register_custom_security(
    req: SecurityRegisterRequest,
) -> SecurityRegisterResponse:
    """Validate and idempotently persist an online-discovered global security into SQLite."""
    from storage.parquet_manager import infer_market_from_symbol  # noqa: PLC0415

    canonical = normalize_symbol(req.symbol, default_region=req.region)
    canonical = validate_symbol(canonical)
    storage = await _facade_storage()
    existing = await storage.sqlite.get_security(canonical)

    region = req.region or infer_listing_region(canonical)
    profile = get_market_profile(region)
    exchange = (req.exchange or "").strip() or infer_exchange_code(canonical)
    currency = (req.currency or "").strip().upper() or profile.currency
    market = infer_market_from_symbol(canonical)
    asset_type = req.asset_type or (
        AssetType.INDEX if is_index_symbol(canonical) else AssetType.STOCK
    )
    disp_name = (req.name or "").strip() or (existing.name if existing else canonical)
    en_name = (req.en_name or "").strip() or (
        existing.en_name if existing else infer_security_en_name(disp_name, canonical)
    )
    sec = Security(
        symbol=canonical,
        name=disp_name,
        en_name=en_name,
        pinyin_initials=compute_pinyin_initials(disp_name, canonical),
        industry=(req.industry or "").strip()
        or (existing.industry if existing else infer_security_industry(canonical)),
        market=market,
        region=region,
        exchange=exchange,
        asset_type=asset_type,
        listing_status=ListingStatus.LISTED,
        currency=currency,
    )
    await storage.sqlite.upsert_securities([sec])
    storage.sqlite.read_cache.invalidate_prefix("overview:")
    saved = await storage.sqlite.get_security(canonical)
    return SecurityRegisterResponse(
        created=existing is None,
        already_existed=existing is not None,
        security=saved or sec,
    )


@router.get(
    "/fx/rates",
    response_model=FxRatesResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_fx_reference_rates(
    refresh: bool = Query(default=False, description="Bypass TTL cache and refresh upstream FX"),
) -> FxRatesResponse:
    """Return cached 6-currency reference FX rates (`CNY`, `USD`, `HKD`, `TWD`, `JPY`, `KRW`)."""
    from api.v1 import market as _market_facade  # noqa: PLC0415

    fx_factory = getattr(_market_facade, "get_fx_service", get_fx_service)
    snap = await fx_factory().get_rates(
        force_refresh=refresh,
        proxy_url=_resolve_effective_proxy(),
    )
    return FxRatesResponse(
        base=snap.base,
        rates_per_usd=snap.rates_per_usd,
        rates_to_cny=snap.rates_to_cny,
        as_of=snap.as_of,
        source=snap.source,
        is_fallback=snap.is_fallback,
    )

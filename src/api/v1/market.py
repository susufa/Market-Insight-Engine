"""
api/v1/market.py
~~~~~~~~~~~~~~~~
High-performance market data endpoints for Market Insight Engine.

Endpoints:
- GET /api/v1/market/securities : Search and filter listed securities
- GET /api/v1/market/bars       : Multi-timeframe OHLCV bars with dynamic QFQ/HFQ adjustments
- GET /api/v1/market/quote      : Latest price quote and summary metrics for a symbol
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import sys
import tempfile
import threading
import weakref
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cachetools import TTLCache
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from analysis.adjustment import compute_adjusted_bars
from analysis.indicators.engine import IndicatorEngine, compute_session_vwap
from analysis.resample import aggregate_bars
from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from config import get_settings
from core.entities import (
    AdjustType,
    AssetType,
    DataOrigin,
    ListingRegion,
    ListingStatus,
    Market,
    MarketBar,
    Security,
    Timeframe,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)
from core.exceptions import InvalidRequestError, NotFoundError
from core.fx_service import get_fx_service
from core.market_profile import (
    check_index_price_plausibility,
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    is_index_symbol,
    list_market_profiles,
    normalize_symbol,
    to_exchange_trade_date,
)
from core.provider_config import load_provider_secrets
from core.security import (
    escape_sql_like,
    restrict_local_owner_acl,
    validate_date_range,
    validate_symbol,
)
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/market",
    tags=["Market Data"],
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)

# Central storage engine instance (initialized lazily or via lifespan)
_storage_engine: CompositeStorageEngine | None = None
_storage_init_lock = threading.Lock()
_storage_async_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)

# In-memory hot query LRU cache (512 items, 180s TTL)
_bars_cache: TTLCache[tuple[str, str, str, str, str, int], dict[str, Any]] = TTLCache(
    maxsize=512, ttl=180
)


def invalidate_bars_cache(symbol: str | None = None) -> int:
    """Invalidate bars cache for a symbol, or all symbols if None."""
    global _bars_cache
    if symbol is None:
        count = len(_bars_cache)
        _bars_cache.clear()
        return count
    clean = symbol.upper().strip()
    keys_to_del = [k for k in list(_bars_cache.keys()) if k[0] == clean]
    for k in keys_to_del:
        _bars_cache.pop(k, None)
    return len(keys_to_del)


def _on_storage_write(symbol: str, timeframe: Timeframe) -> None:
    """Callback triggered by storage engine to invalidate cached API bars."""
    invalidate_bars_cache(symbol)


async def get_storage() -> CompositeStorageEngine:
    """Obtain or initialize the singleton CompositeStorageEngine safely under concurrent calls."""
    global _storage_engine
    engine = _storage_engine
    if engine is not None and engine._initialised:
        return engine

    loop = asyncio.get_running_loop()
    with _storage_init_lock:
        lock = _storage_async_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            _storage_async_locks[loop] = lock

    async with lock:
        if _storage_engine is None:
            candidate = CompositeStorageEngine()
            await candidate.initialise()
            candidate.register_post_write_callback(_on_storage_write)
            _storage_engine = candidate
        elif not _storage_engine._initialised:
            await _storage_engine.initialise()
            _storage_engine.register_post_write_callback(_on_storage_write)
        return _storage_engine


# =========================================================================== #
# Response Schemas
# =========================================================================== #


class BarItem(BaseModel):
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    vwap: float | None = None


class BarsResponse(BaseModel):
    symbol: str
    timeframe: str
    adj_type: str
    count: int
    data_quality_status: str
    source_id: str
    updated_at: datetime
    is_cached: bool
    bars: list[BarItem]
    data_origin: str = "unknown"
    source_interface: str = ""
    data_fingerprint: str = ""
    region: str = "CN"
    exchange: str = ""
    currency: str = "CNY"
    exchange_tz: str = "Asia/Shanghai"
    last_trade_date: str | None = None
    has_intraday_data: bool = False
    intraday_retention_days: int = 30


class SecuritiesResponse(BaseModel):
    total: int
    items: list[Security]
    region_counts: dict[str, int] = Field(default_factory=dict)


class RegionCountsResponse(BaseModel):
    total: int
    region_counts: dict[str, int] = Field(default_factory=dict)


class IntradayFetchRequest(BaseModel):
    symbol: str
    timeframe: Timeframe = Timeframe.M5
    days: int | None = Field(default=None, ge=1, le=90)
    force_refresh: bool = False


class IntradayFetchResponse(BaseModel):
    symbol: str
    timeframe: str
    count: int
    bars: list[BarItem]
    source_id: str
    source_interface: str = ""
    region: str = "CN"
    exchange: str = ""
    currency: str = "CNY"
    exchange_tz: str = "Asia/Shanghai"
    has_intraday_data: bool = True
    intraday_retention_days: int = 30
    retention_days: int = 30


class MarketProfileSummary(BaseModel):
    region: str
    name_zh_cn: str
    name_zh_tw: str
    name_en: str
    currency: str
    currency_symbol: str
    timezone: str
    default_color_scheme: str
    exchanges: list[str]
    suffixes: list[str]
    trading_sessions: str
    price_limit_rule: str
    live_supported: bool


class MarketProfilesResponse(BaseModel):
    total: int
    profiles: list[MarketProfileSummary]


class QuoteResponse(BaseModel):
    symbol: str
    last_price: float
    open: float
    high: float
    low: float
    prev_close: float
    change: float
    pct_change: float
    volume: float
    amount: float
    ts: datetime
    timeframe: str
    data_origin: str = "real_provider"
    source_interface: str = "local_store"
    region: str = "CN"
    exchange: str = ""
    currency: str = "CNY"
    exchange_tz: str = "Asia/Shanghai"
    last_trade_date: str | None = None


# =========================================================================== #
# Endpoints
# =========================================================================== #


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
            get_market_profile(code)  # Validate against known region codes
            seen.add(code)
            out.append(code)
    return out


@router.get("/profiles", response_model=MarketProfilesResponse)
async def get_market_profiles() -> MarketProfilesResponse:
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
    storage = await get_storage()
    if not getattr(storage.sqlite, "_catalog_bootstrapped", False):
        if get_settings().env != "test" and (
            "pytest" not in sys.modules or os.getenv("MIE_AUTO_SEED_CATALOG") == "1"
        ):
            await storage.sqlite.seed_builtin_catalog_if_sparse(min_threshold=50)
        storage.sqlite._catalog_bootstrapped = True
    counts = await storage.sqlite.get_region_counts()
    return RegionCountsResponse(total=sum(counts.values()), region_counts=counts)


@router.get("/securities", response_model=SecuritiesResponse)
async def list_securities(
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
) -> SecuritiesResponse:
    """Retrieve filtered listed securities with pagination and full SQLite region counts."""
    storage = await get_storage()
    if not getattr(storage.sqlite, "_catalog_bootstrapped", False):
        if get_settings().env != "test" and (
            "pytest" not in sys.modules or os.getenv("MIE_AUTO_SEED_CATALOG") == "1"
        ):
            await storage.sqlite.seed_builtin_catalog_if_sparse(min_threshold=50)
        await storage.sqlite.repair_placeholder_securities()
        storage.sqlite._catalog_bootstrapped = True

    region_filters = _parse_region_filters(region)
    effective_search = search if search is not None else q

    sql = (
        "SELECT symbol, name, en_name, pinyin_initials, industry, "
        "market, region, exchange, asset_type, listing_status, "
        "listed_date, delisted_date, currency "
        "FROM securities WHERE 1=1"
    )
    params: list[Any] = []

    if market:
        sql += " AND market = ?"
        params.append(market.value)

    if region_filters:
        placeholders = ", ".join("?" for _ in region_filters)
        sql += f" AND region IN ({placeholders})"
        params.extend(region_filters)

    if effective_search is not None:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in effective_search):
            raise InvalidRequestError("Search query contains illegal control characters.")
        stripped_search = effective_search.strip()
        if stripped_search:
            escaped = escape_sql_like(stripped_search)
            sql += (
                " AND (LOWER(symbol) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(name) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(en_name) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(pinyin_initials) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(industry) LIKE LOWER(?) ESCAPE '\\')"
            )
            term = f"%{escaped}%"
            params.extend([term, term, term, term, term])

    # Count total
    count_sql = f"SELECT count(*) as cnt FROM ({sql})"
    async with storage.sqlite.conn.execute(count_sql, params) as cur:
        count_row = await cur.fetchone()
        total = count_row[0] if count_row else 0

    # Paginate
    sql += " ORDER BY symbol ASC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    items: list[Security] = []
    async with storage.sqlite.conn.execute(sql, params) as cur:
        rows = await cur.fetchall()
        for r in rows:
            items.append(
                Security(
                    symbol=r[0],
                    name=r[1],
                    en_name=r[2] or "",
                    pinyin_initials=r[3] or "",
                    industry=r[4] or "",
                    market=Market(r[5]),
                    region=r[6] or infer_listing_region(r[0], r[5]),
                    exchange=r[7] or infer_exchange_code(r[0]),
                    asset_type=r[8],
                    listing_status=r[9],
                    listed_date=datetime.fromisoformat(r[10]) if r[10] else None,
                    delisted_date=datetime.fromisoformat(r[11]) if r[11] else None,
                    currency=r[12],
                )
            )

    region_counts = await storage.sqlite.get_region_counts()
    return SecuritiesResponse(total=total, items=items, region_counts=region_counts)


def _compute_vwap_series(bars: list[MarketBar], exchange_tz: str) -> list[float | None]:
    """Compute session-reset VWAP series matching each bar index."""
    if not bars:
        return []
    df = IndicatorEngine.bars_to_dataframe(bars)
    vwap_series = compute_session_vwap(df, exchange_tz=exchange_tz)
    return [float(v) if v is not None else None for v in vwap_series.to_list()]


@router.get("/bars", response_model=BarsResponse)
async def get_bars(
    symbol: str = Query(..., description="Canonical symbol, e.g. '600519.SH'"),
    timeframe: Timeframe = Query(
        default=Timeframe.D1,
        description="Bar frequency: 1m, 5m, 15m, 30m, 60m, 1h, 1d, 1w, 1M, 1Q, 1Y",
    ),
    adj_type: AdjustType = Query(default=AdjustType.NONE, description="Adjustment: none, qfq, hfq"),
    start: datetime | None = Query(default=None, description="Start date (UTC)"),
    end: datetime | None = Query(default=None, description="End date (UTC)"),
    limit: int = Query(default=1000, ge=1, le=5000),
) -> BarsResponse:
    """
    Fetch multi-timeframe OHLCV bars (daily/resampled or intraday rolling hot store)
    with dynamic adjustment calculation, session-reset VWAP, and memory caching.
    """
    clean_symbol = validate_symbol(symbol)
    settings = get_settings()
    if limit > settings.max_bars_limit:
        raise InvalidRequestError(f"Requested limit exceeds maximum {settings.max_bars_limit}.")

    is_intraday = timeframe.is_intraday()
    retention_days = (
        settings.storage_intraday_1m_retention_days
        if timeframe == Timeframe.M1
        else settings.storage_intraday_retention_days
    )
    raw_start = start or (
        datetime.now(UTC) - timedelta(days=max(retention_days * 2, 90))
        if is_intraday
        else datetime(2010, 1, 1, tzinfo=UTC)
    )
    raw_end = end or datetime.now(UTC)
    range_start, range_end = validate_date_range(
        raw_start, raw_end, max_days=settings.max_history_range_days
    )
    storage = await get_storage()

    # Cache key
    cache_key = (
        clean_symbol,
        timeframe.value,
        adj_type.value,
        start.isoformat() if start else "",
        end.isoformat() if end else "",
        limit,
    )
    if cache_key in _bars_cache:
        cached_data = _bars_cache[cache_key]
        if settings.is_production_or_unknown and (
            cached_data.get("data_origin") == DataOrigin.SYNTHETIC_TEST.value
            or cached_data.get("source_id") in ("mock", "mock_synth")
        ):
            raise HTTPException(
                status_code=403,
                detail="Synthetic market data is prohibited in this environment.",
            )
        cached_resp = BarsResponse(**cached_data)
        return cached_resp.model_copy(update={"is_cached": True})

    # 1. Read bars from local storage (IntradayHotStore for intraday, Cold+Hot for daily+)
    raw_df = await storage.read_bars(
        symbol=clean_symbol,
        timeframe=timeframe if is_intraday else Timeframe.D1,
        start=range_start,
        end=range_end,
    )

    sec = await storage.get_security(clean_symbol)
    region = infer_listing_region(clean_symbol, sec.market.value if sec else None)
    profile = get_market_profile(region)
    exchange = sec.exchange if sec and sec.exchange else infer_exchange_code(clean_symbol)
    currency = sec.currency if sec and sec.currency else profile.currency

    if raw_df.is_empty():
        return BarsResponse(
            symbol=clean_symbol,
            timeframe=timeframe.value,
            adj_type=adj_type.value,
            count=0,
            data_quality_status="NOT_FOUND" if sec is None else "NO_DATA",
            source_id="local_store",
            updated_at=datetime.now(UTC),
            is_cached=False,
            bars=[],
            data_origin="unknown",
            source_interface="",
            data_fingerprint="",
            region=region,
            exchange=exchange,
            currency=currency,
            exchange_tz=profile.timezone,
            last_trade_date=None,
            has_intraday_data=False,
            intraday_retention_days=retention_days,
        )

    # Convert DataFrame to canonical MarketBar entities
    rows = raw_df.to_dicts()
    if settings.is_production_or_unknown and any(
        str(r.get("data_origin", "")) == DataOrigin.SYNTHETIC_TEST.value
        or str(r.get("source_id", "")) in ("mock", "mock_synth")
        for r in rows
    ):
        raise HTTPException(
            status_code=403,
            detail="Synthetic market data cannot be served in production or unknown environments.",
        )

    raw_bars = [
        MarketBar(
            symbol=clean_symbol,
            timeframe=timeframe if is_intraday else Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=r["ts"],
            open=r["open"],
            high=r["high"],
            low=r["low"],
            close=r["close"],
            volume=r["volume"],
            amount=r["amount"],
            source_id=r.get("source_id", "local_store"),
            data_origin=DataOrigin(r.get("data_origin", "real_provider")),
            source_interface=r.get("source_interface", ""),
            checksum=r.get("checksum", ""),
        )
        for r in rows
    ]

    if is_intraday:
        resampled_bars = raw_bars
    else:
        # 2. Dynamic adjustment calculation (QFQ / HFQ / NONE)
        if adj_type != AdjustType.NONE:
            events = await storage.read_adjustment_events(
                symbol=clean_symbol,
                start=datetime(2000, 1, 1, tzinfo=UTC),
                end=range_end,
            )
            adjusted_bars = compute_adjusted_bars(raw_bars, events, adj_type)
        else:
            adjusted_bars = raw_bars

        # 3. Timeframe aggregation / resampling (1d -> 1w, 1M, 1Q, 1Y)
        resampled_bars = aggregate_bars(adjusted_bars, timeframe)

    # Slice to requested limit (most recent bars)
    final_bars = resampled_bars[-limit:] if len(resampled_bars) > limit else resampled_bars
    vwap_values = (
        _compute_vwap_series(final_bars, profile.timezone)
        if is_intraday
        else [None] * len(final_bars)
    )

    bar_items = [
        BarItem(
            ts=b.ts,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            amount=b.amount,
            vwap=vwap_val,
        )
        for b, vwap_val in zip(final_bars, vwap_values, strict=True)
    ]

    first_bar = final_bars[0] if final_bars else None
    last_bar = final_bars[-1] if final_bars else None
    last_trade_date_str = to_exchange_trade_date(last_bar.ts, region) if last_bar else None
    quality_status = "PASS"
    if is_index_symbol(clean_symbol) and final_bars:
        recent_closes = [float(b.close) for b in final_bars[-5:]]
        if not check_index_price_plausibility(clean_symbol, recent_closes):
            logger.warning(
                "Local stored index bars for %s failed plausibility check (%s); "
                "possible stale equity collision.",
                clean_symbol,
                [round(v, 2) for v in recent_closes],
            )
            quality_status = "WARNING"

    data_origin_val = str(getattr(first_bar, "data_origin", "unknown")) if first_bar else "unknown"
    source_interface_val = str(getattr(first_bar, "source_interface", "")) if first_bar else ""
    data_fp_val = (
        hashlib.sha256(
            f"{clean_symbol}:{len(final_bars)}:{last_bar.checksum}".encode()
        ).hexdigest()[:16]
        if last_bar
        else ""
    )

    result_dict: dict[str, Any] = {
        "symbol": clean_symbol,
        "timeframe": timeframe.value,
        "adj_type": adj_type.value,
        "count": len(bar_items),
        "data_quality_status": quality_status,
        "source_id": first_bar.source_id if first_bar else "local_store",
        "updated_at": datetime.now(UTC),
        "is_cached": False,
        "bars": bar_items,
        "data_origin": data_origin_val,
        "source_interface": source_interface_val,
        "data_fingerprint": data_fp_val,
        "region": region,
        "exchange": exchange,
        "currency": currency,
        "exchange_tz": profile.timezone,
        "last_trade_date": last_trade_date_str,
        "has_intraday_data": bool(is_intraday and len(bar_items) > 0),
        "intraday_retention_days": retention_days,
    }

    # Store in LRU cache
    _bars_cache[cache_key] = result_dict

    return BarsResponse(**result_dict)


@router.post(
    "/intraday/fetch",
    response_model=IntradayFetchResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def fetch_intraday_on_demand(req: IntradayFetchRequest) -> IntradayFetchResponse:
    """
    On-demand single-symbol intraday minute-bar acquisition (`1m`/`5m`/`15m`/`30m`/`60m`/`1h`)
    persisted into the HDD-friendly rolling `IntradayHotStore` with session-reset VWAP.
    """
    from acquisition.providers.akshare_provider import AKShareProvider  # noqa: PLC0415
    from acquisition.providers.baostock_provider import BaoStockProvider  # noqa: PLC0415
    from acquisition.providers.mock_provider import MockProvider  # noqa: PLC0415
    from acquisition.providers.yahoo_provider import YahooFinanceProvider  # noqa: PLC0415
    from acquisition.registry import ProviderRegistry  # noqa: PLC0415
    from acquisition.service import AcquisitionService  # noqa: PLC0415

    clean_symbol = validate_symbol(req.symbol)
    if not req.timeframe.is_intraday():
        raise InvalidRequestError(
            f"Timeframe '{req.timeframe.value}' is not intraday; use 1m/5m/15m/30m/60m/1h."
        )

    settings = get_settings()
    storage = await get_storage()
    sec = await storage.get_security(clean_symbol)
    region = infer_listing_region(clean_symbol, sec.market.value if sec else None)
    profile = get_market_profile(region)
    exchange = sec.exchange if sec and sec.exchange else infer_exchange_code(clean_symbol)
    currency = sec.currency if sec and sec.currency else profile.currency

    retention_days = (
        settings.storage_intraday_1m_retention_days
        if req.timeframe == Timeframe.M1
        else settings.storage_intraday_retention_days
    )
    default_days = (
        min(5, retention_days)
        if req.timeframe == Timeframe.M1
        else min(15, retention_days)
    )
    eff_days = max(1, min(int(req.days or default_days), retention_days))
    end_dt = datetime.now(UTC)
    start_dt = end_dt - timedelta(days=eff_days)

    secrets = load_provider_secrets(settings)
    acq_cfg = settings.acquisition
    eff_qps = min(float(acq_cfg.provider_qps), float(secrets.governance.provider_qps))
    eff_min_interval = max(
        float(acq_cfg.min_request_interval_seconds),
        float(secrets.governance.min_request_interval_seconds),
    )

    registry = ProviderRegistry(
        environment=settings.env,
        allow_mock=settings.mock_data_allowed,
    )
    registry.register(
        AKShareProvider(
            requests_per_second=eff_qps,
            min_request_interval_seconds=eff_min_interval,
            max_retries=acq_cfg.max_retries,
            request_timeout=acq_cfg.request_timeout_seconds,
        )
    )
    if secrets.baostock.enabled:
        registry.register(
            BaoStockProvider(
                requests_per_second=max(0.5, eff_qps * 0.75),
                min_request_interval_seconds=eff_min_interval,
                max_retries=acq_cfg.max_retries,
                request_timeout=max(15.0, acq_cfg.request_timeout_seconds),
            )
        )
    if secrets.yahoo.enabled:
        registry.register(
            YahooFinanceProvider(
                requests_per_second=max(0.5, eff_qps * 0.75),
                min_request_interval_seconds=eff_min_interval,
                max_retries=acq_cfg.max_retries,
                request_timeout=max(15.0, acq_cfg.request_timeout_seconds),
                proxy_url=_resolve_effective_proxy(),
            )
        )
    if settings.mock_data_allowed:
        registry.register(MockProvider())

    service = AcquisitionService(registry=registry, storage=storage)
    try:
        acquired_bars, _, _archive_rec = await service.acquire_bars(
            symbol=clean_symbol,
            timeframe=req.timeframe,
            start=start_dt,
            end=end_dt,
            save_to_storage=True,
            overwrite_existing=req.force_refresh,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Intraday acquisition failed for {clean_symbol} ({req.timeframe.value}): {exc}",
        ) from exc

    invalidate_bars_cache(clean_symbol)

    # Read back merged sliding-window bars from IntradayHotStore for exact display consistency
    read_start = end_dt - timedelta(days=max(retention_days * 2, 90))
    stored_df = await storage.read_bars(
        symbol=clean_symbol,
        timeframe=req.timeframe,
        start=read_start,
        end=end_dt,
    )
    if not stored_df.is_empty():
        final_bars = [
            MarketBar(
                symbol=clean_symbol,
                timeframe=req.timeframe,
                adj_type=AdjustType.NONE,
                ts=r["ts"],
                open=r["open"],
                high=r["high"],
                low=r["low"],
                close=r["close"],
                volume=r["volume"],
                amount=r["amount"],
                source_id=r.get(
                "source_id",
                acquired_bars[0].source_id if acquired_bars else "intraday_provider",
            ),
                data_origin=DataOrigin(r.get("data_origin", "real_provider")),
                source_interface=r.get("source_interface", ""),
                checksum=r.get("checksum", ""),
            )
            for r in stored_df.to_dicts()
        ]
    else:
        final_bars = acquired_bars

    vwap_values = _compute_vwap_series(final_bars, profile.timezone)
    bar_items = [
        BarItem(
            ts=b.ts,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            amount=b.amount,
            vwap=vwap_val,
        )
        for b, vwap_val in zip(final_bars, vwap_values, strict=True)
    ]

    default_source = acquired_bars[0].source_id if acquired_bars else "intraday_provider"
    first_bar = final_bars[0] if final_bars else None
    return IntradayFetchResponse(
        symbol=clean_symbol,
        timeframe=req.timeframe.value,
        count=len(bar_items),
        bars=bar_items,
        source_id=first_bar.source_id if first_bar else default_source,
        source_interface=first_bar.source_interface if first_bar else "",
        region=region,
        exchange=exchange,
        currency=currency,
        exchange_tz=profile.timezone,
        has_intraday_data=len(bar_items) > 0,
        intraday_retention_days=retention_days,
        retention_days=retention_days,
    )


@router.get("/quote", response_model=QuoteResponse)
async def get_quote(
    symbol: str = Query(..., description="Canonical symbol, e.g. '600519.SH'"),
) -> QuoteResponse:
    """Retrieve the latest quote and change metrics for a security."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()

    raw_df = await storage.read_bars(
        symbol=clean_symbol,
        timeframe=Timeframe.D1,
        start=datetime(2010, 1, 1, tzinfo=UTC),
        end=datetime.now(UTC),
    )

    if raw_df.is_empty():
        raise HTTPException(
            status_code=404, detail=f"No quote data found for symbol '{clean_symbol}'"
        )

    rows = raw_df.tail(2).to_dicts()
    latest = rows[-1]
    if get_settings().is_production_or_unknown and (
        str(latest.get("data_origin", "")) == DataOrigin.SYNTHETIC_TEST.value
        or str(latest.get("source_id", "")) in ("mock", "mock_synth")
    ):
        raise HTTPException(
            status_code=403,
            detail="Synthetic quote data cannot be served in production or unknown environments.",
        )
    last_price = float(latest["close"])
    open_price = float(latest["open"])
    high_price = float(latest["high"])
    low_price = float(latest["low"])
    volume = float(latest["volume"])
    amount = float(latest["amount"])
    ts = latest["ts"]

    prev_close = float(rows[0]["close"]) if len(rows) > 1 else open_price

    change = round(last_price - prev_close, 4)
    pct_change = round((change / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
    sec = await storage.get_security(clean_symbol)
    region = infer_listing_region(clean_symbol, sec.market.value if sec else None)
    profile = get_market_profile(region)
    exchange = sec.exchange if sec and sec.exchange else infer_exchange_code(clean_symbol)
    currency = sec.currency if sec and sec.currency else profile.currency
    last_trade_date_str = to_exchange_trade_date(ts, region)
    if is_index_symbol(clean_symbol) and not check_index_price_plausibility(
        clean_symbol, [last_price]
    ):
        logger.warning(
            "Quote for index %s has implausible close %.2f; suspected equity collision.",
            clean_symbol,
            last_price,
        )

    return QuoteResponse(
        symbol=clean_symbol,
        last_price=last_price,
        open=open_price,
        high=high_price,
        low=low_price,
        prev_close=prev_close,
        change=change,
        pct_change=pct_change,
        volume=volume,
        amount=amount,
        ts=ts,
        timeframe="1d",
        data_origin=str(latest.get("data_origin", "real_provider")),
        source_interface=str(latest.get("source_interface", "local_store")),
        region=region,
        exchange=exchange,
        currency=currency,
        exchange_tz=profile.timezone,
        last_trade_date=last_trade_date_str,
    )


class WatchlistItemResponse(BaseModel):
    symbol: str
    name: str = ""
    market: str = ""
    note: str = ""
    sort_order: int = 0
    created_at: str
    updated_at: str


class WatchlistListResponse(BaseModel):
    total: int
    items: list[WatchlistItemResponse]


class WatchlistUpsertRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=64)
    note: str = Field("", max_length=200)
    sort_order: int = Field(0, ge=-10000, le=100000)


class WatchlistDeleteResponse(BaseModel):
    deleted: bool
    symbol: str


_MAX_WATCHLIST_ITEMS = 500


@router.get("/watchlist", response_model=WatchlistListResponse)
async def list_watchlist() -> WatchlistListResponse:
    """Return user's persisted watchlist symbols ordered by sort_order and symbol."""
    storage = await get_storage()
    rows = await storage.sqlite.list_watchlist()
    items = [WatchlistItemResponse(**row) for row in rows]
    return WatchlistListResponse(total=len(items), items=items)


@router.post(
    "/watchlist",
    response_model=WatchlistItemResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def upsert_watchlist(req: WatchlistUpsertRequest) -> WatchlistItemResponse:
    """Idempotently add or update a symbol in the user's watchlist."""
    clean_symbol = validate_symbol(req.symbol)
    storage = await get_storage()
    existing = await storage.sqlite.get_watchlist_item(clean_symbol)
    if existing is None and await storage.sqlite.count_watchlist() >= _MAX_WATCHLIST_ITEMS:
        raise InvalidRequestError(
            f"Watchlist maximum capacity ({_MAX_WATCHLIST_ITEMS} symbols) reached."
        )
    item = await storage.sqlite.upsert_watchlist_item(
        symbol=clean_symbol,
        note=req.note.strip(),
        sort_order=req.sort_order,
    )
    return WatchlistItemResponse(**item)


@router.delete(
    "/watchlist/{symbol}",
    response_model=WatchlistDeleteResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_watchlist(symbol: str) -> WatchlistDeleteResponse:
    """Remove a symbol from the watchlist or return 404 if not present."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    removed = await storage.sqlite.delete_watchlist_item(clean_symbol)
    if not removed:
        raise NotFoundError("WatchlistItem", clean_symbol)
    return WatchlistDeleteResponse(deleted=True, symbol=clean_symbol)


DEFAULT_TOPBAR_INDICES: tuple[str, ...] = (
    "000001.SH",
    "399001.SZ",
    "HSI.HK",
    "SPX.US",
    "NDX.US",
    "DJI.US",
)

CANDIDATE_GLOBAL_INDICES: tuple[dict[str, str], ...] = (
    {
        "symbol": "000001.SH",
        "name_zh_cn": "上证指数",
        "name_zh_tw": "上證指數",
        "name_en": "SSE Comp",
        "region": "CN",
    },
    {
        "symbol": "399001.SZ",
        "name_zh_cn": "深证成指",
        "name_zh_tw": "深證成指",
        "name_en": "SZSE Comp",
        "region": "CN",
    },
    {
        "symbol": "000300.SH",
        "name_zh_cn": "沪深300",
        "name_zh_tw": "滬深300",
        "name_en": "CSI 300",
        "region": "CN",
    },
    {
        "symbol": "399006.SZ",
        "name_zh_cn": "创业板指",
        "name_zh_tw": "創業板指",
        "name_en": "ChiNext",
        "region": "CN",
    },
    {
        "symbol": "HSI.HK",
        "name_zh_cn": "恒生指数",
        "name_zh_tw": "恆生指數",
        "name_en": "Hang Seng",
        "region": "HK",
    },
    {
        "symbol": "HSTECH.HK",
        "name_zh_cn": "恒生科技",
        "name_zh_tw": "恆生科技",
        "name_en": "HS TECH",
        "region": "HK",
    },
    {
        "symbol": "SPX.US",
        "name_zh_cn": "标普500",
        "name_zh_tw": "標普500",
        "name_en": "S&P 500",
        "region": "US",
    },
    {
        "symbol": "NDX.US",
        "name_zh_cn": "纳斯达克100",
        "name_zh_tw": "納斯達克100",
        "name_en": "Nasdaq 100",
        "region": "US",
    },
    {
        "symbol": "DJI.US",
        "name_zh_cn": "道琼斯工业",
        "name_zh_tw": "道瓊斯工業",
        "name_en": "Dow Jones",
        "region": "US",
    },
    {
        "symbol": "IXIC.US",
        "name_zh_cn": "纳斯达克综合",
        "name_zh_tw": "納斯達克綜合",
        "name_en": "Nasdaq Comp",
        "region": "US",
    },
    {
        "symbol": "TWII.TW",
        "name_zh_cn": "台湾加权指数",
        "name_zh_tw": "台灣加權指數",
        "name_en": "TAIEX",
        "region": "TW",
    },
    {
        "symbol": "N225.JP",
        "name_zh_cn": "日经225",
        "name_zh_tw": "日經225",
        "name_en": "Nikkei 225",
        "region": "JP",
    },
    {
        "symbol": "KS11.KR",
        "name_zh_cn": "韩国KOSPI",
        "name_zh_tw": "韓國KOSPI",
        "name_en": "KOSPI",
        "region": "KR",
    },
)


def _topbar_indices_path() -> Path:
    cfg = get_settings()
    return (cfg.cache_root / "runtime" / "topbar_indices.json").resolve()


def load_topbar_indices_symbols() -> list[str]:
    """Load persisted 6-slot TopBar global index symbols with safe default fallback."""
    path = _topbar_indices_path()
    if not path.is_file():
        return list(DEFAULT_TOPBAR_INDICES)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        syms = raw.get("symbols") if isinstance(raw, dict) else None
        if isinstance(syms, list) and len(syms) == 6:
            cleaned = [validate_symbol(str(s)) for s in syms]
            if len(dict.fromkeys(cleaned)) == 6:
                return cleaned
    except Exception as exc:
        logger.warning("Failed to load topbar indices config (%s); using defaults.", exc)
    return list(DEFAULT_TOPBAR_INDICES)


def save_topbar_indices_symbols(symbols: list[str]) -> list[str]:
    """Validate and atomically persist 6 unique canonical symbols for TopBar indices."""
    if len(symbols) != 6:
        raise InvalidRequestError("TopBar indices configuration must contain exactly 6 symbols.")
    cleaned = [validate_symbol(str(s)) for s in symbols]
    if len(dict.fromkeys(cleaned)) != 6:
        raise InvalidRequestError("TopBar indices configuration must contain 6 unique symbols.")

    target_path = _topbar_indices_path()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    restrict_local_owner_acl(target_path.parent, recursive=False)
    fd, raw_tmp = tempfile.mkstemp(
        prefix=".topbar_indices_", suffix=".tmp", dir=str(target_path.parent)
    )
    os.close(fd)
    tmp_path = Path(raw_tmp)
    try:
        payload = json.dumps(
            {"symbols": cleaned, "updated_at": datetime.now(UTC).isoformat()},
            indent=2,
        )
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
        restrict_local_owner_acl(target_path, recursive=False)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
    return cleaned


class TopbarIndexCandidate(BaseModel):
    symbol: str
    name_zh_cn: str
    name_zh_tw: str
    name_en: str
    region: str


class TopbarIndicesConfigResponse(BaseModel):
    symbols: list[str]
    default_symbols: list[str]
    candidates: list[TopbarIndexCandidate]


class TopbarIndicesConfigUpdateRequest(BaseModel):
    symbols: list[str] | None = None
    reset_default: bool = False


class GlobalIndexSummaryItem(BaseModel):
    symbol: str
    has_data: bool
    last_price: float | None = None
    prev_close: float | None = None
    change: float | None = None
    pct_change: float | None = None
    last_trade_date: str | None = None
    ts: datetime | None = None
    region: str
    exchange: str
    currency: str
    exchange_tz: str
    price_format: str
    data_quality_status: str = "NO_DATA"


class GlobalIndicesSummaryResponse(BaseModel):
    total: int
    items: list[GlobalIndexSummaryItem]


@router.get("/indices/config", response_model=TopbarIndicesConfigResponse)
async def get_topbar_indices_config() -> TopbarIndicesConfigResponse:
    """Return active 6 TopBar index slots, defaults, and candidate global indices."""
    return TopbarIndicesConfigResponse(
        symbols=load_topbar_indices_symbols(),
        default_symbols=list(DEFAULT_TOPBAR_INDICES),
        candidates=[TopbarIndexCandidate(**c) for c in CANDIDATE_GLOBAL_INDICES],
    )


@router.put(
    "/indices/config",
    response_model=TopbarIndicesConfigResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_topbar_indices_config(
    req: TopbarIndicesConfigUpdateRequest,
) -> TopbarIndicesConfigResponse:
    """Persist custom 6-slot TopBar global indices or reset to default 6."""
    if req.reset_default:
        saved = save_topbar_indices_symbols(list(DEFAULT_TOPBAR_INDICES))
    else:
        if req.symbols is None:
            raise InvalidRequestError(
                "Either 'symbols' (6 items) or 'reset_default=true' is required."
            )
        saved = save_topbar_indices_symbols(req.symbols)
    return TopbarIndicesConfigResponse(
        symbols=saved,
        default_symbols=list(DEFAULT_TOPBAR_INDICES),
        candidates=[TopbarIndexCandidate(**c) for c in CANDIDATE_GLOBAL_INDICES],
    )


@router.get("/indices/summary", response_model=GlobalIndicesSummaryResponse)
async def get_global_indices_summary(
    symbols: str | None = Query(
        default=None,
        description="Comma-separated index symbols; defaults to configured 6 TopBar slots",
    ),
) -> GlobalIndicesSummaryResponse:
    """
    Compute batch daily summary across TopBar global indices strictly using each index's
    last two valid exchange-local trading day closes `(close_t - close_{t-1}) / close_{t-1}`.
    """
    if symbols and symbols.strip():
        target_symbols = list(
            dict.fromkeys(validate_symbol(s) for s in symbols.split(",") if s.strip())
        )[:12]
    else:
        target_symbols = load_topbar_indices_symbols()

    storage = await get_storage()
    now_utc = datetime.now(UTC)
    lookback_start = datetime(2010, 1, 1, tzinfo=UTC)
    items: list[GlobalIndexSummaryItem] = []

    for sym in target_symbols:
        sec = await storage.get_security(sym)
        region = infer_listing_region(sym, sec.market.value if sec else None)
        profile = get_market_profile(region)
        exchange = sec.exchange if sec and sec.exchange else infer_exchange_code(sym)
        currency = sec.currency if sec and sec.currency else profile.currency
        price_fmt = f"{profile.currency_symbol},.2f"

        raw_df = await storage.read_bars(
            symbol=sym,
            timeframe=Timeframe.D1,
            start=lookback_start,
            end=now_utc + timedelta(days=1),
        )
        if raw_df.is_empty():
            items.append(
                GlobalIndexSummaryItem(
                    symbol=sym,
                    has_data=False,
                    region=region,
                    exchange=exchange,
                    currency=currency,
                    exchange_tz=profile.timezone,
                    price_format=price_fmt,
                    data_quality_status="NO_DATA",
                )
            )
            continue

        tail_rows = raw_df.tail(2).to_dicts()
        latest = tail_rows[-1]
        last_price = float(latest["close"])
        prev_close = (
            float(tail_rows[-2]["close"])
            if len(tail_rows) >= 2
            else float(latest["open"])
        )
        change = round(last_price - prev_close, 4)
        pct_change = round((change / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        ts = latest["ts"]
        last_trade_date = to_exchange_trade_date(ts, region)
        q_status = "PASS"
        if is_index_symbol(sym) and not check_index_price_plausibility(sym, [last_price]):
            q_status = "WARNING"

        items.append(
            GlobalIndexSummaryItem(
                symbol=sym,
                has_data=True,
                last_price=last_price,
                prev_close=prev_close,
                change=change,
                pct_change=pct_change,
                last_trade_date=last_trade_date,
                ts=ts,
                region=region,
                exchange=exchange,
                currency=currency,
                exchange_tz=profile.timezone,
                price_format=price_fmt,
                data_quality_status=q_status,
            )
        )

    return GlobalIndicesSummaryResponse(total=len(items), items=items)


def _resolve_effective_proxy() -> str | None:
    """Resolve user-configured Yahoo/HTTPS/HTTP proxy without leaking credentials."""
    settings = get_settings()
    try:
        secrets = load_provider_secrets(settings)
        proxy = (
            secrets.yahoo.proxy_url
            or secrets.network.https_proxy
            or secrets.network.http_proxy
            or settings.proxy_url
            or ""
        ).strip()
        if proxy:
            return proxy
    except Exception:
        pass
    for env_key in ("MIE_PROXY_URL", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        val = os.getenv(env_key, "").strip()
        if val:
            return val
    return None


class RegionCatalogSyncRequest(BaseModel):
    region: ListingRegion = Field("US", description="Target region: US, TW, CN, HK, JP, or KR")


class RegionCatalogSyncResponse(BaseModel):
    region: ListingRegion
    synced_count: int
    total_in_region: int
    source: str
    synced_at: str


class OnlineSecurityCandidate(BaseModel):
    symbol: str
    name: str
    en_name: str = ""
    region: ListingRegion
    exchange: str
    currency: str
    market: Market
    asset_type: str = "stock"
    quote_type: str = "EQUITY"
    in_local_catalog: bool = False


class OnlineSecurityResolveResponse(BaseModel):
    query: str
    total: int
    items: list[OnlineSecurityCandidate]
    source: str


class SecurityRegisterRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    en_name: str | None = Field(default=None, max_length=120)
    industry: str | None = Field(default=None, max_length=80)
    region: ListingRegion | None = None
    exchange: str | None = Field(default=None, max_length=24)
    currency: str | None = Field(default=None, max_length=12)
    asset_type: AssetType | None = None


class SecurityRegisterResponse(BaseModel):
    created: bool
    already_existed: bool
    security: Security


class FxRatesResponse(BaseModel):
    base: str = "USD"
    rates_per_usd: dict[str, float]
    rates_to_cny: dict[str, float]
    as_of: str
    source: str
    is_fallback: bool


@router.post(
    "/securities/sync-catalog",
    response_model=RegionCatalogSyncResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def sync_regional_security_catalog(
    req: RegionCatalogSyncRequest,
) -> RegionCatalogSyncResponse:
    """Sync full-exchange directory (`US` NASDAQ/SEC, `TW` TWSE/TPEx, `CN` AKShare/Seed)."""
    storage = await get_storage()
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

    storage = await get_storage()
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

    # Also include local catalog seed/DB matches so localized keywords & cached rows rank cleanly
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
    storage = await get_storage()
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
    snap = await get_fx_service().get_rates(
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

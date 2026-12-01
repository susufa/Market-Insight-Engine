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
import hashlib
import logging
import os
import sys
import threading
import weakref
from datetime import UTC, datetime
from typing import Any

from cachetools import TTLCache
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from analysis.adjustment import compute_adjusted_bars
from analysis.resample import aggregate_bars
from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from config import get_settings
from core.entities import (
    AdjustType,
    DataOrigin,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.exceptions import InvalidRequestError, NotFoundError
from core.security import escape_sql_like, validate_date_range, validate_symbol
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


class SecuritiesResponse(BaseModel):
    total: int
    items: list[Security]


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


# =========================================================================== #
# Endpoints
# =========================================================================== #


@router.get("/securities", response_model=SecuritiesResponse)
async def list_securities(
    market: Market | None = Query(
        default=None, description="Filter by market (CN_A, CN_HK, INDEX)"
    ),
    search: str | None = Query(
        default=None, max_length=64, description="Search keyword in symbol or name"
    ),
    limit: int = Query(default=50, ge=1, le=10000),
    offset: int = Query(default=0, ge=0, le=50000),
) -> SecuritiesResponse:
    """Retrieve filtered listed securities with pagination."""
    storage = await get_storage()
    if get_settings().env != "test" and (
        "pytest" not in sys.modules or os.getenv("MIE_AUTO_SEED_CATALOG") == "1"
    ):
        await storage.sqlite.seed_builtin_catalog_if_sparse(min_threshold=50)
    await storage.sqlite.repair_placeholder_securities()

    sql = (
        "SELECT symbol, name, en_name, pinyin_initials, industry, "
        "market, asset_type, listing_status, listed_date, delisted_date, currency "
        "FROM securities WHERE 1=1"
    )
    params: list[Any] = []

    if market:
        sql += " AND market = ?"
        params.append(market.value)

    if search is not None:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in search):
            raise InvalidRequestError("Search query contains illegal control characters.")
        stripped_search = search.strip()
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
                    asset_type=r[6],
                    listing_status=r[7],
                    listed_date=datetime.fromisoformat(r[8]) if r[8] else None,
                    delisted_date=datetime.fromisoformat(r[9]) if r[9] else None,
                    currency=r[10],
                )
            )

    return SecuritiesResponse(total=total, items=items)


@router.get("/bars", response_model=BarsResponse)
async def get_bars(
    symbol: str = Query(..., description="Canonical symbol, e.g. '600519.SH'"),
    timeframe: Timeframe = Query(
        default=Timeframe.D1, description="Bar frequency: 1d, 1w, 1M, 1Q, 1Y"
    ),
    adj_type: AdjustType = Query(default=AdjustType.NONE, description="Adjustment: none, qfq, hfq"),
    start: datetime | None = Query(default=None, description="Start date (UTC)"),
    end: datetime | None = Query(default=None, description="End date (UTC)"),
    limit: int = Query(default=1000, ge=1, le=5000),
) -> BarsResponse:
    """
    Fetch multi-timeframe OHLCV bars with dynamic adjustment calculation
    and memory caching.
    """
    clean_symbol = validate_symbol(symbol)
    settings = get_settings()
    if limit > settings.max_bars_limit:
        raise InvalidRequestError(f"Requested limit exceeds maximum {settings.max_bars_limit}.")

    # Default date range if not specified: 2010 to now, bounded safely
    raw_start = start or datetime(2010, 1, 1, tzinfo=UTC)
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

    # 1. Read raw daily bars from local storage
    raw_df = await storage.read_bars(
        symbol=clean_symbol,
        timeframe=Timeframe.D1,
        start=range_start,
        end=range_end,
    )

    if raw_df.is_empty():
        # Check if symbol exists in securities
        sec = await storage.get_security(clean_symbol)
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
            timeframe=Timeframe.D1,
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

    bar_items = [
        BarItem(
            ts=b.ts,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            amount=b.amount,
        )
        for b in final_bars
    ]

    first_bar = final_bars[0] if final_bars else None
    last_bar = final_bars[-1] if final_bars else None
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
        "data_quality_status": "PASS",
        "source_id": first_bar.source_id if first_bar else "local_store",
        "updated_at": datetime.now(UTC),
        "is_cached": False,
        "bars": bar_items,
        "data_origin": data_origin_val,
        "source_interface": source_interface_val,
        "data_fingerprint": data_fp_val,
    }

    # Store in LRU cache
    _bars_cache[cache_key] = result_dict

    return BarsResponse(**result_dict)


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

"""
api/v1/market.py
~~~~~~~~~~~~~~~~
Backward-compatible Facade aggregating split market data routers:
- `market_securities.py` : profiles, catalog search/sync/resolve/register, FX rates
- `market_bars.py`       : OHLCV bars (columnar fast path + compute executor), intraday, quote
- `market_watchlist.py`  : watchlist (batched quotes), global indices, broadcast-hub SSE stream
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import weakref

from fastapi import APIRouter, Depends

from api.auth import require_read_auth_if_configured
from api.rate_limit import rate_limit_read
from api.v1 import market_bars as _bars_mod
from api.v1 import market_drawings as _drawings_mod
from api.v1 import market_securities as _securities_mod
from api.v1 import market_watchlist as _watchlist_mod
from api.v1.market_bars import (
    _compute_vwap_series,
    fetch_intraday_on_demand,
    get_bars,
    get_quote,
)
from api.v1.market_common import (
    _QUOTE_TAIL_COLUMNS,
    BarItem,
    BarsResponse,
    FxRatesResponse,
    IntradayFetchRequest,
    IntradayFetchResponse,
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
    _matches_etag,
    _resolve_effective_proxy,
    _ThreadSafeBarsCache,
    df_to_market_bars,
    resolve_symbol_market_meta,
)
from api.v1.market_securities import (
    _parse_region_filters,
    get_fx_reference_rates,
    get_market_profiles,
    get_securities_region_counts,
    list_securities,
    register_custom_security,
    resolve_online_securities,
    sync_regional_security_catalog,
)
from api.v1.market_watchlist import (
    CANDIDATE_GLOBAL_INDICES,
    DEFAULT_TOPBAR_INDICES,
    MAX_TOPBAR_INDICES,
    MIN_TOPBAR_INDICES,
    GlobalIndexSummaryItem,
    GlobalIndicesSummaryResponse,
    TopbarIndexCandidate,
    TopbarIndicesConfigResponse,
    TopbarIndicesConfigUpdateRequest,
    WatchlistDeleteResponse,
    WatchlistItemResponse,
    WatchlistListResponse,
    WatchlistUpsertRequest,
    _collect_quote_snapshots,
    delete_watchlist,
    get_global_indices_summary,
    get_topbar_indices_config,
    list_watchlist,
    load_topbar_indices_symbols,
    save_topbar_indices_symbols,
    stream_market_updates,
    update_topbar_indices_config,
    upsert_watchlist,
)
from config import get_settings
from core.entities import Timeframe
from core.executors import get_runtime_executors
from core.fx_service import get_fx_service
from storage.composite_engine import CompositeStorageEngine

router = APIRouter(
    prefix="/market",
    tags=["Market Data"],
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
router.include_router(_securities_mod.router)
router.include_router(_bars_mod.router)
router.include_router(_watchlist_mod.router)
router.include_router(_drawings_mod.router)

# Central storage engine instance (initialized lazily or via lifespan/container)
_storage_engine: CompositeStorageEngine | None = None
_storage_init_lock = threading.Lock()
_storage_async_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)

# Thread-safe in-memory hot query LRU cache (512 items, 180s TTL)
_bars_cache = _ThreadSafeBarsCache(maxsize=512, ttl=180)

# Real-time intraday SSE concurrency guard (kept at facade for monkeypatch compatibility)
_MAX_MARKET_SSE_CONNECTIONS: int = 16
_active_market_sse_connections: int = 0
_market_sse_lock = threading.Lock()


def acquire_market_sse_slot() -> bool:
    """Atomically reserve one market SSE connection slot."""
    global _active_market_sse_connections
    with _market_sse_lock:
        if _active_market_sse_connections >= _MAX_MARKET_SSE_CONNECTIONS:
            return False
        _active_market_sse_connections += 1
        return True


def release_market_sse_slot() -> int:
    """Atomically release one market SSE connection slot and return remaining count."""
    global _active_market_sse_connections
    with _market_sse_lock:
        _active_market_sse_connections = max(0, _active_market_sse_connections - 1)
        return _active_market_sse_connections


def get_active_market_sse_connections() -> int:
    """Expose current active market SSE stream count for diagnostics and tests."""
    return _active_market_sse_connections


def invalidate_bars_cache(symbol: str | None = None) -> int:
    """Invalidate bars AND technical indicator caches for a symbol, or all if None (`M01`)."""
    if symbol is None:
        count = _bars_cache.clear()
        if _storage_engine is not None and hasattr(_storage_engine, "epoch_cache"):
            _storage_engine.epoch_cache.clear()
        with contextlib.suppress(Exception):
            from api.v1 import analysis as analysis_api  # noqa: PLC0415

            analysis_api._analytics_cache.invalidate_all()
        return count
    count = _bars_cache.invalidate_symbol(symbol)
    with contextlib.suppress(Exception):
        from api.v1 import analysis as analysis_api  # noqa: PLC0415

        analysis_api._analytics_cache.invalidate(symbol)
    return count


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
            io_exec, _ = get_runtime_executors().ensure_initialized(get_settings())
            candidate = CompositeStorageEngine(io_executor=io_exec)
            await candidate.initialise()
            candidate.register_post_write_callback(_on_storage_write)
            _storage_engine = candidate
        elif not _storage_engine._initialised:
            await _storage_engine.initialise()
            _storage_engine.register_post_write_callback(_on_storage_write)
        return _storage_engine


__all__ = [
    "CANDIDATE_GLOBAL_INDICES",
    "DEFAULT_TOPBAR_INDICES",
    "MAX_TOPBAR_INDICES",
    "MIN_TOPBAR_INDICES",
    "_MAX_MARKET_SSE_CONNECTIONS",
    "_QUOTE_TAIL_COLUMNS",
    "_ThreadSafeBarsCache",
    "_active_market_sse_connections",
    "_bars_cache",
    "_collect_quote_snapshots",
    "_compute_vwap_series",
    "_matches_etag",
    "_parse_region_filters",
    "_resolve_effective_proxy",
    "_storage_engine",
    "BarItem",
    "BarsResponse",
    "FxRatesResponse",
    "GlobalIndexSummaryItem",
    "GlobalIndicesSummaryResponse",
    "IntradayFetchRequest",
    "IntradayFetchResponse",
    "MarketProfileSummary",
    "MarketProfilesResponse",
    "OnlineSecurityCandidate",
    "OnlineSecurityResolveResponse",
    "RegionCatalogSyncRequest",
    "RegionCatalogSyncResponse",
    "RegionCountsResponse",
    "SecuritiesResponse",
    "SecurityRegisterRequest",
    "SecurityRegisterResponse",
    "TopbarIndexCandidate",
    "TopbarIndicesConfigResponse",
    "TopbarIndicesConfigUpdateRequest",
    "WatchlistDeleteResponse",
    "WatchlistItemResponse",
    "WatchlistListResponse",
    "WatchlistUpsertRequest",
    "delete_watchlist",
    "df_to_market_bars",
    "fetch_intraday_on_demand",
    "get_active_market_sse_connections",
    "get_bars",
    "get_fx_reference_rates",
    "get_fx_service",
    "get_global_indices_summary",
    "get_market_profiles",
    "get_quote",
    "get_securities_region_counts",
    "get_settings",
    "get_storage",
    "get_topbar_indices_config",
    "invalidate_bars_cache",
    "list_securities",
    "list_watchlist",
    "load_topbar_indices_symbols",
    "register_custom_security",
    "resolve_online_securities",
    "resolve_symbol_market_meta",
    "router",
    "save_topbar_indices_symbols",
    "stream_market_updates",
    "sync_regional_security_catalog",
    "update_topbar_indices_config",
    "upsert_watchlist",
]

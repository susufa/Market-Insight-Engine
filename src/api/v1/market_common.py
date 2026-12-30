"""
src/api/v1/market_common.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
Shared caches, schemas, metadata resolvers, and helpers for split `market_*` routers.
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

import polars as pl
from cachetools import TTLCache
from fastapi import Request
from pydantic import BaseModel, Field

from acquisition.factory import resolve_effective_proxy
from config import get_settings
from core.entities import (
    AdjustType,
    AssetType,
    DataOrigin,
    ListingRegion,
    Market,
    MarketBar,
    Security,
    Timeframe,
)
from core.market_profile import (
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
)


class _ThreadSafeBarsCache:
    """Thread-safe RLock-guarded wrapper around TTLCache for cross-thread invalidation."""

    def __init__(self, maxsize: int = 512, ttl: float = 180) -> None:
        self._lock = threading.RLock()
        self._cache: TTLCache[tuple[str, str, str, str, str, int], dict[str, Any]] = TTLCache(
            maxsize=maxsize, ttl=ttl
        )

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return key in self._cache

    def __getitem__(self, key: tuple[str, str, str, str, str, int]) -> dict[str, Any]:
        with self._lock:
            return self._cache[key]

    def __setitem__(
        self, key: tuple[str, str, str, str, str, int], value: dict[str, Any]
    ) -> None:
        with self._lock:
            self._cache[key] = value

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)

    def get(
        self, key: tuple[str, str, str, str, str, int], default: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            return self._cache.get(key, default)

    def set(self, key: tuple[str, str, str, str, str, int], value: dict[str, Any]) -> None:
        with self._lock:
            self._cache[key] = value

    def pop(
        self, key: tuple[str, str, str, str, str, int], default: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            return self._cache.pop(key, default)

    def clear(self) -> int:
        with self._lock:
            count = len(self._cache)
            self._cache.clear()
            return count

    def invalidate_symbol(self, symbol: str) -> int:
        clean = symbol.upper().strip()
        with self._lock:
            keys_to_del = [k for k in list(self._cache.keys()) if k[0] == clean]
            for k in keys_to_del:
                self._cache.pop(k, None)
            return len(keys_to_del)


_QUOTE_TAIL_COLUMNS: tuple[str, ...] = (
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "data_origin",
    "source_interface",
    "source_id",
)


def _matches_etag(request: Request, etag: str) -> bool:
    """Return True if client `If-None-Match` matches weak/strong `etag`."""
    raw_hdr = (request.headers.get("if-none-match") or "").strip()
    if not raw_hdr:
        return False
    if raw_hdr == "*":
        return True
    target_norm = etag.removeprefix("W/").strip()
    for part in raw_hdr.split(","):
        cand = part.strip()
        if cand == etag or cand.removeprefix("W/").strip() == target_norm:
            return True
    return False


def resolve_symbol_market_meta(
    symbol: str,
    sec: Security | None = None,
    *,
    market_hint: str | None = None,
) -> tuple[str, Any, str, str]:
    """Return `(region, MarketProfile, exchange, currency)` for a security."""
    hint = market_hint or (sec.market.value if sec is not None else None)
    region = infer_listing_region(symbol, hint)
    profile = get_market_profile(region)
    exchange = sec.exchange if sec and sec.exchange else infer_exchange_code(symbol)
    currency = sec.currency if sec and sec.currency else profile.currency
    return region, profile, exchange, currency


def df_to_market_bars(
    df: pl.DataFrame,
    symbol: str,
    timeframe: Timeframe,
    *,
    default_source_id: str = "local_store",
) -> list[MarketBar]:
    """Convert a Polars OHLCV DataFrame cleanly into canonical `MarketBar` entities."""
    if df.is_empty():
        return []
    return [
        MarketBar(
            symbol=symbol,
            timeframe=timeframe,
            adj_type=AdjustType.NONE,
            ts=r["ts"],
            open=r["open"],
            high=r["high"],
            low=r["low"],
            close=r["close"],
            volume=r["volume"],
            amount=r["amount"],
            source_id=r.get("source_id", default_source_id),
            data_origin=DataOrigin(r.get("data_origin", "real_provider")),
            source_interface=r.get("source_interface", ""),
            checksum=r.get("checksum", ""),
        )
        for r in df.to_dicts()
    ]


def _resolve_effective_proxy() -> str | None:
    """Resolve active outbound proxy using `api.v1.market.get_settings` (monkeypatch-safe)."""
    from api.v1 import market as market_facade  # noqa: PLC0415

    settings_fn = getattr(market_facade, "get_settings", get_settings)
    return resolve_effective_proxy(settings_fn(), include_env_fallback=True)


def _facade_settings() -> Any:
    from api.v1 import market as market_facade  # noqa: PLC0415

    return market_facade.get_settings()


async def _facade_storage() -> Any:
    from api.v1 import market as market_facade  # noqa: PLC0415

    return await market_facade.get_storage()


# =========================================================================== #
# Shared Response / Request Schemas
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


class RegionCatalogSyncRequest(BaseModel):
    region: ListingRegion = Field("US", description="Target region: US, TW, CN, HK, JP, or KR")


class RegionCatalogSyncResponse(BaseModel):
    region: ListingRegion
    synced_count: int
    total_in_region: int
    source: str
    note: str = ""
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

"""
src/analysis/cache.py
~~~~~~~~~~~~~~~~~~~~~
Analytics cache and incremental computation engine.

Features:
- Fingerprinted cache key (symbol, timeframe, adj_type, params, data_hash)
- Incremental update: computes newly appended bars using a bounded warm-up lookback window
- Automatic cache invalidation upon corporate action updates or data revisions
- Non-blocking async wrappers for FastAPI integration
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import Sequence
from typing import Any

import polars as pl
from cachetools import TTLCache

from analysis.indicators.engine import IndicatorEngine
from core.entities import AdjustType, MarketBar, Timeframe


class AnalyticsCacheManager:
    """
    Manages in-memory caching and incremental computation for technical indicators.
    """

    def __init__(self, maxsize: int = 512, ttl: int = 300) -> None:
        self._cache: TTLCache[str, pl.DataFrame] = TTLCache(maxsize=maxsize, ttl=ttl)
        self._fingerprints: dict[str, str] = {}
        self.engine = IndicatorEngine()

    @staticmethod
    def compute_data_fingerprint(bars: Sequence[MarketBar]) -> str:
        """Generate a compact cryptographic hash from bar count and latest bar timestamps/prices."""
        if not bars:
            return "empty"
        latest = bars[-1]
        earliest = bars[0]
        content = (
            f"{len(bars)}:{earliest.ts.isoformat()}:{latest.ts.isoformat()}:"
            f"{latest.close}:{latest.volume}"
        )
        return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    def build_cache_key(
        self,
        symbol: str,
        timeframe: Timeframe,
        adj_type: AdjustType,
        indicator_profile: str = "standard",
    ) -> str:
        return f"{symbol.upper()}:{timeframe.value}:{adj_type.value}:{indicator_profile}"

    def get(self, cache_key: str, current_fingerprint: str) -> pl.DataFrame | None:
        """Retrieve cached DataFrame if fingerprint matches."""
        if cache_key in self._cache and self._fingerprints.get(cache_key) == current_fingerprint:
            return self._cache[cache_key]
        return None

    def put(self, cache_key: str, fingerprint: str, df: pl.DataFrame) -> None:
        """Store computed DataFrame in cache."""
        self._cache[cache_key] = df
        self._fingerprints[cache_key] = fingerprint

    def invalidate(self, symbol: str) -> int:
        """Invalidate all cache entries associated with a symbol."""
        clean = symbol.upper()
        keys_to_del = [k for k in list(self._cache) if k.startswith(clean + ":")]
        for k in keys_to_del:
            self._cache.pop(k, None)
            self._fingerprints.pop(k, None)
        return len(keys_to_del)

    def invalidate_all(self) -> None:
        """Clear all cached indicators."""
        self._cache.clear()
        self._fingerprints.clear()

    def get_or_compute(
        self,
        symbol: str,
        timeframe: Timeframe,
        adj_type: AdjustType,
        bars: Sequence[MarketBar],
        indicator_profile: str = "standard",
        **kwargs: Any,
    ) -> tuple[pl.DataFrame, bool]:
        """
        Retrieve from cache or perform computation (incremental if possible).

        Returns:
        --------
        tuple[pl.DataFrame, bool]: (result_df, is_cached_hit)
        """
        if not bars:
            return pl.DataFrame(), False

        cache_key = self.build_cache_key(symbol, timeframe, adj_type, indicator_profile)
        current_fp = self.compute_data_fingerprint(bars)

        cached_df = self.get(cache_key, current_fp)
        if cached_df is not None:
            return cached_df, True

        # Check if we have an older version in cache that can be incrementally updated
        older_df = self._cache.get(cache_key)
        if older_df is not None and not older_df.is_empty() and len(bars) > len(older_df):
            new_bars = bars[len(older_df) :]
            full_df = self.engine.compute_incremental(older_df, new_bars, **kwargs)
            self.put(cache_key, current_fp, full_df)
            return full_df, False

        # Full computation
        full_df = self.engine.compute_all(bars, **kwargs)
        self.put(cache_key, current_fp, full_df)
        return full_df, False

    async def get_or_compute_async(
        self,
        symbol: str,
        timeframe: Timeframe,
        adj_type: AdjustType,
        bars: Sequence[MarketBar],
        indicator_profile: str = "standard",
        **kwargs: Any,
    ) -> tuple[pl.DataFrame, bool]:
        """Non-blocking async runner using threadpool executor."""
        return await asyncio.to_thread(
            self.get_or_compute,
            symbol,
            timeframe,
            adj_type,
            bars,
            indicator_profile,
            **kwargs,
        )


async def warmup_storage_and_watchlist_caches(
    storage: Any,
    analytics_cache: AnalyticsCacheManager | None = None,
    *,
    max_watchlist_symbols: int = 20,
    lookback_days: int = 180,
) -> dict[str, int]:
    """
    Non-blocking startup pre-warmer: loads local security catalog overview and
    pre-warms latest watchlist daily bars & indicators into memory LRU cache.
    """
    from datetime import UTC, datetime, timedelta

    from core.entities import DataOrigin

    warmed_symbols = 0
    security_count = 0
    try:
        overview = await storage.sqlite.get_storage_overview()
        security_count = int(overview.get("cached_securities_count", 0))
        watchlist = await storage.sqlite.list_watchlist()
        symbols = [
            str(item["symbol"]).upper().strip()
            for item in watchlist[: max(0, int(max_watchlist_symbols))]
            if item.get("symbol")
        ]
        if not symbols:
            return {"securities": security_count, "warmed_symbols": 0}

        latest_raw = overview.get("latest_bar_date")
        end_dt = datetime.now(UTC)
        if latest_raw:
            with contextlib.suppress(ValueError):
                parsed_latest = datetime.fromisoformat(str(latest_raw))
                if parsed_latest.tzinfo is None:
                    parsed_latest = parsed_latest.replace(tzinfo=UTC)
                end_dt = max(end_dt, parsed_latest) if parsed_latest > end_dt else parsed_latest
        start_dt = end_dt - timedelta(days=max(30, int(lookback_days)))
        panel = await asyncio.to_thread(
            storage.read_panel,
            symbols,
            start_dt,
            end_dt,
            None,
            "1d",
            "none",
        )
        if panel.is_empty():
            return {"securities": security_count, "warmed_symbols": 0}

        cache_mgr = analytics_cache or AnalyticsCacheManager()

        def _parse_origin(raw_val: Any) -> DataOrigin:
            txt = str(raw_val or "unknown").strip()
            if txt.startswith("DataOrigin."):
                txt = txt.split(".", 1)[1].lower()
            try:
                return DataOrigin(txt)
            except ValueError:
                return DataOrigin.UNKNOWN

        for sym in sorted(set(panel["symbol"].to_list())):
            sym_df = panel.filter(pl.col("symbol") == sym).sort("ts")
            if sym_df.is_empty():
                continue
            bars = [
                MarketBar(
                    symbol=r["symbol"],
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=r["ts"],
                    open=float(r["open"]),
                    high=float(r["high"]),
                    low=float(r["low"]),
                    close=float(r["close"]),
                    volume=float(r["volume"]),
                    amount=float(r["amount"]),
                    source_id=str(r.get("source_id") or "local"),
                    data_origin=_parse_origin(r.get("data_origin")),
                    source_interface=str(r.get("source_interface") or ""),
                    checksum=str(r.get("checksum") or ""),
                    fetched_at=r["fetched_at"],
                )
                for r in sym_df.to_dicts()
            ]
            if bars:
                await cache_mgr.get_or_compute_async(sym, Timeframe.D1, AdjustType.NONE, bars)
                warmed_symbols += 1
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Warmup cache skipped: %s", exc, exc_info=True)
        return {"securities": security_count, "warmed_symbols": warmed_symbols}
    return {"securities": security_count, "warmed_symbols": warmed_symbols}

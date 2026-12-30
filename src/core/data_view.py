"""
src/core/data_view.py
~~~~~~~~~~~~~~~~~~~~~
Unified immutable bar view (`DataView`) guaranteeing consistent adjustment
(`adj_type="qfq"` by default) across ML training, walk-forward evaluation,
prediction inference, and portfolio AI health briefs (`v0.9.1`).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import polars as pl

from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from core.security import validate_symbol

if TYPE_CHECKING:
    from storage.composite_engine import CompositeStorageEngine


def _parse_origin(raw_val: Any) -> DataOrigin:
    txt = str(raw_val or "unknown").strip()
    if txt.startswith("DataOrigin."):
        txt = txt.split(".", 1)[1].lower()
    try:
        return DataOrigin(txt)
    except ValueError:
        return DataOrigin.UNKNOWN


def compute_bars_fingerprint(
    bars: Sequence[MarketBar],
    adj_type: AdjustType = AdjustType.QFQ,
) -> str:
    """Compute a deterministic fingerprint encoding bar sequence identity and adj_type."""
    if not bars:
        return f"empty:{adj_type.value}"
    first = bars[0]
    mid = bars[len(bars) // 2]
    last = bars[-1]
    raw = (
        f"{adj_type.value}:{len(bars)}:"
        f"{first.ts.isoformat()}:{first.close}:"
        f"{mid.ts.isoformat()}:{mid.close}:"
        f"{last.ts.isoformat()}:{last.close}:{last.volume}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class DataView:
    """Immutable snapshot of chronological OHLCV bars under a single adjustment basis."""

    symbol: str
    timeframe: Timeframe
    adj_type: AdjustType
    bars: tuple[MarketBar, ...]
    as_of: datetime | None
    fingerprint: str

    def bars_list(self) -> list[MarketBar]:
        """Return a mutable list copy preserving chronological order."""
        return list(self.bars)

    def to_polars(self) -> pl.DataFrame:
        """Convert stored `MarketBar` tuple into canonical Polars DataFrame."""
        if not self.bars:
            return pl.DataFrame()
        return pl.DataFrame(
            [
                {
                    "symbol": b.symbol,
                    "timeframe": b.timeframe.value,
                    "adj_type": b.adj_type.value,
                    "ts": b.ts,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                    "amount": b.amount,
                    "source_id": b.source_id,
                    "data_origin": b.data_origin.value,
                    "source_interface": b.source_interface,
                    "checksum": b.checksum,
                    "fetched_at": b.fetched_at,
                }
                for b in self.bars
            ]
        ).sort("ts")


def _df_to_bars(
    df: pl.DataFrame,
    *,
    symbol: str,
    timeframe: Timeframe,
    adj_type: AdjustType,
) -> list[MarketBar]:
    if df is None or df.is_empty():
        return []
    rows = sorted(df.to_dicts(), key=lambda r: str(r.get("ts") or ""))
    bars: list[MarketBar] = []
    for r in rows:
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=timeframe,
                adj_type=adj_type,
                ts=r["ts"],
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
                amount=float(r.get("amount") or 0.0),
                source_id=str(r.get("source_id") or "local_store"),
                data_origin=_parse_origin(r.get("data_origin")),
                source_interface=str(r.get("source_interface") or "local_store"),
                checksum=str(r.get("checksum") or ""),
                fetched_at=r.get("fetched_at") or datetime.now(UTC),
            )
        )
    return bars


async def aload_data_view(
    storage: CompositeStorageEngine,
    symbol: str,
    *,
    timeframe: Timeframe = Timeframe.D1,
    adj_type: AdjustType = AdjustType.QFQ,
    years: int = 10,
    limit: int | None = None,
    allow_raw_fallback: bool = True,
) -> DataView:
    """
    Load an immutable `DataView` using unified `read_panel(..., adj_type=adj_type.value)`
    so corporate-action adjustments are applied consistently across training and inference.
    """
    clean_symbol = validate_symbol(symbol)
    now = datetime.now(UTC)
    start_dt = now - timedelta(days=365 * max(1, years))

    if hasattr(storage, "aread_panel"):
        panel_df = await storage.aread_panel(
            symbols=[clean_symbol],
            start_date=start_dt,
            end_date=now,
            timeframe=timeframe.value,
            adj_type=adj_type.value,
        )
    else:
        panel_fn = functools.partial(
            storage.read_panel,
            symbols=[clean_symbol],
            start_date=start_dt,
            end_date=now,
            timeframe=timeframe.value,
            adj_type=adj_type.value,
        )
        panel_df = await asyncio.to_thread(panel_fn)

    bars: list[MarketBar] = []
    if panel_df is not None and not panel_df.is_empty():
        bars = _df_to_bars(panel_df, symbol=clean_symbol, timeframe=timeframe, adj_type=adj_type)
    elif allow_raw_fallback:
        raw_df = await storage.read_bars(
            symbol=clean_symbol,
            timeframe=timeframe,
            start=start_dt,
            end=now,
        )
        if raw_df is not None and not raw_df.is_empty():
            bars = _df_to_bars(raw_df, symbol=clean_symbol, timeframe=timeframe, adj_type=adj_type)

    if limit is not None and limit > 0 and len(bars) > limit:
        bars = bars[-limit:]

    bars_tuple = tuple(bars)
    as_of = bars_tuple[-1].ts if bars_tuple else None
    fp = compute_bars_fingerprint(bars_tuple, adj_type=adj_type)
    return DataView(
        symbol=clean_symbol,
        timeframe=timeframe,
        adj_type=adj_type,
        bars=bars_tuple,
        as_of=as_of,
        fingerprint=fp,
    )

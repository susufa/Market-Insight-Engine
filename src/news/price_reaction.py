"""Real local T-1/T0/T+1 price-volume reaction extractor for news AI analysis."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from core.entities import Timeframe
from core.market_profile import get_market_profile, infer_listing_region, to_exchange_trade_date
from core.security import validate_symbol
from news.analyzer_schemas import PricePointSnapshot, SymbolPriceReactionSnapshot

if TYPE_CHECKING:
    from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)


def _parse_utc_datetime(raw: datetime | str) -> datetime:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    clean = str(raw or "").strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _exchange_close_hm(region: str) -> tuple[int, int]:
    prof = get_market_profile(region)
    return int(prof.close_hour), int(prof.close_minute)


def _compute_volume_ratio(volumes: Sequence[float], idx: int) -> float | None:
    if idx < 0 or idx >= len(volumes):
        return None
    cur_vol = float(volumes[idx])
    if cur_vol < 0:
        return None
    start_idx = max(0, idx - 19)
    window = [float(v) for v in volumes[start_idx : idx + 1] if v is not None and float(v) > 0]
    if not window:
        return None
    ma20 = sum(window) / len(window)
    if ma20 <= 0:
        return None
    return round(cur_vol / ma20, 2)


class PriceReactionExtractor:
    """
    Extracts real local `T-1`, `T0`, and `T+1` price-volume snapshots from
    `CompositeStorageEngine` aligned to each symbol's `MarketProfile` timezone.
    Never invents OHLCV values when local market bars are absent.
    """

    async def extract(
        self,
        related_symbols: Sequence[str],
        published_at: datetime | str,
        storage: CompositeStorageEngine | None,
        *,
        max_symbols: int = 5,
    ) -> list[SymbolPriceReactionSnapshot]:
        pub_dt = _parse_utc_datetime(published_at)
        cleaned: list[str] = []
        for raw_sym in related_symbols:
            s = str(raw_sym or "").strip().upper()
            if not s or s in cleaned:
                continue
            with contextlib.suppress(Exception):
                cleaned.append(validate_symbol(s))
            if len(cleaned) >= max_symbols:
                break

        snapshots: list[SymbolPriceReactionSnapshot] = []
        for sym in cleaned:
            snapshots.append(await self._extract_symbol(sym, pub_dt, storage))
        return snapshots

    async def _extract_symbol(
        self,
        symbol: str,
        pub_dt: datetime,
        storage: CompositeStorageEngine | None,
    ) -> SymbolPriceReactionSnapshot:
        region = infer_listing_region(symbol)
        event_trade_date = to_exchange_trade_date(pub_dt, region)
        profile = get_market_profile(region)
        local_pub = pub_dt.astimezone(profile.zoneinfo())
        close_h, close_m = _exchange_close_hm(region)
        after_hours = (local_pub.hour, local_pub.minute) > (close_h, close_m)

        if storage is None:
            return SymbolPriceReactionSnapshot(
                symbol=symbol,
                region=region,
                data_available=False,
                event_trade_date=event_trade_date,
                after_hours=after_hours,
                note="尚无本地行情数据（待拉取日线后验证）。",
            )

        start_dt = pub_dt - timedelta(days=75)
        end_dt = max(pub_dt + timedelta(days=25), datetime.now(UTC) + timedelta(days=1))
        try:
            df = await storage.read_bars(symbol, Timeframe.D1, start_dt, end_dt)
        except Exception as exc:
            logger.debug("PriceReactionExtractor read_bars(%s) missed: %s", symbol, exc)
            return SymbolPriceReactionSnapshot(
                symbol=symbol,
                region=region,
                data_available=False,
                event_trade_date=event_trade_date,
                after_hours=after_hours,
                note="尚无本地行情数据（待拉取日线后验证）。",
            )

        if df is None or df.height == 0:
            return SymbolPriceReactionSnapshot(
                symbol=symbol,
                region=region,
                data_available=False,
                event_trade_date=event_trade_date,
                after_hours=after_hours,
                note="尚无本地行情数据（待拉取日线后验证）。",
            )

        rows = sorted(df.to_dicts(), key=lambda r: str(r.get("ts") or ""))
        trade_dates: list[str] = []
        closes: list[float] = []
        opens: list[float] = []
        volumes: list[float] = []
        for r in rows:
            try:
                td = to_exchange_trade_date(r["ts"], region)
            except Exception:
                td = str(r.get("ts") or "")[:10]
            trade_dates.append(td)
            closes.append(float(r.get("close") or 0.0))
            opens.append(float(r.get("open") or r.get("close") or 0.0))
            volumes.append(float(r.get("volume") or 0.0))

        def _make_point(idx: int) -> PricePointSnapshot | None:
            if idx < 0 or idx >= len(rows):
                return None
            c = closes[idx]
            prev_c = closes[idx - 1] if idx > 0 else None
            pct = (
                round(((c - prev_c) / prev_c) * 100.0, 2)
                if prev_c is not None and prev_c > 0
                else None
            )
            return PricePointSnapshot(
                trade_date=trade_dates[idx],
                open=round(opens[idx], 4),
                close=round(c, 4),
                pct_change=pct,
                volume=round(volumes[idx], 2),
                volume_ratio=_compute_volume_ratio(volumes, idx),
            )

        t0_idx: int | None = None
        for idx, td in enumerate(trade_dates):
            if td == event_trade_date:
                if after_hours:
                    if idx + 1 < len(trade_dates):
                        t0_idx = idx + 1
                    else:
                        # Published after close on last bar -> T-1 is close, T0 pending.
                        return SymbolPriceReactionSnapshot(
                            symbol=symbol,
                            region=region,
                            data_available=True,
                            event_trade_date=event_trade_date,
                            after_hours=True,
                            t_minus_1=_make_point(idx),
                            t_0=None,
                            t_plus_1=None,
                            latest_close=round(closes[-1], 4),
                            latest_trade_date=trade_dates[-1],
                            note="盘后发布，下一反应交易日（T0）行情尚待更新验证。",
                        )
                else:
                    t0_idx = idx
                break
            if td > event_trade_date:
                t0_idx = idx
                break

        if t0_idx is None:
            # All stored bars precede `event_trade_date` -> T0 not yet synced locally
            return SymbolPriceReactionSnapshot(
                symbol=symbol,
                region=region,
                data_available=False,
                event_trade_date=event_trade_date,
                after_hours=after_hours,
                t_minus_1=_make_point(len(rows) - 1),
                latest_close=round(closes[-1], 4),
                latest_trade_date=trade_dates[-1],
                note=(
                    f"本地最新行情仅至 {trade_dates[-1]}，"
                    f"事件日（{event_trade_date}）行情尚未拉取/待验证。"
                ),
            )

        t_minus_1 = _make_point(t0_idx - 1) if t0_idx - 1 >= 0 else None
        t_0 = _make_point(t0_idx)
        t_plus_1 = _make_point(t0_idx + 1) if t0_idx + 1 < len(rows) else None
        is_fallback = False
        note_parts: list[str] = []
        if after_hours:
            note_parts.append(f"盘后发布，已对齐次一交易日 {trade_dates[t0_idx]} 为 T0。")
        if t_plus_1 is None:
            note_parts.append("T+1 交易日行情尚未到来或未同步。")
            if t0_idx < len(rows) - 1:
                t_plus_1 = _make_point(len(rows) - 1)
                is_fallback = True

        return SymbolPriceReactionSnapshot(
            symbol=symbol,
            region=region,
            data_available=True,
            event_trade_date=event_trade_date,
            after_hours=after_hours,
            t_minus_1=t_minus_1,
            t_0=t_0,
            t_plus_1=t_plus_1,
            latest_close=round(closes[-1], 4),
            latest_trade_date=trade_dates[-1],
            t_plus_1_is_latest_fallback=is_fallback,
            note=" ".join(note_parts) if note_parts else "已提取完整 T-1/T0/T+1 本地量价快照。",
        )



__all__ = ["PriceReactionExtractor"]

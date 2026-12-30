"""
src/api/v1/market_bars.py
~~~~~~~~~~~~~~~~~~~~~~~~~
OHLCV bar query, on-demand intraday acquisition, and latest quote endpoints.
Offloads adjustment/resampling/VWAP to `compute_executor` and uses columnar
DataFrame conversion on intraday & unadjusted daily fast paths.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl
from fastapi import APIRouter, Depends, HTTPException, Query

from acquisition.factory import build_provider_registry
from acquisition.service import AcquisitionService
from analysis.adjustment import compute_adjusted_bars
from analysis.indicators.engine import IndicatorEngine, compute_session_vwap
from analysis.resample import aggregate_bars
from api.auth import require_auth
from api.rate_limit import rate_limit_write
from api.v1.market_common import (
    _QUOTE_TAIL_COLUMNS,
    BarItem,
    BarsResponse,
    IntradayFetchRequest,
    IntradayFetchResponse,
    QuoteResponse,
    _facade_settings,
    _facade_storage,
    df_to_market_bars,
    resolve_symbol_market_meta,
)
from core.entities import (
    AdjustType,
    DataOrigin,
    MarketBar,
    Timeframe,
)
from core.exceptions import InvalidRequestError
from core.executors import run_in_compute_executor
from core.market_profile import (
    check_index_price_plausibility,
    is_index_symbol,
    to_exchange_trade_date,
)
from core.security import validate_date_range, validate_symbol

logger = logging.getLogger(__name__)

router = APIRouter()


def _compute_vwap_series(bars: list[MarketBar], exchange_tz: str) -> list[float | None]:
    """Compute session-reset VWAP series matching each bar index."""
    if not bars:
        return []
    df = IndicatorEngine.bars_to_dataframe(bars)
    vwap_series = compute_session_vwap(df, exchange_tz=exchange_tz)
    return [float(v) if v is not None else None for v in vwap_series.to_list()]


def _df_to_bar_items_columnar(
    df: pl.DataFrame,
    *,
    vwap_series: pl.Series | None = None,
) -> list[BarItem]:
    """Build `BarItem` list straight from Polars columns with zero intermediate dicts."""
    if df.is_empty():
        return []
    ts_col = df["ts"].to_list()
    open_col = df["open"].to_list()
    high_col = df["high"].to_list()
    low_col = df["low"].to_list()
    close_col = df["close"].to_list()
    vol_col = df["volume"].to_list()
    amt_col = df["amount"].to_list()
    vwap_col = (
        [float(v) if v is not None else None for v in vwap_series.to_list()]
        if vwap_series is not None
        else [None] * len(ts_col)
    )
    return [
        BarItem(
            ts=ts,
            open=op,
            high=hi,
            low=lo,
            close=cl,
            volume=vo,
            amount=am,
            vwap=vw,
        )
        for ts, op, hi, lo, cl, vo, am, vw in zip(
            ts_col, open_col, high_col, low_col, close_col, vol_col, amt_col, vwap_col,
            strict=True,
        )
    ]


def _compute_intraday_bar_items_sync(
    raw_df: pl.DataFrame,
    exchange_tz: str,
    limit: int,
) -> tuple[list[BarItem], datetime | None, str, str, str, list[float]]:
    """Compute columnar session VWAP directly on `raw_df` without MarketBar round-trips."""
    sorted_df = raw_df.sort("ts") if "ts" in raw_df.columns else raw_df
    if sorted_df.height > limit:
        sorted_df = sorted_df.tail(limit)
    vwap_s = compute_session_vwap(sorted_df, exchange_tz=exchange_tz)
    items = _df_to_bar_items_columnar(sorted_df, vwap_series=vwap_s)
    last_ts = sorted_df["ts"][-1] if sorted_df.height > 0 else None
    first_source = (
        str(sorted_df["source_id"][0])
        if "source_id" in sorted_df.columns and sorted_df.height > 0
        else "local_store"
    )
    first_origin = (
        str(sorted_df["data_origin"][0])
        if "data_origin" in sorted_df.columns and sorted_df.height > 0
        else "unknown"
    )
    first_iface = (
        str(sorted_df["source_interface"][0])
        if "source_interface" in sorted_df.columns and sorted_df.height > 0
        else ""
    )
    last_checksum = (
        str(sorted_df["checksum"][-1])
        if "checksum" in sorted_df.columns and sorted_df.height > 0
        else ""
    )
    tail_closes = [float(v) for v in sorted_df["close"].tail(5).to_list() if v is not None]
    return items, last_ts, first_source, first_origin, f"{first_iface}|{last_checksum}", tail_closes


def _transform_daily_bars_sync(
    raw_df: pl.DataFrame,
    symbol: str,
    timeframe: Timeframe,
    adj_type: AdjustType,
    events: list[Any],
    limit: int,
) -> tuple[list[BarItem], datetime | None, str, str, str, str, list[float]]:
    """Run adjustment + resampling + slice inside `compute_executor`."""
    if adj_type == AdjustType.NONE and timeframe == Timeframe.D1:
        sorted_df = raw_df.sort("ts") if "ts" in raw_df.columns else raw_df
        final_df = sorted_df.tail(limit) if sorted_df.height > limit else sorted_df
        items = _df_to_bar_items_columnar(final_df)
        last_ts = final_df["ts"][-1] if final_df.height > 0 else None
        first_src = (
            str(final_df["source_id"][0])
            if "source_id" in final_df.columns and final_df.height > 0
            else "local_store"
        )
        first_orig = (
            str(final_df["data_origin"][0])
            if "data_origin" in final_df.columns and final_df.height > 0
            else "unknown"
        )
        first_iface = (
            str(final_df["source_interface"][0])
            if "source_interface" in final_df.columns and final_df.height > 0
            else ""
        )
        last_ck = (
            str(final_df["checksum"][-1])
            if "checksum" in final_df.columns and final_df.height > 0
            else ""
        )
        tail_closes = [float(v) for v in final_df["close"].tail(5).to_list() if v is not None]
        return items, last_ts, first_src, first_orig, first_iface, last_ck, tail_closes

    raw_bars = df_to_market_bars(raw_df, symbol, Timeframe.D1)
    adjusted_bars = (
        compute_adjusted_bars(raw_bars, events, adj_type)
        if adj_type != AdjustType.NONE
        else raw_bars
    )
    resampled_bars = aggregate_bars(adjusted_bars, timeframe)
    final_bars = resampled_bars[-limit:] if len(resampled_bars) > limit else resampled_bars
    items = [
        BarItem(
            ts=b.ts,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            amount=b.amount,
            vwap=None,
        )
        for b in final_bars
    ]
    first_bar = final_bars[0] if final_bars else None
    last_bar = final_bars[-1] if final_bars else None
    tail_closes = [float(b.close) for b in final_bars[-5:]]
    return (
        items,
        last_bar.ts if last_bar else None,
        first_bar.source_id if first_bar else "local_store",
        str(getattr(first_bar, "data_origin", "unknown")) if first_bar else "unknown",
        str(getattr(first_bar, "source_interface", "")) if first_bar else "",
        last_bar.checksum if last_bar else "",
        tail_closes,
    )


def _df_contains_synthetic(df: pl.DataFrame) -> bool:
    """Vectorized synthetic-origin guard for production/unknown environments."""
    if df.is_empty():
        return False
    if "data_origin" in df.columns:
        has_synth_origin = bool(
            (df["data_origin"].cast(pl.String) == DataOrigin.SYNTHETIC_TEST.value).any()
        )
        if has_synth_origin:
            return True
    if "source_id" in df.columns:
        has_mock_src = bool(df["source_id"].cast(pl.String).is_in(["mock", "mock_synth"]).any())
        if has_mock_src:
            return True
    return False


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
    from api.v1 import market as market_facade  # noqa: PLC0415

    clean_symbol = validate_symbol(symbol)
    settings = _facade_settings()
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
    storage = await _facade_storage()

    cache_key = (
        clean_symbol,
        timeframe.value,
        adj_type.value,
        start.isoformat() if start else "",
        end.isoformat() if end else "",
        limit,
    )
    cached_data = market_facade._bars_cache.get(cache_key)
    if cached_data is not None:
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

    raw_df = await storage.read_bars(
        symbol=clean_symbol,
        timeframe=timeframe if is_intraday else Timeframe.D1,
        start=range_start,
        end=range_end,
    )

    sec = await storage.get_security(clean_symbol)
    region, profile, exchange, currency = resolve_symbol_market_meta(clean_symbol, sec)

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

    if settings.is_production_or_unknown and _df_contains_synthetic(raw_df):
        raise HTTPException(
            status_code=403,
            detail="Synthetic market data cannot be served in production or unknown environments.",
        )

    if is_intraday:
        (
            bar_items,
            last_ts,
            source_id_val,
            data_origin_val,
            iface_ck,
            tail_closes,
        ) = await run_in_compute_executor(
            _compute_intraday_bar_items_sync,
            raw_df,
            profile.timezone,
            limit,
        )
        source_interface_val, last_checksum = iface_ck.split("|", 1)
    else:
        events: list[Any] = []
        if adj_type != AdjustType.NONE:
            events = await storage.read_adjustment_events(
                symbol=clean_symbol,
                start=datetime(2000, 1, 1, tzinfo=UTC),
                end=range_end,
            )
        (
            bar_items,
            last_ts,
            source_id_val,
            data_origin_val,
            source_interface_val,
            last_checksum,
            tail_closes,
        ) = await run_in_compute_executor(
            _transform_daily_bars_sync,
            raw_df,
            clean_symbol,
            timeframe,
            adj_type,
            events,
            limit,
        )

    last_trade_date_str = to_exchange_trade_date(last_ts, region) if last_ts else None
    quality_status = "PASS"
    if (
        is_index_symbol(clean_symbol)
        and tail_closes
        and not check_index_price_plausibility(clean_symbol, tail_closes)
    ):
        logger.warning(
            "Local stored index bars for %s failed plausibility check (%s); "
            "possible stale equity collision.",
            clean_symbol,
            [round(v, 2) for v in tail_closes],
        )
        quality_status = "WARNING"

    data_fp_val = (
        hashlib.sha256(f"{clean_symbol}:{len(bar_items)}:{last_checksum}".encode()).hexdigest()[:16]
        if last_ts is not None
        else ""
    )

    result_dict: dict[str, Any] = {
        "symbol": clean_symbol,
        "timeframe": timeframe.value,
        "adj_type": adj_type.value,
        "count": len(bar_items),
        "data_quality_status": quality_status,
        "source_id": source_id_val,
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

    market_facade._bars_cache[cache_key] = result_dict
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
    from api.v1 import acquisition as acq_api  # noqa: PLC0415
    from api.v1 import market as market_facade  # noqa: PLC0415

    clean_symbol = validate_symbol(req.symbol)
    if not req.timeframe.is_intraday():
        raise InvalidRequestError(
            f"Timeframe '{req.timeframe.value}' is not intraday; use 1m/5m/15m/30m/60m/1h."
        )

    settings = _facade_settings()
    storage = await _facade_storage()
    sec = await storage.get_security(clean_symbol)
    region, profile, exchange, currency = resolve_symbol_market_meta(clean_symbol, sec)

    retention_days = (
        settings.storage_intraday_1m_retention_days
        if req.timeframe == Timeframe.M1
        else settings.storage_intraday_retention_days
    )
    default_days = (
        min(5, retention_days) if req.timeframe == Timeframe.M1 else min(15, retention_days)
    )
    eff_days = max(1, min(int(req.days or default_days), retention_days))
    end_dt = datetime.now(UTC)
    start_dt = end_dt - timedelta(days=eff_days)

    active_mgr = getattr(acq_api, "_task_manager", None)
    if (
        active_mgr is not None
        and active_mgr.service.registry.environment == settings.env
        and active_mgr.service.registry.allow_mock == settings.mock_data_allowed
    ):
        registry = active_mgr.service.registry
    else:
        registry = build_provider_registry(settings)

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

    market_facade.invalidate_bars_cache(clean_symbol)

    read_start = end_dt - timedelta(days=max(retention_days * 2, 90))
    stored_df = await storage.read_bars(
        symbol=clean_symbol,
        timeframe=req.timeframe,
        start=read_start,
        end=end_dt,
    )
    default_source = acquired_bars[0].source_id if acquired_bars else "intraday_provider"
    if not stored_df.is_empty():
        (
            bar_items,
            _last_ts,
            source_id_val,
            _origin,
            iface_ck,
            _closes,
        ) = await run_in_compute_executor(
            _compute_intraday_bar_items_sync,
            stored_df,
            profile.timezone,
            5000,
        )
        source_interface_val = iface_ck.split("|", 1)[0]
    else:
        vwap_values = await run_in_compute_executor(
            _compute_vwap_series, acquired_bars, profile.timezone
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
                vwap=vw,
            )
            for b, vw in zip(acquired_bars, vwap_values, strict=True)
        ]
        first_bar = acquired_bars[0] if acquired_bars else None
        source_id_val = first_bar.source_id if first_bar else default_source
        source_interface_val = first_bar.source_interface if first_bar else ""

    return IntradayFetchResponse(
        symbol=clean_symbol,
        timeframe=req.timeframe.value,
        count=len(bar_items),
        bars=bar_items,
        source_id=source_id_val or default_source,
        source_interface=source_interface_val,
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
    storage = await _facade_storage()
    settings = _facade_settings()
    epoch_cache = getattr(storage, "epoch_cache", None)
    write_epoch = int(getattr(storage, "write_epoch", 0))
    cache_key = f"{clean_symbol}|prod={int(settings.is_production_or_unknown)}"
    if epoch_cache is not None:
        hit_quote, cached_quote = epoch_cache.get(write_epoch, "quote", cache_key)
        if hit_quote and isinstance(cached_quote, QuoteResponse):
            return cached_quote

    if hasattr(storage, "aread_tail"):
        raw_df = await storage.aread_tail(
            clean_symbol,
            Timeframe.D1,
            2,
            columns=_QUOTE_TAIL_COLUMNS,
            end=datetime.now(UTC) + timedelta(days=1),
        )
    else:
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
    if settings.is_production_or_unknown and (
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
    region, profile, exchange, currency = resolve_symbol_market_meta(clean_symbol, sec)
    last_trade_date_str = to_exchange_trade_date(ts, region)
    if is_index_symbol(clean_symbol) and not check_index_price_plausibility(
        clean_symbol, [last_price]
    ):
        logger.warning(
            "Quote for index %s has implausible close %.2f; suspected equity collision.",
            clean_symbol,
            last_price,
        )

    resp = QuoteResponse(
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
    if epoch_cache is not None:
        epoch_cache.set(write_epoch, "quote", cache_key, resp)
    return resp

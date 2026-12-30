"""
src/api/v1/analysis.py
~~~~~~~~~~~~~~~~~~~~~~
High-performance analytics endpoints:
- GET /api/v1/analysis/indicators           : Full suite of vectorized technical indicators
- GET /api/v1/analysis/breadth              : Cross-sectional market breadth & statistics
- GET /api/v1/analysis/sectors              : Sector rankings & constituent distributions
- GET /api/v1/analysis/relative-performance : Beta, Alpha, Correlation against benchmark
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from analysis.adjustment import compute_adjusted_bars
from analysis.breadth import StockSnapshot, compute_market_breadth
from analysis.cache import AnalyticsCacheManager
from analysis.relative_performance import compute_relative_performance
from analysis.resample import aggregate_bars
from analysis.sectors import SectorConstituentQuote, analyze_sectors
from api.auth import require_read_auth_if_configured
from api.rate_limit import rate_limit_heavy, rate_limit_read
from api.v1 import analysis_backtest as _analysis_backtest
from api.v1.market import _matches_etag, get_storage
from config import get_settings
from core.entities import (
    AdjustType,
    Market,
    MarketBar,
    Timeframe,
)
from core.executors import run_in_compute_executor
from core.market_profile import get_market_profile, infer_listing_region
from core.security import validate_symbol
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/analysis",
    tags=["Analytics & Technical Indicators"],
    dependencies=[Depends(require_read_auth_if_configured)],
)
router.include_router(_analysis_backtest.router)

# Global analytics cache manager synchronized with runtime settings
_init_settings = get_settings()
_analytics_cache = AnalyticsCacheManager(
    maxsize=max(64, int(_init_settings.cache_max_size)),
    ttl=max(30, int(_init_settings.cache_ttl_seconds)),
)


# =========================================================================== #
# Response Schemas
# =========================================================================== #


class IndicatorRow(BaseModel):
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    # Moving averages
    ma_5: float | None = None
    ma_10: float | None = None
    ma_20: float | None = None
    ma_60: float | None = None
    # Exponential MAs
    ema_12: float | None = None
    ema_26: float | None = None
    # MACD
    macd_dif: float | None = None
    macd_dea: float | None = None
    macd_hist: float | None = None
    # RSI
    rsi_6: float | None = None
    rsi_12: float | None = None
    rsi_14: float | None = None
    rsi_24: float | None = None
    # KDJ
    kdj_k: float | None = None
    kdj_d: float | None = None
    kdj_j: float | None = None
    # Bollinger Bands
    boll_upper: float | None = None
    boll_mid: float | None = None
    boll_lower: float | None = None
    # ATR
    atr_14: float | None = None
    # Session-reset VWAP
    vwap: float | None = None


class IndicatorsResponse(BaseModel):
    symbol: str
    timeframe: str
    adj_type: str
    count: int
    is_cached: bool
    rows: list[IndicatorRow]


class BreadthResponse(BaseModel):
    trade_date: datetime
    market: str
    total_universe_count: int
    active_traded_count: int
    suspended_count: int
    missing_count: int
    advance_count: int
    decline_count: int
    flat_count: int
    advance_ratio: float
    decline_ratio: float
    median_change_pct: float
    mean_change_pct: float
    limit_up_count: int
    limit_down_count: int
    distribution: dict[str, int]
    coverage_rate: float
    survivorship_bias_warning: str


class SectorSummaryItem(BaseModel):
    sector_name: str
    constituent_count: int
    active_count: int
    suspended_count: int
    advance_count: int
    decline_count: int
    flat_count: int
    avg_change_pct: float
    total_volume: float
    total_amount: float
    relative_strength_vs_bench: float
    top_performer: str
    top_performer_pct: float
    worst_performer: str
    worst_performer_pct: float
    constituents_source: str
    updated_at: datetime


class SectorsResponse(BaseModel):
    benchmark_symbol: str
    total_sectors: int
    sectors: list[SectorSummaryItem]
    hint: str | None = None


class RelativePerformanceResponse(BaseModel):
    symbol: str
    benchmark_symbol: str
    sample_count: int
    start_date: datetime
    end_date: datetime
    beta: float
    alpha_annualized: float
    correlation: float
    r_squared: float
    stock_annualized_return: float
    benchmark_annualized_return: float
    stock_volatility_annualized: float
    benchmark_volatility_annualized: float
    cumulative_excess_return: float


# =========================================================================== #
# Helper to read bars with adjustment and resampling
# =========================================================================== #


_INDICATOR_TAIL_COLUMNS: tuple[str, ...] = (
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "source_id",
)


def _compute_raw_tail_budget(timeframe: Timeframe, limit: int) -> int:
    """Compute bounded daily/intraday bar count needed to produce `limit` full bars (`M02`)."""
    n = max(10, int(limit))
    if timeframe == Timeframe.W1:
        return n * 6 + 90
    if timeframe == Timeframe.MN1:
        return n * 24 + 120
    if timeframe == Timeframe.Q1:
        return n * 68 + 180
    if timeframe == Timeframe.Y1:
        return n * 265 + 320
    return n + 60


async def _load_bars(
    storage: CompositeStorageEngine,
    symbol: str,
    timeframe: Timeframe,
    adj_type: AdjustType,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 1500,
) -> list[MarketBar]:
    clean_sym = validate_symbol(symbol)
    is_intraday = timeframe.is_intraday()
    range_end = end or datetime.now(UTC)

    use_tail_pushdown = (
        start is None
        and adj_type != AdjustType.HFQ
        and hasattr(storage, "aread_tail")
    )
    if use_tail_pushdown:
        tail_budget = _compute_raw_tail_budget(timeframe, limit)
        raw_df = await storage.aread_tail(
            clean_sym,
            timeframe if is_intraday else Timeframe.D1,
            tail_budget,
            columns=_INDICATOR_TAIL_COLUMNS,
            end=range_end,
        )
    else:
        range_start = start or (
            datetime.now(UTC) - timedelta(days=90)
            if is_intraday
            else datetime(2015, 1, 1, tzinfo=UTC)
        )
        raw_df = await storage.read_bars(
            symbol=clean_sym,
            timeframe=timeframe if is_intraday else Timeframe.D1,
            start=range_start,
            end=range_end,
        )

    if raw_df.is_empty():
        return []

    raw_bars = [
        MarketBar(
            symbol=clean_sym,
            timeframe=timeframe if is_intraday else Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=r["ts"],
            open=r["open"],
            high=r["high"],
            low=r["low"],
            close=r["close"],
            volume=r["volume"],
            amount=r["amount"],
            source_id=r["source_id"],
        )
        for r in raw_df.to_dicts()
    ]

    if is_intraday:
        return raw_bars[-limit:] if len(raw_bars) > limit else raw_bars

    # Adjust (for QFQ tail pushdown, query only events >= tail start date boundary)
    if adj_type != AdjustType.NONE:
        ev_start = (
            raw_bars[0].ts.replace(hour=0, minute=0, second=0, microsecond=0)
            if use_tail_pushdown
            else datetime(2000, 1, 1, tzinfo=UTC)
        )
        events = await storage.read_adjustment_events(
            symbol=clean_sym,
            start=ev_start,
            end=range_end,
        )
        adjusted_bars = compute_adjusted_bars(raw_bars, events, adj_type)
    else:
        adjusted_bars = raw_bars

    # Resample
    resampled_bars = aggregate_bars(adjusted_bars, timeframe)
    return resampled_bars[-limit:] if len(resampled_bars) > limit else resampled_bars


# =========================================================================== #
# Endpoints
# =========================================================================== #


@router.get(
    "/indicators",
    response_model=IndicatorsResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_indicators(
    symbol: str = Query(..., description="Canonical symbol, e.g. '600519.SH'"),
    timeframe: Timeframe = Query(default=Timeframe.D1, description="Bar timeframe: 1d, 1w, 1M"),
    adj_type: AdjustType = Query(default=AdjustType.QFQ, description="Adjustment: none, qfq, hfq"),
    limit: int = Query(default=500, ge=10, le=2500),
) -> IndicatorsResponse:
    """
    Compute full suite of technical indicators with LRU caching.
    """
    clean_sym = validate_symbol(symbol)
    storage = await get_storage()

    bars = await _load_bars(storage, clean_sym, timeframe, adj_type, limit=limit)
    if not bars:
        return IndicatorsResponse(
            symbol=clean_sym,
            timeframe=timeframe.value,
            adj_type=adj_type.value,
            count=0,
            is_cached=False,
            rows=[],
        )

    sec = await storage.get_security(clean_sym)
    region = infer_listing_region(clean_sym, sec.market.value if sec else None)
    exchange_tz = get_market_profile(region).timezone

    # Compute with cache manager asynchronously
    df, is_cached = await _analytics_cache.get_or_compute_async(
        symbol=clean_sym,
        timeframe=timeframe,
        adj_type=adj_type,
        bars=bars,
        exchange_tz=exchange_tz,
    )

    # Convert DataFrame rows to IndicatorRow schema
    rows: list[IndicatorRow] = []
    for r in df.to_dicts():
        rows.append(
            IndicatorRow(
                ts=r["ts"],
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
                ma_5=r.get("ma_5"),
                ma_10=r.get("ma_10"),
                ma_20=r.get("ma_20"),
                ma_60=r.get("ma_60"),
                ema_12=r.get("ema_12"),
                ema_26=r.get("ema_26"),
                macd_dif=r.get("macd_dif"),
                macd_dea=r.get("macd_dea"),
                macd_hist=r.get("macd_hist"),
                rsi_6=r.get("rsi_6"),
                rsi_12=r.get("rsi_12"),
                rsi_14=r.get("rsi_14"),
                rsi_24=r.get("rsi_24"),
                kdj_k=r.get("kdj_k"),
                kdj_d=r.get("kdj_d"),
                kdj_j=r.get("kdj_j"),
                boll_upper=r.get("boll_upper"),
                boll_mid=r.get("boll_mid"),
                boll_lower=r.get("boll_lower"),
                atr_14=r.get("atr_14"),
                vwap=r.get("vwap"),
            )
        )

    return IndicatorsResponse(
        symbol=clean_sym,
        timeframe=timeframe.value,
        adj_type=adj_type.value,
        count=len(rows),
        is_cached=is_cached,
        rows=rows,
    )


@router.get(
    "/breadth",
    response_model=BreadthResponse,
    dependencies=[Depends(rate_limit_heavy)],
)
async def get_market_breadth(
    request: Request,
    response: Response,
    market: Market = Query(default=Market.CN_A, description="Target market"),
    trade_date: datetime | None = Query(
        default=None, description="Trade date UTC (defaults to latest)"
    ),
) -> Any:
    """
    Compute cross-sectional market breadth and return distribution statistics.
    """
    storage = await get_storage()
    target_dt = trade_date or datetime.now(UTC)
    epoch_cache = getattr(storage, "epoch_cache", None)
    write_epoch = int(getattr(storage, "write_epoch", 0))
    cache_key = f"{market.value}:{target_dt.strftime('%Y-%m-%d') if trade_date else 'latest'}"
    if epoch_cache is not None:
        hit_br, cached = epoch_cache.get(write_epoch, "breadth", cache_key)
        if hit_br and cached is not None:
            cached_resp, etag = cached
            if _matches_etag(request, etag):
                return Response(
                    status_code=304,
                    headers={"ETag": etag, "Cache-Control": "no-cache"},
                )
            response.headers["ETag"] = etag
            response.headers["Cache-Control"] = "no-cache"
            return cached_resp

    # 1. Fetch securities in the market up to configured resource limit
    settings = get_settings()
    symbols = await storage.sqlite.list_symbols_by_market(
        market.value, limit=settings.max_breadth_symbols
    )

    covered = await storage.sqlite.get_coverage_map(Timeframe.D1.value)
    if covered:
        has_parquet = True
    elif hasattr(storage, "_run_io"):
        has_parquet = await storage._run_io(
            lambda: any(storage.parquet.hot_dir.glob("*.parquet"))
            or any(storage.parquet.cold_dir.rglob("*.parquet"))
        )
    else:
        has_parquet = any(storage.parquet.hot_dir.glob("*.parquet")) or any(
            storage.parquet.cold_dir.rglob("*.parquet")
        )

    active_symbols = [
        sym for sym in symbols if has_parquet and (not covered or sym in covered)
    ]
    tails_map: dict[str, Any] = {}
    if active_symbols:
        if hasattr(storage, "aread_tail_batch"):
            tails_map = await storage.aread_tail_batch(
                active_symbols,
                Timeframe.D1,
                2,
                columns=("symbol", "ts", "open", "close", "volume"),
                end=target_dt,
            )
        else:
            for sym in active_symbols:
                tails_map[sym] = await storage.read_bars(
                    symbol=sym,
                    timeframe=Timeframe.D1,
                    start=datetime(2020, 1, 1, tzinfo=UTC),
                    end=target_dt,
                )

    snapshots: list[StockSnapshot] = []
    for sym in symbols:
        if not has_parquet or (covered and sym not in covered):
            snapshots.append(
                StockSnapshot(symbol=sym, close=0.0, prev_close=0.0, volume=0.0, is_missing=True)
            )
            continue
        df = tails_map.get(sym)
        if df is None or df.is_empty():
            snapshots.append(
                StockSnapshot(symbol=sym, close=0.0, prev_close=0.0, volume=0.0, is_missing=True)
            )
        else:
            tail_rows = df.tail(2).to_dicts()
            if len(tail_rows) >= 2:
                latest = tail_rows[-1]
                prev = tail_rows[-2]
                is_susp = latest["volume"] <= 0
                snapshots.append(
                    StockSnapshot(
                        symbol=sym,
                        close=float(latest["close"]),
                        prev_close=float(prev["close"]),
                        volume=float(latest["volume"]),
                        is_suspended=is_susp,
                    )
                )
            else:
                snapshots.append(
                    StockSnapshot(
                        symbol=sym,
                        close=float(tail_rows[0]["close"]),
                        prev_close=float(tail_rows[0]["open"]),
                        volume=float(tail_rows[0]["volume"]),
                    )
                )

    report = await run_in_compute_executor(
        compute_market_breadth,
        snapshots,
        trade_date=target_dt,
        market=market,
    )

    resp = BreadthResponse(
        trade_date=report.trade_date,
        market=report.market.value,
        total_universe_count=report.total_universe_count,
        active_traded_count=report.active_traded_count,
        suspended_count=report.suspended_count,
        missing_count=report.missing_count,
        advance_count=report.advance_count,
        decline_count=report.decline_count,
        flat_count=report.flat_count,
        advance_ratio=report.advance_ratio,
        decline_ratio=report.decline_ratio,
        median_change_pct=report.median_change_pct,
        mean_change_pct=report.mean_change_pct,
        limit_up_count=report.limit_up_count,
        limit_down_count=report.limit_down_count,
        distribution=report.distribution,
        coverage_rate=report.coverage_rate,
        survivorship_bias_warning=report.survivorship_bias_warning,
    )
    etag_src = (
        f"breadth:{write_epoch}:{market.value}:{report.total_universe_count}:"
        f"{report.active_traded_count}:{report.advance_count}:{report.decline_count}"
    )
    etag = f'W/"br-{write_epoch}-{hashlib.sha256(etag_src.encode("utf-8")).hexdigest()[:16]}"'
    if epoch_cache is not None:
        epoch_cache.set(write_epoch, "breadth", cache_key, (resp, etag))
    if _matches_etag(request, etag):
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-cache"
    return resp


@router.get(
    "/sectors",
    response_model=SectorsResponse,
    dependencies=[Depends(rate_limit_heavy)],
)
async def get_sectors(
    request: Request,
    response: Response,
    benchmark_symbol: str = Query(
        default="000001.SH", description="Benchmark symbol for relative comparison"
    ),
) -> Any:
    """
    Retrieve sector rankings, constituent distributions, and relative strength.
    """
    clean_benchmark = validate_symbol(benchmark_symbol)
    storage = await get_storage()
    epoch_cache = getattr(storage, "epoch_cache", None)
    write_epoch = int(getattr(storage, "write_epoch", 0))

    sector_mapping = await storage.sqlite.list_sector_constituents()
    constituents_source = "动态行业板块映射 (SQLite)"
    hint: str | None = None
    mapping_sig = f"sec:{len(sector_mapping)}:{sum(len(v) for v in sector_mapping.values())}"

    if not sector_mapping:
        watchlist_items = await storage.sqlite.list_watchlist()
        if watchlist_items:
            sector_mapping = {
                "自选股分组": [
                    (str(item["symbol"]), str(item.get("name") or item["symbol"]))
                    for item in watchlist_items
                ]
            }
            constituents_source = "本地自选股分组 (未同步行业映射)"
            hint = "当前展示基于本地自选股分组；可通过元数据同步接口导入完整行业板块成分。"
            mapping_sig = "wl:" + ",".join(str(item["symbol"]) for item in watchlist_items)
        else:
            return SectorsResponse(
                benchmark_symbol=clean_benchmark,
                total_sectors=0,
                sectors=[],
                hint="尚未同步行业板块成分，可通过元数据同步接口或添加自选股后查看",
            )

    cache_key = f"{clean_benchmark}:{mapping_sig}"
    if epoch_cache is not None:
        hit_sec, cached = epoch_cache.get(write_epoch, "sectors", cache_key)
        if hit_sec and cached is not None:
            cached_resp, etag = cached
            if _matches_etag(request, etag):
                return Response(
                    status_code=304,
                    headers={"ETag": etag, "Cache-Control": "no-cache"},
                )
            response.headers["ETag"] = etag
            response.headers["Cache-Control"] = "no-cache"
            return cached_resp

    covered_sec = await storage.sqlite.get_coverage_map(Timeframe.D1.value)
    if covered_sec:
        has_parquet_sec = True
    elif hasattr(storage, "_run_io"):
        has_parquet_sec = await storage._run_io(
            lambda: any(storage.parquet.hot_dir.glob("*.parquet"))
            or any(storage.parquet.cold_dir.rglob("*.parquet"))
        )
    else:
        has_parquet_sec = any(storage.parquet.hot_dir.glob("*.parquet")) or any(
            storage.parquet.cold_dir.rglob("*.parquet")
        )

    needed_syms: list[str] = []
    seen_syms: set[str] = set()
    for stocks in sector_mapping.values():
        for sym, _ in stocks:
            if has_parquet_sec and (not covered_sec or sym in covered_sec) and sym not in seen_syms:
                needed_syms.append(sym)
                seen_syms.add(sym)
    if clean_benchmark not in seen_syms:
        needed_syms.append(clean_benchmark)

    now_utc = datetime.now(UTC)
    tails_map: dict[str, Any] = {}
    if needed_syms:
        if hasattr(storage, "aread_tail_batch"):
            tails_map = await storage.aread_tail_batch(
                needed_syms,
                Timeframe.D1,
                2,
                columns=("symbol", "ts", "open", "close", "volume", "amount"),
                end=now_utc + timedelta(days=1),
            )
        else:
            start_dt = datetime(2023, 1, 1, tzinfo=UTC)
            for sym in needed_syms:
                tails_map[sym] = await storage.read_bars(
                    symbol=sym,
                    timeframe=Timeframe.D1,
                    start=start_dt,
                    end=now_utc,
                )

    quotes: list[SectorConstituentQuote] = []
    for sec_name, stocks in sector_mapping.items():
        for sym, name in stocks:
            if not has_parquet_sec or (covered_sec and sym not in covered_sec):
                continue
            df = tails_map.get(sym)
            if df is None or df.is_empty():
                # Never fabricate placeholder prices when real market bars are missing
                continue
            tail = df.tail(2).to_dicts()
            latest = tail[-1]
            prev_c = tail[-2]["close"] if len(tail) >= 2 else latest["open"]
            quotes.append(
                SectorConstituentQuote(
                    symbol=sym,
                    name=name,
                    sector_name=sec_name,
                    close=float(latest["close"]),
                    prev_close=float(prev_c),
                    volume=float(latest["volume"]),
                    amount=float(latest["amount"]),
                )
            )

    bench_ret_pct = 0.0
    bench_df = tails_map.get(clean_benchmark)
    if bench_df is not None and not bench_df.is_empty():
        bench_tail = bench_df.tail(2).to_dicts()
        b_latest = float(bench_tail[-1]["close"])
        b_prev = float(bench_tail[-2]["close"] if len(bench_tail) >= 2 else bench_tail[-1]["open"])
        if b_prev > 0:
            bench_ret_pct = ((b_latest - b_prev) / b_prev) * 100.0

    summaries = await run_in_compute_executor(
        analyze_sectors,
        quotes,
        benchmark_return_pct=bench_ret_pct,
        constituents_source=constituents_source,
    )

    items = [
        SectorSummaryItem(
            sector_name=s.sector_name,
            constituent_count=s.constituent_count,
            active_count=s.active_count,
            suspended_count=s.suspended_count,
            advance_count=s.advance_count,
            decline_count=s.decline_count,
            flat_count=s.flat_count,
            avg_change_pct=s.avg_change_pct,
            total_volume=s.total_volume,
            total_amount=s.total_amount,
            relative_strength_vs_bench=s.relative_strength_vs_bench,
            top_performer=s.top_performer,
            top_performer_pct=s.top_performer_pct,
            worst_performer=s.worst_performer,
            worst_performer_pct=s.worst_performer_pct,
            constituents_source=s.constituents_source,
            updated_at=s.updated_at,
        )
        for s in summaries
    ]

    if not items and hint is None:
        hint = "已存在板块映射，但成分股尚无本地行情数据，请先下载对应日线数据。"

    resp = SectorsResponse(
        benchmark_symbol=clean_benchmark,
        total_sectors=len(items),
        sectors=items,
        hint=hint,
    )
    etag_src = (
        f"sectors:{write_epoch}:{clean_benchmark}:{mapping_sig}:"
        f"{len(items)}:{sum(it.active_count for it in items)}"
    )
    etag = f'W/"sec-{write_epoch}-{hashlib.sha256(etag_src.encode("utf-8")).hexdigest()[:16]}"'
    if epoch_cache is not None:
        epoch_cache.set(write_epoch, "sectors", cache_key, (resp, etag))
    if _matches_etag(request, etag):
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-cache"
    return resp


@router.get(
    "/relative-performance",
    response_model=RelativePerformanceResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_relative_performance(
    symbol: str = Query(..., description="Target security symbol, e.g. '600519.SH'"),
    benchmark_symbol: str = Query(default="000001.SH", description="Benchmark index symbol"),
    timeframe: Timeframe = Query(default=Timeframe.D1),
    adj_type: AdjustType = Query(default=AdjustType.QFQ),
    limit: int = Query(default=250, ge=30, le=1500),
) -> RelativePerformanceResponse:
    """
    Compute statistical Beta, Alpha, and Pearson Correlation against benchmark.
    """
    clean_sym = validate_symbol(symbol)
    clean_bench = validate_symbol(benchmark_symbol)
    storage = await get_storage()

    stock_bars = await _load_bars(storage, clean_sym, timeframe, adj_type, limit=limit)
    bench_bars = await _load_bars(storage, clean_bench, timeframe, AdjustType.NONE, limit=limit)

    metrics = compute_relative_performance(stock_bars, bench_bars)

    return RelativePerformanceResponse(
        symbol=clean_sym,
        benchmark_symbol=clean_bench,
        sample_count=metrics.sample_count,
        start_date=metrics.start_date,
        end_date=metrics.end_date,
        beta=metrics.beta,
        alpha_annualized=metrics.alpha_annualized,
        correlation=metrics.correlation,
        r_squared=metrics.r_squared,
        stock_annualized_return=metrics.stock_annualized_return,
        benchmark_annualized_return=metrics.benchmark_annualized_return,
        stock_volatility_annualized=metrics.stock_volatility_annualized,
        benchmark_volatility_annualized=metrics.benchmark_volatility_annualized,
        cumulative_excess_return=metrics.cumulative_excess_return,
    )

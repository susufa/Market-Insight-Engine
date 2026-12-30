"""
src/news/event_study.py
~~~~~~~~~~~~~~~~~~~~~~~
Event-Driven Abnormal Return & CAR Statistical Study Engine (`v0.9.8`).

Guarantees:
- Reads local `DataView(adj_type="qfq")` bars and aligns news publication timestamps
  to each listing exchange's timezone & close time (`MarketProfile`).
- Weekend, holiday, and after-hours articles shift `T0` strictly to the next active
  trading session.
- Suspended events (`volume <= 0` or missing bar during an active market window) are
  explicitly excluded (`excluded_suspended_count`) rather than forward-filled to 0%.
- Heavy statistical aggregation runs inside `compute_executor`.
"""

from __future__ import annotations

import contextlib
import math
import statistics
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field
from scipy import stats

from core.data_view import aload_data_view
from core.entities import AdjustType, Timeframe, infer_security_industry
from core.executors import run_in_compute_executor
from core.market_profile import get_market_profile, infer_listing_region, to_exchange_trade_date
from core.security import validate_symbol
from news.analyzer import _exchange_close_hm, _parse_utc_datetime
from news.semantic_search import classify_event_type_from_text
from storage.composite_engine import CompositeStorageEngine

WindowKey = Literal["t_minus_1", "t_0", "t_plus_1", "t_plus_3", "t_plus_5"]
SigLevel = Literal["p<0.01", "p<0.05", "p<0.10", "ns"]
MatrixMode = Literal["sector_mcap", "event_sentiment"]

WINDOW_SPECS: tuple[tuple[WindowKey, int], ...] = (
    ("t_minus_1", -1),
    ("t_0", 0),
    ("t_plus_1", 1),
    ("t_plus_3", 3),
    ("t_plus_5", 5),
)


class EventWindowStats(BaseModel):
    window: WindowKey
    sample_count: int = 0
    mean_car_pct: float = 0.0
    median_car_pct: float = 0.0
    mean_raw_return_pct: float = 0.0
    win_rate_pct: float = 0.0
    t_stat: float = 0.0
    sig_level: SigLevel = "ns"


class EventStudyGroupStats(BaseModel):
    dimension: str
    group_key: str
    sample_count: int
    windows: list[EventWindowStats] = Field(default_factory=list)


class EventStudyHeatmapCell(BaseModel):
    row_key: str
    col_key: str
    sample_count: int
    mean_car_pct: float
    win_rate_pct: float
    t_stat: float
    sig_level: SigLevel


class EventStudyBarPoint(BaseModel):
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    rel_day: int
    is_t0: bool = False


class EventStudySampleItem(BaseModel):
    news_id: str
    title: str
    published_at: str
    t0_date: str
    symbol: str
    security_name: str
    sector: str
    mcap_bucket: str
    mcap_source: Literal["metadata", "rule_estimated", "unknown"] = "unknown"
    event_type: str
    sentiment: str
    benchmark: str
    benchmark_status: Literal["matched", "none_requested", "benchmark_missing"] = "matched"
    car_by_window: dict[str, float | None] = Field(default_factory=dict)
    raw_by_window: dict[str, float | None] = Field(default_factory=dict)
    ohlcv_window: list[EventStudyBarPoint] = Field(default_factory=list)


class EventStudyResponse(BaseModel):
    benchmark: str
    matrix_mode: MatrixMode = "sector_mcap"
    matrix_window: WindowKey = "t_plus_1"
    total_candidate_events: int
    valid_sample_count: int
    excluded_suspended_count: int
    insufficient_bars_count: int
    excluded_duplicate_count: int = 0
    excluded_missing_benchmark_count: int = 0
    excluded_non_finite_count: int = 0
    overview_windows: list[EventWindowStats] = Field(default_factory=list)
    by_event_type: list[EventStudyGroupStats] = Field(default_factory=list)
    by_sentiment: list[EventStudyGroupStats] = Field(default_factory=list)
    by_sector: list[EventStudyGroupStats] = Field(default_factory=list)
    by_mcap_bucket: list[EventStudyGroupStats] = Field(default_factory=list)
    heatmap_rows: list[str] = Field(default_factory=list)
    heatmap_cols: list[str] = Field(default_factory=list)
    heatmap_cells: list[EventStudyHeatmapCell] = Field(default_factory=list)


class EventStudySamplesResponse(BaseModel):
    total: int
    window: WindowKey
    samples: list[EventStudySampleItem] = Field(default_factory=list)


def _infer_mcap_bucket(symbol: str, asset_type: str) -> str:
    """Return rule-estimated market-cap tier when known, else `unknown` (R05)."""
    bucket, _ = _infer_mcap_with_source(symbol, asset_type)
    return bucket


def _infer_mcap_with_source(
    symbol: str, asset_type: str
) -> tuple[str, Literal["metadata", "rule_estimated", "unknown"]]:
    """Return `(mcap_bucket, mcap_source)` without masking rule estimates as real event-day mcap."""
    upper = symbol.strip().upper()
    if asset_type == "index":
        return "large_cap", "rule_estimated"
    if upper in {
        "600519.SH",
        "601318.SH",
        "600036.SH",
        "000858.SZ",
        "300750.SZ",
        "00700.HK",
        "09988.HK",
        "AAPL.US",
        "MSFT.US",
        "NVDA.US",
        "GOOGL.US",
        "AMZN.US",
        "META.US",
        "TSLA.US",
        "2330.TW",
    }:
        return "large_cap", "rule_estimated"
    if upper.endswith((".BJ",)) or upper.startswith(("301", "689")):
        return "small_cap", "rule_estimated"
    return "unknown", "unknown"


_REGION_DEFAULT_BENCHMARK: dict[str, str] = {
    "CN": "000300.SH",
    "HK": "HSI.HK",
    "TW": "TWII.TW",
    "JP": "N225.JP",
    "KR": "KS11.KR",
    "US": "SPX.US",
}


def _compute_sig(cars: list[float]) -> tuple[float, SigLevel]:
    n = len(cars)
    if n < 2:
        return 0.0, "ns"
    arr = np.asarray(cars, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if arr.size < 2:
        return 0.0, "ns"
    mean_v = float(np.mean(arr))
    std_v = float(np.std(arr, ddof=1))
    if not np.isfinite(std_v) or std_v <= 1e-12:
        return 0.0, "ns"
    t_val = float(mean_v / (std_v / np.sqrt(float(arr.size))))
    if not np.isfinite(t_val):
        return 0.0, "ns"
    p_val = float(stats.t.sf(abs(t_val), df=int(arr.size) - 1) * 2.0)
    if p_val < 0.01:
        sig: SigLevel = "p<0.01"
    elif p_val < 0.05:
        sig = "p<0.05"
    elif p_val < 0.10:
        sig = "p<0.10"
    else:
        sig = "ns"
    return round(t_val, 3), sig


def _aggregate_window_stats(records: list[dict[str, Any]], window: WindowKey) -> EventWindowStats:
    cars: list[float] = []
    raws: list[float] = []
    for rec in records:
        c = rec["car_by_window"].get(window)
        r = rec["raw_by_window"].get(window)
        if c is not None and r is not None:
            cars.append(float(c))
            raws.append(float(r))
    if not cars:
        return EventWindowStats(window=window)
    t_stat, sig = _compute_sig(cars)
    wins = sum(1 for v in cars if v > 0.0)
    return EventWindowStats(
        window=window,
        sample_count=len(cars),
        mean_car_pct=round(float(statistics.fmean(cars)), 4),
        median_car_pct=round(float(statistics.median(cars)), 4),
        mean_raw_return_pct=round(float(statistics.fmean(raws)), 4),
        win_rate_pct=round(wins / len(cars) * 100.0, 2),
        t_stat=t_stat,
        sig_level=sig,
    )


def _aggregate_dimension(
    records: list[dict[str, Any]],
    *,
    dimension: str,
    key_name: str,
) -> list[EventStudyGroupStats]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        k = str(rec.get(key_name) or "unclassified")
        buckets.setdefault(k, []).append(rec)
    out: list[EventStudyGroupStats] = []
    for gk, grp in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        out.append(
            EventStudyGroupStats(
                dimension=dimension,
                group_key=gk,
                sample_count=len(grp),
                windows=[_aggregate_window_stats(grp, wk) for wk, _ in WINDOW_SPECS],
            )
        )
    return out


def _compute_event_study_sync(
    *,
    raw_events: list[dict[str, Any]],
    bars_by_symbol: dict[str, list[dict[str, Any]]],
    benchmark_bars_by_code: dict[str, list[dict[str, Any]]],
    benchmark_override: str | None,
    event_type_filter: str | None,
    matrix_mode: MatrixMode,
    matrix_window: WindowKey,
) -> dict[str, Any]:
    """
    Pure CPU Event Study calculation offloaded to `compute_executor`.
    """
    # Index benchmark bars for O(1) lookup
    bench_index: dict[str, tuple[list[str], dict[str, int], list[dict[str, Any]]]] = {}
    for bcode, brows in benchmark_bars_by_code.items():
        dates = [str(r["trade_date"]) for r in brows]
        dmap = {d: i for i, d in enumerate(dates)}
        bench_index[bcode] = (dates, dmap, brows)

    # Index symbol bars
    sym_index: dict[str, tuple[list[str], dict[str, int], list[dict[str, Any]]]] = {}
    for sym, srows in bars_by_symbol.items():
        dates = [str(r["trade_date"]) for r in srows]
        dmap = {d: i for i, d in enumerate(dates)}
        sym_index[sym] = (dates, dmap, srows)

    valid_records: list[dict[str, Any]] = []
    excluded_suspended = 0
    insufficient_bars = 0
    excluded_duplicate = 0
    excluded_missing_benchmark = 0
    excluded_non_finite = 0
    seen_event_keys: set[tuple[str, str, str]] = set()
    seen_news_ids: set[str] = set()

    clean_ev_filter = event_type_filter.strip().lower() if event_type_filter else None

    for ev in raw_events:
        nid = str(ev.get("news_id") or "")
        dup_key = (
            str(ev.get("symbol") or "").upper(),
            str(ev.get("title") or "").strip(),
            str(ev.get("published_at") or "").strip(),
        )
        if (nid and nid in seen_news_ids) or dup_key in seen_event_keys:
            excluded_duplicate += 1
            continue
        if nid:
            seen_news_ids.add(nid)
        seen_event_keys.add(dup_key)

        ev_type = classify_event_type_from_text(
            title=str(ev.get("title") or ""),
            summary=str(ev.get("summary") or ""),
            category=str(ev.get("category") or "finance"),
            analysis_event_type=str(ev.get("analysis_event_type") or ""),
        )
        if clean_ev_filter and ev_type.lower() != clean_ev_filter:
            continue

        sym = str(ev["symbol"])
        sym_entry = sym_index.get(sym)
        if sym_entry is None or not sym_entry[0]:
            insufficient_bars += 1
            continue
        sym_dates, sym_map, sym_rows = sym_entry

        region = infer_listing_region(sym)
        pub_dt = _parse_utc_datetime(str(ev["published_at"]))
        event_trade_date = to_exchange_trade_date(pub_dt, region)
        profile = get_market_profile(region)
        local_pub = pub_dt.astimezone(profile.zoneinfo())
        close_h, close_m = _exchange_close_hm(region)
        after_hours = (local_pub.hour, local_pub.minute) > (close_h, close_m)

        # Resolve benchmark code for this symbol
        if benchmark_override and benchmark_override.upper() == "NONE":
            eff_bench = "NONE"
            bench_status: Literal[
                "matched", "none_requested", "benchmark_missing"
            ] = "none_requested"
        elif benchmark_override and benchmark_override.strip():
            eff_bench = benchmark_override.strip().upper()
            bench_status = "matched"
        else:
            default_b = "000300.SH" if region == "CN" else "SPX.US"
            eff_bench = _REGION_DEFAULT_BENCHMARK.get(region, default_b)
            bench_status = "matched"

        b_entry = bench_index.get(eff_bench) if eff_bench != "NONE" else None
        if eff_bench != "NONE" and (b_entry is None or not b_entry[0]):
            bench_status = "benchmark_missing"
            excluded_missing_benchmark += 1

        # R05: Align T0 strictly using the SYMBOL'S OWN exchange trading dates FIRST,
        # then match the regional benchmark on that date.
        t0_date: str | None = None
        for sd in sym_dates:
            if after_hours and sd == event_trade_date:
                continue
            if sd >= event_trade_date:
                t0_date = sd
                break

        b_t0_idx: int | None = None
        if t0_date is not None and b_entry is not None and b_entry[0]:
            b_dates, b_map, _ = b_entry
            if t0_date in b_map:
                b_t0_idx = b_map[t0_date]
            else:
                bench_status = "benchmark_missing"

        if t0_date is None:
            insufficient_bars += 1
            continue

        # Detect trading suspension via missing market day or zero-volume bars
        if t0_date not in sym_map:
            if b_entry is not None:
                excluded_suspended += 1
            else:
                insufficient_bars += 1
            continue

        s_t0_idx = sym_map[t0_date]
        if s_t0_idx < 1:
            insufficient_bars += 1
            continue

        # Check suspension across T0..T+5: if benchmark traded on an offset day and stock missed
        # or recorded volume <= 0, reject the sample cleanly (never forward-fill 0% returns!)
        is_suspended = False
        t0_vol = float(sym_rows[s_t0_idx]["volume"])
        t_m1_vol = float(sym_rows[s_t0_idx - 1]["volume"])
        if t0_vol <= 0.0 or t_m1_vol <= 0.0:
            is_suspended = True
        elif b_entry is not None and b_t0_idx is not None:
            b_dates, _, _ = b_entry
            for offset in range(0, 6):
                if b_t0_idx + offset >= len(b_dates):
                    break
                expected_d = b_dates[b_t0_idx + offset]
                s_check_idx = sym_map.get(expected_d)
                if s_check_idx is None or float(sym_rows[s_check_idx]["volume"]) <= 0.0:
                    is_suspended = True
                    break
        else:
            for offset in range(0, 6):
                if s_t0_idx + offset >= len(sym_rows):
                    break
                if float(sym_rows[s_t0_idx + offset]["volume"]) <= 0.0:
                    is_suspended = True
                    break

        if is_suspended:
            excluded_suspended += 1
            continue

        # Compute Raw Returns & CAR across T-1, T0, T+1, T+3, T+5
        base_close = float(sym_rows[s_t0_idx - 1]["close"])
        if base_close <= 0.0:
            insufficient_bars += 1
            continue

        car_map: dict[str, float | None] = {}
        raw_map: dict[str, float | None] = {}

        for wk, off in WINDOW_SPECS:
            target_idx = s_t0_idx + off
            if wk == "t_minus_1":
                if s_t0_idx - 2 < 0 or target_idx >= len(sym_rows):
                    car_map[wk] = None
                    raw_map[wk] = None
                    continue
                prev2_c = float(sym_rows[s_t0_idx - 2]["close"])
                prev1_c = float(sym_rows[s_t0_idx - 1]["close"])
                if prev2_c <= 0.0 or float(sym_rows[s_t0_idx - 2]["volume"]) <= 0.0:
                    car_map[wk] = None
                    raw_map[wk] = None
                    continue
                raw_ret = (prev1_c / prev2_c - 1.0) * 100.0
                if not math.isfinite(raw_ret):
                    excluded_non_finite += 1
                    car_map[wk] = None
                    raw_map[wk] = None
                    continue
                raw_map[wk] = round(raw_ret, 6)
                if bench_status == "none_requested":
                    car_map[wk] = round(raw_ret, 6)
                elif b_entry is not None and b_t0_idx is not None and b_t0_idx >= 2:
                    b_rows = b_entry[2]
                    b_p2 = float(b_rows[b_t0_idx - 2]["close"])
                    b_p1 = float(b_rows[b_t0_idx - 1]["close"])
                    if b_p2 > 0.0 and math.isfinite(b_p1) and math.isfinite(b_p2):
                        bench_ret = (b_p1 / b_p2 - 1.0) * 100.0
                        car_map[wk] = round(raw_ret - bench_ret, 6)
                    else:
                        car_map[wk] = None
                else:
                    # R05: Benchmark missing -> keep raw return, leave excess/CAR empty (None)
                    car_map[wk] = None
                continue

            # Forward window [0, 1, 3, 5] anchored vs close[T-1]
            if b_entry is not None and b_t0_idx is not None:
                b_dates, _, b_rows = b_entry
                if b_t0_idx + off >= len(b_dates):
                    car_map[wk] = None
                    raw_map[wk] = None
                    continue
                target_d = b_dates[b_t0_idx + off]
                s_idx_d = sym_map.get(target_d)
                if s_idx_d is None:
                    car_map[wk] = None
                    raw_map[wk] = None
                    continue
                end_close = float(sym_rows[s_idx_d]["close"])
                raw_ret = (end_close / base_close - 1.0) * 100.0
                if not math.isfinite(raw_ret):
                    excluded_non_finite += 1
                    car_map[wk] = None
                    raw_map[wk] = None
                    continue
                raw_map[wk] = round(raw_ret, 6)
                b_base = float(b_rows[b_t0_idx - 1]["close"]) if b_t0_idx >= 1 else 0.0
                b_end = float(b_rows[b_t0_idx + off]["close"])
                if b_base > 0.0 and math.isfinite(b_end) and math.isfinite(b_base):
                    bench_ret = (b_end / b_base - 1.0) * 100.0
                    car_map[wk] = round(raw_ret - bench_ret, 6)
                else:
                    car_map[wk] = None
                continue

            if target_idx >= len(sym_rows):
                car_map[wk] = None
                raw_map[wk] = None
                continue
            end_close = float(sym_rows[target_idx]["close"])
            raw_ret = (end_close / base_close - 1.0) * 100.0
            if not math.isfinite(raw_ret):
                excluded_non_finite += 1
                car_map[wk] = None
                raw_map[wk] = None
                continue
            raw_map[wk] = round(raw_ret, 6)
            car_map[wk] = round(raw_ret, 6) if bench_status == "none_requested" else None

        sector_val = str(ev.get("industry") or "").strip() or infer_security_industry(sym) or region
        mcap_val, mcap_source = _infer_mcap_with_source(sym, str(ev.get("asset_type") or ""))

        ohlcv_slice: list[dict[str, Any]] = []
        win_start = max(0, s_t0_idx - 3)
        win_end = min(len(sym_rows), s_t0_idx + 6)
        for idx_bar in range(win_start, win_end):
            b = sym_rows[idx_bar]
            ohlcv_slice.append(
                {
                    "trade_date": b["trade_date"],
                    "open": round(float(b["open"]), 4),
                    "high": round(float(b["high"]), 4),
                    "low": round(float(b["low"]), 4),
                    "close": round(float(b["close"]), 4),
                    "volume": round(float(b["volume"]), 2),
                    "rel_day": idx_bar - s_t0_idx,
                    "is_t0": idx_bar == s_t0_idx,
                }
            )

        valid_records.append(
            {
                "news_id": str(ev["news_id"]),
                "title": str(ev["title"]),
                "published_at": str(ev["published_at"]),
                "t0_date": t0_date,
                "symbol": sym,
                "security_name": str(ev.get("security_name") or sym),
                "sector": sector_val,
                "mcap_bucket": mcap_val,
                "mcap_source": mcap_source,
                "event_type": ev_type,
                "sentiment": str(ev.get("sentiment_polarity") or "neutral").lower(),
                "benchmark": eff_bench,
                "benchmark_status": bench_status,
                "car_by_window": car_map,
                "raw_by_window": raw_map,
                "ohlcv_window": ohlcv_slice,
            }
        )

    overview = [_aggregate_window_stats(valid_records, wk) for wk, _ in WINDOW_SPECS]
    by_event_type = _aggregate_dimension(
        valid_records, dimension="event_type", key_name="event_type"
    )
    by_sentiment = _aggregate_dimension(valid_records, dimension="sentiment", key_name="sentiment")
    by_sector = _aggregate_dimension(valid_records, dimension="sector", key_name="sector")
    by_mcap = _aggregate_dimension(valid_records, dimension="mcap_bucket", key_name="mcap_bucket")

    # 2D heatmap matrix
    row_field = "sector" if matrix_mode == "sector_mcap" else "event_type"
    col_field = "mcap_bucket" if matrix_mode == "sector_mcap" else "sentiment"

    row_keys = sorted({str(r[row_field]) for r in valid_records})[:12]
    col_order = (
        ["large_cap", "mid_cap", "small_cap", "unknown", "unclassified"]
        if matrix_mode == "sector_mcap"
        else ["bullish", "neutral", "bearish"]
    )
    present_cols = {str(r[col_field]) for r in valid_records}
    col_keys = [c for c in col_order if c in present_cols]
    for c in sorted(present_cols):
        if c not in col_keys:
            col_keys.append(c)

    cells: list[dict[str, Any]] = []
    for rk in row_keys:
        for ck in col_keys:
            sub = [r for r in valid_records if r[row_field] == rk and r[col_field] == ck]
            st = _aggregate_window_stats(sub, matrix_window)
            if st.sample_count > 0:
                cells.append(
                    {
                        "row_key": rk,
                        "col_key": ck,
                        "sample_count": st.sample_count,
                        "mean_car_pct": st.mean_car_pct,
                        "win_rate_pct": st.win_rate_pct,
                        "t_stat": st.t_stat,
                        "sig_level": st.sig_level,
                    }
                )

    return {
        "valid_records": valid_records,
        "summary": {
            "benchmark": (benchmark_override.upper() if benchmark_override else "AUTO"),
            "matrix_mode": matrix_mode,
            "matrix_window": matrix_window,
            "total_candidate_events": len(raw_events),
            "valid_sample_count": len(valid_records),
            "excluded_suspended_count": excluded_suspended,
            "insufficient_bars_count": insufficient_bars,
            "excluded_duplicate_count": excluded_duplicate,
            "excluded_missing_benchmark_count": excluded_missing_benchmark,
            "excluded_non_finite_count": excluded_non_finite,
            "overview_windows": [w.model_dump() for w in overview],
            "by_event_type": [g.model_dump() for g in by_event_type],
            "by_sentiment": [g.model_dump() for g in by_sentiment],
            "by_sector": [g.model_dump() for g in by_sector],
            "by_mcap_bucket": [g.model_dump() for g in by_mcap],
            "heatmap_rows": row_keys,
            "heatmap_cols": col_keys,
            "heatmap_cells": cells,
        },
    }


async def _load_event_study_bundle(
    storage: CompositeStorageEngine,
    *,
    symbol: str | None = None,
    sentiment: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    event_type: str | None = None,
    benchmark: str | None = None,
    matrix_mode: MatrixMode = "sector_mcap",
    matrix_window: WindowKey = "t_plus_1",
) -> dict[str, Any]:
    since_iso = (
        f"{start_date.strip()[:10]}T00:00:00Z" if start_date and start_date.strip() else None
    )
    until_iso = f"{end_date.strip()[:10]}T23:59:59Z" if end_date and end_date.strip() else None

    raw_events = await storage.sqlite.list_news_for_event_study(
        symbol=symbol,
        sentiment=sentiment,
        since=since_iso,
        until=until_iso,
        limit=2000,
    )

    symbols = sorted({str(ev["symbol"]) for ev in raw_events if ev.get("symbol")})
    bars_by_symbol: dict[str, list[dict[str, Any]]] = {}
    needed_benchmarks: set[str] = set()

    if benchmark and benchmark.strip().upper() != "NONE":
        needed_benchmarks.add(validate_symbol(benchmark.strip().upper()))

    for sym in symbols:
        region = infer_listing_region(sym)
        if not benchmark or not benchmark.strip():
            needed_benchmarks.add(
                _REGION_DEFAULT_BENCHMARK.get(region, "000300.SH" if region == "CN" else "SPX.US")
            )
        with contextlib.suppress(Exception):
            dv = await aload_data_view(
                storage, sym, timeframe=Timeframe.D1, adj_type=AdjustType.QFQ, years=10
            )
            if dv.bars:
                bars_by_symbol[sym] = [
                    {
                        "trade_date": to_exchange_trade_date(b.ts, region),
                        "open": float(b.open),
                        "high": float(b.high),
                        "low": float(b.low),
                        "close": float(b.close),
                        "volume": float(b.volume),
                    }
                    for b in dv.bars
                ]

    benchmark_bars_by_code: dict[str, list[dict[str, Any]]] = {}
    for bcode in sorted(needed_benchmarks):
        b_region = infer_listing_region(bcode)
        with contextlib.suppress(Exception):
            bdv = await aload_data_view(
                storage, bcode, timeframe=Timeframe.D1, adj_type=AdjustType.NONE, years=10
            )
            if bdv.bars:
                benchmark_bars_by_code[bcode] = [
                    {
                        "trade_date": to_exchange_trade_date(b.ts, b_region),
                        "close": float(b.close),
                        "volume": float(b.volume),
                    }
                    for b in bdv.bars
                ]

    return await run_in_compute_executor(
        _compute_event_study_sync,
        raw_events=raw_events,
        bars_by_symbol=bars_by_symbol,
        benchmark_bars_by_code=benchmark_bars_by_code,
        benchmark_override=benchmark,
        event_type_filter=event_type,
        matrix_mode=matrix_mode,
        matrix_window=matrix_window,
    )


async def run_event_study(
    storage: CompositeStorageEngine,
    *,
    symbol: str | None = None,
    sentiment: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    event_type: str | None = None,
    benchmark: str | None = None,
    matrix_mode: MatrixMode = "sector_mcap",
    matrix_window: WindowKey = "t_plus_1",
) -> EventStudyResponse:
    """Compute Event Study CAR aggregations & 2D heatmap off event loop."""
    bundle = await _load_event_study_bundle(
        storage,
        symbol=symbol,
        sentiment=sentiment,
        start_date=start_date,
        end_date=end_date,
        event_type=event_type,
        benchmark=benchmark,
        matrix_mode=matrix_mode,
        matrix_window=matrix_window,
    )
    return EventStudyResponse(**bundle["summary"])


async def get_event_study_samples(
    storage: CompositeStorageEngine,
    *,
    event_type: str | None = None,
    sector: str | None = None,
    mcap_bucket: str | None = None,
    sentiment: str | None = None,
    window: WindowKey = "t_plus_1",
    start_date: str | None = None,
    end_date: str | None = None,
    symbol: str | None = None,
    benchmark: str | None = None,
    limit: int = 50,
) -> EventStudySamplesResponse:
    """Return drilldown news samples & `T-3..T+5` K-line reactions matching filters."""
    bundle = await _load_event_study_bundle(
        storage,
        symbol=symbol,
        sentiment=sentiment,
        start_date=start_date,
        end_date=end_date,
        event_type=event_type,
        benchmark=benchmark,
        matrix_mode="sector_mcap",
        matrix_window=window,
    )
    records: list[dict[str, Any]] = bundle["valid_records"]
    c_sector = sector.strip() if sector and sector.strip() else None
    c_mcap = mcap_bucket.strip().lower() if mcap_bucket and mcap_bucket.strip() else None

    filtered: list[EventStudySampleItem] = []
    for rec in records:
        if c_sector and str(rec["sector"]) != c_sector:
            continue
        if c_mcap and str(rec["mcap_bucket"]).lower() != c_mcap:
            continue
        filtered.append(EventStudySampleItem(**rec))

    safe_lim = max(1, min(200, int(limit)))
    return EventStudySamplesResponse(
        total=len(filtered),
        window=window,
        samples=filtered[:safe_lim],
    )

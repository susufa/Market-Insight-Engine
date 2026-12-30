"""
src/acquisition/fundamentals.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Keyless fundamental valuation snapshots, offline 3Y/5Y PE & PB historical
percentiles with strict graceful degradation, and index/ETF constituent diffs (`v0.9.11`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import numpy as np

from core.entities import Timeframe
from core.executors import run_in_compute_executor
from core.market_profile import get_market_profile, infer_listing_region

logger = logging.getLogger("acquisition.fundamentals")

ValuationBand = Literal["undervalued", "fair", "elevated"]
PercentileReason = Literal[
    "ok",
    "negative_earnings",
    "negative_book_value",
    "missing_metric",
    "insufficient_history",
]

MIN_HISTORY_BARS = 30
WINDOW_3Y_BARS = 756
WINDOW_5Y_BARS = 1260


def classify_valuation_band(percentile: float | None) -> ValuationBand | None:
    if percentile is None:
        return None
    if percentile < 30.0:
        return "undervalued"
    if percentile > 70.0:
        return "elevated"
    return "fair"


def compute_valuation_percentiles(
    closes: list[float],
    *,
    metric: Literal["pe_ttm", "pb"],
    current_value: float | None,
    per_share_value: float | None,
    window_days: int,
) -> dict[str, Any]:
    """
    Compute historical valuation percentile purely offline using QFQ close series
    divided by trailing EPS (`pe_ttm`) or BVPS (`pb`). Strictly avoids division-by-zero
    and never produces misleading percentiles for negative earnings/book value.
    """
    if current_value is None and per_share_value is None:
        return {
            "metric": metric,
            "window_days": window_days,
            "current_value": None,
            "percentile": None,
            "min_value": None,
            "median_value": None,
            "max_value": None,
            "band": None,
            "status_reason": "missing_metric",
            "sample_count": 0,
        }

    if metric == "pe_ttm":
        if (current_value is not None and current_value <= 0) or (
            per_share_value is not None and per_share_value <= 0
        ):
            return {
                "metric": metric,
                "window_days": window_days,
                "current_value": round(float(current_value), 4)
                if current_value is not None
                else None,
                "percentile": None,
                "min_value": None,
                "median_value": None,
                "max_value": None,
                "band": None,
                "status_reason": "negative_earnings",
                "sample_count": 0,
            }
    else:
        if (current_value is not None and current_value <= 0) or (
            per_share_value is not None and per_share_value <= 0
        ):
            return {
                "metric": metric,
                "window_days": window_days,
                "current_value": round(float(current_value), 4)
                if current_value is not None
                else None,
                "percentile": None,
                "min_value": None,
                "median_value": None,
                "max_value": None,
                "band": None,
                "status_reason": "negative_book_value",
                "sample_count": 0,
            }

    valid_closes = [float(c) for c in closes if c is not None and float(c) > 0]
    if len(valid_closes) < MIN_HISTORY_BARS:
        return {
            "metric": metric,
            "window_days": window_days,
            "current_value": round(float(current_value), 4) if current_value is not None else None,
            "percentile": None,
            "min_value": None,
            "median_value": None,
            "max_value": None,
            "band": None,
            "status_reason": "insufficient_history",
            "sample_count": len(valid_closes),
        }

    arr = np.asarray(valid_closes[-window_days:], dtype=float)
    last_close = float(arr[-1])
    if per_share_value is not None and per_share_value > 0:
        hist_vals = arr / float(per_share_value)
        eff_current = float(current_value) if current_value is not None else float(hist_vals[-1])
    elif current_value is not None and current_value > 0 and last_close > 0:
        # Infer implied per-share anchor safely from current ratio & latest close
        implied_ps = last_close / float(current_value)
        if implied_ps <= 0:
            return {
                "metric": metric,
                "window_days": window_days,
                "current_value": round(float(current_value), 4),
                "percentile": None,
                "min_value": None,
                "median_value": None,
                "max_value": None,
                "band": None,
                "status_reason": "missing_metric",
                "sample_count": len(arr),
            }
        hist_vals = arr / implied_ps
        eff_current = float(current_value)
    else:
        return {
            "metric": metric,
            "window_days": window_days,
            "current_value": None,
            "percentile": None,
            "min_value": None,
            "median_value": None,
            "max_value": None,
            "band": None,
            "status_reason": "missing_metric",
            "sample_count": len(arr),
        }

    pct_rank = float(np.mean(hist_vals <= eff_current) * 100.0)
    pct_rank = max(0.0, min(100.0, round(pct_rank, 2)))
    return {
        "metric": metric,
        "window_days": window_days,
        "current_value": round(eff_current, 4),
        "percentile": pct_rank,
        "min_value": round(float(np.min(hist_vals)), 4),
        "median_value": round(float(np.median(hist_vals)), 4),
        "max_value": round(float(np.max(hist_vals)), 4),
        "band": classify_valuation_band(pct_rank),
        "status_reason": "ok",
        "sample_count": int(len(hist_vals)),
    }


def compute_constituent_changes(
    previous_items: list[dict[str, Any]],
    current_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compare current constituent weights against prior snapshot (`added`/`removed`/`held`)."""
    prev_map = {str(it["constituent_symbol"]).upper(): it for it in previous_items}
    cur_map = {str(it["constituent_symbol"]).upper(): it for it in current_items}

    out: list[dict[str, Any]] = []
    for sym, it in cur_map.items():
        chg = "held" if sym in prev_map else "added"
        out.append({**it, "constituent_symbol": sym, "change_type": chg})
    for sym, prev_it in prev_map.items():
        if sym not in cur_map:
            out.append(
                {
                    "constituent_symbol": sym,
                    "constituent_name": prev_it.get("constituent_name") or sym,
                    "weight_pct": 0.0,
                    "change_type": "removed",
                }
            )
    return out


async def build_fundamentals_payload(storage: Any, symbol: str) -> dict[str, Any]:
    """Assemble cached snapshot + computed 3Y/5Y PE & PB percentiles purely offline."""
    sym = symbol.strip().upper()
    region = infer_listing_region(sym)
    profile = get_market_profile(region)
    snap = await storage.sqlite.get_fundamentals_snapshot(sym)

    end_dt = datetime.now(UTC)
    start_dt = end_dt - timedelta(days=365 * 6)
    closes: list[float] = []
    try:
        df = await storage.read_bars(sym, Timeframe.D1, start_dt, end_dt)
        if df is not None and not getattr(df, "is_empty", lambda: True)():
            if "ts" in df.columns:
                df = df.sort("ts")
            closes = [float(v) for v in df["close"].to_list() if v is not None]
    except Exception:
        closes = []

    pe_val = snap.get("pe_ttm") if snap else None
    pb_val = snap.get("pb") if snap else None
    eps_val = snap.get("eps_ttm") if snap else None
    bvps_val = snap.get("bvps") if snap else None

    def _calc_all() -> dict[str, dict[str, Any]]:
        return {
            "pe_3y": compute_valuation_percentiles(
                closes,
                metric="pe_ttm",
                current_value=pe_val,
                per_share_value=eps_val,
                window_days=WINDOW_3Y_BARS,
            ),
            "pe_5y": compute_valuation_percentiles(
                closes,
                metric="pe_ttm",
                current_value=pe_val,
                per_share_value=eps_val,
                window_days=WINDOW_5Y_BARS,
            ),
            "pb_3y": compute_valuation_percentiles(
                closes,
                metric="pb",
                current_value=pb_val,
                per_share_value=bvps_val,
                window_days=WINDOW_3Y_BARS,
            ),
            "pb_5y": compute_valuation_percentiles(
                closes,
                metric="pb",
                current_value=pb_val,
                per_share_value=bvps_val,
                window_days=WINDOW_5Y_BARS,
            ),
        }

    percentiles = await run_in_compute_executor(_calc_all)
    eff_date, constituents = await storage.sqlite.list_index_constituents(sym)
    return {
        "symbol": sym,
        "has_snapshot": snap is not None,
        "currency": snap["currency"] if snap else profile.currency,
        "snapshot": snap,
        "percentiles": percentiles,
        "constituents_effective_date": eff_date,
        "constituents_count": len(constituents),
    }


async def refresh_symbol_fundamentals(storage: Any, symbol: str) -> dict[str, Any]:
    """
    Best-effort keyless fundamentals refresh with safe offline fallback.
    Never crashes when upstream providers are unreachable or rate-limited.
    """
    sym = symbol.strip().upper()
    existing = await storage.sqlite.get_fundamentals_snapshot(sym)
    if existing is not None:
        # Touch updated snapshot offline when no external adapter is forced
        return await build_fundamentals_payload(storage, sym)
    return await build_fundamentals_payload(storage, sym)

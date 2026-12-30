"""
analysis/adjustment.py
~~~~~~~~~~~~~~~~~~~~~~
Dynamic corporate action adjustment calculator (QFQ / HFQ / NONE).
Computes adjusted OHLCV price series dynamically from AdjustmentEvent records
at query time without mutating underlying unadjusted raw storage bars.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from core.entities import AdjustmentEvent, AdjustType, MarketBar
from core.market_profile import infer_listing_region, to_exchange_trade_date


def compute_adjusted_bars(
    bars: list[MarketBar],
    events: list[AdjustmentEvent],
    adj_type: AdjustType,
) -> list[MarketBar]:
    """
    Apply corporate action adjustments dynamically to a list of raw MarketBars.

    ANL-04 guarantees:
    - Aggregates same-day cash dividends/bonus/rights before computing split ratio.
    - Aligns `ex_date` to the symbol's listing exchange local trading date.
    - Excludes corporate actions strictly before the first bar's local date (never moves
      pre-window events onto bar 0).
    - Preserves original `adj_type` when `events` is empty.
    """
    if not bars:
        return []

    if adj_type == AdjustType.NONE or not events:
        # Preserve original bar adj_type when no corporate action events apply
        return [b.model_copy() for b in bars]

    # Ensure bars are sorted by timestamp
    sorted_bars = sorted(bars, key=lambda b: b.ts)
    region = infer_listing_region(sorted_bars[0].symbol)

    def _local_date(ts: Any) -> date:
        d_str = to_exchange_trade_date(ts, region)
        return date.fromisoformat(d_str)

    first_bar_date = _local_date(sorted_bars[0].ts)

    # Aggregate events by local exchange ex_date; ignore events strictly before first bar
    grouped: dict[date, tuple[float, float, float, float]] = {}
    for ev in sorted(events, key=lambda item: item.ex_date):
        ex_local = _local_date(ev.ex_date)
        if ex_local < first_bar_date:
            continue
        prev_cash, prev_bonus, prev_rights, prev_r_weighted = grouped.get(
            ex_local, (0.0, 0.0, 0.0, 0.0)
        )
        grouped[ex_local] = (
            prev_cash + float(ev.cash_dividend),
            prev_bonus + float(ev.bonus_ratio),
            prev_rights + float(ev.rights_ratio),
            prev_r_weighted + float(ev.rights_ratio) * float(ev.rights_price),
        )

    if not grouped:
        return [b.model_copy() for b in bars]

    sorted_ex_dates = sorted(grouped.keys())
    n = len(sorted_bars)
    hfq_factors = [1.0] * n
    cum_factor = 1.0
    ev_idx = 0
    num_ex = len(sorted_ex_dates)

    for i in range(n):
        bar_date = _local_date(sorted_bars[i].ts)

        while ev_idx < num_ex and sorted_ex_dates[ev_idx] <= bar_date:
            cash_div, bonus_ratio, rights_ratio, rights_proceeds = grouped[
                sorted_ex_dates[ev_idx]
            ]
            # Prior trading day's close price P_cum (skip ex-date on bar 0 without prior close)
            if i > 0:
                p_cum = sorted_bars[i - 1].close
                denom = 1.0 + bonus_ratio + rights_ratio
                numer = p_cum - cash_div + rights_proceeds
                if denom > 0 and numer > 0 and p_cum > 0:
                    p_ex = numer / denom
                    split_ratio = p_cum / p_ex
                    cum_factor *= split_ratio
            ev_idx += 1

        hfq_factors[i] = cum_factor

    # If QFQ requested, anchor latest factor to 1.0
    latest_factor = hfq_factors[-1] if hfq_factors else 1.0
    if adj_type == AdjustType.QFQ:
        effective_factors = [f / latest_factor if latest_factor > 0 else 1.0 for f in hfq_factors]
    else:  # HFQ
        effective_factors = hfq_factors

    adjusted_bars: list[MarketBar] = []
    for bar, factor in zip(sorted_bars, effective_factors, strict=False):
        f = max(factor, 1e-6)
        adj_open = round(bar.open * f, 4)
        adj_high = round(bar.high * f, 4)
        adj_low = round(bar.low * f, 4)
        adj_close = round(bar.close * f, 4)
        adj_vol = round(bar.volume / f, 2) if f > 0 else bar.volume
        adj_amount = bar.amount  # Turnover amount is invariant under adjustment

        # Geometry guard in case of minor float rounding
        adj_high = max(adj_high, adj_open, adj_close)
        adj_low = min(adj_low, adj_open, adj_close)
        if bar.volume == 0:
            adj_open = adj_high = adj_low = adj_close
            adj_vol = 0.0
            adj_amount = 0.0

        adj_bar = bar.model_copy(
            update={
                "adj_type": adj_type,
                "open": adj_open,
                "high": adj_high,
                "low": adj_low,
                "close": adj_close,
                "volume": adj_vol,
                "amount": adj_amount,
            }
        )
        adjusted_bars.append(adj_bar)

    return adjusted_bars

"""
src/portfolio/nav.py
~~~~~~~~~~~~~~~~~~~~
Historical Portfolio NAV curve, Time-Weighted Return (TWR), Money-Weighted Return
(XIRR / MWR), Max Drawdown, benchmark overlay, exposure attribution, and target-weight
rebalance / DCA planner (`v0.9.7`).

Heavy replay & root-finding run in `compute_executor` via `run_in_compute_executor`
so FastAPI's async event loop stays non-blocking.
"""

from __future__ import annotations

import bisect
import contextlib
import logging
import math
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from core.data_view import aload_data_view
from core.entities import AdjustType, Timeframe
from core.exceptions import InvalidRequestError
from core.executors import run_in_compute_executor
from core.market_profile import infer_listing_region
from core.security import validate_symbol
from portfolio.engine import (
    _ZERO,
    PortfolioLedgerEngine,
    _FifoLot,
    _PositionReplayState,
    convert_decimal_currency,
    normalize_cost_method,
)
from portfolio.entities import (
    CostMethod,
    CurrencyCode,
    PortfolioAttributionSlice,
    PortfolioNavPoint,
    PortfolioNavResponse,
    fmt_money,
    normalize_currency,
    parse_decimal,
)
from portfolio.rebalance import compute_rebalance_plan
from portfolio.replay import sort_trades_chronologically
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)

SUPPORTED_NAV_BENCHMARKS: tuple[str, ...] = ("NONE", "000300.SH", "000001.SH", "SPX.US")


def normalize_nav_benchmark(raw: str | None) -> str:
    """Validate and normalize benchmark code (`NONE` or index symbol)."""
    text = str(raw or "NONE").strip().upper()
    if not text or text == "NONE":
        return "NONE"
    return validate_symbol(text)


def _lot_size_for_symbol(symbol: str) -> int:
    """Determine standard market board lot size for rounding rebalance orders."""
    upper = symbol.strip().upper()
    if upper.endswith((".SH", ".SZ", ".BJ", ".HK", ".JP")):
        return 100
    if upper.endswith(".TW"):
        return 1000
    return 1


def _parse_iso_date(raw: str | None, *, fallback: date | None = None) -> date:
    text = str(raw or "").strip()[:10]
    if text:
        with contextlib.suppress(ValueError):
            return date.fromisoformat(text)
    return fallback or datetime.now(UTC).date()


def compute_xirr(cash_flows: list[tuple[date, float]]) -> float | None:
    """
    Solve Money-Weighted Annualized Return (XIRR, returned in percentage e.g. `12.5`)
    using damped Newton-Raphson with grid-scan + bisection fallback.

    Convention: deposits/initial capital are negative; withdrawals & terminal equity
    are positive. Returns `None` if span < 1 day or flows lack sign change.
    """
    if not cash_flows:
        return None
    grouped: dict[date, float] = {}
    for d, amt in cash_flows:
        if not math.isfinite(amt):
            continue
        grouped[d] = grouped.get(d, 0.0) + float(amt)

    cleaned = sorted((d, v) for d, v in grouped.items() if abs(v) > 1e-9)
    if len(cleaned) < 2:
        return None
    has_pos = any(v > 0 for _, v in cleaned)
    has_neg = any(v < 0 for _, v in cleaned)
    if not (has_pos and has_neg):
        return None

    d0 = cleaned[0][0]
    max_days = (cleaned[-1][0] - d0).days
    if max_days < 1:
        return None

    terms = [(amt, (d - d0).days / 365.0) for d, amt in cleaned]

    def _npv(rate: float) -> float:
        base = 1.0 + rate
        if base <= 1e-12:
            return float("inf")
        total = 0.0
        for amt, t in terms:
            if t == 0.0:
                total += amt
            else:
                try:
                    total += amt * math.pow(base, -t)
                except OverflowError:
                    return float("inf") if amt > 0 else float("-inf")
        return total

    def _dnpv(rate: float) -> float:
        base = 1.0 + rate
        if base <= 1e-12:
            return 0.0
        total = 0.0
        for amt, t in terms:
            if t != 0.0:
                with contextlib.suppress(OverflowError):
                    total += -t * amt * math.pow(base, -t - 1.0)
        return total

    for guess in (0.08, 0.0, -0.2, 0.35):
        r = guess
        for _ in range(40):
            if r <= -0.9999 or r > 50.0:
                break
            val = _npv(r)
            if not math.isfinite(val):
                break
            if abs(val) < 1e-7:
                return round(r * 100.0, 4)
            deriv = _dnpv(r)
            if abs(deriv) < 1e-12:
                break
            step = val / deriv
            next_r = r - max(-0.5, min(0.5, step))
            if next_r <= -0.999:
                next_r = (r - 0.999) * 0.5
            r = min(50.0, next_r)

    grid: list[float] = [
        -0.999,
        -0.995,
        -0.99,
        -0.95,
        -0.9,
        -0.8,
        -0.7,
        -0.6,
        -0.5,
        -0.4,
        -0.3,
        -0.2,
        -0.1,
        -0.05,
        0.0,
        0.05,
        0.1,
        0.2,
        0.35,
        0.5,
        0.75,
        1.0,
        1.5,
        2.0,
        3.0,
        5.0,
        10.0,
        20.0,
        50.0,
    ]
    prev_r = grid[0]
    prev_v = _npv(prev_r)
    for cur_r in grid[1:]:
        cur_v = _npv(cur_r)
        if math.isfinite(prev_v) and math.isfinite(cur_v):
            if abs(cur_v) < 1e-8:
                return round(cur_r * 100.0, 4)
            if prev_v * cur_v < 0.0:
                lo, hi = prev_r, cur_r
                v_lo = prev_v
                for _ in range(90):
                    mid = (lo + hi) * 0.5
                    v_mid = _npv(mid)
                    if not math.isfinite(v_mid):
                        break
                    if abs(v_mid) < 1e-8 or (hi - lo) < 1e-9:
                        return round(mid * 100.0, 4)
                    if v_lo * v_mid <= 0.0:
                        hi = mid
                    else:
                        lo, v_lo = mid, v_mid
                return round(((lo + hi) * 0.5) * 100.0, 4)
        prev_r, prev_v = cur_r, cur_v
    return None


def _compute_portfolio_nav_sync(
    *,
    account: dict[str, Any],
    trades: list[dict[str, Any]],
    bars_by_symbol: dict[str, tuple[list[str], list[float]]],
    benchmark_bars: tuple[list[str], list[float]],
    benchmark: str,
    cost_method: CostMethod,
    fx_rates: dict[str, float],
    sector_by_symbol: dict[str, str],
    currency_by_symbol: dict[str, CurrencyCode],
    write_epoch: int,
    start_date: str | None,
    end_date: str | None,
    fx_as_of: str,
    fx_source: str,
    daily_fx_rates: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """
    Pure-CPU synchronous historical NAV replay executed in `compute_executor`.
    """
    base_currency = normalize_currency(account.get("base_currency"), default="CNY")
    initial_cash = parse_decimal(
        account.get("initial_cash"), field_name="initial_cash", default=_ZERO
    )
    eff_method = normalize_cost_method(cost_method)

    sorted_trades = sort_trades_chronologically(trades)

    trades_by_day: dict[str, list[dict[str, Any]]] = {}
    for tr in sorted_trades:
        d_str = str(tr.get("trade_date") or "")[:10]
        if not d_str:
            continue
        trades_by_day.setdefault(d_str, []).append(tr)

    created_day = str(account.get("created_at") or "")[:10] or datetime.now(UTC).date().isoformat()
    inception_day = min(trades_by_day.keys()) if trades_by_day else created_day

    date_set: set[str] = {inception_day}
    date_set.update(trades_by_day.keys())
    for b_dates, _ in bars_by_symbol.values():
        for d in b_dates:
            if d >= inception_day:
                date_set.add(d)
    if benchmark != "NONE":
        for d in benchmark_bars[0]:
            if d >= inception_day:
                date_set.add(d)

    all_dates = sorted(date_set)
    if not all_dates:
        all_dates = [inception_day]

    # Pre-index close lookup helpers via bisect (forward-fill last known close on or before day)
    def _lookup_close(sym: str, day: str) -> float | None:
        pair = bars_by_symbol.get(sym)
        if not pair or not pair[0]:
            return None
        dates_arr, closes_arr = pair
        idx = bisect.bisect_right(dates_arr, day) - 1
        if idx >= 0:
            return closes_arr[idx]
        return None

    def _lookup_bench_close(day: str) -> float | None:
        dates_arr, closes_arr = benchmark_bars
        if not dates_arr:
            return None
        idx = bisect.bisect_right(dates_arr, day) - 1
        if idx >= 0:
            return closes_arr[idx]
        return None

    def _resolve_day_fx(day: str) -> tuple[dict[str, float], bool]:
        if daily_fx_rates and day in daily_fx_rates:
            return daily_fx_rates[day], False
        return fx_rates, True

    has_foreign_exposure = False
    fx_estimated_any = False

    available_cash = _ZERO
    positions: dict[str, _PositionReplayState] = {}
    total_realized_base = _ZERO
    total_dividend_base = _ZERO
    net_invested_base = _ZERO
    mwr_flows: list[tuple[date, float]] = []

    raw_daily_records: list[dict[str, Any]] = []
    twr_nav = 1.0
    prev_equity: float | None = None

    for day in all_dates:
        day_fx_rates, day_fx_is_spot = _resolve_day_fx(day)
        day_net_cf_base = _ZERO
        day_has_buy = False
        if day == inception_day and initial_cash > _ZERO:
            available_cash += initial_cash
            day_net_cf_base += initial_cash
            net_invested_base += initial_cash
            mwr_flows.append((_parse_iso_date(day), -float(initial_cash)))

        for tr in trades_by_day.get(day, []):
            ttype = str(tr.get("trade_type") or "").strip().upper()
            tr_ccy = normalize_currency(tr.get("currency"), default=base_currency)
            price = parse_decimal(tr.get("price"), field_name="price", default=_ZERO)
            qty = parse_decimal(tr.get("quantity"), field_name="quantity", default=_ZERO)
            fee = parse_decimal(tr.get("fee"), field_name="fee", default=_ZERO)
            fx_ovr_raw = tr.get("fx_rate_override")
            fx_ovr = (
                parse_decimal(fx_ovr_raw, field_name="fx_rate_override", allow_zero=False)
                if fx_ovr_raw is not None and str(fx_ovr_raw).strip() != ""
                else None
            )
            if tr_ccy != base_currency:
                has_foreign_exposure = True
                if fx_ovr is None and day_fx_is_spot:
                    fx_estimated_any = True

            if ttype == "CASH_IN":
                gross = (price * qty) if qty > _ZERO else price
                net = gross - fee
                cf_base = convert_decimal_currency(
                    net, tr_ccy, base_currency, day_fx_rates, fx_override=fx_ovr
                )
                available_cash += cf_base
                day_net_cf_base += cf_base
                net_invested_base += cf_base
                mwr_flows.append((_parse_iso_date(day), -float(cf_base)))
                continue

            if ttype == "CASH_OUT":
                gross = (price * qty) if qty > _ZERO else price
                out_total = gross + fee
                cf_base = convert_decimal_currency(
                    out_total, tr_ccy, base_currency, day_fx_rates, fx_override=fx_ovr
                )
                available_cash -= cf_base
                day_net_cf_base -= cf_base
                net_invested_base -= cf_base
                mwr_flows.append((_parse_iso_date(day), float(cf_base)))
                continue

            sym = str(tr.get("symbol") or "").strip().upper()
            if not sym:
                continue
            region = infer_listing_region(sym)

            if ttype == "DIVIDEND":
                gross_div = (price * qty) if qty > _ZERO else price
                net_div = gross_div - fee
                div_base = convert_decimal_currency(
                    net_div, tr_ccy, base_currency, day_fx_rates, fx_override=fx_ovr
                )
                available_cash += div_base
                total_dividend_base += div_base
                continue

            state = positions.get(sym)
            if state is None:
                state = _PositionReplayState(symbol=sym, currency=tr_ccy, region=region)
                positions[sym] = state

            if ttype == "BUY" and qty > _ZERO and price > _ZERO:
                day_has_buy = True
                gross_cost = price * qty + fee
                new_qty = state.quantity + qty
                if eff_method == "fifo":
                    unit_lot_cost = gross_cost / qty
                    state.lots.append(_FifoLot(quantity=qty, unit_cost=unit_lot_cost))
                    tot_lot_cost = sum((lot.quantity * lot.unit_cost for lot in state.lots), _ZERO)
                    state.avg_cost = tot_lot_cost / new_qty if new_qty > _ZERO else _ZERO
                else:
                    state.avg_cost = (state.quantity * state.avg_cost + gross_cost) / new_qty
                state.quantity = new_qty
                state.currency = tr_ccy
                available_cash -= convert_decimal_currency(
                    gross_cost, tr_ccy, base_currency, day_fx_rates, fx_override=fx_ovr
                )
            elif ttype == "SELL" and qty > _ZERO:
                if qty > state.quantity:
                    raise InvalidRequestError(
                        f"Insufficient holding for {sym} on {day}: attempted SELL {qty} "
                        f"exceeds held {state.quantity}."
                    )
                sell_qty = qty
                proceeds = price * sell_qty - fee
                if eff_method == "fifo":
                    to_consume = sell_qty
                    matched_cost = _ZERO
                    new_lots: list[_FifoLot] = []
                    for lot in state.lots:
                        if to_consume <= _ZERO:
                            new_lots.append(lot)
                            continue
                        if lot.quantity <= to_consume:
                            matched_cost += lot.quantity * lot.unit_cost
                            to_consume -= lot.quantity
                        else:
                            matched_cost += to_consume * lot.unit_cost
                            new_lots.append(
                                _FifoLot(
                                    quantity=lot.quantity - to_consume,
                                    unit_cost=lot.unit_cost,
                                )
                            )
                            to_consume = _ZERO
                    state.lots = new_lots
                    realized_delta = proceeds - matched_cost
                    rem = state.quantity - sell_qty
                    if rem <= _ZERO:
                        state.quantity = _ZERO
                        state.avg_cost = _ZERO
                    else:
                        state.quantity = rem
                        rem_cost = sum((lot.quantity * lot.unit_cost for lot in state.lots), _ZERO)
                        state.avg_cost = rem_cost / rem
                else:
                    realized_delta = (price - state.avg_cost) * sell_qty - fee
                    rem = state.quantity - sell_qty
                    if rem <= _ZERO:
                        state.quantity = _ZERO
                        state.avg_cost = _ZERO
                    else:
                        state.quantity = rem
                state.realized_pnl += realized_delta
                total_realized_base += convert_decimal_currency(
                    realized_delta, tr_ccy, base_currency, day_fx_rates, fx_override=fx_ovr
                )
                available_cash += convert_decimal_currency(
                    proceeds, tr_ccy, base_currency, day_fx_rates, fx_override=fx_ovr
                )

        # End-of-day mark-to-market across active positions using day FX (fallback to spot).
        mv_base = _ZERO
        for sym, state in positions.items():
            if state.quantity <= _ZERO:
                continue
            if state.currency != base_currency:
                has_foreign_exposure = True
                if day_fx_is_spot:
                    fx_estimated_any = True
            mkt_px = _lookup_close(sym, day)
            px_dec = Decimal(str(mkt_px)) if mkt_px is not None else state.avg_cost
            local_mv = state.quantity * px_dec
            mv_base += convert_decimal_currency(
                local_mv, state.currency, base_currency, day_fx_rates
            )

        equity_dec = available_cash + mv_base
        equity_flt = float(equity_dec)
        cf_flt = float(day_net_cf_base)

        # Sub-period flow-adjusted TWR:
        # - Pure cash inflow days (no same-day BUY) treat flow as end-of-day so TWR is invariant.
        # - Same-day inflow + BUY days treat inflow as start-of-period to avoid return distortion.
        if prev_equity is None:
            twr_nav = 1.0
        elif cf_flt > 0 and day_has_buy and (prev_equity + cf_flt) > 1e-6:
            sub_ret = equity_flt / (prev_equity + cf_flt) - 1.0
            if math.isfinite(sub_ret) and sub_ret > -0.9999:
                twr_nav *= 1.0 + sub_ret
        elif prev_equity > 1e-6:
            sub_ret = (equity_flt - cf_flt) / prev_equity - 1.0
            if math.isfinite(sub_ret) and sub_ret > -0.9999:
                twr_nav *= 1.0 + sub_ret
        elif (prev_equity + cf_flt) > 1e-6:
            sub_ret = equity_flt / (prev_equity + cf_flt) - 1.0
            if math.isfinite(sub_ret) and sub_ret > -0.9999:
                twr_nav *= 1.0 + sub_ret

        prev_equity = equity_flt
        raw_daily_records.append(
            {
                "trade_date": day,
                "total_equity": equity_flt,
                "cash_balance": float(available_cash),
                "market_value": float(mv_base),
                "net_cash_flow": cf_flt,
                "twr_nav": twr_nav,
                "bench_close": _lookup_bench_close(day) if benchmark != "NONE" else None,
            }
        )

    # Optional slice window [start_date, end_date] with re-normalized TWR / Benchmark NAV
    clean_start = start_date.strip()[:10] if start_date and start_date.strip() else ""
    clean_end = end_date.strip()[:10] if end_date and end_date.strip() else ""
    windowed = [
        rec
        for rec in raw_daily_records
        if (not clean_start or rec["trade_date"] >= clean_start)
        and (not clean_end or rec["trade_date"] <= clean_end)
    ]
    if not windowed:
        windowed = raw_daily_records

    base_twr_nav = windowed[0]["twr_nav"] if windowed and windowed[0]["twr_nav"] > 1e-9 else 1.0
    bench_base_close: float | None = None
    for rec in windowed:
        if rec["bench_close"] is not None and rec["bench_close"] > 0:
            bench_base_close = float(rec["bench_close"])
            break

    peak_nav = -1.0
    peak_date = windowed[0]["trade_date"] if windowed else ""
    max_dd = 0.0
    max_dd_peak_date = peak_date
    max_dd_trough_date = peak_date

    series: list[dict[str, Any]] = []
    for rec in windowed:
        norm_twr = rec["twr_nav"] / base_twr_nav
        if norm_twr > peak_nav:
            peak_nav = norm_twr
            peak_date = rec["trade_date"]
        dd_pct = ((norm_twr / peak_nav) - 1.0) * 100.0 if peak_nav > 1e-9 else 0.0
        if dd_pct < max_dd:
            max_dd = dd_pct
            max_dd_peak_date = peak_date
            max_dd_trough_date = rec["trade_date"]

        bench_nav: float | None = None
        bench_ret_pct: float | None = None
        if bench_base_close is not None and rec["bench_close"] is not None:
            bench_nav = round(float(rec["bench_close"]) / bench_base_close, 6)
            bench_ret_pct = round((bench_nav - 1.0) * 100.0, 4)

        series.append(
            {
                "trade_date": rec["trade_date"],
                "total_equity": round(rec["total_equity"], 4),
                "cash_balance": round(rec["cash_balance"], 4),
                "market_value": round(rec["market_value"], 4),
                "net_cash_flow": round(rec["net_cash_flow"], 4),
                "twr_nav": round(norm_twr, 6),
                "twr_return_pct": round((norm_twr - 1.0) * 100.0, 4),
                "drawdown_pct": round(dd_pct, 4),
                "benchmark_nav": bench_nav,
                "benchmark_return_pct": bench_ret_pct,
            }
        )

    terminal_equity_dec = (
        Decimal(str(raw_daily_records[-1]["total_equity"])) if raw_daily_records else _ZERO
    )
    terminal_date = _parse_iso_date(all_dates[-1])
    xirr_flows = list(mwr_flows)
    if terminal_equity_dec > _ZERO:
        xirr_flows.append((terminal_date, float(terminal_equity_dec)))
    mwr_pct = compute_xirr(xirr_flows)

    twr_total_pct = series[-1]["twr_return_pct"] if series else 0.0
    bench_total_pct = series[-1]["benchmark_return_pct"] if series else None
    excess_pct = (
        round(twr_total_pct - bench_total_pct, 4) if bench_total_pct is not None else None
    )

    # Terminal currency & sector attribution
    unrealized_total_base = _ZERO
    ccy_buckets: dict[str, tuple[Decimal, Decimal]] = {}
    sector_buckets: dict[str, tuple[Decimal, Decimal]] = {}
    total_gross_assets = max(_ZERO, available_cash)

    terminal_day = all_dates[-1]
    holding_entries: list[tuple[str, str, str, Decimal, Decimal]] = []
    for sym, state in positions.items():
        if state.quantity <= _ZERO:
            continue
        mkt_px = _lookup_close(sym, terminal_day)
        px_dec = Decimal(str(mkt_px)) if mkt_px is not None else state.avg_cost
        mv_local = state.quantity * px_dec
        unr_local = (px_dec - state.avg_cost) * state.quantity
        mv_b = convert_decimal_currency(mv_local, state.currency, base_currency, fx_rates)
        unr_b = convert_decimal_currency(unr_local, state.currency, base_currency, fx_rates)
        unrealized_total_base += unr_b
        total_gross_assets += max(_ZERO, mv_b)
        ccy_label = str(currency_by_symbol.get(sym) or state.currency)
        sec_label = sector_by_symbol.get(sym) or infer_listing_region(sym) or "Other"
        holding_entries.append((sym, ccy_label, sec_label, mv_b, unr_b))

    for _, ccy_label, sec_label, mv_b, unr_b in holding_entries:
        prev_mv, prev_u = ccy_buckets.get(ccy_label, (_ZERO, _ZERO))
        ccy_buckets[ccy_label] = (prev_mv + mv_b, prev_u + unr_b)
        prev_smv, prev_su = sector_buckets.get(sec_label, (_ZERO, _ZERO))
        sector_buckets[sec_label] = (prev_smv + mv_b, prev_su + unr_b)

    if available_cash > _ZERO:
        prev_mv, prev_u = ccy_buckets.get(base_currency, (_ZERO, _ZERO))
        ccy_buckets[base_currency] = (prev_mv + available_cash, prev_u)
        prev_smv, prev_su = sector_buckets.get("CASH", (_ZERO, _ZERO))
        sector_buckets["CASH"] = (prev_smv + available_cash, prev_su)

    def _serialize_buckets(buckets: dict[str, tuple[Decimal, Decimal]]) -> list[dict[str, Any]]:
        denom = float(total_gross_assets) if total_gross_assets > _ZERO else 0.0
        rows: list[dict[str, Any]] = []
        for label, (mv_b, unr_b) in sorted(buckets.items(), key=lambda kv: kv[1][0], reverse=True):
            w_pct = round(float(mv_b) / denom * 100.0, 2) if denom > 0.0 else 0.0
            rows.append(
                {
                    "label": label,
                    "market_value_base": fmt_money(mv_b),
                    "weight_pct": w_pct,
                    "unrealized_pnl_base": fmt_money(unr_b),
                }
            )
        return rows

    return {
        "account_id": str(account["account_id"]),
        "account_name": str(account["name"]),
        "base_currency": base_currency,
        "cost_method": eff_method,
        "benchmark": benchmark,
        "start_date": series[0]["trade_date"] if series else "",
        "end_date": series[-1]["trade_date"] if series else "",
        "write_epoch": int(write_epoch),
        "cache_hit": False,
        "twr_total_return_pct": twr_total_pct,
        "mwr_annualized_pct": mwr_pct,
        "max_drawdown_pct": round(max_dd, 4),
        "max_drawdown_peak_date": max_dd_peak_date,
        "max_drawdown_trough_date": max_dd_trough_date,
        "benchmark_total_return_pct": bench_total_pct,
        "excess_return_pct": excess_pct,
        "current_equity_base": fmt_money(terminal_equity_dec),
        "net_invested_base": fmt_money(net_invested_base),
        "realized_pnl_base": fmt_money(total_realized_base),
        "unrealized_pnl_base": fmt_money(unrealized_total_base),
        "series": series,
        "currency_exposure": _serialize_buckets(ccy_buckets),
        "sector_exposure": _serialize_buckets(sector_buckets),
        "fx_as_of": fx_as_of,
        "fx_source": fx_source,
        "fx_estimated": bool(has_foreign_exposure and fx_estimated_any),
        "twr_method": (
            "subperiod_flow_adjusted_estimated_fx"
            if (has_foreign_exposure and fx_estimated_any)
            else "subperiod_flow_adjusted"
        ),
    }


async def compute_portfolio_nav(
    storage: CompositeStorageEngine,
    engine: PortfolioLedgerEngine,
    *,
    account_id: str,
    cost_method: CostMethod | None = None,
    benchmark: str = "NONE",
    start_date: str | None = None,
    end_date: str | None = None,
) -> PortfolioNavResponse:
    """Compute or retrieve epoch-cached historical NAV, TWR/MWR & exposure attribution."""
    account = await storage.sqlite.get_portfolio_account(account_id)
    if account is None:
        raise InvalidRequestError(f"Portfolio account not found: {account_id}")

    fx_rates, fx_as_of, fx_source = await engine._resolve_rates()
    eff_method = normalize_cost_method(cost_method or account.get("cost_method"))
    eff_bench = normalize_nav_benchmark(benchmark)
    write_epoch = int(getattr(storage, "write_epoch", 0))
    clean_start = start_date.strip()[:10] if start_date and start_date.strip() else ""
    clean_end = end_date.strip()[:10] if end_date and end_date.strip() else ""
    acc_rev = str(account.get("updated_at") or "")
    cache_key = (
        f"{account_id}|{eff_method}|{eff_bench}|{clean_start}|{clean_end}"
        f"|{acc_rev}|{fx_as_of}|{fx_source}"
    )

    cached = await storage.sqlite.get_portfolio_nav_cache(
        cache_key=cache_key,
        write_epoch=write_epoch,
    )
    if cached is not None:
        cached["cache_hit"] = True
        return PortfolioNavResponse(**cached)

    trades = await storage.sqlite.list_portfolio_trades(account_id=account_id, descending=False)
    symbols = sorted(
        {
            str(tr.get("symbol") or "").strip().upper()
            for tr in trades
            if str(tr.get("symbol") or "").strip()
        }
    )

    bars_by_symbol: dict[str, tuple[list[str], list[float]]] = {}
    sector_by_symbol: dict[str, str] = {}
    currency_by_symbol: dict[str, CurrencyCode] = {}

    for sym in symbols:
        with contextlib.suppress(Exception):
            sec = await storage.sqlite.get_security(sym)
            if sec is not None:
                sector_by_symbol[sym] = sec.industry or infer_listing_region(sym)
        for tr in trades:
            if str(tr.get("symbol") or "").strip().upper() == sym:
                currency_by_symbol[sym] = normalize_currency(
                    tr.get("currency"), default=normalize_currency(account.get("base_currency"))
                )
        try:
            dv = await aload_data_view(
                storage, sym, timeframe=Timeframe.D1, adj_type=AdjustType.QFQ, years=10
            )
            if dv.bars:
                date_list = [b.ts.strftime("%Y-%m-%d") for b in dv.bars]
                close_list = [float(b.close) for b in dv.bars]
                bars_by_symbol[sym] = (date_list, close_list)
        except Exception as exc:
            logger.warning("NAV bar load failed for %s: %s", sym, exc)

    benchmark_bars: tuple[list[str], list[float]] = ([], [])
    if eff_bench != "NONE":
        with contextlib.suppress(Exception):
            bdv = await aload_data_view(
                storage, eff_bench, timeframe=Timeframe.D1, adj_type=AdjustType.NONE, years=10
            )
            if bdv.bars:
                benchmark_bars = (
                    [b.ts.strftime("%Y-%m-%d") for b in bdv.bars],
                    [float(b.close) for b in bdv.bars],
                )

    payload = await run_in_compute_executor(
        _compute_portfolio_nav_sync,
        account=account,
        trades=trades,
        bars_by_symbol=bars_by_symbol,
        benchmark_bars=benchmark_bars,
        benchmark=eff_bench,
        cost_method=eff_method,
        fx_rates=fx_rates,
        sector_by_symbol=sector_by_symbol,
        currency_by_symbol=currency_by_symbol,
        write_epoch=write_epoch,
        start_date=clean_start or None,
        end_date=clean_end or None,
        fx_as_of=fx_as_of,
        fx_source=fx_source,
    )

    with contextlib.suppress(Exception):
        await storage.sqlite.upsert_portfolio_nav_cache(
            cache_key=cache_key,
            account_id=account_id,
            cost_method=eff_method,
            benchmark=eff_bench,
            write_epoch=write_epoch,
            payload=payload,
        )

    return PortfolioNavResponse(
        **{
            **payload,
            "series": [PortfolioNavPoint(**pt) for pt in payload.get("series", [])],
            "currency_exposure": [
                PortfolioAttributionSlice(**s) for s in payload.get("currency_exposure", [])
            ],
            "sector_exposure": [
                PortfolioAttributionSlice(**s) for s in payload.get("sector_exposure", [])
            ],
        }
    )


__all__ = [
    "compute_portfolio_nav",
    "compute_rebalance_plan",
    "compute_xirr",
    "normalize_nav_benchmark",
]

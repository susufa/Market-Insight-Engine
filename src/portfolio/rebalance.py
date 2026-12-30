"""
src/portfolio/rebalance.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Target-weight rebalance and DCA planner extracted from `portfolio.nav`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from core.exceptions import InvalidRequestError
from core.market_profile import infer_listing_region
from core.security import validate_symbol
from portfolio.entities import (
    PortfolioRebalanceRequest,
    PortfolioRebalanceResponse,
    RebalanceOrderSuggestion,
    fmt_money,
    fmt_qty,
    parse_decimal,
)

if TYPE_CHECKING:
    from portfolio.engine import PortfolioLedgerEngine
    from storage.composite_engine import CompositeStorageEngine

_ZERO = Decimal("0")


def _lot_size_for_symbol(symbol: str) -> int:
    region = infer_listing_region(symbol)
    if region == "CN":
        return 100
    if region == "TW":
        return 1000
    if region == "JP":
        return 100
    return 1


async def compute_rebalance_plan(
    storage: CompositeStorageEngine,
    engine: PortfolioLedgerEngine,
    *,
    account_id: str,
    request: PortfolioRebalanceRequest,
) -> PortfolioRebalanceResponse:
    """Calculate target-weight rebalance trades with lot rounding, fees & optional DCA split."""
    from portfolio.engine import convert_decimal_currency  # noqa: PLC0415

    del storage
    summary = await engine.get_summary(account_id=account_id)
    if summary.accounts_count == 0 or not summary.accounts:
        raise InvalidRequestError(f"Portfolio account not found: {account_id}")

    acc_view = summary.accounts[0]
    base_currency = acc_view.base_currency
    fx_rates, _, _ = await engine._resolve_rates()

    target_map: dict[str, float] = {}
    for item in request.targets:
        sym = validate_symbol(item.symbol.strip().upper())
        if sym in target_map:
            raise InvalidRequestError(f"Duplicate target symbol in rebalance request: {sym}")
        target_map[sym] = float(item.target_weight_pct)

    weight_sum = sum(target_map.values())
    if weight_sum > 100.0001:
        raise InvalidRequestError(
            f"Target weights sum to {weight_sum:.2f}%, exceeding 100.00%."
        )

    positions_by_sym = {pos.symbol: pos for pos in summary.positions}
    all_syms = list(dict.fromkeys([*target_map.keys(), *positions_by_sym.keys()]))
    for sym in all_syms:
        if sym not in target_map:
            target_map[sym] = 0.0

    current_equity = Decimal(summary.total_assets)
    cash_delta_dec = parse_decimal(
        request.cash_delta, field_name="cash_delta", default=_ZERO, allow_negative=True
    )
    projected_equity = max(_ZERO, current_equity + cash_delta_dec)
    fee_rate = Decimal(str(request.fee_rate_bps)) / Decimal("10000")
    min_fee_dec = Decimal(str(request.min_fee))
    warnings: list[str] = []
    if cash_delta_dec + Decimal(summary.available_cash) < _ZERO:
        warnings.append("Requested cash withdrawal exceeds current available cash balance.")

    orders: list[RebalanceOrderSuggestion] = []
    total_fee_base = _ZERO
    projected_cash = Decimal(summary.available_cash) + cash_delta_dec

    for sym in all_syms:
        pos = positions_by_sym.get(sym)
        if pos is not None:
            cur_qty = Decimal(pos.quantity)
            px_local = Decimal(pos.latest_price)
            sec_ccy = pos.currency
            cur_mv_base = Decimal(pos.market_value_base)
            cur_w_pct = float(pos.weight_pct)
        else:
            cur_qty = _ZERO
            px_local_val, _, _, _, _ = await engine._resolve_symbol_quote(sym, _ZERO)
            px_local = px_local_val
            region = infer_listing_region(sym)
            sec_ccy = (
                "CNY"
                if region == "CN"
                else "HKD"
                if region == "HK"
                else "TWD"
                if region == "TW"
                else "JPY"
                if region == "JP"
                else "KRW"
                if region == "KR"
                else "USD"
            )
            cur_mv_base = _ZERO
            cur_w_pct = 0.0

        target_w_pct = target_map[sym]
        lot_size = _lot_size_for_symbol(sym) if request.enforce_lot_size else 1
        if px_local <= _ZERO:
            warnings.append(f"No local close quote found for {sym}; order kept as HOLD.")
            orders.append(
                RebalanceOrderSuggestion(
                    symbol=sym,
                    currency=sec_ccy,
                    latest_price="0.00",
                    current_qty=fmt_qty(cur_qty),
                    current_weight_pct=round(cur_w_pct, 2),
                    target_weight_pct=round(target_w_pct, 2),
                    post_trade_weight_pct=round(cur_w_pct, 2),
                    action="HOLD",
                    raw_delta_qty="0",
                    suggested_qty="0",
                    lot_size=lot_size,
                    estimated_amount_local="0.00",
                    estimated_amount_base="0.00",
                    estimated_fee_base="0.00",
                    dca_qty_per_period="0",
                )
            )
            continue

        px_base = convert_decimal_currency(px_local, sec_ccy, base_currency, fx_rates)
        target_mv_base = projected_equity * (Decimal(str(target_w_pct)) / Decimal("100"))
        delta_mv_base = target_mv_base - cur_mv_base
        raw_delta_qty = (delta_mv_base / px_base) if px_base > _ZERO else _ZERO

        if request.enforce_lot_size and lot_size > 1:
            lots_float = float(raw_delta_qty) / lot_size
            rounded_lots = int(round(lots_float))
            suggested_qty = Decimal(rounded_lots * lot_size)
        else:
            suggested_qty = Decimal(str(round(float(raw_delta_qty), 4)))

        if suggested_qty < _ZERO and abs(suggested_qty) > cur_qty:
            suggested_qty = -cur_qty
            if request.enforce_lot_size and lot_size > 1 and cur_qty >= Decimal(lot_size):
                suggested_qty = -Decimal((int(cur_qty) // lot_size) * lot_size)

        if abs(suggested_qty) <= Decimal("0.000001"):
            action: Any = "HOLD"
            suggested_qty = _ZERO
            est_local = _ZERO
            est_base = _ZERO
            est_fee = _ZERO
        elif suggested_qty > _ZERO:
            action = "BUY"
            est_local = suggested_qty * px_local
            est_base = suggested_qty * px_base
            est_fee = max(min_fee_dec, est_base * fee_rate)
            projected_cash -= est_base + est_fee
        else:
            action = "SELL"
            abs_q = abs(suggested_qty)
            est_local = abs_q * px_local
            est_base = abs_q * px_base
            est_fee = max(min_fee_dec, est_base * fee_rate)
            projected_cash += est_base - est_fee

        total_fee_base += est_fee
        post_qty = max(_ZERO, cur_qty + suggested_qty)
        post_mv_base = post_qty * px_base
        post_w_pct = (
            float(post_mv_base / projected_equity * Decimal("100"))
            if projected_equity > _ZERO
            else 0.0
        )
        dca_qty = suggested_qty / Decimal(request.dca_periods)

        orders.append(
            RebalanceOrderSuggestion(
                symbol=sym,
                currency=sec_ccy,
                latest_price=fmt_money(px_local),
                current_qty=fmt_qty(cur_qty),
                current_weight_pct=round(cur_w_pct, 2),
                target_weight_pct=round(target_w_pct, 2),
                post_trade_weight_pct=round(post_w_pct, 2),
                action=action,
                raw_delta_qty=f"{float(raw_delta_qty):.2f}",
                suggested_qty=fmt_qty(suggested_qty),
                lot_size=lot_size,
                estimated_amount_local=fmt_money(est_local),
                estimated_amount_base=fmt_money(est_base),
                estimated_fee_base=fmt_money(est_fee),
                dca_qty_per_period=f"{float(dca_qty):.2f}",
            )
        )

    if projected_cash < _ZERO:
        warnings.append(
            "Projected post-trade cash is negative; increase cash deposit or trim buys."
        )

    return PortfolioRebalanceResponse(
        account_id=account_id,
        base_currency=base_currency,
        current_equity_base=fmt_money(current_equity),
        cash_delta_base=fmt_money(cash_delta_dec),
        projected_equity_base=fmt_money(projected_equity),
        projected_cash_base=fmt_money(projected_cash),
        target_weight_sum_pct=round(weight_sum, 2),
        total_estimated_fee_base=fmt_money(total_fee_base),
        dca_periods=request.dca_periods,
        orders=orders,
        warnings=warnings,
    )


__all__ = ["compute_rebalance_plan"]

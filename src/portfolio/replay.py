"""
src/portfolio/replay.py
~~~~~~~~~~~~~~~~~~~~~~~
Pure `decimal.Decimal` double-entry chronological trade replay for local
private portfolio accounts (`weighted_avg` and exact `FIFO` lot accounting).

Zero floating-point intermediate arithmetic (`ROUND_HALF_UP` at display boundaries only).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from core.exceptions import InvalidRequestError
from core.fx_service import STATIC_FALLBACK_RATES_PER_USD
from core.market_profile import MARKET_PROFILES, infer_listing_region
from core.security import validate_symbol
from portfolio.entities import (
    CostMethod,
    CurrencyCode,
    fmt_qty,
    normalize_currency,
    parse_decimal,
)

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


def convert_decimal_currency(
    amount: Decimal,
    from_currency: str,
    to_currency: str,
    rates_per_usd: Mapping[str, float | Decimal],
    *,
    fx_override: Decimal | None = None,
) -> Decimal:
    """
    Convert a `Decimal` monetary amount cleanly using either an explicit
    trade-time `fx_override` (`1 from_currency = fx_override to_currency`)
    or USD-pivot reference rates without any intermediate float truncation.
    """
    src = normalize_currency(from_currency)
    dst = normalize_currency(to_currency)
    if src == dst or amount == _ZERO:
        return amount
    if fx_override is not None:
        if fx_override <= _ZERO:
            raise InvalidRequestError("fx_rate_override must be greater than zero.")
        return amount * fx_override
    src_raw = rates_per_usd.get(src) or STATIC_FALLBACK_RATES_PER_USD.get(src)
    dst_raw = rates_per_usd.get(dst) or STATIC_FALLBACK_RATES_PER_USD.get(dst)
    src_rate = Decimal(str(src_raw))
    dst_rate = Decimal(str(dst_raw))
    if src_rate <= _ZERO or dst_rate <= _ZERO:
        raise InvalidRequestError("Exchange reference rates must be positive.")
    return (amount / src_rate) * dst_rate


def _validate_iso_trade_date(raw: str) -> str:
    clean = str(raw or "").strip()[:10]
    try:
        parsed = date.fromisoformat(clean)
    except ValueError as exc:
        raise InvalidRequestError(
            f"trade_date must be YYYY-MM-DD, got '{raw}'."
        ) from exc
    return parsed.isoformat()


def _default_symbol_currency(symbol: str, base_currency: CurrencyCode) -> CurrencyCode:
    if not symbol:
        return base_currency
    region = infer_listing_region(symbol)
    cur = MARKET_PROFILES[region].currency
    return normalize_currency(cur, default=base_currency)


@dataclass
class _FifoLot:
    quantity: Decimal
    unit_cost: Decimal


@dataclass
class _PositionReplayState:
    symbol: str
    currency: CurrencyCode
    region: str
    quantity: Decimal = _ZERO
    avg_cost: Decimal = _ZERO
    realized_pnl: Decimal = _ZERO
    lots: list[_FifoLot] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.lots is None:
            self.lots = []


@dataclass
class _ReplayOutcome:
    available_cash: Decimal
    positions: dict[str, _PositionReplayState]
    total_realized_pnl_base: Decimal
    total_dividend_income_base: Decimal


def normalize_cost_method(raw: str | None) -> CostMethod:
    cleaned = str(raw or "weighted_avg").strip().lower()
    if cleaned not in ("weighted_avg", "fifo"):
        raise InvalidRequestError("cost_method must be 'weighted_avg' or 'fifo'.")
    return cleaned  # type: ignore[return-value]


def sort_trades_chronologically(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Shared deterministic chronological ordering for replay, ledger, and NAV."""
    return sorted(
        trades,
        key=lambda r: (
            str(r.get("trade_date") or "")[:10],
            str(r.get("created_at") or ""),
            str(r.get("trade_id") or ""),
        ),
    )


def replay_account_trades(
    account: dict[str, Any],
    trades: list[dict[str, Any]],
    rates_per_usd: Mapping[str, float | Decimal],
    *,
    cost_method: CostMethod | None = None,
) -> _ReplayOutcome:
    """
    Pure chronological `Decimal` replay of `CASH_IN`, `CASH_OUT`, `BUY`, `SELL`,
    and `DIVIDEND` rows from `initial_cash` under either moving weighted-average
    or exact FIFO lot accounting. Enforces oversell rejection cleanly.
    """
    eff_cost_method = normalize_cost_method(cost_method or account.get("cost_method"))
    base_currency = normalize_currency(account["base_currency"])
    available_cash = parse_decimal(account["initial_cash"], field_name="initial_cash")
    positions: dict[str, _PositionReplayState] = {}
    total_realized_base = _ZERO
    total_dividend_base = _ZERO

    ordered = sort_trades_chronologically(trades)

    for tr in ordered:
        ttype = str(tr["trade_type"]).strip().upper()
        tr_currency = normalize_currency(tr.get("currency"), default=base_currency)
        price = parse_decimal(tr.get("price"), field_name="price")
        qty = parse_decimal(tr.get("quantity"), field_name="quantity")
        fee = parse_decimal(tr.get("fee"), field_name="fee", default=_ZERO)
        fx_ovr_raw = tr.get("fx_rate_override")
        fx_ovr = (
            parse_decimal(fx_ovr_raw, field_name="fx_rate_override", allow_zero=False)
            if fx_ovr_raw is not None and str(fx_ovr_raw).strip() != ""
            else None
        )

        if ttype == "CASH_IN":
            gross = (price * qty) if qty > _ZERO else price
            net = gross - fee
            available_cash += convert_decimal_currency(
                net, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            continue

        if ttype == "CASH_OUT":
            gross = (price * qty) if qty > _ZERO else price
            out_total = gross + fee
            available_cash -= convert_decimal_currency(
                out_total, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            continue

        sym_raw = str(tr.get("symbol") or "").strip().upper()
        if not sym_raw:
            raise InvalidRequestError(f"{ttype} trade requires a valid symbol.")
        sym = validate_symbol(sym_raw)
        region = infer_listing_region(sym)

        if ttype == "DIVIDEND":
            gross_div = (price * qty) if qty > _ZERO else price
            net_div = gross_div - fee
            div_base = convert_decimal_currency(
                net_div, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            available_cash += div_base
            total_dividend_base += div_base
            continue

        if qty <= _ZERO:
            raise InvalidRequestError(f"{ttype} trade quantity must be greater than zero.")

        state = positions.get(sym)
        if state is None:
            state = _PositionReplayState(symbol=sym, currency=tr_currency, region=region)
            positions[sym] = state

        if ttype == "BUY":
            if price <= _ZERO:
                raise InvalidRequestError("BUY price must be greater than zero.")
            gross_cost = price * qty + fee
            new_qty = state.quantity + qty
            if eff_cost_method == "fifo":
                unit_lot_cost = gross_cost / qty
                state.lots.append(_FifoLot(quantity=qty, unit_cost=unit_lot_cost))
                total_lot_cost = sum((lot.quantity * lot.unit_cost for lot in state.lots), _ZERO)
                state.avg_cost = total_lot_cost / new_qty if new_qty > _ZERO else _ZERO
            else:
                state.avg_cost = (state.quantity * state.avg_cost + gross_cost) / new_qty
            state.quantity = new_qty
            state.currency = tr_currency
            available_cash -= convert_decimal_currency(
                gross_cost, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            continue

        if ttype == "SELL":
            if qty > state.quantity:
                raise InvalidRequestError(
                    f"Insufficient holding for {sym}: attempted SELL {fmt_qty(qty)} "
                    f"exceeds held {fmt_qty(state.quantity)}."
                )
            proceeds = price * qty - fee
            if eff_cost_method == "fifo":
                to_consume = qty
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
                            _FifoLot(quantity=lot.quantity - to_consume, unit_cost=lot.unit_cost)
                        )
                        to_consume = _ZERO
                state.lots = new_lots
                realized_delta = proceeds - matched_cost
                remaining = state.quantity - qty
                if remaining <= _ZERO:
                    state.quantity = _ZERO
                    state.avg_cost = _ZERO
                else:
                    state.quantity = remaining
                    rem_cost = sum((lot.quantity * lot.unit_cost for lot in state.lots), _ZERO)
                    state.avg_cost = rem_cost / remaining
            else:
                realized_delta = (price - state.avg_cost) * qty - fee
                remaining = state.quantity - qty
                if remaining == _ZERO:
                    state.quantity = _ZERO
                    state.avg_cost = _ZERO
                else:
                    state.quantity = remaining
            state.realized_pnl += realized_delta
            total_realized_base += convert_decimal_currency(
                realized_delta, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            available_cash += convert_decimal_currency(
                proceeds, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            continue

        raise InvalidRequestError(f"Unsupported trade_type: {ttype}")

    return _ReplayOutcome(
        available_cash=available_cash,
        positions=positions,
        total_realized_pnl_base=total_realized_base,
        total_dividend_income_base=total_dividend_base,
    )

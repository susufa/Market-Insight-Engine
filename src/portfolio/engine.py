"""
src/portfolio/engine.py
~~~~~~~~~~~~~~~~~~~~~~~
High-precision `decimal.Decimal` double-entry accounting engine, chronological
trade replay (`BUY`/`SELL`/`DIVIDEND`/`CASH_IN`/`CASH_OUT`), multi-currency
valuation (`FxRateService`), and risk exposure attribution (`0.7.5`).

Zero floating-point intermediate arithmetic (`ROUND_HALF_UP` at display boundaries only).
Zero personal holdings/trade details emitted to logs or external services.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from core.entities import Timeframe, infer_security_industry
from core.exceptions import InvalidRequestError
from core.fx_service import STATIC_FALLBACK_RATES_PER_USD, FxRateService, get_fx_service
from core.market_profile import MARKET_PROFILES, infer_listing_region
from core.security import validate_symbol
from portfolio.entities import (
    AccountMiniSummary,
    AllocationSlice,
    CurrencyCode,
    MaxSinglePositionInfo,
    PortfolioAccountCreateRequest,
    PortfolioAccountUpdateRequest,
    PortfolioAccountView,
    PortfolioPositionView,
    PortfolioPriceAlertUpsertRequest,
    PortfolioPriceAlertView,
    PortfolioRiskAlertItem,
    PortfolioRiskConfigUpdateRequest,
    PortfolioRiskConfigView,
    PortfolioSummaryResponse,
    PortfolioTradeCreateRequest,
    PortfolioTradeUpdateRequest,
    PortfolioTradeView,
    fmt_money,
    fmt_price,
    fmt_qty,
    normalize_currency,
    parse_decimal,
)
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import SQLiteMetadataManager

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
class _PositionReplayState:
    symbol: str
    currency: CurrencyCode
    region: str
    quantity: Decimal = _ZERO
    avg_cost: Decimal = _ZERO
    realized_pnl: Decimal = _ZERO


@dataclass
class _ReplayOutcome:
    available_cash: Decimal
    positions: dict[str, _PositionReplayState]
    total_realized_pnl_base: Decimal
    total_dividend_income_base: Decimal


def replay_account_trades(
    account: dict[str, Any],
    trades: list[dict[str, Any]],
    rates_per_usd: Mapping[str, float | Decimal],
) -> _ReplayOutcome:
    """
    Pure chronological `Decimal` replay of `CASH_IN`, `CASH_OUT`, `BUY`, `SELL`,
    and `DIVIDEND` rows from `initial_cash`. Enforces oversell rejection cleanly.
    """
    base_currency = normalize_currency(account["base_currency"])
    available_cash = parse_decimal(account["initial_cash"], field_name="initial_cash")
    positions: dict[str, _PositionReplayState] = {}
    total_realized_base = _ZERO
    total_dividend_base = _ZERO

    ordered = sorted(
        trades,
        key=lambda r: (
            str(r.get("trade_date") or ""),
            str(r.get("created_at") or ""),
            str(r.get("trade_id") or ""),
        ),
    )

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
            realized_delta = (price - state.avg_cost) * qty - fee
            state.realized_pnl += realized_delta
            total_realized_base += convert_decimal_currency(
                realized_delta, tr_currency, base_currency, rates_per_usd, fx_override=fx_ovr
            )
            remaining = state.quantity - qty
            if remaining == _ZERO:
                state.quantity = _ZERO
                state.avg_cost = _ZERO
            else:
                state.quantity = remaining
            proceeds = price * qty - fee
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


class PortfolioLedgerEngine:
    """
    Coordinates SQLite V9 private ledger persistence, `Decimal` recompute,
    local OHLCV valuation, `FxRateService` conversions, and safe backup exports.
    """

    def __init__(
        self,
        storage: CompositeStorageEngine,
        *,
        fx_service: FxRateService | None = None,
    ) -> None:
        self._storage = storage
        self._sqlite: SQLiteMetadataManager = storage.sqlite
        self._fx = fx_service or get_fx_service()

    async def _resolve_rates(self) -> tuple[dict[str, float], str, str]:
        try:
            snap = await self._fx.get_rates()
            return dict(snap.rates_per_usd), snap.as_of, snap.source
        except Exception:
            return (
                dict(STATIC_FALLBACK_RATES_PER_USD),
                datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "static_fallback",
            )

    async def _resolve_symbol_quote(
        self,
        symbol: str,
        avg_cost: Decimal,
    ) -> tuple[Decimal, Decimal, str, str, str]:
        """
        Return `(latest_price, daily_change, price_source, sec_name, sec_industry)`
        from local storage + SQLite `securities`, smoothing missing OHLCV to `avg_cost`.
        """
        sec_name = symbol
        sec_industry = infer_security_industry(symbol) or "Other"
        with contextlib.suppress(Exception):
            sec = await self._sqlite.get_security(symbol)
            if sec is not None:
                sec_name = sec.name or symbol
                sec_industry = sec.industry or infer_security_industry(symbol) or "Other"

        end_dt = datetime.now(UTC) + timedelta(days=1)
        start_dt = end_dt - timedelta(days=45)
        try:
            df = await self._storage.read_bars(symbol, Timeframe.D1, start_dt, end_dt)
            if df is not None and df.height > 0:
                rows = sorted(df.to_dicts(), key=lambda r: str(r.get("ts") or ""))
                latest_close = Decimal(str(rows[-1].get("close") or avg_cost))
                if len(rows) >= 2:
                    prev_close = Decimal(str(rows[-2].get("close") or latest_close))
                else:
                    prev_close = Decimal(str(rows[-1].get("open") or latest_close))
                daily_change = latest_close - prev_close
                return latest_close, daily_change, "market", sec_name, sec_industry
        except Exception:
            pass

        return avg_cost, _ZERO, "cost_fallback", sec_name, sec_industry

    # ── Account CRUD ────────────────────────────────────────────────────── #

    async def list_accounts(self) -> list[PortfolioAccountView]:
        rows = await self._sqlite.list_portfolio_accounts()
        return [PortfolioAccountView(**r) for r in rows]

    async def create_account(
        self, req: PortfolioAccountCreateRequest
    ) -> PortfolioAccountView:
        init_cash = parse_decimal(req.initial_cash, field_name="initial_cash")
        acc_id = f"acc_{uuid.uuid4().hex[:12]}"
        row = await self._sqlite.create_portfolio_account(
            {
                "account_id": acc_id,
                "name": req.name.strip(),
                "base_currency": normalize_currency(req.base_currency),
                "initial_cash": fmt_money(init_cash),
                "available_cash": fmt_money(init_cash),
                "notes": req.notes.strip(),
            }
        )
        return PortfolioAccountView(**row)

    async def update_account(
        self,
        account_id: str,
        req: PortfolioAccountUpdateRequest,
    ) -> PortfolioAccountView | None:
        existing = await self._sqlite.get_portfolio_account(account_id)
        if existing is None:
            return None
        updates: dict[str, Any] = {}
        if req.name is not None:
            updates["name"] = req.name.strip()
        if req.base_currency is not None:
            updates["base_currency"] = normalize_currency(req.base_currency)
        if req.initial_cash is not None:
            updates["initial_cash"] = fmt_money(
                parse_decimal(req.initial_cash, field_name="initial_cash")
            )
        if req.notes is not None:
            updates["notes"] = req.notes.strip()

        updated = await self._sqlite.update_portfolio_account(account_id, updates)
        if updated is None:
            return None
        await self.recompute_account(account_id)
        refreshed = await self._sqlite.get_portfolio_account(account_id)
        return PortfolioAccountView(**(refreshed or updated))

    async def delete_account(self, account_id: str) -> bool:
        return await self._sqlite.delete_portfolio_account(account_id)

    # ── Trade CRUD + Deterministic Recompute ────────────────────────────── #

    async def list_trades(
        self,
        *,
        account_id: str | None = None,
        symbol: str | None = None,
        trade_type: str | None = None,
    ) -> list[PortfolioTradeView]:
        rows = await self._sqlite.list_portfolio_trades(
            account_id=account_id,
            symbol=symbol,
            trade_type=trade_type,
            descending=True,
        )
        return [PortfolioTradeView(**r) for r in rows]

    def _normalize_trade_fields(
        self,
        *,
        trade_type: str,
        symbol: str,
        currency: str | None,
        price: Any,
        quantity: Any,
        fee: Any,
        fx_rate_override: Any,
        trade_date: str,
        account_base_currency: CurrencyCode,
    ) -> dict[str, Any]:
        ttype = str(trade_type).strip().upper()
        if ttype not in ("BUY", "SELL", "DIVIDEND", "CASH_IN", "CASH_OUT"):
            raise InvalidRequestError(f"Unsupported trade_type: {ttype}")

        clean_sym = ""
        if ttype in ("BUY", "SELL", "DIVIDEND"):
            raw_s = str(symbol or "").strip().upper()
            if not raw_s:
                raise InvalidRequestError(f"{ttype} requires a valid stock symbol.")
            clean_sym = validate_symbol(raw_s)

        resolved_currency = (
            normalize_currency(currency)
            if currency
            else _default_symbol_currency(clean_sym, account_base_currency)
        )
        p_dec = parse_decimal(price, field_name="price")
        q_dec = parse_decimal(quantity, field_name="quantity")
        f_dec = parse_decimal(fee, field_name="fee", default=_ZERO)
        fx_dec = (
            parse_decimal(fx_rate_override, field_name="fx_rate_override", allow_zero=False)
            if fx_rate_override is not None and str(fx_rate_override).strip() != ""
            else None
        )
        iso_date = _validate_iso_trade_date(trade_date)

        return {
            "trade_type": ttype,
            "symbol": clean_sym,
            "currency": resolved_currency,
            "price": fmt_price(p_dec),
            "quantity": fmt_qty(q_dec),
            "fee": fmt_money(f_dec),
            "fx_rate_override": fmt_price(fx_dec) if fx_dec is not None else None,
            "trade_date": iso_date,
        }

    async def create_trade(self, req: PortfolioTradeCreateRequest) -> PortfolioTradeView:
        account = await self._sqlite.get_portfolio_account(req.account_id)
        if account is None:
            raise InvalidRequestError(f"Portfolio account '{req.account_id}' not found.")

        base_cur = normalize_currency(account["base_currency"])
        norm = self._normalize_trade_fields(
            trade_type=req.trade_type,
            symbol=req.symbol,
            currency=req.currency,
            price=req.price,
            quantity=req.quantity,
            fee=req.fee,
            fx_rate_override=req.fx_rate_override,
            trade_date=req.trade_date,
            account_base_currency=base_cur,
        )
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        candidate = {
            "trade_id": f"trd_{uuid.uuid4().hex[:12]}",
            "account_id": req.account_id,
            **norm,
            "notes": req.notes.strip(),
            "created_at": now_iso,
            "updated_at": now_iso,
        }

        existing_trades = await self._sqlite.list_portfolio_trades(account_id=req.account_id)
        rates, _, _ = await self._resolve_rates()
        # Simulate chronological replay first so oversell fails BEFORE DB write
        replay_account_trades(account, [*existing_trades, candidate], rates)

        inserted = await self._sqlite.insert_portfolio_trade(candidate)
        await self.recompute_account(req.account_id, rates_override=rates)
        return PortfolioTradeView(**inserted)

    async def update_trade(
        self,
        trade_id: str,
        req: PortfolioTradeUpdateRequest,
    ) -> PortfolioTradeView | None:
        existing = await self._sqlite.get_portfolio_trade(trade_id)
        if existing is None:
            return None
        account = await self._sqlite.get_portfolio_account(existing["account_id"])
        if account is None:
            return None

        base_cur = normalize_currency(account["base_currency"])
        next_fx = (
            None
            if req.clear_fx_override
            else (
                req.fx_rate_override
                if req.fx_rate_override is not None
                else existing.get("fx_rate_override")
            )
        )
        norm = self._normalize_trade_fields(
            trade_type=req.trade_type or existing["trade_type"],
            symbol=req.symbol if req.symbol is not None else existing["symbol"],
            currency=req.currency if req.currency is not None else existing["currency"],
            price=req.price if req.price is not None else existing["price"],
            quantity=req.quantity if req.quantity is not None else existing["quantity"],
            fee=req.fee if req.fee is not None else existing["fee"],
            fx_rate_override=next_fx,
            trade_date=req.trade_date if req.trade_date is not None else existing["trade_date"],
            account_base_currency=base_cur,
        )
        merged = {
            **existing,
            **norm,
            "notes": req.notes.strip() if req.notes is not None else existing["notes"],
        }

        all_trades = await self._sqlite.list_portfolio_trades(account_id=existing["account_id"])
        simulated = [merged if t["trade_id"] == trade_id else t for t in all_trades]
        rates, _, _ = await self._resolve_rates()
        # Simulate first to guard against breaking subsequent SELLs
        replay_account_trades(account, simulated, rates)

        updated = await self._sqlite.update_portfolio_trade(trade_id, merged)
        if updated is None:
            return None
        await self.recompute_account(existing["account_id"], rates_override=rates)
        return PortfolioTradeView(**updated)

    async def delete_trade(self, trade_id: str) -> bool:
        existing = await self._sqlite.get_portfolio_trade(trade_id)
        if existing is None:
            return False
        account = await self._sqlite.get_portfolio_account(existing["account_id"])
        if account is None:
            return False

        all_trades = await self._sqlite.list_portfolio_trades(account_id=existing["account_id"])
        simulated = [t for t in all_trades if t["trade_id"] != trade_id]
        rates, _, _ = await self._resolve_rates()
        # Verify remaining sequence remains valid (deleting an early BUY may invalidate later SELL)
        replay_account_trades(account, simulated, rates)

        deleted = await self._sqlite.delete_portfolio_trade(trade_id)
        if deleted:
            await self.recompute_account(existing["account_id"], rates_override=rates)
        return deleted

    # ── Recompute & Snapshot Persistence ────────────────────────────────── #

    async def recompute_account(
        self,
        account_id: str,
        *,
        rates_override: Mapping[str, float | Decimal] | None = None,
    ) -> _ReplayOutcome:
        account = await self._sqlite.get_portfolio_account(account_id)
        if account is None:
            raise InvalidRequestError(f"Portfolio account '{account_id}' not found.")
        trades = await self._sqlite.list_portfolio_trades(account_id=account_id)
        if rates_override is not None:
            rates = rates_override
        else:
            rates, _, _ = await self._resolve_rates()

        outcome = replay_account_trades(account, trades, rates)
        base_cur = normalize_currency(account["base_currency"])

        # Evaluate active holdings (`quantity > 0`) for snapshot table
        raw_rows: list[dict[str, Any]] = []
        total_mv_base = _ZERO
        for state in outcome.positions.values():
            if state.quantity <= _ZERO:
                continue
            latest_px, _daily_chg, px_source, _name, _ind = await self._resolve_symbol_quote(
                state.symbol, state.avg_cost
            )
            mv_local = latest_px * state.quantity
            mv_base = convert_decimal_currency(mv_local, state.currency, base_cur, rates)
            unrealized_local = (latest_px - state.avg_cost) * state.quantity
            unrealized_base = convert_decimal_currency(
                unrealized_local, state.currency, base_cur, rates
            )
            cost_basis_local = state.avg_cost * state.quantity
            unrealized_pct = (
                (unrealized_local / cost_basis_local) * _HUNDRED
                if cost_basis_local > _ZERO
                else _ZERO
            )
            total_mv_base += mv_base
            raw_rows.append(
                {
                    "account_id": account_id,
                    "symbol": state.symbol,
                    "currency": state.currency,
                    "region": state.region,
                    "quantity": fmt_qty(state.quantity),
                    "avg_cost": fmt_price(state.avg_cost),
                    "latest_price": fmt_price(latest_px),
                    "market_value": fmt_money(mv_local),
                    "market_value_base_dec": mv_base,
                    "market_value_base": fmt_money(mv_base),
                    "unrealized_pnl": fmt_money(unrealized_local),
                    "unrealized_pnl_base": fmt_money(unrealized_base),
                    "unrealized_pnl_pct": fmt_money(unrealized_pct),
                    "realized_pnl": fmt_money(state.realized_pnl),
                    "price_source": px_source,
                }
            )

        total_assets_base = total_mv_base + outcome.available_cash
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        snapshot_rows: list[dict[str, Any]] = []
        for row in raw_rows:
            mv_b: Decimal = row.pop("market_value_base_dec")
            w_pct = (
                (mv_b / total_assets_base) * _HUNDRED
                if total_assets_base > _ZERO
                else _ZERO
            )
            row["weight_pct"] = fmt_money(w_pct)
            row["updated_at"] = now_iso
            snapshot_rows.append(row)

        await self._sqlite.replace_account_ledger_snapshot(
            account_id=account_id,
            available_cash=fmt_money(outcome.available_cash),
            positions=snapshot_rows,
        )
        return outcome

    # ── Risk Config & Per-Symbol Price Alerts (0.7.6) ───────────────────── #

    async def get_risk_config(self) -> PortfolioRiskConfigView:
        row = await self._sqlite.get_portfolio_risk_settings()
        return PortfolioRiskConfigView(
            max_single_weight_pct=str(row["max_single_weight_pct"]),
            max_sector_weight_pct=str(row["max_sector_weight_pct"]),
            updated_at=str(row.get("updated_at") or ""),
        )

    async def update_risk_config(
        self, req: PortfolioRiskConfigUpdateRequest
    ) -> PortfolioRiskConfigView:
        single_pct = parse_decimal(
            req.max_single_weight_pct,
            field_name="max_single_weight_pct",
            allow_zero=False,
        )
        sector_pct = parse_decimal(
            req.max_sector_weight_pct,
            field_name="max_sector_weight_pct",
            allow_zero=False,
        )
        min_pct = Decimal("5")
        max_pct = Decimal("100")
        if single_pct < min_pct or single_pct > max_pct:
            raise InvalidRequestError(
                "max_single_weight_pct must be between 5 and 100."
            )
        if sector_pct < min_pct or sector_pct > max_pct:
            raise InvalidRequestError(
                "max_sector_weight_pct must be between 5 and 100."
            )
        saved = await self._sqlite.upsert_portfolio_risk_settings(
            max_single_weight_pct=fmt_money(single_pct),
            max_sector_weight_pct=fmt_money(sector_pct),
        )
        return PortfolioRiskConfigView(
            max_single_weight_pct=str(saved["max_single_weight_pct"]),
            max_sector_weight_pct=str(saved["max_sector_weight_pct"]),
            updated_at=str(saved.get("updated_at") or ""),
        )

    async def upsert_price_alert(
        self, symbol: str, req: PortfolioPriceAlertUpsertRequest
    ) -> PortfolioPriceAlertView:
        acc_id = req.account_id.strip()
        acc = await self._sqlite.get_portfolio_account(acc_id)
        if acc is None:
            raise InvalidRequestError(f"Portfolio account '{acc_id}' not found.")
        clean_sym = validate_symbol(symbol.strip().upper())

        tp_dec = (
            parse_decimal(req.take_profit_price, field_name="take_profit_price", allow_zero=False)
            if req.take_profit_price is not None and str(req.take_profit_price).strip() != ""
            else None
        )
        sl_dec = (
            parse_decimal(req.stop_loss_price, field_name="stop_loss_price", allow_zero=False)
            if req.stop_loss_price is not None and str(req.stop_loss_price).strip() != ""
            else None
        )
        if tp_dec is not None and sl_dec is not None and sl_dec >= tp_dec:
            raise InvalidRequestError(
                "stop_loss_price must be strictly lower than take_profit_price."
            )
        if tp_dec is None and sl_dec is None:
            await self._sqlite.delete_portfolio_price_alert(
                account_id=acc_id, symbol=clean_sym
            )
            return PortfolioPriceAlertView(
                account_id=acc_id,
                symbol=clean_sym,
                take_profit_price=None,
                stop_loss_price=None,
                notes=req.notes.strip(),
                updated_at="",
            )
        saved = await self._sqlite.upsert_portfolio_price_alert(
            account_id=acc_id,
            symbol=clean_sym,
            take_profit_price=fmt_price(tp_dec) if tp_dec is not None else None,
            stop_loss_price=fmt_price(sl_dec) if sl_dec is not None else None,
            notes=req.notes.strip(),
        )
        return PortfolioPriceAlertView(**saved)

    async def delete_price_alert(self, *, account_id: str, symbol: str) -> bool:
        acc_id = account_id.strip()
        clean_sym = validate_symbol(symbol.strip().upper())
        return await self._sqlite.delete_portfolio_price_alert(
            account_id=acc_id, symbol=clean_sym
        )

    # ── Portfolio Valuation Summary & Allocations ───────────────────────── #

    async def get_summary(
        self,
        *,
        account_id: str | None = None,
        base_currency: CurrencyCode | None = None,
    ) -> PortfolioSummaryResponse:
        rates, fx_as_of, fx_source = await self._resolve_rates()

        if account_id and account_id.strip():
            acc = await self._sqlite.get_portfolio_account(account_id.strip())
            if acc is None:
                raise InvalidRequestError(f"Portfolio account '{account_id}' not found.")
            accounts = [acc]
            scope: Literal["account", "consolidated"] = "account"
            target_base = normalize_currency(
                base_currency, default=normalize_currency(acc["base_currency"])
            )
        else:
            accounts = await self._sqlite.list_portfolio_accounts()
            scope = "consolidated"
            target_base = normalize_currency(base_currency, default="CNY")

        total_cash_target = _ZERO
        total_realized_target = _ZERO
        total_dividend_target = _ZERO
        total_trades_count = 0

        # Consolidated map per symbol across selected account(s)
        @dataclass
        class _AggPos:
            symbol: str
            name: str
            currency: CurrencyCode
            region: str
            sector: str
            quantity: Decimal
            total_cost_local: Decimal
            realized_local: Decimal
            latest_px: Decimal
            daily_change: Decimal
            price_source: str
            account_id: str | None

        agg_by_sym: dict[str, _AggPos] = {}
        account_minis: list[AccountMiniSummary] = []

        for acc in accounts:
            aid = str(acc["account_id"])
            acc_base = normalize_currency(acc["base_currency"])
            trades = await self._sqlite.list_portfolio_trades(account_id=aid)
            total_trades_count += len(trades)
            outcome = replay_account_trades(acc, trades, rates)

            acc_cash_target = convert_decimal_currency(
                outcome.available_cash, acc_base, target_base, rates
            )
            total_cash_target += acc_cash_target
            total_realized_target += convert_decimal_currency(
                outcome.total_realized_pnl_base, acc_base, target_base, rates
            )
            total_dividend_target += convert_decimal_currency(
                outcome.total_dividend_income_base, acc_base, target_base, rates
            )

            acc_mv_in_acc_base = _ZERO
            open_count_acc = 0
            for st in outcome.positions.values():
                if st.quantity <= _ZERO:
                    continue
                open_count_acc += 1
                latest_px, daily_chg, px_source, sec_name, sec_ind = (
                    await self._resolve_symbol_quote(st.symbol, st.avg_cost)
                )
                mv_local = latest_px * st.quantity
                acc_mv_in_acc_base += convert_decimal_currency(
                    mv_local, st.currency, acc_base, rates
                )

                existing_agg = agg_by_sym.get(st.symbol)
                cost_local = st.avg_cost * st.quantity
                if existing_agg is None:
                    agg_by_sym[st.symbol] = _AggPos(
                        symbol=st.symbol,
                        name=sec_name,
                        currency=st.currency,
                        region=st.region,
                        sector=sec_ind,
                        quantity=st.quantity,
                        total_cost_local=cost_local,
                        realized_local=st.realized_pnl,
                        latest_px=latest_px,
                        daily_change=daily_chg,
                        price_source=px_source,
                        account_id=aid if scope == "account" else None,
                    )
                else:
                    existing_agg.quantity += st.quantity
                    existing_agg.total_cost_local += cost_local
                    existing_agg.realized_local += st.realized_pnl

            acc_assets = acc_mv_in_acc_base + outcome.available_cash
            acc_pos_ratio = (
                (acc_mv_in_acc_base / acc_assets) * _HUNDRED
                if acc_assets > _ZERO
                else _ZERO
            )
            acc_mv_target = convert_decimal_currency(
                acc_mv_in_acc_base, acc_base, target_base, rates
            )
            account_minis.append(
                AccountMiniSummary(
                    account_id=aid,
                    name=str(acc["name"]),
                    base_currency=acc_base,
                    available_cash=fmt_money(outcome.available_cash),
                    available_cash_base=fmt_money(acc_cash_target),
                    market_value_base=fmt_money(acc_mv_target),
                    total_assets_base=fmt_money(acc_mv_target + acc_cash_target),
                    position_ratio_pct=fmt_money(acc_pos_ratio),
                    positions_count=open_count_acc,
                )
            )

        # Compute totals across all aggregated open positions
        @dataclass
        class _ComputedPos:
            agg: _AggPos
            avg_cost: Decimal
            mv_local: Decimal
            mv_base: Decimal
            unrealized_local: Decimal
            unrealized_base: Decimal
            unrealized_pct: Decimal
            today_pnl_base: Decimal
            prev_mv_base: Decimal

        computed_list: list[_ComputedPos] = []
        total_mv_target = _ZERO
        total_cost_target = _ZERO
        total_unrealized_target = _ZERO
        total_today_pnl_target = _ZERO
        total_prev_mv_target = _ZERO

        for agg in agg_by_sym.values():
            avg_c = agg.total_cost_local / agg.quantity
            mv_local = agg.latest_px * agg.quantity
            mv_base = convert_decimal_currency(mv_local, agg.currency, target_base, rates)
            cost_base = convert_decimal_currency(
                agg.total_cost_local, agg.currency, target_base, rates
            )
            unrealized_local = (agg.latest_px - avg_c) * agg.quantity
            unrealized_base = convert_decimal_currency(
                unrealized_local, agg.currency, target_base, rates
            )
            unrealized_pct = (
                (unrealized_local / agg.total_cost_local) * _HUNDRED
                if agg.total_cost_local > _ZERO
                else _ZERO
            )
            today_local = agg.daily_change * agg.quantity
            today_base = convert_decimal_currency(today_local, agg.currency, target_base, rates)
            prev_local = (agg.latest_px - agg.daily_change) * agg.quantity
            prev_base = convert_decimal_currency(prev_local, agg.currency, target_base, rates)

            total_mv_target += mv_base
            total_cost_target += cost_base
            total_unrealized_target += unrealized_base
            total_today_pnl_target += today_base
            total_prev_mv_target += prev_base
            computed_list.append(
                _ComputedPos(
                    agg=agg,
                    avg_cost=avg_c,
                    mv_local=mv_local,
                    mv_base=mv_base,
                    unrealized_local=unrealized_local,
                    unrealized_base=unrealized_base,
                    unrealized_pct=unrealized_pct,
                    today_pnl_base=today_base,
                    prev_mv_base=prev_base,
                )
            )

        total_assets = total_mv_target + total_cash_target
        position_ratio_pct = (
            (total_mv_target / total_assets) * _HUNDRED if total_assets > _ZERO else _ZERO
        )
        unrealized_total_pct = (
            (total_unrealized_target / total_cost_target) * _HUNDRED
            if total_cost_target > _ZERO
            else _ZERO
        )
        today_denom = total_prev_mv_target + total_cash_target
        today_pct = (
            (total_today_pnl_target / today_denom) * _HUNDRED
            if today_denom > _ZERO
            else _ZERO
        )

        # Load local concentration thresholds & per-symbol soft price alerts (0.7.6)
        risk_cfg = await self.get_risk_config()
        max_single_dec = parse_decimal(
            risk_cfg.max_single_weight_pct, field_name="max_single_weight_pct"
        )
        max_sector_dec = parse_decimal(
            risk_cfg.max_sector_weight_pct, field_name="max_sector_weight_pct"
        )
        scope_account_id = account_id.strip() if account_id and account_id.strip() else None
        raw_alerts = await self._sqlite.list_portfolio_price_alerts(account_id=scope_account_id)
        price_alerts = [PortfolioPriceAlertView(**a) for a in raw_alerts]
        alert_by_sym: dict[str, PortfolioPriceAlertView] = {}
        alerts_by_sym_all: dict[str, list[PortfolioPriceAlertView]] = {}
        for al in price_alerts:
            alerts_by_sym_all.setdefault(al.symbol, []).append(al)
            if al.symbol not in alert_by_sym:
                alert_by_sym[al.symbol] = al

        # Build sorted positions & exposure allocations
        computed_list.sort(key=lambda c: c.mv_base, reverse=True)
        position_views: list[PortfolioPositionView] = []
        market_buckets: dict[str, tuple[Decimal, int]] = {}
        sector_buckets: dict[str, tuple[Decimal, int]] = {}
        currency_buckets: dict[str, Decimal] = {}
        risk_alerts: list[PortfolioRiskAlertItem] = []

        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for cp in computed_list:
            weight_pct = (
                (cp.mv_base / total_assets) * _HUNDRED if total_assets > _ZERO else _ZERO
            )
            sym_alert = alert_by_sym.get(cp.agg.symbol)
            position_views.append(
                PortfolioPositionView(
                    account_id=cp.agg.account_id or (sym_alert.account_id if sym_alert else None),
                    symbol=cp.agg.symbol,
                    name=cp.agg.name,
                    currency=cp.agg.currency,
                    region=cp.agg.region,
                    sector=cp.agg.sector,
                    quantity=fmt_qty(cp.agg.quantity),
                    avg_cost=fmt_price(cp.avg_cost),
                    latest_price=fmt_price(cp.agg.latest_px),
                    daily_change=fmt_money(cp.agg.daily_change),
                    today_estimated_pnl_base=fmt_money(cp.today_pnl_base),
                    market_value=fmt_money(cp.mv_local),
                    market_value_base=fmt_money(cp.mv_base),
                    unrealized_pnl=fmt_money(cp.unrealized_local),
                    unrealized_pnl_base=fmt_money(cp.unrealized_base),
                    unrealized_pnl_pct=fmt_money(cp.unrealized_pct),
                    realized_pnl=fmt_money(cp.agg.realized_local),
                    weight_pct=fmt_money(weight_pct),
                    take_profit_price=sym_alert.take_profit_price if sym_alert else None,
                    stop_loss_price=sym_alert.stop_loss_price if sym_alert else None,
                    price_source=cp.agg.price_source,
                    updated_at=now_iso,
                )
            )
            if total_assets > _ZERO and weight_pct > max_single_dec:
                risk_alerts.append(
                    PortfolioRiskAlertItem(
                        alert_type="single_stock_concentration",
                        severity="warning",
                        symbol=cp.agg.symbol,
                        account_id=cp.agg.account_id,
                        actual_value=fmt_money(weight_pct),
                        threshold_value=fmt_money(max_single_dec),
                        message=(
                            f"{cp.agg.symbol} weight {fmt_money(weight_pct)}% "
                            f"exceeds single-stock threshold {fmt_money(max_single_dec)}%."
                        ),
                    )
                )

            for al in alerts_by_sym_all.get(cp.agg.symbol, []):
                if al.take_profit_price:
                    tp_val = parse_decimal(al.take_profit_price, field_name="take_profit_price")
                    if cp.agg.latest_px >= tp_val:
                        risk_alerts.append(
                            PortfolioRiskAlertItem(
                                alert_type="take_profit_reached",
                                severity="opportunity",
                                symbol=cp.agg.symbol,
                                account_id=al.account_id,
                                actual_value=fmt_price(cp.agg.latest_px),
                                threshold_value=al.take_profit_price,
                                message=(
                                    f"{cp.agg.symbol} latest price {fmt_price(cp.agg.latest_px)} "
                                    f"reached take-profit reference {al.take_profit_price}."
                                ),
                            )
                        )
                if al.stop_loss_price:
                    sl_val = parse_decimal(al.stop_loss_price, field_name="stop_loss_price")
                    if cp.agg.latest_px <= sl_val:
                        risk_alerts.append(
                            PortfolioRiskAlertItem(
                                alert_type="stop_loss_reached",
                                severity="warning",
                                symbol=cp.agg.symbol,
                                account_id=al.account_id,
                                actual_value=fmt_price(cp.agg.latest_px),
                                threshold_value=al.stop_loss_price,
                                message=(
                                    f"{cp.agg.symbol} latest price {fmt_price(cp.agg.latest_px)} "
                                    f"reached stop-loss reference {al.stop_loss_price}."
                                ),
                            )
                        )

            reg = cp.agg.region
            m_val, m_cnt = market_buckets.get(reg, (_ZERO, 0))
            market_buckets[reg] = (m_val + cp.mv_base, m_cnt + 1)

            sec = cp.agg.sector
            s_val, s_cnt = sector_buckets.get(sec, (_ZERO, 0))
            sector_buckets[sec] = (s_val + cp.mv_base, s_cnt + 1)

            currency_buckets[cp.agg.currency] = (
                currency_buckets.get(cp.agg.currency, _ZERO) + cp.mv_base
            )

        if total_assets > _ZERO:
            for sec_key, (sec_val, _cnt) in sorted(
                sector_buckets.items(), key=lambda kv: kv[1][0], reverse=True
            ):
                sec_weight_assets = (sec_val / total_assets) * _HUNDRED
                if sec_weight_assets > max_sector_dec:
                    risk_alerts.append(
                        PortfolioRiskAlertItem(
                            alert_type="sector_concentration",
                            severity="warning",
                            sector=sec_key,
                            actual_value=fmt_money(sec_weight_assets),
                            threshold_value=fmt_money(max_sector_dec),
                            message=(
                                f"Sector '{sec_key}' exposure {fmt_money(sec_weight_assets)}% "
                                f"exceeds threshold {fmt_money(max_sector_dec)}%."
                            ),
                        )
                    )

        # Include cash in currency exposure by each account's base currency
        for am in account_minis:
            cash_b = parse_decimal(am.available_cash_base, field_name="cash", allow_negative=True)
            if cash_b != _ZERO:
                currency_buckets[am.base_currency] = (
                    currency_buckets.get(am.base_currency, _ZERO) + cash_b
                )

        max_pos: MaxSinglePositionInfo | None = None
        if position_views:
            top = position_views[0]
            max_pos = MaxSinglePositionInfo(
                symbol=top.symbol,
                market_value_base=top.market_value_base,
                weight_pct=top.weight_pct,
            )

        def _make_alloc(
            buckets: dict[str, tuple[Decimal, int]], denom: Decimal
        ) -> list[AllocationSlice]:
            out: list[AllocationSlice] = []
            for k, (val, cnt) in sorted(buckets.items(), key=lambda kv: kv[1][0], reverse=True):
                w = (val / denom) * _HUNDRED if denom > _ZERO else _ZERO
                out.append(
                    AllocationSlice(
                        key=k,
                        value_base=fmt_money(val),
                        weight_pct=fmt_money(w),
                        count=cnt,
                    )
                )
            return out

        cur_alloc: list[AllocationSlice] = []
        for k, val in sorted(currency_buckets.items(), key=lambda kv: kv[1], reverse=True):
            w = (val / total_assets) * _HUNDRED if total_assets > _ZERO else _ZERO
            cur_alloc.append(
                AllocationSlice(
                    key=k,
                    value_base=fmt_money(val),
                    weight_pct=fmt_money(w),
                    count=0,
                )
            )

        return PortfolioSummaryResponse(
            scope=scope,
            account_id=account_id.strip() if account_id and account_id.strip() else None,
            base_currency=target_base,
            accounts_count=len(accounts),
            positions_count=len(position_views),
            trades_count=total_trades_count,
            total_assets=fmt_money(total_assets),
            total_market_value=fmt_money(total_mv_target),
            available_cash=fmt_money(total_cash_target),
            position_ratio_pct=fmt_money(position_ratio_pct),
            today_estimated_pnl=fmt_money(total_today_pnl_target),
            today_estimated_pnl_pct=fmt_money(today_pct),
            total_unrealized_pnl=fmt_money(total_unrealized_target),
            total_unrealized_pnl_pct=fmt_money(unrealized_total_pct),
            total_realized_pnl=fmt_money(total_realized_target),
            total_dividend_income=fmt_money(total_dividend_target),
            max_single_position=max_pos,
            positions=position_views,
            market_allocation=_make_alloc(market_buckets, total_mv_target),
            currency_allocation=cur_alloc,
            sector_allocation=_make_alloc(sector_buckets, total_mv_target),
            accounts=account_minis,
            risk_config=risk_cfg,
            price_alerts=price_alerts,
            risk_alerts=risk_alerts,
            fx_as_of=fx_as_of,
            fx_source=fx_source,
            fx_rates_per_usd={k: fmt_price(Decimal(str(v))) for k, v in sorted(rates.items())},
        )

    # ── Local Private Ledger Export (CSV with BOM / JSON) ───────────────── #

    async def export_ledger(
        self,
        *,
        account_id: str | None = None,
        fmt: Literal["csv", "json"] = "json",
    ) -> str:
        """Export local private ledger backup cleanly as JSON or UTF-8-BOM CSV."""
        if account_id and account_id.strip():
            acc = await self._sqlite.get_portfolio_account(account_id.strip())
            if acc is None:
                raise InvalidRequestError(f"Portfolio account '{account_id}' not found.")
            accounts = [acc]
            trades = await self._sqlite.list_portfolio_trades(account_id=acc["account_id"])
            summary = await self.get_summary(account_id=acc["account_id"])
        else:
            accounts = await self._sqlite.list_portfolio_accounts()
            trades = await self._sqlite.list_portfolio_trades()
            summary = await self.get_summary()

        if fmt == "csv":
            buf = io.StringIO()
            buf.write("\ufeff")
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "record_type",
                    "account_id",
                    "trade_id_or_name",
                    "trade_date",
                    "trade_type",
                    "symbol",
                    "currency",
                    "price_or_latest",
                    "quantity",
                    "fee_or_avg_cost",
                    "fx_override_or_mv_base",
                    "pnl_or_cash",
                    "notes",
                ]
            )
            for acc in accounts:
                writer.writerow(
                    [
                        "ACCOUNT",
                        acc["account_id"],
                        acc["name"],
                        acc["created_at"][:10],
                        "ACCOUNT",
                        "",
                        acc["base_currency"],
                        acc["initial_cash"],
                        "",
                        "",
                        "",
                        acc["available_cash"],
                        acc.get("notes") or "",
                    ]
                )
            for p in summary.positions:
                writer.writerow(
                    [
                        "POSITION",
                        p.account_id or "CONSOLIDATED",
                        p.name,
                        p.updated_at[:10],
                        "HOLDING",
                        p.symbol,
                        p.currency,
                        p.latest_price,
                        p.quantity,
                        p.avg_cost,
                        p.market_value_base,
                        p.unrealized_pnl_base,
                        p.sector,
                    ]
                )
            for tr in trades:
                writer.writerow(
                    [
                        "TRADE",
                        tr["account_id"],
                        tr["trade_id"],
                        tr["trade_date"],
                        tr["trade_type"],
                        tr["symbol"],
                        tr["currency"],
                        tr["price"],
                        tr["quantity"],
                        tr["fee"],
                        tr.get("fx_rate_override") or "",
                        "",
                        tr.get("notes") or "",
                    ]
                )
            return buf.getvalue()

        return json.dumps(
            {
                "exported_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "privacy_notice": "Local private ledger backup only; never transmitted externally.",
                "accounts": accounts,
                "trades": trades,
                "summary": summary.model_dump(),
            },
            ensure_ascii=False,
            indent=2,
        )

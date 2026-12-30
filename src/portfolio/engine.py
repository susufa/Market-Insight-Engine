"""
src/portfolio/engine.py
~~~~~~~~~~~~~~~~~~~~~~~
High-precision `decimal.Decimal` portfolio ledger engine Facade coordinating
SQLite persistence, transactional trade mutations (with single-pass replay reuse),
batched valuation (`portfolio.valuation`), and safe backup exports.

Re-exports pure replay symbols from `portfolio.replay` for backwards compatibility.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import threading
import uuid
import weakref
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

from core.exceptions import InvalidRequestError
from core.fx_service import STATIC_FALLBACK_RATES_PER_USD, FxRateService, get_fx_service
from core.security import escape_csv_cell, validate_symbol
from portfolio.entities import (
    CostMethod,
    CurrencyCode,
    PortfolioAccountCreateRequest,
    PortfolioAccountUpdateRequest,
    PortfolioAccountView,
    PortfolioPriceAlertUpsertRequest,
    PortfolioPriceAlertView,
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
from portfolio.replay import (
    _HUNDRED,
    _ZERO,
    _default_symbol_currency,
    _FifoLot,
    _PositionReplayState,
    _ReplayOutcome,
    _validate_iso_trade_date,
    convert_decimal_currency,
    normalize_cost_method,
    replay_account_trades,
)
from portfolio.valuation import batch_resolve_position_quotes, build_portfolio_summary
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import SQLiteMetadataManager

logger = logging.getLogger(__name__)

_ACCOUNT_LOCKS_GUARD = threading.Lock()
_ACCOUNT_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()


def _get_shared_account_lock(db_path_key: str, account_id: str) -> asyncio.Lock:
    """Return process-wide per-(loop, db, account) asyncio.Lock shared across requests."""
    loop = asyncio.get_running_loop()
    key = (db_path_key, account_id)
    with _ACCOUNT_LOCKS_GUARD:
        per_loop = _ACCOUNT_LOCKS.get(loop)
        if per_loop is None:
            per_loop = {}
            _ACCOUNT_LOCKS[loop] = per_loop
        lock = per_loop.get(key)
        if lock is None:
            lock = asyncio.Lock()
            per_loop[key] = lock
        return lock


class PortfolioLedgerEngine:
    """
    Coordinates SQLite V9 private ledger persistence, `Decimal` recompute,
    batched local OHLCV valuation, `FxRateService` conversions, and safe backup exports.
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
        except Exception as exc:
            logger.warning("FX rate lookup failed; using static fallback: %s", exc)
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
        sym_u = symbol.upper().strip()
        resolved = await batch_resolve_position_quotes(
            self._storage, self._sqlite, [sym_u], {sym_u: avg_cost}
        )
        return resolved.get(sym_u, (avg_cost, _ZERO, "cost_fallback", symbol, "Other"))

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
                "cost_method": normalize_cost_method(req.cost_method),
                "notes": req.notes.strip(),
            }
        )
        return PortfolioAccountView(**row)

    async def update_account(
        self,
        account_id: str,
        req: PortfolioAccountUpdateRequest,
    ) -> PortfolioAccountView | None:
        db_key = str(self._sqlite.db_path)
        async with (
            _get_shared_account_lock(db_key, account_id),
            self._sqlite.batch_transaction(immediate=True),
        ):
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
            if req.cost_method is not None:
                updates["cost_method"] = normalize_cost_method(req.cost_method)
            if req.notes is not None:
                updates["notes"] = req.notes.strip()

            updated = await self._sqlite.update_portfolio_account(account_id, updates)
            if updated is None:
                return None
            await self.recompute_account(account_id)
            refreshed = await self._sqlite.get_portfolio_account(account_id)
            return PortfolioAccountView(**(refreshed or updated))

    async def update_cost_method(
        self,
        account_id: str,
        cost_method: CostMethod,
    ) -> PortfolioAccountView | None:
        """Atomically switch account cost basis (`weighted_avg` | `fifo`) & recompute."""
        norm_method = normalize_cost_method(cost_method)
        db_key = str(self._sqlite.db_path)
        async with (
            _get_shared_account_lock(db_key, account_id),
            self._sqlite.batch_transaction(immediate=True),
        ):
            updated = await self._sqlite.update_portfolio_account(
                account_id, {"cost_method": norm_method}
            )
            if updated is None:
                return None
            await self.recompute_account(account_id)
            refreshed = await self._sqlite.get_portfolio_account(account_id)
            return PortfolioAccountView(**(refreshed or updated))

    async def delete_account(self, account_id: str) -> bool:
        db_key = str(self._sqlite.db_path)
        async with (
            _get_shared_account_lock(db_key, account_id),
            self._sqlite.batch_transaction(immediate=True),
        ):
            return await self._sqlite.delete_portfolio_account(account_id)

    # ── Trade CRUD + Deterministic Single-Pass Recompute ────────────────── #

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

    async def _execute_trade_mutation(
        self,
        account_id: str,
        mutator: Callable[
            [dict[str, Any], list[dict[str, Any]], Mapping[str, float]],
            Awaitable[tuple[Any, _ReplayOutcome | None]],
        ],
    ) -> Any:
        """Template method guarding trade mutations with account lock + BEGIN IMMEDIATE."""
        rates, _, _ = await self._resolve_rates()
        db_key = str(self._sqlite.db_path)
        async with (
            _get_shared_account_lock(db_key, account_id),
            self._sqlite.batch_transaction(immediate=True),
        ):
            account = await self._sqlite.get_portfolio_account(account_id)
            if account is None:
                return None
            existing_trades = await self._sqlite.list_portfolio_trades(account_id=account_id)
            result, precomputed = await mutator(account, existing_trades, rates)
            if precomputed is not None:
                await self.recompute_account(
                    account_id,
                    rates_override=rates,
                    precomputed_outcome=precomputed,
                )
            return result

    async def create_trade(self, req: PortfolioTradeCreateRequest) -> PortfolioTradeView:
        async def _mutate(
            account: dict[str, Any],
            existing_trades: list[dict[str, Any]],
            rates: Mapping[str, float],
        ) -> tuple[PortfolioTradeView, _ReplayOutcome]:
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
            outcome = replay_account_trades(account, [*existing_trades, candidate], rates)
            inserted = await self._sqlite.insert_portfolio_trade(candidate)
            return PortfolioTradeView(**inserted), outcome

        res = await self._execute_trade_mutation(req.account_id, _mutate)
        if res is None:
            raise InvalidRequestError(f"Portfolio account '{req.account_id}' not found.")
        return cast(PortfolioTradeView, res)

    async def update_trade(
        self,
        trade_id: str,
        req: PortfolioTradeUpdateRequest,
    ) -> PortfolioTradeView | None:
        probe = await self._sqlite.get_portfolio_trade(trade_id)
        if probe is None:
            return None

        async def _mutate(
            account: dict[str, Any],
            all_trades: list[dict[str, Any]],
            rates: Mapping[str, float],
        ) -> tuple[PortfolioTradeView | None, _ReplayOutcome | None]:
            existing = next((t for t in all_trades if t["trade_id"] == trade_id), None)
            if existing is None:
                return None, None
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
            simulated = [merged if t["trade_id"] == trade_id else t for t in all_trades]
            outcome = replay_account_trades(account, simulated, rates)
            updated = await self._sqlite.update_portfolio_trade(trade_id, merged)
            if updated is None:
                return None, None
            return PortfolioTradeView(**updated), outcome

        return cast(
            PortfolioTradeView | None,
            await self._execute_trade_mutation(probe["account_id"], _mutate),
        )

    async def delete_trade(self, trade_id: str) -> bool:
        probe = await self._sqlite.get_portfolio_trade(trade_id)
        if probe is None:
            return False

        async def _mutate(
            account: dict[str, Any],
            all_trades: list[dict[str, Any]],
            rates: Mapping[str, float],
        ) -> tuple[bool, _ReplayOutcome | None]:
            if not any(t["trade_id"] == trade_id for t in all_trades):
                return False, None
            simulated = [t for t in all_trades if t["trade_id"] != trade_id]
            outcome = replay_account_trades(account, simulated, rates)
            deleted = await self._sqlite.delete_portfolio_trade(trade_id)
            return deleted, (outcome if deleted else None)

        return bool(await self._execute_trade_mutation(probe["account_id"], _mutate))

    # ── Recompute & Snapshot Persistence ────────────────────────────────── #

    async def recompute_account(
        self,
        account_id: str,
        *,
        rates_override: Mapping[str, float | Decimal] | None = None,
        precomputed_outcome: _ReplayOutcome | None = None,
    ) -> _ReplayOutcome:
        account = await self._sqlite.get_portfolio_account(account_id)
        if account is None:
            raise InvalidRequestError(f"Portfolio account '{account_id}' not found.")
        if rates_override is not None:
            rates = rates_override
        else:
            rates, _, _ = await self._resolve_rates()

        if precomputed_outcome is not None:
            outcome = precomputed_outcome
        else:
            trades = await self._sqlite.list_portfolio_trades(account_id=account_id)
            outcome = replay_account_trades(account, trades, rates)

        base_cur = normalize_currency(account["base_currency"])
        active_states = [st for st in outcome.positions.values() if st.quantity > _ZERO]
        quotes = await batch_resolve_position_quotes(
            self._storage,
            self._sqlite,
            [st.symbol for st in active_states],
            {st.symbol.upper(): st.avg_cost for st in active_states},
        )

        raw_rows: list[dict[str, Any]] = []
        total_mv_base = _ZERO
        for state in active_states:
            latest_px, _daily_chg, px_source, _name, _ind = quotes.get(
                state.symbol.upper(),
                (state.avg_cost, _ZERO, "cost_fallback", state.symbol, "Other"),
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
            w_pct = (mv_b / total_assets_base) * _HUNDRED if total_assets_base > _ZERO else _ZERO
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
            raise InvalidRequestError("max_single_weight_pct must be between 5 and 100.")
        if sector_pct < min_pct or sector_pct > max_pct:
            raise InvalidRequestError("max_sector_weight_pct must be between 5 and 100.")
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
        if await self._sqlite.get_portfolio_account(acc_id) is None:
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
            await self._sqlite.delete_portfolio_price_alert(account_id=acc_id, symbol=clean_sym)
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
        return await self._sqlite.delete_portfolio_price_alert(
            account_id=account_id.strip(),
            symbol=validate_symbol(symbol.strip().upper()),
        )

    # ── Portfolio Valuation Summary (Batched, Zero N+1) ─────────────────── #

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

        outcomes_by_account: list[tuple[dict[str, Any], _ReplayOutcome]] = []
        total_trades_count = 0
        active_avg_costs: dict[str, Decimal] = {}

        for acc in accounts:
            aid = str(acc["account_id"])
            trades = await self._sqlite.list_portfolio_trades(account_id=aid)
            total_trades_count += len(trades)
            outcome = replay_account_trades(acc, trades, rates)
            outcomes_by_account.append((acc, outcome))
            for st in outcome.positions.values():
                if st.quantity > _ZERO:
                    active_avg_costs.setdefault(st.symbol.upper(), st.avg_cost)

        quotes_by_sym = await batch_resolve_position_quotes(
            self._storage,
            self._sqlite,
            list(active_avg_costs.keys()),
            active_avg_costs,
        )
        risk_cfg = await self.get_risk_config()
        scope_account_id = account_id.strip() if account_id and account_id.strip() else None
        raw_alerts = await self._sqlite.list_portfolio_price_alerts(account_id=scope_account_id)
        price_alerts = [PortfolioPriceAlertView(**a) for a in raw_alerts]

        return build_portfolio_summary(
            scope=scope,
            account_id=account_id,
            target_base=target_base,
            accounts=accounts,
            outcomes_by_account=outcomes_by_account,
            total_trades_count=total_trades_count,
            quotes_by_sym=quotes_by_sym,
            rates=rates,
            fx_as_of=fx_as_of,
            fx_source=fx_source,
            risk_cfg=risk_cfg,
            price_alerts=price_alerts,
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
                    "record_type", "account_id", "trade_id_or_name", "trade_date",
                    "trade_type", "symbol", "currency", "price_or_latest",
                    "quantity", "fee_or_avg_cost", "fx_override_or_mv_base",
                    "pnl_or_cash", "notes",
                ]
            )
            for acc in accounts:
                writer.writerow(
                    [
                        escape_csv_cell(v)
                        for v in (
                            "ACCOUNT", acc["account_id"], acc["name"], acc["created_at"][:10],
                            "ACCOUNT", "", acc["base_currency"], acc["initial_cash"],
                            "", "", "", acc["available_cash"], acc.get("notes") or "",
                        )
                    ]
                )
            for p in summary.positions:
                writer.writerow(
                    [
                        escape_csv_cell(v)
                        for v in (
                            "POSITION", p.account_id or "CONSOLIDATED", p.name,
                            p.updated_at[:10], "HOLDING", p.symbol, p.currency,
                            p.latest_price, p.quantity, p.avg_cost, p.market_value_base,
                            p.unrealized_pnl_base, p.sector,
                        )
                    ]
                )
            for tr in trades:
                writer.writerow(
                    [
                        escape_csv_cell(v)
                        for v in (
                            "TRADE", tr["account_id"], tr["trade_id"], tr["trade_date"],
                            tr["trade_type"], tr["symbol"], tr["currency"], tr["price"],
                            tr["quantity"], tr["fee"], tr.get("fx_rate_override") or "",
                            "", tr.get("notes") or "",
                        )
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


__all__ = [
    "_HUNDRED",
    "_ZERO",
    "PortfolioLedgerEngine",
    "_FifoLot",
    "_PositionReplayState",
    "_ReplayOutcome",
    "_default_symbol_currency",
    "_get_shared_account_lock",
    "_validate_iso_trade_date",
    "convert_decimal_currency",
    "normalize_cost_method",
    "replay_account_trades",
]

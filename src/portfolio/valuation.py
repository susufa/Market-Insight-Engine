"""
src/portfolio/valuation.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Batched market quote resolution (`get_securities_batch` + `aread_tail_batch`),
`Decimal` portfolio summary construction, exposure allocation buckets,
and concentration / soft price-alert checks.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from core.entities import Timeframe, infer_security_industry
from portfolio.entities import (
    AccountMiniSummary,
    AllocationSlice,
    CurrencyCode,
    MaxSinglePositionInfo,
    PortfolioPositionView,
    PortfolioPriceAlertView,
    PortfolioRiskAlertItem,
    PortfolioRiskConfigView,
    PortfolioSummaryResponse,
    fmt_money,
    fmt_price,
    fmt_qty,
    normalize_currency,
    parse_decimal,
)
from portfolio.replay import (
    _HUNDRED,
    _ZERO,
    _ReplayOutcome,
    convert_decimal_currency,
    normalize_cost_method,
)
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import SQLiteMetadataManager

logger = logging.getLogger(__name__)


async def batch_resolve_position_quotes(
    storage: CompositeStorageEngine,
    sqlite: SQLiteMetadataManager,
    symbols: Sequence[str],
    avg_costs: Mapping[str, Decimal],
) -> dict[str, tuple[Decimal, Decimal, str, str, str]]:
    """
    Batch-resolve `(latest_price, daily_change, price_source, sec_name, sec_industry)`
    for unique active holding symbols using ONE `get_securities_batch` query and
    ONE `aread_tail_batch(n=2)` read. Falls back smoothly to `avg_cost` if missing.
    """
    unique_syms = list(dict.fromkeys(str(s).upper().strip() for s in symbols if str(s).strip()))
    if not unique_syms:
        return {}

    sec_map: dict[str, Any] = {}
    batch_sec_fn = getattr(sqlite, "get_securities_batch", None)
    if callable(batch_sec_fn):
        try:
            sec_map = dict(await batch_sec_fn(unique_syms))
        except Exception as exc:
            logger.warning("Portfolio batch security lookup failed: %s", exc, exc_info=True)
    else:
        for sym in unique_syms:
            try:
                sec = await sqlite.get_security(sym)
                if sec is not None:
                    sec_map[sym] = sec
            except Exception as exc:
                logger.warning("Portfolio security lookup failed for %s: %s", sym, exc)

    end_dt = datetime.now(UTC) + timedelta(days=1)
    tails_map: dict[str, Any] = {}
    if hasattr(storage, "aread_tail_batch"):
        try:
            tails_map = await storage.aread_tail_batch(
                unique_syms,
                Timeframe.D1,
                2,
                columns=("symbol", "ts", "open", "close"),
                end=end_dt,
            )
        except Exception as exc:
            logger.warning("Portfolio batch tail bar lookup failed: %s", exc, exc_info=True)
    else:
        start_dt = end_dt - timedelta(days=45)
        for sym in unique_syms:
            try:
                tails_map[sym] = await storage.read_bars(sym, Timeframe.D1, start_dt, end_dt)
            except Exception as exc:
                logger.warning("Portfolio bar lookup failed for %s: %s", sym, exc)

    out: dict[str, tuple[Decimal, Decimal, str, str, str]] = {}
    for sym in unique_syms:
        avg_cost = avg_costs.get(sym, _ZERO)
        sec = sec_map.get(sym)
        sec_name = (sec.name if sec and sec.name else sym)
        sec_ind = (
            (sec.industry if sec and sec.industry else None)
            or infer_security_industry(sym)
            or "Other"
        )
        df = tails_map.get(sym)
        if df is not None and getattr(df, "height", 0) > 0:
            try:
                rows = sorted(df.tail(2).to_dicts(), key=lambda r: str(r.get("ts") or ""))
                latest_close = Decimal(str(rows[-1].get("close") or avg_cost))
                if len(rows) >= 2:
                    prev_close = Decimal(str(rows[-2].get("close") or latest_close))
                else:
                    prev_close = Decimal(str(rows[-1].get("open") or latest_close))
                out[sym] = (latest_close, latest_close - prev_close, "market", sec_name, sec_ind)
                continue
            except Exception as exc:
                logger.warning(
                    "Portfolio quote parse failed for %s; falling back to cost: %s",
                    sym,
                    exc,
                    exc_info=True,
                )
        out[sym] = (avg_cost, _ZERO, "cost_fallback", sec_name, sec_ind)
    return out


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


def build_portfolio_summary(
    *,
    scope: Literal["account", "consolidated"],
    account_id: str | None,
    target_base: CurrencyCode,
    accounts: list[dict[str, Any]],
    outcomes_by_account: list[tuple[dict[str, Any], _ReplayOutcome]],
    total_trades_count: int,
    quotes_by_sym: Mapping[str, tuple[Decimal, Decimal, str, str, str]],
    rates: Mapping[str, float],
    fx_as_of: str,
    fx_source: str,
    risk_cfg: PortfolioRiskConfigView,
    price_alerts: list[PortfolioPriceAlertView],
) -> PortfolioSummaryResponse:
    """Assemble full `Decimal`-accurate `PortfolioSummaryResponse` from batched inputs."""
    total_cash_target = _ZERO
    total_realized_target = _ZERO
    total_dividend_target = _ZERO
    agg_by_sym: dict[str, _AggPos] = {}
    account_minis: list[AccountMiniSummary] = []

    for acc, outcome in outcomes_by_account:
        aid = str(acc["account_id"])
        acc_base = normalize_currency(acc["base_currency"])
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
            sym_u = st.symbol.upper()
            latest_px, daily_chg, px_source, sec_name, sec_ind = quotes_by_sym.get(
                sym_u,
                (st.avg_cost, _ZERO, "cost_fallback", st.symbol, "Other"),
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
            (acc_mv_in_acc_base / acc_assets) * _HUNDRED if acc_assets > _ZERO else _ZERO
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
                cost_method=normalize_cost_method(acc.get("cost_method")),
            )
        )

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
        today_base = convert_decimal_currency(
            agg.daily_change * agg.quantity, agg.currency, target_base, rates
        )
        prev_base = convert_decimal_currency(
            (agg.latest_px - agg.daily_change) * agg.quantity,
            agg.currency,
            target_base,
            rates,
        )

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
        (total_today_pnl_target / today_denom) * _HUNDRED if today_denom > _ZERO else _ZERO
    )

    max_single_dec = parse_decimal(
        risk_cfg.max_single_weight_pct, field_name="max_single_weight_pct"
    )
    max_sector_dec = parse_decimal(
        risk_cfg.max_sector_weight_pct, field_name="max_sector_weight_pct"
    )
    alert_by_sym: dict[str, PortfolioPriceAlertView] = {}
    alerts_by_sym_all: dict[str, list[PortfolioPriceAlertView]] = {}
    for al in price_alerts:
        alerts_by_sym_all.setdefault(al.symbol, []).append(al)
        if al.symbol not in alert_by_sym:
            alert_by_sym[al.symbol] = al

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

        m_val, m_cnt = market_buckets.get(cp.agg.region, (_ZERO, 0))
        market_buckets[cp.agg.region] = (m_val + cp.mv_base, m_cnt + 1)

        s_val, s_cnt = sector_buckets.get(cp.agg.sector, (_ZERO, 0))
        sector_buckets[cp.agg.sector] = (s_val + cp.mv_base, s_cnt + 1)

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
        cost_method=(
            normalize_cost_method(accounts[0].get("cost_method"))
            if scope == "account" and accounts
            else "weighted_avg"
        ),
    )

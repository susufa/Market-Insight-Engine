"""Vectorized backtest execution loop extracted from `analysis.backtest`."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import numpy as np

from analysis.backtest_schemas import (
    BacktestEquityPoint,
    BacktestMetricsSummary,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTradeRecord,
)
from analysis.backtest_signals import (
    _a_share_limit_ratio,
    _compute_signal_series,
    _is_rebalance_day,
    _lot_size,
)
from core.exceptions import InvalidRequestError
from core.market_profile import infer_listing_region
from core.version import APP_VERSION


def _compute_buy_and_hold_return_pct(
    *,
    symbols: list[str],
    aligned_dates: list[str],
    exec_prices_by_sym: dict[str, np.ndarray],
    closes_by_sym: dict[str, np.ndarray],
    tradable_by_sym: dict[str, np.ndarray],
    weights_by_sym: dict[str, float],
    initial_capital: float,
    comm_rate: float,
    slip_rate: float,
    enforce_lot_size: bool,
) -> float | None:
    """Compute buy-and-hold total return using same tradable start, capital & fee model."""
    if not symbols or not aligned_dates or initial_capital <= 0:
        return None
    cash = float(initial_capital)
    holdings = np.zeros(len(symbols), dtype=np.float64)
    bought = np.zeros(len(symbols), dtype=bool)
    for t in range(len(aligned_dates)):
        for s_idx, sym in enumerate(symbols):
            if bought[s_idx]:
                continue
            px = float(exec_prices_by_sym[sym][t])
            if not tradable_by_sym[sym][t] or not math.isfinite(px) or px <= 0.0:
                continue
            fill_px = px * (1.0 + slip_rate)
            alloc_cash = min(cash, float(initial_capital) * weights_by_sym[sym])
            max_qty = alloc_cash / (fill_px * (1.0 + comm_rate))
            lot = _lot_size(sym) if enforce_lot_size else 1
            eff_qty = float(int(max_qty // lot) * lot) if lot > 1 else max_qty
            if eff_qty > 1e-6:
                cost = eff_qty * fill_px
                fee = cost * comm_rate
                cash -= cost + fee
                holdings[s_idx] = eff_qty
                bought[s_idx] = True
    if not np.any(bought):
        return None
    end_mv = 0.0
    for s_idx, sym in enumerate(symbols):
        c_end = float(closes_by_sym[sym][-1])
        if math.isfinite(c_end) and c_end > 0.0:
            end_mv += holdings[s_idx] * c_end
    return round(((cash + end_mv) / float(initial_capital) - 1.0) * 100.0, 4)


def _execute_vectorized_backtest_sync(
    *,
    request: BacktestRunRequest,
    aligned_dates: list[str],
    closes_by_sym: dict[str, np.ndarray],
    opens_by_sym: dict[str, np.ndarray],
    tradable_by_sym: dict[str, np.ndarray],
    weights_by_sym: dict[str, float],
    ai_scores_by_sym: dict[str, np.ndarray],
    benchmark_closes: np.ndarray | None,
    write_epoch: int,
    data_snapshot_sha256: str,
    run_id: str,
    currency: str,
    model_provenance: list[dict[str, Any]],
) -> BacktestRunResponse:
    """
    Pure NumPy + simulation loop offloaded to `compute_executor`.
    Causal rule: target position for bar `t` uses signal evaluated on bar `t-1`.
    """
    symbols = list(weights_by_sym.keys())
    n_days = len(aligned_dates)
    if n_days < 3:
        raise InvalidRequestError(
            "Backtest requires at least 3 aligned trading days in the selected window."
        )

    eff_target_mode = request.target_mode
    exec_prices_by_sym = opens_by_sym if eff_target_mode == "open_to_open" else closes_by_sym
    st_set = {s.strip().upper() for s in request.is_st_symbols if s.strip()}

    # 1. Compute causal signals shifted +1 bar (zero lookahead)
    target_alloc_matrix = np.zeros((len(symbols), n_days), dtype=np.float64)
    for s_idx, sym in enumerate(symbols):
        raw_sig = _compute_signal_series(
            close=closes_by_sym[sym],
            template=request.template,
            params=request.params,
            ai_scores=ai_scores_by_sym.get(sym),
        )
        causal_sig = np.zeros(n_days, dtype=np.float64)
        causal_sig[1:] = raw_sig[:-1]
        target_alloc_matrix[s_idx, :] = causal_sig * weights_by_sym[sym]

    # Precompute daily percentage returns for A-share limit checks (respecting ST & ChiNext history)
    limit_up_blocked = np.zeros((len(symbols), n_days), dtype=bool)
    limit_down_blocked = np.zeros((len(symbols), n_days), dtype=bool)
    if request.a_share_constraints:
        for s_idx, sym in enumerate(symbols):
            closes = closes_by_sym[sym]
            is_st = sym in st_set
            for t in range(1, n_days):
                lim = _a_share_limit_ratio(sym, trade_date=aligned_dates[t], is_st=is_st)
                if lim is None:
                    continue
                prev = float(closes[t - 1])
                cur = float(closes[t])
                if not (math.isfinite(prev) and math.isfinite(cur) and prev > 0.0 and cur > 0.0):
                    continue
                ret = (cur - prev) / prev
                if ret >= (lim - 0.002):
                    limit_up_blocked[s_idx, t] = True
                elif ret <= (-lim + 0.002):
                    limit_down_blocked[s_idx, t] = True

    cash = float(request.initial_capital)
    holdings = np.zeros(len(symbols), dtype=np.float64)
    avg_entry_cost = np.zeros(len(symbols), dtype=np.float64)
    comm_rate = float(request.commission_bps) / 10000.0
    stamp_rate = float(request.stamp_duty_bps) / 10000.0
    slip_rate = float(request.slippage_bps) / 10000.0

    trades_out: list[BacktestTradeRecord] = []
    equity_curve: list[BacktestEquityPoint] = []
    total_fees = 0.0
    total_traded_notional = 0.0
    blocked_count = 0
    closed_trade_pnls: list[float] = []

    bench_base: float | None = None
    if benchmark_closes is not None and benchmark_closes.size == n_days:
        valid_b = benchmark_closes[np.isfinite(benchmark_closes) & (benchmark_closes > 0.0)]
        if (
            valid_b.size > 0
            and math.isfinite(float(benchmark_closes[0]))
            and benchmark_closes[0] > 0.0
        ):
            bench_base = float(benchmark_closes[0])

    peak_nav = 1.0
    peak_date = aligned_dates[0]
    max_dd = 0.0
    max_dd_peak = aligned_dates[0]
    max_dd_trough = aligned_dates[0]

    for t in range(n_days):
        day = aligned_dates[t]
        # Track T+1 sellable shares: shares acquired today cannot be sold today on CN A-shares
        acquired_today = np.zeros(len(symbols), dtype=np.float64)
        sellable_start = holdings.copy()

        pre_mv = 0.0
        for s in range(len(symbols)):
            px_val = float(exec_prices_by_sym[symbols[s]][t])
            if not math.isfinite(px_val) or px_val <= 0.0:
                px_val = float(closes_by_sym[symbols[s]][t])
            if math.isfinite(px_val) and px_val > 0.0:
                pre_mv += holdings[s] * px_val
        pre_equity = max(0.0, cash + pre_mv)

        if _is_rebalance_day(t, aligned_dates, request.rebalance_freq):
            # Execute sells before buys to free cash cleanly
            sells_plan: list[tuple[int, float]] = []
            buys_plan: list[tuple[int, float]] = []
            for s_idx, sym in enumerate(symbols):
                px = float(exec_prices_by_sym[sym][t])
                if not math.isfinite(px) or px <= 0.0:
                    if target_alloc_matrix[s_idx, t] > 0.0 or holdings[s_idx] > 0.0:
                        blocked_count += 1
                        trades_out.append(
                            BacktestTradeRecord(
                                trade_date=day,
                                symbol=sym,
                                side="DEFER",
                                quantity=0.0,
                                price=0.0,
                                gross_amount=0.0,
                                fee=0.0,
                                slippage_cost=0.0,
                                status="REJECTED_NO_PRICE",
                                reason="No valid market price available on rebalance date",
                            )
                        )
                    continue
                target_val = pre_equity * target_alloc_matrix[s_idx, t]
                cur_val = holdings[s_idx] * px
                delta_qty: float = float((target_val - cur_val) / px)
                lot = _lot_size(sym) if request.enforce_lot_size else 1
                if lot > 1:
                    delta_qty = float(
                        int(delta_qty // lot) * lot
                        if delta_qty >= 0
                        else -int(abs(delta_qty) // lot) * lot
                    )
                if delta_qty < -1e-6 and holdings[s_idx] > 0.0:
                    sell_qty = float(min(holdings[s_idx], abs(delta_qty)))
                    sells_plan.append((s_idx, sell_qty))
                elif delta_qty > 1e-6:
                    buys_plan.append((s_idx, delta_qty))

            for s_idx, sell_qty in sells_plan:
                sym = symbols[s_idx]
                px = float(exec_prices_by_sym[sym][t])
                is_cn = infer_listing_region(sym) == "CN"
                if (
                    request.a_share_constraints
                    and request.enforce_t_plus_1
                    and is_cn
                    and sell_qty > sellable_start[s_idx] - acquired_today[s_idx] + 1e-9
                ):
                    avail_qty = max(0.0, sellable_start[s_idx] - acquired_today[s_idx])
                    if avail_qty <= 1e-6:
                        blocked_count += 1
                        trades_out.append(
                            BacktestTradeRecord(
                                trade_date=day,
                                symbol=sym,
                                side="SELL",
                                quantity=round(sell_qty, 4),
                                price=round(px, 4),
                                gross_amount=0.0,
                                fee=0.0,
                                slippage_cost=0.0,
                                status="BLOCKED_T_PLUS_1",
                                reason="CN A-share T+1 settlement rule blocks same-day sale",
                            )
                        )
                        continue
                    sell_qty = avail_qty
                if not tradable_by_sym[sym][t]:
                    blocked_count += 1
                    trades_out.append(
                        BacktestTradeRecord(
                            trade_date=day,
                            symbol=sym,
                            side="DEFER",
                            quantity=round(sell_qty, 4),
                            price=round(px, 4),
                            gross_amount=0.0,
                            fee=0.0,
                            slippage_cost=0.0,
                            status="DEFERRED_SUSPENDED",
                            reason="Security suspended on rebalance bar",
                        )
                    )
                    continue
                if limit_down_blocked[s_idx, t]:
                    blocked_count += 1
                    trades_out.append(
                        BacktestTradeRecord(
                            trade_date=day,
                            symbol=sym,
                            side="SELL",
                            quantity=round(sell_qty, 4),
                            price=round(px, 4),
                            gross_amount=0.0,
                            fee=0.0,
                            slippage_cost=0.0,
                            status="BLOCKED_LIMIT_DOWN",
                            reason="A-share limit-down sell restriction",
                        )
                    )
                    continue

                fill_px = px * (1.0 - slip_rate)
                gross = sell_qty * fill_px
                fee = gross * (comm_rate + (stamp_rate if is_cn else 0.0))
                slip_cost = sell_qty * px * slip_rate
                pnl_closed = (fill_px - avg_entry_cost[s_idx]) * sell_qty - fee
                closed_trade_pnls.append(pnl_closed)

                cash += gross - fee
                holdings[s_idx] = max(0.0, holdings[s_idx] - sell_qty)
                if holdings[s_idx] <= 1e-9:
                    holdings[s_idx] = 0.0
                    avg_entry_cost[s_idx] = 0.0
                total_fees += fee
                total_traded_notional += gross
                trades_out.append(
                    BacktestTradeRecord(
                        trade_date=day,
                        symbol=sym,
                        side="SELL",
                        quantity=round(sell_qty, 4),
                        price=round(fill_px, 4),
                        gross_amount=round(gross, 2),
                        fee=round(fee, 2),
                        slippage_cost=round(slip_cost, 2),
                        status="FILLED",
                    )
                )

            for s_idx, buy_qty in buys_plan:
                sym = symbols[s_idx]
                px = float(exec_prices_by_sym[sym][t])
                if not tradable_by_sym[sym][t]:
                    blocked_count += 1
                    trades_out.append(
                        BacktestTradeRecord(
                            trade_date=day,
                            symbol=sym,
                            side="DEFER",
                            quantity=round(buy_qty, 4),
                            price=round(px, 4),
                            gross_amount=0.0,
                            fee=0.0,
                            slippage_cost=0.0,
                            status="DEFERRED_SUSPENDED",
                            reason="Security suspended on rebalance bar",
                        )
                    )
                    continue
                if limit_up_blocked[s_idx, t]:
                    blocked_count += 1
                    trades_out.append(
                        BacktestTradeRecord(
                            trade_date=day,
                            symbol=sym,
                            side="BUY",
                            quantity=round(buy_qty, 4),
                            price=round(px, 4),
                            gross_amount=0.0,
                            fee=0.0,
                            slippage_cost=0.0,
                            status="BLOCKED_LIMIT_UP",
                            reason="A-share limit-up buy restriction",
                        )
                    )
                    continue

                fill_px = px * (1.0 + slip_rate)
                lot = _lot_size(sym) if request.enforce_lot_size else 1
                max_affordable = cash / (fill_px * (1.0 + comm_rate)) if fill_px > 0 else 0.0
                if lot > 1:
                    eff_qty = float(min(buy_qty, float(int(max_affordable // lot) * lot)))
                else:
                    eff_qty = float(min(buy_qty, max_affordable))
                if eff_qty <= 1e-6:
                    continue

                is_partial = eff_qty + 1e-6 < buy_qty
                gross = eff_qty * fill_px
                fee = gross * comm_rate
                slip_cost = eff_qty * px * slip_rate
                prev_qty = holdings[s_idx]
                new_qty = prev_qty + eff_qty
                avg_entry_cost[s_idx] = (
                    (prev_qty * avg_entry_cost[s_idx] + gross + fee) / new_qty
                    if new_qty > 0
                    else 0.0
                )
                holdings[s_idx] = new_qty
                acquired_today[s_idx] += eff_qty
                cash -= gross + fee
                total_fees += fee
                total_traded_notional += gross
                trades_out.append(
                    BacktestTradeRecord(
                        trade_date=day,
                        symbol=sym,
                        side="BUY",
                        quantity=round(eff_qty, 4),
                        price=round(fill_px, 4),
                        gross_amount=round(gross, 2),
                        fee=round(fee, 2),
                        slippage_cost=round(slip_cost, 2),
                        status="PARTIAL_FILL" if is_partial else "FILLED",
                        reason="Cash/lot constrained partial fill" if is_partial else "",
                    )
                )

        end_mv = 0.0
        for s in range(len(symbols)):
            c_val = float(closes_by_sym[symbols[s]][t])
            if math.isfinite(c_val) and c_val > 0.0:
                end_mv += holdings[s] * c_val
        end_equity = max(0.0, cash + end_mv)
        nav = end_equity / float(request.initial_capital)
        if nav > peak_nav:
            peak_nav = nav
            peak_date = day
        dd_pct = ((nav / peak_nav) - 1.0) * 100.0 if peak_nav > 1e-9 else 0.0
        if dd_pct < max_dd:
            max_dd = dd_pct
            max_dd_peak = peak_date
            max_dd_trough = day

        b_cur = (
            float(benchmark_closes[t])
            if bench_base is not None and benchmark_closes is not None
            else math.nan
        )
        bench_nav = (
            round(b_cur / bench_base, 6)
            if bench_base is not None and math.isfinite(b_cur) and b_cur > 0.0
            else None
        )
        cash_w = round((cash / end_equity) * 100.0, 2) if end_equity > 1e-6 else 100.0

        equity_curve.append(
            BacktestEquityPoint(
                trade_date=day,
                portfolio_nav=round(nav, 6),
                portfolio_equity=round(end_equity, 2),
                drawdown_pct=round(dd_pct, 4),
                benchmark_nav=bench_nav,
                cash_weight_pct=cash_w,
            )
        )

    equities = np.array([pt.portfolio_equity for pt in equity_curve], dtype=np.float64)
    daily_rets = np.diff(equities) / np.where(equities[:-1] > 0, equities[:-1], 1.0)

    final_eq = float(equities[-1])
    tot_ret = (final_eq / float(request.initial_capital) - 1.0) * 100.0
    start_dt = datetime.strptime(aligned_dates[0], "%Y-%m-%d").date()
    end_dt = datetime.strptime(aligned_dates[-1], "%Y-%m-%d").date()
    span_years = max(1.0 / 252.0, (end_dt - start_dt).days / 365.25)
    ratio = max(1e-6, final_eq / float(request.initial_capital))
    cagr = (math.pow(ratio, 1.0 / span_years) - 1.0) * 100.0

    vol_ann = (
        float(np.std(daily_rets, ddof=1) * math.sqrt(252.0) * 100.0)
        if daily_rets.size > 1
        else 0.0
    )
    mean_ret_ann = float(np.mean(daily_rets) * 252.0) if daily_rets.size > 0 else 0.0
    sharpe = (mean_ret_ann / (vol_ann / 100.0)) if vol_ann > 1e-6 else 0.0
    # ANL-02: Standard daily zero-MAR Sortino downside deviation across ALL valid returns
    if daily_rets.size > 0:
        downside_sq = np.minimum(daily_rets, 0.0) ** 2
        downside_std = math.sqrt(float(np.mean(downside_sq))) * math.sqrt(252.0)
    else:
        downside_std = 0.0
    if downside_std > 1e-12:
        sortino = mean_ret_ann / downside_std
        sortino_computable = True
        sortino_note = ""
    else:
        sortino = 0.0
        sortino_computable = False
        sortino_note = "Zero downside deviation across backtest window"
    calmar = (cagr / abs(max_dd)) if abs(max_dd) > 1e-6 else 0.0

    wins = [p for p in closed_trade_pnls if p > 0.0]
    losses = [abs(p) for p in closed_trade_pnls if p < 0.0]
    win_rate = (len(wins) / len(closed_trade_pnls) * 100.0) if closed_trade_pnls else 0.0
    profit_factor = (sum(wins) / sum(losses)) if losses else (99.99 if wins else 0.0)
    avg_eq = float(np.mean(equities)) if equities.size > 0 else float(request.initial_capital)
    turnover = (total_traded_notional / max(1.0, avg_eq)) * 100.0

    bench_ret: float | None = None
    excess_ret: float | None = None
    if equity_curve[-1].benchmark_nav is not None:
        bench_ret = round((equity_curve[-1].benchmark_nav - 1.0) * 100.0, 4)
        excess_ret = round(tot_ret - bench_ret, 4)

    buy_hold_ret = _compute_buy_and_hold_return_pct(
        symbols=symbols,
        aligned_dates=aligned_dates,
        exec_prices_by_sym=exec_prices_by_sym,
        closes_by_sym=closes_by_sym,
        tradable_by_sym=tradable_by_sym,
        weights_by_sym=weights_by_sym,
        initial_capital=float(request.initial_capital),
        comm_rate=comm_rate,
        slip_rate=slip_rate,
        enforce_lot_size=request.enforce_lot_size,
    )

    assumptions: list[str] = [
        f"execution_mode={eff_target_mode}",
        f"evaluation_mode={request.evaluation_mode}",
        f"adj_type={request.adj_type}",
        f"currency={currency}",
        "lot_size_enforced" if request.enforce_lot_size else "fractional_shares_allowed",
        "t_plus_1_enforced"
        if (request.a_share_constraints and request.enforce_t_plus_1)
        else "t_plus_0_allowed",
    ]
    if request.evaluation_mode == "in_sample_demo":
        assumptions.append("WARNING: in_sample_demo allows non-OOS model evaluation")

    metrics = BacktestMetricsSummary(
        total_return_pct=round(tot_ret, 4),
        cagr_pct=round(cagr, 4),
        annualized_volatility_pct=round(vol_ann, 4),
        sharpe_ratio=round(sharpe, 4),
        sortino_ratio=round(sortino, 4),
        sortino_computable=sortino_computable,
        sortino_note=sortino_note,
        max_drawdown_pct=round(max_dd, 4),
        max_drawdown_peak_date=max_dd_peak,
        max_drawdown_trough_date=max_dd_trough,
        calmar_ratio=round(calmar, 4),
        win_rate_pct=round(win_rate, 2),
        profit_factor=round(min(99.99, profit_factor), 4),
        turnover_pct=round(turnover, 2),
        total_fees=round(total_fees, 2),
        trade_count=sum(1 for t in trades_out if t.status in ("FILLED", "PARTIAL_FILL")),
        blocked_trade_count=blocked_count,
        open_positions_count=int(np.sum(holdings > 1e-6)),
        benchmark_return_pct=bench_ret,
        excess_return_pct=excess_ret,
        buy_and_hold_return_pct=buy_hold_ret,
    )

    return BacktestRunResponse(
        run_id=run_id,
        engine_version=APP_VERSION,
        template=request.template,
        rebalance_freq=request.rebalance_freq,
        benchmark=request.benchmark.strip().upper() or "NONE",
        currency=currency,
        target_mode=eff_target_mode,
        evaluation_mode=request.evaluation_mode,
        adj_type=request.adj_type,
        write_epoch=write_epoch,
        data_snapshot_sha256=data_snapshot_sha256,
        basket=list(request.allocations),
        params_used=dict(request.params),
        weights_used={k: round(v, 6) for k, v in weights_by_sym.items()},
        model_provenance=model_provenance,
        assumptions=assumptions,
        start_date=aligned_dates[0],
        end_date=aligned_dates[-1],
        initial_capital=round(float(request.initial_capital), 2),
        final_equity=round(final_eq, 2),
        a_share_constraints=request.a_share_constraints,
        metrics=metrics,
        equity_curve=equity_curve,
        trades=trades_out,
    )



__all__ = ["_compute_buy_and_hold_return_pct", "_execute_vectorized_backtest_sync"]

"""
src/analysis/backtest.py
~~~~~~~~~~~~~~~~~~~~~~~~
Vectorized single-symbol & multi-symbol strategy backtest engine (`v0.9.7`).

Design guarantees:
- All signals use `DataView(adj_type="qfq")` and causal `t-1` shift (zero lookahead).
- Four strategy templates: `dual_ma`, `bollinger_breakout`, `rsi_mean_reversion`, `ai_signal`.
- `ai_signal` uses verified registered models ONLY and NEVER triggers implicit training.
- Supports `daily` / `weekly` / `monthly` rebalancing, A-share limit-up buy blocks,
  limit-down sell blocks, suspension deferral, board-lot rounding, fees & slippage.
- Executes heavy NumPy computations inside `compute_executor`.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from analysis.backtest_engine import (
    _compute_buy_and_hold_return_pct as _compute_buy_and_hold_return_pct,
)
from analysis.backtest_engine import _execute_vectorized_backtest_sync
from analysis.backtest_schemas import (
    BacktestAllocationInput,
    BacktestEquityPoint,
    BacktestMetricsSummary,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTemplateParamSpec,
    BacktestTemplateSpec,
    BacktestTradeRecord,
    RebalanceFrequency,
    StrategyTemplateId,
    get_backtest_templates,
)
from analysis.backtest_signals import _a_share_limit_ratio as _a_share_limit_ratio
from analysis.backtest_signals import _compute_signal_series as _compute_signal_series
from analysis.backtest_signals import _is_rebalance_day as _is_rebalance_day
from analysis.backtest_signals import _lot_size as _lot_size
from analysis.backtest_signals import (
    _parse_cutoff_date,
    _score_registered_model_sync,
)
from analysis.backtest_signals import _rolling_std_vectorized as _rolling_std_vectorized
from analysis.backtest_signals import _rsi_vectorized as _rsi_vectorized
from analysis.backtest_signals import _sma_vectorized as _sma_vectorized
from config import get_settings
from core.data_view import aload_data_view
from core.entities import AdjustType, MarketBar, Timeframe
from core.exceptions import InvalidRequestError
from core.executors import run_in_compute_executor
from core.market_profile import get_market_profile, infer_listing_region
from core.security import validate_symbol
from core.version import APP_VERSION
from models.feature_pipeline import (
    resolve_benchmark_for_symbol,
    validate_target_mode,
)
from models.training_manager import (
    build_unified_model_catalog,
)
from storage.composite_engine import CompositeStorageEngine


async def run_vectorized_backtest(
    storage: CompositeStorageEngine,
    request: BacktestRunRequest,
) -> BacktestRunResponse:
    """
    Validate basket, enforce single currency, align `DataView` bars with zero future
    lookahead, strictly match registered models on OOS boundaries, compute full canonical
    data snapshot hash + deterministic `run_id`, and run backtest on `compute_executor`.
    """
    if request.template == "ai_signal":
        req_horizon = max(1, min(60, int(request.params.get("horizon", 5))))
        validate_target_mode(request.target_mode, req_horizon)
    elif request.target_mode == "open_to_open":
        validate_target_mode(request.target_mode, 1)

    weights_raw: dict[str, float] = {}
    currencies: set[str] = set()
    for item in request.allocations:
        sym = validate_symbol(item.symbol.strip().upper())
        if sym in weights_raw:
            raise InvalidRequestError(f"Duplicate symbol in backtest basket: {sym}")
        weights_raw[sym] = float(item.weight)
        profile = get_market_profile(infer_listing_region(sym))
        currencies.add(profile.currency)

    if len(currencies) > 1:
        raise InvalidRequestError(
            f"Multi-currency backtest basket is not supported without explicit FX series "
            f"(detected currencies: {sorted(currencies)})."
        )
    basket_currency = next(iter(currencies)) if currencies else "CNY"

    tot_w = sum(weights_raw.values())
    if tot_w <= 0.0:
        raise InvalidRequestError("Total basket weights must exceed zero.")
    weights_norm = {sym: val / tot_w for sym, val in weights_raw.items()}

    eff_adj = AdjustType(request.adj_type.lower())
    raw_bars_by_sym: dict[str, dict[str, tuple[float, float, float, float, float]]] = {}
    date_ranges: list[tuple[str, str]] = []
    all_dates_set: set[str] = set()
    bars_for_ai: dict[str, list[MarketBar]] = {}

    for sym in weights_norm:
        dv = await aload_data_view(
            storage,
            sym,
            timeframe=Timeframe.D1,
            adj_type=eff_adj,
            years=request.years,
        )
        if len(dv.bars) < 3:
            raise InvalidRequestError(
                f"Insufficient local {request.adj_type.upper()} daily bars for {sym} "
                f"(need >= 3, got {len(dv.bars)})."
            )
        bars_for_ai[sym] = dv.bars_list()
        sym_map: dict[str, tuple[float, float, float, float, float]] = {}
        for bar in dv.bars:
            d_str = bar.ts.strftime("%Y-%m-%d")
            o_val = float(bar.open)
            h_val = float(bar.high)
            l_val = float(bar.low)
            c_val = float(bar.close)
            v_val = float(bar.volume)
            if math.isfinite(c_val) and c_val > 0.0:
                sym_map[d_str] = (
                    o_val if (math.isfinite(o_val) and o_val > 0.0) else c_val,
                    h_val if (math.isfinite(h_val) and h_val > 0.0) else c_val,
                    l_val if (math.isfinite(l_val) and l_val > 0.0) else c_val,
                    c_val,
                    v_val if math.isfinite(v_val) and v_val >= 0.0 else 0.0,
                )
        if len(sym_map) < 3:
            raise InvalidRequestError(f"Insufficient valid close bars for {sym}.")
        s_dates = sorted(sym_map.keys())
        date_ranges.append((s_dates[0], s_dates[-1]))
        all_dates_set.update(s_dates)
        raw_bars_by_sym[sym] = sym_map

    win_start = max(r[0] for r in date_ranges)
    win_end = min(r[1] for r in date_ranges)
    if request.start_date and request.start_date.strip():
        win_start = max(win_start, request.start_date.strip()[:10])
    if request.end_date and request.end_date.strip():
        win_end = min(win_end, request.end_date.strip()[:10])

    aligned_dates = sorted(d for d in all_dates_set if win_start <= d <= win_end)
    if len(aligned_dates) < 3:
        raise InvalidRequestError(
            "Selected symbols have fewer than 3 overlapping trading dates in range."
        )

    closes_by_sym: dict[str, np.ndarray] = {}
    opens_by_sym: dict[str, np.ndarray] = {}
    tradable_by_sym: dict[str, np.ndarray] = {}
    snap_hasher = hashlib.sha256()
    snap_hasher.update(
        f"v=1|adj={request.adj_type}|mode={request.target_mode}|"
        f"start={aligned_dates[0]}|end={aligned_dates[-1]}".encode()
    )

    for sym in sorted(weights_norm.keys()):
        sym_map = raw_bars_by_sym[sym]
        # R02: Only use strictly prior bar close for MTM valuation on missing start days;
        # NEVER search forward into future bars.
        prior_dates = [d for d in sorted(sym_map.keys()) if d < aligned_dates[0]]
        last_close = sym_map[prior_dates[-1]][3] if prior_dates else math.nan

        c_arr = np.full(len(aligned_dates), math.nan, dtype=np.float64)
        o_arr = np.full(len(aligned_dates), math.nan, dtype=np.float64)
        t_arr = np.zeros(len(aligned_dates), dtype=bool)
        snap_hasher.update(f"|SYM:{sym}".encode())

        for idx, d_str in enumerate(aligned_dates):
            hit = sym_map.get(d_str)
            if hit is not None:
                o_val, h_val, l_val, c_val, vol = hit
                last_close = c_val
                c_arr[idx] = c_val
                o_arr[idx] = o_val
                t_arr[idx] = vol > 0.0
                snap_hasher.update(
                    f";{d_str}:{o_val:.6f},{h_val:.6f},{l_val:.6f},{c_val:.6f},{vol:.2f},1".encode()
                )
            else:
                # Suspended/missing day: forward-fill prior close for MTM only; no look-ahead
                c_arr[idx] = last_close
                o_arr[idx] = math.nan
                t_arr[idx] = False
                mtm_s = f"{last_close:.6f}" if math.isfinite(last_close) else "NA"
                snap_hasher.update(f";{d_str}:NA,NA,NA,{mtm_s},0,0".encode())

        closes_by_sym[sym] = c_arr
        opens_by_sym[sym] = o_arr
        tradable_by_sym[sym] = t_arr

    bench_code = str(request.benchmark or "NONE").strip().upper() or "NONE"
    benchmark_closes: np.ndarray | None = None
    bench_bars_df_cache: dict[str, Any] = {}
    if bench_code != "NONE":
        clean_b = validate_symbol(bench_code)
        try:
            bdv = await aload_data_view(
                storage,
                clean_b,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                years=request.years,
            )
            if bdv.bars:
                bench_bars_df_cache[clean_b] = bdv.bars_list()
                b_map: dict[str, float] = {}
                for bar in bdv.bars:
                    d_str = bar.ts.strftime("%Y-%m-%d")
                    c_val = float(bar.close)
                    if math.isfinite(c_val) and c_val > 0.0:
                        b_map[d_str] = c_val
                prior_b = [d for d in sorted(b_map.keys()) if d < aligned_dates[0]]
                last_b = b_map[prior_b[-1]] if prior_b else math.nan
                b_arr = np.full(len(aligned_dates), math.nan, dtype=np.float64)
                snap_hasher.update(f"|BENCH:{clean_b}".encode())
                for idx, d_str in enumerate(aligned_dates):
                    if d_str in b_map:
                        last_b = b_map[d_str]
                        snap_hasher.update(f";{d_str}:{last_b:.6f}".encode())
                    else:
                        snap_hasher.update(f";{d_str}:NA".encode())
                    b_arr[idx] = last_b
                if np.any(np.isfinite(b_arr) & (b_arr > 0.0)):
                    benchmark_closes = b_arr
        except Exception:
            benchmark_closes = None

    ai_scores_by_sym: dict[str, np.ndarray] = {}
    model_provenance: list[dict[str, Any]] = []
    if request.template == "ai_signal":
        horizon = max(1, min(60, int(request.params.get("horizon", 5))))
        req_model_id = str(request.params.get("model_id") or "").strip()
        settings = get_settings()
        models_root = Path(settings.models_dir).resolve()

        for sym in weights_norm:
            # R01: Query strictly at requested horizon first; never silently jump horizons
            catalog = await build_unified_model_catalog(
                storage=storage,
                symbol=sym,
                horizon=horizon,
                limit=50,
            )
            chosen: dict[str, Any] | None = None
            if req_model_id:
                for row in catalog:
                    if (
                        str(row.get("model_id")) == req_model_id
                        and int(row.get("horizon") or 0) == horizon
                        and str(row.get("target_mode") or "close_to_close").lower()
                        == request.target_mode
                        and str(row.get("adj_type") or "qfq").lower() == request.adj_type
                    ):
                        chosen = row
                        break
                if chosen is None:
                    raise InvalidRequestError(
                        f"Requested model '{req_model_id}' for {sym} (horizon={horizon}, "
                        f"target_mode={request.target_mode}, adj_type={request.adj_type}) "
                        "is unavailable or mismatched. Implicit fallback is disabled."
                    )
            else:
                compatible = [
                    row
                    for row in catalog
                    if int(row.get("horizon") or 0) == horizon
                    and str(row.get("target_mode") or "close_to_close").lower()
                    == request.target_mode
                    and str(row.get("adj_type") or "qfq").lower() == request.adj_type
                ]
                for row in compatible:
                    if bool(row.get("is_default")):
                        chosen = row
                        break
                if chosen is None and compatible:
                    chosen = compatible[0]

            if chosen is None:
                raise InvalidRequestError(
                    f"No compatible registered model found for {sym} at horizon={horizon}, "
                    f"target_mode={request.target_mode}, adj_type={request.adj_type}; "
                    "implicit training and cross-horizon fallback are disabled."
                )

            # Load matching regional benchmark for AI feature pipeline (R01/ANL-01)
            region = infer_listing_region(sym)
            bench_df_ai: list[MarketBar] | None = None
            bench_used_sym: str | None = None
            cand_benchmarks: list[str] = []
            if bench_code != "NONE":
                cand_benchmarks.append(bench_code)
            cand_benchmarks.extend(resolve_benchmark_for_symbol(sym, region=region))
            for cand_b in cand_benchmarks:
                if cand_b in bench_bars_df_cache:
                    bench_df_ai = bench_bars_df_cache[cand_b]
                    bench_used_sym = cand_b
                    break
                try:
                    bdv_ai = await aload_data_view(
                        storage,
                        validate_symbol(cand_b),
                        timeframe=Timeframe.D1,
                        adj_type=AdjustType.NONE,
                        years=request.years,
                    )
                    if bdv_ai.bars:
                        b_list = bdv_ai.bars_list()
                        bench_bars_df_cache[cand_b] = b_list
                        bench_df_ai = b_list
                        bench_used_sym = cand_b
                        break
                except Exception:
                    continue

            eff_horizon = int(chosen.get("horizon") or horizon)
            bars_list = bars_for_ai[sym]
            score_map, feat_meta = await run_in_compute_executor(
                _score_registered_model_sync,
                symbol=sym,
                entry=chosen,
                bars=bars_list,
                benchmark_df=bench_df_ai,
                horizon=eff_horizon,
                models_root=models_root,
                target_mode=request.target_mode,
                adj_type=request.adj_type,
            )

            # R01: Enforce out-of-sample eligibility strictly after training & label visibility
            cutoff_candidates = [
                _parse_cutoff_date(chosen.get("train_end")),
                _parse_cutoff_date(chosen.get("last_feature_date")),
                _parse_cutoff_date(chosen.get("last_label_visible_date")),
            ]
            valid_cutoffs = [c for c in cutoff_candidates if c is not None]
            effective_train_cutoff = max(valid_cutoffs) if valid_cutoffs else None

            sc_arr = np.full(len(aligned_dates), np.nan, dtype=np.float64)
            oos_eligible = 0
            oos_excluded = 0
            for idx, d_str in enumerate(aligned_dates):
                if d_str not in score_map:
                    continue
                if (
                    request.evaluation_mode == "out_of_sample"
                    and effective_train_cutoff is not None
                    and d_str <= effective_train_cutoff
                ):
                    oos_excluded += 1
                    continue
                sc_arr[idx] = score_map[d_str]
                oos_eligible += 1

            if request.evaluation_mode == "out_of_sample" and oos_eligible == 0:
                raise InvalidRequestError(
                    f"No valid out-of-sample interval for model '{chosen.get('model_id')}' "
                    f"on {sym}: all {oos_excluded} scored dates fall on or before training "
                    f"cutoff {effective_train_cutoff}."
                )

            ai_scores_by_sym[sym] = sc_arr
            model_provenance.append(
                {
                    "symbol": sym,
                    "model_id": str(chosen.get("model_id") or ""),
                    "model_family": str(chosen.get("model_family") or ""),
                    "sha256": str(chosen.get("sha256") or ""),
                    "horizon": eff_horizon,
                    "target_mode": request.target_mode,
                    "adj_type": request.adj_type,
                    "train_end": _parse_cutoff_date(chosen.get("train_end")),
                    "last_feature_date": _parse_cutoff_date(chosen.get("last_feature_date")),
                    "last_label_visible_date": _parse_cutoff_date(
                        chosen.get("last_label_visible_date")
                    ),
                    "model_available_at": chosen.get("model_available_at"),
                    "oos_eligible_count": oos_eligible,
                    "oos_excluded_count": oos_excluded,
                    "benchmark_symbol": bench_used_sym,
                    "benchmark_fallback": bool(feat_meta.get("benchmark_fallback", True)),
                    "breadth_fallback": bool(feat_meta.get("breadth_fallback", True)),
                    "benchmark_coverage_ratio": float(
                        feat_meta.get("benchmark_coverage_ratio", 0.0)
                    ),
                    "non_finite_skipped": int(feat_meta.get("non_finite_skipped", 0)),
                }
            )

    data_snapshot_sha256 = snap_hasher.hexdigest()
    run_payload = {
        "snapshot": data_snapshot_sha256,
        "engine_version": APP_VERSION,
        "template": request.template,
        "params": request.params,
        "weights": {k: round(v, 6) for k, v in sorted(weights_norm.items())},
        "rebalance_freq": request.rebalance_freq,
        "benchmark": bench_code,
        "currency": basket_currency,
        "target_mode": request.target_mode,
        "evaluation_mode": request.evaluation_mode,
        "adj_type": request.adj_type,
        "initial_capital": float(request.initial_capital),
        "commission_bps": float(request.commission_bps),
        "stamp_duty_bps": float(request.stamp_duty_bps),
        "slippage_bps": float(request.slippage_bps),
        "a_share_constraints": bool(request.a_share_constraints),
        "enforce_lot_size": bool(request.enforce_lot_size),
        "enforce_t_plus_1": bool(request.enforce_t_plus_1),
        "models": [
            {"s": m["symbol"], "m": m["model_id"], "h": m["horizon"], "sha": m["sha256"]}
            for m in model_provenance
        ],
    }
    run_id = "run_" + hashlib.sha256(
        json.dumps(run_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]

    response = await run_in_compute_executor(
        _execute_vectorized_backtest_sync,
        request=request,
        aligned_dates=aligned_dates,
        closes_by_sym=closes_by_sym,
        opens_by_sym=opens_by_sym,
        tradable_by_sym=tradable_by_sym,
        weights_by_sym=weights_norm,
        ai_scores_by_sym=ai_scores_by_sym,
        benchmark_closes=benchmark_closes,
        write_epoch=int(getattr(storage, "write_epoch", 0)),
        data_snapshot_sha256=data_snapshot_sha256,
        run_id=run_id,
        currency=basket_currency,
        model_provenance=model_provenance,
    )

    # Persist run record for deterministic replay & export binding (3D)
    sqlite_mgr = getattr(storage, "sqlite", None)
    if sqlite_mgr is not None and hasattr(sqlite_mgr, "save_research_run"):
        await sqlite_mgr.save_research_run(
            run_id=response.run_id,
            report_type="backtest",
            data_snapshot_sha256=response.data_snapshot_sha256,
            title=f"{'+'.join(b.symbol for b in response.basket[:3])} · {response.template}",
            basket=[b.model_dump() for b in response.basket],
            params={
                "template": response.template,
                "params": response.params_used,
                "weights": response.weights_used,
                "rebalance_freq": response.rebalance_freq,
                "benchmark": response.benchmark,
                "currency": response.currency,
                "target_mode": response.target_mode,
                "evaluation_mode": response.evaluation_mode,
                "adj_type": response.adj_type,
                "initial_capital": response.initial_capital,
                "final_equity": response.final_equity,
                "start_date": response.start_date,
                "end_date": response.end_date,
                "write_epoch": response.write_epoch,
                "assumptions": response.assumptions,
            },
            model_provenance=response.model_provenance,
            metrics=response.metrics.model_dump(),
            series=[pt.model_dump() for pt in response.equity_curve],
            trades=[tr.model_dump() for tr in response.trades],
            engine_version=response.engine_version,
        )

    return response

__all__ = [
    "BacktestAllocationInput",
    "BacktestEquityPoint",
    "BacktestMetricsSummary",
    "BacktestRunRequest",
    "BacktestRunResponse",
    "BacktestTemplateParamSpec",
    "BacktestTemplateSpec",
    "BacktestTradeRecord",
    "RebalanceFrequency",
    "StrategyTemplateId",
    "get_backtest_templates",
    "run_vectorized_backtest",
]

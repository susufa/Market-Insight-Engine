"""
src/analysis/backtest_signals.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Vectorized technical indicators, causal position signal builders, market rules,
and registered AI model scorer extracted from `analysis.backtest`.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from analysis.backtest_schemas import RebalanceFrequency, StrategyTemplateId
from core.entities import MarketBar, Timeframe
from core.exceptions import InvalidRequestError
from core.security import sanitize_path_component
from models.artifact_cache import _load_verified_artifact_cached
from models.feature_pipeline import FEATURE_NAMES, QuantFeaturePipeline, TargetMode


def _sma_vectorized(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    if window <= 0 or arr.size < window:
        return out
    cs = np.cumsum(arr, dtype=np.float64)
    cs[window:] = cs[window:] - cs[:-window]
    out[window - 1 :] = cs[window - 1 :] / float(window)
    return out


def _rolling_std_vectorized(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    if window <= 1 or arr.size < window:
        return out
    win = np.lib.stride_tricks.sliding_window_view(arr, window)
    out[window - 1 :] = np.std(win, axis=1, ddof=1)
    return out


def _rsi_vectorized(close: np.ndarray, period: int) -> np.ndarray:
    out = np.full(close.shape, np.nan, dtype=np.float64)
    if close.size <= period or period <= 1:
        return out
    deltas = np.diff(close)
    gains = np.where(deltas > 0.0, deltas, 0.0)
    losses = np.where(deltas < 0.0, -deltas, 0.0)

    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    if avg_loss == 0.0:
        out[period] = 100.0 if avg_gain > 0.0 else 50.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - (100.0 / (1.0 + rs))

    alpha = 1.0 / float(period)
    for idx in range(period, deltas.size):
        avg_gain = (1.0 - alpha) * avg_gain + alpha * gains[idx]
        avg_loss = (1.0 - alpha) * avg_loss + alpha * losses[idx]
        if avg_loss == 0.0:
            out[idx + 1] = 100.0 if avg_gain > 0.0 else 50.0
        else:
            rs = avg_gain / avg_loss
            out[idx + 1] = 100.0 - (100.0 / (1.0 + rs))
    return out


def _compute_signal_series(
    *,
    close: np.ndarray,
    template: StrategyTemplateId,
    params: dict[str, Any],
    ai_scores: np.ndarray | None = None,
) -> np.ndarray:
    """Generate causal raw position signal `0.0` (flat) or `1.0` (long) on bar close `t`."""
    n = close.size
    signal = np.zeros(n, dtype=np.float64)
    if n < 3:
        return signal

    if template == "dual_ma":
        fast_w = max(2, min(120, int(params.get("fast_window", 10))))
        slow_w = max(fast_w + 1, min(250, int(params.get("slow_window", 30))))
        fast_ma = _sma_vectorized(close, fast_w)
        slow_ma = _sma_vectorized(close, slow_w)
        valid = np.isfinite(fast_ma) & np.isfinite(slow_ma)
        signal[valid] = np.where(fast_ma[valid] > slow_ma[valid], 1.0, 0.0)
        return signal

    if template == "bollinger_breakout":
        win = max(5, min(120, int(params.get("window", 20))))
        num_std = max(0.5, min(4.0, float(params.get("num_std", 2.0))))
        mid = _sma_vectorized(close, win)
        std = _rolling_std_vectorized(close, win)
        upper = mid + num_std * std
        in_pos = 0.0
        for i in range(n):
            if np.isfinite(upper[i]) and np.isfinite(mid[i]):
                if close[i] > upper[i]:
                    in_pos = 1.0
                elif close[i] < mid[i]:
                    in_pos = 0.0
            signal[i] = in_pos
        return signal

    if template == "rsi_mean_reversion":
        period = max(3, min(60, int(params.get("period", 14))))
        oversold = float(params.get("oversold", 30.0))
        overbought = float(params.get("overbought", 70.0))
        if oversold >= overbought:
            raise InvalidRequestError("RSI oversold threshold must be below overbought threshold.")
        rsi = _rsi_vectorized(close, period)
        in_pos = 0.0
        for i in range(n):
            if np.isfinite(rsi[i]):
                if rsi[i] <= oversold:
                    in_pos = 1.0
                elif rsi[i] >= overbought:
                    in_pos = 0.0
            signal[i] = in_pos
        return signal

    if template == "ai_signal":
        if ai_scores is None or ai_scores.size != n:
            raise InvalidRequestError("Missing verified AI score series for ai_signal strategy.")
        raw_buy = params.get("buy_threshold_pct")
        raw_sell = params.get("sell_threshold_pct")
        buy_th = (0.5 if raw_buy is None or raw_buy == "" else float(raw_buy)) / 100.0
        sell_th = (-0.5 if raw_sell is None or raw_sell == "" else float(raw_sell)) / 100.0
        if not (math.isfinite(buy_th) and math.isfinite(sell_th)):
            raise InvalidRequestError("AI signal thresholds must be finite numbers.")
        in_pos = 0.0
        for i in range(n):
            sc = ai_scores[i]
            if np.isfinite(sc):
                if sc >= buy_th:
                    in_pos = 1.0
                elif sc <= sell_th:
                    in_pos = 0.0
            signal[i] = in_pos
        return signal

    raise InvalidRequestError(f"Unsupported backtest template: {template}")


def _a_share_limit_ratio(
    symbol: str,
    *,
    trade_date: str | None = None,
    is_st: bool = False,
) -> float | None:
    """Return daily price limit ratio for CN A-shares respecting historical rules & ST status."""
    upper = symbol.strip().upper()
    if upper.endswith(".BJ"):
        return 0.30
    if upper.endswith((".SH", ".SZ")):
        if is_st:
            return 0.05
        code = upper.split(".", 1)[0]
        if code.startswith(("688", "689")):
            return 0.20
        if code.startswith(("300", "301")):
            if trade_date is not None and trade_date < "2020-08-24":
                return 0.10
            return 0.20
        return 0.10
    return None


def _lot_size(symbol: str) -> int:
    upper = symbol.strip().upper()
    if upper.endswith((".SH", ".SZ", ".BJ", ".HK", ".JP")):
        return 100
    if upper.endswith(".TW"):
        return 1000
    return 1


def _is_rebalance_day(idx: int, dates: list[str], freq: RebalanceFrequency) -> bool:
    if idx == 0 or freq == "daily":
        return True
    prev_d = datetime.strptime(dates[idx - 1], "%Y-%m-%d").date()
    cur_d = datetime.strptime(dates[idx], "%Y-%m-%d").date()
    if freq == "weekly":
        return cur_d.isocalendar()[:2] != prev_d.isocalendar()[:2]
    return (cur_d.year, cur_d.month) != (prev_d.year, prev_d.month)


def _score_registered_model_sync(
    *,
    symbol: str,
    entry: dict[str, Any],
    bars: list[MarketBar],
    benchmark_df: Any,
    horizon: int,
    models_root: Path,
    target_mode: TargetMode = "close_to_close",
    adj_type: str = "qfq",
) -> tuple[dict[str, float], dict[str, Any]]:
    """Generate per-bar expected return predictions using verified registered artifacts."""
    model_id = str(entry["model_id"])
    art_dir = Path(sanitize_path_component(model_id, field_name="model_id"))
    target_dir = models_root / art_dir
    loaded = _load_verified_artifact_cached(
        model_id=model_id,
        art_dir=target_dir,
        models_root=models_root,
        entry=entry,
        horizon=horizon,
    )
    if loaded is None:
        raise InvalidRequestError(
            f"Registered model artifact '{model_id}' for {symbol} failed verification."
        )
    kind, model_obj, _, _, _ = loaded

    pipeline = QuantFeaturePipeline(
        horizon=horizon,
        standardize=False,
        target_mode=target_mode,
        adj_type=adj_type,
    )
    feat_df = pipeline.build_feature_dataframe(bars, benchmark_bars=benchmark_df)
    if feat_df.is_empty():
        raise InvalidRequestError(f"Insufficient features to score {symbol} with {model_id}.")

    feat_matrix = feat_df.select(list(FEATURE_NAMES)).to_numpy().astype(np.float64)
    ts_col = feat_df.get_column("ts").to_list()
    scores_by_date: dict[str, float] = {}
    non_finite_skipped = 0

    for row_idx in range(feat_matrix.shape[0]):
        x_row = feat_matrix[row_idx : row_idx + 1]
        if not np.all(np.isfinite(x_row)):
            non_finite_skipped += 1
            continue
        as_of_raw = ts_col[row_idx]
        as_of_dt = (
            as_of_raw
            if isinstance(as_of_raw, datetime)
            else datetime.fromisoformat(str(as_of_raw).replace("Z", "+00:00"))
        )
        if as_of_dt.tzinfo is None:
            as_of_dt = as_of_dt.replace(tzinfo=UTC)
        date_str = as_of_dt.strftime("%Y-%m-%d")
        if kind == "adapter":
            pred = model_obj.predict_latest(x_row, as_of=as_of_dt, horizon=horizon)
        else:
            pred = model_obj.predict(
                x_row, as_of=as_of_dt, horizon=horizon, timeframe=Timeframe.D1
            )
        val = float(pred["point_estimate"])
        if math.isfinite(val):
            scores_by_date[date_str] = val
    meta = dict(pipeline.last_metadata)
    meta["non_finite_skipped"] = non_finite_skipped
    return scores_by_date, meta


def _parse_cutoff_date(raw: Any) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return None


__all__ = [
    "_a_share_limit_ratio",
    "_compute_signal_series",
    "_is_rebalance_day",
    "_lot_size",
    "_parse_cutoff_date",
    "_rolling_std_vectorized",
    "_rsi_vectorized",
    "_score_registered_model_sync",
    "_sma_vectorized",
]

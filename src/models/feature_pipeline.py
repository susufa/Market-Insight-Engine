"""
src/models/feature_pipeline.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified, strictly causal quantitative feature factory built on `MarketDatasetReader.read_panel()`
and Polars vectorized operations (`FEATURE_SCHEMA_VERSION = "0.6.5.v1"`).

Covers 5 interpretable factor families (29 features):
1. Multi-horizon Momentum & Return (`ret_1d/5d/10d/20d/60d`, `ma_dev_5/20/60`, `ma_slope_20`)
2. Volatility & Risk (`atr_norm_14`, `realized_vol_20`, `bb_pct_b`, `bb_width`)
3. Volume-Price & Liquidity (`vol_ratio_20`, `vwap_dev_20`, `obv_slope_10`, `vol_pulse_5`)
4. Oscillators & Price Action (`rsi_14_norm`, `macd_dif/dea/hist_norm`, `kdj_k/d_norm`,
   `drawdown_high_20/60`, `rebound_low_20`)
5. Relative Strength & Market Regime (`excess_ret_1d`, `excess_ret_20d`, `market_breadth_pct`)

Design invariants:
- Strictly point-in-time: ZERO backward fills, ZERO future shifts in features, ZERO global scalers.
- Scaling / imputation parameters fit ONLY inside each training fold and transform validation/test.
- Auto-matches market benchmark via `MarketProfile` with neutral `0.0` degradation if missing.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from math import sqrt
from typing import Any, Literal

import numpy as np
import polars as pl

from analysis.indicators.engine import IndicatorEngine
from core.entities import MarketBar
from core.interfaces.storage import MarketDatasetReader
from core.market_profile import get_market_profile, infer_listing_region
from models.artifact_security import compute_feature_schema_hash
from models.validation.leakage_guard import DataLeakageGuard

logger = logging.getLogger("QuantFeaturePipeline")

FEATURE_SCHEMA_VERSION = "0.6.5.v1"

FEATURE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "momentum": (
        "ret_1d",
        "ret_5d",
        "ret_10d",
        "ret_20d",
        "ret_60d",
        "ma_dev_5",
        "ma_dev_20",
        "ma_dev_60",
        "ma_slope_20",
    ),
    "volatility": (
        "atr_norm_14",
        "realized_vol_20",
        "bb_pct_b",
        "bb_width",
    ),
    "volume_liquidity": (
        "vol_ratio_20",
        "vwap_dev_20",
        "obv_slope_10",
        "vol_pulse_5",
    ),
    "oscillators_pattern": (
        "rsi_14_norm",
        "macd_dif_norm",
        "macd_dea_norm",
        "macd_hist_norm",
        "kdj_k_norm",
        "kdj_d_norm",
        "drawdown_high_20",
        "rebound_low_20",
        "drawdown_high_60",
    ),
    "regime_relative": (
        "excess_ret_1d",
        "excess_ret_20d",
        "market_breadth_pct",
    ),
}

FEATURE_NAMES: list[str] = [
    col
    for cat_cols in FEATURE_CATEGORIES.values()
    for col in cat_cols
]

FEATURE_SCHEMA_HASH: str = compute_feature_schema_hash(FEATURE_NAMES)

# Canonical benchmark symbol per region (`MarketProfile` aligned)
_REGION_BENCHMARK_SYMBOLS: dict[str, str] = {
    "CN": "000300.SH",
    "HK": "HSI.HK",
    "US": "SPX.US",
    "TW": "TWII.TW",
    "JP": "N225.JP",
    "KR": "KS11.KR",
}

_REGION_BENCHMARK_FALLBACKS: dict[str, tuple[str, ...]] = {
    "CN": ("000300.SH", "000001.SH"),
    "HK": ("HSI.HK",),
    "US": ("SPX.US", "NDX.US"),
    "TW": ("TWII.TW",),
    "JP": ("N225.JP", "TOPX.JP"),
    "KR": ("KS11.KR",),
}


def resolve_benchmark_for_symbol(symbol: str, region: str | None = None) -> tuple[str, ...]:
    """Return ordered benchmark candidates matching a symbol's listing `MarketProfile`."""
    reg = region or infer_listing_region(symbol)
    return _REGION_BENCHMARK_FALLBACKS.get(reg, (_REGION_BENCHMARK_SYMBOLS.get(reg, "000300.SH"),))


def _coerce_datetime_utc(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass
class CausalScalerState:
    """Fold-isolated standardization + zero-leakage median/neutral imputation state."""

    feature_names: list[str]
    medians: dict[str, float] = field(default_factory=dict)
    means: dict[str, float] = field(default_factory=dict)
    stds: dict[str, float] = field(default_factory=dict)
    fitted: bool = False

    def fit(self, X: np.ndarray) -> CausalScalerState:
        arr = np.asarray(X, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[0] == 0:
            raise ValueError("Cannot fit CausalScalerState on empty feature matrix.")
        if arr.shape[1] != len(self.feature_names):
            raise ValueError(
                f"Expected {len(self.feature_names)} columns, got {arr.shape[1]}."
            )
        medians: dict[str, float] = {}
        means: dict[str, float] = {}
        stds: dict[str, float] = {}
        imputed = arr.copy()
        for idx, name in enumerate(self.feature_names):
            col = arr[:, idx]
            finite = col[np.isfinite(col)]
            med = float(np.median(finite)) if len(finite) > 0 else 0.0
            medians[name] = med
            bad = ~np.isfinite(col)
            if bad.any():
                imputed[bad, idx] = med
            col_clean = imputed[:, idx]
            means[name] = float(np.mean(col_clean))
            std_val = float(np.std(col_clean, ddof=1)) if len(col_clean) > 1 else 1.0
            stds[name] = 1.0 if (not np.isfinite(std_val) or std_val < 1e-8) else std_val

        self.medians = medians
        self.means = means
        self.stds = stds
        self.fitted = True
        return self

    def transform(self, X: np.ndarray) -> np.ndarray:
        if not self.fitted:
            raise RuntimeError("CausalScalerState must be fitted inside training fold first.")
        arr = np.asarray(X, dtype=np.float64)
        if arr.shape[0] == 0:
            return arr
        out = arr.copy()
        for idx, name in enumerate(self.feature_names):
            col = out[:, idx]
            bad = ~np.isfinite(col)
            if bad.any():
                out[bad, idx] = self.medians.get(name, 0.0)
            out[:, idx] = (out[:, idx] - self.means[name]) / self.stds[name]
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "feature_names": list(self.feature_names),
            "medians": dict(self.medians),
            "means": dict(self.means),
            "stds": dict(self.stds),
            "fitted": self.fitted,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CausalScalerState:
        return cls(
            feature_names=list(payload.get("feature_names", FEATURE_NAMES)),
            medians={str(k): float(v) for k, v in payload.get("medians", {}).items()},
            means={str(k): float(v) for k, v in payload.get("means", {}).items()},
            stds={str(k): float(v) for k, v in payload.get("stds", {}).items()},
            fitted=bool(payload.get("fitted", True)),
        )


TargetMode = Literal["close_to_close", "open_to_open"]


def validate_target_mode(target_mode: str, horizon: int) -> TargetMode:
    """Validate label target mode (`close_to_close` default or `open_to_open` 1-day only)."""
    mode = str(target_mode or "close_to_close").strip().lower()
    if mode not in ("close_to_close", "open_to_open"):
        raise ValueError(f"Unsupported target_mode: {target_mode!r}")
    if mode == "open_to_open" and int(horizon) != 1:
        raise ValueError(
            "open_to_open target_mode is currently defined only for horizon=1 "
            f"(got horizon={horizon})."
        )
    return mode  # type: ignore[return-value]


def compute_target_columns_expr(horizon: int, target_mode: TargetMode) -> tuple[pl.Expr, pl.Expr]:
    """Return `(target_return_expr, label_end_ts_expr)` strictly scoped per symbol."""
    h = max(1, int(horizon))
    if target_mode == "open_to_open":
        if h != 1:
            raise ValueError("open_to_open target_mode supports horizon=1 only.")
        entry_open = pl.col("open").shift(-1).over("symbol")
        exit_open = pl.col("open").shift(-2).over("symbol")
        target_expr = (
            pl.when(entry_open > 0.0)
            .then((exit_open / entry_open) - 1.0)
            .otherwise(None)
            .alias("target_return")
        )
        end_ts_expr = pl.col("ts").shift(-2).over("symbol").alias("__label_end_ts")
        return target_expr, end_ts_expr
    target_expr = (
        pl.when(pl.col("close") > 0.0)
        .then((pl.col("close").shift(-h).over("symbol") / pl.col("close")) - 1.0)
        .otherwise(None)
        .alias("target_return")
    )
    end_ts_expr = pl.col("ts").shift(-h).over("symbol").alias("__label_end_ts")
    return target_expr, end_ts_expr


class QuantFeaturePipeline:
    """
    Point-in-time unified feature engineering pipeline built atop `MarketDatasetReader`.
    Supports single-symbol & multi-symbol panel inputs with zero lookahead leakage.
    """

    schema_version: str = FEATURE_SCHEMA_VERSION
    feature_names: list[str] = list(FEATURE_NAMES)
    schema_hash: str = FEATURE_SCHEMA_HASH

    def __init__(
        self,
        horizon: int = 5,
        *,
        standardize: bool = True,
        target_mode: TargetMode = "close_to_close",
        adj_type: str = "qfq",
    ) -> None:
        self.horizon = max(1, min(60, int(horizon)))
        self.target_mode: TargetMode = validate_target_mode(target_mode, self.horizon)
        self.adj_type: str = str(adj_type or "qfq").strip().lower()
        self.standardize = bool(standardize)
        self.engine = IndicatorEngine()
        self.scaler = CausalScalerState(feature_names=list(FEATURE_NAMES))
        self.last_metadata: dict[str, Any] = {}
        self.last_label_end_dates: list[datetime] = []
        self.last_non_finite_dropped: int = 0

    @staticmethod
    def _bars_to_panel(bars: Sequence[MarketBar] | pl.DataFrame) -> pl.DataFrame:
        if isinstance(bars, pl.DataFrame):
            if bars.is_empty():
                return pl.DataFrame(
                    schema={
                        "symbol": pl.String,
                        "ts": pl.Datetime("us", "UTC"),
                        "open": pl.Float64,
                        "high": pl.Float64,
                        "low": pl.Float64,
                        "close": pl.Float64,
                        "volume": pl.Float64,
                        "amount": pl.Float64,
                    }
                )
            df = bars.clone()
            if "symbol" not in df.columns:
                df = df.with_columns(pl.lit("UNKNOWN.CN").alias("symbol"))
            if "amount" not in df.columns:
                df = df.with_columns((pl.col("close") * pl.col("volume")).alias("amount"))
            ts_dtype = df.schema.get("ts")
            if ts_dtype == pl.String or isinstance(ts_dtype, pl.Utf8):
                df = df.with_columns(
                    pl.col("ts")
                    .str.strptime(pl.Datetime("us", "UTC"), strict=False)
                    .alias("ts")
                )
            elif isinstance(ts_dtype, pl.Datetime) and ts_dtype.time_zone is None:
                df = df.with_columns(pl.col("ts").dt.replace_time_zone("UTC"))
            elif isinstance(ts_dtype, pl.Datetime):
                df = df.with_columns(pl.col("ts").dt.convert_time_zone("UTC"))
            return df.sort(["symbol", "ts"])

        if not bars:
            return pl.DataFrame(
                schema={
                    "symbol": pl.String,
                    "ts": pl.Datetime("us", "UTC"),
                    "open": pl.Float64,
                    "high": pl.Float64,
                    "low": pl.Float64,
                    "close": pl.Float64,
                    "volume": pl.Float64,
                    "amount": pl.Float64,
                }
            )
        sorted_bars = sorted(bars, key=lambda b: (b.symbol, b.ts))
        return pl.DataFrame(
            {
                "symbol": [b.symbol for b in sorted_bars],
                "ts": [_coerce_datetime_utc(b.ts) for b in sorted_bars],
                "open": [float(b.open) for b in sorted_bars],
                "high": [float(b.high) for b in sorted_bars],
                "low": [float(b.low) for b in sorted_bars],
                "close": [float(b.close) for b in sorted_bars],
                "volume": [float(b.volume) for b in sorted_bars],
                "amount": [float(b.amount) for b in sorted_bars],
            }
        ).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))

    def _compute_single_symbol_features(
        self,
        sym_df: pl.DataFrame,
        bench_returns: pl.DataFrame | None,
        breadth_df: pl.DataFrame | None,
    ) -> pl.DataFrame:
        """
        Compute all 5 categories strictly causally (ONLY `<= T` rows used at timestamp T).
        """
        ordered = sym_df.sort("ts")
        ts_list = ordered["ts"].to_list()
        for i in range(len(ts_list) - 1):
            if ts_list[i] >= ts_list[i + 1]:
                raise ValueError(
                    "Duplicate or non-increasing timestamps detected in QuantFeaturePipeline."
                )

        df_ind = self.engine.compute_all(ordered)

        safe_close = pl.when(pl.col("close") > 1e-9).then(pl.col("close")).otherwise(1e-9)
        prev_close = pl.col("close").shift(1)
        signed_vol = (
            pl.when(pl.col("close") > prev_close)
            .then(pl.col("volume"))
            .when(pl.col("close") < prev_close)
            .then(-pl.col("volume"))
            .otherwise(0.0)
        )
        tp = (pl.col("high") + pl.col("low") + pl.col("close")) / 3.0
        vol_sum_20 = pl.col("volume").rolling_sum(window_size=20, min_samples=1)
        pv_sum_20 = (tp * pl.col("volume")).rolling_sum(window_size=20, min_samples=1)
        rolling_vwap_20 = (
            pl.when(vol_sum_20 > 1e-9).then(pv_sum_20 / vol_sum_20).otherwise(pl.col("close"))
        )
        vol_mean_5 = pl.col("volume").rolling_mean(window_size=5, min_samples=5)
        vol_mean_20 = pl.col("volume").rolling_mean(window_size=20, min_samples=20)
        vol_sum_10 = pl.col("volume").rolling_sum(window_size=10, min_samples=10)
        obv_delta_10 = signed_vol.rolling_sum(window_size=10, min_samples=10)
        bb_span = pl.col("boll_upper") - pl.col("boll_lower")
        high_20 = pl.col("high").rolling_max(window_size=20, min_samples=20)
        low_20 = pl.col("low").rolling_min(window_size=20, min_samples=20)
        high_60 = pl.col("high").rolling_max(window_size=60, min_samples=60)

        work = df_ind.with_columns(
            [
                # 1. Momentum & Return
                ((pl.col("close") / pl.col("close").shift(1)) - 1.0).alias("ret_1d"),
                ((pl.col("close") / pl.col("close").shift(5)) - 1.0).alias("ret_5d"),
                ((pl.col("close") / pl.col("close").shift(10)) - 1.0).alias("ret_10d"),
                ((pl.col("close") / pl.col("close").shift(20)) - 1.0).alias("ret_20d"),
                ((pl.col("close") / pl.col("close").shift(60)) - 1.0).alias("ret_60d"),
                ((pl.col("close") / pl.col("ma_5")) - 1.0).alias("ma_dev_5"),
                ((pl.col("close") / pl.col("ma_20")) - 1.0).alias("ma_dev_20"),
                ((pl.col("close") / pl.col("ma_60")) - 1.0).alias("ma_dev_60"),
                ((pl.col("ma_20") / pl.col("ma_20").shift(5)) - 1.0).alias("ma_slope_20"),
            ]
        ).with_columns(
            [
                # 2. Volatility & Risk
                (pl.col("atr_14") / safe_close).alias("atr_norm_14"),
                (
                    pl.col("ret_1d").rolling_std(window_size=20, min_samples=20)
                    * float(sqrt(252.0))
                ).alias("realized_vol_20"),
                (
                    pl.when(bb_span > 1e-9)
                    .then((pl.col("close") - pl.col("boll_lower")) / bb_span)
                    .otherwise(0.5)
                ).alias("bb_pct_b"),
                (
                    pl.when(pl.col("boll_mid") > 1e-9)
                    .then(bb_span / pl.col("boll_mid"))
                    .otherwise(0.0)
                ).alias("bb_width"),
                # 3. Volume-Price & Liquidity
                (
                    pl.when(vol_mean_20 > 1e-9)
                    .then(pl.col("volume") / vol_mean_20)
                    .otherwise(1.0)
                ).alias("vol_ratio_20"),
                (
                    pl.when(vol_sum_20 > 1e-9)
                    .then((pl.col("close") / rolling_vwap_20) - 1.0)
                    .otherwise(0.0)
                ).alias("vwap_dev_20"),
                (
                    pl.when(vol_sum_10 > 1e-9)
                    .then(obv_delta_10 / vol_sum_10)
                    .otherwise(0.0)
                ).alias("obv_slope_10"),
                (
                    pl.when(vol_mean_20 > 1e-9)
                    .then((vol_mean_5 / vol_mean_20) - 1.0)
                    .otherwise(0.0)
                ).alias("vol_pulse_5"),
                # 4. Oscillators & Price Action
                ((pl.col("rsi_14") - 50.0) / 50.0).alias("rsi_14_norm"),
                (pl.col("macd_dif") / safe_close).alias("macd_dif_norm"),
                (pl.col("macd_dea") / safe_close).alias("macd_dea_norm"),
                (pl.col("macd_hist") / safe_close).alias("macd_hist_norm"),
                ((pl.col("kdj_k") - 50.0) / 50.0).alias("kdj_k_norm"),
                ((pl.col("kdj_d") - 50.0) / 50.0).alias("kdj_d_norm"),
                ((pl.col("close") / high_20) - 1.0).alias("drawdown_high_20"),
                ((pl.col("close") / low_20) - 1.0).alias("rebound_low_20"),
                ((pl.col("close") / high_60) - 1.0).alias("drawdown_high_60"),
            ]
        )

        # 5. Relative strength & market regime (purely <= T backward join; neutral fallback 0.0)
        work = work.with_columns(pl.col("ts").dt.date().alias("__trade_date"))
        if bench_returns is not None and not bench_returns.is_empty():
            work = work.join(bench_returns, on="__trade_date", how="left").with_columns(
                [
                    pl.col("__bench_ret_1d").is_not_null().alias("__bench_cov"),
                    (pl.col("ret_1d") - pl.col("__bench_ret_1d").fill_null(0.0)).alias(
                        "excess_ret_1d"
                    ),
                    (pl.col("ret_20d") - pl.col("__bench_ret_20d").fill_null(0.0)).alias(
                        "excess_ret_20d"
                    ),
                ]
            ).drop(["__bench_ret_1d", "__bench_ret_20d"])
        else:
            work = work.with_columns(
                [
                    pl.lit(False).alias("__bench_cov"),
                    pl.col("ret_1d").alias("excess_ret_1d"),
                    pl.col("ret_20d").alias("excess_ret_20d"),
                ]
            )

        if breadth_df is not None and not breadth_df.is_empty():
            work = work.join(breadth_df, on="__trade_date", how="left").with_columns(
                [
                    pl.col("__breadth_pct").is_not_null().alias("__breadth_cov"),
                    pl.col("__breadth_pct").fill_null(0.0).alias("market_breadth_pct"),
                ]
            ).drop("__breadth_pct")
        else:
            work = work.with_columns(
                [
                    pl.lit(False).alias("__breadth_cov"),
                    pl.when(pl.col("close") > pl.col("ma_20"))
                    .then(1.0)
                    .otherwise(0.0)
                    .alias("market_breadth_pct"),
                ]
            )

        return work.drop("__trade_date")

    @staticmethod
    def _build_benchmark_lookup(
        benchmark_bars: Sequence[MarketBar] | pl.DataFrame | None,
    ) -> tuple[pl.DataFrame | None, bool]:
        """Compute strictly causal benchmark returns keyed by UTC trade date."""
        if benchmark_bars is None:
            return None, True
        bdf = QuantFeaturePipeline._bars_to_panel(benchmark_bars)
        if bdf.is_empty():
            return None, True
        bdf = bdf.sort("ts").unique(subset=["ts"], keep="last").sort("ts")
        if bdf.height < 2:
            return None, True
        out = bdf.with_columns(
            [
                pl.col("ts").dt.date().alias("__trade_date"),
                ((pl.col("close") / pl.col("close").shift(1)) - 1.0).alias("__bench_ret_1d"),
                ((pl.col("close") / pl.col("close").shift(20)) - 1.0).alias("__bench_ret_20d"),
            ]
        ).select(["__trade_date", "__bench_ret_1d", "__bench_ret_20d"])
        return out, False

    @staticmethod
    def _build_panel_breadth_lookup(panel_df: pl.DataFrame) -> pl.DataFrame | None:
        """Compute causal per-date market breadth (% of panel stocks above causal MA20)."""
        if panel_df.is_empty() or "symbol" not in panel_df.columns:
            return None
        unique_syms = panel_df["symbol"].n_unique()
        if unique_syms < 2:
            return None
        with_ma = (
            panel_df.sort(["symbol", "ts"])
            .with_columns(
                [
                    pl.col("ts").dt.date().alias("__trade_date"),
                    pl.col("close")
                    .rolling_mean(window_size=20, min_samples=20)
                    .over("symbol")
                    .alias("__sym_ma20"),
                ]
            )
            .filter(pl.col("__sym_ma20").is_not_null())
        )
        if with_ma.is_empty():
            return None
        return (
            with_ma.group_by("__trade_date")
            .agg(
                (pl.col("close") > pl.col("__sym_ma20")).cast(pl.Float64).mean().alias(
                    "__breadth_pct"
                )
            )
            .sort("__trade_date")
        )

    def build_feature_dataframe(
        self,
        bars: Sequence[MarketBar] | pl.DataFrame,
        *,
        benchmark_bars: Sequence[MarketBar] | pl.DataFrame | None = None,
        breadth_df: pl.DataFrame | None = None,
    ) -> pl.DataFrame:
        """
        Compute all 29 causal features for a single-symbol sequence or multi-symbol panel.
        """
        panel_df = self._bars_to_panel(bars)
        if panel_df.is_empty():
            self.last_metadata = {
                "schema_version": FEATURE_SCHEMA_VERSION,
                "schema_hash": FEATURE_SCHEMA_HASH,
                "feature_count": len(FEATURE_NAMES),
                "benchmark_fallback": True,
                "breadth_fallback": True,
            }
            return panel_df

        bench_lookup, bench_fallback = self._build_benchmark_lookup(benchmark_bars)
        effective_breadth = (
            breadth_df
            if breadth_df is not None
            else self._build_panel_breadth_lookup(panel_df)
        )
        breadth_fallback = effective_breadth is None

        frames: list[pl.DataFrame] = []
        for sym in panel_df["symbol"].unique(maintain_order=True).to_list():
            sym_df = panel_df.filter(pl.col("symbol") == sym)
            frames.append(
                self._compute_single_symbol_features(sym_df, bench_lookup, effective_breadth)
            )

        out_df = pl.concat(frames) if len(frames) > 1 else frames[0]
        DataLeakageGuard.assert_no_target_in_features(FEATURE_NAMES)

        total_rows = int(out_df.height)
        bench_cov_rows = (
            int(out_df["__bench_cov"].sum()) if "__bench_cov" in out_df.columns else 0
        )
        breadth_cov_rows = (
            int(out_df["__breadth_cov"].sum()) if "__breadth_cov" in out_df.columns else 0
        )
        drop_cols = [c for c in ("__bench_cov", "__breadth_cov") if c in out_df.columns]
        if drop_cols:
            out_df = out_df.drop(drop_cols)

        eff_bench_fallback = bool(bench_fallback or bench_cov_rows == 0)
        eff_breadth_fallback = bool(breadth_fallback or breadth_cov_rows == 0)
        self.last_metadata = {
            "schema_version": FEATURE_SCHEMA_VERSION,
            "schema_hash": FEATURE_SCHEMA_HASH,
            "feature_count": len(FEATURE_NAMES),
            "target_mode": self.target_mode,
            "adj_type": self.adj_type,
            "benchmark_fallback": eff_bench_fallback,
            "breadth_fallback": eff_breadth_fallback,
            "total_rows": total_rows,
            "benchmark_covered_rows": bench_cov_rows,
            "benchmark_coverage_ratio": (
                round(bench_cov_rows / total_rows, 4) if total_rows else 0.0
            ),
            "breadth_covered_rows": breadth_cov_rows,
            "breadth_coverage_ratio": (
                round(breadth_cov_rows / total_rows, 4) if total_rows else 0.0
            ),
        }
        return out_df

    def build_from_reader(
        self,
        reader: MarketDatasetReader,
        symbols: Sequence[str],
        *,
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        timeframe: str = "1d",
        adj_type: str = "qfq",
        region: str | None = None,
    ) -> pl.DataFrame:
        """
        Load panel OHLCV + matching `MarketProfile` benchmark via `MarketDatasetReader.read_panel()`
        and build point-in-time feature matrix cleanly (neutral 0.0 fallback if benchmark missing).
        """
        if not symbols:
            return self.build_feature_dataframe([])
        primary_sym = str(symbols[0]).upper().strip()
        reg = region or infer_listing_region(primary_sym)
        profile = get_market_profile(reg)
        panel_df = reader.read_panel(
            symbols=symbols,
            start_date=start_date,
            end_date=end_date,
            timeframe=timeframe,
            adj_type=adj_type,
        )
        bench_df: pl.DataFrame | None = None
        bench_used: str | None = None
        for cand in resolve_benchmark_for_symbol(primary_sym, region=profile.region):
            if cand in symbols and not panel_df.is_empty():
                cand_df = panel_df.filter(pl.col("symbol") == cand)
            else:
                cand_df = reader.read_panel(
                    symbols=[cand],
                    start_date=start_date,
                    end_date=end_date,
                    timeframe=timeframe,
                    adj_type="none",
                )
            if not cand_df.is_empty():
                bench_df = cand_df
                bench_used = cand
                break

        res = self.build_feature_dataframe(panel_df, benchmark_bars=bench_df)
        self.last_metadata["region"] = profile.region
        self.last_metadata["benchmark_symbol"] = bench_used
        return res

    def extract_training_dataset(
        self,
        bars: Sequence[MarketBar] | pl.DataFrame,
        *,
        benchmark_bars: Sequence[MarketBar] | pl.DataFrame | None = None,
        fit_scaler: bool = False,
    ) -> tuple[np.ndarray, np.ndarray, list[datetime], list[str]]:
        """
        Extract causal feature matrix `X` and separated forward-return target `y`
        for horizon `self.horizon`. Excludes warmup rows and trailing `horizon` rows.
        """
        df = self.build_feature_dataframe(bars, benchmark_bars=benchmark_bars)
        if df.is_empty():
            return np.empty((0, len(FEATURE_NAMES))), np.empty((0,)), [], list(FEATURE_NAMES)

        df_target_expr, end_ts_expr = compute_target_columns_expr(self.horizon, self.target_mode)
        df_target = df.with_columns([df_target_expr, end_ts_expr])
        clean_df = df_target.drop_nulls(subset=FEATURE_NAMES + ["target_return", "__label_end_ts"])
        if clean_df.height == 0:
            self.last_label_end_dates = []
            self.last_non_finite_dropped = 0
            return np.empty((0, len(FEATURE_NAMES))), np.empty((0,)), [], list(FEATURE_NAMES)

        X_raw = clean_df.select(FEATURE_NAMES).to_numpy().astype(np.float64)
        y = clean_df["target_return"].to_numpy().astype(np.float64)
        finite_mask = np.all(np.isfinite(X_raw), axis=1) & np.isfinite(y)
        dropped_non_finite = int(len(finite_mask) - int(np.sum(finite_mask)))
        self.last_non_finite_dropped = dropped_non_finite
        self.last_metadata["non_finite_dropped"] = dropped_non_finite
        X_raw = X_raw[finite_mask]
        y = y[finite_mask]
        ts_all = [_coerce_datetime_utc(t) for t in clean_df["ts"].to_list()]
        end_ts_all = [_coerce_datetime_utc(t) for t in clean_df["__label_end_ts"].to_list()]
        dates = [ts_all[idx] for idx, ok in enumerate(finite_mask) if ok]
        self.last_label_end_dates = [end_ts_all[idx] for idx, ok in enumerate(finite_mask) if ok]

        if len(dates) == 0:
            return np.empty((0, len(FEATURE_NAMES))), np.empty((0,)), [], list(FEATURE_NAMES)

        if self.standardize:
            if fit_scaler:
                self.scaler = CausalScalerState(feature_names=list(FEATURE_NAMES)).fit(X_raw)
                X_out = self.scaler.transform(X_raw)
            else:
                X_out = X_raw
        else:
            X_out = X_raw

        return X_out, y, dates, list(FEATURE_NAMES)

    def extract_inference_snapshot(
        self,
        bars: Sequence[MarketBar] | pl.DataFrame,
        *,
        benchmark_bars: Sequence[MarketBar] | pl.DataFrame | None = None,
        scaler: CausalScalerState | None = None,
    ) -> tuple[np.ndarray, datetime, list[str]]:
        """Extract latest causal feature row `X_T` (applying fold scaler if supplied)."""
        df = self.build_feature_dataframe(bars, benchmark_bars=benchmark_bars)
        clean_df = df.drop_nulls(subset=FEATURE_NAMES)
        if clean_df.height == 0:
            raise ValueError("Insufficient history to compute complete causal feature vector.")
        latest = clean_df.tail(1)
        X = latest.select(FEATURE_NAMES).to_numpy().astype(np.float64)
        eff_scaler = scaler or (self.scaler if self.scaler.fitted else None)
        if eff_scaler is not None:
            X = eff_scaler.transform(X)
        as_of = _coerce_datetime_utc(latest["ts"][0])
        return X, as_of, list(FEATURE_NAMES)

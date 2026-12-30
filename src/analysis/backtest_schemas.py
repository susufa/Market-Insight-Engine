"""
src/analysis/backtest_schemas.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Pydantic schemas and strategy template definitions extracted from `analysis.backtest`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from core.version import APP_VERSION
from models.feature_pipeline import TargetMode

StrategyTemplateId = Literal[
    "dual_ma",
    "bollinger_breakout",
    "rsi_mean_reversion",
    "ai_signal",
]
RebalanceFrequency = Literal["daily", "weekly", "monthly"]


class BacktestAllocationInput(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=24)
    weight: float = Field(default=1.0, gt=0.0, le=100.0)


class BacktestRunRequest(BaseModel):
    allocations: list[BacktestAllocationInput] = Field(..., min_length=1, max_length=20)
    template: StrategyTemplateId = "dual_ma"
    params: dict[str, Any] = Field(default_factory=dict)
    rebalance_freq: RebalanceFrequency = "daily"
    benchmark: str = Field(default="000300.SH", max_length=24)
    start_date: str | None = Field(default=None, max_length=16)
    end_date: str | None = Field(default=None, max_length=16)
    initial_capital: float = Field(default=100000.0, ge=1000.0, le=1e11)
    commission_bps: float = Field(default=3.0, ge=0.0, le=500.0)
    stamp_duty_bps: float = Field(default=5.0, ge=0.0, le=500.0)
    slippage_bps: float = Field(default=5.0, ge=0.0, le=500.0)
    a_share_constraints: bool = True
    enforce_lot_size: bool = True
    enforce_t_plus_1: bool = True
    is_st_symbols: list[str] = Field(default_factory=list)
    auto_select_model: bool = False
    evaluation_mode: Literal["out_of_sample", "in_sample_demo"] = "out_of_sample"
    target_mode: TargetMode = "close_to_close"
    adj_type: Literal["qfq", "hfq", "none"] = "qfq"
    years: int = Field(default=5, ge=1, le=20)


class BacktestTemplateParamSpec(BaseModel):
    name: str
    label_key: str
    type: Literal["int", "float", "string"]
    default: int | float | str
    min_value: float | None = None
    max_value: float | None = None


class BacktestTemplateSpec(BaseModel):
    template_id: StrategyTemplateId
    name_key: str
    description_key: str
    params: list[BacktestTemplateParamSpec]


class BacktestEquityPoint(BaseModel):
    trade_date: str
    portfolio_nav: float
    portfolio_equity: float
    drawdown_pct: float
    benchmark_nav: float | None = None
    cash_weight_pct: float = 0.0


class BacktestTradeRecord(BaseModel):
    trade_date: str
    symbol: str
    side: Literal["BUY", "SELL", "DEFER"]
    quantity: float
    price: float
    gross_amount: float
    fee: float
    slippage_cost: float
    status: Literal[
        "FILLED",
        "PARTIAL_FILL",
        "BLOCKED_LIMIT_UP",
        "BLOCKED_LIMIT_DOWN",
        "BLOCKED_T_PLUS_1",
        "DEFERRED_SUSPENDED",
        "REJECTED_NO_PRICE",
    ]
    reason: str = ""


class BacktestMetricsSummary(BaseModel):
    total_return_pct: float
    cagr_pct: float
    annualized_volatility_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    sortino_computable: bool = True
    sortino_note: str = ""
    max_drawdown_pct: float
    max_drawdown_peak_date: str
    max_drawdown_trough_date: str
    calmar_ratio: float
    win_rate_pct: float
    profit_factor: float
    turnover_pct: float
    total_fees: float
    trade_count: int
    blocked_trade_count: int
    open_positions_count: int = 0
    benchmark_return_pct: float | None = None
    excess_return_pct: float | None = None
    buy_and_hold_return_pct: float | None = None


class BacktestRunResponse(BaseModel):
    run_id: str = ""
    engine_version: str = APP_VERSION
    template: StrategyTemplateId
    rebalance_freq: RebalanceFrequency
    benchmark: str
    currency: str = "CNY"
    target_mode: TargetMode = "close_to_close"
    evaluation_mode: Literal["out_of_sample", "in_sample_demo"] = "out_of_sample"
    adj_type: str = "qfq"
    write_epoch: int = 0
    data_snapshot_sha256: str = ""
    basket: list[BacktestAllocationInput] = Field(default_factory=list)
    params_used: dict[str, Any] = Field(default_factory=dict)
    weights_used: dict[str, float] = Field(default_factory=dict)
    model_provenance: list[dict[str, Any]] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    start_date: str = ""
    end_date: str = ""
    initial_capital: float
    final_equity: float
    a_share_constraints: bool = True
    metrics: BacktestMetricsSummary
    equity_curve: list[BacktestEquityPoint] = Field(default_factory=list)
    trades: list[BacktestTradeRecord] = Field(default_factory=list)


def get_backtest_templates() -> list[BacktestTemplateSpec]:
    """Return built-in vectorized strategy template definitions & parameter specs."""
    return [
        BacktestTemplateSpec(
            template_id="dual_ma",
            name_key="backtestTemplateDualMa",
            description_key="backtestTemplateDualMaDesc",
            params=[
                BacktestTemplateParamSpec(
                    name="fast_window",
                    label_key="backtestParamFastWindow",
                    type="int",
                    default=10,
                    min_value=2,
                    max_value=120,
                ),
                BacktestTemplateParamSpec(
                    name="slow_window",
                    label_key="backtestParamSlowWindow",
                    type="int",
                    default=30,
                    min_value=5,
                    max_value=250,
                ),
            ],
        ),
        BacktestTemplateSpec(
            template_id="bollinger_breakout",
            name_key="backtestTemplateBollinger",
            description_key="backtestTemplateBollingerDesc",
            params=[
                BacktestTemplateParamSpec(
                    name="window",
                    label_key="backtestParamWindow",
                    type="int",
                    default=20,
                    min_value=5,
                    max_value=120,
                ),
                BacktestTemplateParamSpec(
                    name="num_std",
                    label_key="backtestParamNumStd",
                    type="float",
                    default=2.0,
                    min_value=0.5,
                    max_value=4.0,
                ),
            ],
        ),
        BacktestTemplateSpec(
            template_id="rsi_mean_reversion",
            name_key="backtestTemplateRsi",
            description_key="backtestTemplateRsiDesc",
            params=[
                BacktestTemplateParamSpec(
                    name="period",
                    label_key="backtestParamRsiPeriod",
                    type="int",
                    default=14,
                    min_value=3,
                    max_value=60,
                ),
                BacktestTemplateParamSpec(
                    name="oversold",
                    label_key="backtestParamRsiOversold",
                    type="float",
                    default=30.0,
                    min_value=5.0,
                    max_value=49.0,
                ),
                BacktestTemplateParamSpec(
                    name="overbought",
                    label_key="backtestParamRsiOverbought",
                    type="float",
                    default=70.0,
                    min_value=51.0,
                    max_value=95.0,
                ),
            ],
        ),
        BacktestTemplateSpec(
            template_id="ai_signal",
            name_key="backtestTemplateAiSignal",
            description_key="backtestTemplateAiSignalDesc",
            params=[
                BacktestTemplateParamSpec(
                    name="horizon",
                    label_key="backtestParamHorizon",
                    type="int",
                    default=5,
                    min_value=1,
                    max_value=60,
                ),
                BacktestTemplateParamSpec(
                    name="buy_threshold_pct",
                    label_key="backtestParamBuyThreshold",
                    type="float",
                    default=0.5,
                    min_value=-5.0,
                    max_value=20.0,
                ),
                BacktestTemplateParamSpec(
                    name="sell_threshold_pct",
                    label_key="backtestParamSellThreshold",
                    type="float",
                    default=-0.5,
                    min_value=-20.0,
                    max_value=5.0,
                ),
                BacktestTemplateParamSpec(
                    name="model_id",
                    label_key="backtestParamModelId",
                    type="string",
                    default="",
                ),
            ],
        ),
    ]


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
]

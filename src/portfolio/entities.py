"""
src/portfolio/entities.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Strict `decimal.Decimal` financial domain models and quantization helpers for the
local private portfolio ledger (`0.7.5`).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.exceptions import InvalidRequestError

CurrencyCode = Literal["CNY", "USD", "HKD", "TWD", "JPY", "KRW"]
TradeType = Literal["BUY", "SELL", "DIVIDEND", "CASH_IN", "CASH_OUT"]
CostMethod = Literal["weighted_avg", "fifo"]

SUPPORTED_CURRENCIES: frozenset[str] = frozenset({"CNY", "USD", "HKD", "TWD", "JPY", "KRW"})
SUPPORTED_COST_METHODS: frozenset[str] = frozenset({"weighted_avg", "fifo"})

_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")


def parse_decimal(
    raw: Decimal | str | int | float | None,
    *,
    field_name: str = "value",
    default: Decimal | None = None,
    allow_negative: bool = False,
    allow_zero: bool = True,
) -> Decimal:
    """Parse strict finite `Decimal` without IEEE-754 intermediate float drift."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if default is not None:
            return default
        raise InvalidRequestError(f"{field_name} is required.")
    try:
        dec = raw if isinstance(raw, Decimal) else Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise InvalidRequestError(f"Invalid decimal format for {field_name}: {raw!r}") from exc
    if not dec.is_finite():
        raise InvalidRequestError(f"Non-finite decimal is rejected for {field_name}.")
    if not allow_negative and dec < Decimal("0"):
        raise InvalidRequestError(f"{field_name} must be non-negative.")
    if not allow_zero and dec == Decimal("0"):
        raise InvalidRequestError(f"{field_name} must be greater than zero.")
    return dec


def fmt_money(val: Decimal) -> str:
    """Format monetary value cleanly to 2 decimal places (`ROUND_HALF_UP`)."""
    q = val.quantize(_Q2, rounding=ROUND_HALF_UP)
    return "0.00" if q == Decimal("-0.00") else format(q, "f")


def fmt_price(val: Decimal) -> str:
    """Format unit cost/price with up to 4 decimal places trimming redundant trailing zeros."""
    q = val.quantize(_Q4, rounding=ROUND_HALF_UP)
    if q == Decimal("0"):
        return "0"
    s = format(q, "f").rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def fmt_qty(val: Decimal) -> str:
    """Format share quantities cleanly with zero trailing float artifacts."""
    q = val.quantize(_Q6, rounding=ROUND_HALF_UP)
    if q == Decimal("0"):
        return "0"
    s = format(q, "f").rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def normalize_currency(raw: str | None, *, default: CurrencyCode = "CNY") -> CurrencyCode:
    clean = str(raw or default).strip().upper()
    if clean not in SUPPORTED_CURRENCIES:
        raise InvalidRequestError(
            f"Unsupported currency '{clean}'. Expected one of {sorted(SUPPORTED_CURRENCIES)}."
        )
    return clean  # type: ignore[return-value]


class PortfolioAccountCreateRequest(BaseModel):
    """Create a private local capital account."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=80)
    base_currency: CurrencyCode = "CNY"
    initial_cash: str | int | float | Decimal = "0"
    cost_method: CostMethod = "weighted_avg"
    notes: str = Field(default="", max_length=400)

    @field_validator("base_currency", mode="before")
    @classmethod
    def _val_cur(cls, v: Any) -> str:
        return normalize_currency(str(v) if v is not None else None)


class PortfolioAccountUpdateRequest(BaseModel):
    """Partial update request for a private local capital account."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=80)
    base_currency: CurrencyCode | None = None
    initial_cash: str | int | float | Decimal | None = None
    cost_method: CostMethod | None = None
    notes: str | None = Field(default=None, max_length=400)

    @field_validator("base_currency", mode="before")
    @classmethod
    def _val_cur(cls, v: Any) -> str | None:
        if v is None:
            return None
        return normalize_currency(str(v))


class PortfolioAccountView(BaseModel):
    """Persisted private local portfolio account view."""

    account_id: str
    name: str
    base_currency: CurrencyCode
    initial_cash: str
    available_cash: str
    cost_method: CostMethod = "weighted_avg"
    notes: str = ""
    created_at: str
    updated_at: str


class PortfolioTradeCreateRequest(BaseModel):
    """Create a ledger trade/dividend/cash event (`BUY|SELL|DIVIDEND|CASH_IN|CASH_OUT`)."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(..., min_length=1, max_length=64)
    trade_type: TradeType
    symbol: str = Field(default="", max_length=32)
    currency: CurrencyCode | None = None
    price: str | int | float | Decimal = "0"
    quantity: str | int | float | Decimal = "0"
    fee: str | int | float | Decimal = "0"
    fx_rate_override: str | int | float | Decimal | None = None
    trade_date: str = Field(..., min_length=10, max_length=10)
    notes: str = Field(default="", max_length=400)

    @field_validator("trade_type", mode="before")
    @classmethod
    def _val_tt(cls, v: Any) -> str:
        up = str(v or "").strip().upper()
        if up not in ("BUY", "SELL", "DIVIDEND", "CASH_IN", "CASH_OUT"):
            raise ValueError(f"Unsupported trade_type: {up}")
        return up


class PortfolioTradeUpdateRequest(BaseModel):
    """Update an existing ledger event (automatically triggers full chronological recompute)."""

    model_config = ConfigDict(extra="forbid")

    trade_type: TradeType | None = None
    symbol: str | None = Field(default=None, max_length=32)
    currency: CurrencyCode | None = None
    price: str | int | float | Decimal | None = None
    quantity: str | int | float | Decimal | None = None
    fee: str | int | float | Decimal | None = None
    fx_rate_override: str | int | float | Decimal | None = None
    clear_fx_override: bool = False
    trade_date: str | None = Field(default=None, min_length=10, max_length=10)
    notes: str | None = Field(default=None, max_length=400)


class PortfolioTradeView(BaseModel):
    """Persisted portfolio trade/cash ledger record."""

    trade_id: str
    account_id: str
    trade_type: TradeType
    symbol: str
    currency: CurrencyCode
    price: str
    quantity: str
    fee: str
    fx_rate_override: str | None = None
    trade_date: str
    notes: str = ""
    created_at: str
    updated_at: str


class PortfolioPositionView(BaseModel):
    """Evaluated position holding in native currency & base-currency consolidated equivalent."""

    account_id: str | None = None
    symbol: str
    name: str = ""
    currency: CurrencyCode
    region: str
    sector: str = "Other"
    quantity: str
    avg_cost: str
    latest_price: str
    daily_change: str = "0.00"
    today_estimated_pnl_base: str = "0.00"
    market_value: str
    market_value_base: str
    unrealized_pnl: str
    unrealized_pnl_base: str
    unrealized_pnl_pct: str
    realized_pnl: str
    weight_pct: str
    take_profit_price: str | None = None
    stop_loss_price: str | None = None
    price_source: str = "market"
    updated_at: str = ""


class MaxSinglePositionInfo(BaseModel):
    """Largest single holding concentration callout."""

    symbol: str
    market_value_base: str
    weight_pct: str


class AllocationSlice(BaseModel):
    """Exposure bucket slice for market region, currency, or sector."""

    key: str
    value_base: str
    weight_pct: str
    count: int = 0


class AccountMiniSummary(BaseModel):
    """Compact per-account summary embedded in `PortfolioSummaryResponse`."""

    account_id: str
    name: str
    base_currency: CurrencyCode
    available_cash: str
    available_cash_base: str
    market_value_base: str
    total_assets_base: str
    position_ratio_pct: str
    positions_count: int
    cost_method: CostMethod = "weighted_avg"


class PortfolioRiskConfigView(BaseModel):
    """Persisted local portfolio concentration soft-alert thresholds."""

    max_single_weight_pct: str = "30.00"
    max_sector_weight_pct: str = "50.00"
    updated_at: str = ""


class PortfolioRiskConfigUpdateRequest(BaseModel):
    """Update request for concentration soft-alert thresholds (`5%`..`100%`)."""

    model_config = ConfigDict(extra="forbid")

    max_single_weight_pct: str | int | float | Decimal
    max_sector_weight_pct: str | int | float | Decimal


class PortfolioPriceAlertUpsertRequest(BaseModel):
    """Set or update optional take-profit / stop-loss reference prices for a holding."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(..., min_length=1, max_length=64)
    take_profit_price: str | int | float | Decimal | None = None
    stop_loss_price: str | int | float | Decimal | None = None
    notes: str = Field(default="", max_length=300)


class PortfolioPriceAlertView(BaseModel):
    """Persisted soft take-profit / stop-loss reference price alert."""

    account_id: str
    symbol: str
    take_profit_price: str | None = None
    stop_loss_price: str | None = None
    notes: str = ""
    updated_at: str = ""


RiskAlertType = Literal[
    "single_stock_concentration",
    "sector_concentration",
    "take_profit_reached",
    "stop_loss_reached",
]


class PortfolioRiskAlertItem(BaseModel):
    """Real-time Decimal soft risk alert emitted on portfolio summary valuation."""

    alert_type: RiskAlertType
    severity: Literal["warning", "info", "opportunity"] = "warning"
    symbol: str | None = None
    account_id: str | None = None
    sector: str | None = None
    actual_value: str
    threshold_value: str
    message: str


class PortfolioHealthBriefRequest(BaseModel):
    """Request parameters for AI portfolio health brief generation (`0.7.6`)."""

    model_config = ConfigDict(extra="forbid")

    account_id: str | None = Field(default=None, max_length=64)
    base_currency: CurrencyCode | None = None
    hours: int = Field(default=24, ge=1, le=168)
    force: bool = False
    language: Literal["zh-CN", "zh-TW", "en-US"] = "zh-CN"

    @field_validator("base_currency", mode="before")
    @classmethod
    def _val_base_cur(cls, v: Any) -> str | None:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return normalize_currency(str(v))


class PortfolioHoldingBriefCard(BaseModel):
    """Per-holding 3D snapshot (position + quant forecast + 24h news + AI takeaway)."""

    symbol: str
    name: str = ""
    weight_pct: str
    unrealized_pnl_pct: str
    forecast_direction: Literal["bullish", "bearish", "neutral", "no_forecast_data"] = (
        "no_forecast_data"
    )
    forecast_summary: str = ""
    news_count_24h: int = 0
    top_news_title: str | None = None
    news_sentiment: str | None = None
    news_importance: str | None = None
    reaction_regime: str | None = None
    takeaway: str = ""
    risk_flags: list[str] = Field(default_factory=list)


class PortfolioHealthBriefResponse(BaseModel):
    """Structured AI portfolio health diagnosis with mandatory compliance disclaimer."""

    brief_id: str
    scope: Literal["account", "consolidated"]
    account_id: str | None = None
    base_currency: CurrencyCode = "CNY"
    position_ratio_pct: str = "0.00"
    positions_count: int = 0
    headline: str
    health_level: Literal["healthy", "caution", "high_risk"] = "healthy"
    position_diagnosis: str
    holding_cards: list[PortfolioHoldingBriefCard] = Field(default_factory=list)
    risk_highlights: list[str] = Field(default_factory=list)
    model_provider: str = ""
    model_name: str = ""
    used_fallback: bool = False
    failover_reason: str | None = None
    primary_model_provider: str | None = None
    primary_model_name: str | None = None
    cached: bool = False
    tokens_used: int = 0
    generated_at: str
    compliance_disclaimer: str


class PortfolioSummaryResponse(BaseModel):
    """Consolidated or single-account portfolio valuation & risk exposure summary."""

    scope: Literal["account", "consolidated"]
    account_id: str | None = None
    base_currency: CurrencyCode
    accounts_count: int
    positions_count: int
    trades_count: int
    total_assets: str
    total_market_value: str
    available_cash: str
    position_ratio_pct: str
    today_estimated_pnl: str
    today_estimated_pnl_pct: str
    total_unrealized_pnl: str
    total_unrealized_pnl_pct: str
    total_realized_pnl: str
    total_dividend_income: str
    max_single_position: MaxSinglePositionInfo | None = None
    positions: list[PortfolioPositionView] = Field(default_factory=list)
    market_allocation: list[AllocationSlice] = Field(default_factory=list)
    currency_allocation: list[AllocationSlice] = Field(default_factory=list)
    sector_allocation: list[AllocationSlice] = Field(default_factory=list)
    accounts: list[AccountMiniSummary] = Field(default_factory=list)
    risk_config: PortfolioRiskConfigView = Field(default_factory=PortfolioRiskConfigView)
    price_alerts: list[PortfolioPriceAlertView] = Field(default_factory=list)
    risk_alerts: list[PortfolioRiskAlertItem] = Field(default_factory=list)
    fx_as_of: str = ""
    fx_source: str = ""
    fx_rates_per_usd: dict[str, str] = Field(default_factory=dict)


class AccountCostMethodUpdateRequest(BaseModel):
    """Switch portfolio cost-basis accounting method (`weighted_avg` | `fifo`)."""

    cost_method: CostMethod


class PortfolioNavPoint(BaseModel):
    """Single daily point on the portfolio NAV and drawdown time-series."""

    trade_date: str
    total_equity: float
    cash_balance: float
    market_value: float
    net_cash_flow: float
    twr_nav: float
    twr_return_pct: float
    drawdown_pct: float
    benchmark_nav: float | None = None
    benchmark_return_pct: float | None = None


class PortfolioAttributionSlice(BaseModel):
    """Exposure breakdown slice by currency or sector."""

    label: str
    market_value_base: str
    weight_pct: float
    unrealized_pnl_base: str


class PortfolioNavResponse(BaseModel):
    """Historical NAV curve, TWR/MWR metrics, benchmark overlay, and attribution."""

    account_id: str
    account_name: str
    base_currency: CurrencyCode
    cost_method: CostMethod = "weighted_avg"
    benchmark: str = "NONE"
    start_date: str = ""
    end_date: str = ""
    write_epoch: int = 0
    cache_hit: bool = False
    twr_total_return_pct: float = 0.0
    mwr_annualized_pct: float | None = None
    max_drawdown_pct: float = 0.0
    max_drawdown_peak_date: str = ""
    max_drawdown_trough_date: str = ""
    benchmark_total_return_pct: float | None = None
    excess_return_pct: float | None = None
    current_equity_base: str = "0.00"
    net_invested_base: str = "0.00"
    realized_pnl_base: str = "0.00"
    unrealized_pnl_base: str = "0.00"
    series: list[PortfolioNavPoint] = Field(default_factory=list)
    currency_exposure: list[PortfolioAttributionSlice] = Field(default_factory=list)
    sector_exposure: list[PortfolioAttributionSlice] = Field(default_factory=list)
    fx_as_of: str = ""
    fx_source: str = ""
    fx_estimated: bool = False
    twr_method: str = "subperiod_flow_adjusted"


class RebalanceTargetInput(BaseModel):
    """Target weight allocation for a single symbol in rebalance preview."""

    symbol: str = Field(..., min_length=1, max_length=24)
    target_weight_pct: float = Field(..., ge=0.0, le=100.0)


class PortfolioRebalanceRequest(BaseModel):
    """Input payload for target-weight rebalance and optional DCA preview."""

    targets: list[RebalanceTargetInput] = Field(..., min_length=1, max_length=100)
    cash_delta: str | int | float | Decimal = "0"
    fee_rate_bps: float = Field(default=3.0, ge=0.0, le=500.0)
    min_fee: float = Field(default=5.0, ge=0.0, le=500.0)
    enforce_lot_size: bool = True
    dca_periods: int = Field(default=1, ge=1, le=60)


class RebalanceOrderSuggestion(BaseModel):
    """Calculated suggested trade order with board-lot rounding & fee estimate."""

    symbol: str
    currency: CurrencyCode
    latest_price: str
    current_qty: str
    current_weight_pct: float
    target_weight_pct: float
    post_trade_weight_pct: float
    action: Literal["BUY", "SELL", "HOLD"]
    raw_delta_qty: str
    suggested_qty: str
    lot_size: int
    estimated_amount_local: str
    estimated_amount_base: str
    estimated_fee_base: str
    dca_qty_per_period: str


class PortfolioRebalanceResponse(BaseModel):
    """Rebalance & DCA calculation result."""

    account_id: str
    base_currency: CurrencyCode
    current_equity_base: str
    cash_delta_base: str
    projected_equity_base: str
    projected_cash_base: str
    target_weight_sum_pct: float
    total_estimated_fee_base: str
    dca_periods: int = 1
    orders: list[RebalanceOrderSuggestion] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

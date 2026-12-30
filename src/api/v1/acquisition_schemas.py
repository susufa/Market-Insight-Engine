"""
src/api/v1/acquisition_schemas.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Shared Pydantic request/response schemas and symbol/date resolvers for acquisition APIs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.security import parse_iso_date, validate_date_range, validate_symbol

PoolName = Literal[
    "hs300",
    "zz500",
    "cyb50",
    "hk_core",
    "us_tech",
    "tw_core",
    "jp_core",
    "kr_core",
    "global_indices",
    "watchlist",
]

_DEFAULT_POOL_MEMBERS: dict[str, list[str]] = {
    "hs300": [
        "600519.SH", "601318.SH", "600036.SH", "600900.SH", "601166.SH",
        "000333.SZ", "000858.SZ", "002594.SZ", "300750.SZ", "601899.SH",
    ],
    "zz500": [
        "000001.SZ", "000002.SZ", "002230.SZ", "600030.SH",
        "600276.SH", "600585.SH", "600887.SH", "002415.SZ",
    ],
    "cyb50": [
        "300750.SZ", "300059.SZ", "300015.SZ", "300124.SZ",
        "300274.SZ", "300760.SZ", "300308.SZ", "300122.SZ",
    ],
    "hk_core": [
        "00700.HK", "09988.HK", "03690.HK", "01810.HK", "09618.HK", "09999.HK",
        "00981.HK", "01211.HK", "00388.HK", "01299.HK", "HSI.HK", "HSTECH.HK",
    ],
    "us_tech": [
        "AAPL.US", "NVDA.US", "MSFT.US", "AMZN.US", "TSLA.US", "GOOGL.US",
        "META.US", "AVGO.US", "BABA.US", "PDD.US", "JD.US", "BIDU.US",
    ],
    "tw_core": [
        "2330.TW", "2454.TW", "2317.TW", "2308.TW", "2881.TW",
        "2303.TW", "3711.TW", "0050.TW", "TWII.TW",
    ],
    "jp_core": [
        "7203.T", "6758.T", "7974.T", "9984.T", "8035.T",
        "6861.T", "9983.T", "8306.T", "N225.JP",
    ],
    "kr_core": [
        "005930.KS", "000660.KS", "005380.KS", "035420.KS",
        "373220.KS", "000270.KS", "247540.KQ", "KS11.KR",
    ],
    "global_indices": [
        "000001.SH", "399001.SZ", "HSI.HK", "SPX.US", "NDX.US", "DJI.US",
    ],
}

_PRESET_DAYS: dict[str, int] = {
    "3m": 92,
    "1y": 365,
    "3y": 1095,
    "5y": 1825,
}

_ALLOWED_TASK_STATUSES = frozenset(
    {"PENDING", "RUNNING", "PAUSED", "SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}
)

_TERMINAL_TASK_STATUSES = frozenset(
    {"SUCCESS", "FAILED", "CANCELLED", "PARTIAL_SUCCESS", "INTERRUPTED", "PAUSED"}
)


class BaseAcquisitionTargetRequest(BaseModel):
    """Shared target symbol, scope, timeframe, and date-window fields."""

    symbols: list[str] = Field(default_factory=list, max_length=10000)
    scope: Literal["symbols", "watchlist", "pool", "all"] = "symbols"
    pool_name: PoolName | None = None
    timeframe: str = Field("1d")
    date_mode: Literal["smart_incremental", "all_history", "preset", "custom"] = "smart_incremental"
    preset_range: Literal["3m", "1y", "3y", "5y"] | None = None
    start_date: str | None = None
    end_date: str | None = None


class PreflightRequest(BaseAcquisitionTargetRequest):
    """Dry-run acquisition volume & lane estimation payload."""


class PreflightResponse(BaseModel):
    scope: str
    date_mode: str
    timeframe: str
    resolved_symbol_count: int
    symbols_needing_update: int
    already_up_to_date_count: int
    estimated_batches: int
    recommended_lane: Literal["fast_snapshot", "slow_history_lane", "standard"]
    estimated_minutes: float
    start_date: str
    end_date: str
    sample_symbols: list[str]
    resolved_symbols: list[str] = Field(default_factory=list)


class AcquisitionPoolsResponse(BaseModel):
    pools: dict[str, list[str]]
    counts: dict[str, int]


class CreateTaskRequest(BaseAcquisitionTargetRequest):
    """Async acquisition task creation payload (defaults to `date_mode='custom'`)."""

    date_mode: Literal["smart_incremental", "all_history", "preset", "custom"] = Field(
        "custom", description="Date range resolution mode"
    )
    provider_preference: str | None = Field(
        "auto", description="Preferred provider ID ('auto', 'akshare', 'baostock', 'yahoo', 'mock')"
    )
    force_refresh: bool = Field(False, description="Whether to overwrite existing local data")
    task_type: Literal["acquisition", "training", "evaluation", "backtest"] = Field(
        "acquisition", description="Workflow task type tag"
    )
    compute_device: Literal["cpu", "gpu", "auto"] = Field(
        "auto", description="Compute device affinity tag"
    )


class TaskCreatedResponse(BaseModel):
    task_id: str
    status: str
    symbols_count: int
    created_at: str


class TaskCancelResponse(BaseModel):
    task_id: str
    status: str
    message: str


async def _resolve_target_symbols(
    storage: Any,
    scope: str,
    raw_symbols: list[str],
    pool_name: str | None,
) -> list[str]:
    """Resolve canonical symbols from explicit list, watchlist, pool, or ALL catalog."""
    if scope == "watchlist" or (scope == "pool" and pool_name == "watchlist"):
        wl = await storage.sqlite.list_watchlist()
        syms = [validate_symbol(str(item["symbol"])) for item in wl]
        return list(dict.fromkeys(syms))

    if scope == "pool":
        pname = (pool_name or "hs300").lower()
        rows = await storage.sqlite.list_sector_symbols(pname)
        if rows:
            return list(dict.fromkeys(validate_symbol(str(r)) for r in rows))
        fallback = _DEFAULT_POOL_MEMBERS.get(pname, _DEFAULT_POOL_MEMBERS["hs300"])
        return [validate_symbol(s) for s in fallback]

    if scope == "all":
        all_secs = await storage.sqlite.list_all_securities()
        if all_secs:
            return [validate_symbol(str(s["symbol"])) for s in all_secs]
        return [validate_symbol(s) for s in raw_symbols]

    return list(dict.fromkeys(validate_symbol(s) for s in raw_symbols))


def _resolve_date_window(
    date_mode: str,
    preset_range: str | None,
    start_date: str | None,
    end_date: str | None,
    max_history_range_days: int,
) -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    end_dt = parse_iso_date(end_date, field_name="end_date") if end_date else now

    if date_mode == "all_history":
        start_dt = (
            parse_iso_date(start_date, field_name="start_date")
            if start_date
            else datetime(1990, 12, 19, tzinfo=UTC)
        )
        max_days = max(max_history_range_days, 15000)
    elif date_mode == "preset":
        days = _PRESET_DAYS.get((preset_range or "1y").lower(), 365)
        start_dt = (
            parse_iso_date(start_date, field_name="start_date")
            if start_date
            else (end_dt - timedelta(days=days))
        )
        max_days = max(max_history_range_days, 3660)
    elif date_mode == "smart_incremental":
        start_dt = (
            parse_iso_date(start_date, field_name="start_date")
            if start_date
            else (end_dt - timedelta(days=365))
        )
        max_days = max_history_range_days
    else:
        start_dt = (
            parse_iso_date(start_date, field_name="start_date")
            if start_date
            else datetime(now.year - 1, 1, 1, tzinfo=UTC)
        )
        max_days = max_history_range_days

    return validate_date_range(start_dt, end_dt, max_days=max_days)

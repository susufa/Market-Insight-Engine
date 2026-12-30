"""
src/api/v1/fundamentals.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
REST endpoints for fundamental valuation snapshots, offline 3Y/5Y PE & PB
historical percentiles, and index/ETF constituent diffs (`v0.9.11`).
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from acquisition.fundamentals import (
    build_fundamentals_payload,
    refresh_symbol_fundamentals,
)
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from core.audit_log import record_audit_event
from core.security import validate_symbol

router = APIRouter(
    prefix="/fundamentals",
    tags=["Fundamentals"],
    dependencies=[Depends(require_auth)],
)


class ValuationPercentileItem(BaseModel):
    metric: Literal["pe_ttm", "pb"]
    window_days: int
    current_value: float | None = None
    percentile: float | None = None
    min_value: float | None = None
    median_value: float | None = None
    max_value: float | None = None
    band: Literal["undervalued", "fair", "elevated"] | None = None
    status_reason: Literal[
        "ok",
        "negative_earnings",
        "negative_book_value",
        "missing_metric",
        "insufficient_history",
    ]
    sample_count: int = 0


class FundamentalsSnapshotPayload(BaseModel):
    symbol: str
    as_of_date: str
    pe_ttm: float | None = None
    pb: float | None = None
    ps_ttm: float | None = None
    dividend_yield: float | None = None
    roe: float | None = None
    revenue_yoy: float | None = None
    net_income_yoy: float | None = None
    market_cap: float | None = None
    float_market_cap: float | None = None
    eps_ttm: float | None = None
    bvps: float | None = None
    currency: str = "CNY"
    source: str = "offline"
    updated_at: str | None = None


class FundamentalsResponse(BaseModel):
    symbol: str
    has_snapshot: bool
    currency: str
    snapshot: FundamentalsSnapshotPayload | None = None
    percentiles: dict[str, ValuationPercentileItem] = Field(default_factory=dict)
    constituents_effective_date: str | None = None
    constituents_count: int = 0


class IndexConstituentItem(BaseModel):
    index_symbol: str | None = None
    constituent_symbol: str
    constituent_name: str = ""
    weight_pct: float | None = None
    effective_date: str | None = None
    change_type: Literal["added", "removed", "held"] = "held"
    source: str = "offline"


class ConstituentsResponse(BaseModel):
    symbol: str
    effective_date: str | None = None
    total: int = 0
    items: list[IndexConstituentItem] = Field(default_factory=list)


@router.get(
    "/{symbol}",
    response_model=FundamentalsResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_symbol_fundamentals(symbol: str) -> FundamentalsResponse:
    """Return cached fundamentals snapshot and offline 3Y/5Y PE/PB percentiles."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    payload = await build_fundamentals_payload(storage, clean_symbol)
    return FundamentalsResponse.model_validate(payload)


@router.post(
    "/{symbol}/refresh",
    response_model=FundamentalsResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def post_refresh_symbol_fundamentals(
    symbol: str,
    request: Request,
) -> FundamentalsResponse:
    """Trigger best-effort fundamentals refresh with safe offline fallback."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    payload = await refresh_symbol_fundamentals(storage, clean_symbol)
    client_ip = request.client.host if request.client and request.client.host else ""
    ua = request.headers.get("user-agent", "")
    await record_audit_event(
        storage.sqlite,
        action="fundamentals.refresh",
        target=clean_symbol,
        actor_ip=client_ip,
        client_info=ua,
        status="success",
        detail={"has_snapshot": bool(payload.get("has_snapshot"))},
    )
    return FundamentalsResponse.model_validate(payload)


@router.get(
    "/{symbol}/constituents",
    response_model=ConstituentsResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_symbol_constituents(symbol: str) -> ConstituentsResponse:
    """Return latest index/ETF constituents snapshot with diff status."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    eff_date, items = await storage.sqlite.list_index_constituents(clean_symbol)
    validated: list[dict[str, Any]] = []
    for item in items:
        chg = str(item.get("change_type") or "held")
        if chg not in ("added", "removed", "held"):
            chg = "held"
        validated.append({**item, "change_type": chg})
    return ConstituentsResponse(
        symbol=clean_symbol,
        effective_date=eff_date,
        total=len(validated),
        items=[IndexConstituentItem.model_validate(it) for it in validated],
    )

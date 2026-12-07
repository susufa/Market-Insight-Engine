"""
src/api/v1/portfolio.py
~~~~~~~~~~~~~~~~~~~~~~~
Local-only private portfolio ledger REST endpoints (`0.7.5`).

Privacy & security guarantees:
- All capital accounts, trade events, and positions persist exclusively inside local SQLite V9.
- Never transmits portfolio contents externally and never writes holdings/trades to logs.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse

from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from core.exceptions import InvalidRequestError
from portfolio.engine import PortfolioLedgerEngine
from portfolio.entities import (
    CurrencyCode,
    PortfolioAccountCreateRequest,
    PortfolioAccountUpdateRequest,
    PortfolioAccountView,
    PortfolioHealthBriefRequest,
    PortfolioHealthBriefResponse,
    PortfolioPriceAlertUpsertRequest,
    PortfolioPriceAlertView,
    PortfolioRiskConfigUpdateRequest,
    PortfolioRiskConfigView,
    PortfolioSummaryResponse,
    PortfolioTradeCreateRequest,
    PortfolioTradeUpdateRequest,
    PortfolioTradeView,
    normalize_currency,
)
from portfolio.health_brief import PortfolioHealthBriefEngine

router = APIRouter(
    prefix="/portfolio",
    tags=["Local Private Portfolio"],
    dependencies=[Depends(require_read_auth_if_configured)],
)


async def get_portfolio_engine() -> PortfolioLedgerEngine:
    """Resolve `PortfolioLedgerEngine` bound to active local CompositeStorageEngine."""
    storage = await get_storage()
    return PortfolioLedgerEngine(storage)


# ── Accounts CRUD ───────────────────────────────────────────────────────── #


@router.get(
    "/accounts",
    response_model=list[PortfolioAccountView],
    dependencies=[Depends(rate_limit_read)],
)
async def list_portfolio_accounts(
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> list[PortfolioAccountView]:
    """List all local private capital accounts."""
    return await engine.list_accounts()


@router.post(
    "/accounts",
    response_model=PortfolioAccountView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def create_portfolio_account(
    body: PortfolioAccountCreateRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioAccountView:
    """Create a new local private capital account."""
    return await engine.create_account(body)


@router.put(
    "/accounts/{account_id}",
    response_model=PortfolioAccountView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_portfolio_account(
    account_id: str,
    body: PortfolioAccountUpdateRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioAccountView:
    """Update account properties / initial cash and trigger ledger recomputation."""
    res = await engine.update_account(account_id, body)
    if res is None:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    return res


@router.delete(
    "/accounts/{account_id}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_portfolio_account(
    account_id: str,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> dict[str, Any]:
    """Delete a local account and cascade-remove its trades & positions."""
    deleted = await engine.delete_account(account_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    return {"deleted": True, "account_id": account_id}


# ── Trades CRUD ─────────────────────────────────────────────────────────── #


@router.get(
    "/trades",
    response_model=list[PortfolioTradeView],
    dependencies=[Depends(rate_limit_read)],
)
async def list_portfolio_trades(
    account_id: str | None = Query(default=None, max_length=64),
    symbol: str | None = Query(default=None, max_length=32),
    trade_type: str | None = Query(default=None, max_length=16),
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> list[PortfolioTradeView]:
    """Query recorded local trade/dividend/cash events."""
    return await engine.list_trades(
        account_id=account_id,
        symbol=symbol,
        trade_type=trade_type,
    )


@router.post(
    "/trades",
    response_model=PortfolioTradeView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def create_portfolio_trade(
    body: PortfolioTradeCreateRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioTradeView:
    """Record a BUY/SELL/DIVIDEND/CASH_IN/CASH_OUT event and recompute ledger chronologically."""
    return await engine.create_trade(body)


@router.put(
    "/trades/{trade_id}",
    response_model=PortfolioTradeView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_portfolio_trade(
    trade_id: str,
    body: PortfolioTradeUpdateRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioTradeView:
    """Edit an existing trade event and trigger chronological full-account recompute."""
    res = await engine.update_trade(trade_id, body)
    if res is None:
        raise HTTPException(status_code=404, detail=f"Trade '{trade_id}' not found.")
    return res


@router.delete(
    "/trades/{trade_id}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_portfolio_trade(
    trade_id: str,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> dict[str, Any]:
    """Delete a trade event cleanly if remaining sequence remains consistent."""
    deleted = await engine.delete_trade(trade_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Trade '{trade_id}' not found.")
    return {"deleted": True, "trade_id": trade_id}


# ── Valuation Summary & Export ──────────────────────────────────────────── #


@router.get(
    "/summary",
    response_model=PortfolioSummaryResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_portfolio_summary(
    account_id: str | None = Query(default=None, max_length=64),
    base_currency: str | None = Query(default=None, max_length=8),
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioSummaryResponse:
    """Return single-account or cross-account consolidated Decimal valuation summary."""
    target_cur: CurrencyCode | None = (
        normalize_currency(base_currency) if base_currency else None
    )
    return await engine.get_summary(account_id=account_id, base_currency=target_cur)


@router.get(
    "/export",
    dependencies=[Depends(rate_limit_read)],
)
async def export_portfolio_ledger(
    account_id: str | None = Query(default=None, max_length=64),
    format: Literal["csv", "json"] = Query(default="json"),
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PlainTextResponse:
    """Download complete local private ledger backup as CSV (UTF-8 BOM) or JSON."""
    if format not in ("csv", "json"):
        raise InvalidRequestError("Export format must be 'csv' or 'json'.")
    body = await engine.export_ledger(account_id=account_id, fmt=format)
    media_type = "text/csv; charset=utf-8" if format == "csv" else "application/json; charset=utf-8"
    ext = "csv" if format == "csv" else "json"
    return PlainTextResponse(
        content=body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="mie_portfolio_backup.{ext}"',
        },
    )


# ── Risk Config, Per-Symbol Price Alerts & AI Health Brief (0.7.6) ──────── #


@router.get(
    "/risk-config",
    response_model=PortfolioRiskConfigView,
    dependencies=[Depends(rate_limit_read)],
)
async def get_portfolio_risk_config(
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioRiskConfigView:
    """Return persisted local single-stock and sector concentration soft-alert thresholds."""
    return await engine.get_risk_config()


@router.put(
    "/risk-config",
    response_model=PortfolioRiskConfigView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_portfolio_risk_config(
    body: PortfolioRiskConfigUpdateRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioRiskConfigView:
    """Update local concentration soft-alert thresholds (`5%`..`100%`)."""
    return await engine.update_risk_config(body)


@router.put(
    "/alerts/{symbol}",
    response_model=PortfolioPriceAlertView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def upsert_portfolio_price_alert(
    symbol: str,
    body: PortfolioPriceAlertUpsertRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioPriceAlertView:
    """Set or clear optional local take-profit / stop-loss reference prices for `symbol`."""
    return await engine.upsert_price_alert(symbol, body)


@router.delete(
    "/alerts/{symbol}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_portfolio_price_alert(
    symbol: str,
    account_id: str = Query(..., min_length=1, max_length=64),
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> dict[str, Any]:
    """Delete persisted soft take-profit / stop-loss alert for `(account_id, symbol)`."""
    deleted = await engine.delete_price_alert(account_id=account_id, symbol=symbol)
    return {"deleted": deleted, "account_id": account_id, "symbol": symbol}


@router.post(
    "/health-brief",
    response_model=PortfolioHealthBriefResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def create_portfolio_health_brief(
    body: PortfolioHealthBriefRequest | None = None,
) -> PortfolioHealthBriefResponse:
    """Synthesize AI portfolio health brief across local holdings, forecasts, and 24h news."""
    req = body or PortfolioHealthBriefRequest()
    storage = await get_storage()
    return await PortfolioHealthBriefEngine().generate_brief(
        storage=storage,
        account_id=req.account_id,
        base_currency=req.base_currency,
        hours=req.hours,
        force=req.force,
        language=req.language,
    )

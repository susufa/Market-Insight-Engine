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
from pydantic import BaseModel, Field

from api.auth import require_auth  # noqa: F401
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from core.exceptions import InvalidRequestError
from portfolio.engine import PortfolioLedgerEngine
from portfolio.entities import (
    AccountCostMethodUpdateRequest,
    CostMethod,
    CurrencyCode,
    PortfolioAccountCreateRequest,
    PortfolioAccountUpdateRequest,
    PortfolioAccountView,
    PortfolioHealthBriefRequest,
    PortfolioHealthBriefResponse,
    PortfolioNavResponse,
    PortfolioPriceAlertUpsertRequest,
    PortfolioPriceAlertView,
    PortfolioRebalanceRequest,
    PortfolioRebalanceResponse,
    PortfolioRiskConfigUpdateRequest,
    PortfolioRiskConfigView,
    PortfolioSummaryResponse,
    PortfolioTradeCreateRequest,
    PortfolioTradeUpdateRequest,
    PortfolioTradeView,
    normalize_currency,
)
from portfolio.health_brief import PortfolioHealthBriefEngine
from portfolio.importer import (
    detect_field_mapping,
    parse_tabular_content,
    preview_or_commit_trade_import,
)
from portfolio.nav import compute_portfolio_nav, compute_rebalance_plan
from portfolio.paper_journal import PaperTradingJournal

router = APIRouter(
    prefix="/portfolio",
    tags=["Local Private Portfolio"],
    dependencies=[Depends(require_auth)],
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


@router.get(
    "/accounts/{account_id}/nav",
    response_model=PortfolioNavResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_portfolio_account_nav(
    account_id: str,
    cost_method: CostMethod | None = Query(
        default=None, description="Optional override: 'weighted_avg' or 'fifo'"
    ),
    benchmark: str = Query(
        default="NONE",
        description="Benchmark index overlay ('NONE', '000300.SH', '000001.SH', 'SPX.US')",
    ),
    start_date: str | None = Query(default=None, description="Optional start date YYYY-MM-DD"),
    end_date: str | None = Query(default=None, description="Optional end date YYYY-MM-DD"),
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioNavResponse:
    """Compute or retrieve cached historical NAV curve, TWR/MWR, drawdown & attribution."""
    storage = await get_storage()
    return await compute_portfolio_nav(
        storage,
        engine,
        account_id=account_id,
        cost_method=cost_method,
        benchmark=benchmark,
        start_date=start_date,
        end_date=end_date,
    )


@router.patch(
    "/accounts/{account_id}/cost-method",
    response_model=PortfolioAccountView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_portfolio_account_cost_method(
    account_id: str,
    body: AccountCostMethodUpdateRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioAccountView:
    """Switch cost-basis accounting (`weighted_avg` | `fifo`) and recompute account ledger."""
    updated = await engine.update_cost_method(account_id, body.cost_method)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found.")
    return updated


@router.post(
    "/accounts/{account_id}/rebalance",
    response_model=PortfolioRebalanceResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def preview_portfolio_rebalance(
    account_id: str,
    body: PortfolioRebalanceRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> PortfolioRebalanceResponse:
    """Compute target-weight rebalance trades with lot rounding, fees & optional DCA split."""
    storage = await get_storage()
    return await compute_rebalance_plan(
        storage,
        engine,
        account_id=account_id,
        request=body,
    )


class TradeImportParseRequest(BaseModel):
    filename: str = Field(default="trades.csv", max_length=120)
    csv_text: str | None = Field(default=None, max_length=5_000_000)
    file_base64: str | None = Field(default=None, max_length=5_000_000)


class TradeImportExecuteRequest(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=64)
    mapping: dict[str, str] = Field(default_factory=dict)
    rows: list[dict[str, str]] = Field(default_factory=list, max_length=2000)
    sort_order: Literal["asc", "desc"] = "asc"
    expected_preview_revision: str | None = Field(default=None, max_length=64)
    allow_partial: bool = False


@router.post(
    "/trades/import/parse",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def parse_trade_import_file(body: TradeImportParseRequest) -> dict[str, Any]:
    """Parse uploaded CSV or base64 XLSX broker statement and suggest field mappings."""
    headers, rows = parse_tabular_content(
        filename=body.filename,
        csv_text=body.csv_text,
        file_base64=body.file_base64,
    )
    return {
        "headers": headers,
        "suggested_mapping": detect_field_mapping(headers),
        "total_rows": len(rows),
        "truncated": False,
        "rows": rows,
    }


@router.post(
    "/trades/import/preview",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def preview_trade_import(
    body: TradeImportExecuteRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> dict[str, Any]:
    """Validate, deduplicate, and dry-run replay trades with Decimal precision."""
    return await preview_or_commit_trade_import(
        engine,
        account_id=body.account_id,
        rows=body.rows,
        mapping=body.mapping,
        commit=False,
        sort_order=body.sort_order,
        expected_preview_revision=body.expected_preview_revision,
        allow_partial=body.allow_partial,
    )


@router.post(
    "/trades/import/commit",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def commit_trade_import(
    body: TradeImportExecuteRequest,
    engine: PortfolioLedgerEngine = Depends(get_portfolio_engine),
) -> dict[str, Any]:
    """Atomically commit validated trades under a single account lock and SQLite transaction."""
    return await preview_or_commit_trade_import(
        engine,
        account_id=body.account_id,
        rows=body.rows,
        mapping=body.mapping,
        commit=True,
        sort_order=body.sort_order,
        expected_preview_revision=body.expected_preview_revision,
        allow_partial=body.allow_partial,
    )


# ── Append-Only Forward Paper Trading Journal (v0.11.3 · SIMULATION ONLY) ─ #


class PaperSignalCreateRequest(BaseModel):
    strategy_version: str = Field(..., min_length=1, max_length=128)
    symbol: str = Field(..., min_length=1, max_length=32)
    signal_date: str = Field(..., min_length=10, max_length=16)
    data_digest: str = Field(..., min_length=1, max_length=128)
    target_weight: float = Field(..., ge=-2.0, le=2.0)
    params: dict[str, Any] = Field(default_factory=dict)
    model_id: str | None = Field(default=None, max_length=128)
    planned_entry_date: str | None = Field(default=None, max_length=16)
    planned_exit_date: str | None = Field(default=None, max_length=16)


class PaperFillCreateRequest(BaseModel):
    signal_id: str = Field(..., min_length=1, max_length=128)
    idempotency_key: str = Field(..., min_length=1, max_length=128)
    trade_date: str = Field(..., min_length=10, max_length=16)
    side: Literal["BUY", "SELL"]
    quantity: float = Field(..., gt=0.0)
    price: float = Field(..., gt=0.0)
    fee: float = Field(default=0.0, ge=0.0)
    status: Literal["FILLED", "MISSED", "REJECTED"] = "FILLED"
    reason: str = Field(default="", max_length=500)


class PaperUnfreezeRequest(BaseModel):
    strategy_version: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., min_length=1, max_length=500)
    reviewed_by: str = Field(default="operator", max_length=64)


@router.get("/paper/state", dependencies=[Depends(rate_limit_read)])
async def get_paper_journal_state(
    strategy_version: str = Query(..., min_length=1, max_length=128),
) -> dict[str, Any]:
    storage = await get_storage()
    journal = PaperTradingJournal(storage)
    state = await journal.get_state(strategy_version)
    positions = await journal.replay_positions(strategy_version)
    return {**state, "positions": positions, "is_simulation": True}


@router.get("/paper/signals", dependencies=[Depends(rate_limit_read)])
async def list_paper_signals(
    strategy_version: str | None = Query(default=None, max_length=128),
    symbol: str | None = Query(default=None, max_length=32),
    status: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=500, ge=1, le=5000),
) -> dict[str, Any]:
    storage = await get_storage()
    rows = await storage.sqlite.list_paper_signals(
        strategy_version=strategy_version, symbol=symbol, status=status, limit=limit
    )
    return {"is_simulation": True, "signals": rows}


@router.post("/paper/signals", dependencies=[Depends(rate_limit_write), Depends(require_auth)])
async def create_paper_signal(body: PaperSignalCreateRequest) -> dict[str, Any]:
    storage = await get_storage()
    journal = PaperTradingJournal(storage)
    row, created = await journal.record_signal(**body.model_dump())
    return {"is_simulation": True, "created": created, "signal": row}


@router.get("/paper/fills", dependencies=[Depends(rate_limit_read)])
async def list_paper_fills(
    strategy_version: str | None = Query(default=None, max_length=128),
    symbol: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=1000, ge=1, le=10000),
) -> dict[str, Any]:
    storage = await get_storage()
    rows = await storage.sqlite.list_paper_fills(
        strategy_version=strategy_version, symbol=symbol, limit=limit
    )
    return {"is_simulation": True, "fills": rows}


@router.post("/paper/fills", dependencies=[Depends(rate_limit_write), Depends(require_auth)])
async def create_paper_fill(body: PaperFillCreateRequest) -> dict[str, Any]:
    storage = await get_storage()
    journal = PaperTradingJournal(storage)
    row, created = await journal.record_fill(**body.model_dump())
    return {"is_simulation": True, "created": created, "fill": row}


@router.post("/paper/unfreeze", dependencies=[Depends(rate_limit_write), Depends(require_auth)])
async def unfreeze_paper_strategy(body: PaperUnfreezeRequest) -> dict[str, Any]:
    storage = await get_storage()
    journal = PaperTradingJournal(storage)
    state = await journal.unfreeze_strategy(
        strategy_version=body.strategy_version,
        reason=body.reason,
        reviewed_by=body.reviewed_by,
    )
    return state

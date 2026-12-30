"""
src/api/v1/market_watchlist.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Watchlist CRUD (batched quote enrichment via `get_securities_batch`),
TopBar global indices config & summary, and broadcast-hub SSE market stream.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from api.auth import require_auth
from api.market_stream_hub import get_market_stream_hub as get_market_stream_hub
from api.rate_limit import rate_limit_write
from api.v1.market_common import (
    _facade_settings,
    resolve_symbol_market_meta,
)
from api.v1.market_common import _facade_storage as _facade_storage
from api.v1.market_stream import router as _market_stream_router
from api.v1.market_stream import stream_market_updates as stream_market_updates
from core.entities import Timeframe
from core.exceptions import InvalidRequestError, NotFoundError
from core.market_profile import (
    check_index_price_plausibility,
    is_index_symbol,
    to_exchange_trade_date,
)
from core.security import restrict_local_owner_acl, validate_symbol
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)

router = APIRouter()


class WatchlistItemResponse(BaseModel):
    symbol: str
    name: str = ""
    market: str = ""
    note: str = ""
    group_name: str = "observation"
    sort_order: int = 0
    created_at: str
    updated_at: str
    region: str | None = None
    currency: str | None = None
    last_price: float | None = None
    pct_change: float | None = None
    last_trade_date: str | None = None
    has_data: bool = False


class WatchlistListResponse(BaseModel):
    total: int
    items: list[WatchlistItemResponse]
    groups: list[str] = Field(default_factory=lambda: ["observation", "core", "sector"])


class WatchlistUpsertRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=64)
    note: str = Field("", max_length=200)
    group_name: str = Field("observation", max_length=40)
    sort_order: int = Field(0, ge=-10000, le=100000)


class WatchlistPatchRequest(BaseModel):
    note: str | None = Field(default=None, max_length=200)
    group_name: str | None = Field(default=None, max_length=40)
    sort_order: int | None = Field(default=None, ge=-10000, le=100000)


class WatchlistReorderItem(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=64)
    sort_order: int = Field(..., ge=-10000, le=100000)
    group_name: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=200)


class WatchlistReorderRequest(BaseModel):
    items: list[WatchlistReorderItem] = Field(..., min_length=1, max_length=500)


class WatchlistReorderResponse(BaseModel):
    updated: int


class WatchlistDeleteResponse(BaseModel):
    deleted: bool
    symbol: str


_MAX_WATCHLIST_ITEMS = 500


async def _batch_fetch_securities(storage: Any, symbols: list[str]) -> dict[str, Any]:
    """Use `get_securities_batch` when available; fall back gracefully on mocks."""
    sqlite = getattr(storage, "sqlite", None)
    batch_fn = getattr(sqlite, "get_securities_batch", None)
    if callable(batch_fn):
        return dict(await batch_fn(symbols))
    out: dict[str, Any] = {}
    for sym in dict.fromkeys(symbols):
        sec = await storage.get_security(sym)
        if sec is not None:
            out[sym.upper()] = sec
    return out


@router.get("/watchlist", response_model=WatchlistListResponse)
async def list_watchlist(
    include_quotes: bool = Query(
        default=False,
        description="Include local D1 last_price, pct_change, region, currency, and trade date.",
    ),
    group_name: str | None = Query(
        default=None,
        max_length=40,
        description="Optional watchlist group filter.",
    ),
) -> WatchlistListResponse:
    """Return user's persisted watchlist symbols ordered by sort_order and symbol."""
    storage = await _facade_storage()
    raw_group = group_name if isinstance(group_name, str) else None
    clean_group = raw_group.strip() if raw_group and raw_group.strip() else None
    rows = (
        await storage.sqlite.list_watchlist(group_name=clean_group)
        if clean_group
        else await storage.sqlite.list_watchlist()
    )
    groups = (
        await storage.sqlite.list_watchlist_groups()
        if hasattr(storage.sqlite, "list_watchlist_groups")
        else ["observation", "core", "sector"]
    )
    if not include_quotes or not rows:
        items = [WatchlistItemResponse(**row) for row in rows]
        return WatchlistListResponse(total=len(items), items=items, groups=groups)

    capped_rows = rows[:_MAX_WATCHLIST_ITEMS]
    epoch_cache = getattr(storage, "epoch_cache", None)
    write_epoch = int(getattr(storage, "write_epoch", 0))
    wl_sig = hashlib.sha256(
        "|".join(
            (
                f"{r['symbol']}:{r.get('sort_order', 0)}:"
                f"{r.get('group_name', 'observation')}:{r.get('note', '')}"
            )
            for r in capped_rows
        ).encode("utf-8")
    ).hexdigest()[:16]
    if epoch_cache is not None:
        hit_wl, cached_wl = epoch_cache.get(write_epoch, "watchlist_quotes", wl_sig)
        if hit_wl and isinstance(cached_wl, WatchlistListResponse):
            return cached_wl.model_copy(update={"groups": groups})

    end_utc = datetime.now(UTC) + timedelta(days=1)
    capped_syms = [str(r["symbol"]) for r in capped_rows]
    sec_map = await _batch_fetch_securities(storage, capped_syms)

    tails_map: dict[str, Any] = {}
    if hasattr(storage, "aread_tail_batch"):
        tails_map = await storage.aread_tail_batch(
            capped_syms,
            Timeframe.D1,
            2,
            columns=("symbol", "ts", "close"),
            end=end_utc,
        )
    else:
        lookback_start = datetime(2010, 1, 1, tzinfo=UTC)
        for sym in capped_syms:
            try:
                tails_map[sym] = await storage.read_bars(
                    symbol=sym, timeframe=Timeframe.D1, start=lookback_start, end=end_utc
                )
            except Exception as exc:
                logger.warning("Watchlist bar lookup failed for %s: %s", sym, exc, exc_info=True)

    items = []
    for row in capped_rows:
        sym = str(row["symbol"])
        sec = sec_map.get(sym.upper())
        region, _profile, _ex, currency = resolve_symbol_market_meta(
            sym, sec, market_hint=str(row.get("market") or "") or None
        )
        last_price: float | None = None
        pct_change: float | None = None
        last_trade_date: str | None = None
        has_data = False
        raw_df = tails_map.get(sym)
        if raw_df is not None and not raw_df.is_empty():
            tail_rows = raw_df.tail(2).to_dicts()
            latest = tail_rows[-1]
            last_price = float(latest["close"])
            last_trade_date = to_exchange_trade_date(latest["ts"], region)
            has_data = True
            if len(tail_rows) >= 2:
                prev_close = float(tail_rows[-2]["close"])
                if prev_close > 0:
                    pct_change = round(((last_price - prev_close) / prev_close) * 100.0, 2)
        items.append(
            WatchlistItemResponse(
                **row,
                region=region,
                currency=currency,
                last_price=last_price,
                pct_change=pct_change,
                last_trade_date=last_trade_date,
                has_data=has_data,
            )
        )

    resp = WatchlistListResponse(total=len(items), items=items, groups=groups)
    if epoch_cache is not None:
        epoch_cache.set(write_epoch, "watchlist_quotes", wl_sig, resp)
    return resp


@router.post(
    "/watchlist",
    response_model=WatchlistItemResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def upsert_watchlist(req: WatchlistUpsertRequest) -> WatchlistItemResponse:
    """Idempotently add or update a symbol in the user's watchlist."""
    clean_symbol = validate_symbol(req.symbol)
    storage = await _facade_storage()
    existing = await storage.sqlite.get_watchlist_item(clean_symbol)
    if existing is None and await storage.sqlite.count_watchlist() >= _MAX_WATCHLIST_ITEMS:
        raise InvalidRequestError(
            f"Watchlist maximum capacity ({_MAX_WATCHLIST_ITEMS} symbols) reached."
        )
    item = await storage.sqlite.upsert_watchlist_item(
        symbol=clean_symbol,
        note=req.note.strip(),
        sort_order=req.sort_order,
        group_name=req.group_name.strip() or "observation",
    )
    return WatchlistItemResponse(**item)


@router.patch(
    "/watchlist/{symbol}",
    response_model=WatchlistItemResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def patch_watchlist(symbol: str, req: WatchlistPatchRequest) -> WatchlistItemResponse:
    """Update note, group_name, or sort_order for an existing watchlist symbol."""
    clean_symbol = validate_symbol(symbol)
    storage = await _facade_storage()
    item = await storage.sqlite.update_watchlist_item_fields(
        clean_symbol,
        note=req.note,
        group_name=req.group_name,
        sort_order=req.sort_order,
    )
    if item is None:
        raise NotFoundError("WatchlistItem", clean_symbol)
    return WatchlistItemResponse(**item)


@router.post(
    "/watchlist/reorder",
    response_model=WatchlistReorderResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def reorder_watchlist(req: WatchlistReorderRequest) -> WatchlistReorderResponse:
    """Batch update watchlist sort order, group assignment, or inline notes atomically."""
    storage = await _facade_storage()
    updated = await storage.sqlite.reorder_watchlist_items(
        [it.model_dump() for it in req.items]
    )
    return WatchlistReorderResponse(updated=updated)


@router.delete(
    "/watchlist/{symbol}",
    response_model=WatchlistDeleteResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_watchlist(symbol: str) -> WatchlistDeleteResponse:
    """Remove a symbol from the watchlist or return 404 if not present."""
    clean_symbol = validate_symbol(symbol)
    storage = await _facade_storage()
    removed = await storage.sqlite.delete_watchlist_item(clean_symbol)
    if not removed:
        raise NotFoundError("WatchlistItem", clean_symbol)
    return WatchlistDeleteResponse(deleted=True, symbol=clean_symbol)


MIN_TOPBAR_INDICES = 0
MAX_TOPBAR_INDICES = 20

DEFAULT_TOPBAR_INDICES: tuple[str, ...] = (
    "000001.SH",
    "SPX.US",
)

CANDIDATE_GLOBAL_INDICES: tuple[dict[str, str], ...] = (
    {
        "symbol": "000001.SH", "name_zh_cn": "上证指数", "name_zh_tw": "上證指數",
        "name_en": "SSE Comp", "region": "CN",
    },
    {
        "symbol": "399001.SZ", "name_zh_cn": "深证成指", "name_zh_tw": "深證成指",
        "name_en": "SZSE Comp", "region": "CN",
    },
    {
        "symbol": "000300.SH", "name_zh_cn": "沪深300", "name_zh_tw": "滬深300",
        "name_en": "CSI 300", "region": "CN",
    },
    {
        "symbol": "399006.SZ", "name_zh_cn": "创业板指", "name_zh_tw": "創業板指",
        "name_en": "ChiNext", "region": "CN",
    },
    {
        "symbol": "HSI.HK", "name_zh_cn": "恒生指数", "name_zh_tw": "恆生指數",
        "name_en": "Hang Seng", "region": "HK",
    },
    {
        "symbol": "HSTECH.HK", "name_zh_cn": "恒生科技", "name_zh_tw": "恆生科技",
        "name_en": "HS TECH", "region": "HK",
    },
    {
        "symbol": "SPX.US", "name_zh_cn": "标普500", "name_zh_tw": "標普500",
        "name_en": "S&P 500", "region": "US",
    },
    {
        "symbol": "NDX.US", "name_zh_cn": "纳斯达克100", "name_zh_tw": "納斯達克100",
        "name_en": "Nasdaq 100", "region": "US",
    },
    {
        "symbol": "DJI.US", "name_zh_cn": "道琼斯工业", "name_zh_tw": "道瓊斯工業",
        "name_en": "Dow Jones", "region": "US",
    },
    {
        "symbol": "IXIC.US", "name_zh_cn": "纳斯达克综合", "name_zh_tw": "納斯達克綜合",
        "name_en": "Nasdaq Comp", "region": "US",
    },
    {
        "symbol": "TWII.TW", "name_zh_cn": "台湾加权指数", "name_zh_tw": "台灣加權指數",
        "name_en": "TAIEX", "region": "TW",
    },
    {
        "symbol": "N225.JP", "name_zh_cn": "日经225", "name_zh_tw": "日經225",
        "name_en": "Nikkei 225", "region": "JP",
    },
    {
        "symbol": "KS11.KR", "name_zh_cn": "韩国KOSPI", "name_zh_tw": "韓國KOSPI",
        "name_en": "KOSPI", "region": "KR",
    },
)


def _topbar_indices_path() -> Path:
    cfg = _facade_settings()
    return Path(cfg.cache_root / "runtime" / "topbar_indices.json").resolve()


def load_topbar_indices_symbols() -> list[str]:
    """Load persisted TopBar global index symbols (0-20) with safe default fallback."""
    path = _topbar_indices_path()
    if not path.is_file():
        return list(DEFAULT_TOPBAR_INDICES)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        syms = raw.get("symbols") if isinstance(raw, dict) else None
        if isinstance(syms, list) and MIN_TOPBAR_INDICES <= len(syms) <= MAX_TOPBAR_INDICES:
            cleaned = [validate_symbol(str(s)) for s in syms]
            if len(dict.fromkeys(cleaned)) == len(cleaned):
                return cleaned
    except Exception as exc:
        logger.warning("Failed to load topbar indices config (%s); using defaults.", exc)
    return list(DEFAULT_TOPBAR_INDICES)


def save_topbar_indices_symbols(symbols: list[str]) -> list[str]:
    """Validate and atomically persist 0-20 unique canonical symbols for TopBar indices."""
    if len(symbols) > MAX_TOPBAR_INDICES:
        raise InvalidRequestError(
            f"TopBar indices configuration cannot exceed {MAX_TOPBAR_INDICES} symbols."
        )
    cleaned = [validate_symbol(str(s)) for s in symbols]
    if len(dict.fromkeys(cleaned)) != len(cleaned):
        raise InvalidRequestError("TopBar indices configuration must contain unique symbols.")

    target_path = _topbar_indices_path()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    restrict_local_owner_acl(target_path.parent, recursive=False)
    fd, raw_tmp = tempfile.mkstemp(
        prefix=".topbar_indices_", suffix=".tmp", dir=str(target_path.parent)
    )
    os.close(fd)
    tmp_path = Path(raw_tmp)
    try:
        payload = json.dumps(
            {
                "schema_version": 2,
                "symbols": cleaned,
                "updated_at": datetime.now(UTC).isoformat(),
            },
            indent=2,
        )
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
        restrict_local_owner_acl(target_path, recursive=False)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
    return cleaned


class TopbarIndexCandidate(BaseModel):
    symbol: str
    name_zh_cn: str
    name_zh_tw: str
    name_en: str
    region: str


class TopbarIndicesConfigResponse(BaseModel):
    symbols: list[str]
    default_symbols: list[str]
    candidates: list[TopbarIndexCandidate]


class TopbarIndicesConfigUpdateRequest(BaseModel):
    symbols: list[str] | None = None
    reset_default: bool = False


class GlobalIndexSummaryItem(BaseModel):
    symbol: str
    has_data: bool
    last_price: float | None = None
    prev_close: float | None = None
    change: float | None = None
    pct_change: float | None = None
    last_trade_date: str | None = None
    ts: datetime | None = None
    region: str
    exchange: str
    currency: str
    exchange_tz: str
    price_format: str
    data_quality_status: str = "NO_DATA"


class GlobalIndicesSummaryResponse(BaseModel):
    total: int
    items: list[GlobalIndexSummaryItem]


@router.get("/indices/config", response_model=TopbarIndicesConfigResponse)
def get_topbar_indices_config() -> TopbarIndicesConfigResponse:
    """Return active TopBar index symbols (0-20), defaults, and candidate global indices."""
    return TopbarIndicesConfigResponse(
        symbols=load_topbar_indices_symbols(),
        default_symbols=list(DEFAULT_TOPBAR_INDICES),
        candidates=[TopbarIndexCandidate(**c) for c in CANDIDATE_GLOBAL_INDICES],
    )


@router.put(
    "/indices/config",
    response_model=TopbarIndicesConfigResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def update_topbar_indices_config(
    req: TopbarIndicesConfigUpdateRequest,
) -> TopbarIndicesConfigResponse:
    """Persist custom TopBar global indices (0-20) or reset to default."""
    if req.reset_default:
        saved = save_topbar_indices_symbols(list(DEFAULT_TOPBAR_INDICES))
    else:
        if req.symbols is None:
            raise InvalidRequestError(
                f"Either 'symbols' (0-{MAX_TOPBAR_INDICES} items) or "
                "'reset_default=true' is required."
            )
        saved = save_topbar_indices_symbols(req.symbols)
    return TopbarIndicesConfigResponse(
        symbols=saved,
        default_symbols=list(DEFAULT_TOPBAR_INDICES),
        candidates=[TopbarIndexCandidate(**c) for c in CANDIDATE_GLOBAL_INDICES],
    )


@router.get("/indices/summary", response_model=GlobalIndicesSummaryResponse)
async def get_global_indices_summary(
    symbols: str | None = Query(
        default=None,
        max_length=512,
        description="Comma-separated index symbols; defaults to configured TopBar slots (0-20)",
    ),
) -> GlobalIndicesSummaryResponse:
    """Compute batch daily summary across TopBar global indices via batched queries."""
    if symbols is not None and symbols.strip():
        target_symbols = list(
            dict.fromkeys(validate_symbol(s) for s in symbols.split(",") if s.strip())
        )[:MAX_TOPBAR_INDICES]
    else:
        target_symbols = load_topbar_indices_symbols()[:MAX_TOPBAR_INDICES]

    if not target_symbols:
        return GlobalIndicesSummaryResponse(total=0, items=[])

    storage = await _facade_storage()
    epoch_cache = getattr(storage, "epoch_cache", None)
    write_epoch = int(getattr(storage, "write_epoch", 0))
    idx_key = ",".join(target_symbols)
    if epoch_cache is not None:
        hit_idx, cached_summary = epoch_cache.get(write_epoch, "indices_summary", idx_key)
        if hit_idx and isinstance(cached_summary, GlobalIndicesSummaryResponse):
            return cached_summary

    end_utc = datetime.now(UTC) + timedelta(days=1)
    sec_map = await _batch_fetch_securities(storage, target_symbols)
    tails_map: dict[str, Any] = {}
    if hasattr(storage, "aread_tail_batch"):
        tails_map = await storage.aread_tail_batch(
            target_symbols,
            Timeframe.D1,
            2,
            columns=("symbol", "ts", "open", "close"),
            end=end_utc,
        )
    else:
        lookback_start = datetime(2010, 1, 1, tzinfo=UTC)
        for sym in target_symbols:
            tails_map[sym] = await storage.read_bars(
                symbol=sym, timeframe=Timeframe.D1, start=lookback_start, end=end_utc
            )

    items: list[GlobalIndexSummaryItem] = []
    for sym in target_symbols:
        sec = sec_map.get(sym.upper())
        region, profile, exchange, currency = resolve_symbol_market_meta(sym, sec)
        price_fmt = f"{profile.currency_symbol},.2f"
        raw_df = tails_map.get(sym)
        if raw_df is None or raw_df.is_empty():
            items.append(
                GlobalIndexSummaryItem(
                    symbol=sym,
                    has_data=False,
                    region=region,
                    exchange=exchange,
                    currency=currency,
                    exchange_tz=profile.timezone,
                    price_format=price_fmt,
                    data_quality_status="NO_DATA",
                )
            )
            continue

        tail_rows = raw_df.tail(2).to_dicts()
        latest = tail_rows[-1]
        last_price = float(latest["close"])
        prev_close = (
            float(tail_rows[-2]["close"]) if len(tail_rows) >= 2 else float(latest["open"])
        )
        change = round(last_price - prev_close, 4)
        pct_change = round((change / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        ts = latest["ts"]
        last_trade_date = to_exchange_trade_date(ts, region)
        q_status = "PASS"
        if is_index_symbol(sym) and not check_index_price_plausibility(sym, [last_price]):
            q_status = "WARNING"

        items.append(
            GlobalIndexSummaryItem(
                symbol=sym,
                has_data=True,
                last_price=last_price,
                prev_close=prev_close,
                change=change,
                pct_change=pct_change,
                last_trade_date=last_trade_date,
                ts=ts,
                region=region,
                exchange=exchange,
                currency=currency,
                exchange_tz=profile.timezone,
                price_format=price_fmt,
                data_quality_status=q_status,
            )
        )

    resp = GlobalIndicesSummaryResponse(total=len(items), items=items)
    if epoch_cache is not None:
        epoch_cache.set(write_epoch, "indices_summary", idx_key, resp)
    return resp


async def _collect_quote_snapshots(
    storage: CompositeStorageEngine,
    target_symbols: list[str],
) -> list[dict[str, Any]]:
    if not target_symbols:
        return []
    now_utc = datetime.now(UTC)
    end_utc = now_utc + timedelta(days=1)
    tails_map: dict[str, Any] = {}
    if hasattr(storage, "aread_tail_batch"):
        tails_map = await storage.aread_tail_batch(
            target_symbols,
            Timeframe.D1,
            2,
            columns=("symbol", "ts", "open", "high", "low", "close", "volume"),
            end=end_utc,
        )
    else:
        lookback_start = now_utc - timedelta(days=30)
        for sym in target_symbols:
            tails_map[sym] = await storage.read_bars(
                symbol=sym, timeframe=Timeframe.D1, start=lookback_start, end=end_utc
            )

    items: list[dict[str, Any]] = []
    for sym in target_symbols:
        raw_df = tails_map.get(sym)
        if raw_df is None or getattr(raw_df, "is_empty", lambda: True)():
            continue
        if "ts" in raw_df.columns:
            raw_df = raw_df.sort("ts")
        rows = raw_df.tail(2).to_dicts()
        if not rows:
            continue
        last_row = rows[-1]
        close_val = last_row.get("close")
        if close_val is None:
            continue
        last_close = float(close_val)
        prev_close = (
            float(rows[-2]["close"])
            if len(rows) >= 2 and rows[-2].get("close") is not None
            else None
        )
        pct_change = (
            round(((last_close - prev_close) / prev_close) * 100.0, 4)
            if prev_close and prev_close > 0
            else None
        )
        items.append(
            {
                "symbol": sym,
                "last_price": round(last_close, 4),
                "prev_close": round(prev_close, 4) if prev_close is not None else None,
                "pct_change": pct_change,
                "volume": float(last_row.get("volume") or 0.0),
                "last_trade_date": str(last_row.get("ts") or "")[:10],
            }
        )
    return items

router.include_router(_market_stream_router)

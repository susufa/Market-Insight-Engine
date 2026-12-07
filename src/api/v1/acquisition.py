"""
src/api/v1/acquisition.py
~~~~~~~~~~~~~~~~~~~~~~~~~
FastAPI endpoints for data acquisition task orchestration and monitoring:
- Trigger asynchronous acquisition tasks
- Query task progress and detailed item states
- Cancel or resume tasks
- Sweep zombie tasks
- Provider health diagnostics
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.baostock_provider import BaoStockProvider
from acquisition.providers.mock_provider import MockProvider
from acquisition.providers.yahoo_provider import YahooFinanceProvider
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from config import get_settings
from core.entities import AdjustmentEvent, Market, Timeframe
from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceSSLError,
    DataSourceUnavailableError,
    ErrorCode,
    InvalidRequestError,
    NotFoundError,
)
from core.market_profile import check_index_price_plausibility, is_index_symbol
from core.provider_config import load_provider_secrets, validate_external_api_url
from core.security import parse_iso_date, validate_date_range, validate_symbol, validate_task_id
from core.version import APP_VERSION

logger = logging.getLogger("AcquisitionAPI")

router = APIRouter(
    prefix="/acquisition",
    tags=["Data Acquisition"],
    dependencies=[Depends(require_auth)],
)

_task_manager: AcquisitionTaskManager | None = None


async def get_task_manager() -> AcquisitionTaskManager:
    """Retrieve or initialize singleton AcquisitionTaskManager aligned with current settings."""
    global _task_manager
    settings = get_settings()
    env_name = settings.env
    allow_mock = settings.mock_data_allowed

    if (
        _task_manager is None
        or _task_manager.service.registry.environment != env_name
        or _task_manager.service.registry.allow_mock != allow_mock
    ):
        storage = await get_storage()
        secrets = load_provider_secrets(settings)
        acq_cfg = settings.acquisition
        eff_qps = min(float(acq_cfg.provider_qps), float(secrets.governance.provider_qps))
        eff_min_interval = max(
            float(acq_cfg.min_request_interval_seconds),
            float(secrets.governance.min_request_interval_seconds),
        )
        eff_concurrency = min(
            int(acq_cfg.fetch_concurrency),
            int(secrets.governance.fetch_concurrency),
        )

        registry = ProviderRegistry(
            environment=env_name,
            allow_mock=allow_mock,
        )
        registry.register(
            AKShareProvider(
                requests_per_second=eff_qps,
                min_request_interval_seconds=eff_min_interval,
                max_retries=acq_cfg.max_retries,
                request_timeout=acq_cfg.request_timeout_seconds,
            )
        )
        if secrets.baostock.enabled:
            registry.register(
                BaoStockProvider(
                    requests_per_second=max(0.5, eff_qps * 0.75),
                    min_request_interval_seconds=eff_min_interval,
                    max_retries=acq_cfg.max_retries,
                    request_timeout=max(15.0, acq_cfg.request_timeout_seconds),
                )
            )
        if secrets.yahoo.enabled:
            eff_proxy = (
                secrets.yahoo.proxy_url
                or secrets.network.https_proxy
                or secrets.network.http_proxy
                or settings.proxy_url
            )
            registry.register(
                YahooFinanceProvider(
                    requests_per_second=max(0.5, eff_qps * 0.75),
                    min_request_interval_seconds=eff_min_interval,
                    max_retries=acq_cfg.max_retries,
                    request_timeout=max(15.0, acq_cfg.request_timeout_seconds),
                    proxy_url=eff_proxy,
                )
            )

        if allow_mock:
            registry.register(MockProvider())

        service = AcquisitionService(registry=registry, storage=storage)
        _task_manager = AcquisitionTaskManager(
            service=service,
            storage=storage,
            concurrency=max(1, eff_concurrency),
        )

        # On manager startup, clean up any zombie tasks left from ungraceful shutdown
        try:
            await _task_manager.cleanup_zombies()
        except Exception as sweep_err:
            logger.warning("Initial zombie sweep failed: %s", sweep_err)

    return _task_manager


async def shutdown_task_manager() -> None:
    """Stop active background acquisition tasks and release task manager singleton."""
    global _task_manager
    if _task_manager is not None:
        try:
            await _task_manager.shutdown()
        finally:
            _task_manager = None


# --------------------------------------------------------------------------- #
# Request & Response Schemas
# --------------------------------------------------------------------------- #


_DEFAULT_POOL_MEMBERS: dict[str, list[str]] = {
    "hs300": [
        "600519.SH",
        "601318.SH",
        "600036.SH",
        "600900.SH",
        "601166.SH",
        "000333.SZ",
        "000858.SZ",
        "002594.SZ",
        "300750.SZ",
        "601899.SH",
    ],
    "zz500": [
        "000001.SZ",
        "000002.SZ",
        "002230.SZ",
        "600030.SH",
        "600276.SH",
        "600585.SH",
        "600887.SH",
        "002415.SZ",
    ],
    "cyb50": [
        "300750.SZ",
        "300059.SZ",
        "300015.SZ",
        "300124.SZ",
        "300274.SZ",
        "300760.SZ",
        "300308.SZ",
        "300122.SZ",
    ],
    "hk_core": [
        "00700.HK",
        "09988.HK",
        "03690.HK",
        "01810.HK",
        "09618.HK",
        "09999.HK",
        "00981.HK",
        "01211.HK",
        "00388.HK",
        "01299.HK",
        "HSI.HK",
        "HSTECH.HK",
    ],
    "us_tech": [
        "AAPL.US",
        "NVDA.US",
        "MSFT.US",
        "AMZN.US",
        "TSLA.US",
        "GOOGL.US",
        "META.US",
        "AVGO.US",
        "BABA.US",
        "PDD.US",
        "JD.US",
        "BIDU.US",
    ],
    "tw_core": [
        "2330.TW",
        "2454.TW",
        "2317.TW",
        "2308.TW",
        "2881.TW",
        "2303.TW",
        "3711.TW",
        "0050.TW",
        "TWII.TW",
    ],
    "jp_core": [
        "7203.T",
        "6758.T",
        "7974.T",
        "9984.T",
        "8035.T",
        "6861.T",
        "9983.T",
        "8306.T",
        "N225.JP",
    ],
    "kr_core": [
        "005930.KS",
        "000660.KS",
        "005380.KS",
        "035420.KS",
        "373220.KS",
        "000270.KS",
        "247540.KQ",
        "KS11.KR",
    ],
    "global_indices": [
        "000001.SH",
        "399001.SZ",
        "HSI.HK",
        "SPX.US",
        "NDX.US",
        "DJI.US",
    ],
}

_PRESET_DAYS: dict[str, int] = {
    "3m": 92,
    "1y": 365,
    "3y": 1095,
    "5y": 1825,
}


class PreflightRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=10000)
    scope: Literal["symbols", "watchlist", "pool", "all"] = "symbols"
    pool_name: (
        Literal[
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
        | None
    ) = None
    timeframe: str = Field("1d")
    date_mode: Literal["smart_incremental", "all_history", "preset", "custom"] = "smart_incremental"
    preset_range: Literal["3m", "1y", "3y", "5y"] | None = None
    start_date: str | None = None
    end_date: str | None = None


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


class CreateTaskRequest(BaseModel):
    symbols: list[str] = Field(
        default_factory=list,
        max_length=10000,
        description="List of canonical stock symbols, e.g. ['600519.SH']",
    )
    scope: Literal["symbols", "watchlist", "pool", "all"] = Field(
        "symbols", description="Target symbol resolution scope"
    )
    pool_name: (
        Literal[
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
        | None
    ) = Field(
        None, description="Index/watchlist pool identifier when scope='pool'"
    )
    timeframe: str = Field("1d", description="Target timeframe (1d, 1h, etc.)")
    date_mode: Literal["smart_incremental", "all_history", "preset", "custom"] = Field(
        "custom", description="Date range resolution mode"
    )
    preset_range: Literal["3m", "1y", "3y", "5y"] | None = Field(
        None, description="Preset lookback window when date_mode='preset'"
    )
    start_date: str | None = Field(None, description="Start date (YYYY-MM-DD)")
    end_date: str | None = Field(None, description="End date (YYYY-MM-DD)")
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
        sql_pool = (
            "SELECT symbol FROM sector_constituents "
            "WHERE LOWER(sector_name) = ? ORDER BY symbol ASC;"
        )
        async with storage.sqlite.conn.execute(sql_pool, (pname,)) as cur:
            rows = await cur.fetchall()
        if rows:
            return list(dict.fromkeys(validate_symbol(str(r[0])) for r in rows))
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


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #


@router.get(
    "/pools",
    response_model=AcquisitionPoolsResponse,
    summary="Resolve constituent symbol lists for preset acquisition pools",
    dependencies=[Depends(rate_limit_read)],
)
async def list_acquisition_pools() -> AcquisitionPoolsResponse:
    """Return authoritative constituent lists for preset pools and watchlist."""
    storage = await get_storage()
    pools: dict[str, list[str]] = {}
    for pname in (
        "hs300",
        "zz500",
        "cyb50",
        "hk_core",
        "us_tech",
        "tw_core",
        "jp_core",
        "kr_core",
        "global_indices",
    ):
        pools[pname] = await _resolve_target_symbols(storage, "pool", [], pname)
    pools["watchlist"] = await _resolve_target_symbols(storage, "watchlist", [], None)
    counts = {name: len(members) for name, members in pools.items()}
    return AcquisitionPoolsResponse(pools=pools, counts=counts)


@router.post(
    "/preflight",
    response_model=PreflightResponse,
    summary="Estimate acquisition batch volume, lane, and skip count before launch",
    dependencies=[Depends(rate_limit_read)],
)
async def preflight_acquisition(req: PreflightRequest) -> PreflightResponse:
    settings = get_settings()
    storage = await get_storage()
    resolved = await _resolve_target_symbols(storage, req.scope, req.symbols, req.pool_name)
    if not resolved:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No securities matched the selected scope or pool.",
        )

    try:
        tf = Timeframe(req.timeframe)
    except ValueError as err:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported timeframe '{req.timeframe}'.",
        ) from err

    if tf.is_intraday() and settings.storage_intraday_on_demand_only and (
        req.scope != "symbols" or len(resolved) > 1
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Intraday timeframes strictly enforce on-demand single-symbol fetches "
                "(bulk ALL/pool acquisition is prohibited)."
            ),
        )

    start_dt, end_dt = _resolve_date_window(
        req.date_mode,
        req.preset_range,
        req.start_date,
        req.end_date,
        settings.max_history_range_days,
    )

    up_to_date = 0
    if req.date_mode == "smart_incremental":
        cov_map = await storage.sqlite.get_coverage_map(tf.value)
        target_end_str = end_dt.strftime("%Y-%m-%d")
        for sym in resolved:
            cov = cov_map.get(sym)
            if cov and str(cov.get("end_date") or "")[:10] >= target_end_str:
                if is_index_symbol(sym):
                    try:
                        ex_df = await storage.read_bars(
                            symbol=sym,
                            timeframe=tf,
                            start=datetime(2010, 1, 1, tzinfo=UTC),
                            end=end_dt + timedelta(days=1),
                        )
                        if not ex_df.is_empty():
                            rc = [
                                float(v)
                                for v in ex_df.tail(5)["close"].to_list()
                                if v is not None
                            ]
                            if rc and not check_index_price_plausibility(sym, rc):
                                continue
                    except Exception:
                        pass
                up_to_date += 1

    needing = max(0, len(resolved) - up_to_date)
    window_days = max(0, (end_dt.date() - start_dt.date()).days)
    if req.scope == "all" and req.date_mode != "all_history" and window_days <= 14:
        lane: Literal["fast_snapshot", "slow_history_lane", "standard"] = "fast_snapshot"
        est_minutes = round(max(0.1, needing / 1500.0 + 0.15), 1)
    elif req.date_mode == "all_history" or window_days > 14 or len(resolved) > 50:
        lane = "slow_history_lane"
        qps = max(0.5, float(settings.acquisition.provider_qps))
        est_minutes = round(max(0.1, (needing / qps) / 60.0), 1)
    else:
        lane = "standard"
        est_minutes = round(max(0.1, needing * 0.02), 1)

    batch_limit = max(1, int(settings.acquisition.batch_write_limit))
    est_batches = max(1, (needing + batch_limit - 1) // batch_limit) if needing > 0 else 0

    return PreflightResponse(
        scope=req.scope,
        date_mode=req.date_mode,
        timeframe=tf.value,
        resolved_symbol_count=len(resolved),
        symbols_needing_update=needing,
        already_up_to_date_count=up_to_date,
        estimated_batches=est_batches,
        recommended_lane=lane,
        estimated_minutes=est_minutes,
        start_date=start_dt.strftime("%Y-%m-%d"),
        end_date=end_dt.strftime("%Y-%m-%d"),
        sample_symbols=resolved[:8],
        resolved_symbols=resolved if len(resolved) <= 2000 else [],
    )


@router.post(
    "/tasks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TaskCreatedResponse,
    summary="Create and start an asynchronous data acquisition task",
    dependencies=[Depends(rate_limit_write)],
)
async def create_acquisition_task(req: CreateTaskRequest) -> dict[str, Any]:
    settings = get_settings()
    if req.scope == "symbols":
        if not req.symbols:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="At least one symbol is required when scope='symbols'.",
            )
        if len(req.symbols) > settings.max_task_symbols:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Batch exceeds maximum allowed {settings.max_task_symbols} symbols.",
            )

    pref = (req.provider_preference or "auto").strip().lower()
    if pref not in ("auto", "akshare", "baostock", "yahoo", "mock"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Unsupported provider_preference. "
                "Must be one of ['auto', 'akshare', 'baostock', 'yahoo', 'mock']."
            ),
        )
    if pref == "mock" and not settings.mock_data_allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mock data provider is strictly prohibited in the current environment.",
        )

    manager = await get_task_manager()
    validated_symbols = await _resolve_target_symbols(
        manager.storage, req.scope, req.symbols, req.pool_name
    )
    if not validated_symbols:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No securities resolved for acquisition task.",
        )

    try:
        tf = Timeframe(req.timeframe)
    except ValueError as err:
        valid_tfs = [t.value for t in Timeframe]
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported timeframe '{req.timeframe}'. Must be one of {valid_tfs}",
        ) from err

    if tf.is_intraday() and settings.storage_intraday_on_demand_only and (
        req.scope != "symbols" or len(validated_symbols) > 1
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Intraday timeframes strictly enforce on-demand single-symbol fetches "
                "(bulk ALL/pool acquisition is prohibited)."
            ),
        )

    start_dt, end_dt = _resolve_date_window(
        req.date_mode,
        req.preset_range,
        req.start_date,
        req.end_date,
        settings.max_history_range_days,
    )

    task_id = await manager.create_task(
        symbols=validated_symbols,
        timeframe=tf,
        start_date=start_dt,
        end_date=end_dt,
        params={
            "provider_preference": req.provider_preference,
            "force_refresh": req.force_refresh,
            "scope": req.scope,
            "pool_name": req.pool_name,
            "date_mode": req.date_mode,
            "preset_range": req.preset_range,
        },
        task_type=req.task_type,
        compute_device=req.compute_device,
    )

    # Launch background worker
    manager.start_background_task(task_id)

    task_status = await manager.get_task_status(task_id)
    return {
        "task_id": task_id,
        "status": task_status.get("status", "PENDING") if task_status else "PENDING",
        "symbols_count": len(validated_symbols),
        "created_at": task_status.get("created_at", "") if task_status else "",
    }


_ALLOWED_TASK_STATUSES = frozenset(
    {"PENDING", "RUNNING", "PAUSED", "SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}
)


@router.get(
    "/tasks",
    summary="List acquisition tasks",
    dependencies=[Depends(rate_limit_read)],
)
async def list_acquisition_tasks(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10000),
    task_status: str | None = Query(None, alias="status"),
) -> dict[str, Any]:
    clean_status: str | None = None
    if task_status is not None:
        clean_status = task_status.strip().upper()
        if clean_status not in _ALLOWED_TASK_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Unsupported status filter.",
            )
    storage = await get_storage()
    cache_key = f"tasks:list:{limit}:{offset}:{clean_status or 'ALL'}"
    hit, cached = storage.sqlite.read_cache.get_entry(cache_key)
    if hit:
        return dict(cached)
    tasks = await storage.sqlite.list_acquisition_tasks(
        limit=limit,
        offset=offset,
        status=clean_status,
    )
    payload = {"tasks": tasks, "limit": limit, "offset": offset, "count": len(tasks)}
    storage.sqlite.read_cache.set(cache_key, payload)
    return payload


@router.get(
    "/tasks/{task_id}",
    summary="Get acquisition task details and progress",
    dependencies=[Depends(rate_limit_read)],
)
async def get_acquisition_task_detail(task_id: str) -> dict[str, Any]:
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    status_rec = await manager.get_task_status(clean_task_id)
    if not status_rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition task '{clean_task_id}' not found.",
        )
    return dict(status_rec)


@router.post(
    "/tasks/{task_id}/cancel",
    response_model=TaskCancelResponse,
    summary="Cancel a running acquisition task",
    dependencies=[Depends(rate_limit_write)],
)
async def cancel_acquisition_task(task_id: str) -> dict[str, str]:
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    status_rec = await manager.get_task_status(clean_task_id)
    if not status_rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition task '{clean_task_id}' not found.",
        )

    await manager.cancel_task(clean_task_id)
    return {
        "task_id": clean_task_id,
        "status": "CANCELLED",
        "message": "Cancellation requested successfully.",
    }


@router.post(
    "/tasks/{task_id}/pause",
    response_model=TaskCancelResponse,
    summary="Pause a running acquisition task at SQLite checkpoint",
    dependencies=[Depends(rate_limit_write)],
)
async def pause_acquisition_task(task_id: str) -> dict[str, str]:
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    status_rec = await manager.get_task_status(clean_task_id)
    if not status_rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition task '{clean_task_id}' not found.",
        )

    await manager.pause_task(clean_task_id)
    return {
        "task_id": clean_task_id,
        "status": "PAUSED",
        "message": "Task paused at checkpoint.",
    }


@router.post(
    "/tasks/{task_id}/resume",
    summary="Resume a paused, interrupted, or partially failed task",
    dependencies=[Depends(rate_limit_write)],
)
async def resume_acquisition_task(task_id: str) -> dict[str, Any]:
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    status_rec = await manager.get_task_status(clean_task_id)
    if not status_rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition task '{clean_task_id}' not found.",
        )

    resumed = await manager.resume_task(clean_task_id, background=True)
    msg = (
        "Task resumption initiated in background." if resumed else "Task already in SUCCESS state."
    )
    return {
        "task_id": clean_task_id,
        "resumed": resumed,
        "message": msg,
    }


@router.post(
    "/tasks/{task_id}/retry-failed",
    summary="Retry only failed symbols of an acquisition task",
    dependencies=[Depends(rate_limit_write)],
)
async def retry_failed_acquisition_task(task_id: str) -> dict[str, Any]:
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    status_rec = await manager.get_task_status(clean_task_id)
    if not status_rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition task '{clean_task_id}' not found.",
        )

    retried = await manager.retry_failed_task(clean_task_id, background=True)
    return {
        "task_id": clean_task_id,
        "retried_count": len(retried),
        "retried_symbols": retried,
        "message": (
            f"Retrying {len(retried)} failed symbols in background."
            if retried
            else "No failed symbols found to retry."
        ),
    }


@router.post(
    "/tasks/cleanup-zombies",
    summary="Directive 1: Detect and clean up zombie acquisition tasks",
    dependencies=[Depends(rate_limit_write)],
)
async def cleanup_zombie_tasks() -> dict[str, Any]:
    manager = await get_task_manager()
    cleaned = await manager.cleanup_zombies()
    return {"cleaned_zombie_tasks_count": cleaned}


@router.get(
    "/providers/health",
    summary="Probe connectivity of all registered data providers",
    dependencies=[Depends(rate_limit_read)],
)
async def get_providers_health() -> dict[str, Any]:
    manager = await get_task_manager()
    results = {}
    for pid in manager.service.registry.list_providers():
        p = manager.service.registry.get_provider(pid)
        try:
            ok = await p.check_health()
            results[pid] = {"status": "UP" if ok else "DOWN"}
        except Exception as e:
            logger.warning("Provider health check failed for %s: %s", pid, e)
            results[pid] = {"status": "ERROR", "detail": "Provider health check failed."}
    return {"providers": results}


class ProviderTestRequest(BaseModel):
    provider_id: str = Field(
        "akshare",
        description="Target provider identifier: akshare, tushare, or custom",
    )
    base_url: str | None = Field(
        None,
        description="Optional HTTPS URL override for custom/tushare probe (SSRF validated)",
    )
    timeout_seconds: float = Field(5.0, ge=0.5, le=30.0)


class ProviderTestResponse(BaseModel):
    provider_id: str
    ok: bool
    latency_ms: float | None = None
    error_code: str | None = None
    detail: str
    checked_at: str


_TERMINAL_TASK_STATUSES = frozenset(
    {"SUCCESS", "FAILED", "CANCELLED", "PARTIAL_SUCCESS", "INTERRUPTED", "PAUSED"}
)


def _classify_probe_exception(exc: Exception) -> tuple[str, str]:
    """Map upstream network/SSL/rate-limit exceptions to safe ErrorCode & public message."""
    if isinstance(exc, (DataSourceSSLError, ssl.SSLError)):
        return (
            ErrorCode.DATA_SOURCE_SSL_ERROR.value,
            "TLS/SSL certificate verification failed during connectivity probe.",
        )
    cause = exc.__cause__
    context = exc.__context__
    if isinstance(cause, ssl.SSLError) or isinstance(context, ssl.SSLError):
        return (
            ErrorCode.DATA_SOURCE_SSL_ERROR.value,
            "TLS/SSL certificate verification failed during connectivity probe.",
        )
    exc_text = f"{type(exc).__name__} {exc}".lower()
    if "ssl" in exc_text or "certificate" in exc_text or "tls" in exc_text:
        return (
            ErrorCode.DATA_SOURCE_SSL_ERROR.value,
            "TLS/SSL certificate verification failed during connectivity probe.",
        )
    if isinstance(exc, DataSourceRateLimitError):
        return (
            ErrorCode.DATA_SOURCE_RATE_LIMITED.value,
            "Upstream data provider rate-limited the probe request.",
        )
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
        return (
            ErrorCode.DATA_SOURCE_RATE_LIMITED.value,
            "Upstream data provider returned HTTP 429 (rate limited).",
        )
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return (
            ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            "Connectivity probe timed out waiting for upstream response.",
        )
    if isinstance(exc, DataSourceUnavailableError):
        return (
            ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            "Upstream data provider is currently unavailable.",
        )
    return (
        ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
        "Upstream data provider connectivity probe failed.",
    )


@router.post(
    "/providers/test",
    response_model=ProviderTestResponse,
    summary="Actively test connectivity to a configured data provider",
    dependencies=[Depends(rate_limit_write)],
)
async def test_provider_connectivity(req: ProviderTestRequest) -> ProviderTestResponse:
    """Probe AKShare, BaoStock, Tushare, or custom HTTPS URL with SSRF & SSL error mapping."""
    pid = req.provider_id.strip().lower()
    if pid not in {"akshare", "baostock", "yahoo", "tushare", "custom"}:
        raise InvalidRequestError(
            "Unsupported provider_id. "
            "Must be one of ['akshare', 'baostock', 'yahoo', 'tushare', 'custom']."
        )

    settings = get_settings()
    secrets = load_provider_secrets(settings)
    checked_at = datetime.now(UTC).isoformat()

    if pid in ("akshare", "baostock", "yahoo"):
        if pid == "akshare":
            provider: AKShareProvider | BaoStockProvider | YahooFinanceProvider = AKShareProvider()
            label = "AKShare"
        elif pid == "baostock":
            provider = BaoStockProvider()
            label = "BaoStock"
        else:
            eff_proxy = (
                secrets.yahoo.proxy_url
                or secrets.network.https_proxy
                or secrets.network.http_proxy
                or settings.proxy_url
            )
            provider = YahooFinanceProvider(proxy_url=eff_proxy)
            label = "Yahoo Finance"
        started = time.perf_counter()
        try:
            healthy = await asyncio.wait_for(
                provider.check_health(),
                timeout=req.timeout_seconds,
            )
        except Exception as exc:
            err_code, detail = _classify_probe_exception(exc)
            logger.warning("%s connectivity test raised error (%s)", label, type(exc).__name__)
            return ProviderTestResponse(
                provider_id=pid,
                ok=False,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
                error_code=err_code,
                detail=detail,
                checked_at=checked_at,
            )

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if healthy:
            return ProviderTestResponse(
                provider_id=pid,
                ok=True,
                latency_ms=latency_ms,
                error_code=None,
                detail=f"{label} upstream reachable.",
                checked_at=checked_at,
            )
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail=f"{label} upstream health probe returned unhealthy.",
            checked_at=checked_at,
        )

    if pid == "tushare":
        target_raw = req.base_url if req.base_url is not None else "https://api.tushare.pro"
        target_url = validate_external_api_url(target_raw)
        if not secrets.tushare.token:
            return ProviderTestResponse(
                provider_id=pid,
                ok=False,
                latency_ms=None,
                error_code=ErrorCode.INVALID_REQUEST.value,
                detail="Tushare token is not configured.",
                checked_at=checked_at,
            )
    else:
        target_raw_opt = req.base_url if req.base_url is not None else secrets.custom.base_url
        if not target_raw_opt:
            raise InvalidRequestError("Custom provider base_url is required.")
        target_url = validate_external_api_url(target_raw_opt)

    verify_target: bool | str = secrets.network.ca_bundle_path or True
    proxy_target = secrets.network.https_proxy or secrets.network.http_proxy
    client_kwargs: dict[str, Any] = {
        "timeout": req.timeout_seconds,
        "follow_redirects": False,
        "verify": verify_target,
    }
    if proxy_target:
        client_kwargs["proxy"] = proxy_target

    headers: dict[str, str] = {"User-Agent": f"MarketInsightEngine-Probe/{APP_VERSION}"}
    if pid == "custom" and secrets.custom.token:
        headers["Authorization"] = f"Bearer {secrets.custom.token}"

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            if pid == "tushare":
                resp = await client.post(
                    target_url,
                    json={
                        "api_name": "trade_cal",
                        "token": secrets.tushare.token,
                        "params": {"exchange": "SSE"},
                    },
                    headers=headers,
                )
            else:
                resp = await client.get(target_url, headers=headers)
    except Exception as exc:
        err_code, detail = _classify_probe_exception(exc)
        logger.warning("Connectivity probe failed for %s (%s)", pid, type(exc).__name__)
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            error_code=err_code,
            detail=detail,
            checked_at=checked_at,
        )

    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
    if resp.status_code == 429:
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_RATE_LIMITED.value,
            detail="Upstream provider returned HTTP 429 (rate limited).",
            checked_at=checked_at,
        )
    if 300 <= resp.status_code < 400:
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail="Upstream provider returned an unfollowed HTTP redirect.",
            checked_at=checked_at,
        )
    if resp.status_code in (401, 403):
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.AUTH_INVALID_TOKEN.value,
            detail=f"Upstream rejected credentials with HTTP {resp.status_code}.",
            checked_at=checked_at,
        )
    if resp.status_code >= 400:
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail=f"Upstream provider responded with HTTP {resp.status_code}.",
            checked_at=checked_at,
        )

    return ProviderTestResponse(
        provider_id=pid,
        ok=True,
        latency_ms=latency_ms,
        error_code=None,
        detail=f"Upstream probe succeeded (HTTP {resp.status_code}).",
        checked_at=checked_at,
    )


@router.get(
    "/tasks/{task_id}/events",
    summary="Stream acquisition task progress updates over SSE",
    dependencies=[Depends(rate_limit_read)],
)
async def stream_acquisition_task_events(task_id: str, request: Request) -> StreamingResponse:
    """Push task progress JSON snapshots via Server-Sent Events until terminal state."""
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    initial = await manager.get_task_status(clean_task_id)
    if initial is None:
        raise NotFoundError("AcquisitionTask", clean_task_id)

    async def _event_stream() -> AsyncIterator[str]:
        max_ticks = 7200
        for tick in range(max_ticks):
            if await request.is_disconnected():
                break
            rec = initial if tick == 0 else await manager.get_task_status(clean_task_id)
            if rec is None:
                err_payload = json.dumps({"task_id": clean_task_id, "error": "NOT_FOUND"})
                yield f"event: error\ndata: {err_payload}\n\n"
                break

            snapshot = {
                "task_id": rec["task_id"],
                "status": rec["status"],
                "total_symbols": rec["total_symbols"],
                "completed_symbols": rec["completed_symbols"],
                "skipped_symbols": rec.get("skipped_symbols", rec.get("skipped_count", 0)),
                "completed_count": rec.get("completed_count", rec["completed_symbols"]),
                "skipped_count": rec.get("skipped_count", rec.get("skipped_symbols", 0)),
                "failed_symbols": rec["failed_symbols"],
                "failed_count": rec.get("failed_count", rec["failed_symbols"]),
                "progress_percent": rec["progress_percent"],
                "elapsed_seconds": rec.get("elapsed_seconds"),
                "eta_seconds": rec.get("eta_seconds"),
                "symbols_per_minute": rec.get("symbols_per_minute"),
                "current_symbol": rec.get("current_symbol"),
                "failed_items": rec.get("failed_items", []),
                "task_type": rec.get("task_type", "acquisition"),
                "compute_device": rec.get("compute_device", "auto"),
            }
            yield f"data: {json.dumps(snapshot)}\n\n"

            if str(rec.get("status", "")).upper() in _TERMINAL_TASK_STATUSES:
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


class MetadataSyncRequest(BaseModel):
    target: Literal["securities", "trading_calendar", "sectors", "adjustments"]
    market: Market = Market.CN_A
    symbol: str | None = Field(
        default=None,
        description="Required canonical symbol when target='adjustments'.",
    )
    records: list[dict[str, Any]] = Field(
        default_factory=list,
        max_length=5000,
        description="Optional structured records for calendar/sector/adjustment sync.",
    )


class MetadataSyncResponse(BaseModel):
    target: str
    synced_count: int
    source: str
    synced_at: datetime


@router.post(
    "/metadata/sync",
    response_model=MetadataSyncResponse,
    summary="Synchronize securities, trading calendar, sector constituents, or adjustment events",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def sync_metadata(req: MetadataSyncRequest) -> MetadataSyncResponse:
    """Trigger lightweight SQLite metadata synchronization for Step 10 tables."""
    manager = await get_task_manager()
    service = manager.service

    try:
        if req.target == "securities":
            result = await service.sync_securities(market=req.market)
        elif req.target == "trading_calendar":
            result = await service.sync_trading_calendar(
                market=req.market,
                entries=req.records if req.records else None,
            )
        elif req.target == "sectors":
            result = await service.sync_sector_constituents(req.records)
        else:
            if not req.symbol:
                raise InvalidRequestError("'symbol' is required when target='adjustments'.")
            clean_symbol = validate_symbol(req.symbol)
            events: list[AdjustmentEvent] = []
            for row in req.records:
                if not isinstance(row, dict) or "ex_date" not in row:
                    raise InvalidRequestError("Adjustment record requires 'ex_date'.")
                raw_dt = row["ex_date"]
                ex_dt = (
                    raw_dt
                    if isinstance(raw_dt, datetime)
                    else parse_iso_date(str(raw_dt).strip())
                )
                events.append(
                    AdjustmentEvent(
                        symbol=clean_symbol,
                        ex_date=ex_dt,
                        cash_dividend=float(row.get("cash_dividend", 0.0)),
                        bonus_ratio=float(row.get("bonus_ratio", 0.0)),
                        rights_ratio=float(row.get("rights_ratio", 0.0)),
                        rights_price=float(row.get("rights_price", 0.0)),
                        source_id=str(row.get("source_id", "manual_sync")),
                    )
                )
            result = await service.sync_adjustment_events(clean_symbol, events)
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc

    return MetadataSyncResponse(**result)

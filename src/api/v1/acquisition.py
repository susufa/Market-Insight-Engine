"""
src/api/v1/acquisition.py
~~~~~~~~~~~~~~~~~~~~~~~~~
FastAPI endpoints for data acquisition task orchestration, SSE progress streaming,
and Facade re-exporting `acquisition_schemas` and `acquisition_providers`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from acquisition.factory import build_provider_registry, compute_effective_concurrency
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from acquisition.task_manager import AcquisitionTaskManager
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.sse import (
    create_sse_response,
    format_sse_error,
    format_sse_event,
    is_client_disconnected,
)
from api.v1 import acquisition_providers as _providers_mod
from api.v1.acquisition_providers import (
    MetadataSyncRequest,
    MetadataSyncResponse,
    ProviderTestRequest,
    ProviderTestResponse,
    _classify_probe_exception,
    get_providers_health,
    sync_metadata,
    test_provider_connectivity,
)
from api.v1.acquisition_schemas import (
    _ALLOWED_TASK_STATUSES,
    _DEFAULT_POOL_MEMBERS,
    _PRESET_DAYS,
    _TERMINAL_TASK_STATUSES,
    AcquisitionPoolsResponse,
    BaseAcquisitionTargetRequest,
    CreateTaskRequest,
    PreflightRequest,
    PreflightResponse,
    TaskCancelResponse,
    TaskCreatedResponse,
    _resolve_date_window,
    _resolve_target_symbols,
)
from api.v1.market import get_storage
from config import get_settings
from core.entities import Timeframe
from core.exceptions import NotFoundError
from core.market_profile import check_index_price_plausibility, is_index_symbol
from core.provider_config import load_provider_secrets
from core.security import validate_task_id

logger = logging.getLogger("AcquisitionAPI")

router = APIRouter(
    prefix="/acquisition",
    tags=["Data Acquisition"],
    dependencies=[Depends(require_auth)],
)
router.include_router(_providers_mod.router)

_task_manager: AcquisitionTaskManager | None = None


def _build_provider_registry(settings: Any) -> ProviderRegistry:
    """Backward-compatible wrapper around `acquisition.factory.build_provider_registry`."""
    return build_provider_registry(settings)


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
        registry = build_provider_registry(settings, secrets=secrets)
        eff_concurrency = compute_effective_concurrency(settings, secrets=secrets)
        service = AcquisitionService(registry=registry, storage=storage)
        _task_manager = AcquisitionTaskManager(
            service=service,
            storage=storage,
            concurrency=eff_concurrency,
        )
        try:
            await _task_manager.cleanup_zombies()
        except Exception as sweep_err:
            logger.warning("Initial zombie sweep failed: %s", sweep_err)

    return _task_manager


def reload_task_manager_providers() -> None:
    """Hot-reload registered providers on the active task manager without interrupting jobs."""
    if _task_manager is not None:
        _task_manager.service.registry = build_provider_registry(get_settings())


async def shutdown_task_manager() -> None:
    """Stop active background acquisition tasks and release task manager singleton."""
    global _task_manager
    if _task_manager is not None:
        try:
            await _task_manager.shutdown()
        finally:
            _task_manager = None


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
                        ex_df = (
                            await storage.aread_tail(
                                sym, tf, 5, columns=("symbol", "ts", "close"),
                                end=end_dt + timedelta(days=1),
                            )
                            if hasattr(storage, "aread_tail")
                            else await storage.read_bars(
                                symbol=sym,
                                timeframe=tf,
                                start=datetime(2010, 1, 1, tzinfo=UTC),
                                end=end_dt + timedelta(days=1),
                            )
                        )
                        if not ex_df.is_empty():
                            rc = [
                                float(v)
                                for v in ex_df.tail(5)["close"].to_list()
                                if v is not None
                            ]
                            if rc and not check_index_price_plausibility(sym, rc):
                                continue
                    except Exception as idx_err:
                        logger.warning(
                            "Preflight plausibility check failed for %s: %s",
                            sym,
                            idx_err,
                            exc_info=True,
                        )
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
    allowed_prefs = ("auto", "akshare", "baostock", "yahoo", "stooq", "tushare", "custom", "mock")
    if pref not in allowed_prefs:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Unsupported provider_preference. "
                f"Must be one of {list(allowed_prefs)}."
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
    manager.start_background_task(task_id)
    task_status = await manager.get_task_status(task_id)
    return {
        "task_id": task_id,
        "status": task_status.get("status", "PENDING") if task_status else "PENDING",
        "symbols_count": len(validated_symbols),
        "created_at": task_status.get("created_at", "") if task_status else "",
    }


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
        limit=limit, offset=offset, status=clean_status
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
    if not await manager.get_task_status(clean_task_id):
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
    if not await manager.get_task_status(clean_task_id):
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
    if not await manager.get_task_status(clean_task_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition task '{clean_task_id}' not found.",
        )
    resumed = await manager.resume_task(clean_task_id, background=True)
    msg = (
        "Task resumption initiated in background." if resumed else "Task already in SUCCESS state."
    )
    return {"task_id": clean_task_id, "resumed": resumed, "message": msg}


@router.post(
    "/tasks/{task_id}/retry-failed",
    summary="Retry only failed symbols of an acquisition task",
    dependencies=[Depends(rate_limit_write)],
)
async def retry_failed_acquisition_task(task_id: str) -> dict[str, Any]:
    clean_task_id = validate_task_id(task_id)
    manager = await get_task_manager()
    if not await manager.get_task_status(clean_task_id):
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
            if await is_client_disconnected(request):
                break
            rec = initial if tick == 0 else await manager.get_task_status(clean_task_id)
            if rec is None:
                yield format_sse_error({"task_id": clean_task_id, "error": "NOT_FOUND"})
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
            yield format_sse_event(snapshot)
            if str(rec.get("status", "")).upper() in _TERMINAL_TASK_STATUSES:
                break
            await asyncio.sleep(0.5)

    return create_sse_response(_event_stream())


__all__ = [
    "_ALLOWED_TASK_STATUSES",
    "_DEFAULT_POOL_MEMBERS",
    "_PRESET_DAYS",
    "_TERMINAL_TASK_STATUSES",
    "_build_provider_registry",
    "_classify_probe_exception",
    "_resolve_date_window",
    "_resolve_target_symbols",
    "_task_manager",
    "AcquisitionPoolsResponse",
    "BaseAcquisitionTargetRequest",
    "CreateTaskRequest",
    "MetadataSyncRequest",
    "MetadataSyncResponse",
    "PreflightRequest",
    "PreflightResponse",
    "ProviderTestRequest",
    "ProviderTestResponse",
    "TaskCancelResponse",
    "TaskCreatedResponse",
    "cancel_acquisition_task",
    "cleanup_zombie_tasks",
    "create_acquisition_task",
    "get_acquisition_task_detail",
    "get_providers_health",
    "get_task_manager",
    "list_acquisition_pools",
    "list_acquisition_tasks",
    "pause_acquisition_task",
    "preflight_acquisition",
    "reload_task_manager_providers",
    "resume_acquisition_task",
    "retry_failed_acquisition_task",
    "router",
    "shutdown_task_manager",
    "stream_acquisition_task_events",
    "sync_metadata",
    "test_provider_connectivity",
]

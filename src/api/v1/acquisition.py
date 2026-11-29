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
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.mock_provider import MockProvider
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
from core.provider_config import load_provider_secrets, validate_external_api_url
from core.security import parse_iso_date, validate_date_range, validate_symbol, validate_task_id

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
        registry = ProviderRegistry(
            environment=env_name,
            allow_mock=allow_mock,
        )
        registry.register(AKShareProvider())

        if allow_mock:
            registry.register(MockProvider())

        service = AcquisitionService(registry=registry, storage=storage)
        _task_manager = AcquisitionTaskManager(service=service, storage=storage)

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


class CreateTaskRequest(BaseModel):
    symbols: list[str] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="List of canonical stock symbols, e.g. ['600519.SH']",
    )
    timeframe: str = Field("1d", description="Target timeframe (1d, 1h, etc.)")
    start_date: str | None = Field(None, description="Start date (YYYY-MM-DD)")
    end_date: str | None = Field(None, description="End date (YYYY-MM-DD)")
    provider_preference: str | None = Field(
        "auto", description="Preferred provider ID ('auto', 'akshare', 'mock')"
    )
    force_refresh: bool = Field(False, description="Whether to overwrite existing local data")


class TaskCreatedResponse(BaseModel):
    task_id: str
    status: str
    symbols_count: int
    created_at: str


class TaskCancelResponse(BaseModel):
    task_id: str
    status: str
    message: str


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #


@router.post(
    "/tasks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TaskCreatedResponse,
    summary="Create and start an asynchronous data acquisition task",
    dependencies=[Depends(rate_limit_write)],
)
async def create_acquisition_task(req: CreateTaskRequest) -> dict[str, Any]:
    settings = get_settings()
    if len(req.symbols) > settings.max_task_symbols:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Batch exceeds maximum allowed {settings.max_task_symbols} symbols.",
        )
    validated_symbols = [validate_symbol(s) for s in req.symbols]
    pref = (req.provider_preference or "auto").strip().lower()
    if pref not in ("auto", "akshare", "mock"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unsupported provider_preference. Must be one of ['auto', 'akshare', 'mock'].",
        )
    if pref == "mock" and not settings.mock_data_allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mock data provider is strictly prohibited in the current environment.",
        )

    manager = await get_task_manager()

    try:
        tf = Timeframe(req.timeframe)
    except ValueError as err:
        valid_tfs = [t.value for t in Timeframe]
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported timeframe '{req.timeframe}'. Must be one of {valid_tfs}",
        ) from err

    start_dt = (
        parse_iso_date(req.start_date, field_name="start_date")
        if req.start_date
        else datetime(datetime.now(UTC).year - 1, 1, 1, tzinfo=UTC)
    )
    end_dt = (
        parse_iso_date(req.end_date, field_name="end_date")
        if req.end_date
        else datetime.now(UTC)
    )
    start_dt, end_dt = validate_date_range(
        start_dt, end_dt, max_days=settings.max_history_range_days
    )

    task_id = await manager.create_task(
        symbols=validated_symbols,
        timeframe=tf,
        start_date=start_dt,
        end_date=end_dt,
        params={
            "provider_preference": req.provider_preference,
            "force_refresh": req.force_refresh,
        },
    )

    # Launch background worker
    manager.start_background_task(task_id)

    task_status = await manager.get_task_status(task_id)
    return {
        "task_id": task_id,
        "status": task_status.get("status", "PENDING") if task_status else "PENDING",
        "symbols_count": len(req.symbols),
        "created_at": task_status.get("created_at", "") if task_status else "",
    }


_ALLOWED_TASK_STATUSES = frozenset(
    {"PENDING", "RUNNING", "SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}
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
    tasks = await storage.sqlite.list_acquisition_tasks(
        limit=limit,
        offset=offset,
        status=clean_status,
    )
    return {"tasks": tasks, "limit": limit, "offset": offset, "count": len(tasks)}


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
    "/tasks/{task_id}/resume",
    summary="Directive 5: Resume an interrupted or partially failed task",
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
    {"SUCCESS", "FAILED", "CANCELLED", "PARTIAL_SUCCESS", "INTERRUPTED"}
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
    """Probe AKShare, Tushare, or a custom HTTPS endpoint with SSRF & SSL error mapping."""
    pid = req.provider_id.strip().lower()
    if pid not in {"akshare", "tushare", "custom"}:
        raise InvalidRequestError(
            "Unsupported provider_id. Must be one of ['akshare', 'tushare', 'custom']."
        )

    settings = get_settings()
    secrets = load_provider_secrets(settings)
    checked_at = datetime.now(UTC).isoformat()

    if pid == "akshare":
        provider = AKShareProvider()
        started = time.perf_counter()
        try:
            healthy = await asyncio.wait_for(
                provider.check_health(),
                timeout=req.timeout_seconds,
            )
        except Exception as exc:
            err_code, detail = _classify_probe_exception(exc)
            logger.warning("AKShare connectivity test raised error (%s)", type(exc).__name__)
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
                detail="AKShare upstream reachable.",
                checked_at=checked_at,
            )
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail="AKShare upstream health probe returned unhealthy.",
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

    headers: dict[str, str] = {"User-Agent": "MarketInsightEngine-Probe/0.3"}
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
                "failed_symbols": rec["failed_symbols"],
                "progress_percent": rec["progress_percent"],
                "elapsed_seconds": rec.get("elapsed_seconds"),
                "eta_seconds": rec.get("eta_seconds"),
                "current_symbol": rec.get("current_symbol"),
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

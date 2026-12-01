"""
api/v1/system.py
~~~~~~~~~~~~~~~~
System health, status, and configuration endpoints.

GET /api/v1/system/health   – liveness probe
GET /api/v1/system/info     – runtime info (version, paths, settings summary)
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import platform
import sys
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from config import get_settings
from core.log_stream import get_log_buffer, sanitize_log_text
from core.provider_config import (
    ProviderConfigPublicView,
    ProviderConfigUpdateRequest,
    get_public_provider_config,
    save_provider_config,
    summarize_configured_providers,
)
from core.version import APP_VERSION, STEP_VERSION

router = APIRouter(prefix="/system", tags=["System"])


class HealthResponse(BaseModel):
    status: str
    timestamp: datetime
    version: str
    step: str


class SystemInfoResponse(BaseModel):
    version: str
    step: str
    env: str
    python_version: str
    platform: str
    data_root: str
    gpu_enabled: bool
    max_worker_threads: int


class AuthStatusResponse(BaseModel):
    auth_required: bool
    read_auth_required: bool
    authenticated: bool


@router.get("/health", response_model=HealthResponse, dependencies=[Depends(rate_limit_read)])
async def health() -> HealthResponse:
    """Liveness probe – returns 200 when the service is running."""
    return HealthResponse(
        status="ok",
        timestamp=datetime.now(UTC),
        version=APP_VERSION,
        step=STEP_VERSION,
    )


@router.get(
    "/auth-status",
    response_model=AuthStatusResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def auth_status(request: Request) -> AuthStatusResponse:
    """Local open-access mode: authentication is permanently disabled for out-of-the-box UX."""
    _ = request
    return AuthStatusResponse(
        auth_required=False,
        read_auth_required=False,
        authenticated=True,
    )


@router.get(
    "/info",
    response_model=SystemInfoResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def system_info() -> SystemInfoResponse:
    """Return current runtime configuration summary."""
    s = get_settings()
    return SystemInfoResponse(
        version=APP_VERSION,
        step=STEP_VERSION,
        env=s.env,
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        platform=platform.system(),
        data_root=s.data_root.name,
        gpu_enabled=s.enable_gpu,
        max_worker_threads=s.max_worker_threads,
    )


class SystemOverviewResponse(BaseModel):
    cached_securities_count: int
    covered_symbols_count: int
    latest_bar_date: str | None = None
    watchlist_count: int
    providers: dict[str, dict[str, Any]]


@router.get(
    "/provider-config",
    response_model=ProviderConfigPublicView,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_provider_config() -> ProviderConfigPublicView:
    """Return masked data-source credentials and network settings."""
    return get_public_provider_config(get_settings())


@router.put(
    "/provider-config",
    response_model=ProviderConfigPublicView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_provider_config(req: ProviderConfigUpdateRequest) -> ProviderConfigPublicView:
    """Persist data-source credentials and network settings without disclosing raw tokens."""
    return save_provider_config(req, get_settings())


@router.get(
    "/overview",
    response_model=SystemOverviewResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def system_overview() -> SystemOverviewResponse:
    """Return lightweight local database counts, coverage horizon, and provider summary."""
    storage = await get_storage()
    overview = await storage.sqlite.get_storage_overview()
    providers = summarize_configured_providers(get_settings())
    return SystemOverviewResponse(
        cached_securities_count=int(overview["cached_securities_count"]),
        covered_symbols_count=int(overview["covered_symbols_count"]),
        latest_bar_date=overview["latest_bar_date"],
        watchlist_count=int(overview["watchlist_count"]),
        providers=providers,
    )


class StorageStatsResponse(BaseModel):
    io_profile: str
    effective_io_profile: str
    hot_files: int
    hot_size_mb: float
    cold_files: int
    cold_size_mb: float
    legacy_files: int
    legacy_size_mb: float
    sqlite_size_mb: float
    total_parquet_files: int
    total_size_mb: float
    total_size_gb: float
    disk_quota_gb: float
    quota_usage_pct: float
    quota_exceeded: bool
    hot_retention_days: int
    cold_bucket_count: int
    compression: str
    queue_depth: int
    write_queue_running: bool
    last_compacted_at: str | None = None


class StorageCompactResponse(BaseModel):
    status: str
    compacted_hot_files: int
    migrated_legacy_files: int
    cold_buckets_written: int
    rows_compacted: int
    remaining_hot_files: int
    before_files: int
    after_files: int
    duration_ms: float
    compacted_at: datetime


_storage_compact_api_lock = asyncio.Lock()


@router.get(
    "/storage/stats",
    response_model=StorageStatsResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_storage_stats() -> StorageStatsResponse:
    """Return hot/cold/legacy Parquet tier metrics, disk quota usage, and write-queue state."""
    storage = await get_storage()
    stats = await storage.get_storage_stats()
    return StorageStatsResponse(**stats)


@router.post(
    "/storage/compact",
    response_model=StorageCompactResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def compact_storage(
    force: bool = Query(
        default=False,
        description="Force compacting all hot deltas into cold buckets",
    ),
) -> StorageCompactResponse:
    """Trigger safe hot-to-cold Parquet compaction & SQLite WAL checkpoint."""
    if _storage_compact_api_lock.locked():
        raise HTTPException(
            status_code=409,
            detail="Storage compaction is already running.",
        )
    async with _storage_compact_api_lock:
        storage = await get_storage()
        report = await storage.compact_storage(force=force)
        return StorageCompactResponse(
            status="completed",
            compacted_hot_files=report.compacted_hot_files,
            migrated_legacy_files=report.migrated_legacy_files,
            cold_buckets_written=report.cold_buckets_written,
            rows_compacted=report.rows_compacted,
            remaining_hot_files=report.remaining_hot_files,
            before_files=report.before_files,
            after_files=report.after_files,
            duration_ms=report.duration_ms,
            compacted_at=datetime.now(UTC),
        )


# --------------------------------------------------------------------------- #
# Sanitized Real-Time Logs & Diagnostics Export (0.4.4)
# --------------------------------------------------------------------------- #


class LogEntryItem(BaseModel):
    id: int
    ts: str
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    module: Literal["acquisition", "storage", "api", "system"]
    logger: str
    message: str


class SystemLogsResponse(BaseModel):
    items: list[LogEntryItem]
    total: int
    latest_id: int
    error_count: int
    counts: dict[str, int]


class ExportLogsRequest(BaseModel):
    format: Literal["zip", "txt"] = "zip"
    level: str = Field(default="ALL", max_length=16)
    module: str = Field(default="all", max_length=24)
    q: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=2000, ge=1, le=2000)


@router.get(
    "/logs",
    response_model=SystemLogsResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_system_logs(
    level: str = Query(default="ALL", max_length=16),
    module: str = Query(default="all", max_length=24),
    q: str | None = Query(default=None, max_length=200),
    after_id: int | None = Query(default=None, ge=0),
    limit: int = Query(default=200, ge=1, le=2000),
) -> SystemLogsResponse:
    """Query pre-sanitized runtime logs from the in-memory ring buffer."""
    buf = get_log_buffer()
    data = buf.query(level=level, module=module, q=q, after_id=after_id, limit=limit)
    return SystemLogsResponse(**data)


@router.get(
    "/logs/stream",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def stream_system_logs(
    request: Request,
    level: str = Query(default="ALL", max_length=16),
    module: str = Query(default="all", max_length=24),
    q: str | None = Query(default=None, max_length=200),
    tail: int = Query(default=120, ge=0, le=500),
    max_events: int | None = Query(default=None, ge=1, le=2000),
) -> StreamingResponse:
    """Stream pre-sanitized logs over SSE with optional history tail and periodic heartbeats."""
    buf = get_log_buffer()
    level_filter = level.upper().strip()
    if level_filter == "WARN":
        level_filter = "WARNING"
    module_filter = module.lower().strip()
    needle = sanitize_log_text(q).lower().strip() if q else ""

    def _matches(item_dict: dict[str, Any]) -> bool:
        if level_filter != "ALL" and str(item_dict.get("level", "")) != level_filter:
            return False
        if module_filter != "all" and str(item_dict.get("module", "")) != module_filter:
            return False
        if needle:
            msg_l = str(item_dict.get("message", "")).lower()
            log_l = str(item_dict.get("logger", "")).lower()
            mod_l = str(item_dict.get("module", "")).lower()
            if needle not in msg_l and needle not in log_l and needle not in mod_l:
                return False
        return True

    sub_id, queue, history = buf.subscribe(tail=tail)

    async def _is_disconnected() -> bool:
        with contextlib.suppress(TimeoutError):
            return bool(await asyncio.wait_for(request.is_disconnected(), timeout=0.01))
        return False

    async def _event_stream() -> AsyncIterator[str]:
        sent = 0
        try:
            for item in history:
                payload = item.to_dict()
                if _matches(payload):
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    sent += 1
                    if max_events is not None and sent >= max_events:
                        return

            while True:
                if await _is_disconnected():
                    break
                try:
                    entry = await asyncio.wait_for(queue.get(), timeout=15.0)
                    payload = entry.to_dict()
                    if _matches(payload):
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        sent += 1
                        if max_events is not None and sent >= max_events:
                            return
                except TimeoutError:
                    yield ": heartbeat\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            buf.unsubscribe(sub_id)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/logs/export",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def export_sanitized_diagnostics(
    req: ExportLogsRequest | None = None,
) -> Response:
    """Generate and download a sanitized `.zip` or `.txt` diagnostic bundle."""
    payload = req or ExportLogsRequest()
    settings = get_settings()
    buf = get_log_buffer()
    queried = buf.query(
        level=payload.level,
        module=payload.module,
        q=payload.q,
        limit=payload.limit,
    )

    storage_summary: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        storage = await get_storage()
        storage_summary = await storage.get_storage_stats()

    sanitized_settings = {
        "version": APP_VERSION,
        "env": settings.env,
        "log_level": settings.log_level,
        "data_root": sanitize_log_text(str(settings.data_root)),
        "cache_root": sanitize_log_text(str(settings.cache_root)),
        "storage_io_profile": settings.storage.io_profile,
        "acq_provider_priority": settings.acquisition.provider_priority,
        "acq_history_provider_priority": settings.acquisition.history_provider_priority,
        "acq_fetch_concurrency": settings.acquisition.fetch_concurrency,
        "acq_provider_qps": settings.acquisition.provider_qps,
        "api_token": "***REDACTED***",
    }

    now_dt = datetime.now(UTC)
    stamp = now_dt.strftime("%Y%m%d_%H%M%S")
    log_lines = [
        sanitize_log_text(
            f"{it['ts']} | {it['level']:<7} | {it['module']:<11} | {it['logger']} | {it['message']}"
        )
        for it in queried["items"]
    ]
    logs_text = "\n".join(log_lines) + ("\n" if log_lines else "")

    if payload.format == "txt":
        header = (
            f"# Market Insight Engine v{APP_VERSION} "
            f"Sanitized Diagnostic Log ({now_dt.isoformat()})\n"
            f"# Entries: {len(log_lines)} | Errors: {queried['error_count']}\n\n"
        )
        body_bytes = (header + logs_text).encode("utf-8")
        return Response(
            content=body_bytes,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="mie_logs_{stamp}.txt"',
            },
        )

    mem_zip = io.BytesIO()
    with zipfile.ZipFile(mem_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        summary_doc = {
            "exported_at": now_dt.isoformat(),
            "version": APP_VERSION,
            "python_version": (
                f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
            ),
            "platform": platform.system(),
            "counts": queried["counts"],
            "storage_stats": storage_summary,
        }
        zf.writestr(
            "summary.json",
            sanitize_log_text(json.dumps(summary_doc, indent=2, ensure_ascii=False)),
        )
        zf.writestr(
            "sanitized_config.json",
            sanitize_log_text(json.dumps(sanitized_settings, indent=2, ensure_ascii=False)),
        )
        zf.writestr("logs.txt", logs_text)

    return Response(
        content=mem_zip.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="mie_diagnostics_{stamp}.zip"',
        },
    )

"""
src/api/v1/system_core.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Core system health, runtime info, cache management, quick-check diagnostics,
sanitized real-time logs (SSE via `api.sse`), observability metrics, and
deeply redacted diagnostics export bundle.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata
import io
import json
import logging
import os
import platform
import re
import sys
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

import api.v1.analysis as analysis_api
import api.v1.market as market_api
from acquisition.providers.health import get_provider_health_tracker
from api.auth import is_read_only_mode, require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from api.sse import (
    SSEConnectionCounter,
    create_sse_response,
    format_sse_comment,
    format_sse_event,
    is_client_disconnected,
)
from api.v1.system_providers import _KNOWN_PROVIDERS, _provider_flags
from core.log_stream import get_log_buffer, read_recent_log_file_tail, sanitize_log_text
from core.provider_config import load_provider_secrets, summarize_configured_providers
from core.secret_vault import get_secret_vault
from core.version import APP_VERSION, STEP_VERSION

logger = logging.getLogger(__name__)
_LOGS_SSE_COUNTER = SSEConnectionCounter("sse.logs_active", max_connections=16)

router = APIRouter()


def _facade_settings() -> Any:
    from api.v1 import system as sys_facade  # noqa: PLC0415

    return sys_facade.get_settings()


async def _facade_storage() -> Any:
    from api.v1 import system as sys_facade  # noqa: PLC0415

    return await sys_facade.get_storage()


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
    custom_theme_active: bool = False
    custom_theme_path: str = "config/custom_theme.css"
    effective_io_profile: str = "hdd"
    em_cooldown_seconds: float = 300.0
    proxy_configured: bool = False


class CacheClearResponse(BaseModel):
    status: str = "completed"
    bars_cache_cleared: int = 0
    analytics_cache_cleared: int = 0
    sqlite_read_cache_cleared: int = 0
    cleared_entries: int = 0
    cleared_at: datetime


class SystemOverviewResponse(BaseModel):
    cached_securities_count: int
    covered_symbols_count: int
    latest_bar_date: str | None = None
    watchlist_count: int
    providers: dict[str, dict[str, Any]]


class QuickCheckResponse(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    checked_at_utc: str
    version: str
    step: str
    proxy: dict[str, Any] = Field(default_factory=dict)
    providers: dict[str, Any] = Field(default_factory=dict)
    coverage: dict[str, Any] = Field(default_factory=dict)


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


def _resolve_custom_theme_css_path() -> Path:
    env_theme = os.getenv("MIE_CUSTOM_THEME_PATH", "").strip()
    if env_theme:
        return Path(env_theme).expanduser().resolve()
    env_root = os.getenv("MIE_APP_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if candidate.is_dir():
            return candidate / "config" / "custom_theme.css"
    return Path(__file__).resolve().parent.parent.parent.parent / "config" / "custom_theme.css"


def _is_custom_theme_active(theme_path: Path | None) -> bool:
    if theme_path is None or not theme_path.is_file():
        return False
    try:
        raw = theme_path.read_text(encoding="utf-8")
    except OSError:
        return False
    stripped = re.sub(r"/\*.*?\*/", "", raw, flags=re.DOTALL).strip()
    return bool(stripped)


@router.get("/health", response_model=HealthResponse, dependencies=[Depends(rate_limit_read)])
def health() -> HealthResponse:
    """Liveness probe – returns 200 when the service is running."""
    return HealthResponse(
        status="ok",
        timestamp=datetime.now(UTC),
        version=APP_VERSION,
        step=STEP_VERSION,
    )


@router.get(
    "/info",
    response_model=SystemInfoResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
def system_info() -> SystemInfoResponse:
    """Return current runtime configuration summary without disclosing secret values."""
    s = _facade_settings()
    secrets = load_provider_secrets(s)
    theme_path = _resolve_custom_theme_css_path()
    eff_io = str(
        getattr(market_api._storage_engine, "effective_io_profile", None)
        or s.effective_storage_io_profile
    )
    proxy_configured = bool(
        (secrets.yahoo.proxy_url or "").strip()
        or (secrets.network.http_proxy or "").strip()
        or (secrets.network.https_proxy or "").strip()
        or (s.proxy_url or "").strip()
    )
    em_cd = float(getattr(secrets.governance, "em_cooldown_seconds", s.acq_em_cooldown_seconds))
    return SystemInfoResponse(
        version=APP_VERSION,
        step=STEP_VERSION,
        env=s.env,
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        platform=platform.system(),
        data_root=s.data_root.name,
        gpu_enabled=s.enable_gpu,
        max_worker_threads=s.max_worker_threads,
        custom_theme_active=_is_custom_theme_active(theme_path),
        custom_theme_path="config/custom_theme.css",
        effective_io_profile=eff_io,
        em_cooldown_seconds=em_cd,
        proxy_configured=proxy_configured,
    )


@router.post(
    "/cache/clear",
    response_model=CacheClearResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def clear_system_caches() -> CacheClearResponse:
    """Invalidate in-memory bars, analytics, epoch, and SQLite read caches."""
    analytics_cache = analysis_api._analytics_cache
    analytics_before = len(getattr(analytics_cache, "_cache", {}))
    bars_cleared = int(market_api.invalidate_bars_cache())
    analytics_cache.invalidate_all()

    storage = await _facade_storage()
    epoch_cleared = int(storage.epoch_cache.clear())
    read_cleared = int(storage.sqlite.read_cache.invalidate_all())
    total_cleared = bars_cleared + epoch_cleared + analytics_before + read_cleared
    return CacheClearResponse(
        status="completed",
        bars_cache_cleared=bars_cleared + epoch_cleared,
        analytics_cache_cleared=analytics_before,
        sqlite_read_cache_cleared=read_cleared,
        cleared_entries=total_cleared,
        cleared_at=datetime.now(UTC),
    )


@router.get(
    "/diagnostics/quick-check",
    response_model=QuickCheckResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def diagnostics_quick_check() -> QuickCheckResponse:
    """Lightweight self-check summarizing service, proxy, provider breakers, and data coverage."""
    settings = _facade_settings()
    storage = await _facade_storage()
    tracker = get_provider_health_tracker()

    proxy_url = str(getattr(settings, "proxy_url", "") or "").strip()
    proxy_info: dict[str, Any] = {"configured": bool(proxy_url), "status": "direct"}
    if proxy_url:
        try:
            parsed = urlparse(proxy_url)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if host:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=0.5
                )
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
                proxy_info["status"] = "reachable"
                proxy_info["host"] = host
                proxy_info["port"] = port
            else:
                proxy_info["status"] = "invalid_url"
        except Exception as exc:
            proxy_info["status"] = "unreachable"
            proxy_info["error"] = type(exc).__name__

    flags = _provider_flags(settings)
    snaps = tracker.snapshot(list(_KNOWN_PROVIDERS))
    open_breakers: list[str] = []
    provider_items: list[dict[str, Any]] = []
    for s in snaps:
        pid = str(s["provider_id"])
        enabled, configured = flags.get(pid, (True, True))
        if s["circuit_state"] == "open":
            open_breakers.append(pid)
        provider_items.append(
            {
                "provider_id": pid,
                "enabled": enabled,
                "configured": configured,
                "circuit_state": s["circuit_state"],
                "cooldown_remaining_seconds": s["cooldown_remaining_seconds"],
                "consecutive_failures": s["consecutive_failures"],
            }
        )
    em_active, em_rem, _em_reason = tracker.get_subchannel_cooldown("akshare:em_push2")

    overview = await storage.sqlite.get_storage_overview()
    region_counts = await storage.sqlite.get_region_counts()
    cached_cnt = int(overview.get("cached_securities_count", overview.get("securities_count", 0)))
    covered_cnt = int(overview.get("covered_symbols_count", overview.get("covered_symbols", 0)))
    coverage_info = {
        "cached_securities_count": cached_cnt,
        "covered_symbols_count": covered_cnt,
        "securities_count": cached_cnt,
        "covered_symbols": covered_cnt,
        "watchlist_count": int(overview.get("watchlist_count", 0)),
        "region_counts": region_counts,
    }

    degraded = bool(
        open_breakers
        or em_active
        or proxy_info.get("status") in ("unreachable", "invalid_url")
    )
    return QuickCheckResponse(
        status="degraded" if degraded else "ok",
        checked_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        version=APP_VERSION,
        step=STEP_VERSION,
        proxy=proxy_info,
        providers={
            "open_breakers": open_breakers,
            "eastmoney_cooldown_active": em_active,
            "eastmoney_cooldown_seconds": round(em_rem, 1),
            "items": provider_items,
        },
        coverage=coverage_info,
    )


@router.get(
    "/overview",
    response_model=SystemOverviewResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def system_overview() -> SystemOverviewResponse:
    """Return lightweight local database counts, coverage horizon, and provider summary."""
    storage = await _facade_storage()
    hit, cached = storage.sqlite.read_cache.get_entry("overview:system")
    if hit:
        return SystemOverviewResponse(**cached)
    overview = await storage.sqlite.get_storage_overview()
    providers = summarize_configured_providers(_facade_settings())
    payload = {
        "cached_securities_count": int(overview["cached_securities_count"]),
        "covered_symbols_count": int(overview["covered_symbols_count"]),
        "latest_bar_date": overview["latest_bar_date"],
        "watchlist_count": int(overview["watchlist_count"]),
        "providers": providers,
    }
    storage.sqlite.read_cache.set("overview:system", payload)
    return SystemOverviewResponse(**payload)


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
    """Query pre-sanitized runtime logs from RAM ring buffer (with HDD-safe file tail fallback)."""
    buf = get_log_buffer()
    data = buf.query(level=level, module=module, q=q, after_id=after_id, limit=limit)
    if data["total"] == 0 and data["latest_id"] == 0 and after_id is None:
        logs_dir = _facade_settings().data_root.parent / "logs"
        if logs_dir.is_dir():
            data = await asyncio.to_thread(
                read_recent_log_file_tail,
                logs_dir,
                level=level,
                module=module,
                q=q,
                after_id=after_id,
                limit=limit,
            )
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
    if not _LOGS_SSE_COUNTER.try_acquire():
        buf.unsubscribe(sub_id)
        raise HTTPException(
            status_code=429,
            detail="Too many concurrent log stream subscribers.",
        )

    async def _event_stream() -> AsyncIterator[str]:
        sent = 0
        try:
            for item in history:
                payload = item.to_dict()
                if _matches(payload):
                    yield format_sse_event(payload)
                    sent += 1
                    if max_events is not None and sent >= max_events:
                        return

            while True:
                if await is_client_disconnected(request):
                    break
                try:
                    entry = await asyncio.wait_for(queue.get(), timeout=15.0)
                    payload = entry.to_dict()
                    if _matches(payload):
                        yield format_sse_event(payload)
                        sent += 1
                        if max_events is not None and sent >= max_events:
                            return
                except TimeoutError:
                    yield format_sse_comment("heartbeat")
        except asyncio.CancelledError:
            raise
        finally:
            buf.unsubscribe(sub_id)
            _LOGS_SSE_COUNTER.release()

    return create_sse_response(_event_stream())


@router.post(
    "/logs/export",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def export_sanitized_diagnostics(
    req: ExportLogsRequest | None = None,
) -> Response:
    """Generate and download a sanitized `.zip` or `.txt` diagnostic bundle."""
    payload = req or ExportLogsRequest()
    settings = _facade_settings()
    buf = get_log_buffer()
    queried = buf.query(
        level=payload.level,
        module=payload.module,
        q=payload.q,
        limit=payload.limit,
    )

    storage_summary: dict[str, Any] = {}
    try:
        storage = await _facade_storage()
        storage_summary = await storage.get_storage_stats()
    except Exception as exc:
        logger.warning("Diagnostics log export skipped storage stats: %s", exc, exc_info=True)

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
        return Response(
            content=(header + logs_text).encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="mie_logs_{stamp}.txt"'},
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
        headers={"Content-Disposition": f'attachment; filename="mie_diagnostics_{stamp}.zip"'},
    )


def _safe_pkg_version(dist_name: str) -> str:
    try:
        return importlib.metadata.version(dist_name)
    except Exception:
        return "unknown"


async def _collect_live_metrics_payload() -> dict[str, Any]:
    from api.v1.market import get_active_market_sse_connections  # noqa: PLC0415
    from api.v1.ml import get_active_ml_sse_connections  # noqa: PLC0415
    from core.executors import get_runtime_executors  # noqa: PLC0415
    from core.metrics import get_metrics_registry  # noqa: PLC0415

    reg = get_metrics_registry()
    exec_stats = get_runtime_executors().stats
    mkt_sse = get_active_market_sse_connections()
    ml_sse = get_active_ml_sse_connections()
    reg.set_gauge("sse.market_active", float(mkt_sse))
    reg.set_gauge("sse.ml_active", float(ml_sse))
    for bkt in ("io", "compute", "inference", "training"):
        reg.set_gauge(f"executor.{bkt}_pending", float(int(exec_stats.get(f"{bkt}_pending", 0))))

    storage: Any = None
    with contextlib.suppress(Exception):
        storage = await _facade_storage()
    if storage is not None and hasattr(storage, "parquet"):
        with contextlib.suppress(Exception):
            hot_cnt = await asyncio.to_thread(storage.parquet.count_hot_parquet_files)
            reg.set_gauge("storage.parquet_hot_files", float(hot_cnt))

    snap = reg.snapshot()
    providers_raw = get_provider_health_tracker().snapshot()
    providers_summary = [
        {
            "provider_id": p["provider_id"],
            "circuit_state": p["circuit_state"],
            "success_rate_pct": p["success_rate_pct"],
            "avg_latency_ms": p["avg_latency_ms"],
            "success_count": p["success_count"],
            "failure_count": p["failure_count"],
            "consecutive_failures": p["consecutive_failures"],
        }
        for p in providers_raw
    ]
    return {
        "app_version": APP_VERSION,
        "uptime_seconds": snap["uptime_seconds"],
        "latencies": snap["latencies"],
        "counters": snap["counters"],
        "gauges": snap["gauges"],
        "cache_hit_rate": snap["cache_hit_rate"],
        "executors": exec_stats,
        "sse": {
            "market_active": mkt_sse,
            "ml_active": ml_sse,
            "total_active": mkt_sse + ml_sse,
        },
        "providers_summary": providers_summary,
    }


@router.get(
    "/metrics",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_system_metrics() -> dict[str, Any]:
    """Return structured in-memory observability metrics snapshot (`v0.9.12`)."""
    return await _collect_live_metrics_payload()


@router.get(
    "/diagnostics/export",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def export_redacted_diagnostics_bundle() -> Response:
    """Export a deeply redacted JSON diagnostics bundle (`v0.9.12`)."""
    from core.metrics import redact_diagnostics_payload, redact_text_for_diagnostics  # noqa: PLC0415
    from storage.sqlite_meta import LATEST_SCHEMA_VERSION  # noqa: PLC0415

    settings = _facade_settings()
    storage = await _facade_storage()
    metrics_payload = await _collect_live_metrics_payload()

    safe_config = {
        "env": str(settings.env),
        "storage_io_profile": str(settings.effective_storage_io_profile),
        "storage_hot_retention_days": int(settings.storage_hot_retention_days),
        "storage_intraday_retention_days": int(settings.storage_intraday_retention_days),
        "storage_compaction_compression": str(settings.storage_compaction_compression),
        "storage_disk_quota_gb": float(settings.storage_disk_quota_gb),
        "max_worker_threads": int(settings.max_worker_threads),
        "max_cpu_percent": float(settings.max_cpu_percent),
        "cache_max_size": int(settings.cache_max_size),
        "cache_ttl_seconds": int(settings.cache_ttl_seconds),
        "ml_max_concurrent_training": int(settings.ml_max_concurrent_training),
        "proxy_configured": bool(settings.proxy_url),
        "api_token_configured": bool(settings.api_token),
        "enforce_api_token": bool(settings.enforce_api_token),
        "read_only_mode": bool(is_read_only_mode(settings)),
    }

    schedules_summary: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        for s in await storage.sqlite.list_maintenance_schedules():
            schedules_summary.append(
                {
                    "job_id": str(s.get("job_id") or ""),
                    "enabled": bool(s.get("enabled")),
                    "interval_seconds": int(s.get("interval_seconds") or 0),
                    "last_status": str(s.get("last_status") or "IDLE"),
                    "last_run_at": s.get("last_run_at"),
                }
            )

    quarantine_count = 0
    with contextlib.suppress(Exception):
        if hasattr(storage.sqlite, "get_quarantine_summary"):
            q_sum = await storage.sqlite.get_quarantine_summary()
            quarantine_count = int(q_sum.get("total_unresolved", q_sum.get("total", 0)))
        elif hasattr(storage.sqlite, "list_quarantine_records"):
            q_rows = await storage.sqlite.list_quarantine_records(limit=500)
            quarantine_count = len(q_rows)

    vault_info = get_secret_vault(settings).status()
    pin_rec = await storage.sqlite.get_security_state("pin_hash")
    security_summary = {
        "vault_backend": str(vault_info.get("backend") or "unknown"),
        "vault_entry_count": int(vault_info.get("entry_count") or 0),
        "read_only_mode": bool(is_read_only_mode(settings)),
        "pin_enabled": bool(pin_rec and pin_rec.get("hash")),
    }

    raw_logs: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        buf_data = get_log_buffer().query(level=None, limit=500)
        raw_logs = [
            entry
            for entry in (buf_data.get("items") or [])
            if str(entry.get("level") or "").upper() in ("WARNING", "ERROR")
        ][-100:]
    if not raw_logs:
        logs_dir = settings.data_root.parent / "logs"
        if logs_dir.is_dir():
            with contextlib.suppress(Exception):
                tail_data = await asyncio.to_thread(
                    read_recent_log_file_tail, logs_dir, level=None, limit=500
                )
                raw_logs = [
                    entry
                    for entry in (tail_data.get("items") or [])
                    if str(entry.get("level") or "").upper() in ("WARNING", "ERROR")
                ][-100:]

    safe_log_tail = [
        {
            "timestamp": str(entry.get("ts") or ""),
            "level": str(entry.get("level") or "WARNING"),
            "module": str(entry.get("module") or ""),
            "message": redact_text_for_diagnostics(
                sanitize_log_text(str(entry.get("message") or ""))
            )[:400],
        }
        for entry in raw_logs[-100:]
    ]

    bundle: dict[str, Any] = {
        "bundle_schema": "mie.diagnostics.v1",
        "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "redaction_notice": (
            "All API keys, tokens, passwords, PINs, vault contents, auth headers, "
            "local user paths, and personal portfolio data have been stripped."
        ),
        "environment": {
            "app_version": APP_VERSION,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "schema_version": LATEST_SCHEMA_VERSION,
            "libraries": {
                "fastapi": _safe_pkg_version("fastapi"),
                "polars": _safe_pkg_version("polars"),
                "pyarrow": _safe_pkg_version("pyarrow"),
                "duckdb": _safe_pkg_version("duckdb"),
                "aiosqlite": _safe_pkg_version("aiosqlite"),
                "pydantic": _safe_pkg_version("pydantic"),
            },
        },
        "config": safe_config,
        "metrics": metrics_payload,
        "schedules_summary": schedules_summary,
        "quarantine_summary": {"count": quarantine_count},
        "security_summary": security_summary,
        "recent_error_logs": safe_log_tail,
    }

    safe_bundle = redact_diagnostics_payload(bundle)
    ts_tag = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    filename = f"mie_diagnostics_{APP_VERSION}_{ts_tag}.json"
    return Response(
        content=json.dumps(safe_bundle, indent=2, ensure_ascii=False).encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-MIE-Redacted": "true",
        },
    )

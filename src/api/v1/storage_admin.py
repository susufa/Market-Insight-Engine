"""
src/api/v1/storage_admin.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
Storage stats/compaction/intraday prune, automated maintenance schedules,
and Data Quality / Quarantine center routes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from acquisition.scheduler import AcquisitionScheduler, get_scheduler
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from storage.read_cache import CACHE_PREFIX_OVERVIEW, CACHE_PREFIX_STORAGE

logger = logging.getLogger(__name__)

router = APIRouter()
storage_router = APIRouter(prefix="/storage", tags=["Storage"])

_storage_compact_api_lock = asyncio.Lock()


async def _facade_storage() -> Any:
    from api.v1 import system as sys_facade  # noqa: PLC0415

    return await sys_facade.get_storage()


class IntradayStorageSummary(BaseModel):
    file_count: int = 0
    symbol_count: int = 0
    symbols: list[str] = Field(default_factory=list)
    size_mb: float = 0.0
    retention_days: int = 30
    retention_1m_days: int = 5
    max_symbols: int = 50
    max_total_mb: int = 256
    on_demand_only: bool = True


class IntradayPruneResponse(BaseModel):
    status: str = "completed"
    deleted_files: int
    trimmed_files: int = 0
    reclaimed_bytes: int
    cutoff_day: str
    remaining_files: int
    symbol_count: int = 0
    size_mb: float = 0.0


class StorageStatsResponse(BaseModel):
    io_profile: str
    effective_io_profile: str
    hot_files: int
    hot_size_mb: float
    cold_files: int
    cold_size_mb: float
    legacy_files: int
    legacy_size_mb: float
    daily_size_mb: float = 0.0
    intraday_files: int = 0
    intraday_size_mb: float = 0.0
    raw_files: int = 0
    raw_size_mb: float = 0.0
    models_files: int = 0
    models_size_mb: float = 0.0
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
    intraday: IntradayStorageSummary = Field(default_factory=IntradayStorageSummary)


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


@router.get(
    "/storage/stats",
    response_model=StorageStatsResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_storage_stats() -> StorageStatsResponse:
    """Return hot/cold/legacy Parquet tier metrics, disk quota usage, and write-queue state."""
    storage = await _facade_storage()
    hit, cached = storage.sqlite.read_cache.get_entry("storage:stats")
    if hit:
        return StorageStatsResponse(**cached)
    stats = await storage.get_storage_stats()
    storage.sqlite.read_cache.set("storage:stats", stats)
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
        storage = await _facade_storage()
        report = await storage.compact_storage(force=force)
        storage.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        storage.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_STORAGE)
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


async def _run_intraday_prune(dry_run: bool = False) -> IntradayPruneResponse:
    storage = await _facade_storage()
    report = await storage.prune_expired_intraday(dry_run=dry_run)
    storage.sqlite.read_cache.invalidate_prefix("storage:")
    return IntradayPruneResponse(status="completed", **report)


@storage_router.post(
    "/intraday/prune",
    response_model=IntradayPruneResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def prune_intraday_storage(
    dry_run: bool = Query(default=False, description="Estimate cleanup without deleting files"),
) -> IntradayPruneResponse:
    """Prune expired/LRU-evicted files from `data/parquet/intraday/`."""
    return await _run_intraday_prune(dry_run=dry_run)


@router.post(
    "/storage/intraday/prune",
    response_model=IntradayPruneResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def prune_intraday_storage_alias(
    dry_run: bool = Query(default=False, description="Estimate cleanup without deleting files"),
) -> IntradayPruneResponse:
    """System-scoped alias for pruning `data/parquet/intraday/`."""
    return await _run_intraday_prune(dry_run=dry_run)


# --------------------------------------------------------------------------- #
# Automated Maintenance Schedules & Data Quality / Quarantine Center (0.9.3)
# --------------------------------------------------------------------------- #


class MaintenanceScheduleItem(BaseModel):
    job_id: str
    enabled: bool
    interval_seconds: int
    cron_expr: str | None = None
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_status: str = "IDLE"
    last_summary: dict[str, Any] = Field(default_factory=dict)
    updated_at: str = ""


class MaintenanceScheduleListResponse(BaseModel):
    items: list[MaintenanceScheduleItem] = Field(default_factory=list)


class UpdateScheduleRequest(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = Field(default=None, ge=60, le=604800)
    cron_expr: str | None = Field(default=None, max_length=64)


class RunScheduleResponse(BaseModel):
    status: str = "completed"
    schedule: MaintenanceScheduleItem
    result: dict[str, Any] = Field(default_factory=dict)


class QualityReportItem(BaseModel):
    report_id: str
    symbol: str
    timeframe: str
    status: str
    total_bars_checked: int
    violation_count: int
    violations: list[dict[str, Any]] = Field(default_factory=list)
    checked_at: str
    source_id: str = ""
    quarantine_id: str | None = None


class QualityReportListResponse(BaseModel):
    items: list[QualityReportItem] = Field(default_factory=list)
    total: int = 0


class QualitySummaryResponse(BaseModel):
    total_reports: int = 0
    pass_count: int = 0
    warning_count: int = 0
    reject_count: int = 0
    active_quarantine_count: int = 0
    quarantine_counts: dict[str, int] = Field(default_factory=dict)
    latest_checked_at: str | None = None


class QuarantineRecordItem(BaseModel):
    quarantine_id: str
    report_id: str | None = None
    symbol: str
    market: str
    timeframe: str
    provider_id: str = ""
    status: str = "QUARANTINED"
    row_count: int = 0
    reason_summary: str = ""
    violations: list[dict[str, Any]] = Field(default_factory=list)
    parquet_path: str | None = None
    report_path: str | None = None
    created_at: str = ""
    resolved_at: str | None = None
    resolution_note: str | None = None


class QuarantineListResponse(BaseModel):
    items: list[QuarantineRecordItem] = Field(default_factory=list)
    total: int = 0


class QuarantineActionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=300)


class QuarantineActionResponse(BaseModel):
    status: str = "completed"
    record: QuarantineRecordItem
    task_id: str | None = None
    released_rows: int = 0


async def _resolve_configured_scheduler() -> AcquisitionScheduler:
    import api.v1.acquisition as acquisition_api  # noqa: PLC0415

    return get_scheduler(
        storage_provider=_facade_storage,
        task_manager_provider=acquisition_api.get_task_manager,
    )


def _safe_cleanup_quarantine_files(record: dict[str, Any], quarantine_root: Path) -> None:
    root_res = quarantine_root.resolve()
    for key in ("parquet_path", "report_path"):
        raw_p = record.get(key)
        if not raw_p:
            continue
        with contextlib.suppress(OSError):
            cand = Path(str(raw_p)).resolve()
            if cand.is_relative_to(root_res) and cand.is_file():
                cand.unlink(missing_ok=True)


@router.get(
    "/schedules",
    response_model=MaintenanceScheduleListResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_maintenance_schedules() -> MaintenanceScheduleListResponse:
    """List persistent background maintenance schedule jobs and runtime status."""
    storage = await _facade_storage()
    rows = await storage.sqlite.list_maintenance_schedules()
    return MaintenanceScheduleListResponse(items=[MaintenanceScheduleItem(**r) for r in rows])


@router.put(
    "/schedules/{job_id}",
    response_model=MaintenanceScheduleItem,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_maintenance_schedule(
    job_id: str,
    payload: UpdateScheduleRequest,
) -> MaintenanceScheduleItem:
    """Enable/disable or update interval/cron configuration for a maintenance job."""
    storage = await _facade_storage()
    next_run_iso: str | None = None
    if payload.interval_seconds is not None:
        next_run_iso = (
            datetime.now(UTC) + timedelta(seconds=int(payload.interval_seconds))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
    updated = await storage.sqlite.update_maintenance_schedule(
        job_id,
        enabled=payload.enabled,
        interval_seconds=payload.interval_seconds,
        cron_expr=payload.cron_expr,
        next_run_at=next_run_iso,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Maintenance job '{job_id}' not found.")
    return MaintenanceScheduleItem(**updated)


@router.post(
    "/schedules/{job_id}/run",
    response_model=RunScheduleResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def run_maintenance_schedule_now(job_id: str) -> RunScheduleResponse:
    """Trigger immediate execution of a maintenance schedule job."""
    storage = await _facade_storage()
    existing = await storage.sqlite.get_maintenance_schedule(job_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Maintenance job '{job_id}' not found.")
    sched = await _resolve_configured_scheduler()
    sched._storage = storage
    out = await sched.run_job_now(job_id, manual=True)
    return RunScheduleResponse(
        status="completed",
        schedule=MaintenanceScheduleItem(**out["schedule"]),
        result=out["result"],
    )


@router.get(
    "/quality/summary",
    response_model=QualitySummaryResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_quality_summary() -> QualitySummaryResponse:
    """Return aggregate Data Quality status counts and active quarantine count."""
    storage = await _facade_storage()
    return QualitySummaryResponse(**(await storage.sqlite.get_quality_summary()))


@router.get(
    "/quality/reports",
    response_model=QualityReportListResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_quality_reports(
    symbol: str | None = Query(default=None, max_length=24),
    status: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> QualityReportListResponse:
    """Query recent Data Quality inspection reports."""
    storage = await _facade_storage()
    items, total = await storage.sqlite.list_quality_reports(
        symbol=symbol, status=status, limit=limit, offset=offset
    )
    return QualityReportListResponse(
        items=[QualityReportItem(**it) for it in items],
        total=total,
    )


@router.get(
    "/quarantine",
    response_model=QuarantineListResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_quarantine_records(
    symbol: str | None = Query(default=None, max_length=24),
    status: str | None = Query(default="QUARANTINED", max_length=16),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> QuarantineListResponse:
    """List quarantined acquisition batches awaiting review, re-fetch, or dismissal."""
    storage = await _facade_storage()
    items, total = await storage.sqlite.list_quarantine_records(
        symbol=symbol, status=status, limit=limit, offset=offset
    )
    return QuarantineListResponse(
        items=[QuarantineRecordItem(**it) for it in items],
        total=total,
    )


@router.get(
    "/quarantine/{quarantine_id}",
    response_model=QuarantineRecordItem,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_quarantine_record(quarantine_id: str) -> QuarantineRecordItem:
    """Inspect a single quarantine record and its DQ violation breakdown."""
    storage = await _facade_storage()
    rec = await storage.sqlite.get_quarantine_record(quarantine_id)
    if rec is None:
        raise HTTPException(
            status_code=404, detail=f"Quarantine record '{quarantine_id}' not found."
        )
    return QuarantineRecordItem(**rec)


@router.post(
    "/quarantine/{quarantine_id}/refetch",
    response_model=QuarantineActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def refetch_quarantined_symbol(
    quarantine_id: str,
    payload: QuarantineActionRequest | None = None,
) -> QuarantineActionResponse:
    """Trigger fresh acquisition task for a quarantined symbol and mark record REFETCHED."""
    import api.v1.acquisition as acquisition_api  # noqa: PLC0415
    from core.entities import Timeframe  # noqa: PLC0415

    storage = await _facade_storage()
    rec = await storage.sqlite.get_quarantine_record(quarantine_id)
    if rec is None:
        raise HTTPException(
            status_code=404, detail=f"Quarantine record '{quarantine_id}' not found."
        )

    tm = await acquisition_api.get_task_manager()
    try:
        tf = Timeframe(str(rec["timeframe"]))
    except ValueError:
        tf = Timeframe.D1
    now_utc = datetime.now(UTC)
    task_id = await tm.create_task(
        symbols=[str(rec["symbol"])],
        timeframe=tf,
        start_date=now_utc - timedelta(days=30),
        end_date=now_utc,
        params={
            "trigger": "quarantine_refetch",
            "quarantine_id": quarantine_id,
            "force_refresh": True,
        },
    )
    tm.start_background_task(task_id)

    note = (payload.note if payload and payload.note else None) or f"Refetch task queued: {task_id}"
    updated = await storage.sqlite.update_quarantine_status(
        quarantine_id, status="REFETCHED", resolution_note=note
    )
    assert updated is not None
    return QuarantineActionResponse(
        status="completed",
        record=QuarantineRecordItem(**updated),
        task_id=task_id,
    )


@router.post(
    "/quarantine/{quarantine_id}/release",
    response_model=QuarantineActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def release_quarantined_record(
    quarantine_id: str,
    payload: QuarantineActionRequest | None = None,
) -> QuarantineActionResponse:
    """Mark quarantine item RELEASED (writing valid deduplicated bars if recoverable)."""
    import polars as pl  # noqa: PLC0415

    from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe  # noqa: PLC0415

    storage = await _facade_storage()
    rec = await storage.sqlite.get_quarantine_record(quarantine_id)
    if rec is None:
        raise HTTPException(
            status_code=404, detail=f"Quarantine record '{quarantine_id}' not found."
        )

    released_rows = 0
    raw_pq = rec.get("parquet_path")
    if raw_pq:
        root_res = storage.parquet.quarantine_dir.resolve()
        try:
            cand = Path(str(raw_pq)).resolve()
            if cand.is_relative_to(root_res) and cand.is_file():
                df = pl.read_parquet(cand).unique(subset=["ts"], keep="last").sort("ts")
                bars_out: list[MarketBar] = []
                for row in df.iter_rows(named=True):
                    try:
                        raw_origin = str(row.get("data_origin") or "").strip().lower()
                        try:
                            resolved_origin = (
                                DataOrigin(raw_origin) if raw_origin else DataOrigin.UNKNOWN
                            )
                        except ValueError:
                            resolved_origin = DataOrigin.UNKNOWN
                        bars_out.append(
                            MarketBar(
                                symbol=str(row["symbol"]),
                                timeframe=Timeframe(str(row["timeframe"])),
                                adj_type=AdjustType(str(row.get("adj_type", "none"))),
                                ts=row["ts"],
                                open=float(row["open"]),
                                high=float(row["high"]),
                                low=float(row["low"]),
                                close=float(row["close"]),
                                volume=float(row["volume"]),
                                amount=float(row["amount"]),
                                source_id=str(
                                    row.get("source_id")
                                    or rec.get("provider_id")
                                    or "quarantine_release"
                                ),
                                data_origin=resolved_origin,
                            )
                        )
                    except Exception:
                        continue
                if bars_out:
                    await storage.write_bars(bars_out)
                    released_rows = len(bars_out)
        except Exception as rel_err:
            logger.warning(
                "Quarantine release failed reading %s: %s",
                quarantine_id,
                rel_err,
                exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Failed to release quarantine item '{quarantine_id}'; "
                    "record remains quarantined."
                ),
            ) from rel_err

    note = (
        (payload.note if payload and payload.note else None)
        or "Released by administrator review."
    )
    updated = await storage.sqlite.update_quarantine_status(
        quarantine_id, status="RELEASED", resolution_note=note
    )
    assert updated is not None
    return QuarantineActionResponse(
        status="completed",
        record=QuarantineRecordItem(**updated),
        released_rows=released_rows,
    )


@router.post(
    "/quarantine/{quarantine_id}/dismiss",
    response_model=QuarantineActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def dismiss_quarantined_record(
    quarantine_id: str,
    payload: QuarantineActionRequest | None = None,
) -> QuarantineActionResponse:
    """Ignore/dismiss a quarantined batch and remove orphaned quarantine files on disk."""
    storage = await _facade_storage()
    rec = await storage.sqlite.get_quarantine_record(quarantine_id)
    if rec is None:
        raise HTTPException(
            status_code=404, detail=f"Quarantine record '{quarantine_id}' not found."
        )
    _safe_cleanup_quarantine_files(rec, storage.parquet.quarantine_dir)
    note = (payload.note if payload and payload.note else None) or "Dismissed by administrator."
    updated = await storage.sqlite.update_quarantine_status(
        quarantine_id, status="DISMISSED", resolution_note=note
    )
    assert updated is not None
    return QuarantineActionResponse(
        status="completed",
        record=QuarantineRecordItem(**updated),
    )

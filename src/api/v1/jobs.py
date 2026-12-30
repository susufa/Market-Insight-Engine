"""
src/api/v1/jobs.py
~~~~~~~~~~~~~~~~~~
Unified Global Background Job Center API (`v0.10.5`, B-1).
Aggregates `acquisition_tasks`, `ml_training_tasks`, and `prediction_tasks`
behind a single snapshot endpoint and an aggregated SSE stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from api.auth import require_auth
from api.container import AppContainer, get_container
from api.rate_limit import rate_limit_read
from api.sse import (
    SERVER_INSTANCE_ID,
    SSEConnectionCounter,
    create_sse_response,
    format_sse_comment,
    format_sse_event,
    is_client_disconnected,
)
from api.v1.market import get_storage
from api.v1.prediction import get_execution_manager_with_store
from models.training_manager import get_training_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/jobs", tags=["jobs"])

_ACQ_ACTIVE = frozenset({"PENDING", "RUNNING"})
_ML_ACTIVE = frozenset({"queued", "running", "cancelling"})
_PRED_ACTIVE = frozenset({"pending", "running", "cancel_requested"})
_JOBS_SSE_COUNTER = SSEConnectionCounter("sse.jobs_active", max_connections=16)


def _merge_active_first(
    active_rows: list[dict[str, Any]],
    recent_rows: list[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """Keep all active tasks visible alongside paginated history without duplicates."""
    by_id: dict[str, dict[str, Any]] = {}
    for row in active_rows:
        tid = str(row.get("task_id") or "")
        if tid:
            by_id[tid] = row
    ordered = list(by_id.values())
    for row in recent_rows:
        tid = str(row.get("task_id") or "")
        if tid and tid not in by_id:
            by_id[tid] = row
            ordered.append(row)
        if len(ordered) >= max(limit, len(active_rows)):
            break
    return ordered


async def build_unified_jobs_snapshot(
    limit: int = 20,
    *,
    version: int | None = None,
    storage: Any | None = None,
    acq_mgr: Any | None = None,
) -> dict[str, Any]:
    """Collect active-first snapshots and independent full active counts across all job domains."""
    del acq_mgr
    storage = storage if storage is not None else await get_storage()
    acq_recent = await storage.sqlite.list_acquisition_tasks(limit=limit, offset=0)
    list_active_acq = getattr(storage.sqlite, "list_active_acquisition_tasks", None)
    acq_active_rows = (
        await list_active_acq(limit=500)
        if callable(list_active_acq)
        else [r for r in acq_recent if str(r.get("status") or "").upper() in _ACQ_ACTIVE]
    )
    count_active_acq = getattr(storage.sqlite, "count_active_acquisition_tasks", None)
    acq_active = (
        int(await count_active_acq())
        if callable(count_active_acq)
        else len(acq_active_rows)
    )
    acq_rows = _merge_active_first(acq_active_rows, acq_recent, limit=limit)

    mgr = get_training_manager()
    ml_recent = await mgr.list_tasks(storage, limit=limit)
    list_active_ml = getattr(mgr, "list_active_tasks", None)
    ml_active_rows = (
        await list_active_ml(storage, limit=500)
        if callable(list_active_ml)
        else [r for r in ml_recent if str(r.get("status") or "").lower() in _ML_ACTIVE]
    )
    count_active_ml = getattr(mgr, "count_active_tasks", None)
    ml_active = (
        int(await count_active_ml(storage))
        if callable(count_active_ml)
        else len(ml_active_rows)
    )
    ml_rows = _merge_active_first(ml_active_rows, ml_recent, limit=limit)

    executor = await get_execution_manager_with_store()
    pred_recent_infos = await executor.list_tasks_persisted(limit=limit)
    pred_recent = [p.model_dump(mode="json") for p in pred_recent_infos]
    list_active_pred = getattr(executor, "list_active_tasks_persisted", None)
    if callable(list_active_pred):
        pred_active_infos = await list_active_pred(limit=500)
        pred_active_rows = [p.model_dump(mode="json") for p in pred_active_infos]
    else:
        pred_active_rows = [
            r for r in pred_recent
            if str(r.get("status") or "").lower() in _PRED_ACTIVE or bool(r.get("worker_active"))
        ]
    count_active_pred = getattr(executor, "count_active_tasks_persisted", None)
    pred_active = (
        int(await count_active_pred())
        if callable(count_active_pred)
        else len(pred_active_rows)
    )
    pred_rows = _merge_active_first(pred_active_rows, pred_recent, limit=limit)

    snap: dict[str, Any] = {
        "acquisition": acq_rows,
        "training": ml_rows,
        "prediction": pred_rows,
        "active_counts": {
            "acquisition": acq_active,
            "training": ml_active,
            "prediction": pred_active,
        },
        "active_count": acq_active + ml_active + pred_active,
        "instance_id": SERVER_INSTANCE_ID,
        "limit": limit,
        "ts": datetime.now(UTC).isoformat(),
    }
    if version is not None:
        snap["version"] = int(version)
    return snap


def _snapshot_signature(snap: dict[str, Any]) -> str:
    """Compute change signature over ALL visible rows and full active counts (no [:12] cap)."""
    compact = {
        "a": [
            (
                r.get("task_id"),
                r.get("status"),
                r.get("completed_symbols"),
                r.get("failed_symbols"),
                r.get("skipped_symbols"),
                r.get("current_symbol"),
            )
            for r in snap["acquisition"]
        ],
        "m": [
            (
                r.get("task_id"),
                r.get("status"),
                r.get("stage"),
                r.get("progress_pct"),
                r.get("current_fold"),
                r.get("error"),
            )
            for r in snap["training"]
        ],
        "p": [
            (
                r.get("task_id"),
                r.get("status"),
                r.get("stage"),
                r.get("worker_active"),
                r.get("cancel_requested"),
                r.get("error"),
            )
            for r in snap["prediction"]
        ],
        "c": snap["active_counts"],
    }
    return hashlib.sha256(json.dumps(compact, sort_keys=True).encode("utf-8")).hexdigest()[:16]


@dataclass(eq=False)
class _JobsSubscription:
    limit: int
    queue: asyncio.Queue[dict[str, Any]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=8)
    )
    last_sig: str | None = None

    def push(self, snap: dict[str, Any]) -> None:
        if self.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
                _JOBS_SSE_COUNTER.record_drop(1)
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(snap)


class UnifiedJobsHub:
    """Shared single-collector broadcast hub for `/api/v1/jobs/events`."""

    def __init__(self) -> None:
        self._subscribers: set[_JobsSubscription] = set()
        self._collector_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._version = 0
        self._last_sig: str | None = None
        self._last_snapshot: dict[str, Any] | None = None

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def version(self) -> int:
        return self._version

    def notify(self) -> None:
        """Wake collector early when a task state transition occurs."""
        self._wake_event.set()

    def subscribe(self, limit: int = 20) -> _JobsSubscription:
        sub = _JobsSubscription(limit=max(1, min(100, int(limit))))
        self._subscribers.add(sub)
        self._ensure_running()
        return sub

    def unsubscribe(self, sub: _JobsSubscription) -> None:
        self._subscribers.discard(sub)
        if not self._subscribers:
            self._stop_event.set()
            self._wake_event.set()
            if self._collector_task is not None and not self._collector_task.done():
                self._collector_task.cancel()
            self._collector_task = None

    async def shutdown(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        task = self._collector_task
        self._collector_task = None
        self._subscribers.clear()
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _ensure_running(self) -> None:
        if self._collector_task is not None and not self._collector_task.done():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._collector_task = asyncio.create_task(self._run_loop())

    async def collect_once(self) -> dict[str, Any] | None:
        subs = list(self._subscribers)
        if not subs:
            return None
        max_limit = max(s.limit for s in subs)
        t0 = time.perf_counter()
        snap = await build_unified_jobs_snapshot(limit=max_limit)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _JOBS_SSE_COUNTER.record_snapshot_latency(elapsed_ms)

        sig = _snapshot_signature(snap)
        if sig != self._last_sig:
            self._version += 1
            self._last_sig = sig
        snap["version"] = self._version
        self._last_snapshot = snap

        for sub in subs:
            sub_snap = snap if sub.limit == max_limit else {
                **snap,
                "acquisition": _trim_preserving_active(snap["acquisition"], _ACQ_ACTIVE, sub.limit),
                "training": _trim_preserving_active(snap["training"], _ML_ACTIVE, sub.limit),
                "prediction": _trim_preserving_active(
                    snap["prediction"], _PRED_ACTIVE, sub.limit, check_worker=True
                ),
                "limit": sub.limit,
            }
            sub_sig = _snapshot_signature(sub_snap)
            if sub_sig != sub.last_sig:
                sub.last_sig = sub_sig
                sub.push(sub_snap)
        return snap

    async def _run_loop(self) -> None:
        try:
            while self._subscribers and not self._stop_event.is_set():
                sleep_s = 2.5
                try:
                    snap = await self.collect_once()
                    if snap is not None and int(snap.get("active_count", 0)) > 0:
                        sleep_s = 0.6
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("UnifiedJobsHub collect failed: %s", exc)
                    sleep_s = 2.0
                if not self._subscribers or self._stop_event.is_set():
                    break
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=sleep_s)
                except TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise
        finally:
            if not self._subscribers:
                self._collector_task = None


def _trim_preserving_active(
    rows: list[dict[str, Any]],
    active_set: frozenset[str],
    limit: int,
    *,
    check_worker: bool = False,
) -> list[dict[str, Any]]:
    active = [
        r for r in rows
        if str(r.get("status") or "").lower() in {s.lower() for s in active_set}
        or (check_worker and bool(r.get("worker_active")))
    ]
    active_ids = {str(r.get("task_id") or "") for r in active}
    rest = [r for r in rows if str(r.get("task_id") or "") not in active_ids]
    target = max(limit, len(active))
    return (active + rest)[:target]


_GLOBAL_JOBS_HUB = UnifiedJobsHub()


def get_unified_jobs_hub() -> UnifiedJobsHub:
    """Return process-wide shared `UnifiedJobsHub` singleton."""
    return _GLOBAL_JOBS_HUB


def notify_jobs_changed() -> None:
    """Signal `UnifiedJobsHub` to push updated state without waiting for next idle tick."""
    _GLOBAL_JOBS_HUB.notify()


@router.get(
    "",
    summary="List unified background jobs across acquisition, training, and prediction",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_unified_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Return a single aggregated snapshot for the 3-tab TaskDrawer job center."""
    storage = await container.get_storage()
    acq_mgr = await container.get_task_manager()
    return await build_unified_jobs_snapshot(
        limit=limit,
        version=_GLOBAL_JOBS_HUB.version,
        storage=storage,
        acq_mgr=acq_mgr,
    )


@router.get(
    "/events",
    summary="Stream aggregated background job updates over Server-Sent Events",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def stream_unified_jobs_events(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> StreamingResponse:
    """Push unified background job snapshots via shared hub until client disconnects."""
    if not _JOBS_SSE_COUNTER.try_acquire():
        raise HTTPException(
            status_code=429,
            detail="Too many concurrent jobs SSE connections.",
        )

    hub = get_unified_jobs_hub()
    sub = hub.subscribe(limit=limit)

    async def _event_stream() -> AsyncIterator[str]:
        try:
            yield format_sse_comment("connected")
            # Emit an immediate initial snapshot so reconnecting clients sync without waiting.
            initial_snap = await build_unified_jobs_snapshot(limit=limit, version=hub.version)
            sub.last_sig = _snapshot_signature(initial_snap)
            yield format_sse_event(initial_snap)

            last_heartbeat = time.monotonic()
            while True:
                if await is_client_disconnected(request):
                    break
                try:
                    snap = await asyncio.wait_for(sub.queue.get(), timeout=1.0)
                    yield format_sse_event(snap)
                    last_heartbeat = time.monotonic()
                except TimeoutError:
                    if time.monotonic() - last_heartbeat >= 15.0:
                        yield format_sse_comment("keepalive")
                        last_heartbeat = time.monotonic()
        finally:
            hub.unsubscribe(sub)
            _JOBS_SSE_COUNTER.release()

    return create_sse_response(_event_stream())

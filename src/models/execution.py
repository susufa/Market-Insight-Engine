"""
src/models/execution.py
~~~~~~~~~~~~~~~~~~~~~~~
Bounded non-blocking execution manager for CPU-intensive prediction,
walk-forward evaluation, and background model training jobs (`ALG-05` / `S2-R02` / `SEC-S2-03`).

Design invariants (S2-R02 hardened):
- Never runs LightGBM/Ridge CPU workloads directly on FastAPI's asyncio event loop.
- Tracks true active OS worker threads (`_busy_workers`) in addition to coroutine waits:
  if an asyncio caller times out or disconnects, the worker slot stays accounted for until
  the underlying thread actually exits (preventing semaphore leak & threadpool pile-up).
- Rejects new heavy work with `PredictionPoolExhaustedError` when all worker threads are
  saturated by still-finishing timed-out tasks rather than queuing unboundedly.
- Passes a cooperative `threading.Event` cancel signal to multi-fold evaluators so
  timed-out / disconnected jobs stop promptly between folds instead of claiming fake OS kills.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, TypeVar, cast
from uuid import uuid4

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

T = TypeVar("T")


class PredictionTaskStore(Protocol):
    """Minimal persistence contract for durable prediction/training tasks."""

    async def upsert_prediction_task(self, task: dict[str, Any]) -> None: ...

    async def get_prediction_task(self, task_id: str) -> dict[str, Any] | None: ...

    async def list_prediction_tasks(self, limit: int = 20) -> list[dict[str, Any]]: ...

    async def mark_interrupted_prediction_tasks(self) -> int: ...


class PredictionTaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCEL_REQUESTED = "cancel_requested"
    INTERRUPTED = "interrupted"


def _normalize_prediction_status(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text == "interrupted":
        return PredictionTaskStatus.INTERRUPTED.value
    if text in {s.value for s in PredictionTaskStatus}:
        return text
    return text


class PredictionTaskInfo(BaseModel):
    """Status snapshot for asynchronous model training / evaluation jobs."""

    task_id: str
    operation: str
    symbol: str
    model_name: str
    horizon: int
    status: PredictionTaskStatus
    stage: str | None = None
    device_used: str | None = None
    cancel_requested: bool = False
    worker_active: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    result: dict[str, Any] | None = None


class PredictionExecutionTimeoutError(TimeoutError):
    """Raised when a model prediction or training job exceeds configured timeout."""


class PredictionPoolExhaustedError(RuntimeError):
    """Raised when all bounded worker threads are currently busy (including orphaned timeouts)."""


class PredictionCancelledError(RuntimeError):
    """Raised cooperatively inside worker loops after cancel_event is signaled."""


def _accepts_param(fn: Callable[..., Any], param_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (ValueError, TypeError):
        return False
    return param_name in sig.parameters


class PredictionExecutionManager:
    """Thread-safe bounded async offload manager with worker slot accounting & cancel."""

    def __init__(
        self,
        *,
        max_concurrency: int = 2,
        training_concurrency: int = 1,
        timeout_seconds: float = 60.0,
        sqlite_store: PredictionTaskStore | None = None,
    ) -> None:
        self._max_concurrency = max(1, int(max_concurrency))
        self._training_concurrency = max(1, int(training_concurrency))
        self._timeout_seconds = max(0.05, float(timeout_seconds))
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_concurrency,
            thread_name_prefix="mie_prediction",
        )
        self._training_executor = ThreadPoolExecutor(
            max_workers=self._training_concurrency,
            thread_name_prefix="mie_pred_train",
        )
        self._loop_inflight: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, dict[str, asyncio.Future[Any]]
        ] = weakref.WeakKeyDictionary()
        self._worker_lock = threading.Lock()
        self._busy_workers: int = 0
        self._busy_training_workers: int = 0
        self._active_cancel_events: set[threading.Event] = set()
        self._tasks_lock = threading.RLock()
        self._tasks: dict[str, PredictionTaskInfo] = {}
        self._task_cancel_events: dict[str, threading.Event] = {}
        self._task_bg_tasks: dict[str, asyncio.Task[Any]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._task_store: PredictionTaskStore | None = sqlite_store
        self._shutdown = False

    def bind_task_store(self, store: PredictionTaskStore | None) -> None:
        """Bind or replace the durable SQLite task metadata store."""
        self._task_store = store

    async def recover_interrupted_tasks(self) -> int:
        """Mark leftover pending/running tasks from previous processes as interrupted."""
        if self._task_store is None:
            return 0
        return await self._task_store.mark_interrupted_prediction_tasks()

    async def _persist_task(self, info: PredictionTaskInfo) -> None:
        if self._task_store is None:
            return
        try:
            await self._task_store.upsert_prediction_task(info.model_dump(mode="json"))
        except Exception as exc:  # pragma: no cover - defensive persistence guard
            logger.debug("Failed to persist prediction task %s: %s", info.task_id, exc)

    def _schedule_persist(self, info: PredictionTaskInfo) -> None:
        if self._task_store is None:
            return
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            t = loop.create_task(self._persist_task(info))
            self._background_tasks.add(t)
            t.add_done_callback(self._background_tasks.discard)

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def active_worker_count(self) -> int:
        with self._worker_lock:
            return self._busy_workers

    @property
    def active_training_worker_count(self) -> int:
        with self._worker_lock:
            return self._busy_training_workers

    def _get_loop_inflight(
        self, loop: asyncio.AbstractEventLoop
    ) -> dict[str, asyncio.Future[Any]]:
        inflight = self._loop_inflight.get(loop)
        if inflight is None:
            inflight = {}
            self._loop_inflight[loop] = inflight
        return inflight

    def _try_reserve_worker_slot(
        self, cancel_event: threading.Event, *, pool: Literal["inference", "training"] = "inference"
    ) -> bool:
        with self._worker_lock:
            if self._shutdown:
                return False
            if pool == "training":
                if self._busy_training_workers >= self._training_concurrency:
                    return False
                self._busy_training_workers += 1
            else:
                if self._busy_workers >= self._max_concurrency:
                    return False
                self._busy_workers += 1
            self._active_cancel_events.add(cancel_event)
            return True

    def _release_worker_slot(
        self, cancel_event: threading.Event, *, pool: Literal["inference", "training"] = "inference"
    ) -> None:
        with self._worker_lock:
            if pool == "training":
                self._busy_training_workers = max(0, self._busy_training_workers - 1)
            else:
                self._busy_workers = max(0, self._busy_workers - 1)
            self._active_cancel_events.discard(cancel_event)

    async def run_offloaded(
        self,
        fn: Callable[..., T],
        *,
        dedupe_key: str | None = None,
        timeout_seconds: float | None = None,
        acquire_wait_seconds: float = 0.25,
        cancel_event: threading.Event | None = None,
        stage_callback: Callable[[str], None] | None = None,
        pool: Literal["inference", "training"] = "inference",
    ) -> T:
        """
        Execute CPU-bound callable `fn` inside bounded worker pool without blocking asyncio loop.

        - Guarantees `_busy_workers <= _max_concurrency`: timed-out or disconnected worker threads
          keep holding their accounted slot until they finish cleanly, preventing pool pile-up.
        - Signals `cancel_event` cooperatively upon timeout or coroutine cancellation.
        """
        loop = asyncio.get_running_loop()
        inflight = self._get_loop_inflight(loop)
        eff_timeout = timeout_seconds if timeout_seconds is not None else self._timeout_seconds

        if dedupe_key is not None and dedupe_key in inflight:
            existing_fut = inflight[dedupe_key]
            return cast(T, await asyncio.shield(existing_fut))

        def _consume_future(done_fut: asyncio.Future[Any]) -> None:
            if not done_fut.cancelled():
                with contextlib.suppress(BaseException):
                    done_fut.exception()

        fut: asyncio.Future[T] = loop.create_future()
        fut.add_done_callback(_consume_future)
        if dedupe_key is not None:
            inflight[dedupe_key] = fut

        active_cancel_event = cancel_event or threading.Event()
        deadline = loop.time() + max(0.0, acquire_wait_seconds)
        reserved = False
        while True:
            if active_cancel_event.is_set():
                raise PredictionCancelledError("Prediction task cancelled before acquiring pool.")
            if self._try_reserve_worker_slot(active_cancel_event, pool=pool):
                reserved = True
                break
            if loop.time() >= deadline:
                break
            await asyncio.sleep(0.01)

        if not reserved:
            exc = PredictionPoolExhaustedError(
                "Prediction execution worker pool is saturated; retry after active jobs finish."
            )
            if not fut.done():
                fut.set_exception(exc)
            if dedupe_key is not None and inflight.get(dedupe_key) is fut:
                inflight.pop(dedupe_key, None)
            raise exc

        def _worker_wrapper() -> T:
            try:
                if active_cancel_event.is_set():
                    raise PredictionCancelledError("Prediction task cancelled before execution.")
                call_kwargs: dict[str, Any] = {}
                if _accepts_param(fn, "cancel_event"):
                    call_kwargs["cancel_event"] = active_cancel_event
                if stage_callback is not None and _accepts_param(fn, "stage_callback"):
                    call_kwargs["stage_callback"] = stage_callback
                return fn(**call_kwargs)
            finally:
                self._release_worker_slot(active_cancel_event, pool=pool)

        target_executor = (
            self._training_executor if pool == "training" else self._executor
        )
        try:
            work = loop.run_in_executor(target_executor, _worker_wrapper)
            work.add_done_callback(_consume_future)
            try:
                result = await asyncio.wait_for(asyncio.shield(work), timeout=eff_timeout)
            except TimeoutError as exc:
                active_cancel_event.set()
                raise PredictionExecutionTimeoutError(
                    f"Prediction execution exceeded {eff_timeout:.2f}s timeout."
                ) from exc
            except asyncio.CancelledError:
                active_cancel_event.set()
                raise

            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            if dedupe_key is not None and inflight.get(dedupe_key) is fut:
                inflight.pop(dedupe_key, None)

    def update_task_stage(self, task_id: str, stage: str) -> None:
        """Update execution stage marker for an active background prediction task."""
        with self._tasks_lock:
            task = self._tasks.get(task_id)
            if task is not None and not task.cancel_requested:
                task.stage = stage

    def cancel_task(self, task_id: str) -> PredictionTaskInfo | None:
        """Cooperatively signal cancellation for a queued/running prediction task."""
        with self._tasks_lock:
            info = self._tasks.get(task_id)
            if info is None:
                return None
            if info.status in (
                PredictionTaskStatus.COMPLETED,
                PredictionTaskStatus.FAILED,
                PredictionTaskStatus.TIMEOUT,
            ):
                return info.model_copy()

            info.cancel_requested = True
            info.status = PredictionTaskStatus.CANCEL_REQUESTED
            info.stage = "cancelled"
            ev = self._task_cancel_events.get(task_id)
            if ev is not None:
                ev.set()
            bg = self._task_bg_tasks.get(task_id)
            if bg is not None and not bg.done() and info.started_at is None:
                bg.cancel()
            snapshot = info.model_copy()
        self._schedule_persist(snapshot)
        return snapshot

    async def cancel_task_persisted(self, task_id: str) -> PredictionTaskInfo | None:
        """Cooperatively cancel a task and await durable persistence when store is bound."""
        info = self.cancel_task(task_id)
        if info is not None:
            await self._persist_task(info)
            return info
        persisted = await self.get_task_persisted(task_id)
        if persisted is None:
            return None
        if persisted.status in (PredictionTaskStatus.PENDING, PredictionTaskStatus.RUNNING):
            persisted.cancel_requested = True
            persisted.status = PredictionTaskStatus.CANCEL_REQUESTED
            persisted.stage = "cancelled"
            persisted.worker_active = False
            persisted.finished_at = datetime.now(UTC)
            persisted.error = "Prediction task cancelled by user."
            await self._persist_task(persisted)
        return persisted

    async def submit_training_task(
        self,
        fn: Callable[..., dict[str, Any]],
        *,
        operation: str,
        symbol: str,
        model_name: str,
        horizon: int,
        timeout_seconds: float | None = None,
        device_used: str | None = None,
        initial_stage: str = "features",
    ) -> PredictionTaskInfo:
        """Enqueue background offloaded training task and return honest tracking state."""
        task_id = f"pred_{uuid4().hex[:12]}"
        cancel_ev = threading.Event()
        info = PredictionTaskInfo(
            task_id=task_id,
            operation=operation,
            symbol=symbol,
            model_name=model_name,
            horizon=horizon,
            status=PredictionTaskStatus.PENDING,
            stage=initial_stage,
            device_used=device_used,
        )
        with self._tasks_lock:
            if len(self._tasks) >= 200:
                oldest_keys = sorted(
                    self._tasks.keys(), key=lambda k: self._tasks[k].created_at
                )[:50]
                for old_k in oldest_keys:
                    if self._tasks[old_k].status in (
                        PredictionTaskStatus.COMPLETED,
                        PredictionTaskStatus.FAILED,
                        PredictionTaskStatus.TIMEOUT,
                        PredictionTaskStatus.CANCEL_REQUESTED,
                    ):
                        self._tasks.pop(old_k, None)
            self._tasks[task_id] = info
            self._task_cancel_events[task_id] = cancel_ev
        await self._persist_task(info.model_copy())

        def _stage_cb(next_stage: str) -> None:
            self.update_task_stage(task_id, next_stage)

        async def _runner() -> None:
            early_cancel_snap: PredictionTaskInfo | None = None
            running_snap: PredictionTaskInfo | None = None
            with self._tasks_lock:
                cur = self._tasks[task_id]
                if cur.cancel_requested or cancel_ev.is_set():
                    cur.status = PredictionTaskStatus.CANCEL_REQUESTED
                    cur.stage = "cancelled"
                    cur.worker_active = False
                    cur.finished_at = datetime.now(UTC)
                    cur.error = "Prediction task cancelled by user."
                    early_cancel_snap = cur.model_copy()
                    self._task_cancel_events.pop(task_id, None)
                    self._task_bg_tasks.pop(task_id, None)
                else:
                    cur.status = PredictionTaskStatus.RUNNING
                    cur.stage = initial_stage
                    cur.worker_active = True
                    cur.started_at = datetime.now(UTC)
                    running_snap = cur.model_copy()
            if early_cancel_snap is not None:
                await self._persist_task(early_cancel_snap)
                return
            if running_snap is not None:
                await self._persist_task(running_snap)
            try:
                res = await self.run_offloaded(
                    fn,
                    dedupe_key=f"train:{symbol}:{model_name}:{horizon}:{task_id}",
                    timeout_seconds=timeout_seconds,
                    cancel_event=cancel_ev,
                    stage_callback=_stage_cb,
                    pool="training",
                )
                with self._tasks_lock:
                    cur = self._tasks[task_id]
                    if cur.cancel_requested or cancel_ev.is_set():
                        cur.status = PredictionTaskStatus.CANCEL_REQUESTED
                        cur.stage = "cancelled"
                        cur.worker_active = False
                        cur.finished_at = datetime.now(UTC)
                        cur.error = "Prediction task cancelled by user."
                    else:
                        cur.status = PredictionTaskStatus.COMPLETED
                        cur.stage = "completed"
                        cur.worker_active = False
                        cur.finished_at = datetime.now(UTC)
                        cur.result = res
            except (PredictionCancelledError, asyncio.CancelledError):
                with self._tasks_lock:
                    cur = self._tasks[task_id]
                    cur.status = PredictionTaskStatus.CANCEL_REQUESTED
                    cur.cancel_requested = True
                    cur.stage = "cancelled"
                    cur.worker_active = False
                    cur.finished_at = datetime.now(UTC)
                    cur.error = "Prediction task cancelled by user."
            except PredictionExecutionTimeoutError as exc:
                with self._tasks_lock:
                    cur = self._tasks[task_id]
                    cur.status = PredictionTaskStatus.TIMEOUT
                    cur.stage = "timeout"
                    cur.cancel_requested = True
                    cur.worker_active = self.active_worker_count > 0
                    cur.finished_at = datetime.now(UTC)
                    cur.error = (
                        f"{exc} (cooperative cancel requested; worker exits at next fold)"
                    )
            except Exception as exc:
                with self._tasks_lock:
                    cur = self._tasks[task_id]
                    cur.status = PredictionTaskStatus.FAILED
                    cur.stage = "failed"
                    cur.worker_active = False
                    cur.finished_at = datetime.now(UTC)
                    cur.error = str(exc)
            finally:
                with self._tasks_lock:
                    self._task_cancel_events.pop(task_id, None)
                    self._task_bg_tasks.pop(task_id, None)
                    terminal_snap = self._tasks[task_id].model_copy()
                await self._persist_task(terminal_snap)

        bg = asyncio.create_task(_runner())
        with self._tasks_lock:
            self._task_bg_tasks[task_id] = bg
        self._background_tasks.add(bg)
        bg.add_done_callback(self._background_tasks.discard)
        return info.model_copy()

    def get_task(self, task_id: str) -> PredictionTaskInfo | None:
        with self._tasks_lock:
            item = self._tasks.get(task_id)
            if item is None:
                return None
            copy = item.model_copy()
            if copy.status == PredictionTaskStatus.TIMEOUT:
                copy.worker_active = self.active_worker_count > 0
            return copy

    def list_tasks(self, *, limit: int = 20) -> list[PredictionTaskInfo]:
        with self._tasks_lock:
            items = sorted(self._tasks.values(), key=lambda t: t.created_at, reverse=True)
            return [t.model_copy() for t in items[: max(1, min(100, limit))]]

    async def get_task_persisted(self, task_id: str) -> PredictionTaskInfo | None:
        """Fetch task status preferring live in-memory state and falling back to SQLite."""
        mem = self.get_task(task_id)
        if mem is not None:
            return mem
        if self._task_store is None:
            return None
        row = await self._task_store.get_prediction_task(task_id)
        if row is None:
            return None
        normalized = dict(row)
        normalized["status"] = _normalize_prediction_status(normalized.get("status"))
        return PredictionTaskInfo.model_validate(normalized)

    async def list_tasks_persisted(self, *, limit: int = 20) -> list[PredictionTaskInfo]:
        """Merge live in-memory tasks with durable SQLite history ordered newest first."""
        safe_limit = max(1, min(100, limit))
        merged: dict[str, PredictionTaskInfo] = {
            t.task_id: t for t in self.list_tasks(limit=safe_limit)
        }
        if self._task_store is not None:
            rows = await self._task_store.list_prediction_tasks(limit=safe_limit)
            for row in rows:
                try:
                    normalized = dict(row)
                    normalized["status"] = _normalize_prediction_status(normalized.get("status"))
                    info = PredictionTaskInfo.model_validate(normalized)
                    merged.setdefault(info.task_id, info)
                except Exception as exc:
                    logger.warning(
                        "Skipping malformed persisted prediction task %r: %s",
                        row.get("task_id") if isinstance(row, dict) else None,
                        exc,
                    )
        items = sorted(merged.values(), key=lambda t: t.created_at, reverse=True)
        return items[:safe_limit]

    async def list_active_tasks_persisted(self, *, limit: int = 100) -> list[PredictionTaskInfo]:
        """Return all active prediction tasks merging live memory and SQLite."""
        active_statuses = frozenset({"pending", "running", "cancel_requested"})
        merged: dict[str, PredictionTaskInfo] = {}
        if self._task_store is not None:
            list_active_fn = getattr(self._task_store, "list_active_prediction_tasks", None)
            rows = (
                await list_active_fn(limit=max(1, min(500, limit)))
                if callable(list_active_fn)
                else await self._task_store.list_prediction_tasks(limit=100)
            )
            for row in rows:
                try:
                    normalized = dict(row)
                    normalized["status"] = _normalize_prediction_status(normalized.get("status"))
                    info = PredictionTaskInfo.model_validate(normalized)
                    st = str(
                        info.status.value if hasattr(info.status, "value") else info.status
                    ).lower()
                    if st in active_statuses or bool(info.worker_active):
                        merged[info.task_id] = info
                except Exception as exc:
                    logger.warning(
                        "Skipping malformed active prediction task %r: %s",
                        row.get("task_id") if isinstance(row, dict) else None,
                        exc,
                    )
        with self._tasks_lock:
            for tid, item in self._tasks.items():
                st = str(
                    item.status.value if hasattr(item.status, "value") else item.status
                ).lower()
                is_active = st in active_statuses or bool(item.worker_active)
                if is_active:
                    merged[tid] = item.model_copy()
                else:
                    merged.pop(tid, None)
        return sorted(merged.values(), key=lambda t: t.created_at, reverse=True)

    async def count_active_tasks_persisted(self) -> int:
        """Count all active prediction tasks independent of list pagination."""
        active_items = await self.list_active_tasks_persisted(limit=500)
        return len(active_items)

    async def shutdown_async(self, *, timeout_seconds: float = 5.0) -> None:
        """Cancel active jobs, await bounded persistence flush, then shut down worker pools."""
        with self._worker_lock:
            self._shutdown = True
            for ev in list(self._active_cancel_events):
                ev.set()
        pending = [t for t in list(self._background_tasks) if not t.done()]
        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=max(0.1, float(timeout_seconds)),
                )
            except TimeoutError:
                logger.warning(
                    "PredictionExecutionManager shutdown timed out waiting for %d task(s)",
                    len([t for t in pending if not t.done()]),
                )
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._training_executor.shutdown(wait=False, cancel_futures=True)

    def shutdown(self, *, wait: bool = False) -> None:
        """Signal cooperative cancellation to active jobs and shut down worker pools cleanly."""
        with self._worker_lock:
            self._shutdown = True
            for ev in list(self._active_cancel_events):
                ev.set()
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._training_executor.shutdown(wait=wait, cancel_futures=True)

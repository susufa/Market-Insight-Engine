"""Pause, cancel, resume, retry, and shutdown lifecycle mixin for AcquisitionTaskManager."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

logger = logging.getLogger("AcquisitionTaskManager")


class AcquisitionLifecycleMixin:
    """Task control and checkpoint-restart lifecycle mixin."""

    storage: Any
    _task_generations: dict[str, int]
    _running_tasks: dict[str, asyncio.Task[Any]]
    _cancellation_events: dict[str, asyncio.Event]
    _pause_events: dict[str, asyncio.Event]

    def _get_task_lock(self, task_id: str) -> Any: ...
    def _bump_generation(self, task_id: str) -> int:
        raise NotImplementedError
    async def _await_existing_worker(self, task_id: str) -> None: ...
    def start_background_task(self, task_id: str) -> Any: ...
    async def _execute_task_pipeline(
        self,
        task_id: str,
        progress_callback: Any = None,
        *,
        generation_id: int | None = None,
    ) -> None: ...

    async def pause_task(self, task_id: str) -> bool:
        """Request graceful checkpoint pause of a running task."""
        async with self._get_task_lock(task_id):
            task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
            if not task_rec:
                raise ValueError(f"Task '{task_id}' not found in database.")
            self._bump_generation(task_id)
            if task_id not in self._pause_events:
                self._pause_events[task_id] = asyncio.Event()
            self._pause_events[task_id].set()
            await self.storage.sqlite.update_acquisition_task_status(
                task_id=task_id,
                status="PAUSED",
                error_message="Paused at checkpoint by user request",
            )
        logger.info("Task %s pause requested", task_id)
        return True

    async def cancel_task(self, task_id: str) -> bool:
        """Request graceful cancellation of a running task."""
        async with self._get_task_lock(task_id):
            self._bump_generation(task_id)
            if task_id in self._cancellation_events:
                self._cancellation_events[task_id].set()

            await self.storage.sqlite.update_acquisition_task_status(
                task_id=task_id,
                status="CANCELLED",
                error_message="User requested task cancellation",
            )
        logger.info("Task %s cancellation requested", task_id)
        return True

    async def shutdown(self, *, timeout_seconds: float = 5.0) -> None:
        """Request graceful cancellation and await running background acquisition tasks."""
        for tid in list(self._task_generations):
            self._bump_generation(tid)
        for ev in list(self._cancellation_events.values()):
            ev.set()

        pending = [t for t in list(self._running_tasks.values()) if not t.done()]
        for task in pending:
            task.cancel()

        if pending:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=max(0.1, timeout_seconds),
                )

        self._running_tasks.clear()
        self._cancellation_events.clear()
        self._pause_events.clear()

    async def _restart_task_from_checkpoint(
        self,
        task_id: str,
        *,
        include_pending: bool,
        background: bool = True,
    ) -> tuple[bool, list[str]]:
        """Shared checkpoint reset & relaunch helper for `resume_task` / `retry_failed_task`."""
        async with self._get_task_lock(task_id):
            task_rec = await self.storage.sqlite.get_acquisition_task(task_id)
            if not task_rec:
                raise ValueError(f"Task '{task_id}' not found in database.")

            if include_pending and task_rec["status"] == "SUCCESS":
                logger.info("Task %s already succeeded; nothing to resume.", task_id)
                return False, []

            if tid_ev := self._cancellation_events.get(task_id):
                tid_ev.set()
            await self._await_existing_worker(task_id)
            reset_syms = await self.storage.sqlite.reset_failed_checkpoints(
                task_id, include_pending=include_pending
            )
            if not include_pending and not reset_syms:
                return False, []
            if background:
                self.start_background_task(task_id)
                return True, list(reset_syms or [])
            gen = self._bump_generation(task_id)
            self._cancellation_events[task_id] = asyncio.Event()
            self._pause_events[task_id] = asyncio.Event()
        await self._execute_task_pipeline(task_id, generation_id=gen)
        return True, list(reset_syms or [])

    async def resume_task(
        self,
        task_id: str,
        background: bool = True,
    ) -> bool:
        """
        Resume a paused, interrupted, or partially failed task from SQLite checkpoint.
        Skips already completed/skipped items and processes pending/failed/interrupted items.
        """
        restarted, _syms = await self._restart_task_from_checkpoint(
            task_id, include_pending=True, background=background
        )
        return restarted

    async def retry_failed_task(
        self,
        task_id: str,
        background: bool = True,
    ) -> list[str]:
        """
        Reset only failed checkpoints for `task_id` and re-execute them without touching
        already completed or skipped symbols.
        """
        _restarted, failed_symbols = await self._restart_task_from_checkpoint(
            task_id, include_pending=False, background=background
        )
        return failed_symbols


__all__ = ["AcquisitionLifecycleMixin"]

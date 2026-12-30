"""
src/models/training_task_state.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Task state dataclass and exception types extracted from `training_task_manager.py`.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

DEFAULT_MAX_QUEUED_TRAINING_TASKS: int = 16
DEFAULT_TRAINING_TASK_TTL_SECONDS: float = 3600.0
DEFAULT_MODEL_RETENTION_KEEP_LATEST: int = 3


class TrainingCancelledError(Exception):
    """Raised cooperatively when a queued or active training/arena task is cancelled."""


class TrainingQueueFullError(RuntimeError):
    """Raised when queued + active ML training tasks exceed configured capacity."""


@dataclass
class _ActiveTrainingState:
    task_id: str
    symbol: str
    horizons: list[int]
    model_family: str
    set_as_default: bool
    arena_families: list[str] = field(default_factory=list)
    is_arena: bool = False
    status: str = "queued"
    stage: str = "queued"
    progress_pct: int = 0
    current_family: str | None = None
    current_horizon: int | None = None
    current_fold: int = 0
    total_folds: int = 0
    elapsed_ms: float = 0.0
    stage_timings: dict[str, float] = field(default_factory=dict)
    results: list[dict[str, Any]] | None = None
    error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str | None = None
    finished_at: str | None = None
    batch_id: str | None = None
    batch_index: int = 0
    batch_total: int = 0
    created_mono: float = field(default_factory=time.monotonic)
    started_mono: float | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    thread_cancel_event: threading.Event = field(default_factory=threading.Event)
    asyncio_task: asyncio.Task[None] | None = None

    def _compute_elapsed_ms(self) -> float:
        if self.elapsed_ms > 0 and self.status in ("completed", "failed", "cancelled"):
            return self.elapsed_ms
        if self.started_mono is not None:
            return round(max(0.0, (time.monotonic() - self.started_mono) * 1000.0), 1)
        return 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "task_type": "training",
            "symbol": self.symbol,
            "horizons": list(self.horizons),
            "model_family": self.model_family,
            "status": self.status,
            "stage": self.stage,
            "progress_pct": self.progress_pct,
            "current_family": self.current_family,
            "current_horizon": self.current_horizon,
            "current_fold": self.current_fold,
            "total_folds": self.total_folds,
            "elapsed_ms": self._compute_elapsed_ms(),
            "stage_timings": dict(self.stage_timings),
            "set_as_default": self.set_as_default,
            "results": self.results,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "batch_id": self.batch_id,
            "batch_index": self.batch_index,
            "batch_total": self.batch_total,
            "updated_at": datetime.now(UTC).isoformat(),
        }


__all__ = [
    "DEFAULT_MAX_QUEUED_TRAINING_TASKS",
    "DEFAULT_MODEL_RETENTION_KEEP_LATEST",
    "DEFAULT_TRAINING_TASK_TTL_SECONDS",
    "TrainingCancelledError",
    "TrainingQueueFullError",
    "_ActiveTrainingState",
]
